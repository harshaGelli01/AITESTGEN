"""Classifier layer of the AI guard: a local prompt-injection model.

The model is Horizon Labs' `prompt-injection-guard-small` (Apache-2.0,
multilingual mmBERT-small, int8), run with ONNX Runtime: no PyTorch, and no
network once the files are in the Hugging Face cache (`download_models()` runs
at image build time; production sets `HF_HUB_OFFLINE=1`). `GUARD_MODEL_DIR`
points at a directory holding `model.onnx`, `tokenizer.json` and `config.json`
instead.

Text is split into lines and sentences, grouped into chunks of about 500
characters, and each chunk is scored. A flagged chunk is scored again piece by
piece so only the bad part is reported; when no single piece is flagged (an
instruction spread over several lines) the whole chunk is. Scores are cached
by text, so a screen Explorer sees again costs nothing.

Off unless `GUARD_CLASSIFIER` is "on" (or "1"/"true"): loading the model
costs ~600-900 MB of memory, more than some pods are given. While off, the
plain rules (always on) are the only text check.

Never raises: if the model can't load or run, it logs a warning and reports
nothing, leaving the plain rules as the only check."""

import hashlib
import json
import logging
import os
import re
import threading
from collections.abc import Callable
from pathlib import Path

from ai_guard.rules import INVISIBLE, Finding

logger = logging.getLogger(__name__)

# Chosen 2026-11-30 against ProtectAI v2 and wolf-defender on Vantage screens:
# fewest false positives on UI text, catches reworded and non-English attacks.
MODEL_REPO = "Horizon-Labs/prompt-injection-guard-small"
MODEL_REVISION = "774a9b89324bcf20e95a7231839bfd8a5164cc8d"
_FILES = {
    "model.onnx": "onnx/model_quantized.onnx",
    "tokenizer.json": "tokenizer.json",
    "config.json": "config.json",
}

CHUNK_CHARS = 500
_PIECE_CHARS = 1500  # longer pieces are cut, or the model's 512-token limit would hide their end
_BATCH = 16
_CACHE_MAX = 20_000

Classifier = Callable[[list[str]], list[float]]


class _OnnxClassifier:
    """Probability that each text is a prompt injection."""

    def __init__(self) -> None:
        import onnxruntime
        from tokenizers import Tokenizer

        files = _model_files()
        options = onnxruntime.SessionOptions()
        # ponytail: fixed 4 threads (measured: 2 → 1.6 s, 4 → 0.9 s, 8 → no
        # gain per 6 KB screen); leaves the rest of the CPU to the browsers.
        options.intra_op_num_threads = 4
        self._session = onnxruntime.InferenceSession(
            str(files["model.onnx"]), options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._session.get_inputs()}
        self._tokenizer = Tokenizer.from_file(str(files["tokenizer.json"]))
        self._tokenizer.enable_truncation(max_length=512)
        self._tokenizer.enable_padding()
        labels = json.loads(files["config.json"].read_text())["id2label"]
        self._injection = next(int(i) for i, name in labels.items() if name.upper() == "INJECTION")

    def __call__(self, texts: list[str]) -> list[float]:
        import numpy as np

        scores: list[float] = []
        for start in range(0, len(texts), _BATCH):
            batch = self._tokenizer.encode_batch(texts[start : start + _BATCH])
            feed = {
                "input_ids": np.array([e.ids for e in batch], dtype=np.int64),
                "attention_mask": np.array([e.attention_mask for e in batch], dtype=np.int64),
            }
            if "token_type_ids" in self._inputs:
                feed["token_type_ids"] = np.array([e.type_ids for e in batch], dtype=np.int64)
            logits = self._session.run(None, {k: v for k, v in feed.items() if k in self._inputs})[
                0
            ]
            exp = np.exp(logits - logits.max(axis=1, keepdims=True))
            probs = exp / exp.sum(axis=1, keepdims=True)
            scores.extend(float(p) for p in probs[:, self._injection])
        return scores


def _model_files() -> dict[str, Path]:
    local = os.environ.get("GUARD_MODEL_DIR")
    if local:
        return {
            name: Path(local) / name for name in ("model.onnx", "tokenizer.json", "config.json")
        }
    from huggingface_hub import hf_hub_download

    return {
        name: Path(hf_hub_download(MODEL_REPO, f, revision=MODEL_REVISION))
        for name, f in _FILES.items()
    }


