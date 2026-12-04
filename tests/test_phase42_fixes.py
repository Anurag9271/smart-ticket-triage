"""
Phase 4.2 Focused Regression Test Suite.

Covers all 7 targeted defect resolutions:
1. Critical Outage Detection (Ticket #3 exact text, paraphrases, and false-positive guards)
2. Out-of-Scope Detection & Domain Relevance (Ticket #5 exact text vs legitimate API/SDK/webhook queries)
3. Honest Fallback Templates (removal of team/follow-up promises + sensitive info warnings)
4. Safety-Constrained Drafting Diagnostics (6 diagnostic categories + privacy-safe logging)
5. Rejected Response Recovery (re-enqueue rejected draft, prevent duplicate requests, protect approved)
6. Dashboard Status Banners (queue_status + review_status combinations, independent escalation banners)
7. Offline Embedding Model Initialization (local_files_only when cached, online download fallback when uncached)
"""

import logging
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

import main
from category_policy import apply_category_policy
from dashboard.queue_helpers import format_ticket_preparation_banner
from domain_policy import is_clearly_out_of_scope
from escalation_policy import evaluate_escalation
from models import Ticket
from outage_policy import detect_critical_outage
from rag.embeddings import FAQEmbedder, is_model_cached_locally
from rag.response_generator import SupportResponseGenerator
from services.ticket_service import (
    FALLBACK_TEMPLATES,
    SAFETY_TEMPLATES,
    execute_rag_pipeline,
    inspect_safety_constrained_draft,
    process_claimed_ticket,
    validate_safety_constrained_draft,
)
from urgency_policy import classify_urgency


client = TestClient(main.app)


# ===========================================================================
# 1. CRITICAL OUTAGE DETECTION
# ===========================================================================

class TestCriticalOutageDetection:
    def test_exact_manual_ticket_3_outage_detected(self, monkeypatch):
        """Exact Ticket #3 text from manual verification must classify high urgency, escalate, and use safety_constrained."""
        ticket_3_text = (
            "Our production service is completely down. All our employees are unable to access "
            "the application, and our business operations have stopped. Please help us urgently."
        )

        # Policy checks
        assert detect_critical_outage(ticket_3_text)["is_critical_outage"] is True
        assert classify_urgency(ticket_3_text) == "high"
        assert apply_category_policy(ticket_3_text, "technical") == "technical"

        esc = evaluate_escalation(ticket_3_text, "high")
        assert esc["requires_escalation"] is True
        assert esc["reason"] == "critical_outage"

        # Pipeline check (mock generator so unit test stays fast and offline)
        mock_gen = MagicMock()
        mock_gen.generate_constrained_acknowledgment.return_value = None
        monkeypatch.setattr("services.ticket_service.get_response_generator", lambda: mock_gen)

        res = execute_rag_pipeline(email=ticket_3_text, urgency="high", category="technical")
        assert res["requires_escalation"] is True
        assert res["escalation_reason"] == "critical_outage"
        assert res["response_strategy"] == "safety_constrained"
        assert res["draft"] is not None

    @pytest.mark.parametrize(
        "paraphrased_outage",
        [
            "Our entire production platform is completely unavailable and no one can access it.",
            "Organization-wide application unavailability: all employees cannot connect to NovaDesk.",
            "System-wide outage occurring right now; all our business operations have halted.",
            "The production environment is totally offline and nobody can log in.",
            "Widespread service downtime: all team members are blocked from accessing the app.",
        ],
    )
    def test_paraphrased_outages_trigger_high_urgency_and_escalation(self, paraphrased_outage):
        assert detect_critical_outage(paraphrased_outage)["is_critical_outage"] is True
        assert classify_urgency(paraphrased_outage) == "high"
        esc = evaluate_escalation(paraphrased_outage, "high")
        assert esc["requires_escalation"] is True
        assert esc["reason"] == "critical_outage"

    @pytest.mark.parametrize(
        "non_outage_text",
        [
            "Whenever I export my CSV report, the dashboard returns an HTTP 500 internal server error.",
            "I cannot log in to my account on my new browser.",
            "The desktop application crashes for me every time I click export.",
            "Yesterday's production outage was resolved and everything works perfectly now.",
            "Thank you, the service outage from last week has been resolved.",
            "Urgent question: where can I download my monthly invoice?",
            "The drop-down menu in settings is down near the bottom of the page.",
        ],
    )
    def test_isolated_errors_and_resolved_outages_do_not_trigger_critical_outage(self, non_outage_text):
        assert detect_critical_outage(non_outage_text)["is_critical_outage"] is False
        assert classify_urgency(non_outage_text) != "high"
        esc = evaluate_escalation(non_outage_text, "medium")
        assert esc["requires_escalation"] is False


