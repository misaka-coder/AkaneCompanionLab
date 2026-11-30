"""Existing output-state schemas built by client reply projections."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from companion_v01.channels.protocol import ClientMode, model_to_dict


class SceneState(BaseModel):
    major: str = ""
    minor: str = ""
    background_id: str = ""
    bgm_id: str = ""
    atmosphere_tags: list[str] = Field(default_factory=list)


class CharacterState(BaseModel):
    outfit_id: str = ""
    expression_id: str = ""
    sprite_id: str = ""


class Live2DState(BaseModel):
    model_id: str = ""
    expression_id: str = ""
    motion_id: str = ""
    attention: str = ""


class PetState(BaseModel):
    expression_id: str = ""
    motion_id: str = ""
    attention: str = ""
    bubble_priority: str = ""


class RuntimeState(BaseModel):
    last_scene: SceneState | None = None
    last_character: CharacterState | None = None
    last_live2d: Live2DState | None = None
    last_pet: PetState | None = None
    last_client_mode: ClientMode = ClientMode.SCENE_STATIC
    last_emotion: str = "normal"

    class Config:
        use_enum_values = False

    def to_public_dict(self) -> dict[str, Any]:
        data = model_to_dict(self)
        data["last_client_mode"] = self.last_client_mode.value
        return data
