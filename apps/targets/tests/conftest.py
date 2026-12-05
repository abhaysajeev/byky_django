"""Targets tests reuse the rental tests' small world: two companies, a station each."""

import pytest  # noqa: E402

from apps.rental.tests.conftest import client_in, user, world  # noqa: F401


@pytest.fixture(autouse=True)
def operator_amounts_shown(monkeypatch):
    """The figure tests check real amounts; the temporary hiding of the
    operator's collection amounts (5 Dec 2026) has its own test."""
    monkeypatch.setattr("apps.targets.api.HIDE_OPERATOR_COLLECTION_AMOUNTS", False)
