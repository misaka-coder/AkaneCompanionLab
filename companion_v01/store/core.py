"""MemoryStore facade, shared connection lifecycle and reset coordination."""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from .attachments import AttachmentStoreMixin
from .collaboration import CollaborationStore
from .branches import BranchStoreMixin
from .eval_turns import EvalTurnStoreMixin
from .generated_files import GeneratedFileStoreMixin
from .goals import GoalStoreMixin
from .questions import QuestionStoreMixin
from .initiative import InitiativeStoreMixin
from .legacy_summaries import LegacySummaryStoreMixin
from .messages import MessageStoreMixin
from .memory_notes import MemoryNoteStoreMixin
from .music_timeline import MusicTimelineStoreMixin
from .personas import PersonaStoreMixin
from .reminders import ReminderStoreMixin
from .schema import initialize_schema
from .sessions import SessionStoreMixin
from .vision import VisionStoreMixin
from .workspaces import WorkspaceStoreMixin


class MemoryStore(
    BranchStoreMixin,
    MemoryNoteStoreMixin,
    SessionStoreMixin,
    MessageStoreMixin,
    LegacySummaryStoreMixin,
    EvalTurnStoreMixin,
    ReminderStoreMixin,
    AttachmentStoreMixin,
    GeneratedFileStoreMixin,
    GoalStoreMixin,
    QuestionStoreMixin,
    InitiativeStoreMixin,
    MusicTimelineStoreMixin,
    WorkspaceStoreMixin,
    PersonaStoreMixin,
    VisionStoreMixin,
):
    """Host SQLite persistence assembled from domain-specific store mixins."""

    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.base_dir / "akane_memory_v01.db"
        self.collaboration_store = CollaborationStore(self.db_path)
        self._attachment_inbox_write_lock = threading.Lock()
        self._workspace_file_write_lock = threading.Lock()
        self._message_write_callback: Callable[[dict[str, Any]], None] | None = None
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 30000")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            initialize_schema(conn)
            self._purge_expired_attachment_sources(conn)

    def reset(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM memory_note_outbox")
            conn.execute("DELETE FROM chat_messages")
            conn.execute("DELETE FROM memory_summaries")
            conn.execute("DELETE FROM memory_semantic_summaries")
            conn.execute("DELETE FROM eval_turns")
            conn.execute("DELETE FROM chat_sessions")
            conn.execute("DELETE FROM reminders")
            conn.execute("DELETE FROM vision_observations")
            conn.execute("DELETE FROM persona_cards")
            conn.execute("DELETE FROM persona_events")
            conn.execute("DELETE FROM persona_session_states")
            conn.execute("DELETE FROM attachment_inbox_private_sources")
            conn.execute("DELETE FROM attachment_inbox_items")
            conn.execute("DELETE FROM workspace_file_states")
            conn.execute("DELETE FROM desktop_music_timelines")
