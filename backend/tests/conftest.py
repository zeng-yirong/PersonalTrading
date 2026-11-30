"""Shared test guardrails.

The paper books now schedule a startup catch-up in a background thread. Tests use
temporary databases, so a real catch-up would race them; the fixture disables the
startup hook for every test unless a test explicitly re-enables it.
"""

from __future__ import annotations

import pytest

from app.config import settings


@pytest.fixture(autouse=True)
def _disable_paper_startup_catchup():
    previous = settings.paper_catchup_on_start
    settings.paper_catchup_on_start = False
    yield
    settings.paper_catchup_on_start = previous
