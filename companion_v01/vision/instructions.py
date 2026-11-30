"""Preserve task-specific observation instructions and their cache version."""
from __future__ import annotations
from .contracts import VisionTarget

PROMPT_STYLE_REVISION = "atmo6"

class VisionInstructionsMixin:
    """Build the existing observation prompts from the selected target."""

    def _build_system_instruction(self, target: VisionTarget) -> str:
        if target.observation_type == "scene":
            return (
                "观察场景，仅返回 JSON 对象，字段：summary, entities, mood_tags, uncertainty。"
                "summary 用一句中文写角色置身其中的环境速写，突出可见的空间、光线、色调与氛围，"
                "不以图片、镜头或旁观者口吻开头。氛围必须有视觉依据，不臆造感官事实、剧情或角色台词。"
                "entities 与 mood_tags 各列至多 6 个有依据的短词；不确定点写入 uncertainty。"
                "标题和辅助提示只供定位，不能代替图像证据。"
            )
        if target.observation_type == "outfit":
            return (
                "观察服装与穿搭，仅返回 JSON 对象，字段：summary, entities, mood_tags, uncertainty, appearance_traits。"
                "summary 用一句中文概括穿搭气质，依据可见的颜色、材质与风格，不用图片或旁观者口吻，"
                "不推测身体感受、剧情或角色台词。忽略细微表情变化。"
                "appearance_traits 列至多 6 项清楚可辨的稳定外观：发色、发长、瞳色、服装主色、标志性配饰。"
                "entities 与 mood_tags 各列至多 6 个短词；无法确认的内容写入 uncertainty，不为凑数量补猜。"
                "标题和辅助提示只供定位，不能代替图像证据。"
            )
        if target.observation_type == "attachment_image":
            return (
                "观察聊天图片附件，仅返回 JSON 对象，字段：summary_title, summary, visible_text, concrete_details, entities, mood_tags, uncertainty。"
                "summary_title 为 4 到 12 字的具体中文短标题，不用文件名。summary 用 1 到 2 句中文说明可确认的主体、状态、背景或用途；"
                "可区分照片、截图、菜单或文档，避免空泛描述。visible_text 列 0 到 8 条清晰可读的原文，看不清留空。"
                "concrete_details 列至多 8 项可见细节；entities 与 mood_tags 各至多 6 个短词。"
                "模糊、裁切或遮挡时在 summary 说明可确认范围，并将不确定点写入 uncertainty；不为凑数量补猜，不替角色说话。"
                "标题和辅助提示只供定位，不能代替图像证据。"
            )
        return (
            "依据图像观察，仅返回 JSON 对象，字段：summary, entities, mood_tags, uncertainty。"
            "summary 为一句中文观察，氛围须有视觉依据；entities 与 mood_tags 各至多 6 个短词。"
            "不确定点写入 uncertainty，不臆造剧情或角色台词；标题和提示不能代替图像证据。"
        )

    def _build_user_instruction(self, target: VisionTarget) -> str:
        lines = [
            f"观察对象标题：{target.title or '未命名对象'}",
            f"辅助提示：{target.hint_text or '(无)'}",
        ]
        return "\n".join(lines)

    def _current_prompt_version(self) -> str:
        base_version = self.settings.vision_prompt_version
        if base_version.endswith(f"-{PROMPT_STYLE_REVISION}"):
            return base_version
        return f"{base_version}-{PROMPT_STYLE_REVISION}"
