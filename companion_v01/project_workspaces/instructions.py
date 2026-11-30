"""Read project rules once; callers own their run-local immutable snapshot."""
from pathlib import Path

from .contracts import ProjectWorkspaceError
from .paths import ProjectPathsMixin

PROJECT_RULES_MAX_BYTES = 64 * 1024


def read_project_instructions(working_directory: str) -> dict:
    if not working_directory:
        return {"text": "", "source": "", "root": ""}
    root = Path(working_directory).resolve(strict=True)
    if not root.is_dir():
        raise ProjectWorkspaceError("project_directory_missing")
    target = ProjectPathsMixin._safe_child(root, "AGENTS.md")
    if (root / "AGENTS.md").is_symlink():
        raise ProjectWorkspaceError("path_outside_workspace")
    if not target.exists():
        return {"text": "", "source": "", "root": str(root)}
    with target.open("rb") as stream:
        raw = stream.read(PROJECT_RULES_MAX_BYTES + 1)
    if len(raw) > PROJECT_RULES_MAX_BYTES:
        raise ProjectWorkspaceError("project_rules_too_large", max_bytes=PROJECT_RULES_MAX_BYTES)
    try:
        text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError as exc:
        raise ProjectWorkspaceError("project_rules_not_utf8") from exc
    return {"text": text, "source": str(target), "root": str(root)}


class ProjectInstructionsMixin:
    project_instructions = staticmethod(read_project_instructions)


def project_rules_prompt(snapshot: dict) -> str:
    if not snapshot["text"]:
        return ""
    return (f"项目开发约定（来源：{snapshot['source']}；适用项目：{snapshot['root']}）。\n"
            "遵守适用范围内的约定；用户当前明确要求优先。操作子目录前按需读取其 AGENTS.md，"
            "子目录约定只作用于该目录范围。\n\n" + snapshot["text"])
