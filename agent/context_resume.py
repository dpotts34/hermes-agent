"""Restore a conversation without treating its entire transcript as working history."""

from agent.context_engine import ContextEngineError
from persistence.conversation.messages import ConversationRequest


class EngineReplay(list):
    """Gateway history whose archived prefix is owned by a named engine."""

    def __init__(self, history, engine_name):
        super().__init__(history)
        self.engine_name = engine_name


def supports_bounded_resume(engine):
    from agent.conversation_loop import _engine_overrides_hook

    return callable(
        getattr(engine, "prepare_bounded_resume", None)
    ) and _engine_overrides_hook(engine, "select_context")


def selected_resume_engine():
    """The configured engine opts in by implementing prepare_bounded_resume."""
    from agent.agent_init import _select_context_engine
    from hermes_cli.config import load_config_readonly

    engine = _select_context_engine(load_config_readonly())
    return engine if supports_bounded_resume(engine) else None


def restore_for_engine(
    engine, persistence, session_id, *, progress=None, cancelled=None
):
    """Fence the archive and the host's recent-turn replay to one transcript revision."""
    messages = persistence.messages
    before = messages.conversation_revision(session_id)
    engine.prepare_bounded_resume(
        session_id, persistence=persistence, progress=progress, cancelled=cancelled
    )
    if cancelled is not None and cancelled():
        raise ContextEngineError("Memory restore cancelled; reopen the chat to retry")
    try:
        recent = messages.read_conversation(
            session_id,
            ConversationRequest(
                repair_alternation=True, include_row_ids=True, recent_turn=True
            ),
        )
    except ValueError as exc:
        raise ContextEngineError(str(exc)) from exc
    if messages.conversation_revision(session_id) != before:
        raise ContextEngineError(
            "The chat changed while memory was restoring; reopen it to retry"
        )
    return [message.as_openai_message() for message in recent]


def require_restore_engine(agent, expected):
    """A missing or changed engine must never receive a reduced history silently."""
    engine = getattr(agent, "context_compressor", None)
    if getattr(engine, "name", None) != expected or not supports_bounded_resume(engine):
        raise ContextEngineError(
            "The configured memory engine changed during restore; reopen the chat to retry"
        )
    agent._archive_resume_engine = expected
