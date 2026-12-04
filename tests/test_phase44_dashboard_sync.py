"""
Phase 4.4 Focused Regression Tests — Dashboard Auto-Refresh Synchronization.

Tests:
1. Pure state helper logic (`resolve_preserved_ticket_selection`, `should_refresh_review_editor`):
   - Preserves selected ticket ID across refreshes.
   - Preserves unsaved agent edits during normal auto-refresh ticks.
   - Re-initializes review editor when a new draft text or new processing_completed_at arrives.
2. Live fragment verification in `dashboard/app.py`:
   - `All Tickets` uses `@st.fragment(run_every=refresh_interval if auto_refresh else None)`.
   - Zero `@st.cache_data` / `@st.cache_resource` stale caching on API reads.
3. End-to-end Streamlit AppTest simulation of `All Tickets`:
   - Preserves selection across refreshes.
   - Transitions cleanly across rejected -> queued -> processing -> completed.
   - Preserves previous draft during queued/processing and blocks duplicate regeneration clicks.
   - Updates category/urgency/priority/escalation warning and review editor on completion.
   - Preserves unsaved edits during unchanged refresh, then updates if a newer draft arrives.
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from streamlit.testing.v1 import AppTest

from dashboard.queue_helpers import (
    format_escalation_warning_banner,
    format_ticket_preparation_banner,
    resolve_preserved_ticket_selection,
    should_refresh_review_editor,
)


# ===========================================================================
# 1. PURE SYNCHRONIZATION HELPER TESTS
# ===========================================================================

class TestDashboardSyncHelpers:
    def test_resolve_preserved_ticket_selection(self):
        assert resolve_preserved_ticket_selection([10, 3, 5], 3) == 3
        assert resolve_preserved_ticket_selection([10, 5], 3) == 10
        assert resolve_preserved_ticket_selection([], 3) is None

    def test_preserve_unsaved_edits_during_normal_refresh(self):
        sig = ("Initial draft text", "2026-12-02T12:00:00Z")
        should_reset, new_sig = should_refresh_review_editor(
            cached_signature=sig,
            ai_draft="Initial draft text",
            processing_completed_at="2026-12-02T12:00:00Z",
            has_existing_input=True,
        )
        assert should_reset is False
        assert new_sig == sig

    def test_refresh_editor_when_new_regenerated_draft_text_arrives(self):
        old_sig = ("Old rejected draft", "2026-12-02T12:00:00Z")
        should_reset, new_sig = should_refresh_review_editor(
            cached_signature=old_sig,
            ai_draft="Freshly regenerated draft",
            processing_completed_at="2026-12-02T12:05:00Z",
            has_existing_input=True,
        )
        assert should_reset is True
        assert new_sig == ("Freshly regenerated draft", "2026-12-02T12:05:00Z")

    def test_refresh_editor_when_timestamp_updates_even_with_same_template_text(self):
        old_sig = ("Deterministic safety template", "2026-12-02T12:00:00Z")
        should_reset, new_sig = should_refresh_review_editor(
            cached_signature=old_sig,
            ai_draft="Deterministic safety template",
            processing_completed_at="2026-12-02T12:05:00Z",
            has_existing_input=True,
        )
        assert should_reset is True
        assert new_sig == ("Deterministic safety template", "2026-12-02T12:05:00Z")

    def test_initialize_editor_when_no_existing_input(self):
        should_reset, new_sig = should_refresh_review_editor(
            cached_signature=None,
            ai_draft="Generated draft",
            processing_completed_at="2026-12-02T12:00:00Z",
            has_existing_input=False,
        )
        assert should_reset is True
        assert new_sig == ("Generated draft", "2026-12-02T12:00:00Z")


# ===========================================================================
# 2. FRAGMENT & REFRESH CONFIGURATION CHECK
# ===========================================================================

def test_all_tickets_page_uses_auto_refresh_fragment():
    app_source = Path("dashboard/app.py").read_text(encoding="utf-8")
    assert "@st.fragment(run_every=refresh_interval if auto_refresh else None)" in app_source
    assert "def render_all_tickets_live_section():" in app_source
    assert "@st.cache_data" not in app_source
    assert "@st.cache_resource" not in app_source


# ===========================================================================
# 3. STREAMLIT APPTEST END-TO-END SYNCHRONIZATION SIMULATION
# ===========================================================================

def test_app_all_tickets_auto_refresh_synchronizes_regeneration(monkeypatch):
    """
    Simulate the full All Tickets UI lifecycle across refreshes:
    - Initial rejected ticket -> click Regenerate Response -> queued
    - Refresh during queued/processing -> preserves selection & previous draft, blocks duplicate click
    - Refresh on completed -> shows updated classification/priority/escalation & new draft in review box
    - Refresh with no backend changes -> preserves agent's unsaved edits in review box
    """
    state = {
        "tickets": {
            1: {
                "id": 1,
                "email": "Where can I download my invoice?",
                "category": "billing",
                "urgency": "low",
                "sentiment": "neutral",
                "base_priority": 10,
                "queue_status": "completed",
                "review_status": "approved",
                "reviewed_response": "Approved invoice guide.",
                "requires_escalation": False,
                "escalation_reason": None,
                "response_strategy": "standard_rag",
                "draft_origin": "llm",
                "ai_draft": "Approved invoice guide.",
                "rag_evidence": [],
                "status": "new",
                "attempts": 1,
                "max_attempts": 3,
                "processing_completed_at": "2026-12-02T10:00:00Z",
                "created_at": "2026-12-02T09:59:00Z",
            },
            3: {
                "id": 3,
                "email": "Our production service is completely down.",
                "category": "technical",
                "urgency": "medium",
                "sentiment": "negative",
                "base_priority": 20,
                "queue_status": "completed",
                "review_status": "rejected",
                "reviewed_response": None,
                "requires_escalation": False,
                "escalation_reason": None,
                "response_strategy": "fallback",
                "draft_origin": "template",
                "ai_draft": "Old rejected fallback draft",
                "rag_evidence": [],
                "status": "new",
                "attempts": 1,
                "max_attempts": 3,
                "processing_completed_at": "2026-12-02T10:01:00Z",
                "created_at": "2026-12-02T10:00:00Z",
            },
        },
        "regen_calls": 0,
    }

    class FakeResponse:
        def __init__(self, payload, status_code=200):
            self._payload = payload
            self.status_code = status_code

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method, url, **kwargs):
            if url.endswith("/tickets") and method == "GET":
                return FakeResponse({"total": 2, "tickets": [state["tickets"][3], state["tickets"][1]]})
            if url.endswith("/tickets/1") and method == "GET":
                return FakeResponse(state["tickets"][1])
            if url.endswith("/tickets/3") and method == "GET":
                return FakeResponse(state["tickets"][3])
            if url.endswith("/tickets/3/generate-draft") and method == "POST":
                state["regen_calls"] += 1
                t = state["tickets"][3]
                t["urgency"] = "high"
                t["base_priority"] = 30
                t["requires_escalation"] = True
                t["escalation_reason"] = "critical_outage"
                t["review_status"] = "pending"
                t["queue_status"] = "queued"
                t["attempts"] = 0
                return FakeResponse(t)
            return FakeResponse({"summary": {}, "active_items": []})

    monkeypatch.setattr("httpx.Client", FakeClient)

    app_path = Path(__file__).resolve().parent.parent / "dashboard" / "app.py"
    at = AppTest.from_file(app_path)
    at.run()

    # Switch to All Tickets page
    at.sidebar.radio[0].set_value("All Tickets").run()

    # Ticket #3 is first in the list; verify rejected state & Regenerate button
    assert at.session_state["selected_ticket_id"] == 3
    warning_texts = " ".join(w.value for w in at.warning)
    assert "Rejected" in warning_texts

    regen_buttons = [b for b in at.button if "Regenerate Response" in b.label]
    assert len(regen_buttons) == 1

    # Click Regenerate Response -> transitions to queued
    regen_buttons[0].click().run()
    assert state["regen_calls"] == 1
    assert at.session_state["selected_ticket_id"] == 3
    info_texts = " ".join(i.value for i in at.info)
    assert "Waiting for automatic response preparation" in info_texts
    # Previous draft preserved, duplicate button absent
    assert any("Old rejected fallback draft" in ta.value for ta in at.text_area)
    assert not any("Regenerate Response" in b.label for b in at.button)

    # Backend transitions to 'processing' -> simulate fragment/app refresh
    state["tickets"][3]["queue_status"] = "processing"
    state["tickets"][3]["attempts"] = 1
    at.run()
    assert at.session_state["selected_ticket_id"] == 3
    assert any("Preparing response" in w.value for w in at.warning)
    assert any("Old rejected fallback draft" in ta.value for ta in at.text_area)

    # Backend completes with new outage safety draft -> simulate auto-refresh
    new_draft = "Thank you for contacting NovaDesk Support. Marked for urgent technical review."
    state["tickets"][3]["queue_status"] = "completed"
    state["tickets"][3]["response_strategy"] = "safety_constrained"
    state["tickets"][3]["draft_origin"] = "template"
    state["tickets"][3]["ai_draft"] = new_draft
    state["tickets"][3]["processing_completed_at"] = "2026-12-02T10:02:00Z"
    at.run()

    assert at.session_state["selected_ticket_id"] == 3
    assert any("Response draft ready for agent review" in s.value for s in at.success)
    assert any("underlying service disruption" in e.value for e in at.error)
    assert at.session_state["review_input_3"] == new_draft

    # Agent edits the review textarea -> subsequent unchanged refresh preserves unsaved edits!
    review_box = [ta for ta in at.text_area if ta.key == "review_input_3"][0]
    review_box.set_value("Agent customized response text").run()
    assert at.session_state["review_input_3"] == "Agent customized response text"

    # Simulated periodic tick with unchanged backend draft preserves agent edits
    at.run()
    assert at.session_state["selected_ticket_id"] == 3
    assert at.session_state["review_input_3"] == "Agent customized response text"
