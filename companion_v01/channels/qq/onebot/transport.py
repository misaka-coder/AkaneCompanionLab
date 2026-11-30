"""Bot-bound HTTP transport for the small OneBot action surface Akane uses."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import math
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import requests
from channelcore_onebot import OutboundActionResult, action_failure, normalize_action_response

from companion_v01.channels.qq.onebot.model_actions import MODEL_ONEBOT_ACTION_METHODS
from companion_v01.host.security.deployment import QQChannelRuntimeConfig
from companion_v01.agent.controls.cancellation import cancellation_requested

ONEBOT_ACTION_METHODS = {
    "get_login_info": "GET",
    "get_status": "GET",
    "get_msg": "POST",
    "get_group_member_info": "POST",
    "get_image": "POST",
    "get_file": "POST",
    "send_private_msg": "POST",
    "send_group_msg": "POST",
    "upload_private_file": "POST",
    "upload_group_file": "POST",
    "upload_file_stream": "POST",
    **MODEL_ONEBOT_ACTION_METHODS,
}

ONEBOT_STREAM_UPLOAD_CHUNK_BYTES = 512 * 1024
ONEBOT_STREAM_UPLOAD_RETENTION_MS = 5 * 60 * 1000


@dataclass(frozen=True, slots=True)
class StagedOneBotFile:
    ok: bool
    code: str
    file_ref: str = field(default="", repr=False)
    public_reason: str = ""
    status: str = "failed"
    media_fallback_allowed: bool = False


class OneBotActionTransport:
    """A dedicated, non-proxying session bound to one configured Bot origin."""

    def __init__(self, channel_config: QQChannelRuntimeConfig, *, session: requests.Session | None = None) -> None:
        self._config = channel_config
        self._base_url = _canonical_base_url(channel_config.onebot_http_url)
        self._injected_session = session
        self._thread_local = threading.local()
        if self._injected_session is not None:
            self._injected_session.trust_env = False

    def call(
        self, action: str, payload: dict[str, Any] | None = None, *, timeout: float = 20.0
    ) -> OutboundActionResult:
        response = self._request_json(action, payload, timeout=timeout)
        if isinstance(response, OutboundActionResult):
            return response
        body, http_status = response
        clean_action = str(action or "").strip().lstrip("/")
        normalized = _normalize_response(
            clean_action, body, http_status=http_status, media_write=_is_media_write(clean_action, payload)
        )
        raw_data = body.get("data") if normalized.ok and isinstance(body, dict) else None
        if clean_action in MODEL_ONEBOT_ACTION_METHODS and isinstance(raw_data, list):
            # Several NapCat read APIs return a top-level array.  channelcore's
            # general acknowledgement type is mapping-shaped, so retain the
            # complete array under an explicit key instead of silently losing it.
            return OutboundActionResult(
                True,
                normalized.status,
                normalized.code,
                normalized.action,
                data={"items": raw_data},
                http_status=normalized.http_status,
            )
        return normalized

    def stage_file(
        self,
        file_path: str | Path,
        *,
        filename: str = "",
        chunk_bytes: int = ONEBOT_STREAM_UPLOAD_CHUNK_BYTES,
    ) -> StagedOneBotFile:
        """Copy one host-local file into NapCat without exposing either filesystem."""
        path = Path(file_path)
        try:
            resolved = path.resolve(strict=True)
            stat = resolved.stat()
        except OSError:
            return StagedOneBotFile(False, "file_not_found", public_reason="待发送文件不存在。")
        if not resolved.is_file() or stat.st_size <= 0:
            return StagedOneBotFile(False, "file_empty", public_reason="待发送文件为空。")

        safe_chunk_bytes = max(64 * 1024, min(2 * 1024 * 1024, int(chunk_bytes or 0)))
        total_chunks = max(1, math.ceil(stat.st_size / safe_chunk_bytes))
        digest = hashlib.sha256()
        with resolved.open("rb") as source:
            for chunk in iter(lambda: source.read(safe_chunk_bytes), b""):
                digest.update(chunk)

        stream_id = str(uuid4())
        safe_name = Path(str(filename or resolved.name).replace("\\", "/")).name or resolved.name
        with resolved.open("rb") as source:
            for chunk_index in range(total_chunks):
                chunk = source.read(safe_chunk_bytes)
                payload = {
                    "stream_id": stream_id,
                    "chunk_data": base64.b64encode(chunk).decode("ascii"),
                    "chunk_index": chunk_index,
                    "total_chunks": total_chunks,
                    "file_size": stat.st_size,
                    "expected_sha256": digest.hexdigest(),
                    "filename": safe_name,
                    "file_retention": ONEBOT_STREAM_UPLOAD_RETENTION_MS,
                }
                response = self._request_json("upload_file_stream", payload, timeout=60)
                if isinstance(response, OutboundActionResult):
                    return _staging_failure(response)
                body, http_status = response
                normalized = _normalize_response("upload_file_stream", body, http_status=http_status, media_write=True)
                if not normalized.ok:
                    return _staging_failure(normalized)

        response = self._request_json(
            "upload_file_stream",
            {"stream_id": stream_id, "is_complete": True},
            timeout=60,
        )
        if isinstance(response, OutboundActionResult):
            return _staging_failure(response)
        body, http_status = response
        normalized = _normalize_response("upload_file_stream", body, http_status=http_status, media_write=True)
        if not normalized.ok:
            return _staging_failure(normalized)
        data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else {}
        file_ref = str(data.get("file_path") or "").strip()
        if str(data.get("status") or "").strip() != "file_complete" or not file_ref:
            return StagedOneBotFile(
                False,
                "stream_upload_incomplete",
                public_reason="NapCat 文件接收未完成。",
                status="unknown",
            )
        return StagedOneBotFile(True, "ok", file_ref=file_ref, status="success")

    def _request_json(
        self,
        action: str,
        payload: dict[str, Any] | None,
        *,
        timeout: float,
    ) -> tuple[Any, int] | OutboundActionResult:
        clean_action = str(action or "").strip().lstrip("/")
        method = ONEBOT_ACTION_METHODS.get(clean_action)
        if method is None:
            return action_failure(clean_action or "unknown", "action_not_allowed", "不支持的 OneBot action。")
        if not self._base_url:
            return action_failure(clean_action, "invalid_base_url", "OneBot 服务地址配置无效。")
        if cancellation_requested():
            return action_failure(clean_action, "turn_scope_revoked", "本轮已撤销，未发送该请求。")
        try:
            response = self._session_for_current_thread().request(
                method,
                f"{self._base_url}/{clean_action}",
                json=dict(payload or {}) if method == "POST" else None,
                headers=self._config.onebot_headers(),
                timeout=timeout,
                allow_redirects=False,
            )
        except requests.ConnectTimeout:
            return action_failure(clean_action, "timeout", "连接 OneBot 超时，请求尚未发送。")
        except requests.Timeout:
            return _unknown_failure(clean_action, "timeout", "OneBot 请求超时，执行结果未知；请勿盲目重发。")
        except requests.RequestException:
            return _unknown_failure(clean_action, "connection_error", "OneBot 连接异常，执行结果未知；请确认 NapCat 端口可用，请勿盲目重发。")
        except Exception:
            return _unknown_failure(clean_action, "transport_error", "OneBot 请求异常，执行结果未知；请勿盲目重发。")

        http_status = int(getattr(response, "status_code", 200) or 0)
        if 300 <= http_status < 400:
            return _unknown_failure(clean_action, "redirect_rejected", "OneBot action 不允许重定向，执行结果未知。", http_status)
        if http_status in {401, 403}:
            return action_failure(clean_action, "auth_failed", "OneBot 鉴权失败，请检查访问令牌。", http_status)
        if not 200 <= http_status < 300:
            return _unknown_failure(clean_action, "http_error", "OneBot 返回了异常 HTTP 状态，执行结果未知。", http_status)
        try:
            body = response.json()
        except Exception:
            return _unknown_failure(clean_action, "invalid_json", "OneBot 返回格式无效，执行结果未知。", http_status)
        return body, http_status

    def _session_for_current_thread(self) -> requests.Session:
        if self._injected_session is not None:
            return self._injected_session
        session = getattr(self._thread_local, "session", None)
        if session is None:
            session = requests.Session()
            session.trust_env = False
            self._thread_local.session = session
        return session


def _unknown_failure(
    action: str, code: str, public_reason: str, http_status: int | None = None
) -> OutboundActionResult:
    return replace(action_failure(action, code, public_reason, http_status), status="unknown")


def _is_media_write(action: str, payload: dict[str, Any] | None) -> bool:
    if action in {"upload_private_file", "upload_group_file", "upload_file_stream"}:
        return True
    if action not in {"send_private_msg", "send_group_msg"}:
        return False
    message = (payload or {}).get("message")
    return isinstance(message, list) and any(
        isinstance(segment, dict) and segment.get("type") in {"image", "record", "video", "file"}
        for segment in message
    )


def _normalize_response(action: str, body: Any, *, http_status: int, media_write: bool) -> OutboundActionResult:
    result = normalize_action_response(action, body, http_status=http_status)
    if result.ok or not media_write:
        return result
    # Missing/malformed acknowledgement is not proof that the action failed.
    retcode = body.get("retcode") if isinstance(body, dict) else None
    nonzero_retcode = (type(retcode) is int and retcode != 0) or (
        isinstance(retcode, str) and retcode.isascii() and retcode.isdecimal() and bool(retcode.strip("0"))
    )
    if not isinstance(body, dict) or body.get("status") != "failed" or not nonzero_retcode:
        return replace(result, status="unknown")
    # A generic OneBot failure (including retcode 1200) does not prove that a
    # second send is safe. Only a known pre-send file-open rejection can change
    # representation. Never project the raw diagnostic, which may contain paths.
    prefixes = (
        "ENOENT: no such file or directory, open ",
        "ENOTDIR: not a directory, open ",
    )
    if any(
        isinstance(body.get(key), str) and body[key].startswith(prefixes)
        for key in ("message", "wording")
    ):
        return replace(result, data={"media_fallback_allowed": True})
    return replace(result, status="unknown")


def _staging_failure(result: OutboundActionResult) -> StagedOneBotFile:
    return StagedOneBotFile(
        False,
        result.code,
        public_reason=result.public_reason,
        status=result.status,
        media_fallback_allowed=result.data.get("media_fallback_allowed") is True,
    )


def _canonical_base_url(value: str) -> str:
    try:
        parsed = urlsplit(str(value or "").strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            return ""
        hostname = parsed.hostname
        if hostname.lower() == "localhost":
            hostname = "127.0.0.1"
        else:
            try:
                hostname = f"[{ipaddress.ip_address(hostname).compressed}]" if ":" in hostname else hostname
            except ValueError:
                hostname = hostname.lower()
        port = f":{parsed.port}" if parsed.port is not None else ""
        path = parsed.path.rstrip("/")
        return urlunsplit((parsed.scheme.lower(), f"{hostname}{port}", path, "", ""))
    except (TypeError, ValueError):
        return ""
