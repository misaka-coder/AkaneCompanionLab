"""Public search, managed-page interaction and desktop open-page contracts."""
from __future__ import annotations

from capcore import CapabilityToolSpec
from companion_v01.browser.contracts import EXTRA_PROPERTIES as BROWSER_EXTRA_PROPERTIES, PRESS_KEYS
from companion_v01.browser.result_contract import BROWSER_PAGE_OUTPUT_SCHEMA


OPEN_BROWSER_TOOL_SPEC = CapabilityToolSpec(
    capability_id="open_browser",
    display_name="Open public page",
    description=(
        "当用户明确要求在自己的电脑上打开一个公开 HTTP(S) 网页时使用。"
        "这项能力只负责交给系统浏览器打开，不读取页面，不代表页面内容已被查看。"
    ),
    input_schema={
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "minLength": 8,
                "maxLength": 1600,
                "description": "要交给用户系统浏览器打开的公开 HTTP(S) URL。",
            },
            "label": {
                "type": "string",
                "maxLength": 80,
                "description": "可选的页面简称，仅用于自然说明。",
            },
            "reason": {
                "type": "string",
                "maxLength": 120,
                "description": "为什么需要按用户要求打开该页面。",
            },
        },
        "required": ["url"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["succeeded", "failed", "unavailable"]},
            "reason": {"type": "string"},
        },
        "required": ["status"],
        "additionalProperties": False,
    },
    risk="medium",
    confirm="first_time",
    effects=("external_url_open",),
    visible_in=("desktop", "qq"),
    spec_version="1.0.0",
    schema_version=1,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=4096,
)


# SearchRuntime publishes one structured page per call: parsed result entries,
# a paged raw/structured document, an extracted article body or a sub-domain
# list. Every branch reports its real status, what was shown in this page and
# the cursor for the rest; failures keep the provider plus a short reason.
WEB_SEARCH_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "description": (
                "本次调用的真实状态：ok/no_results 为成功，其余如 cursor_invalid、content_changed、"
                "stale_cursor、disabled、unsupported_action、search_rest_failed 均为失败，失败时同值出现在 capability_result.reason。"
            ),
        },
        "provider": {"type": "string", "description": "实际选中的搜索提供商 ID；配置非法时保留配置里的原值，便于识别。"},
        "action": {"type": "string", "description": "本次真实执行的动作：search、batch_search、extract、get_sub_domains。"},
        "query": {"type": "string", "description": "脱敏后的查询词；batch_search 时是多个查询词用 ' / ' 连接。"},
        "queries": {
            "type": "array",
            "description": "batch_search 规范化后的查询词列表。",
            "items": {"type": "string"},
        },
        "url": {"type": "string", "description": "extract 实际读取的公开 URL。"},
        "domains": {
            "type": "array",
            "description": "get_sub_domains 查询的域名列表。",
            "items": {"type": "string"},
        },
        "title": {"type": "string", "description": "extract 拿到的页面标题；服务没有给出时为空字符串。"},
        "entries": {
            "type": "array",
            "description": "本页展示的搜索结果条目，index 与正文编号一致；没有结果时为空数组。",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer", "minimum": 1, "description": "在本次全部结果中的 1 起始序号。"},
                    "title": {"type": "string"},
                    "url": {"type": "string"},
                    "snippet": {"type": "string", "description": "服务返回的摘要；可能为空字符串。"},
                    "source": {"type": "string", "description": "服务给出的来源名；缺失时回退 URL 主机名。"},
                    "published_at": {
                        "type": "string",
                        "description": "服务返回的日期字段原值，只说明字段存在，含义仍需结合正文判断。",
                    },
                },
                "required": ["index", "title", "url"],
            },
        },
        "entry_count": {"type": "integer", "minimum": 0, "description": "本次查询真实解析到的条目总数，不是本页条数。"},
        "shown_entries": {"type": "integer", "minimum": 0, "description": "本页实际展示的条目数。"},
        "start_entry": {"type": "integer", "minimum": 0, "description": "本页第一条在全部条目中的 0 起始偏移。"},
        "complete": {"type": "boolean", "description": "本页是否已覆盖全部结果；false 时用 next_cursor 续读，不要重发原查询。"},
        "next_cursor": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "description": "续读同一批结果的 cursor；已读完、空结果或失败时为 null。",
        },
        "format": {
            "type": "string",
            "description": "文档分页格式：markdown_raw 是提供商原始文档，structured_text 是长条目按文档分页。",
        },
        "text": {"type": "string", "description": "本页正文：extract 的正文摘录、原始搜索文档或子域名结果；不是完整文档。"},
        "shown_chars": {"type": "integer", "minimum": 0, "description": "本页展示的字符数。"},
        "total_chars": {"type": "integer", "minimum": 0, "description": "本次结果文档的总字符数。"},
        "providers_attempted": {
            "type": "array",
            "description": "本次真实尝试过的传输通道，例如 mcp、rest。",
            "items": {"type": "string"},
        },
        "fallback_used": {"type": "boolean", "description": "MCP 失败后是否在同一次执行里回退到 REST。"},
        "coverage_status": {
            "type": "string",
            "description": "覆盖判断：not_required 或 unverified；unverified 不证明已经广泛覆盖。",
        },
        "message": {"type": "string", "description": "失败时的简短原因说明；成功分支不提供。"},
    },
    "required": ["status"],
    "additionalProperties": True,
}

