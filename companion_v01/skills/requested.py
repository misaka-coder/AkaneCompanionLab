"""Structured skill selections carried by admitted human inputs."""

from collections.abc import Mapping

from .contracts import SKILL_NAME_RE


WORKBENCH_REQUESTED_SKILLS = "_workbench_requested_skills"
MAX_REQUESTED_SKILLS = 3


def normalize_requested_skills(value: object) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("invalid_requested_skills")
    names: dict[str, None] = {}
    for item in value:
        if not isinstance(item, str) or not SKILL_NAME_RE.fullmatch(name := item.strip()):
            raise ValueError("invalid_requested_skills")
        names[name] = None
        if len(names) > MAX_REQUESTED_SKILLS:
            raise ValueError("too_many_requested_skills")
    return list(names)


def stored_requested_skills(metadata: Mapping[str, object]) -> list[str]:
    """Project only valid saved host selections; legacy rows have none."""
    try:
        return normalize_requested_skills(metadata.get(WORKBENCH_REQUESTED_SKILLS))
    except ValueError:
        return []
