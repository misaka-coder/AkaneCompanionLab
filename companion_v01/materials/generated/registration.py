from __future__ import annotations

from pathlib import Path
from typing import Any
import hashlib
import mimetypes
import os
import time
from companion_v01.conversation.private.scope import private_asset_scope
from companion_v01.materials.generated.contracts import REGISTERED_ARTIFACT_FORMATS, _GENERIC_ARTIFACT_FORMAT_RE


class GeneratedFileRegistrationMixin:
    """Register managed output files and their existing provenance/version records."""

    @private_asset_scope
    def allocate_output_path(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        title: str,
        output_format: str,
        timestamp: int | None = None,
        allow_generic_format: bool = False,
    ) -> Path:
        """Reserve a safe path inside GeneratedFileStore-managed output storage."""
        normalized_format = str(output_format or "").strip().lower().lstrip(".")
        if normalized_format not in REGISTERED_ARTIFACT_FORMATS and not (
            allow_generic_format and _GENERIC_ARTIFACT_FORMAT_RE.fullmatch(normalized_format)
        ):
            raise ValueError("generated output format is invalid")
        return self._build_output_path(
            profile_user_id=profile_user_id,
            session_id=session_id,
            title=title,
            output_format=normalized_format,
            timestamp=int(timestamp or time.time()),
        )

    @private_asset_scope
    def register_workspace_artifact(
        self,
        *,
        source: Path,
        root: Path,
        profile_user_id: str,
        session_id: str,
        created_by_tool: str,
        timestamp: int,
        source_ids=None,
        max_bytes: int = 256 * 1024 * 1024,
    ) -> dict[str, Any]:
        """Copy authorized workspace bytes into the ordinary artifact store unchanged."""
        source, root = Path(source).absolute(), Path(root).resolve(strict=True)
        resolved = source.resolve(strict=True)
        resolved.relative_to(root)
        if resolved != source or not resolved.is_file():
            raise ValueError("artifact_source_not_regular")
        if resolved.stat().st_size <= 0:
            raise ValueError("artifact_source_empty")
        extension = source.suffix.lstrip(".").lower()
        if not _GENERIC_ARTIFACT_FORMAT_RE.fullmatch(extension):
            raise ValueError("artifact_source_extension_unsupported")
        target = self.allocate_output_path(
            profile_user_id=profile_user_id,
            session_id=session_id,
            title=source.stem,
            output_format=extension,
            timestamp=timestamp,
            allow_generic_format=True,
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        created = False
        try:
            with source.open("rb") as original, target.open("xb") as copied:
                created = True
                before = os.fstat(original.fileno())
                while chunk := original.read(1024 * 1024):
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError("artifact_source_too_large")
                    copied.write(chunk)
                    digest.update(chunk)
                after = os.fstat(original.fileno())
                current = source.stat()
                fingerprint = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
                if fingerprint(before) != fingerprint(after) or fingerprint(after) != fingerprint(current):
                    raise ValueError("artifact_source_changed")
            generated = self.register_generated_artifact(
                profile_user_id=profile_user_id,
                session_id=session_id,
                output_path=target,
                output_title=source.stem,
                output_format=extension,
                mime_type=mimetypes.guess_type(source.name)[0] or "application/octet-stream",
                content_card={"sha256": digest.hexdigest()},
                summary=f"Workspace artifact: {source.name}",
                created_by_tool=created_by_tool,
                source_ids=source_ids,
                timestamp=timestamp,
                send_to_user=False,
                allow_generic_format=True,
            )
            return {**generated, "sha256": digest.hexdigest()}
        except Exception:
            if created:
                target.unlink(missing_ok=True)
            raise

    @private_asset_scope
    def register_generated_artifact(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        output_path: Path,
        output_title: str,
        output_format: str,
        mime_type: str,
        content_card: dict[str, Any],
        summary: str,
        created_by_tool: str,
        source_ids: list[str] | tuple[str, ...] | None = None,
        send_to_user: bool = False,
        timestamp: int | None = None,
        allow_generic_format: bool = False,
        revision_of: str = "",
        generated_id: str = "",
    ) -> dict[str, Any]:
        """Register a non-empty artifact already rendered into managed output storage."""
        target = Path(output_path)
        if not self.is_managed_storage_path(target):
            raise RuntimeError("generated artifact is outside managed output storage")
        if not target.is_file():
            raise RuntimeError("generated artifact was not created")
        file_size = target.stat().st_size
        if file_size <= 0:
            raise RuntimeError("generated artifact is empty")
        normalized_format = str(output_format or target.suffix).strip().lower().lstrip(".")
        if normalized_format not in REGISTERED_ARTIFACT_FORMATS and not (
            allow_generic_format and _GENERIC_ARTIFACT_FORMAT_RE.fullmatch(normalized_format)
        ):
            raise RuntimeError("generated artifact format is unsupported")
        if target.suffix.lower() != f".{normalized_format}":
            raise RuntimeError("generated artifact format does not match its file extension")
        parent = None
        if revision_of:
            parent = self.resolve_generated_artifact(
                profile_user_id=profile_user_id,
                session_id=session_id,
                target=revision_of,
            )
            if parent is None:
                raise RuntimeError("generated_artifact_revision_source_unavailable")
        provenance = list(source_ids or ())
        if parent:
            for source_id in [parent["generated_id"], *list(parent.get("source_ids") or ())]:
                if source_id not in provenance:
                    provenance.append(source_id)
        generated = self.store.add_generated_file(
            profile_user_id=profile_user_id,
            session_id=session_id,
            output_title=str(output_title or target.stem).strip(),
            output_format=normalized_format,
            storage_relpath=self._storage_relpath(target),
            mime_type=str(mime_type or "application/octet-stream").strip(),
            file_ext=normalized_format,
            file_size=file_size,
            source_ids=provenance,
            content_card=content_card if isinstance(content_card, dict) else {},
            summary=str(summary or "").strip(),
            created_by_tool=str(created_by_tool or "").strip(),
            version_of_generated_id=str(parent.get("generated_id") or "") if parent else "",
            version_no=int(parent.get("version_no") or 1) + 1 if parent else 1,
            delivery_status="pending" if send_to_user else "not_requested",
            timestamp=timestamp,
            generated_id=generated_id,
        )
        generated["absolute_path"] = str(self.absolute_path(generated))
        return generated
