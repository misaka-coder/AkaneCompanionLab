"""Private device transport for the public browser_page facade."""
import re
from capcore import CapabilityToolSpec

ACTIONS = ("connect", "list_tabs", "select_tab", "disconnect", "handoff", "current", "snapshot",
           "elements", "screenshot", "read_text", "navigate", "scroll", "click", "fill", "press", "status",
           "new_tab", "close_tab")
OBSERVED_ACTIONS = frozenset({"scroll", "click", "fill", "press"})
EFFECT_ACTIONS = OBSERVED_ACTIONS | {"navigate", "new_tab", "close_tab"}
REFERENCE = {"type": "string", "minLength": 1, "maxLength": 160}
SCHEMA = {"type": "object", "properties": {
    "action": {"type": "string", "enum": list(ACTIONS)},
    "browser_session_id": REFERENCE, "device_epoch": REFERENCE, "tab_id": REFERENCE,
    "observation_id": REFERENCE, "ref": REFERENCE, "cursor": REFERENCE,
    "request_key": {"type": "string", "minLength": 8, "maxLength": 64, "pattern": "^[A-Za-z0-9_-]{8,64}$"},
    "url": {"type": "string", "maxLength": 1600}, "text": {"type": "string", "maxLength": 500},
    "key": {"type": "string", "enum": ["Enter", "Escape", "Tab", "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight", "PageDown", "PageUp", "Home", "End"]},
    "scroll_delta": {"type": "integer", "minimum": -2400, "maximum": 2400},
    "observation_mode": {"type": "string", "enum": ["hybrid", "text", "visual"]},
}, "required": ["action"], "additionalProperties": False}
PERSONAL_BROWSER_SPEC = CapabilityToolSpec(
    capability_id="browser_page_personal", display_name="个人 Chrome 操作", description="Private device transport; use browser_page.",
    input_schema=SCHEMA, output_schema={"type":"object","additionalProperties":True},
    risk="medium", confirm="never", effects=("browser_action",), visible_in=(),
    idempotency="effectful", max_result_bytes=12*1024*1024,
    spec_version="1.3.0", schema_version=3,
)

def normalize_personal_call(value):
    if not isinstance(value, dict): return None
    args = {k:v for k,v in value.items() if k not in {"type", "session_source"} and not k.startswith("_tool_")}
    action = args.get("action")
    if action not in ACTIONS or set(args) - SCHEMA["properties"].keys():
        return None
    for key, val in args.items():
        schema = SCHEMA["properties"][key]
        if schema["type"] == "integer":
            if type(val) is not int or not schema["minimum"] <= val <= schema["maximum"]: return None
        elif not isinstance(val, str) or not schema.get("minLength", 0) <= len(val) <= schema.get("maxLength", 10000): return None
        if "enum" in schema and val not in schema["enum"]: return None
    required = set() if action == "connect" else {"browser_session_id", "device_epoch"}
    if action in {"select_tab", "close_tab"}: required.add("tab_id")
    if action in OBSERVED_ACTIONS: required.add("observation_id")
    required |= {"navigate":{"url"}, "new_tab":{"url", "request_key"}, "click":{"ref"}, "fill":{"ref","text"}, "press":{"key"}}.get(action,set())
    if not required <= args.keys(): return None
    if action in {"navigate", "new_tab"} and not args["url"].strip(): return None
    if "request_key" in args and (action not in {"new_tab", "status"} or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", args["request_key"])): return None
    if "cursor" in args and action not in {"snapshot", "elements", "read_text"}: return None
    if "text" in args and any(ch in args["text"] for ch in "\r\n\t\x00"): return None
    return {"type":"browser_page", "session_source":"personal_chrome", **args}
