"""Chat history for the SQL agent, kept in SQLite so a restart does not forget the conversation.

Stored in the state DB (PLANZ_STATE_DB) next to plans and traces. Only the last keep_per_conversation turns
are kept per conversation. Answers are HTML; the history given to the model is plain text, cut short, so
follow-up questions stay cheap.
"""
import html
import logging
import re
import threading
from datetime import datetime, timezone
from typing import Dict, List, Optional

from modules.services.state_store import _connect, state_db_path

logger = logging.getLogger(__name__)

_TAGS = re.compile(r"<[^>]+>")
_COLUMNS = ("id", "conversation_id", "created_at", "user_message", "bot_response", "query", "question_type")


def _plain(text: str, max_chars: int) -> str:
    text = " ".join(html.unescape(_TAGS.sub(" ", text or "")).split())
    return text if len(text) <= max_chars else text[:max_chars].rstrip() + " [...]"


class ConversationMemory:
    def __init__(self, path: str | None = None, keep_per_conversation: int = 50):
        self.path = path or state_db_path()
        self.keep = keep_per_conversation
        self._lock = threading.Lock()
        self._conn = _connect(self.path)
        with self._conn:
            self._conn.execute("""CREATE TABLE IF NOT EXISTS chat_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL, created_at TEXT NOT NULL,
                user_message TEXT NOT NULL, bot_response TEXT NOT NULL, query TEXT, question_type TEXT)""")
            self._conn.execute("CREATE INDEX IF NOT EXISTS chat_turns_conv ON chat_turns (conversation_id, id)")

    def add_interaction(self, conversation_id: str, user_message: str, bot_response: str,
                        query: Optional[str] = None, question_type: Optional[str] = None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO chat_turns (conversation_id, created_at, user_message, bot_response, query, question_type)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (conversation_id, datetime.now(timezone.utc).isoformat(timespec="seconds"), user_message,
                 bot_response or "", query, question_type))
            self._conn.execute(
                "DELETE FROM chat_turns WHERE conversation_id = ? AND id NOT IN "
                "(SELECT id FROM chat_turns WHERE conversation_id = ? ORDER BY id DESC LIMIT ?)",
                (conversation_id, conversation_id, self.keep))

    def get_conversation_history(self, conversation_id: str, limit: int = 5) -> List[Dict]:
        """The last `limit` turns, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {', '.join(_COLUMNS)} FROM chat_turns WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
                (conversation_id, limit)).fetchall()
        return [dict(zip(_COLUMNS, r)) for r in reversed(rows)]

    def get_formatted_history(self, conversation_id: str, limit: int = 5, max_answer_chars: int = 300) -> str:
        """History as plain text for the model; answers without HTML and cut to max_answer_chars."""
        lines = []
        for turn in self.get_conversation_history(conversation_id, limit):
            lines.append(f"User: {turn['user_message']}")
            lines.append(f"Assistant: {_plain(turn['bot_response'], max_answer_chars)}")
        return "\n".join(lines)
