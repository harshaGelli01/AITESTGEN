"""Generation tests never load the real prompt-injection model (a 268 MB
download on a fresh machine): the guard's classifier scores everything as safe
unless a test sets its own (ai_guard.model.set_classifier)."""

import pytest
from ai_guard import model


@pytest.fixture(autouse=True)
def _quiet_classifier():
    model.set_classifier(lambda texts: [0.0] * len(texts))
    yield
    model.set_classifier(None)
    model.clear_cache()