# ===========================================================================
# 2. OUT-OF-SCOPE DETECTION & DOMAIN RELEVANCE
# ===========================================================================

class TestOutOfScopeAndDomainRelevance:
    def test_exact_manual_ticket_5_binary_search_is_out_of_scope(self):
        """Exact Ticket #5 text must classify as 'other' category, 'low' urgency, and return out_of_scope fallback."""
        ticket_5_text = "Can you explain how to implement a binary search algorithm in Python with an example?"

        assert is_clearly_out_of_scope(ticket_5_text) is True
        assert apply_category_policy(ticket_5_text, "technical") == "other"
        assert classify_urgency(ticket_5_text) == "low"

        res = execute_rag_pipeline(email=ticket_5_text, urgency="low", category="other")
        assert res["requires_escalation"] is False
        assert res["response_strategy"] == "fallback"
        assert res["draft_origin"] == "template"
        assert res["draft"] == FALLBACK_TEMPLATES["out_of_scope"]

    @pytest.mark.parametrize(
        "unrelated_query",
        [
            "What is the weather in Tokyo tomorrow?",
            "Can you give me a recipe for chocolate chip cookies?",
            "Write a Python function to compute Fibonacci numbers using dynamic programming.",
            "Who won the FIFA World Cup in 2022?",
            "Recommend a good sci-fi movie for this weekend.",
        ],
    )
    def test_other_unrelated_queries_are_out_of_scope(self, unrelated_query):
        assert is_clearly_out_of_scope(unrelated_query) is True
        assert apply_category_policy(unrelated_query, "technical") == "other"

    @pytest.mark.parametrize(
        "legitimate_tech_query",
        [
            "Can you explain how to authenticate requests to the NovaDesk API in Python with an example?",
            "Our webhook integration stopped receiving events after rotating our API key.",
            "Does NovaDesk provide an official SDK for workspace automation?",
            "How do I handle NovaDesk API rate limits when syncing workspace data in Python?",
            "My integration receives HTTP 401 when calling the webhook endpoint.",
        ],
    )
    def test_legitimate_api_and_integration_queries_are_not_rejected(self, legitimate_tech_query):
        assert is_clearly_out_of_scope(legitimate_tech_query) is False

    def test_unsupported_product_question_returns_insufficient_evidence_not_out_of_scope(self, monkeypatch):
        """Product-specific question lacking KB documentation must get insufficient_evidence fallback."""
        product_query = "Does NovaDesk offer a dedicated SAP ERP connector with custom OAuth scopes?"
        assert is_clearly_out_of_scope(product_query) is False

        mock_retriever = MagicMock()
        mock_retriever.retrieve.return_value = [
            {
                "id": "int_1",
                "content": "Open Workspace Settings to check integrations.",
                "metadata": {"source": "integrations_faq.md"},
                "distance": 0.72,  # Above 0.45 threshold
            }
        ]
        monkeypatch.setattr("services.ticket_service.get_hybrid_retriever", lambda: mock_retriever)

        res = execute_rag_pipeline(email=product_query, urgency="medium", category="technical")
        assert res["response_strategy"] == "fallback"
        assert res["draft"] == FALLBACK_TEMPLATES["insufficient_evidence"]

    def test_ambiguous_message_returns_clarification_fallback(self):
        res = execute_rag_pipeline(email="help", urgency="medium", category="other")
        assert res["response_strategy"] == "fallback"
        assert res["draft"] == FALLBACK_TEMPLATES["ambiguous"]


# ===========================================================================
# 3. HONEST FALLBACK TEMPLATES
# ===========================================================================

class TestFallbackResponseHonesty:
    def test_all_fallback_purposes_exist_and_avoid_unsupported_promises(self):
        required_keys = {"insufficient_evidence", "ambiguous", "out_of_scope", "generation_failure"}
        assert required_keys.issubset(set(FALLBACK_TEMPLATES.keys()))

        forbidden_promises = [
            "member of our support team will",
            "assist you directly",
            "specialist has been assigned",
            "investigation has started",
            "support team has been notified",
            "refund has been initiated",
            "issue has been resolved",
            "glad to assist as soon as",
            "happy to assist you",
        ]

        for key, template in FALLBACK_TEMPLATES.items():
            lower = template.lower()
            for phrase in forbidden_promises:
                assert phrase not in lower, f"Template '{key}' contains forbidden promise: '{phrase}'"
            assert "password" in lower, f"Template '{key}' should preserve sensitive credential warning"


