"""MCP configuration fingerprints, tool records and discovery errors."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from capcore_adapter_mcp import McpToolRecord


CANONICAL_MCP_TRANSPORTS = ("stdio", "streamable_http")
STREAMABLE_HTTP_ALIASES = frozenset({"http", "streamablehttp", "streamable_http"})


def normalize_mcp_transport(value: Any) -> str:
    """Normalize an MCP transport string or alias to canonical form.

    Returns canonical 'stdio' or 'streamable_http' when recognized.
    Default, None, empty string, or whitespace-only normalize to 'stdio'.
    Explicit booleans, numbers or unknown strings are preserved in normalized
    lowercase form for caller verification, ensuring idempotence.
    """
    # 1. 缺省或空值：None、空串、纯空白按历史约定归一为默认的 'stdio'
    if value is None:
        return "stdio"
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return "stdio"
        normalized = stripped.lower().replace("-", "_")
    elif isinstance(value, bool):
        # 显式布尔值（如 False）必须保留自身值，不能因是假值而错误套用 stdio 默认值
        normalized = "true" if value else "false"
    else:
        # 显式数字（如 0）、集合等非字符串对象转为规范化小写文本
        text = str(value).strip()
        if not text:
            return "stdio"
        normalized = text.lower().replace("-", "_")

    # 2. 合法别名归一：http/streamablehttp/streamable-http 统一映射为 canonical 'streamable_http'
    if normalized in STREAMABLE_HTTP_ALIASES:
        return "streamable_http"
    if normalized == "stdio":
        return "stdio"
    # 3. 未知字符串保留规范化后的原始名称，确保 normalize(normalize(x)) == normalize(x) 幂等，
    #    供下游各边界显式判定并拒绝，严禁静默 fallback 到 stdio。
    return normalized


def is_supported_mcp_transport(transport: Any) -> bool:
    """Check whether a transport identifier is supported by Akane MCP."""
    return normalize_mcp_transport(transport) in CANONICAL_MCP_TRANSPORTS


def is_mcp_entrypoint_configured(config: Mapping[str, Any]) -> bool:
    """Check whether required entrypoint fields are present for the transport.

    注意：本函数只回答物理入口参数是否填写（stdio 检查 command，streamable_http 检查 url）。
    未知传输一律返回 False。下游调用方必须先显式检查不支持的传输，
    绝不能把 False 机械地理解为“用户没有配置所以可以随意降级或换其他传输”。
    """
    transport = normalize_mcp_transport(config.get("transport"))
    if transport == "stdio":
        command = config.get("command")
        return bool(isinstance(command, str) and command.strip())
    if transport == "streamable_http":
        url = config.get("url")
        return bool(isinstance(url, str) and url.strip())
    return False


def mcp_adapter_type_for_transport(transport: Any) -> str:
    """Return the adapter type identifier for an MCP transport.

    对于不支持的传输类型，显式抛出 ValueError，由调用边界转换为不可用状态，
    严禁生成空 adapter 或默认 fallback 为 stdio。
    """
    normalized = normalize_mcp_transport(transport)
    if normalized == "stdio":
        return "mcp_stdio"
    if normalized == "streamable_http":
        return "mcp_streamable_http"
    raise ValueError(f"unsupported_transport: {transport}")


def mcp_execution_location_for_transport(transport: Any) -> str:
    """Return the execution location (host or remote) for an MCP transport.

    未知的传输类型必须显式抛出 ValueError，严禁冒充 host 或伪造 unknown 字符串。
    """
    normalized = normalize_mcp_transport(transport)
    if normalized == "stdio":
        return "host"
    if normalized == "streamable_http":
        return "remote"
    raise ValueError(f"unsupported_transport: {transport}")


def _config_fingerprint(config: Mapping[str, Any]) -> str:
    stable = {key: config.get(key) for key in ("transport", "command", "args", "cwd", "env", "url", "headers")}
    stable["transport"] = normalize_mcp_transport(config.get("transport"))
    return hashlib.sha256(
        json.dumps(stable, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def _tool_record_from_config(tool: Mapping[str, Any]) -> McpToolRecord:
    return McpToolRecord(
        name=str(tool.get("name") or ""),
        description=str(tool.get("description") or ""),
        input_schema=tool.get("inputSchema"),
        output_schema=tool.get("outputSchema"),
        annotations=tool.get("annotations"),
        raw=dict(tool),
    )


def _catalog_fingerprint(tools) -> str:
    public = [
        {
            key: tool.get(key) or ("" if key in {"name", "description"} else {})
            for key in ("name", "description", "inputSchema", "outputSchema", "annotations")
        }
        for tool in tools
    ]
    return hashlib.sha256(
        json.dumps(sorted(public, key=lambda tool: tool["name"]), ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _catalog_config_fingerprints(server_id: str, *catalogs) -> frozenset[str]:
    """Recognize exact declarations and their actual persisted config projection.

    Config normalization owns display sanitization and schema normalization; it
    is not the complete MCP contract. Never guess equivalence by truncating a
    description here or drop it from the public contract fingerprint.
    """
    from companion_v01.capabilities.configuration.mcp_validation import normalize_mcp_tool_discovery_payload

    fingerprints: set[str] = set()
    for tools in catalogs:
        records = list(tools)
        fingerprints.add(_catalog_fingerprint(records))
        projected = normalize_mcp_tool_discovery_payload(server_id, {"tools": records})
        if projected.get("ok"):
            fingerprints.add(_catalog_fingerprint(projected["tools"]))
    return frozenset(fingerprints)


class McpStdioDiscoveryError(RuntimeError):
    """Raised when an MCP stdio server cannot provide a tools/list response."""


def _tool_record_mapping(tool: McpToolRecord) -> dict[str, Any]:
    raw = dict(tool.raw or {})
    raw["name"] = tool.name
    if tool.description:
        raw["description"] = tool.description
    raw["inputSchema"] = dict(tool.input_schema or {})
    if tool.output_schema:
        raw["outputSchema"] = dict(tool.output_schema)
    if tool.annotations:
        raw["annotations"] = dict(tool.annotations)
    return raw
