"""Existing-file handoff and QQ native-message delivery tool contracts."""
from __future__ import annotations

from capcore import CapabilityToolSpec
from companion_v01.channels.qq.onebot.model_actions import MODEL_ONEBOT_ACTION_NAMES
from companion_v01.channels.qq.onebot.model_actions import MODEL_ONEBOT_MESSAGE_SELECTOR_KINDS
from ..results.continuation import FINISH_TURN_PARAMETER


# Real deliverable payload from FileDeliveryPreparationMixin.send_file: the
# service always reports files, unresolved, missing_on_disk, ambiguous_targets
# and send_to_user, and adds ``error`` only when nothing could be queued.
# Nested raw records (generated_file/attachment) and host paths stay
# undeclared: program consumers only need the public handle and file facts.
SEND_FILE_ERROR_ENUM = (
    "file_target_ambiguous",
    "file_not_found",
    "file_missing_on_disk",
)

SEND_FILE_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {
            "type": "boolean",
            "description": "只有至少一个文件已登记或已进入投递队列时为 true。",
        },
        "files": {
            "type": "array",
            "description": "本次交付的文件；后续调用请使用 items[].handle。",
            "items": {
                "type": "object",
                "properties": {
                    "handle": {
                        "type": "string",
                        "description": "精确句柄（file_、img_、audio_、gen_ 前缀之一）；后续调用的权威引用。",
                    },
                    "source_type": {"type": "string", "enum": ["generated", "attachment"]},
                    "source_id": {"type": "string"},
                    "title": {"type": "string"},
                    "name": {"type": "string"},
                    "file_ext": {"type": "string"},
                    "mime_type": {"type": "string"},
                    "file_size": {"type": "integer", "minimum": 0},
                },
                "required": ["handle", "source_type"],
            },
        },
        "unresolved": {
            "type": "array",
            "items": {"type": "string"},
            "description": "没有匹配到任何文件的请求目标。",
        },
        "missing_on_disk": {
            "type": "array",
            "items": {"type": "string"},
            "description": "匹配到记录但磁盘上已不存在的文件。",
        },
        "ambiguous_targets": {
            "type": "array",
            "items": {"type": "string"},
            "description": "匹配到多个文件的目标；需改用精确句柄。",
        },
        "send_to_user": {
            "type": "boolean",
            "description": "只有本次调用把文件交给用户时才为 true；入队不等于用户已收到。",
        },
        "error": {
            "type": "string",
            "enum": list(SEND_FILE_ERROR_ENUM),
            "description": "仅在 ok=false 时出现：ambiguous 优先，其次 not_found，最后 missing_on_disk。",
        },
    },
    "required": ["ok", "files", "send_to_user"],
}

# QQ voice / native music card delivery keep their receipt as text: the handler
# reports ok plus a follow-up sentence describing the real transport result, so
# the program value is that sentence. A failed transport adds ok=false.
SEND_AUDIO_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "QQ 语音是否真的发送成功。"},
        "error": {
            "type": "string",
            "description": "传输失败原因，例如 transport_failed；成功时不出现。",
        },
        "text": {
            "type": "string",
            "description": "回执正文，说明真实传输结果；失败时含原因，不要当成已送达。",
        },
    },
    "required": ["ok"],
}

# 原生音乐卡片的参数拒绝分支只回正文（没有 ok），成功才带 ok=true，因此这里
# 不设必填字段；否则一次正常的参数纠正会被自己的契约判成违规。
SEND_MUSIC_CARD_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {
            "type": "boolean",
            "description": "QQ 原生音乐卡片是否真的发送成功；只有走到真实发送时才会出现。",
        },
        "error": {
            "type": "string",
            "description": "传输失败原因；成功或参数被拒时不出现。",
        },
        "text": {
            "type": "string",
            "description": "回执正文，说明真实发送结果；成功时提示不要重复发送同一张卡片。",
        },
    },
}



