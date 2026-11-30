"""Where pages that plain HTTP couldn't fully explore go.

`FallbackHandler` is the seam Release 2's `BrowserFallback` plugs into: the
coordinator `submit`s every BROWSER_REQUIRED / BROWSER_RECOMMENDED page,
`drain`s before finishing and `close`s at the end.

`RecordOnlyFallback` is Release 1's real behaviour, not a stub: the page and
its decision are already saved by the coordinator; this counts them so the
run can report "N pages need a browser" / "N pages are behind sign-in".
"""

from collections import Counter
from typing import Protocol

from accessibility_worker.strategy import Decision


class FallbackHandler(Protocol):
    async def submit(self, url: str, decision: Decision) -> None: ...

    async def drain(self, deadline: float) -> None: ...

    async def close(self) -> None: ...

    @property
    def stats(self) -> Counter[str]: ...


class RecordOnlyFallback:
    def __init__(self) -> None:
        self._stats: Counter[str] = Counter()

    async def submit(self, url: str, decision: Decision) -> None:
        self._stats[decision.reason_code] += 1

    async def drain(self, deadline: float) -> None:
        return None

    async def close(self) -> None:
        return None

    @property
    def stats(self) -> Counter[str]:
        return self._stats
