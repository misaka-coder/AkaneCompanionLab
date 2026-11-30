"""Original opaque workflow task assets and atomic file publication."""
from __future__ import annotations

import hashlib
import os
import re
import uuid
from pathlib import Path

from capcore_adapter_comfyui.execution import WorkflowExecutionAsset, normalize_workflow_asset_handle


_HOST_JOB_ID_RE = re.compile(r"^job_[a-f0-9]{32}$")


class WorkflowJobAssetStore:
    """Keep workflow bytes outside SQLite behind opaque job/asset identities."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def write(self, job_id: str, kind: str, asset: WorkflowExecutionAsset) -> None:
        target = self._path(job_id, kind, asset.handle)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            temporary.write_bytes(bytes(asset.data))
            os.replace(temporary, target)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def read(self, job_id: str, kind: str, handle: str) -> bytes | None:
        target = self._path(job_id, kind, handle)
        try:
            return target.read_bytes() if target.is_file() else None
        except OSError:
            return None

    def remove_inputs(self, job_id: str, handles: list[str]) -> None:
        self._remove(job_id, "input", handles)

    def remove_outputs(self, job_id: str, handles: list[str]) -> None:
        self._remove(job_id, "output", handles)

    def _remove(self, job_id: str, kind: str, handles: list[str]) -> None:
        for handle in handles:
            try:
                self._path(job_id, kind, handle).unlink(missing_ok=True)
            except OSError:
                pass

    def _path(self, job_id: str, kind: str, handle: str) -> Path:
        clean_job_id = str(job_id or "").strip()
        clean_kind = str(kind or "").strip().lower()
        normalized = normalize_workflow_asset_handle(handle)
        if not _HOST_JOB_ID_RE.fullmatch(clean_job_id) or clean_kind not in {"input", "output"} or not normalized.get("ok"):
            raise ValueError("workflow_job_asset_identity_invalid")
        digest = hashlib.sha256(str(normalized["handle"]).encode("utf-8")).hexdigest()
        return self.root / clean_job_id / clean_kind / digest