# ===========================================================================
# 4. SAFETY-CONSTRAINED DIAGNOSTICS & PRIVACY
# ===========================================================================

class TestSafetyDiagnostics:
    def test_inspect_distinguishes_rejection_categories(self):
        is_ok, diag, _ = inspect_safety_constrained_draft("")
        assert (is_ok, diag) == (False, "empty_or_malformed_response")

        is_ok, diag, _ = inspect_safety_constrained_draft(
            "Thank you for contacting us. Please reply with your password and OTP right away."
        )
        assert (is_ok, diag) == (False, "safety_validation_rejection")

        is_ok, diag, _ = inspect_safety_constrained_draft(
            "Thank you for contacting NovaDesk. Our security team has received this and an investigation has started."
        )
        assert (is_ok, diag) == (False, "unsupported_operational_claim")

        is_ok, diag, _ = inspect_safety_constrained_draft(
            "Thank you for contacting NovaDesk Support. Your report has been prioritized and marked for specialist review."
        )
        assert (is_ok, diag) == (True, None)

    def test_generator_distinguishes_timeout_connection_and_malformed_with_privacy(self, monkeypatch, caplog):
        gen = SupportResponseGenerator(model_name="llama3.2:3b")
        secret_msg = "My password is UltraSecretPassword99! and my account was hacked."

        with caplog.at_level(logging.WARNING):
            # 1. Timeout
            monkeypatch.setattr(
                "rag.response_generator.httpx.post",
                MagicMock(side_effect=httpx.ReadTimeout("Timed out")),
            )
            assert gen.generate_constrained_acknowledgment(secret_msg, "security_incident") is None
            assert gen.last_constrained_diagnostic[0] == "llm_timeout"

            # 2. Connection failure
            monkeypatch.setattr(
                "rag.response_generator.httpx.post",
                MagicMock(side_effect=httpx.ConnectError("Refused")),
            )
            assert gen.generate_constrained_acknowledgment(secret_msg, "security_incident") is None
            assert gen.last_constrained_diagnostic[0] == "connection_failure"

            # 3. Empty/malformed response
            bad_resp = MagicMock()
            bad_resp.raise_for_status.return_value = None
            bad_resp.json.return_value = {"message": {"content": "   "}}
            monkeypatch.setattr("rag.response_generator.httpx.post", MagicMock(return_value=bad_resp))
            assert gen.generate_constrained_acknowledgment(secret_msg, "security_incident") is None
            assert gen.last_constrained_diagnostic[0] == "empty_or_malformed_response"

        assert "UltraSecretPassword99!" not in caplog.text
        assert "llm_timeout" in caplog.text
        assert "connection_failure" in caplog.text
        assert "empty_or_malformed_response" in caplog.text


# ===========================================================================
# 5. REJECTED RESPONSE RECOVERY
# ===========================================================================

class TestRejectedResponseRecovery:
    def test_rejected_ticket_can_be_requeued_preserving_draft_and_escalation(self):
        ticket = Ticket(
            id=901,
            email="Production is down for everyone!",
            category="technical",
            urgency="high",
            sentiment="negative",
            base_priority=30,
            review_status="rejected",
            reviewed_response=None,
            queue_status="completed",
            ai_draft="Rejected draft text preserved until replacement",
            rag_status="draft_generated",
            requires_escalation=True,
            escalation_reason="critical_outage",
            response_strategy="safety_constrained",
            draft_origin="template",
            status="open",
            attempts=1,
            max_attempts=3,
        )

        fake_db = MagicMock()
        fake_db.get.return_value = ticket
        main.app.dependency_overrides[main.get_db] = lambda: fake_db

        try:
            # First request queues rejected ticket for background regeneration
            res1 = client.post("/tickets/901/generate-draft")
            assert res1.status_code == 200
            data1 = res1.json()
            assert data1["queue_status"] == "queued"
            assert data1["review_status"] == "pending"
            assert data1["draft"] == "Rejected draft text preserved until replacement"
            assert data1["requires_escalation"] is True
            assert data1["escalation_reason"] == "critical_outage"
            assert ticket.status == "open"
            assert ticket.ai_draft == "Rejected draft text preserved until replacement"
            fake_db.commit.assert_called_once()

            # Duplicate active request while queued must NOT commit or reset
            res2 = client.post("/tickets/901/generate-draft")
            assert res2.status_code == 200
            assert "currently queued or being processed" in res2.json()["message"]
            fake_db.commit.assert_called_once()

            # Reviewing while regeneration is queued/processing is blocked (409)
            res_rev = client.patch("/tickets/901/review", json={"action": "approve"})
            assert res_rev.status_code == 409

        finally:
            main.app.dependency_overrides.pop(main.get_db, None)

    def test_approved_ticket_cannot_be_overwritten_by_regeneration(self):
        ticket = Ticket(
            id=902,
            email="How do I download my invoice?",
            category="billing",
            urgency="low",
            review_status="approved",
            reviewed_response="Approved answer",
            queue_status="completed",
            ai_draft="Original draft",
        )
        fake_db = MagicMock()
        fake_db.get.return_value = ticket
        main.app.dependency_overrides[main.get_db] = lambda: fake_db

        try:
            res = client.post("/tickets/902/generate-draft")
            assert res.status_code == 409
            fake_db.commit.assert_not_called()
        finally:
            main.app.dependency_overrides.pop(main.get_db, None)


