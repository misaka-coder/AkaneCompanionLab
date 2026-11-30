"""User-visible config.Settings switches and their editing metadata.

Catalogued switches are paired with curated
metadata (category / scope / sensitivity) that **cannot** be auto-derived from
the pydantic model — scope especially needs read-site analysis. Field name,
type and default are read live from `config.Settings` / the config module so
they never drift.

A drift-guard test (tests/test_settings_catalog.py) asserts every Settings
field is either declared here or explicitly excluded. New switches need a
catalog entry or a documented reason to remain environment configuration.

This module only describes settings. ``configuration/overrides`` validates, saves
and applies edits; ``routes/control_center`` exposes the authenticated API.
Model-service settings have their own store and routes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

import config

# How a change to a setting takes effect in the editing UI.
SCOPE_RUNTIME = "runtime"  # read per request/use -> takes effect live
SCOPE_RESTART = "restart"  # only projected at startup -> needs restart/reload
SCOPE_RESTART_CLIENT = "restart_client"  # read when a subsystem/client is built -> rebuild that

VALID_SCOPES = frozenset({SCOPE_RUNTIME, SCOPE_RESTART, SCOPE_RESTART_CLIENT})

# Another surface already edits this — the catalog links to that owner.
MANAGED_MODEL_SERVICE = "model-service"
MANAGED_CAPABILITIES = "capabilities"
MANAGED_DEPLOYMENT = "deployment"

# Settings fields intentionally NOT catalogued. Listing a field
# here is the explicit, reviewable way to keep it out of the drift guard.
# AKANE_INSTANCE_ID is deployment composition selected before the host starts;
# it must not become a control-center setting or a live runtime override.
EXCLUDED_KEYS: frozenset[str] = frozenset(
    {
        "AKANE_INSTANCE_ID",
        # TrustedLocalExecutor is a host-startup security boundary. These
        # values must be supplied by deployment configuration, never surfaced
        # as control-center settings or live runtime overrides.
        "EXECUTION_ENABLED",
        "EXECUTION_QQ_ENABLED",
        "EXECUTION_WORKSPACE_ROOT",
        "EXECUTION_RUN_LOG_DIR",
        "EXECUTION_ALLOWED_ENV_NAMES",
        "EXECUTION_CREDENTIAL_ENV_NAMES",
        "EXECUTION_PROXY_URL",
        # Browser placement and network reach are host trust/deployment facts:
        # a local visible desktop and a cloud headless worker intentionally use
        # different values and cannot be switched safely as a live UI setting.
        "BROWSER_PAGE_PRIVATE_NETWORK_ACCESS",
        "BROWSER_PAGE_HEADLESS",
        # Existing environment-only host assembly and low-level tuning;
        # these fields have no settings-catalog edit surface.
        "RUNTIME_MEMORY_TRACING_ENABLED",
        "AKANE_PLUGIN_MARKET_INDEX",
        "AKANE_PLUGIN_DEPENDENCY_WHEELHOUSE",
        "AKANE_PLUGIN_DEPENDENCY_INDEX_URL",
        "AKANE_PLUGIN_RESULT_PREVIEW_CHARS",
        "AKANE_EXECUTION_RESOURCE_POLICY",
        "AKANE_EXECUTION_POLICIES",
        "PUBLIC_URL_DNS_FALLBACK_ENABLED",
        # Dedicated compaction transport and operation-evidence projection
        # are configured through the environment and MemCore integration.
        "MEMCORE_SUMMARY_API_KEY",
        "MEMCORE_SUMMARY_BASE_URL",
        "MEMCORE_SUMMARY_MODEL_NAME",
        "MEMCORE_SUMMARY_API_PROTOCOL",
        # Migration fallback; the abilities page owns exposure preferences.
        "ENABLE_PROGRESSIVE_CAPABILITY_DISCOVERY",
    }
)


@dataclass(frozen=True)
class SettingSpec:
    key: str
    category: str
    scope: str
    description: str
    sensitive: bool = False
    managed_in: str = ""


def _s(key, category, scope, description, *, sensitive=False, managed_in=""):
    return SettingSpec(key, category, scope, description, sensitive, managed_in)


_RUN = "运行模式 & 人设"
_EMB = "Embedding / 向量记忆"
_RET = "检索 / Prompt 缓存"
_DBG = "调试开关"
_MEM = "记忆参数"
_LLM = "LLM 密钥 & 接入"
_VIS = "视觉 / 图像理解"
_TTS = "语音 (TTS)"
_MUS = "系统音乐感知 / 在线歌词"
_PUB = "公开访问保护 & 限流"
_TOOL = "工具调用"
_QQ = "QQ / NapCat 桥接"
_BG = "后台 Worker"
_RM = "远程媒体 (yt-dlp)"
_OWNER = "主人身份"
_SRV = "服务监听"

# Display tiers only control the UI's default expand/collapse. Common groups
# come first; infrequently edited configuration folds into advanced groups.
TIER_COMMON = "common"
TIER_ADVANCED = "advanced"
VALID_TIERS = frozenset({TIER_COMMON, TIER_ADVANCED})

_ADVANCED_CATEGORIES = frozenset({_LLM, _EMB, _RET, _DBG, _MEM, _PUB, _BG, _RM, _OWNER, _SRV})

_SPECS: tuple[SettingSpec, ...] = (
    # 运行模式 & 人设
    _s("RUN_MODE", _RUN, SCOPE_RESTART, "运行模式"),
    _s("PERSONA_CONFIG_PATH", _RUN, SCOPE_RUNTIME, "自定义人设 TOML 文件路径（留空=内置默认）"),
    _s("PERSONA_VARIANT", _RUN, SCOPE_RUNTIME, "人设文件中的 variant 名"),
    # Embedding / 向量记忆
    _s("EMBEDDING_PROVIDER", _EMB, SCOPE_RESTART_CLIENT, "提供者：auto/huggingface/remote/jina/hashed"),
    _s("EMBEDDING_MODEL_NAME", _EMB, SCOPE_RESTART_CLIENT, "模型名或 HuggingFace 本地模型目录"),
    _s("EMBEDDING_BASE_URL", _EMB, SCOPE_RESTART_CLIENT, "远程 Embedding API 地址"),
    _s("EMBEDDING_API_KEY", _EMB, SCOPE_RESTART_CLIENT, "远程 Embedding API Key", sensitive=True),
    _s("EMBEDDING_DIMENSION", _EMB, SCOPE_RESTART_CLIENT, "远程 Embedding 输出维度"),
    _s("EMBEDDING_TIMEOUT_SECONDS", _EMB, SCOPE_RESTART_CLIENT, "远程 Embedding 请求超时秒数"),
    _s("EMBEDDING_DEVICE", _EMB, SCOPE_RESTART_CLIENT, "设备：空=自动/cuda/cpu"),
    _s("EMBEDDING_PRECISION", _EMB, SCOPE_RESTART_CLIENT, "本地推理精度：float32/float16/bfloat16；CPU 使用 float32"),
    _s("EMBEDDING_BATCH_SIZE", _EMB, SCOPE_RESTART_CLIENT, "本地模型推理批量上限（不截断文本）"),
    _s("EMBEDDING_IDLE_CACHE_SECONDS", _EMB, SCOPE_RESTART_CLIENT, "CUDA 空闲缓存回收秒数；0=禁用，模型权重保留"),
    _s("EMBEDDING_LOCAL_FILES_ONLY", _EMB, SCOPE_RESTART_CLIENT, "只用本地缓存/模型目录，避免启动联网下载"),
    _s("EMBEDDING_CACHE_FOLDER", _EMB, SCOPE_RESTART_CLIENT, "Embedding 缓存目录（留空=默认）"),
    _s("EMBEDDING_CACHE_SIZE", _EMB, SCOPE_RESTART_CLIENT, "Embedding 模型缓存大小"),
    _s("EMBEDDING_REINDEX_BATCH_SIZE", _EMB, SCOPE_RUNTIME, "重建索引批量大小"),
    _s("ENABLE_SEMANTIC_MEMORY", _EMB, SCOPE_RUNTIME, "启用语义记忆（长期事实/话题抽取）"),
    _s("ENABLE_SEMANTIC_REINFORCEMENT", _EMB, SCOPE_RUNTIME, "启用语义强化（跨会话话题追踪）"),
    # 检索 / Prompt 缓存
    _s("PRE_RETRIEVAL_DEFAULT_ENABLED", _RET, SCOPE_RUNTIME, "预检索默认开关（会话开始是否先检索）"),
    _s("PROMPT_CACHE_HINTS_ENABLED", _RET, SCOPE_RUNTIME, "启用 prompt cache hints（需模型支持）"),
    _s("PROMPT_CACHE_HINTS_FORCE", _RET, SCOPE_RUNTIME, "强制开启 cache hints（即使模型不在已知列表）"),
    _s("PROMPT_CACHE_NAMESPACE", _RET, SCOPE_RUNTIME, "缓存命名空间（区分实例，避免 key 冲突）"),
    _s("PROMPT_CACHE_RETENTION", _RET, SCOPE_RUNTIME, "缓存保留：空/in-memory/24h（PinAI 使用 in-memory）"),
    _s("LLM_PROMPT_AUDIT_ENABLED", _RET, SCOPE_RUNTIME, "记录最终回复 prompt 的长度/hash 审计（不记原文）"),
    _s("LLM_PROMPT_AUDIT_INCLUDE_AUX", _RET, SCOPE_RUNTIME, "审计也记录辅助 LLM 调用（默认只记 chat:final）"),
    # 调试开关
    _s("ROUTER_DEBUG", _DBG, SCOPE_RUNTIME, "路由调试日志（详细 JSON）"),
    _s("VERIFIER_DEBUG", _DBG, SCOPE_RUNTIME, "校验调试日志（详细 JSON）"),
    _s("FINAL_DEBUG", _DBG, SCOPE_RUNTIME, "最终输出调试日志（详细 JSON）"),
    # 记忆参数
    _s("DRIFT_PROBABILITY", _MEM, SCOPE_RUNTIME, "“走神”概率，偶尔插入不相关检索（0.0~1.0）"),
    _s("SUMMARY_TRIGGER_COUNT", _MEM, SCOPE_RUNTIME, "触发摘要的累积消息数"),
    _s("SUMMARY_BATCH_SIZE", _MEM, SCOPE_RUNTIME, "摘要批处理大小"),
    _s("EPISODIC_COMPACT_TRIGGER_COUNT", _MEM, SCOPE_RUNTIME, "情节记忆压缩触发阈值（条数）"),
    _s("EPISODIC_COMPACT_BATCH_SIZE", _MEM, SCOPE_RUNTIME, "情节记忆压缩批处理大小"),
    _s("EPISODIC_VISIBLE_MAX", _MEM, SCOPE_RUNTIME, "可见情节记忆最大条数"),
    _s("SEMANTIC_VISIBLE_LIMIT", _MEM, SCOPE_RUNTIME, "可见语义记忆最大条数（过多=prompt 太长）"),
    _s("SEMANTIC_REINFORCEMENT_LOOKBACK", _MEM, SCOPE_RUNTIME, "语义强化回溯窗口（跨会话）"),
    _s("SEMANTIC_REINFORCEMENT_MIN_OVERLAP", _MEM, SCOPE_RUNTIME, "语义强化最小重叠次数"),
    _s("MEMCORE_STORAGE_PATH", _MEM, SCOPE_RESTART_CLIENT, "memcore SQLite 路径（留空=默认）"),
    _s("MEMCORE_RETRIEVAL_MODE", _MEM, SCOPE_RESTART_CLIENT, "记忆读取：navigation=目录与原文，无 Embedding；hybrid=混合检索；重启后端生效"),
    _s("MEMCORE_VISIBLE_SCOPE", _MEM, SCOPE_RESTART_CLIENT, "memcore 可见长期记忆作用域：conversation/user"),
    _s("MEMORY_CROSS_CONVERSATION_ENABLED", _MEM, SCOPE_RUNTIME,
       "允许 QQ 主人私聊与群记忆按指定 conversation 互读；默认仍只读当前会话"),
    _s("OWNER_PRIVATE_SESSION_SHARED", _MEM, SCOPE_RESTART,
       "桌宠与主人 QQ 私聊共用记忆和养成状态（接续 QQ 历史，需重启后端）"),
    _s("OWNER_PRIVATE_GROUP_MEMORY_MIRROR", _MEM, SCOPE_RESTART,
       "将新的主人私人交流写入开启接收的群；需启用桌宠与主人私聊共用记忆，不复制工具或文件（需重启后端）"),
    _s("MEMCORE_ENABLE_FLAVOR", _MEM, SCOPE_RESTART_CLIENT, "memcore 情绪/口吻温度层"),
    _s("MEMCORE_SHADOW_COMPARE", _MEM, SCOPE_RUNTIME, "memcore 影子检索对比（不改变回复）"),
    _s(
        "MEMCORE_TOOL_CARD_INPUT_TOKEN_TRIGGER",
        _MEM,
        SCOPE_RESTART_CLIENT,
        "完整工具批次原位收卡线（供应商实际输入，含缓存命中）",
    ),
    _s(
        "MEMCORE_HISTORY_COMPACTION_RATIO",
        _MEM,
        SCOPE_RESTART_CLIENT,
        "已无可收工具卡时，历史摘要触发线相对一级线的比例（0 到 1 之间）",
    ),
    _s(
        "MEMCORE_CHARACTER_TOOL_CARD_INPUT_TOKEN_TRIGGER",
        _MEM,
        SCOPE_RESTART_CLIENT,
        "角色会话（含 QQ 群聊）独立一级收卡线（tokens；留空跟随全局/工作会话，记忆页管理）",
    ),
    _s(
        "MEMCORE_CHARACTER_HISTORY_COMPACTION_RATIO",
        _MEM,
        SCOPE_RESTART_CLIENT,
        "角色会话（含 QQ 群聊）独立二级历史摘要比例（留空跟随全局/工作会话，记忆页管理）",
    ),
    _s(
        "MEMCORE_CHARACTER_EPISODIC_VISIBLE_MAX",
        _MEM,
        SCOPE_RESTART_CLIENT,
        "角色会话（含 QQ 群聊）独立可见阶段摘要上限（留空跟随全局/工作会话，记忆页管理）",
    ),
    _s(
        "MEMCORE_CHARACTER_EPISODIC_COMPACT_TRIGGER_COUNT",
        _MEM,
        SCOPE_RESTART_CLIENT,
        "角色会话（含 QQ 群聊）独立触发长期语义压缩的阶段摘要数（留空跟随全局/工作会话，记忆页管理）",
    ),
    _s(
        "MEMCORE_CHARACTER_EPISODIC_COMPACT_BATCH_SIZE",
        _MEM,
        SCOPE_RESTART_CLIENT,
        "角色会话（含 QQ 群聊）独立每次长期语义压缩合并批大小（留空跟随全局/工作会话，记忆页管理）",
    ),
    _s(
        "MEMCORE_CHARACTER_SEMANTIC_VISIBLE_LIMIT",
        _MEM,
        SCOPE_RESTART_CLIENT,
        "角色会话（含 QQ 群聊）独立首屏展开长期记忆上限（留空跟随全局/工作会话，记忆页管理）",
    ),
    _s(
        "MEMCORE_COMPACTION_REQUEST_MODE",
        _MEM,
        SCOPE_RESTART_CLIENT,
        "二级摘要发送方式：independent=独立请求；chat_prefix=复用聊天前缀",
    ),
    _s(
        "MEMCORE_RETRIEVAL_RESULT_TOKEN_BUDGET",
        _MEM,
        SCOPE_RESTART_CLIENT,
        "memcore 单次检索结果 token 预算（0=不限）",
    ),
    _s(
        "MEMCORE_NATIVE_TIMELINE_PAGE_TOKEN_BUDGET",
        _MEM,
        SCOPE_RESTART_CLIENT,
        "memcore 原生时间线单页 token 上限",
    ),
    _s("MEMCORE_COMPACTION_WORKERS", _MEM, SCOPE_RESTART_CLIENT, "memcore 后台压缩全局 worker 数"),
    _s("MEMCORE_LLM_TIMEOUT_SECONDS", _MEM, SCOPE_RESTART_CLIENT, "memcore 单次摘要/语义请求超时秒数"),
    _s(
        "MEMCORE_COMPACTION_FAILURE_COOLDOWN_SECONDS",
        _MEM,
        SCOPE_RUNTIME,
        "memcore 压缩重试失败后的同 namespace 冷却秒数",
    ),
    # LLM 密钥 & 接入（密钥/接入由模型服务页管理）
    _s(
        "TEXT_API_KEY",
        _LLM,
        SCOPE_RESTART_CLIENT,
        "TEXT（辅助任务）API Key",
        sensitive=True,
        managed_in=MANAGED_MODEL_SERVICE,
    ),
    _s("TEXT_BASE_URL", _LLM, SCOPE_RESTART_CLIENT, "TEXT base_url", managed_in=MANAGED_MODEL_SERVICE),
    _s("TEXT_MODEL_NAME", _LLM, SCOPE_RESTART_CLIENT, "TEXT 模型名", managed_in=MANAGED_MODEL_SERVICE),
    _s(
        "TEXT_API_PROTOCOL",
        _LLM,
        SCOPE_RESTART_CLIENT,
        "TEXT 协议：auto/openai/anthropic/ollama",
        managed_in=MANAGED_MODEL_SERVICE,
    ),
    _s(
        "AUX_API_KEY",
        _LLM,
        SCOPE_RESTART_CLIENT,
        "AUX（额外辅助）API Key",
        sensitive=True,
        managed_in=MANAGED_MODEL_SERVICE,
    ),
    _s("AUX_BASE_URL", _LLM, SCOPE_RESTART_CLIENT, "AUX base_url", managed_in=MANAGED_MODEL_SERVICE),
    _s("AUX_MODEL_NAME", _LLM, SCOPE_RESTART_CLIENT, "AUX 模型名", managed_in=MANAGED_MODEL_SERVICE),
    _s("AUX_API_PROTOCOL", _LLM, SCOPE_RESTART_CLIENT, "AUX 协议", managed_in=MANAGED_MODEL_SERVICE),
    _s(
        "CHAT_API_KEY",
        _LLM,
        SCOPE_RESTART_CLIENT,
        "CHAT（聊天对话）API Key",
        sensitive=True,
        managed_in=MANAGED_MODEL_SERVICE,
    ),
    _s("CHAT_BASE_URL", _LLM, SCOPE_RESTART_CLIENT, "CHAT base_url", managed_in=MANAGED_MODEL_SERVICE),
    _s("CHAT_MODEL_NAME", _LLM, SCOPE_RESTART_CLIENT, "CHAT 主模型名", managed_in=MANAGED_MODEL_SERVICE),
    _s("CHAT_API_PROTOCOL", _LLM, SCOPE_RESTART_CLIENT, "CHAT 协议", managed_in=MANAGED_MODEL_SERVICE),
    _s(
        "CHAT_SUPPORTS_IMAGES",
        _LLM,
        SCOPE_RESTART_CLIENT,
        "聊天模型明确支持图片输入（仅当未配置独立视觉模型时作为回落）",
    ),
    _s("LLM_THINKING_MODE", _LLM, SCOPE_RUNTIME, "OpenAI 兼容思考模式：default/disabled/enabled"),
    _s("LLM_REASONING_EFFORT", _LLM, SCOPE_RUNTIME, "Responses 默认推理强度"),
    _s("LLM_AUX_REASONING_EFFORT", _LLM, SCOPE_RUNTIME, "Responses 辅助模型推理强度"),
    _s("LLM_CHAT_REASONING_EFFORT", _LLM, SCOPE_RUNTIME, "Responses 聊天模型推理强度"),
    _s("LLM_CHAT_REQUEST_TIMEOUT", _LLM, SCOPE_RESTART_CLIENT, "单次聊天模型请求超时（秒）", managed_in=MANAGED_MODEL_SERVICE),
    _s("LLM_DISABLE_RESPONSE_STORAGE", _LLM, SCOPE_RUNTIME, "禁止 Provider 保存 Responses 请求"),
    _s("LLM_CONTEXT_WINDOW", _LLM, SCOPE_RUNTIME, "模型上下文窗口提示值（0=自动）"),
    _s("LLM_AUTO_COMPACT_TOKEN_LIMIT", _LLM, SCOPE_RUNTIME, "Provider 自动压缩 token 提示值（0=关闭）"),
    # 视觉 / 图像理解（接入由模型服务页管理，行为开关本目录）
    _s("VISION_API_KEY", _VIS, SCOPE_RUNTIME, "视觉 API Key", sensitive=True, managed_in=MANAGED_MODEL_SERVICE),
    _s("VISION_BASE_URL", _VIS, SCOPE_RUNTIME, "视觉 base_url", managed_in=MANAGED_MODEL_SERVICE),
    _s("VISION_MODEL_NAME", _VIS, SCOPE_RUNTIME, "视觉模型名", managed_in=MANAGED_MODEL_SERVICE),
    _s("VISION_API_PROTOCOL", _VIS, SCOPE_RUNTIME, "视觉协议", managed_in=MANAGED_MODEL_SERVICE),
    _s("VISION_ENABLED", _VIS, SCOPE_RUNTIME, "视觉功能总开关"),
    _s("VISION_REQUEST_TIMEOUT", _VIS, SCOPE_RUNTIME, "单次视觉请求超时（秒）"),
    _s("VISION_PROMPT_VERSION", _VIS, SCOPE_RUNTIME, "视觉 prompt 版本"),
    _s("VISION_AUTO_SCENE_OBSERVE", _VIS, SCOPE_RUNTIME, "自动对场景触发视觉观察"),
    _s("VISION_AUTO_OUTFIT_OBSERVE", _VIS, SCOPE_RUNTIME, "自动对装扮触发视觉观察"),
    _s("VISION_MAX_IMAGE_BYTES", _VIS, SCOPE_RUNTIME, "单张图片最大字节数"),
    _s("VISION_MAX_IMAGE_INPUT_BYTES", _VIS, SCOPE_RUNTIME, "原始图片输入上限"),
    _s("VISION_IMAGE_TARGET_BYTES", _VIS, SCOPE_RUNTIME, "图片优化目标体积"),
    _s("VISION_IMAGE_MAX_PIXELS", _VIS, SCOPE_RUNTIME, "解码前像素上限"),
    _s("VISION_IMAGE_MAX_DIMENSION", _VIS, SCOPE_RUNTIME, "输出分辨率长边上限（0 不限制）"),
    _s("VISION_IMAGE_LOSSLESS_MAX_PIXELS", _VIS, SCOPE_RUNTIME, "尝试无损编码的像素上限（0 关闭）"),
    _s("VISION_IMAGE_MIN_GAIN_RATIO", _VIS, SCOPE_RUNTIME, "重编码最小收益比例"),
    _s("VISION_MAX_REQUEST_BODY_BYTES", _VIS, SCOPE_RUNTIME, "单次请求体图片预算"),
    _s("VISION_REQUEST_BODY_RESERVE_BYTES", _VIS, SCOPE_RUNTIME, "请求体预算预留字节"),
    _s("VISION_IMAGE_OUTPUT_FORMATS", _VIS, SCOPE_RUNTIME, "允许输出的图片格式"),
    _s("IMAGE_GENERATION_ENABLED", _VIS, SCOPE_RESTART_CLIENT, "云端图片生成/编辑总开关"),
    _s("IMAGE_GENERATION_BASE_URL", _VIS, SCOPE_RESTART_CLIENT, "图片生成 OpenAI 兼容 base_url"),
    _s("IMAGE_GENERATION_API_KEY", _VIS, SCOPE_RESTART_CLIENT, "图片生成 API Key", sensitive=True),
    _s("IMAGE_GENERATION_MODEL", _VIS, SCOPE_RESTART_CLIENT, "图片生成模型名"),
    _s("IMAGE_GENERATION_TIMEOUT_SECONDS", _VIS, SCOPE_RESTART_CLIENT, "图片生成总超时（秒）"),
    _s("IMAGE_GENERATION_MAX_INPUT_IMAGES", _VIS, SCOPE_RESTART_CLIENT, "单次最大参考图数量"),
    _s("IMAGE_GENERATION_MAX_OUTPUT_IMAGES", _VIS, SCOPE_RESTART_CLIENT, "单次最大生成图数量"),
    _s("IMAGE_GENERATION_MAX_IMAGE_BYTES", _VIS, SCOPE_RESTART_CLIENT, "单张参考图最大字节数"),
    _s("IMAGE_GENERATION_MAX_TOTAL_INPUT_BYTES", _VIS, SCOPE_RESTART_CLIENT, "参考图总字节上限"),
    _s("IMAGE_GENERATION_MAX_OUTPUT_BYTES", _VIS, SCOPE_RESTART_CLIENT, "单张生成图最大字节数"),
    _s("COVER_SONG_ENABLED", _TTS, SCOPE_RESTART_CLIENT, "本地 RVC 自动翻唱总开关"),
    _s("RVC_WEBUI_BASE_URL", _TTS, SCOPE_RESTART_CLIENT, "RVC WebUI 本地地址"),
    _s("RVC_ROOT_DIR", _TTS, SCOPE_RESTART_CLIENT, "RVC 安装目录（用于模型缓存指纹）"),
    _s("RVC_DEFAULT_MODEL", _TTS, SCOPE_RESTART_CLIENT, "RVC 默认翻唱音色模型"),
    _s("COVER_SONG_SEPARATION_MODEL", _TTS, SCOPE_RESTART_CLIENT, "翻唱主唱/伴奏分离模型"),
    _s("COVER_SONG_DEFAULT_OUTPUT_FORMAT", _TTS, SCOPE_RESTART_CLIENT, "翻唱默认输出格式"),
    _s("COVER_SONG_DEFAULT_DELIVERY", _TTS, SCOPE_RESTART_CLIENT, "翻唱默认交付方式"),
    _s("COVER_SONG_TIMEOUT_SECONDS", _TTS, SCOPE_RESTART_CLIENT, "翻唱任务总超时（秒）"),
    _s("COVER_SONG_MAX_DURATION_SECONDS", _TTS, SCOPE_RESTART_CLIENT, "单首翻唱最大时长（秒）"),
    _s("COVER_SONG_MAX_INPUT_BYTES", _TTS, SCOPE_RESTART_CLIENT, "单首翻唱输入字节上限"),
    _s("LOCAL_MEDIA_EXECUTOR_BASE_URL", _TTS, SCOPE_RESTART_CLIENT, "本地媒体能力宿主地址"),
    _s("LOCAL_MEDIA_EXECUTOR_TIMEOUT_SECONDS", _TTS, SCOPE_RESTART_CLIENT, "本地媒体能力任务超时（秒）"),
    # 语音 (TTS)（多数已由能力域 voice profile 管理）
    _s("TTS_VOICE", _TTS, SCOPE_RESTART_CLIENT, "Edge TTS 语音角色", managed_in=MANAGED_CAPABILITIES),
    _s("TTS_RATE", _TTS, SCOPE_RESTART_CLIENT, "Edge TTS 语速"),
    _s("TTS_VOLUME", _TTS, SCOPE_RESTART_CLIENT, "Edge TTS 音量"),
    _s("TTS_PITCH", _TTS, SCOPE_RESTART_CLIENT, "Edge TTS 音调"),
    _s("WHISPER_CACHE_DIR", _TTS, SCOPE_RESTART_CLIENT, "Whisper / faster-whisper 模型缓存目录（留空=默认）"),
    _s("AKANE_LOCAL_WHISPER_MODEL", _TTS, SCOPE_RESTART_CLIENT, "本地 Whisper 模型", managed_in=MANAGED_CAPABILITIES),
    _s("AKANE_LOCAL_ASR_DEVICE", _TTS, SCOPE_RESTART_CLIENT, "本地 ASR 设备", managed_in=MANAGED_CAPABILITIES),
    _s("AKANE_LOCAL_ASR_COMPUTE_TYPE", _TTS, SCOPE_RESTART_CLIENT, "本地 ASR 计算类型", managed_in=MANAGED_CAPABILITIES),
    _s("AKANE_LOCAL_RVC_SEPARATION_MODEL", _TTS, SCOPE_RESTART_CLIENT, "本地 RVC 分离模型", managed_in=MANAGED_CAPABILITIES),
    _s("STREAMING_TTS_ENABLED", _TTS, SCOPE_RUNTIME, "流式 TTS（边生成边播放）", managed_in=MANAGED_CAPABILITIES),
    _s(
        "GPT_SOVITS_TTS_TIMEOUT_SECONDS",
        _TTS,
        SCOPE_RUNTIME,
        "GPT-SoVITS 请求超时（秒）",
        managed_in=MANAGED_CAPABILITIES,
    ),
    _s("GPT_SOVITS_TEXT_LANG", _TTS, SCOPE_RUNTIME, "GPT-SoVITS 文本语言", managed_in=MANAGED_CAPABILITIES),
    _s("GPT_SOVITS_MEDIA_TYPE", _TTS, SCOPE_RUNTIME, "GPT-SoVITS 输出媒体类型", managed_in=MANAGED_CAPABILITIES),
    _s("GPT_SOVITS_STREAMING_MODE", _TTS, SCOPE_RUNTIME, "GPT-SoVITS 流式模式", managed_in=MANAGED_CAPABILITIES),
    _s(
        "GPT_SOVITS_PARALLEL_INFER", _TTS, SCOPE_RUNTIME, "GPT-SoVITS 并行推理（可空）", managed_in=MANAGED_CAPABILITIES
    ),
    _s("GPT_SOVITS_SPLIT_BUCKET", _TTS, SCOPE_RUNTIME, "GPT-SoVITS 分桶（可空）", managed_in=MANAGED_CAPABILITIES),
    _s("GPT_SOVITS_BATCH_SIZE", _TTS, SCOPE_RUNTIME, "GPT-SoVITS 批大小（可空）", managed_in=MANAGED_CAPABILITIES),
    _s("GPT_SOVITS_SPEED_FACTOR", _TTS, SCOPE_RUNTIME, "GPT-SoVITS 语速系数（可空）", managed_in=MANAGED_CAPABILITIES),
    _s(
        "GPT_SOVITS_FRAGMENT_INTERVAL",
        _TTS,
        SCOPE_RUNTIME,
        "GPT-SoVITS 片段间隔（可空）",
        managed_in=MANAGED_CAPABILITIES,
    ),
    _s("GPT_SOVITS_TEXT_SPLIT_METHOD", _TTS, SCOPE_RUNTIME, "GPT-SoVITS 文本切分方法", managed_in=MANAGED_CAPABILITIES),
    _s("FUN_ASR_REALTIME_ENABLED", _TTS, SCOPE_RUNTIME, "Fun-ASR 实时转写开关", managed_in=MANAGED_CAPABILITIES),
    _s("DASHSCOPE_API_KEY", _TTS, SCOPE_RESTART_CLIENT, "百炼 API Key", sensitive=True, managed_in=MANAGED_CAPABILITIES),
    _s("DASHSCOPE_API_HOST", _TTS, SCOPE_RESTART_CLIENT, "百炼业务空间 API Host", managed_in=MANAGED_CAPABILITIES),
    _s("FUN_ASR_REALTIME_MODEL", _TTS, SCOPE_RUNTIME, "Fun-ASR 实时模型", managed_in=MANAGED_CAPABILITIES),
    _s("FUN_ASR_AUDIO_FORMAT", _TTS, SCOPE_RUNTIME, "Fun-ASR 音频格式", managed_in=MANAGED_CAPABILITIES),
    _s("FUN_ASR_SAMPLE_RATE", _TTS, SCOPE_RUNTIME, "Fun-ASR 采样率", managed_in=MANAGED_CAPABILITIES),
    _s("FUN_ASR_MAX_SENTENCE_SILENCE", _TTS, SCOPE_RUNTIME, "Fun-ASR 最大句内静音毫秒数", managed_in=MANAGED_CAPABILITIES),
    _s("FUN_ASR_VOCABULARY_ID", _TTS, SCOPE_RUNTIME, "Fun-ASR 热词表 ID", managed_in=MANAGED_CAPABILITIES),
    # 系统音乐感知 / 在线歌词
    _s(
        "MUSIC_ONLINE_LYRICS_ENABLED",
        _MUS,
        SCOPE_RUNTIME,
        "允许按系统媒体歌名/歌手访问在线歌词",
        managed_in=MANAGED_CAPABILITIES,
    ),
    _s(
        "MUSIC_ONLINE_LYRICS_PROVIDERS",
        _MUS,
        SCOPE_RUNTIME,
        "歌词 provider 顺序（逗号分隔）",
        managed_in=MANAGED_CAPABILITIES,
    ),
    # 公开访问保护 & 限流（启动时构造 guard）
    _s("PUBLIC_GUARD_ENABLED", _PUB, SCOPE_RESTART_CLIENT, "公开访问保护总开关"),
    _s("MAX_CONCURRENT_THINKS", _PUB, SCOPE_RESTART_CLIENT, "最大并发 /think 请求数"),
    _s("DAILY_THINK_LIMIT", _PUB, SCOPE_RESTART_CLIENT, "每日 /think 请求上限"),
    _s("PUBLIC_BUSY_MESSAGE", _PUB, SCOPE_RESTART_CLIENT, "繁忙提示语（用户可见）"),
    _s("PUBLIC_DAILY_LIMIT_MESSAGE", _PUB, SCOPE_RESTART_CLIENT, "每日限额提示语（用户可见）"),
    # 工具调用
    _s("TOOL_ROUND_HARD_LIMIT", _TOOL, SCOPE_RUNTIME, "可选的单回合工具批次硬上限；0=不限制"),
    _s("TOOL_MAX_PARALLEL", _TOOL, SCOPE_RESTART, "每批命令及只读工具的实际并发数（1–64）；超额排队，执行器与模型提示共用；不是后台任务/子代理上限"),
    _s("TOOL_ROUND_WARNING_REMAINING", _TOOL, SCOPE_RUNTIME, "有限工具轮接近上限时的一次性续作提醒阈值；0=关闭"),
    _s("ENABLE_NATIVE_TOOL_DECISION", _TOOL, SCOPE_RUNTIME, "native tool 通道总开关（默认开启；不支持的 provider 才回退兼容路径）"),
    _s("WEB_SEARCH_MCP_TIMEOUT_SECONDS", _TOOL, SCOPE_RESTART_CLIENT, "AnySearch MCP 单次调用超时（秒）"),
    _s("CHAT_MODEL_DECISION_MAX_ATTEMPTS", _TOOL, SCOPE_RUNTIME, "模型决策未形成合法工具调用或交付时的生成次数"),
    _s("NATIVE_TOOL_DECISION_ALLOWLIST", _TOOL, SCOPE_RUNTIME, "native tool 允许列表；* 表示当前场景选中的全部工具"),
    _s(
        "AKANE_WORKSPACE_ROOT",
        _TOOL,
        SCOPE_RESTART_CLIENT,
        "单一文件工作区路径（named instance 必须位于实例根）",
        managed_in=MANAGED_DEPLOYMENT,
    ),
    _s("AKANE_WORKSPACE_MAX_READ_BYTES", _TOOL, SCOPE_RESTART_CLIENT, "单个工作区文件最大直接读取字节数"),
    # QQ / NapCat 桥接
    _s(
        "QQ_BRIDGE_ENABLED",
        _QQ,
        SCOPE_RESTART,
        "QQ 桥总开关（local-default 使用；named instance 由 manifest 决定）",
        managed_in=MANAGED_DEPLOYMENT,
    ),
    _s(
        "QQ_ONEBOT_HTTP_URL",
        _QQ,
        SCOPE_RESTART,
        "当前实例的 OneBot HTTP 服务地址",
        managed_in=MANAGED_DEPLOYMENT,
    ),
    _s(
        "QQ_CHANNEL_PROFILE_REF",
        _QQ,
        SCOPE_RESTART,
        "部署侧 QQ profile 引用（必须匹配 manifest）",
        managed_in=MANAGED_DEPLOYMENT,
    ),
    _s(
        "QQ_BOT_QQ",
        _QQ,
        SCOPE_RESTART,
        "当前实例独占绑定的 Bot QQ",
        managed_in=MANAGED_DEPLOYMENT,
    ),
    _s(
        "QQ_WEBHOOK_SECRET",
        _QQ,
        SCOPE_RESTART,
        "QQ webhook Bearer secret",
        sensitive=True,
        managed_in=MANAGED_DEPLOYMENT,
    ),
    _s(
        "QQ_ONEBOT_ACCESS_TOKEN",
        _QQ,
        SCOPE_RESTART,
        "OneBot HTTP access token",
        sensitive=True,
        managed_in=MANAGED_DEPLOYMENT,
    ),
    _s(
        "QQ_ONEBOT_CACHE_ROOTS",
        _QQ,
        SCOPE_RESTART,
        "OneBot 本地缓存可信根目录（分号分隔）",
        sensitive=True,
        managed_in=MANAGED_DEPLOYMENT,
    ),
    _s("QQ_CHARACTER_PACK_ID", _QQ, SCOPE_RUNTIME, "QQ 文字聊天默认角色包 id"),
    _s("QQ_REPLY_MODE", _QQ, SCOPE_RUNTIME, "QQ 回复投递模式：text/voice/both"),
    _s(
        "QQ_STREAM_IMMEDIATE_SEGMENTS",
        _QQ,
        SCOPE_RUNTIME,
        "每回合即时推送的流式文字气泡数；0=不限，正数超出后会在回合结束时合并补发",
    ),
    _s("QQ_TTS_PROFILE_USER_ID", _QQ, SCOPE_RUNTIME, "QQ 语音合成读取的本地能力 profile"),
    _s("QQ_WEB_SEARCH_PROFILE_USER_ID", _QQ, SCOPE_RUNTIME, "QQ 联网搜索读取的本地能力 profile"),
    _s("QQ_VOICE_MAX_SEGMENTS", _QQ, SCOPE_RUNTIME, "QQ 语音最多合成的 segment 数"),
    _s("QQ_GROUP_PLAINTEXT_ENABLED", _QQ, SCOPE_RUNTIME, "允许群聊明文（非 JSON 卡片）模式"),
    _s(
        "QQ_GROUP_PASSIVE_MEMORY_MODE",
        _QQ,
        SCOPE_RUNTIME,
        "未触发 Bot 的群消息记忆策略：all/denylist/off（旧 allowlist 自动迁移为 all）",
    ),
    _s(
        "QQ_GROUP_PASSIVE_MEMORY_GROUP_IDS",
        _QQ,
        SCOPE_RUNTIME,
        "被动群记忆 denylist 群号（逗号、分号或空白分隔；旧 allowlist 值不再作为门控）",
    ),
    _s("QQ_GROUP_ATTENTION_MODE", _QQ, SCOPE_RUNTIME, "普通群消息注意力模式：off/engaged/adaptive"),
    _s("QQ_GROUP_ATTENTION_TTL_SECONDS", _QQ, SCOPE_RUNTIME, "群聊参与后的注意力窗口秒数"),
    _s("QQ_GROUP_ATTENTION_DELAY_SECONDS", _QQ, SCOPE_RUNTIME, "普通群消息注意力判断延迟秒数"),
    _s("QQ_GROUP_ATTENTION_IDLE_COOLDOWN_SECONDS", _QQ, SCOPE_RUNTIME, "非活跃群环境观察冷却秒数"),
    _s("QQ_ATTACHMENT_DEBOUNCE_SECONDS", _QQ, SCOPE_RUNTIME, "附件去抖间隔（秒）"),
    _s("QQ_ATTACHMENT_READY_WAIT_SECONDS", _QQ, SCOPE_RUNTIME, "附件就绪等待时间（秒）"),
    _s("QQ_REPLY_SEGMENT_DELAY_SECONDS", _QQ, SCOPE_RUNTIME, "多消息段发送间隔（秒）"),
    _s("QQ_REPLY_SEGMENT_DELAY_JITTER_SECONDS", _QQ, SCOPE_RUNTIME, "多消息段发送间隔随机抖动上限（秒）"),
    _s("QQ_EVENT_MAX_AGE_SECONDS", _QQ, SCOPE_RUNTIME, "事件最大有效时间（秒），超时丢弃"),
    _s("QQ_ALLOW_STALE_EVENTS", _QQ, SCOPE_RUNTIME, "允许处理过期事件"),
    _s("QQ_ATTACHMENT_DOWNLOAD_TIMEOUT", _QQ, SCOPE_RUNTIME, "附件下载超时（秒）"),
    _s("QQ_ATTACHMENT_MAX_BYTES", _QQ, SCOPE_RUNTIME, "附件下载最大字节数"),
    _s("QQ_ATTACHMENT_SOURCE_LOCATOR_TTL_SECONDS", _QQ, SCOPE_RUNTIME, "附件私有重试定位保留秒数（0=关闭）"),
    _s("QQ_GROUP_MEDIA_CACHE_RETENTION_DAYS", _QQ, SCOPE_RUNTIME, "群聊图片/语音缓存未使用保留天数（0=不自动回收；收到群聊媒体时每日后台清理）"),
    _s("QQ_TEXT_ATTACHMENT_MAX_READ_BYTES", _QQ, SCOPE_RUNTIME, "QQ 文本消息附件最大读取字节数"),
    # 后台 Worker（启动时构造 runner）
    _s("BACKGROUND_DEFAULT_WORKERS", _BG, SCOPE_RESTART_CLIENT, "默认并发 Worker 数"),
    _s("BACKGROUND_ATTACHMENT_WORKERS", _BG, SCOPE_RESTART_CLIENT, "附件处理并发 Worker 数"),
    _s("BACKGROUND_SUBAGENT_WORKERS", _BG, SCOPE_RESTART_CLIENT, "工作会话并发上限（0=不限制，重启后端生效）"),
    # 远程媒体 (yt-dlp)
    _s("REMOTE_MEDIA_YTDLP_COOKIEFILE", _RM, SCOPE_RUNTIME, "Cookie 文件路径（需登录的平台）", sensitive=True),
    _s("REMOTE_MEDIA_YTDLP_USER_AGENT", _RM, SCOPE_RUNTIME, "自定义 User-Agent"),
    _s("REMOTE_MEDIA_YTDLP_REFERER", _RM, SCOPE_RUNTIME, "Referer 头"),
    # Web 身份模式
    _s("WEB_OWNER_PROFILE_USER_ID", _OWNER, SCOPE_RUNTIME, "QQ 语音、搜索与能力权限共用的主人 profile"),
    _s("MASTER_QQ", _OWNER, SCOPE_RUNTIME, "主人 QQ 号（留空=私聊独立身份）"),
    # 服务监听（启动脚本读取）
    _s(
        "AKANE_ADMIN_TOKEN",
        _SRV,
        SCOPE_RESTART,
        "named instance 管理写接口 Bearer token",
        sensitive=True,
        managed_in=MANAGED_DEPLOYMENT,
    ),
    _s(
        "AKANE_DESKTOP_SATELLITE_TOKEN",
        _SRV,
        SCOPE_RESTART,
        "Desktop Satellite 实例级设备凭据",
        sensitive=True,
        managed_in=MANAGED_DEPLOYMENT,
    ),
    _s("HOST", _SRV, SCOPE_RESTART, "监听地址", managed_in=MANAGED_DEPLOYMENT),
    _s("PORT", _SRV, SCOPE_RESTART, "监听端口", managed_in=MANAGED_DEPLOYMENT),
)


def declared_keys() -> set[str]:
    return {spec.key for spec in _SPECS}


_SPEC_BY_KEY = {spec.key: spec for spec in _SPECS}


def get_spec(key: str) -> SettingSpec | None:
    return _SPEC_BY_KEY.get(key)


def is_runtime_editable(key: str) -> bool:
    """Whether a switch may be edited from the settings catalog UI. Qualifies
    only if it is runtime-scope, non-sensitive, AND not owned by another
    surface (managed_in == ""). Fields managed by the model-service or
    capabilities page stay read-only here so the same value never has two
    competing edit surfaces — the catalog links to that page instead."""
    spec = _SPEC_BY_KEY.get(key)
    return bool(spec is not None and spec.scope == SCOPE_RUNTIME and not spec.sensitive and not spec.managed_in)


MEMORY_RESTART_KEYS = frozenset({"OWNER_PRIVATE_SESSION_SHARED", "OWNER_PRIVATE_GROUP_MEMORY_MIRROR"})


def is_restart_editable(key: str) -> bool:
    spec = get_spec(key)
    return bool(key in MEMORY_RESTART_KEYS and spec and spec.scope == SCOPE_RESTART
                and not spec.sensitive and not spec.managed_in)


def is_setting_editable(key: str) -> bool:
    return is_runtime_editable(key) or is_restart_editable(key)


def _type_label(field: Any) -> str:
    annotation = getattr(field, "annotation", None)
    simple = {bool: "bool", int: "int", float: "float", str: "str"}
    if annotation in simple:
        return simple[annotation]
    text = str(annotation)
    # e.g. "typing.Optional[bool]" / "bool | None" -> keep it readable
    for name in ("bool", "int", "float", "str"):
        if name in text:
            return f"{name}?" if "None" in text or "Optional" in text else name
    return getattr(annotation, "__name__", None) or text


def build_settings_catalog(config_module: Any = config, *, saved_overrides: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Build the read-only catalog. Current values are read live from
    `config_module`; sensitive fields never include their value (only whether
    they are set)."""
    fields = config.Settings.model_fields
    groups: dict[str, list[dict[str, Any]]] = {}
    order: list[str] = []
    for spec in _SPECS:
        field = fields.get(spec.key)
        current = getattr(config_module, spec.key, None)
        entry: dict[str, Any] = {
            "key": spec.key,
            "scope": spec.scope,
            "sensitive": spec.sensitive,
            "managedIn": spec.managed_in,
            "description": spec.description,
            "type": _type_label(field) if field is not None else type(current).__name__,
            "editable": is_setting_editable(spec.key),
        }
        if spec.sensitive:
            # Never expose the value or default of a secret — only whether it is set.
            entry["isSet"] = bool(str(current if current is not None else "").strip())
        else:
            entry["default"] = field.default if field is not None else None
            entry["current"] = current
            if is_restart_editable(spec.key):
                desired = (saved_overrides or {}).get(spec.key, current)
                entry.update(desired=desired, pendingRestart=desired != current)
        if spec.category not in groups:
            groups[spec.category] = []
            order.append(spec.category)
        groups[spec.category].append(entry)
    return {
        "schemaVersion": 1,
        "scopeLegend": {
            SCOPE_RUNTIME: "改动立即生效",
            SCOPE_RESTART: "需重启后端生效",
            SCOPE_RESTART_CLIENT: "需重建对应子系统/重启生效",
        },
        "categories": [
            {
                "category": name,
                "tier": TIER_ADVANCED if name in _ADVANCED_CATEGORIES else TIER_COMMON,
                "settings": groups[name],
            }
            for name in order
        ],
    }
