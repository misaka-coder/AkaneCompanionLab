"""Shared plugin resources fixtures; resources are created only by explicit calls."""
from __future__ import annotations

from pathlib import Path
from companion_v01.store import MemoryStore
from companion_v01.materials.inbox.service import AttachmentInboxService
from companion_v01.materials.generated.service import GeneratedFileService


def services(root: Path):
    store = MemoryStore(root / "store")
    attachments = AttachmentInboxService(store=store, base_dir=root / "attachments")
    service = GeneratedFileService(base_dir=root / "generated", store=store, attachment_service=attachments)
    return store, attachments, service


def add_attachment(root, attachments):
    (root / "attachments").mkdir(exist_ok=True)
    source = root / "attachments" / "source.txt"
    source.write_bytes(b"original resource")
    item = attachments.create_pending(
        profile_user_id="owner",
        session_id="session",
        source="test",
        kind="file",
        origin_name="source.txt",
        file_ext="txt",
        mime_type="text/plain",
        storage_relpath="source.txt",
        file_size=source.stat().st_size,
    )
    return source, attachments.mark_ready(
        profile_user_id="owner", session_id="session", attachment_id=item["attachment_id"]
    )