# ===========================================================================
# 6. DASHBOARD STATUS BANNERS
# ===========================================================================

class TestDashboardStatusBanners:
    def test_preparation_banner_depends_on_queue_and_review_status(self):
        lvl, msg = format_ticket_preparation_banner("queued", "pending", attempts=0, max_attempts=3)
        assert lvl == "info"
        assert "Waiting for automatic response preparation" in msg

        lvl, msg = format_ticket_preparation_banner("processing", "pending", attempts=1, max_attempts=3)
        assert lvl == "warning"
        assert "Preparing response" in msg

        lvl, msg = format_ticket_preparation_banner("completed", "pending")
        assert lvl == "success"
        assert "Response draft ready for agent review" in msg

        lvl, msg = format_ticket_preparation_banner("completed", "approved")
        assert lvl == "success"
        assert "Response approved by an agent" in msg

        lvl, msg = format_ticket_preparation_banner("completed", "rejected")
        assert lvl == "warning"
        assert "Response rejected by an agent" in msg

        lvl, msg = format_ticket_preparation_banner("failed", "pending", attempts=3, max_attempts=3, last_error="Timeout")
        assert lvl == "error"
        assert "Response preparation failed" in msg


# ===========================================================================
# 7. OFFLINE EMBEDDING MODEL INITIALIZATION
# ===========================================================================

class TestOfflineEmbeddingInitialization:
    def test_is_model_cached_locally_checks_snapshot_and_incomplete_blobs(self, tmp_path):
        hub_dir = tmp_path / "hub"
        repo = hub_dir / "models--sentence-transformers--all-MiniLM-L6-v2"
        snap = repo / "snapshots" / "abc123"
        blobs = repo / "blobs"
        refs = repo / "refs"
        snap.mkdir(parents=True)
        blobs.mkdir(parents=True)
        refs.mkdir(parents=True)
        (refs / "main").write_text("abc123", encoding="utf-8")

        # Missing config/weights -> False
        assert is_model_cached_locally("sentence-transformers/all-MiniLM-L6-v2", cache_dir=str(hub_dir)) is False

        # Valid config + weights -> True
        (snap / "config.json").write_text("{}", encoding="utf-8")
        (snap / "model.safetensors").write_bytes(b"weights")
        assert is_model_cached_locally("sentence-transformers/all-MiniLM-L6-v2", cache_dir=str(hub_dir)) is True

        # Incomplete blob present -> False
        (blobs / "deadbeef.incomplete").write_bytes(b"partial")
        assert is_model_cached_locally("sentence-transformers/all-MiniLM-L6-v2", cache_dir=str(hub_dir)) is False

    def test_embedder_uses_local_files_only_when_cached_and_falls_back_when_uncached(self, monkeypatch):
        calls = []

        class StubSentenceTransformer:
            def __init__(self, model_name, device="cpu", local_files_only=False):
                calls.append({"model_name": model_name, "device": device, "local_files_only": local_files_only})

        monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
        monkeypatch.setattr("rag.embeddings.SentenceTransformer", StubSentenceTransformer)

        # Case 1: Cached -> local_files_only=True
        monkeypatch.setattr("rag.embeddings.is_model_cached_locally", lambda m: True)
        FAQEmbedder()
        assert calls[-1]["local_files_only"] is True

        # Case 2: Uncached -> downloads online (local_files_only=False)
        monkeypatch.setattr("rag.embeddings.is_model_cached_locally", lambda m: False)
        FAQEmbedder()
        assert calls[-1]["local_files_only"] is False
