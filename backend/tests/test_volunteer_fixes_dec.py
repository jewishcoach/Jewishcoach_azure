"""
Dec 2026 volunteer test fixes: resume between stages, transition-screen stalls on the dashboard,
stage feedback, S15 closing, retyped request opener, glued-text artifacts.
"""

import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).parent.parent))

import app.models  # noqa: F401
from app.database import Base
from app.models import Conversation, Feedback, Message, User
from app.bsd_v2.stage_tool_triggers import stage_transition_on_resume
from app.services.journey_metrics import compute_journey

NOW = datetime(2026, 12, 20, 12, 0, 0)


def _ended(step, ready=True, **extra):
    return {"ux_version": 3, "current_step": step, **extra, "messages": [
        {"sender": "user", "content": "x"},
        {"sender": "coach", "content": "y", "internal_state": {"current_step": step, "stage_ready_to_complete": ready}}]}


def test_resume_after_pattern_opens_next_stage():
    assert stage_transition_on_resume(_ended("S8")) == (None, "discovery")
    assert stage_transition_on_resume(_ended("S11")) == (None, "kamaz")


def test_resume_inside_stage_stays_in_chat():
    assert stage_transition_on_resume(_ended("S8", ready=False)) == (None, None)
    assert stage_transition_on_resume(_ended("S5")) == (None, None)       # not a stage end
    assert stage_transition_on_resume({**_ended("S8"), "ux_version": 2}) == (None, None)


def test_resume_with_pending_intro_returns_it():
    intro = {"stage_id": "discovery", "questions": [{"id": "q1"}]}
    assert stage_transition_on_resume(_ended("S8", pending_stage_intro=intro)) == (intro, "discovery")


def _db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def test_dashboard_counts_stalls_on_transition_screen_and_feedback():
    db = _db()
    tag = uuid.uuid4().hex[:6]
    u = User(clerk_id=f"u{tag}", email=f"u{tag}@t.com", created_at=NOW - timedelta(days=5))
    db.add(u); db.commit()
    start = NOW - timedelta(days=3)
    between = Conversation(user_id=u.id, v2_state=_ended("S8"), created_at=start)
    inside = Conversation(user_id=u.id, v2_state=_ended("S8", ready=False), created_at=start)
    db.add_all([between, inside]); db.commit()
    for c in (between, inside):
        db.add(Message(conversation_id=c.id, role="user", content="פרטי", timestamp=start))
        db.add(Message(conversation_id=c.id, role="assistant", content="פרטי", timestamp=start + timedelta(seconds=5),
                       meta={"from": "S8", "phase": "S8"}))
    db.commit()
    last = db.query(Message).filter(Message.conversation_id == between.id, Message.role == "assistant").first()
    db.add(Feedback(message_id=last.id, score=-1, comment="ארוך מדי", category="stage:identification")); db.commit()

    out = compute_journey(db, days=30, now=NOW)
    s8 = next(s for s in out["steps"] if s["step"] == "S8")
    assert s8["stalled_here"] == 2 and s8["stalled_between_stages"] == 1
    kinds = {r["id"]: r["where"]["kind"] for r in out["conversations"]}
    assert kinds[between.id] == "stage_end" and kinds[inside.id] == "chat"
    fb = next(f for f in out["stage_feedback"] if f["stage_id"] == "identification")
    assert fb["down"] == 1 and fb["up"] == 0 and fb["comments"][0]["text"] == "ארוך מדי"


def test_s15_closes_after_closing_given_or_four_turns():
    from app.bsd_v2.single_agent_coach import _s15_close_now, _drop_trailing_questions
    st = {"current_step": "S15", "_s15_closing_given": True, "messages": []}
    assert _s15_close_now(st)
    assert _drop_trailing_questions("כל הכבוד על הדרך. מה תרצה לעשות עכשיו?") == "כל הכבוד על הדרך."


def test_retyped_request_opener_is_not_doubled():
    from app.bsd_v2.coaching_request import _difficulty
    assert _difficulty("אני מבקש להתאמן על הפחד ממריבות").startswith("הקושי להתמודד עם הפחד ממריבות")


def test_control_char_artifacts_removed():
    from app.bsd_v2.single_agent_coach import _sanitize_coach_message
    assert "\x0b" not in _sanitize_coach_message("שלך\x0bעכשיו")
    assert "שלך עכשיו" in _sanitize_coach_message("שלך\x0bעכשיו")


def test_stage_feedback_endpoint_owner_only_and_replaces(monkeypatch):
    from fastapi.testclient import TestClient
    from app.database import get_db
    from app.dependencies import get_current_user
    from app.limiter import limiter
    from app.main import app

    db = _db()
    tag = uuid.uuid4().hex[:6]
    me, other = User(clerk_id=f"m{tag}", email=f"m{tag}@t.com"), User(clerk_id=f"o{tag}", email=f"o{tag}@t.com")
    db.add_all([me, other]); db.commit()
    conv = Conversation(user_id=me.id, v2_state=_ended("S8")); db.add(conv); db.commit()
    db.add(Message(conversation_id=conv.id, role="assistant", content="x")); db.commit()
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(limiter, "enabled", False)
    try:
        c = TestClient(app)
        body = {"conversation_id": conv.id, "stage_id": "identification", "score": 1}
        app.dependency_overrides[get_current_user] = lambda: db.get(User, other.id)
        assert c.post("/api/feedback/stage", json=body).status_code == 404
        app.dependency_overrides[get_current_user] = lambda: db.get(User, me.id)
        assert c.post("/api/feedback/stage", json={**body, "stage_id": "nope"}).status_code == 400
        assert c.post("/api/feedback/stage", json=body).status_code == 200
        assert c.post("/api/feedback/stage", json={**body, "score": -1, "comment": " ארוך "}).status_code == 200
        rows = db.query(Feedback).filter(Feedback.category == "stage:identification").all()
        assert len(rows) == 1 and rows[0].score == -1 and rows[0].comment == "ארוך"
    finally:
        app.dependency_overrides.clear()