SEND_FILE_TOOL_SPEC = CapabilityToolSpec(
    capability_id="send_file",
    display_name="Send file",
    description=(
        "把已经存在的工作台材料或生成文件交付给当前会话绑定的客户端（桌宠交到工作台，QQ 按文件/图片发往当前 QQ 会话；不用于跨会话发送，QQ 语音条请用 send_audio）。"
        "支持 file_*、img_*、audio_*、gen_*。"
        "工具结果或上下文已经给出句柄时，必须传入那个精确句柄，不要改用 latest；"
        "latest 只适合确实不知道句柄、且用户笼统指向最近文件的情况。"
        "若只知道文件类型，可用 latest_generated 或 latest_attachment，避免在生成物和用户附件之间选错。"
        "只有实际文件路径时，传 path（可选 cwd）一次完成原样登记和发送；无需复制到当前工作区。"
        "相对路径以调用任务/项目目录为准，绝对路径省略 cwd，且必须属于已授权目录。"
        "文档、图片、音视频、压缩包及未知扩展名均可按文件交付。"
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "target": {
                "type": "string",
                "maxLength": 120,
                "description": (
                    "Single exact file handle (preferred), or latest/latest_generated/latest_attachment "
                    "only when no exact handle is known. Defaults to latest if path/target/targets are all omitted."
                ),
            },
            "targets": {
                "type": "array",
                "items": {"type": "string", "maxLength": 120},
                "maxItems": 10,
                "description": "One or more exact file handles. Reuse handles returned by prior tools.",
            },
            "path": {
                "type": "string", "minLength": 1, "maxLength": 4096,
                "description": "Existing file in an authorized project; register unchanged and queue for delivery. Use instead of target/targets only when no handle exists.",
            },
            "cwd": {
                "type": "string", "maxLength": 4096,
                "description": "Only valid with path (omit when using target/targets): base directory for relative path; defaults to calling task/current project. Omit for absolute path. Never guess a plugin's process directory.",
            },
            "delivery_action": {
                "type": "string",
                "enum": ["open", "reveal", "save_desktop", "copy_path"],
                "description": "仅桌宠模式按用户明确要求打开、定位、保存到桌面或复制路径；QQ 发送时省略。",
            },
        },
        "required": [],
    },
    risk="medium",
    confirm="first_time",
    effects=("file_delivery",),
    visible_in=("desktop", "qq"),
    output_schema=SEND_FILE_OUTPUT_SCHEMA,
    spec_version="1.4.0",
    schema_version=5,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=4096,
)

# Sticker resolution either prepares one real PNG or names the exact blocker:
# ambiguous candidates, an unknown id, or a missing local file.  Only public
# sticker facts (id/display_name/public_path) enter the business value.
SEND_STICKER_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "是否找到可直接发送的真实本地 PNG。"},
        "status": {"type": "string", "description": "ready（已解析并加入 QQ 发图队列，尚不等于已送达）、ambiguous、not_found 或 asset_missing。"},
        "sticker": {
            "anyOf": [
                {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "display_name": {"type": "string"},
                        "public_path": {"type": "string", "description": "静态资源相对路径，不是宿主文件路径。"},
                    },
                    "required": ["id"],
                },
                {"type": "null"},
            ],
            "description": "命中的表情包公开事实；未命中时不出现。",
        },
        "target": {"type": "string", "description": "本次请求的 sticker 文本；失败时保留。"},
        "candidates": {
            "type": "array",
            "description": "歧义时匹配到的候选；需让用户确认具体 id。",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "display_name": {"type": "string"}},
                "required": ["id"],
            },
        },
        "send_to_user": {"type": "boolean", "description": "是否已加入当前 QQ 会话的发图流程（入队不等于对方已收到）。"},
        "reason": {"type": "string", "description": "失败 token，例如 sticker_ambiguous；成功时不出现。"},
    },
    "required": ["ok", "status"],
}

