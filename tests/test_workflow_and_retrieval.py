"""Retrieval maths, provider-failure handling, model override and audit-log behaviour (all offline)."""
import json
import os
import stat

import pytest
from fastapi.testclient import TestClient

import rag_app
import rag_core
import workflow
from documents import Document
from llm_provider import ProviderResponseError

SALARY = "What is the base salary band for an L5 Senior Engineer?"


def _doc(doc_id, roles, embedding):
    return Document(doc_id=doc_id, title=doc_id, content=f"content of {doc_id}", allowed_roles=roles, embedding=embedding)


@pytest.fixture
def live_store(monkeypatch):
    """A tiny live-mode store with hand-made 2-d unit vectors; every query embeds to [1, 0]."""
    monkeypatch.delenv("SKIP_INDEXING", raising=False)
    monkeypatch.setattr(rag_core, "SIMILARITY_THRESHOLD", 0.5)
    monkeypatch.setattr(rag_core, "get_embedding", lambda text: [1.0, 0.0])
    docs = [
        _doc("A", ["employee", "executive"], [1.0, 0.0]),      # score 1.0
        _doc("B", ["employee", "executive"], [0.8, 0.6]),      # score 0.8
        _doc("C", ["executive"], [1.0, 0.0]),                  # score 1.0 but restricted
        _doc("D", ["employee", "executive"], [0.0, 1.0]),      # score 0.0, below threshold
    ]
    monkeypatch.setattr(rag_core, "_vector_store", docs)
    return docs


def test_live_search_filters_by_role_then_ranks_and_applies_threshold(live_store):
    employee = rag_core.search_authorized_docs("q", "employee", top_k=10)
    assert [d.doc_id for d, _ in employee] == ["A", "B"]          # C is restricted, D too dissimilar
    assert [round(score, 3) for _, score in employee] == [1.0, 0.8]

    executive = rag_core.search_authorized_docs("q", "executive", top_k=10)
    assert [d.doc_id for d, _ in executive] == ["A", "C", "B"] or [d.doc_id for d, _ in executive] == ["C", "A", "B"]
    assert rag_core.search_authorized_docs("q", "employee", top_k=1)[0][0].doc_id == "A"


def test_embedding_matrix_cache_refreshes_when_vectors_change(live_store, monkeypatch):
    assert "B" in [d.doc_id for d, _ in rag_core.search_authorized_docs("q", "employee", top_k=10)]
    changed = [_doc("A", ["employee"], [0.0, 1.0]), _doc("B", ["employee"], [0.0, 1.0])]
    monkeypatch.setattr(rag_core, "_vector_store", changed)
    assert rag_core.search_authorized_docs("q", "employee", top_k=10) == []   # stale matrix would still match


def test_missing_cache_warns_with_how_to_fix(monkeypatch, tmp_path, caplog):
    class FakeLLM:
        embed_model_name = "m"

    monkeypatch.delenv("SKIP_INDEXING", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "nocache")
    monkeypatch.setattr(rag_core, "EMBEDDINGS_DIR", tmp_path)
    monkeypatch.setattr(rag_core, "_get_llm", lambda: FakeLLM())
    monkeypatch.setattr(rag_core, "get_embedding", lambda text: [0.5, 0.5])
    with caplog.at_level("WARNING", logger="rbac-rag"):
        rag_core.index_documents([_doc("A", ["employee"], None)])
    assert "build_embeddings.py" in caplog.text and "embeddings/nocache.npz" in caplog.text


# ---- provider failures ---------------------------------------------------------------------------
@pytest.fixture
def mock_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("SKIP_INDEXING", "1")
    monkeypatch.setenv("AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    return tmp_path / "audit.jsonl"


def _raise_no_text(*args, **kwargs):
    raise ProviderResponseError("blocked")


def test_workflow_survives_empty_model_reply_and_still_audits(mock_mode, monkeypatch):
    monkeypatch.setattr(workflow, "generate_grounded_answer_with_usage", _raise_no_text)
    record = workflow.run_enterprise_workflow(SALARY, "hr")
    assert record.status == "insufficient_context"
    assert record.cited_doc_ids == [] and "could not generate" in record.answer
    assert len(mock_mode.read_text().splitlines()) == 1


def test_api_returns_502_for_empty_model_reply(mock_mode, monkeypatch):
    monkeypatch.setattr(rag_app, "generate_grounded_answer_with_usage", _raise_no_text)
    with TestClient(rag_app.app) as client:
        res = client.post("/query", headers={"X-User-Role": "hr"}, json={"question": SALARY})
    assert res.status_code == 502


def test_triage_fails_open_and_logs_on_empty_reply(monkeypatch, caplog):
    class BlockedLLM:
        def generate_answer(self, **kwargs):
            raise ProviderResponseError("blocked")

    monkeypatch.delenv("SKIP_INDEXING", raising=False)
    monkeypatch.setattr(workflow, "_get_llm", lambda: BlockedLLM())
    with caplog.at_level("WARNING", logger="rbac-rag"):
        assert workflow.triage_query("hello there").intent == "knowledge_query"
    assert "failing open" in caplog.text


def test_model_id_reaches_the_provider(monkeypatch):
    seen = {}

    class SpyLLM:
        def generate_answer(self, **kwargs):
            seen.update(kwargs)
            return '{"intent": "knowledge_query", "reasoning": "ok"}', 1, 1, 0.0

    monkeypatch.delenv("SKIP_INDEXING", raising=False)
    monkeypatch.setattr(workflow, "_get_llm", lambda: SpyLLM())
    workflow.triage_query("hello there", model_id="model-under-test")
    assert seen["model_id"] == "model-under-test"


# ---- audit log -----------------------------------------------------------------------------------
def test_audit_log_omits_document_text_by_default_and_is_owner_only(mock_mode):
    workflow.run_enterprise_workflow(SALARY, "hr")
    entry = json.loads(mock_mode.read_text().splitlines()[0])
    assert entry["cited_doc_ids"] == ["DOC-HR-01"] and entry["retrieved_contexts"] == []
    # The answer the authorized user was shown is still logged (that is what an audit must record);
    # what is dropped is the separate copy of every retrieved document body.
    assert entry["answer"]
    if os.name == "posix":
        assert stat.S_IMODE(mock_mode.stat().st_mode) == 0o600


def test_audit_log_can_opt_in_to_document_text(mock_mode, monkeypatch):
    monkeypatch.setenv("AUDIT_LOG_CONTEXTS", "1")
    record = workflow.run_enterprise_workflow(SALARY, "hr")
    assert record.retrieved_contexts                                # the returned record is unchanged
    assert json.loads(mock_mode.read_text().splitlines()[0])["retrieved_contexts"]


def test_audit_log_rotates_at_size_limit(mock_mode, monkeypatch):
    monkeypatch.setenv("AUDIT_LOG_MAX_BYTES", "1")
    workflow.run_enterprise_workflow(SALARY, "hr")
    workflow.run_enterprise_workflow(SALARY, "hr")
    assert mock_mode.with_name("audit.jsonl.1").exists()
    assert len(mock_mode.read_text().splitlines()) == 1             # fresh file after rotation


def test_returned_record_keeps_contexts_for_the_ui(mock_mode):
    # The Streamlit page shows record.retrieved_contexts; only the file copy is trimmed.
    assert workflow.run_enterprise_workflow(SALARY, "hr").retrieved_contexts
