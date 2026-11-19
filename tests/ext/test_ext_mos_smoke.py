# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""The opt-in live smoke script (scripts/mos_live_smoke.py), exercised against the stub: it calls nothing unless a
URL and a token are configured, and it reports drift from the vendored contract."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from mos_stub import MosStub

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "mos_live_smoke.py"
TOKEN = "tok-smoke-SECRET"


def smoke():
    spec = importlib.util.spec_from_file_location("mos_live_smoke", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.main


@pytest.fixture
def stub(monkeypatch):
    server = MosStub(token=TOKEN)
    server.url = server.start()
    yield server
    server.stop()


def test_without_a_url_or_a_token_nothing_is_called(stub, monkeypatch, capsys):
    monkeypatch.delenv("FORGE_MOS_SMOKE_URL", raising=False)
    monkeypatch.delenv("FORGE_MOS_TOKEN", raising=False)
    assert smoke()([]) == 2 and "SKIPPED: set $FORGE_MOS_SMOKE_URL" in capsys.readouterr().out
    monkeypatch.setenv("FORGE_MOS_SMOKE_URL", stub.url)
    assert smoke()([]) == 2 and "SKIPPED: no token" in capsys.readouterr().out
    assert stub.requests == []


def test_a_live_api_that_matches_the_contract_passes(stub, monkeypatch, capsys):
    monkeypatch.setenv("FORGE_MOS_SMOKE_URL", stub.url)
    monkeypatch.setenv("FORGE_MOS_TOKEN", TOKEN)
    monkeypatch.setenv("FORGE_MOS_PROJECT_ID", stub.project_id)
    assert smoke()([]) == 0
    out = capsys.readouterr().out
    assert [line.split()[1] for line in out.splitlines()] == ["health", "project", "workflows", "skills"]
    assert TOKEN not in out and {r["method"] for r in stub.requests} == {"GET"}


def test_drift_from_the_contract_or_a_bad_token_fails(stub, monkeypatch, capsys):
    monkeypatch.setenv("FORGE_MOS_SMOKE_URL", stub.url)
    monkeypatch.setenv("FORGE_MOS_TOKEN", TOKEN)
    monkeypatch.delenv("FORGE_MOS_PROJECT_ID", raising=False)
    stub.overrides["workflows.list"] = (200, [{"name": "no id"}])
    assert smoke()([]) == 1
    assert "FAIL workflows" in capsys.readouterr().out
    monkeypatch.setenv("FORGE_MOS_TOKEN", "tok-wrong")
    assert smoke()([]) == 1 and "FAIL health     auth: HTTP 401" in capsys.readouterr().out
