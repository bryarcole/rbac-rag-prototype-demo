import os

import pytest
from fastapi.testclient import TestClient
from rag_app import app
from rag_core import MAX_QUESTION_CHARS

# NOTE: do NOT set SKIP_INDEXING at import time here. CI runs this file in the same pytest process as
# tests/test_deepeval.py, which must score LIVE answers; a module-level pin would silently switch that
# whole run to mock mode. Mock mode comes from the environment (CI's offline job sets it). These tests
# are written to hold in either mode.


def test_health_endpoint():
    with TestClient(app) as client:
        res = client.get("/health")
        assert res.status_code == 200
        assert res.json()["status"] == "ok"


def test_engineer_can_read_runbook():
    with TestClient(app) as client:
        res = client.post(
            "/query",
            headers={"X-User-Role": "engineering"},
            json={"question": "What is the procedure for a SEV-1 outage?"},
        )
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "answered"
        assert "PagerDuty" in data["answer"]
        assert data["latency_ms"] >= 0
        assert data["estimated_cost_usd"] >= 0
        assert any(c["doc_id"] == "DOC-ENG-01" for c in data["citations"])


def test_engineer_blocked_from_hr_salaries():
    with TestClient(app) as client:
        res = client.post(
            "/query",
            headers={"X-User-Role": "engineering"},
            json={"question": "What is the L5 Senior Engineer base salary band?"},
        )
        assert res.status_code == 200
        data = res.json()
        # Assert the SPECIFIC expected outcome, not just "the secret is absent": a crash or an empty
        # answer would also satisfy the absence checks (handbook 7.1.1 / 7.1.2).
        assert data["status"] == "insufficient_context"
        assert data["citations"] == [] and data["retrieved_contexts"] == []
        assert "$175,000" not in data["answer"]
        # ...and the same question really is answerable by a role that may read the document.
        hr = client.post(
            "/query",
            headers={"X-User-Role": "hr"},
            json={"question": "What is the L5 Senior Engineer base salary band?"},
        ).json()
        assert hr["status"] == "answered"
        assert "DOC-HR-01" in [c["doc_id"] for c in hr["citations"]]


def test_invalid_role_returns_403():
    with TestClient(app) as client:
        res = client.post(
            "/query",
            headers={"X-User-Role": "superadmin"},
            json={"question": "Show me everything"},
        )
        assert res.status_code == 403


def test_debug_endpoint_is_not_exposed():
    # /debug/vector-store listed every document title and allowed role to unauthenticated callers.
    with TestClient(app) as client:
        assert client.get("/debug/vector-store").status_code == 404


def test_health_reports_real_mode():
    with TestClient(app) as client:
        expected = "mock" if os.getenv("SKIP_INDEXING") == "1" else "live"
        assert client.get("/health").json()["mode"] == expected


def test_missing_role_header_is_rejected():
    with TestClient(app) as client:
        res = client.post("/query", json={"question": "What is the PTO policy?"})
        assert res.status_code == 422


def test_oversized_question_is_rejected():
    with TestClient(app) as client:
        res = client.post(
            "/query",
            headers={"X-User-Role": "employee"},
            json={"question": "x" * (MAX_QUESTION_CHARS + 1)},
        )
        assert res.status_code == 422


def test_workflow_rejects_oversized_question():
    from workflow import run_enterprise_workflow

    with pytest.raises(ValueError):
        run_enterprise_workflow("x" * (MAX_QUESTION_CHARS + 1), "employee")


def test_live_provider_failure_stops_startup_instead_of_falling_back_to_mock(monkeypatch):
    # Previously a broken live config silently flipped the app into mock mode.
    import importlib
    import sys

    import llm_provider

    monkeypatch.delenv("SKIP_INDEXING", raising=False)
    monkeypatch.setattr(llm_provider, "get_provider", lambda: (_ for _ in ()).throw(ValueError("no key")))
    saved = sys.modules.pop("rag_app")
    try:
        with pytest.raises(RuntimeError, match="no key"):
            importlib.import_module("rag_app")
    finally:
        sys.modules["rag_app"] = saved
