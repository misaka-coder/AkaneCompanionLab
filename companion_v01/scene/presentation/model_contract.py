from dataclasses import replace

from pydantic import ValidationError

from ..contracts import ModelPresentation


SCENE_INSTRUCTIONS = """
当前客户端是 scene_presentation_v1 沉浸式房间。
按自然语意分成 1~4 条适合逐句展示的 `<line>` 节拍，每条可带自己的表情与动作：
<line emotion="normal" motion="idle" advance="click">嗯，回来了呀。</line>
<line emotion="shy" motion="nod" advance="click">给你留了一杯茶。</line>
emotion 从当前服装实际可用表情里选；motion 只能是 idle/nod/shake/bounce（默认 idle）；advance 通常用 click。
如需写入 memory_metadata 或其他已启用的扩展字段，仅在末尾附加 `<meta>{...}</meta>`。
每段应是完整短句或一个自然段，不为凑数量拆字。工具调用使用既有工具通道。
服装、位置、背景、购买与投喂是宿主确认的动作。只根据已确认事实回应，不用台词宣称自己改了未执行的状态。
历史回复代表生成内容，不代表全部已经展示或朗读；scene.presentation/scene.delivery 事件记录实际交付。
未显示或被中断的后续片段不可当作用户已知，必要时自然补充。点击推进由客户端完成，不需要调用模型或工具。
""".strip()


def scene_prompt_profile(profile):
    from ...prompts.blocks import build_system_prompt
    blocks = tuple(b for b in profile.system_block_ids if b not in {
        "line_markup_rules", "desktop_pet_visual", "desktop_pet_activity",
    })
    return replace(profile, id="scene_presentation_v1", system_block_ids=blocks,
                   system_prompt_override=build_system_prompt(*blocks) + "\n\n" + SCENE_INSTRUCTIONS,
                   fast_mode_prompt="按 scene_presentation_v1 输出 `<line emotion=\"...\" motion=\"...\" advance=\"click\">...</line>` 节拍。",
                   debug_mode_prompt="按 scene_presentation_v1 输出 `<line emotion=\"...\" motion=\"...\" advance=\"click\">...</line>` 节拍；不要输出内部思考。")


def _beats_from_utterances(value: dict) -> list[dict] | None:
    if value.get("_markup_plain_fallback"):
        return None
    utterances = value.get("utterances")
    if not isinstance(utterances, list) or not utterances:
        return None
    beats: list[dict] = []
    for unit in utterances:
        if not isinstance(unit, dict):
            return None
        text = str(unit.get("text") or "").strip()
        emotion_id = str(unit.get("emotion") or "").strip()
        if not text or not emotion_id:
            return None
        attrs = unit.get("attrs") if isinstance(unit.get("attrs"), dict) else {}
        motion_id = str(attrs.get("motion") or attrs.get("motion_id") or "idle").strip() or "idle"
        advance = str(attrs.get("advance") or "click").strip() or "click"
        beats.append(
            {
                "speech": text,
                "emotion_id": emotion_id,
                "motion_id": motion_id,
                "advance": advance,
            }
        )
    return beats


def normalize_scene_model_output(value: dict) -> dict:
    result = dict(value)
    raw_beats = result.get("beats")
    if not raw_beats:
        raw_beats = _beats_from_utterances(result)
    if not raw_beats:
        # Tool decisions may carry no final presentation. Missing final beats
        # stay visible as a protocol failure; never fabricate per-beat emotions.
        return result
    try:
        presentation = ModelPresentation.model_validate({"beats": raw_beats})
    except ValidationError:
        result.pop("beats", None)
        result["_scene_contract_error"] = "invalid_model_beats"
        return result
    result["beats"] = [beat.model_dump() for beat in presentation.beats]
    result["speech"] = "\n".join(beat.speech for beat in presentation.beats)
    result["emotion"] = presentation.beats[0].emotion_id
    return result