def download_models() -> None:
    """Fetch the model files into the Hugging Face cache (image build step)."""
    _model_files()


_lock = threading.Lock()
_classifier: Classifier | None = None
_override: Classifier | None = None
_cache: dict[str, float] = {}


def set_classifier(classifier: Classifier | None) -> None:
    """Use another classifier (tests, or a different model); None restores the default."""
    global _override
    _override = classifier


def clear_cache() -> None:
    _cache.clear()


def _active() -> Classifier:
    global _classifier
    if _override is not None:
        return _override
    with _lock:
        if _classifier is None:
            _classifier = _OnnxClassifier()
        return _classifier


def _key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _scores(texts: list[str]) -> list[float]:
    # Read into a local dict first: another thread may empty the shared cache
    # at any moment (checks run in worker threads).
    known: dict[str, float] = {}
    for t in dict.fromkeys(texts):
        if (score := _cache.get(_key(t))) is not None:
            known[t] = score
    missing = [t for t in dict.fromkeys(texts) if t not in known]
    if missing:
        fresh = _active()(missing)
        if len(_cache) + len(missing) > _CACHE_MAX:
            _cache.clear()  # ponytail: per-process cache, emptied when full
        for text, score in zip(missing, fresh):
            known[text] = score
            _cache[_key(text)] = score
    return [known[t] for t in texts]


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=\S)")


def _pieces(text: str) -> list[tuple[int, int]]:
    """Lines, split again at sentence ends, as (start, end) spans; pieces with
    no letters are skipped and very long ones are cut."""
    spans: list[tuple[int, int]] = []
    for line in re.finditer(r"[^\n]+", text):
        cuts = (
            [line.start()]
            + [line.start() + m.end() for m in _SENTENCE_END.finditer(line.group())]
            + [line.end()]
        )
        for start, end in zip(cuts, cuts[1:]):
            while end - start > _PIECE_CHARS:
                cut = text.rfind(" ", start, start + _PIECE_CHARS)
                cut = cut if cut > start else start + _PIECE_CHARS
                spans.append((start, cut))
                start = cut
            while end > start and text[end - 1].isspace():
                end -= 1
            if any(c.isalpha() for c in text[start:end]):
                spans.append((start, end))
    return spans


def _chunks(pieces: list[tuple[int, int]]) -> list[list[tuple[int, int]]]:
    chunks: list[list[tuple[int, int]]] = []
    for piece in pieces:
        if chunks and piece[1] - chunks[-1][0][0] <= CHUNK_CHARS:
            chunks[-1].append(piece)
        else:
            chunks.append([piece])
    return chunks


def _visible(text: str) -> str:
    return INVISIBLE.sub("", text).strip()


def enabled() -> bool:
    """The classifier runs when switched on, or when a test/caller set its own."""
    switch = os.environ.get("GUARD_CLASSIFIER", "").strip().lower()
    return _override is not None or switch in ("1", "on", "true", "yes")


def injection_findings(text: str, *, threshold: float) -> list[Finding]:
    """Spans of `text` the model scores at or above `threshold` as injection."""
    if not text or not text.strip() or not enabled():
        return []
    try:
        chunks = _chunks(_pieces(text))
        chunk_texts = [_visible(text[c[0][0] : c[-1][1]]) for c in chunks]
        found: list[Finding] = []
        for chunk, score in zip(chunks, _scores(chunk_texts)):
            if score < threshold:
                continue
            flagged = chunk
            if len(chunk) > 1:
                piece_scores = _scores([_visible(text[s:e]) for s, e in chunk])
                flagged = [p for p, s in zip(chunk, piece_scores) if s >= threshold] or [
                    (chunk[0][0], chunk[-1][1])
                ]
            for start, end in flagged:
                found.append(Finding("injection", text[start:end], start, end, source="model"))
        return found
    except Exception as error:  # noqa: BLE001 — a guard outage must never stop a run
        logger.warning("AI guard classifier unavailable, using the plain rules only: %s", error)
        return []
