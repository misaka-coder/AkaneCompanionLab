"""The 5-image visual-evidence cap must stay visible to the model.

Truncating quietly makes the model answer as if it had seen every picture, so
the overflow is stated once in the extra user context and the comparison is
made against what the request really carries.
"""

from __future__ import annotations

import unittest

from companion_v01.agent.turns.media import prepare_turn_media
from companion_v01.channels.protocol import ClientProtocolContext


class _StubEngine:
    def _merge_extra_user_context(self, base: str, extra: str) -> str:
        parts = [part for part in (str(base or "").strip(), str(extra or "").strip()) if part]
        return "\n\n".join(parts)

    def _extract_native_user_images(self, payload):
        return list(payload.get("native_user_images") or [])

    def _extract_desktop_screen_frame_images(self, payload):
        return list(payload.get("desktop_screen_images") or [])

    def _build_native_user_image_prompt_context(self, images):
        return f"native:{len(images)}"

    def _build_desktop_screen_frame_prompt_context(self, images):
        return f"screen:{len(images)}"

    def _resolve_turn_execution_target(self, *, has_real_images, chat_model_override):
        return {"has_real_images": has_real_images}


def _image(tag: str) -> dict:
    return {"id": tag, "data_url": f"data:image/webp;base64,{tag}"}


class TurnImageCapTests(unittest.TestCase):
    def _prepare(self, native_count: int, screen_count: int):
        payload = {
            "native_user_images": [_image(f"n{i}") for i in range(native_count)],
            "desktop_screen_images": [_image(f"s{i}") for i in range(screen_count)],
            "native_media_notice": "【图片加载】img_01 已压缩至 0.4 MiB。",
        }
        return prepare_turn_media(
            _StubEngine(),
            payload=payload,
            client_context=ClientProtocolContext(),
            profile_user_id="u1",
            session_id="s1",
            character_pack_id="cecilia",
            chat_model_override="",
            extra_user_context="",
        )

    def test_overflow_states_how_many_images_were_left_out(self):
        context, images, _ = self._prepare(native_count=6, screen_count=2)

        self.assertEqual(len(images), 5)
        # Native images come first, so the cap keeps the first five of them.
        self.assertEqual([item["id"] for item in images], ["n0", "n1", "n2", "n3", "n4"])
        self.assertIn("另有 3 张图片", context)
        # The per-image notice still travels with the same turn.
        self.assertIn("已压缩至 0.4 MiB", context)

    def test_no_overflow_adds_no_cap_notice(self):
        context, images, _ = self._prepare(native_count=3, screen_count=2)

        self.assertEqual(len(images), 5)
        self.assertNotIn("单次视觉证据上限", context)
        self.assertIn("已压缩至 0.4 MiB", context)


if __name__ == "__main__":
    unittest.main()
