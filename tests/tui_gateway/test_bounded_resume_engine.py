"""Bounded context-engine preparation gates deferred Desktop history hydration."""

from __future__ import annotations

import threading

from agent.context_engine import ContextEngineError
from persistence.conversation.messages import ConversationRequest, NewMessage
from persistence.conversation.sessions import NewSession
from persistence_assembly import open_persistence, profile_scope
from tui_gateway import server


_LIMIT = 128
_ROW_COUNT = 135


def _stored_session(db, session_id="stored"):
    db.sessions.create(NewSession(session_id=session_id, source="desktop"))
    for index in range(_ROW_COUNT):
        db.messages.append(
            session_id,
            NewMessage(
                role="user" if index % 2 == 0 else "assistant",
                content=f"older-{index}",
                timestamp=float(index),
            ),
        )


def test_large_finished_turn_is_archived_instead_of_blocking_resume(tmp_path):
    with open_persistence(profile_scope(home=tmp_path), eager=True) as db:
        db.sessions.create(NewSession(session_id="chat", source="desktop"))
        db.messages.append("chat", NewMessage(role="user", content="normal request"))
        db.messages.append("chat", NewMessage(role="assistant", content="x" * (2**21)))
        db.messages.append(
            "chat",
            NewMessage(
                role="user", content="model changed", display_kind="model_switch"
            ),
        )
        assert not db.messages.read_conversation(
            "chat", ConversationRequest(recent_turn=True)
        )
        assert (
            db.messages.read_resume_conversations("chat").display[0].content
            == "normal request"
        )


def _setup(tmp_path, monkeypatch, engine):
    home = tmp_path / "work"
    home.mkdir()
    db = open_persistence(profile_scope(home=home), eager=True)
    _stored_session(db)
    events = []
    built = threading.Event()

    monkeypatch.setattr(
        server, "_profile_home", lambda profile: home if profile else None
    )
    monkeypatch.setattr(server, "_profile_session_db", lambda _home: (db, False))
    monkeypatch.setattr(server, "_profile_configured_cwd", lambda _home: str(tmp_path))
    monkeypatch.setattr(server, "_default_session_cwd", lambda: str(tmp_path))
    monkeypatch.setattr(
        server, "_bounded_resume_engine", lambda _home: engine, raising=False
    )
    monkeypatch.setattr(server, "_enable_gateway_prompts", lambda: None)
    monkeypatch.setattr(server, "_schedule_session_cap_enforcement", lambda: None)
    monkeypatch.setattr(server, "_maybe_schedule_auto_continue", lambda *args: None)
    monkeypatch.setattr(server, "_start_agent_build", lambda *args: built.set())
    monkeypatch.setattr(
        server, "_emit", lambda kind, sid, payload: events.append((kind, sid, payload))
    )
    monkeypatch.setattr("storage_limits.resolved_max_resume_messages", lambda: _LIMIT)
    return home, db, events, built


def _resume():
    return server.handle_request(
        {
            "id": "resume",
            "method": "session.resume",
            "params": {
                "session_id": "stored",
                "profile": "work",
                "source": "desktop",
                "defer_history": True,
                "omit_messages": True,
            },
        }
    )


def _history_event(events, sid, status):
    return any(
        kind == "session.resume_progress"
        and event_sid == sid
        and payload.get("phase") == "history"
        and payload.get("status") == status
        for kind, event_sid, payload in events
    )


def test_deferred_resume_waits_for_bounded_preparation_then_hydrates(
    tmp_path, monkeypatch
):
    entered = threading.Event()
    release = threading.Event()

    class Engine:
        name = "test-bounded-resume"

        def prepare_bounded_resume(
            self, session_id, *, persistence=None, progress=None, cancelled=None
        ):
            assert session_id == "stored"
            entered.set()
            assert release.wait(5)

    _, db, events, built = _setup(tmp_path, monkeypatch, Engine())
    sid = None
    try:
        response = _resume()
        assert "error" not in response, response
        sid = response["result"]["session_id"]
        assert entered.wait(5)
        session = server._sessions[sid]
        assert not session["resume_history_ready"].is_set()
        assert not _history_event(events, sid, "complete")
        blocked = server.handle_request(
            {
                "id": "send",
                "method": "prompt.submit",
                "params": {"session_id": sid, "text": "too early"},
            }
        )
        assert "Restoring memory" in blocked["error"]["message"]

        release.set()
        assert session["resume_history_ready"].wait(5)
        assert built.wait(5)
        assert [row["content"] for row in session["history"]] == [
            f"older-{_ROW_COUNT - 1}"
        ]
        assert _history_event(events, sid, "complete")

        display = db.messages.read_resume_conversations("stored").display
        assert len(display) == _ROW_COUNT
        assert any(message.content == "older-0" for message in display)
        assert db.sessions.get("stored") is not None
    finally:
        release.set()
        if sid is not None:
            server._sessions.pop(sid, None)
        db.close()


def test_bounded_resume_failure_surfaces_and_retry_restarts_preparation(
    tmp_path, monkeypatch
):
    release_failure = threading.Event()
    calls = []

    class Engine:
        name = "test-bounded-resume"

        def prepare_bounded_resume(
            self, session_id, *, persistence=None, progress=None, cancelled=None
        ):
            calls.append(session_id)
            if len(calls) == 1:
                assert release_failure.wait(5)
                raise ContextEngineError("bounded preparation failed")

    _, db, events, built = _setup(tmp_path, monkeypatch, Engine())
    first_sid = retry_sid = None
    try:
        first = _resume()
        assert "error" not in first, first
        first_sid = first["result"]["session_id"]
        failed_session = server._sessions[first_sid]
        release_failure.set()
        assert failed_session["resume_history_ready"].wait(5)
        assert _history_event(events, first_sid, "failed")
        assert "bounded preparation failed" in failed_session["resume_history_error"]
        assert first_sid not in server._sessions
        assert not _history_event(events, first_sid, "complete")

        retry = _resume()
        assert "error" not in retry, retry
        retry_sid = retry["result"]["session_id"]
        session = server._sessions[retry_sid]
        assert session["resume_history_ready"].wait(5)
        assert built.wait(5)
        assert calls == ["stored", "stored"]
        assert [row["content"] for row in session["history"]] == [
            f"older-{_ROW_COUNT - 1}"
        ]
        assert _history_event(events, retry_sid, "complete")
        assert db.sessions.get("stored") is not None
    finally:
        release_failure.set()
        for sid in (first_sid, retry_sid):
            if sid is not None:
                server._sessions.pop(sid, None)
        db.close()
