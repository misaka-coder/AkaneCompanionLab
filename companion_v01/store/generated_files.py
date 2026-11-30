"""Generated-file ledger, format/status rules and row conversion."""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any

from ..conversation.private.scope import private_asset_scope
from .json_utils import normalize_string_list, safe_json_loads

GENERATED_FILE_FORMAT_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_+-]{0,15}$")


class GeneratedFileStoreMixin:
    @private_asset_scope
    def begin_generated_delivery_projection(self, *, profile_user_id, session_id, generated_id,
                                            token, channel, delivery_mode):
        """Replace one bounded display observation, never a transport ledger."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM generated_files WHERE profile_user_id=? AND session_id=? AND generated_id=?",
                               (profile_user_id, session_id, generated_id)).fetchone()
            if row is None:
                return False
            card = safe_json_loads(row["content_card_json"], fallback={})
            card = card if isinstance(card, dict) else {}
            old = card.get("_delivery_projection") or {}
            old = old if isinstance(old, dict) else {}
            card["_delivery_projection"] = {
                "token": token, "channel": channel, "delivery_mode": delivery_mode,
                # A legacy display enum is not a successful transport leaf.
                "has_observed_success": bool(old.get("has_observed_success")),
                "leaves": {},
            }
            conn.execute("UPDATE generated_files SET delivery_status='unknown', content_card_json=? "
                         "WHERE profile_user_id=? AND session_id=? AND generated_id=?",
                         (json.dumps(card, ensure_ascii=False), profile_user_id, session_id, generated_id))
        return True

    @private_asset_scope
    def project_generated_delivery(self, *, profile_user_id, session_id, generated_id, token, status, leaves):
        """CAS the observation. Late success may add history, never replace current facts."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM generated_files WHERE profile_user_id=? AND session_id=? AND generated_id=?",
                               (profile_user_id, session_id, generated_id)).fetchone()
            if row is None:
                return False
            card = safe_json_loads(row["content_card_json"], fallback={})
            card = card if isinstance(card, dict) else {}
            projection = card.get("_delivery_projection") or {}
            if not isinstance(projection, dict) or not projection:
                return False  # No observation identity: do not guess a latest attempt.
            success = status == "sent" or "sent" in leaves.values()
            projection["has_observed_success"] = bool(projection.get("has_observed_success") or success)
            if projection.get("token") == token:
                previous_leaves = projection.get("leaves") or {}
                merged = {**previous_leaves, **leaves}
                for side, previous_status in previous_leaves.items():
                    if previous_status == "sent" or (previous_status == "unknown" and merged.get(side) == "failed"):
                        merged[side] = previous_status
                projection["leaves"] = merged
                states = set(merged.values())
                current_status = ("sent" if states == {"sent"} else "partial" if "sent" in states else
                                  "unknown" if "unknown" in states else status)
            else:
                current_status = row["delivery_status"]
            card["_delivery_projection"] = projection
            conn.execute("UPDATE generated_files SET delivery_status=?, content_card_json=? "
                         "WHERE profile_user_id=? AND session_id=? AND generated_id=?",
                         (current_status, json.dumps(card, ensure_ascii=False), profile_user_id, session_id, generated_id))
        return True

    @private_asset_scope
    def add_generated_file(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        output_title: str,
        output_format: str,
        storage_relpath: str,
        mime_type: str = "",
        file_ext: str = "",
        file_size: int = 0,
        source_ids: list[str] | tuple[str, ...] | set[str] | None = None,
        content_card: dict[str, Any] | None = None,
        summary: str = "",
        created_by_tool: str = "",
        version_of_generated_id: str = "",
        version_no: int = 1,
        status: str = "ready",
        delivery_status: str = "pending",
        timestamp: int | None = None,
        generated_id: str = "",
        generated_handle: str = "",
    ) -> dict[str, Any]:
        effective_ts = int(timestamp or time.time())
        normalized_id = str(generated_id or "").strip() or f"generated::{uuid.uuid4()}"
        normalized_format = self._normalize_generated_format(output_format or file_ext)
        normalized_ext = str(file_ext or "").strip().lower().lstrip(".")
        if not normalized_ext:
            normalized_ext = normalized_format
        public_card = dict(content_card) if isinstance(content_card, dict) else {}
        public_card.pop("_delivery_projection", None)
        payload = {
            "generated_id": normalized_id,
            "profile_user_id": str(profile_user_id),
            "session_id": str(session_id),
            "generated_handle": str(generated_handle or "").strip(),
            "sequence_no": 0,
            "status": self._normalize_generated_status(status),
            "output_title": str(output_title or "").strip(),
            "output_format": normalized_format,
            "mime_type": str(mime_type or "").strip(),
            "file_ext": normalized_ext,
            "file_size": max(0, int(file_size or 0)),
            "storage_relpath": str(storage_relpath or "").strip(),
            "source_ids_json": json.dumps(normalize_string_list(source_ids), ensure_ascii=False),
            "content_card_json": json.dumps(public_card, ensure_ascii=False),
            "summary": str(summary or "").strip(),
            "created_by_tool": str(created_by_tool or "").strip(),
            "version_of_generated_id": str(version_of_generated_id or "").strip(),
            "version_no": max(1, int(version_no or 1)),
            "delivery_status": str(delivery_status or "pending").strip().lower()[:32] or "pending",
            "created_at": effective_ts,
            "updated_at": effective_ts,
            "last_used_at": 0,
        }
        with self._attachment_inbox_write_lock, self._connect() as conn:
            # Reserve the SQLite writer before reading MAX, including callers
            # using other Store instances/processes (the Python lock is local).
            conn.execute("BEGIN IMMEDIATE")
            if not payload["generated_handle"]:
                row = conn.execute(
                    """
                    SELECT COALESCE(MAX(sequence_no), 0) AS max_seq
                    FROM generated_files
                    WHERE profile_user_id = ? AND session_id = ?
                    """,
                    (payload["profile_user_id"], payload["session_id"]),
                ).fetchone()
                sequence_no = int(row["max_seq"] or 0) + 1 if row else 1
                payload["sequence_no"] = sequence_no
                payload["generated_handle"] = f"gen_{sequence_no:03d}"
            else:
                payload["sequence_no"] = self._sequence_no_from_generated_handle(payload["generated_handle"])
            conn.execute(
                """
                INSERT INTO generated_files (
                    generated_id, profile_user_id, session_id, generated_handle, sequence_no,
                    status, output_title, output_format, mime_type, file_ext, file_size,
                    storage_relpath, source_ids_json, content_card_json, summary,
                    created_by_tool, version_of_generated_id, version_no, delivery_status,
                    created_at, updated_at, last_used_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload["generated_id"],
                    payload["profile_user_id"],
                    payload["session_id"],
                    payload["generated_handle"],
                    payload["sequence_no"],
                    payload["status"],
                    payload["output_title"],
                    payload["output_format"],
                    payload["mime_type"],
                    payload["file_ext"],
                    payload["file_size"],
                    payload["storage_relpath"],
                    payload["source_ids_json"],
                    payload["content_card_json"],
                    payload["summary"],
                    payload["created_by_tool"],
                    payload["version_of_generated_id"],
                    payload["version_no"],
                    payload["delivery_status"],
                    payload["created_at"],
                    payload["updated_at"],
                    payload["last_used_at"],
                ),
            )
        return self._row_to_generated_file(payload)

    @private_asset_scope
    def update_generated_file(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        generated_id: str,
        status: str | None = None,
        delivery_status: str | None = None,
        summary: str | None = None,
        content_card: dict[str, Any] | None = None,
        storage_relpath: str | None = None,
        file_size: int | None = None,
        last_used_at: int | None = None,
        updated_at: int | None = None,
    ) -> dict[str, Any] | None:
        normalized_id = str(generated_id or "").strip()
        if not normalized_id:
            return None
        fields: list[str] = []
        params: list[Any] = []
        if status is not None:
            fields.append("status = ?")
            params.append(self._normalize_generated_status(status))
        if delivery_status is not None:
            fields.append("delivery_status = ?")
            params.append(str(delivery_status or "").strip().lower()[:32] or "pending")
        if summary is not None:
            fields.append("summary = ?")
            params.append(str(summary or "").strip())
        if content_card is not None:
            fields.append("content_card_json = ?")
            params.append(json.dumps(content_card if isinstance(content_card, dict) else {}, ensure_ascii=False))
        if storage_relpath is not None:
            fields.append("storage_relpath = ?")
            params.append(str(storage_relpath or "").strip())
        if file_size is not None:
            fields.append("file_size = ?")
            params.append(max(0, int(file_size or 0)))
        if last_used_at is not None:
            fields.append("last_used_at = ?")
            params.append(max(0, int(last_used_at or 0)))
        fields.append("updated_at = ?")
        params.append(int(updated_at or time.time()))
        params.extend([str(profile_user_id), str(session_id), normalized_id])
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT * FROM generated_files
                WHERE profile_user_id = ? AND session_id = ? AND generated_id = ?
                LIMIT 1
                """,
                (str(profile_user_id), str(session_id), normalized_id),
            ).fetchone()
            if row is None:
                return None
            if content_card is not None or delivery_status is not None:
                # Content revisions do not own delivery observations. Keep the
                # private namespace atomically, never accept it from content.
                # An explicit non-observer status write owns a different scope:
                # retire the current token/leaves, retaining only success history.
                previous_card = safe_json_loads(row["content_card_json"], fallback={})
                previous_card = previous_card if isinstance(previous_card, dict) else {}
                if content_card is None:
                    card = dict(previous_card)
                else:
                    card = dict(content_card) if isinstance(content_card, dict) else {}
                card.pop("_delivery_projection", None)
                previous_projection = previous_card.get("_delivery_projection")
                if isinstance(previous_projection, dict) and previous_projection:
                    card["_delivery_projection"] = ({"has_observed_success": bool(
                        previous_projection.get("has_observed_success"))}
                        if delivery_status is not None else previous_projection)
                encoded_card = json.dumps(card, ensure_ascii=False)
                if content_card is not None:
                    params[fields.index("content_card_json = ?")] = encoded_card
                else:
                    fields.append("content_card_json = ?")
                    params.insert(len(params) - 3, encoded_card)
            conn.execute(
                f"""
                UPDATE generated_files
                SET {", ".join(fields)}
                WHERE profile_user_id = ? AND session_id = ? AND generated_id = ?
                """,
                tuple(params),
            )
            updated = conn.execute(
                """
                SELECT * FROM generated_files
                WHERE profile_user_id = ? AND session_id = ? AND generated_id = ?
                LIMIT 1
                """,
                (str(profile_user_id), str(session_id), normalized_id),
            ).fetchone()
        return self._row_to_generated_file(dict(updated)) if updated else None

    @private_asset_scope
    def get_generated_file(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        generated_id: str,
    ) -> dict[str, Any] | None:
        normalized_id = str(generated_id or "").strip()
        if not normalized_id:
            return None
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM generated_files
                WHERE profile_user_id = ? AND session_id = ? AND generated_id = ?
                LIMIT 1
                """,
                (str(profile_user_id), str(session_id), normalized_id),
            ).fetchone()
        return self._row_to_generated_file(dict(row)) if row else None

    @private_asset_scope
    def list_generated_files(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        statuses: list[str] | tuple[str, ...] | set[str] | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        normalized_statuses = self._normalize_generated_status_list(statuses)
        query = [
            """
            SELECT * FROM generated_files
            WHERE profile_user_id = ? AND session_id = ?
            """
        ]
        params: list[Any] = [str(profile_user_id), str(session_id)]
        if normalized_statuses:
            placeholders = ", ".join("?" for _ in normalized_statuses)
            query.append(f"AND status IN ({placeholders})")
            params.extend(normalized_statuses)
        query.append(
            """
            ORDER BY
                CASE WHEN last_used_at > 0 THEN last_used_at ELSE updated_at END DESC,
                updated_at DESC,
                created_at DESC
            LIMIT ?
            """
        )
        params.append(max(1, int(limit or 10)))
        with self._connect() as conn:
            rows = conn.execute("\n".join(query), tuple(params)).fetchall()
        return [self._row_to_generated_file(dict(row)) for row in rows]

    @private_asset_scope
    def find_generated_file(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        query: str,
        statuses: list[str] | tuple[str, ...] | set[str] | None = None,
    ) -> dict[str, Any] | None:
        matches = self.find_generated_file_matches(
            profile_user_id=profile_user_id,
            session_id=session_id,
            query=query,
            statuses=statuses,
            limit=12,
        )
        if not matches:
            return None
        best_rank = int(matches[0].get("_match_rank") or 99)
        if best_rank <= 2:
            return {key: value for key, value in matches[0].items() if key != "_match_rank"}
        top_matches = [item for item in matches if int(item.get("_match_rank") or 99) == best_rank]
        if len(top_matches) > 1:
            return None
        return {key: value for key, value in matches[0].items() if key != "_match_rank"}

    @private_asset_scope
    def find_generated_file_matches(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        query: str,
        statuses: list[str] | tuple[str, ...] | set[str] | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        normalized_query = str(query or "").strip()
        if not normalized_query:
            return []
        normalized_statuses = self._normalize_generated_status_list(statuses)
        clauses = ["profile_user_id = ?", "session_id = ?"]
        params: list[Any] = [str(profile_user_id), str(session_id)]
        if normalized_statuses:
            placeholders = ", ".join("?" for _ in normalized_statuses)
            clauses.append(f"status IN ({placeholders})")
            params.extend(normalized_statuses)
        lowered_query = normalized_query.lower()
        like_query = f"%{lowered_query}%"
        clauses.append(
            """
            (
                generated_id = ?
                OR LOWER(generated_id) = ?
                OR generated_handle = ?
                OR LOWER(generated_handle) = ?
                OR LOWER(output_title) = ?
                OR LOWER(output_title) LIKE ?
                OR LOWER(summary) LIKE ?
                OR CAST(sequence_no AS TEXT) = ?
            )
            """
        )
        params.extend(
            [
                normalized_query,
                lowered_query,
                normalized_query,
                lowered_query,
                lowered_query,
                like_query,
                like_query,
                normalized_query,
            ]
        )
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT *,
                    CASE
                        WHEN generated_id = ? OR LOWER(generated_id) = ? THEN 0
                        WHEN generated_handle = ? OR LOWER(generated_handle) = ? THEN 0
                        WHEN CAST(sequence_no AS TEXT) = ? THEN 1
                        WHEN LOWER(output_title) = ? THEN 2
                        WHEN LOWER(output_title) LIKE ? THEN 3
                        WHEN LOWER(summary) LIKE ? THEN 4
                        ELSE 5
                    END AS match_rank
                FROM generated_files
                WHERE {" AND ".join(clauses)}
                ORDER BY
                    match_rank ASC,
                    updated_at DESC,
                    created_at DESC
                LIMIT ?
                """,
                tuple(
                    [
                        normalized_query,
                        lowered_query,
                        normalized_query,
                        lowered_query,
                        normalized_query,
                        lowered_query,
                        like_query,
                        like_query,
                    ]
                    + params
                    + [max(1, int(limit or 10))]
                ),
            ).fetchall()
        output: list[dict[str, Any]] = []
        for row in rows:
            raw = dict(row)
            match_rank = int(raw.pop("match_rank", 99) or 99)
            item = self._row_to_generated_file(raw)
            item["_match_rank"] = match_rank
            output.append(item)
        return output

    def _row_to_generated_file(self, row: dict[str, Any]) -> dict[str, Any]:
        content_card = safe_json_loads(row.get("content_card_json"), fallback={})
        if not isinstance(content_card, dict):
            content_card = {}
        projection = content_card.pop("_delivery_projection", {})
        projection = projection if isinstance(projection, dict) and projection.get("token") else {}
        source_ids = safe_json_loads(row.get("source_ids_json"), fallback=[])
        if not isinstance(source_ids, list):
            source_ids = []
        return {
            "generated_id": str(row.get("generated_id") or ""),
            "profile_user_id": str(row.get("profile_user_id") or ""),
            "session_id": str(row.get("session_id") or ""),
            "generated_handle": str(row.get("generated_handle") or ""),
            "sequence_no": int(row.get("sequence_no", 0) or 0),
            "status": self._normalize_generated_status(row.get("status")),
            "output_title": str(row.get("output_title") or ""),
            "output_format": self._normalize_generated_format(row.get("output_format")),
            "mime_type": str(row.get("mime_type") or ""),
            "file_ext": str(row.get("file_ext") or ""),
            "file_size": int(row.get("file_size", 0) or 0),
            "storage_relpath": str(row.get("storage_relpath") or ""),
            "source_ids": [str(item or "").strip() for item in source_ids if str(item or "").strip()],
            "content_card": content_card,
            "delivery_projection": {key: projection[key] for key in
                ("channel", "delivery_mode", "has_observed_success", "leaves") if key in projection},
            "summary": str(row.get("summary") or ""),
            "created_by_tool": str(row.get("created_by_tool") or ""),
            "version_of_generated_id": str(row.get("version_of_generated_id") or ""),
            "version_no": int(row.get("version_no", 1) or 1),
            "delivery_status": str(row.get("delivery_status") or "pending"),
            "created_at": int(row.get("created_at", 0) or 0),
            "updated_at": int(row.get("updated_at", row.get("created_at", 0)) or 0),
            "last_used_at": int(row.get("last_used_at", 0) or 0),
        }

    def _normalize_generated_status(self, value: Any) -> str:
        normalized = str(value or "").strip().lower()
        aliases = {
            "done": "ready",
            "ok": "ready",
            "created": "ready",
            "error": "failed",
            "deleted": "removed",
            "cleared": "removed",
        }
        normalized = aliases.get(normalized, normalized)
        if normalized in {"ready", "failed", "removed"}:
            return normalized
        return "ready"

    def _normalize_generated_format(self, value: Any) -> str:
        normalized = str(value or "").strip().lower().lstrip(".")
        aliases = {
            "markdown": "md",
            "text": "txt",
            "plain": "txt",
            "word": "docx",
            "excel": "xlsx",
        }
        normalized = aliases.get(normalized, normalized)
        if normalized in {
            "txt",
            "md",
            "docx",
            "xlsx",
            "pdf",
            "json",
            "csv",
            "html",
            "srt",
            "vtt",
            "zip",
            "mp3",
            "wav",
            "flac",
            "m4a",
            "aac",
            "ogg",
            "opus",
            "png",
        }:
            return normalized
        # ExecutionResourceBridge validates generic artifact formats before
        # they reach the store.  The store must preserve that stable wire
        # value instead of silently turning a real .java/.py/.cpp file into
        # Markdown.  Keep the grammar deliberately filename-safe so direct
        # legacy callers still cannot smuggle paths or arbitrary labels into
        # generated-file metadata.
        if GENERATED_FILE_FORMAT_PATTERN.fullmatch(normalized):
            return normalized
        return "md"

    def _sequence_no_from_generated_handle(self, value: Any) -> int:
        text = str(value or "").strip()
        if "_" not in text:
            return 0
        try:
            return int(text.rsplit("_", 1)[-1])
        except ValueError:
            return 0

    def _normalize_generated_status_list(
        self,
        values: list[str] | tuple[str, ...] | set[str] | None,
    ) -> list[str]:
        normalized: list[str] = []
        for value in values or []:
            status = self._normalize_generated_status(value)
            if status not in normalized:
                normalized.append(status)
        return normalized
