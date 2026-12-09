"""Fixtures every wfc-mcp test shares."""

from __future__ import annotations

import pytest

from tests.fixtures.fakes import bind_provider
from tests.fixtures.routes import canvas_client


@pytest.fixture
def served(tmp_project, monkeypatch):
    """An initialised project served by the canvas app; ``(app, root)``.

    A test file whose tools need a registered pipeline defines its own
    ``served`` over that project instead.
    """
    client = canvas_client(tmp_project, monkeypatch)
    monkeypatch.setenv("WFC_CANVAS_URL", "http://canvas.test")
    return client.app, tmp_project


@pytest.fixture(autouse=True)
def no_provider_left_bound(monkeypatch):
    """Start each test with no history provider bound, as a fresh canvas process does.

    A test elsewhere in the same worker can leave the server's provider bound
    to its own project (a canvas lifespan binds it); the status route would
    then read that project's history over this test's database.
    """
    bind_provider(monkeypatch, None)
