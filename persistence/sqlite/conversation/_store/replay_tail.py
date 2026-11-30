"""Read the live turn kept by Core when a context engine restores the archive."""

from persistence.conversation.messages import (
    RECENT_TURN_MAX_BYTES,
    RECENT_TURN_MAX_ROWS,
)
from persistence.sqlite._holder import StoreHolder
from persistence.sqlite.conversation._store.core import _CONVERSATION_ROW_COLUMNS
from persistence.sqlite.conversation._store.sql_common import _in_one_read

_PAYLOAD_BYTES = " + ".join(
    f"COALESCE(length(CAST({column} AS BLOB)), 0)"
    for column in _CONVERSATION_ROW_COLUMNS.split(", ")
)
_TURN = """FROM messages WHERE session_id = ? AND active = 1 AND role != 'session_meta'
    AND id >= COALESCE((SELECT MAX(id) FROM messages WHERE session_id = ?
                        AND active = 1 AND role = 'user' AND COALESCE(_compressed_summary, 0) = 0
                        AND (display_kind IS NULL OR display_kind = 'steer')), 0)"""


def recent_turn_rows(holder: StoreHolder, session_id: str):
    """Read a whole recent turn or refuse; never cut a tool call away from its result."""

    def read(conn):
        args = (session_id, session_id)
        # Read lengths before payloads: a single inline image or tool reply can exceed the budget.
        rows = conn.execute(
            f"SELECT {_PAYLOAD_BYTES} {_TURN} ORDER BY id LIMIT ?",
            (*args, RECENT_TURN_MAX_ROWS + 1),
        ).fetchall()
        if (
            len(rows) > RECENT_TURN_MAX_ROWS
            or sum(row[0] for row in rows) > RECENT_TURN_MAX_BYTES
        ):
            terminal = conn.execute(
                f"SELECT role, tool_calls, length(content) {_TURN} "
                "AND (display_kind IS NULL OR display_kind = 'steer') ORDER BY id DESC LIMIT 1", args
            ).fetchone()
            if terminal and terminal[0] == "assistant" and terminal[1] in (None, "", "[]") and terminal[2]:
                return []  # This finished turn has no native work to continue; the engine keeps it.
            raise ValueError("The interrupted turn is too large to restore safely. Its transcript is intact; "
                             "finish or undo that turn before retrying.")
        return conn.execute(
            f"SELECT {_CONVERSATION_ROW_COLUMNS} {_TURN} ORDER BY id", args
        ).fetchall()

    return _in_one_read(holder, read)