# OneBot outcomes have three real families: the action catalog (capabilities),
# transport receipts (ok/status/code/action/data) and policy refusals.  Extra
# provider fields are allowed; the host-only current_conversation_text is
# stripped before this value is built.
ONEBOT_ACTION_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {
            "type": "boolean",
            "description": "同步传输或权限校验是否成功（send_* 表示已由 OneBot/NapCat 受理；get_mini_app_ark 仅表示已生成 card_ref、尚未发送）。",
        },
        "status": {
            "type": "string",
            "description": "真实状态，例如 success、connected、forbidden、invalid、unavailable、failed。",
        },
        "reason": {"type": "string", "description": "失败原因 token；成功时不出现。"},
        "error": {"type": "string"},
        "detail": {"type": "string", "description": "provider 原始错误措辞，供如实转述。"},
        "code": {"type": "string", "description": "传输层错误码。"},
        "action": {"type": "string", "description": "实际执行的 OneBot action。"},
        "scope": {"type": "string", "description": "授权范围结论。"},
        "data": {
            "anyOf": [{"type": "object"}, {"type": "array"}, {"type": "null"}],
            "description": "OneBot 返回的 data。",
        },
        "retcode": {"type": "integer"},
        "http_status": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "public_reason": {"type": "string"},
        "bot_qq": {"type": "string"},
        "nickname": {"type": "string"},
        "wake_word_mode": {"type": "string"},
        "wake_word_status": {"type": "string"},
        "wake_words": {"type": "array", "items": {"type": "string"}},
        "checks": {"type": "object"},
        "actions": {
            "type": "array",
            "items": {"type": "object"},
            "description": "capabilities 暴露的动作清单。",
        },
        "scope_policy": {"type": "object", "description": "capabilities 暴露的权限边界说明。"},
    },
    "required": ["ok", "status"],
}

SEND_STICKER_TOOL_SPEC = CapabilityToolSpec(
    capability_id="send_sticker",
    display_name="Send sticker",
    description=(
        "Queue one available static sticker from the current character's sticker list for the current QQ conversation "
        "(use send_file for arbitrary local or generated images)."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "sticker": {
                "type": "string",
                "maxLength": 80,
                "description": "Exact sticker id from the available sticker list in the current prompt.",
            },
        },
        "required": ["sticker"],
    },
    risk="low",
    confirm="never",
    effects=("sticker_delivery",),
    visible_in=("qq",),
    output_schema=SEND_STICKER_OUTPUT_SCHEMA,
    spec_version="2.1.0",
    schema_version=3,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=2048,
)