WEB_SEARCH_TOOL_SPEC = CapabilityToolSpec(
    capability_id="web_search",
    display_name="Web search",
    description=(
        "Search or extract public web information when it is current, changeable or needs verification; use live evidence before guessing external state. Use batch_search for independent queries and extract key pages when snippets are insufficient. Vary sources before claiming broad coverage. "
        "Private, login-required, paid, intranet and local resources are unavailable. Follow a returned cursor alone when more content is needed. For interactive pages or logged-in sites, use browser_page when available."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "action": {
                "type": "string",
                "enum": ["search", "batch_search", "extract", "get_sub_domains"],
                "description": (
                    "Use search for one query, batch_search for multiple queries, extract for one public URL, or get_sub_domains for domain lookup. "
                    "Required unless cursor is supplied alone for continuation."
                ),
            },
            "query": {
                "type": "string",
                "description": "Search query for action=search, or a single query when action=batch_search is unnecessary.",
            },
            "queries": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 4,
                "description": "Multiple search queries for action=batch_search.",
            },
            "url": {
                "type": "string",
                "description": "Public URL to extract when action=extract.",
            },
            "max_results": {
                "type": "integer",
                "minimum": 1,
                "maximum": 10,
                "description": "Maximum search results to return (search defaults to 5, max 10; batch_search defaults to 3, max 5 per query).",
            },
            "cursor": {
                "type": "string",
                "description": "Opaque continuation cursor from a previous web_search page; pass only the cursor to read the next page of the same results or extraction.",
            },
            "domain": {
                "type": "string",
                "description": "Optional domain filter for search.",
            },
            "sub_domain": {
                "type": "string",
                "description": "Optional sub-domain filter for search.",
            },
            "domains": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 4,
                "description": "Domains for action=get_sub_domains.",
            },
        },
        "required": [],
    },
    output_schema=WEB_SEARCH_OUTPUT_SCHEMA,
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq", "web"),
    spec_version="1.3.0",
    schema_version=3,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=32768,
)


