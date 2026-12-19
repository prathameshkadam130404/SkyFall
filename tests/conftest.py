"""Shared test setup."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from skyfall_brain.providers import quota_ledger


@pytest.fixture(autouse=True)
def _memory_only_quota_ledger() -> Iterator[None]:
    """Tests never read or write the real usage ledger on disk."""
    saved = quota_ledger._SHARED
    quota_ledger._SHARED = quota_ledger.QuotaLedger(path=None)
    try:
        yield
    finally:
        quota_ledger._SHARED = saved


@pytest.fixture(autouse=True)
def _temporary_learning_store(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Tests never read or write the real learned routines and app guidebook."""
    from skyfall_brain import learned

    saved = learned.LEARNED_DIR
    learned.LEARNED_DIR = tmp_path_factory.mktemp("learned")
    try:
        yield
    finally:
        learned.LEARNED_DIR = saved


@pytest.fixture(autouse=True)
def _temporary_telemetry(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Tests never write action telemetry into the real ops folder."""
    from skyfall_brain import telemetry

    saved = telemetry.TELEMETRY_DIR
    telemetry.TELEMETRY_DIR = tmp_path_factory.mktemp("telemetry")
    try:
        yield
    finally:
        telemetry.TELEMETRY_DIR = saved