ONEBOT_ACTION_TOOL_SPEC = CapabilityToolSpec(
    capability_id="onebot_action",
    display_name="执行 QQ 协议动作（历史、戳一戳、表情回应、成员查询、跨会话传话等）",
    description=(
        "通过当前 Bot 执行 QQ/NapCat 动作。"
        "当前会话正常接话请按本轮最终回复格式输出，系统会自动分句并在首句附带当前触发消息引用，无需调用 send_group_msg/send_private_msg。"
        "消息发送动作用于跨群/跨私聊传话（需主人）、原生卡片/媒体等特殊投递，或确需触发真实 QQ @ 提醒（at 段）及精准引用当前消息以外的特定消息时使用。"
        "其余动作可读取历史、转发、戳一戳、表情回应、点赞或查询成员；撤回仅限主人。"
        "参数不清楚时先查 capabilities，params 填对应动作参数（查询 capabilities 时为 {}）。"
        "语义明确时可省略当前群、私聊对象、发送者或当前消息 ID；普通成员限当前会话，跨会话需主人，凭据和账号/群管理不开放。"
        "调用 get_msg/delete_msg/set_msg_emoji_like/forward_group_single_msg/forward_friend_single_msg 需要 message_id 时，"
        "可用 message_selector 指向当前消息、引用消息或第 N 条最近成功发送的 Bot 消息。"
        "成功发出的文字不再重复；仅用户可见写动作成功且无需再补充回复时，finish_turn=true 才会直接结束本轮。"
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "action": {
                "type": "string",
                "enum": list(MODEL_ONEBOT_ACTION_NAMES),
                "description": "One exposed action name; use capabilities to inspect parameter hints and policy.",
            },
            "params": {
                "type": "object",
                "additionalProperties": True,
                "description": "Exact OneBot request object for the chosen action; use {} for capabilities.",
            },
            "finish_turn": dict(FINISH_TURN_PARAMETER),
            "message_selector": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": list(MODEL_ONEBOT_MESSAGE_SELECTOR_KINDS),
                        "description": "Resolve a real message_id from the current QQ conversation.",
                    },
                    "position": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 64,
                        "description": "For recent_bot_message only; 1 is the latest successful Bot message.",
                    },
                },
                "required": ["kind"],
                "description": "Optional host-side message reference for get_msg/delete_msg/set_msg_emoji_like/forward_*_single_msg only; omit when params.message_id is explicit.",
            },
        },
        "required": ["action", "params"],
    },
    risk="medium",
    confirm="never",
    effects=("qq_interaction",),
    visible_in=("qq",),
    output_schema=ONEBOT_ACTION_OUTPUT_SCHEMA,
    spec_version="1.4.0",
    schema_version=3,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=512 * 1024,
)
SEND_MUSIC_CARD_TOOL_SPEC = CapabilityToolSpec(
    capability_id="send_music_card",
    display_name="Send music card",
    description=(
        "把网易云歌曲作为原生音乐卡片交付给当前 QQ 会话。"
        "track_id 是网易云纯数字歌曲 ID。"
        "track_id 必须是本工具结果、用户输入或已展开工具轨迹中真实出现的精确 ID，严禁根据歌名猜测或编造。"
        "本工具只尝试原生音乐卡片，并把 QQ 的真实传输结果直接返回模型；不会暗中改发语音。"
        "卡片失败后，模型可依据结果决定是否寻找公开音频 URL，再调用 send_audio。"
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "platform": {
                "type": "string",
                "enum": ["netease_music"],
                "description": "原生卡片平台；当前仅支持网易云。",
            },
            "track_id": {
                "type": "string",
                "minLength": 1,
                "maxLength": 64,
                "description": "精确的网易云纯数字歌曲 ID。",
            },
        },
        "required": ["platform", "track_id"],
    },
    risk="low",
    confirm="never",
    effects=("music_card_delivery",),
    visible_in=("qq",),
    output_schema=SEND_MUSIC_CARD_OUTPUT_SCHEMA,
    spec_version="2.1.0",
    schema_version=6,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=4096,
)

SEND_AUDIO_TOOL_SPEC = CapabilityToolSpec(
    capability_id="send_audio",
    display_name="Send audio",
    description=(
        "把一段真实音频交付到当前 QQ 会话。source 可以是当前会话已有的 audio_*/file_*/gen_* 音频句柄，"
        "也可以是公开 HTTP(S) 音频直链；平台名称和歌曲 ID 不是语音交付参数。"
        "本工具只发送可直接播放的 QQ 语音；需要普通文件时另用 send_file，需要两种表现时可并行调用两项工具。"
        "失败时直接返回真实传输结果，不会自动改发其他交付方式。"
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "source": {
                "type": "string",
                "minLength": 1,
                "maxLength": 2048,
                "description": "精确音频句柄（如 audio_001/gen_001）或公开 HTTP(S) 音频 URL。",
            },
            "name": {
                "type": "string",
                "maxLength": 160,
                "description": "可选的人类可读音频名称；不用于定位本地文件。",
            },
        },
        "required": ["source"],
    },
    risk="low",
    confirm="never",
    effects=("audio_delivery",),
    visible_in=("qq",),
    output_schema=SEND_AUDIO_OUTPUT_SCHEMA,
    spec_version="1.1.0",
    schema_version=2,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=4096,
)