BROWSER_PAGE_TOOL_SPEC = CapabilityToolSpec(
    capability_id="browser_page",
    display_name="Read and interact with pages in managed browser or personal Chrome",
    description=(
        "Read and interact with web pages using an isolated Akane-managed browser (`session_source=managed`, default) "
        "or the owner's connected personal Chrome (`session_source=personal_chrome`). "
        "Prefer `web_search` for general public lookup; use `browser_page` for live DOM state, interactive controls, downloads, or personal Chrome tabs "
        "(use `computer_use` for non-web desktop windows or OS dialogs outside DOM control). "
        "Use `managed` for public pages, clean sessions, and full DOM/form/upload/batch controls; "
        "use `personal_chrome` only when the owner's existing logins/tabs are needed (supports core read/navigate/tab/AX-ref actions only; check `capabilities` for backend actions). "
        "Private URLs require host network scope; downloads are not automatically delivered. "
        "Follow the companion `browser-automation` manual for session, capture, tab-ownership, and handoff workflows."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "action": {
                "type": "string",
                "enum": ["navigate", "read_text", "current", "snapshot", "screenshot", "scroll", "elements", "click", "fill", "press", "download_status", "connect", "list_tabs", "select_tab", "disconnect", "handoff", "status", "capabilities", "hover", "select_option", "set_checked", "upload", "run_actions", "new_tab", "close_tab"],
                "description": (
                    "navigate=open a URL or preview current-project static HTML (managed project_path); read_text=extract current page text; current=page status; "
                    "snapshot=accessibility snapshot with element refs; screenshot=viewport image (personal: temporary model image; managed: generated PNG file); scroll=scroll current page; "
                    "elements=semantic control candidates; click/fill/press=authorized controls; "
                    "personal Chrome new_tab=create and navigate a task tab; close_tab=close an owned task tab; "
                    "status(request_key)=read the original create receipt without replay; "
                    "download_status=query browser download progress and inbox material handle."
                ),
            },
            "session_source": {"type":"string", "enum":["managed","personal_chrome"], "description":"Default managed. Personal Chrome executes on the owner's bound device; it must be enabled and connected locally."},
            "browser_session_id": {"type":"string", "maxLength":160, "description":"Personal Chrome session token returned by connect; required after connect."},
            "device_epoch": {"type":"string", "maxLength":160, "description":"Personal Chrome device epoch returned by connect."},
            "tab_id": {"type":"string", "maxLength":160, "description":"Opaque personal Chrome ID; required for select_tab/close_tab. Closing requires confirmed ownership by this browser session."},
            "request_key": {"type":"string", "minLength":8, "maxLength":64, "pattern":"^[A-Za-z0-9_-]{8,64}$", "description":"Personal Chrome new_tab requires this stable idempotency key. Reuse for the same URL; status with this key reads the original create receipt without opening a tab. Unknown outcomes must not be retried under a new key."},
            "url": {"type": "string", "maxLength": 1600, "description": "Public http(s) URL (or host-authorized private URL); required for URL navigation or personal Chrome new_tab."},
            "project_path": {"type": "string", "minLength": 1, "maxLength": 1024, "description": "Managed navigate only: preview a relative static HTML entry (e.g. index.html) in the current registered project with local assets. Use instead of url; no server, file URL or open_for_user."},
            "cursor": {"type": "string", "description": "Continue the SAME frozen observation without re-running actions. Managed: pass action=snapshot and cursor. Personal Chrome: also retain session_source, browser_session_id, device_epoch and action=snapshot/elements/read_text."},
            "open_for_user": {"type": "boolean", "description": "Managed only: also open the page in the user's system browser."},
            "scroll_delta": {"type": "integer", "minimum": -2400, "maximum": 2400, "description": "Scroll pixels (positive = down) for scroll."},
            "element_limit": {"type": "integer", "minimum": 1, "maximum": 40, "description": "Managed only: max visible elements for elements."},
            "candidate_index": {"type": "integer", "minimum": 1, "maximum": 30, "description": "Managed only: numbered candidate from elements for click."},
            "ref": {"type": "string", "description": "Element ref (e.g. e3) from snapshot/elements; required target for personal Chrome click/fill."},
            "selector": {"type": "string", "maxLength": 220, "description": "Managed only: CSS selector for click/fill/hover/select_option/set_checked/upload/run_actions."},
            "coordinate": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "Managed only: viewport CSS coordinates [x, y] (origin at top-left) for fallback click on canvas or un-semantic elements. Requires screenshot_id.",
            },
            "screenshot_id": {
                "type": "string",
                "maxLength": 80,
                "description": "Managed only: screenshot ID from the latest observation to bind visual coordinate clicks to a verified snapshot.",
            },
            "download_id": {
                "type": "string",
                "maxLength": 80,
                "description": "Managed only: download task ID for download_status action to query progress and material handle.",
            },
            "text": {"type": "string", "maxLength": 500, "description": "Exact text for fill; empty string clears the field. Personal Chrome currently accepts single-line text only."},
            "key": {
                "type": "string",
                "enum": list(PRESS_KEYS),
                "description": "Key for press. Space and timed holds are managed only.",
            },
            "observation_id": {
                "type": "string",
                "maxLength": 80,
                "description": "Required for personal Chrome scroll/click/fill/press and managed click/fill/press to bind targets to observed page state; managed coordinate clicks may bind with screenshot_id instead.",
            },
            "observation_mode": {
                "type": "string",
                "enum": ["hybrid", "text", "visual"],
                "description": "Observation mode: hybrid (AX + temporary screenshot), text (AX/text only), or visual. Personal Chrome defaults to text; managed navigate/controls default to hybrid.",
            },
            **BROWSER_EXTRA_PROPERTIES,
        },
        "required": ["action"],
    },
    output_schema=BROWSER_PAGE_OUTPUT_SCHEMA,
    risk="medium",
    confirm="first_time",
    effects=("browser_action",),
    visible_in=("desktop", "qq"),
    spec_version="1.9.0",
    schema_version=2,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=32768,
)
