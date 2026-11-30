"""Default lyric search implementation; no host imports, caches or player state."""
from __future__ import annotations

import contextlib
from difflib import SequenceMatcher
import importlib
import importlib.util
import io
import re
import types
import unicodedata

from akane_plugin import Plugin

MAX_LRC_CHARS = 256_000
INPUT_SCHEMA = {
    "type": "object", "properties": {
        "query": {"type": "string", "minLength": 1, "maxLength": 321},
        "providers": {"type": "array", "maxItems": 8,
                      "items": {"type": "string", "minLength": 1}},
        "title": {"type": "string", "maxLength": 160},
        "artist": {"type": "string", "maxLength": 160},
        "duration_seconds": {"type": "number", "minimum": 0, "maximum": 86400},
    }, "required": ["query", "providers"], "additionalProperties": False,
}
OUTPUT_SCHEMA = {
    "type": "object", "properties": {
        "status": {"type": "string", "enum": ["ready", "not-found", "unavailable"]},
        "reason": {"type": "string", "maxLength": 80},
        "lrc": {"type": "string", "maxLength": MAX_LRC_CHARS},
    }, "required": ["status", "reason", "lrc"], "additionalProperties": False,
}

_SYNCED_LINE_RE = re.compile(r"\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\]")
_COMPACT_RE = re.compile(r"[^\w\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+", re.UNICODE)
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_ARTIST_SPLIT_RE = re.compile(
    r"\s*(?:/|／|,|，|;|；|&|＆|、|\+|×|(?<![a-z])feat\.?(?![a-z])|(?<![a-z])ft\.?(?![a-z])|(?<![a-z])with(?![a-z]))\s*",
    re.IGNORECASE,
)
_PAREN_GROUP_RE = re.compile(r"\(([^)]*)\)|（([^）]*)）|\[([^\]]*)\]|【([^】]*)】")
_TRAILING_ANY_PAREN_RE = re.compile(r"\s*(?:\([^)]*\)|（[^）]*）|\[[^\]]*\]|【[^】]*】)\s*$")
_TRAILING_FEAT_RE = re.compile(r"\s+(?:(?<![a-z])feat\.?(?![a-z])|(?<![a-z])ft\.?(?![a-z]))\s+.+$", re.IGNORECASE)
_TITLE_NOISE_KEYWORDS = (
    r"(?<![a-z])official(?![a-z])|(?<![a-z])mv(?![a-z])|(?<![a-z])music\s*video(?![a-z])|"
    r"(?<![a-z])audio(?![a-z])|(?<![a-z])lyrics?(?![a-z])|歌词|完整版|纯享版?|高清|无损|高音质|"
    r"(?<![a-z])live(?![a-z])|现场版?|演唱会|巡演|(?<![a-z])concert(?![a-z])|"
    r"(?<![a-z])remaster(?:ed)?(?![a-z])|(?<![a-z])radio\s*edit(?![a-z])|"
    r"(?<![a-z])single\s*version(?![a-z])|(?<![a-z])album\s*version(?![a-z])|"
    r"重制版|原版|(?<![a-z])ost(?![a-z])|主题曲|片尾曲|片头曲|插曲|推广曲|"
    r"(?<![a-z])feat\.?(?![a-z])|(?<![a-z])ft\.?(?![a-z])"
)
_TRAILING_NOISE_PAREN_RE = re.compile(
    rf"\s*(?:\([^)]*(?:{_TITLE_NOISE_KEYWORDS})[^)]*\)"
    rf"|（[^）]*(?:{_TITLE_NOISE_KEYWORDS})[^）]*）"
    rf"|\[[^\]]*(?:{_TITLE_NOISE_KEYWORDS})[^\]]*\]"
    rf"|【[^】]*(?:{_TITLE_NOISE_KEYWORDS})[^】]*】)\s*$",
    re.IGNORECASE,
)
_TRAILING_NOISE_DASH_RE = re.compile(
    r"\s*[-–—]\s*(?:(?<![a-z])live(?![a-z])(?:\s*(?:版|at\b.*|in\b.*|\d{4}.*))?|现场版?|演唱会.*|"
    r"(?<![a-z])remaster(?:ed)?(?:\s*\d{4})?|(?<![a-z])radio\s*edit(?![a-z])|"
    r"(?<![a-z])single\s*version(?![a-z])|(?<![a-z])album\s*version(?![a-z]))\s*$",
    re.IGNORECASE,
)
_NON_ORIGINAL_VARIANT_RE = re.compile(
    r"原唱|翻唱|(?<![a-z])cover(?![a-z])|伴奏|纯音乐|(?<![a-z])instrumental(?![a-z])|"
    r"(?<![a-z])off\s*vocal(?![a-z])|(?<![a-z])karaoke(?![a-z])|"
    r"钢琴版|吉他版|八音盒|铃声|治愈版|女声版|男声版|烟嗓版|抒情版|正式版|"
    r"变速|降调|升调|(?<![a-z])sped\s*up(?![a-z])|(?<![a-z])slowed(?![a-z])|"
    r"(?<![a-z])nightcore(?![a-z])|(?<![a-z])dj(?![a-z])|(?<![a-z])remix(?![a-z])|"
    r"(?<![a-z])mashup(?![a-z])|串烧|(?<![a-z])beats?(?![a-z])|(?<![a-z])8d(?![a-z])",
    re.IGNORECASE,
)
_SHORT_VERSION_RE = re.compile(
    r"(?<![a-z])(?:tv|game|anime|movie|short)\s*size(?![a-z])|(?<![a-z])short\s*ver\.?(?![a-z])",
    re.IGNORECASE,
)
_CV_PREFIX_RE = re.compile(r"^(?:cv|c\.v\.|vo\.?|vocal)\s*[:：.\-·\s]\s*", re.IGNORECASE)

# Canonicalize common Traditional Chinese and Japanese Shinjitai/Kyujitai kanji
# variants to a single Simplified form for script-agnostic title/artist matching
# (e.g. "雨宫天" <-> "雨宮天", "高桥李依" <-> "高橋李依", "樱之诗" <-> "櫻ノ詩").
_CJK_VARIANT_MAP = {
    "亞": "亚", "亜": "亚", "來": "来", "兩": "两", "両": "两", "優": "优", "偽": "伪",
    "傳": "传", "伝": "传", "傾": "倾", "僅": "仅", "働": "动", "價": "价", "価": "价",
    "儀": "仪", "億": "亿", "倫": "伦", "傑": "杰", "側": "侧", "兒": "儿", "児": "儿",
    "內": "内", "冊": "册", "凜": "凛", "涼": "凉", "劉": "刘", "劍": "剑", "剣": "剑",
    "劑": "剂", "剤": "剂", "劇": "剧", "動": "动", "務": "务", "勝": "胜", "勞": "劳",
    "労": "劳", "勢": "势", "勸": "劝", "勧": "劝", "勵": "励", "匯": "汇", "區": "区",
    "協": "协", "單": "单", "単": "单", "衛": "卫", "卻": "却", "廠": "厂", "廳": "厅",
    "庁": "厅", "歷": "历", "歴": "历", "壓": "压", "圧": "压", "參": "参", "雙": "双",
    "發": "发", "発": "发", "變": "变", "変": "变", "號": "号", "吳": "吴", "嘆": "叹",
    "鳴": "鸣", "喚": "唤", "嗎": "吗", "嗚": "呜", "嘩": "哗", "響": "响", "嚴": "严",
    "囑": "嘱", "國": "国", "圍": "围", "園": "园", "圓": "圆", "圖": "图", "團": "团",
    "場": "场", "報": "报", "塵": "尘", "境": "境", "壞": "坏", "壊": "坏", "壯": "壮",
    "壽": "寿", "夢": "梦", "夾": "夹", "奪": "夺", "奮": "奋", "獎": "奖", "奧": "奥",
    "妝": "妆", "娛": "娱", "娯": "娱", "嬰": "婴", "孫": "孙", "學": "学", "宮": "宫",
    "寧": "宁", "實": "实", "実": "实", "審": "审", "寫": "写", "寬": "宽", "寛": "宽",
    "寵": "宠", "寶": "宝", "將": "将", "專": "专", "専": "专", "尋": "寻", "對": "对",
    "対": "对", "導": "导", "層": "层", "屆": "届", "屬": "属", "岡": "冈", "島": "岛",
    "嶋": "岛", "峽": "峡", "嵐": "岚", "嶺": "岭", "嶽": "岳", "巖": "岩", "﨑": "崎",
    "歲": "岁", "歳": "岁", "歸": "归", "帰": "归", "師": "师", "帳": "帐", "帶": "带",
    "帯": "带", "幀": "帧", "幫": "帮", "幣": "币", "幹": "干", "幾": "几", "庫": "库",
    "廣": "广", "広": "广", "廢": "废", "廃": "废", "張": "张", "彈": "弹", "弾": "弹",
    "強": "强", "彥": "彦", "徹": "彻", "徵": "征", "徑": "径", "從": "从", "従": "从",
    "復": "复", "徳": "德", "憶": "忆", "懷": "怀", "懐": "怀", "懸": "悬", "憂": "忧",
    "愛": "爱", "戀": "恋", "惠": "惠", "恵": "惠", "戰": "战", "戦": "战", "戲": "戏",
    "戯": "戏", "擊": "击", "撃": "击", "攝": "摄", "摂": "摄", "斷": "断", "無": "无",
    "時": "时", "晝": "昼", "曉": "晓", "暁": "晓", "暉": "晖", "書": "书", "會": "会",
    "東": "东", "條": "条", "楊": "杨", "極": "极", "楓": "枫", "榮": "荣", "栄": "荣",
    "構": "构", "槍": "枪", "樂": "乐", "楽": "乐", "樓": "楼", "標": "标", "樣": "样",
    "様": "样", "樹": "树", "橋": "桥", "機": "机", "檢": "检", "検": "检", "櫻": "樱",
    "桜": "樱", "權": "权", "権": "权", "歡": "欢", "歓": "欢", "歩": "步", "殘": "残",
    "殺": "杀", "氣": "气", "気": "气", "決": "决", "沒": "没", "淚": "泪", "涙": "泪",
    "淨": "净", "浄": "净", "淺": "浅", "淵": "渊", "溫": "温", "測": "测", "滿": "满",
    "満": "满", "漢": "汉", "潔": "洁", "潛": "潜", "潤": "润", "濁": "浊", "濃": "浓",
    "澤": "泽", "沢": "泽", "濱": "滨", "浜": "滨", "濟": "济", "済": "济", "濤": "涛",
    "濫": "滥", "濕": "湿", "滅": "灭", "瀧": "泷", "滝": "泷", "瀨": "濑", "瀬": "濑",
    "灣": "湾", "燈": "灯", "煙": "烟", "煩": "烦", "燒": "烧", "焼": "烧", "熱": "热",
    "為": "为", "爲": "为", "點": "点", "爺": "爷", "爾": "尔", "牆": "墙", "牽": "牵",
    "犧": "牺", "犠": "牺", "狀": "状", "狹": "狭", "獨": "独", "獄": "狱", "獅": "狮",
    "貓": "猫", "獸": "兽", "獣": "兽", "獻": "献", "現": "现", "環": "环", "瓔": "璎",
    "瑩": "莹", "電": "电", "畫": "画", "異": "异", "當": "当", "疇": "畴", "疊": "叠",
    "畳": "叠", "療": "疗", "癒": "愈", "盡": "尽", "監": "监", "盤": "盘", "盧": "卢",
    "眞": "真", "眾": "众", "衆": "众", "睜": "睁", "礎": "础", "禮": "礼", "禪": "禅",
    "離": "离", "種": "种", "稱": "称", "稲": "稻", "穀": "谷", "積": "积", "穩": "稳",
    "穏": "稳", "穫": "获", "窓": "窗", "窮": "穷", "窺": "窥", "競": "竞", "筆": "笔",
    "築": "筑", "節": "节", "範": "范", "篤": "笃", "簡": "简", "簫": "箫", "簽": "签",
    "籠": "笼", "純": "纯", "紙": "纸", "級": "级", "紛": "纷", "紡": "纺", "細": "细",
    "紳": "绅", "紹": "绍", "終": "终", "組": "组", "結": "结", "絕": "绝", "絶": "绝",
    "絡": "络", "給": "给", "統": "统", "絲": "丝", "絹": "绢", "經": "经", "経": "经",
    "綜": "综", "綠": "绿", "緑": "绿", "維": "维", "綱": "纲", "網": "网", "綴": "缀",
    "綿": "绵", "緊": "紧", "緋": "绯", "線": "线", "締": "缔", "編": "编", "緩": "缓",
    "緯": "纬", "練": "练", "緣": "缘", "縁": "缘", "縛": "缚", "縣": "县", "縫": "缝",
    "縮": "缩", "縱": "纵", "縦": "纵", "總": "总", "総": "总", "績": "绩", "織": "织",
    "繞": "绕", "繪": "绘", "絵": "绘", "繼": "继", "継": "继", "續": "续", "続": "续",
    "纖": "纤", "繊": "纤", "纏": "缠", "纓": "樱", "紗": "纱", "綾": "绫", "綺": "绮",
    "絢": "绚", "緒": "绪", "羅": "罗", "羈": "羁", "義": "义", "習": "习", "聖": "圣",
    "聞": "闻", "聲": "声", "聯": "联", "聰": "聪", "聽": "听", "聴": "听", "職": "职",
    "肅": "肃", "脈": "脉", "腳": "脚", "腦": "脑", "脳": "脑", "腫": "肿", "腸": "肠",
    "膚": "肤", "膠": "胶", "膩": "腻", "膽": "胆", "臉": "脸", "臨": "临", "臺": "台",
    "與": "与", "興": "兴", "舉": "举", "挙": "举", "舊": "旧", "舎": "舍", "艦": "舰",
    "艱": "艰", "艷": "艳", "艶": "艳", "藝": "艺", "芸": "艺", "蒼": "苍", "蘇": "苏",
    "華": "华", "萬": "万", "葉": "叶", "蓋": "盖", "蓮": "莲", "蒔": "莳", "薔": "蔷",
    "薩": "萨", "藥": "药", "薬": "药", "藍": "蓝", "蔵": "藏", "蘭": "兰", "蘿": "萝",
    "處": "处", "処": "处", "虛": "虚", "螢": "萤", "蛍": "萤", "蟲": "虫", "蠟": "蜡",
    "衝": "冲", "補": "补", "裝": "装", "裡": "里", "裏": "里", "製": "制", "襲": "袭",
    "見": "见", "規": "规", "視": "视", "親": "亲", "覺": "觉", "覚": "觉", "覽": "览",
    "覧": "览", "觀": "观", "観": "观", "觸": "触", "計": "计", "討": "讨", "訓": "训",
    "記": "记", "設": "设", "許": "许", "訴": "诉", "診": "诊", "證": "证", "証": "证",
    "評": "评", "詞": "词", "詠": "咏", "詢": "询", "試": "试", "詩": "诗", "詰": "诘",
    "話": "话", "該": "该", "詳": "详", "誇": "夸", "誌": "志", "認": "认", "誕": "诞",
    "誘": "诱", "語": "语", "誠": "诚", "誤": "误", "說": "说", "説": "说", "誰": "谁",
    "課": "课", "調": "调", "談": "谈", "請": "请", "論": "论", "諦": "谛", "謎": "谜",
    "謝": "谢", "謠": "谣", "謡": "谣", "謙": "谦", "講": "讲", "謨": "谟", "謹": "谨",
    "識": "识", "譜": "谱", "譯": "译", "訳": "译", "議": "议", "護": "护", "譽": "誉",
    "讀": "读", "読": "读", "讓": "让", "譲": "让", "讚": "赞", "讃": "赞", "譚": "谭",
    "貝": "贝", "貞": "贞", "負": "负", "財": "财", "貢": "贡", "貧": "贫", "貨": "货",
    "貫": "贯", "責": "责", "貴": "贵", "買": "买", "費": "费", "賀": "贺", "資": "资",
    "賓": "宾", "賞": "赏", "賢": "贤", "賣": "卖", "売": "卖", "質": "质", "贈": "赠",
    "趙": "赵", "躍": "跃", "車": "车", "軌": "轨", "軍": "军", "軒": "轩", "軟": "软",
    "輝": "辉", "輪": "轮", "轉": "转", "転": "转", "輕": "轻", "軽": "轻", "辭": "辞",
    "農": "农", "這": "这", "連": "连", "進": "进", "過": "过", "達": "达", "違": "违",
    "遠": "远", "遙": "遥", "適": "适", "選": "选", "遺": "遗", "還": "还", "邊": "边",
    "辺": "边", "邉": "边", "鄉": "乡", "郷": "乡", "鄧": "邓", "鄭": "郑", "酔": "醉",
    "釋": "释", "釈": "释", "釘": "钉", "針": "针", "釣": "钓", "鈍": "钝", "鈴": "铃",
    "銀": "银", "銃": "铳", "銅": "铜", "銘": "铭", "銳": "锐", "鋭": "锐", "錯": "错",
    "錄": "录", "録": "录", "錦": "锦", "鋼": "钢", "鍵": "键", "鎖": "锁", "鎮": "镇",
    "鏡": "镜", "鐘": "钟", "鐵": "铁", "鉄": "铁", "鑑": "鉴", "鋒": "锋", "長": "长",
    "門": "门", "閉": "闭", "開": "开", "閏": "闰", "閑": "闲", "間": "间", "關": "关",
    "関": "关", "閣": "阁", "闘": "斗", "鬥": "斗", "陽": "阳", "陰": "阴", "陳": "陈",
    "陸": "陆", "險": "险", "険": "险", "隨": "随", "隱": "隐", "隠": "隐", "隻": "只",
    "雜": "杂", "雑": "杂", "難": "难", "雲": "云", "霧": "雾", "靂": "雳", "靈": "灵",
    "霊": "灵", "靜": "静", "韋": "韦", "韻": "韵", "頁": "页", "頂": "顶", "項": "项",
    "順": "顺", "須": "须", "預": "预", "頑": "顽", "頓": "顿", "領": "领", "頭": "头",
    "頻": "频", "題": "题", "額": "额", "顏": "颜", "顔": "颜", "願": "愿", "類": "类",
    "顧": "顾", "顯": "显", "顕": "显", "風": "风", "颯": "飒", "飄": "飘", "飛": "飞",
    "飯": "饭", "飲": "饮", "飾": "饰", "館": "馆", "馬": "马", "馳": "驰", "馴": "驯",
    "駁": "驳", "駐": "驻", "駒": "驹", "駕": "驾", "駿": "骏", "騎": "骑", "騙": "骗",
    "騷": "骚", "騒": "骚", "驅": "驱", "駆": "驱", "驕": "骄", "驗": "验", "験": "验",
    "驚": "惊", "驛": "驿", "駅": "驿", "髙": "高", "髮": "发", "髪": "发", "魚": "鱼",
    "鮮": "鲜", "鯨": "鲸", "鳥": "鸟", "鳳": "凤", "鴉": "鸦", "鴨": "鸭", "鴻": "鸿",
    "鵑": "鹃", "鵝": "鹅", "鵠": "鹄", "鶴": "鹤", "雞": "鸡", "鶏": "鸡", "鷗": "鸥",
    "鶯": "莺", "鷹": "鹰", "鹽": "盐", "塩": "盐", "麗": "丽", "麥": "麦", "黃": "黄",
    "黒": "黑", "黨": "党", "齊": "齐", "斉": "齐", "齋": "斋", "斎": "斋", "齒": "齿",
    "歯": "齿", "齡": "龄", "齢": "龄", "龍": "龙", "竜": "龙", "龜": "龟", "亀": "龟",
    "紅": "红", "倉": "仓",
}
_CJK_VARIANT_TRANS = str.maketrans(_CJK_VARIANT_MAP)


def _canonicalize_cjk(value: str) -> str:
    return str(value or "").translate(_CJK_VARIANT_TRANS)


def _compact(value: str) -> str:
    text = _canonicalize_cjk(unicodedata.normalize("NFKC", str(value or ""))).lower()
    return _COMPACT_RE.sub("", text).replace("_", "")


def _strip_title_noise(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    for _ in range(4):
        updated = _TRAILING_NOISE_PAREN_RE.sub("", text).strip() or text
        updated = _TRAILING_NOISE_DASH_RE.sub("", updated).strip() or updated
        updated = _TRAILING_FEAT_RE.sub("", updated).strip() or updated
        if updated == text:
            break
        text = updated
    return text


def _strip_all_trailing_parens(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    for _ in range(4):
        updated = _TRAILING_ANY_PAREN_RE.sub("", text).strip()
        if not updated or updated == text:
            break
        text = updated
    return text


def _progressive_title_variants(value: str) -> list[str]:
    """Return progressively parenthetical-stripped title variants (most specific first)."""
    base = _strip_title_noise(value)
    variants: list[str] = []
    seen: set[str] = set()

    def _push(text: str) -> None:
        cleaned = text.strip()
        key = _compact(cleaned)
        if cleaned and key and key not in seen:
            seen.add(key)
            variants.append(cleaned)

    _push(base)
    cur = base
    for _ in range(4):
        nxt = _TRAILING_ANY_PAREN_RE.sub("", cur).strip()
        if not nxt or nxt == cur:
            break
        _push(nxt)
        cur = nxt
    return variants


def _extract_artist_tokens(raw_values: list[str] | tuple[str, ...]) -> tuple[list[str], list[str]]:
    """Return (primary_tokens, alias_tokens) in compact normalized form."""
    primary: list[str] = []
    aliases: list[str] = []
    seen_primary: set[str] = set()
    seen_alias: set[str] = set()

    def _add(target: list[str], seen: set[str], token: str) -> None:
        compact = _compact(token)
        if compact and compact not in seen:
            seen.add(compact)
            target.append(compact)

    for raw in raw_values:
        text = unicodedata.normalize("NFKC", str(raw or "")).strip()
        if not text:
            continue
        for match in _PAREN_GROUP_RE.finditer(text):
            inner = next((group for group in match.groups() if group), "")
            for part in _ARTIST_SPLIT_RE.split(inner):
                cleaned_part = _CV_PREFIX_RE.sub("", part.strip()).strip()
                _add(aliases, seen_alias, cleaned_part or part)
        outer = _PAREN_GROUP_RE.sub(" ", text).strip()
        outer_parts = [part.strip() for part in _ARTIST_SPLIT_RE.split(outer) if part.strip()]
        for part in outer_parts:
            _add(primary, seen_primary, part)
            # Also support space-separated CJK/mixed multi-artist strings such as "周杰伦 费玉清".
            if " " in part and _CJK_RE.search(part):
                for piece in part.split():
                    _add(aliases, seen_alias, piece)
    return primary, aliases


def _is_short_title(compact_title: str) -> bool:
    cjk_count = len(_CJK_RE.findall(compact_title))
    if cjk_count > 0:
        return cjk_count <= 3 and len(compact_title) <= 4
    return len(compact_title) <= 4


def _score_title_match(req_title: str, cand_title: str, cand_artists: list[str]) -> float:
    req_variant_texts = _progressive_title_variants(req_title)
    req_variants: list[tuple[str, float]] = []
    req_seen: set[str] = set()
    for idx, text in enumerate(req_variant_texts):
        compact = _compact(text)
        if compact and compact not in req_seen:
            req_seen.add(compact)
            req_variants.append((compact, max(0.90, 1.00 - 0.03 * idx)))
    if not req_variants:
        fallback = _compact(req_title)
        if fallback:
            req_variants.append((fallback, 1.00))
    if not req_variants:
        return 0.0

    # Reject non-original covers/instrumentals/remixes unless the request itself asks for one.
    if _NON_ORIGINAL_VARIANT_RE.search(cand_title) and not _NON_ORIGINAL_VARIANT_RE.search(req_title):
        return 0.0
    # Reject TV/game/short-size edits unless explicitly requested.
    if _SHORT_VERSION_RE.search(cand_title) and not _SHORT_VERSION_RE.search(req_title):
        return 0.0

    cand_raw = unicodedata.normalize("NFKC", str(cand_title or "")).strip()
    cand_noise_stripped = _strip_title_noise(cand_raw)
    cand_parens_stripped = _strip_all_trailing_parens(cand_noise_stripped)

    variants: list[tuple[str, float]] = []
    seen: set[str] = set()

    def _add_variant(text: str, weight: float) -> None:
        compact = _compact(text)
        if compact and compact not in seen:
            seen.add(compact)
            variants.append((compact, weight))

    _add_variant(cand_raw, 1.00)
    _add_variant(cand_noise_stripped, 0.97)
    _add_variant(cand_parens_stripped, 0.94)

    # Handle Lrclib-style titles like "Ed Sheeran - Shape Of You" or "周杰伦 - 02.七里香".
    for sep in (" - ", " – ", " — "):
        if sep in cand_raw:
            left, right = cand_raw.split(sep, 1)
            left_compact = _compact(left)
            artist_compacts = {_compact(a) for a in cand_artists if _compact(a)}
            if left_compact and any(left_compact == a or a in left_compact for a in artist_compacts):
                trimmed_right = re.sub(r"^\s*\d{1,2}\s*[.、\-]\s*", "", right).strip()
                _add_variant(_strip_title_noise(trimmed_right), 0.90)
                _add_variant(_strip_all_trailing_parens(_strip_title_noise(trimmed_right)), 0.88)

    # Exact match check first.
    best_exact = 0.0
    for req_compact, req_weight in req_variants:
        for variant, weight in variants:
            if variant == req_compact:
                best_exact = max(best_exact, req_weight * weight)
    if best_exact > 0.0:
        return best_exact

    best = 0.0
    for req_compact, req_weight in req_variants:
        # Short titles (<=3 CJK chars or <=4 ASCII chars, e.g. "倒带", "枫", "默", "奏") must match strictly.
        if _is_short_title(req_compact):
            continue
        for variant, weight in variants:
            if len(variant) < 4:
                continue
            ratio = SequenceMatcher(None, req_compact, variant).ratio()
            if ratio >= 0.85:
                best = max(best, ratio * req_weight * weight)
    return best


def _artist_token_matches(req_token: str, cand_token: str) -> float:
    if not req_token or not cand_token:
        return 0.0
    if req_token == cand_token:
        return 1.0
    if len(req_token) >= 4 and len(cand_token) >= 4:
        ratio = SequenceMatcher(None, req_token, cand_token).ratio()
        if ratio >= 0.86:
            return 0.90
    return 0.0


def _score_artist_match(req_artist: str, cand_artists: list[str]) -> float:
    req_primary, req_aliases = _extract_artist_tokens([req_artist])
    req_all = req_primary + [tok for tok in req_aliases if tok not in req_primary]
    if not req_all:
        return 0.5

    cand_primary, cand_aliases = _extract_artist_tokens(cand_artists)
    cand_all = cand_primary + [tok for tok in cand_aliases if tok not in cand_primary]
    if not cand_all:
        return 0.0

    matched_primary = 0
    best_single = 0.0
    for r_tok in req_primary:
        primary_score = max((_artist_token_matches(r_tok, c_tok) for c_tok in cand_primary), default=0.0)
        alias_score = max((_artist_token_matches(r_tok, c_tok) for c_tok in cand_aliases), default=0.0) * 0.94
        score = max(primary_score, alias_score)
        if score > 0:
            matched_primary += 1
            best_single = max(best_single, score)

    if matched_primary == 0:
        for r_tok in req_aliases:
            score = max((_artist_token_matches(r_tok, c_tok) for c_tok in cand_all), default=0.0)
            if score > 0:
                best_single = max(best_single, score * 0.92)
    if best_single <= 0.0:
        return 0.0

    coverage = matched_primary / max(1, len(req_primary)) if req_primary else 1.0
    score = 0.72 * best_single + 0.28 * coverage
    extra_artists = max(0, len(cand_primary) - max(len(req_primary), 1))
    if extra_artists > 0:
        score -= min(0.08, 0.04 * extra_artists)
    if any(str(a or "").strip().endswith(".") for a in cand_artists) and not str(req_artist).strip().endswith("."):
        score -= 0.08
    return max(0.01, score)


def _score_duration_bonus(req_duration: float | None, cand_duration: float | None) -> float:
    if req_duration is None or cand_duration is None:
        return 0.0
    if req_duration <= 0 or cand_duration <= 0:
        return 0.0
    diff = abs(float(cand_duration) - float(req_duration))
    if diff <= 3.0:
        return 0.25
    if diff <= 8.0:
        return 0.16
    if diff <= 20.0:
        return 0.08
    if diff <= 45.0:
        return 0.0
    return -0.12


def _score_candidate(
    *,
    req_title: str,
    req_artist: str,
    req_duration: float | None,
    cand_title: str,
    cand_artists: list[str],
    cand_duration: float | None,
) -> float:
    # Reject drastic length mismatches (e.g. 110s TV Size vs 307s full version).
    if (
        req_duration is not None
        and cand_duration is not None
        and req_duration >= 30.0
        and cand_duration >= 30.0
        and abs(float(cand_duration) - float(req_duration)) > max(60.0, float(req_duration) * 0.40)
    ):
        return 0.0
    title_score = _score_title_match(req_title, cand_title, cand_artists)
    if title_score <= 0.0:
        return 0.0
    artist_score = _score_artist_match(req_artist, cand_artists)
    if artist_score <= 0.0:
        return 0.0
    return title_score + artist_score + _score_duration_bonus(req_duration, cand_duration)


def _build_provider_queries(
    query: str,
    *,
    title: str,
    artist: str,
    allow_title_only_fallback: bool,
) -> list[str]:
    queries: list[str] = []
    seen: set[str] = set()

    def _push(text: str) -> None:
        cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            queries.append(cleaned)

    _push(query)
    title_variants = _progressive_title_variants(title)
    clean_artist = re.sub(r"\s+", " ", str(artist or "")).strip()
    if clean_artist:
        # Include the first stripped title + artist (e.g. drops Chinese subtitle),
        # and if not doing title-only fallback, also the core title + artist.
        artist_variants = title_variants[:2] if allow_title_only_fallback else title_variants
        for variant in artist_variants:
            _push(f"{variant} {clean_artist}")
    else:
        for variant in title_variants:
            _push(variant)
    # When both title and artist are available, title-only queries recover tracks
    # where the provider stores Japanese/Traditional artist kanji while the player
    # sent Simplified Chinese (e.g. "雨宫天" vs "雨宮天"); every candidate still
    # undergoes strict _score_candidate title + artist + duration verification.
    # Prefer stripped title variants first (e.g. "奏(かなで)", "奏") before the
    # raw parenthetical subtitle form.
    if allow_title_only_fallback and clean_artist:
        stripped = title_variants[1:] if len(title_variants) > 1 else title_variants
        for variant in stripped:
            _push(variant)
        if len(title_variants) > 1:
            _push(title_variants[0])
    return queries[:4]


def _is_synced_lrc(text: str | None) -> bool:
    return isinstance(text, str) and bool(_SYNCED_LINE_RE.search(text))


def _new_provider_instance(provider_cls):
    instance = provider_cls()
    logger = getattr(instance, "logger", None)
    handlers = getattr(logger, "handlers", None)
    if isinstance(handlers, list) and len(handlers) > 1:
        handlers.pop()
    return instance


def _search_netease_verified(
    provider,
    *,
    query: str,
    title: str,
    artist: str,
    duration_seconds: float | None,
) -> str | None:
    queries = _build_provider_queries(
        query,
        title=title,
        artist=artist,
        allow_title_only_fallback=False,
    )
    seen_ids: set[str] = set()
    for current_query in queries:
        response = provider.session.get(
            provider.API_ENDPOINT_METADATA,
            params={"limit": 10, "type": 1, "offset": 0, "s": current_query},
        )
        if not response.ok:
            continue
        payload = response.json()
        songs = (payload.get("result") or {}).get("songs") or []
        if not isinstance(songs, list) or not songs:
            continue

        ranked: list[tuple[float, dict]] = []
        for song in songs:
            if not isinstance(song, dict):
                continue
            cand_title = str(song.get("name") or "")
            cand_artists = [
                str(item.get("name") or "")
                for item in (song.get("artists") or [])
                if isinstance(item, dict) and str(item.get("name") or "").strip()
            ]
            raw_ms = song.get("duration")
            cand_dur = (float(raw_ms) / 1000.0) if isinstance(raw_ms, (int, float)) and raw_ms > 0 else None
            score = _score_candidate(
                req_title=title,
                req_artist=artist,
                req_duration=duration_seconds,
                cand_title=cand_title,
                cand_artists=cand_artists,
                cand_duration=cand_dur,
            )
            if score > 0.0:
                ranked.append((score, song))

        ranked.sort(key=lambda item: item[0], reverse=True)
        for _, song in ranked[:4]:
            track_id = song.get("id")
            if track_id is None:
                continue
            tid = str(track_id)
            if tid in seen_ids:
                continue
            seen_ids.add(tid)
            lrc = provider.get_lrc_by_id(tid)
            synced = getattr(lrc, "synced", None) if lrc is not None else None
            if _is_synced_lrc(synced):
                return synced
    return None


def _search_lrclib_verified(
    provider,
    *,
    query: str,
    title: str,
    artist: str,
    duration_seconds: float | None,
) -> str | None:
    queries = _build_provider_queries(
        query,
        title=title,
        artist=artist,
        allow_title_only_fallback=True,
    )
    for current_query in queries:
        response = provider.session.get(provider.SEARCH_ENDPOINT, params={"q": current_query})
        if not response.ok:
            continue
        tracks = response.json()
        if not isinstance(tracks, list) or not tracks:
            continue

        ranked: list[tuple[float, str]] = []
        for track in tracks:
            if not isinstance(track, dict):
                continue
            synced = track.get("syncedLyrics")
            if not _is_synced_lrc(synced):
                continue
            cand_title = str(track.get("trackName") or "")
            cand_artist_raw = str(track.get("artistName") or "")
            cand_artists = [cand_artist_raw] if cand_artist_raw else []
            raw_dur = track.get("duration")
            cand_dur = float(raw_dur) if isinstance(raw_dur, (int, float)) and raw_dur > 0 else None
            score = _score_candidate(
                req_title=title,
                req_artist=artist,
                req_duration=duration_seconds,
                cand_title=cand_title,
                cand_artists=cand_artists,
                cand_duration=cand_dur,
            )
            if score > 0.0:
                ranked.append((score, str(synced)))

        if ranked:
            ranked.sort(key=lambda item: item[0], reverse=True)
            return ranked[0][1]
    return None


def _search_verified_provider(
    provider_name: str,
    *,
    query: str,
    title: str,
    artist: str,
    duration_seconds: float | None,
) -> tuple[bool, str | None]:
    """Return (handled, lrc_text) for supported providers with strict track verification."""
    key = str(provider_name or "").strip().lower()
    if key == "netease":
        netease_mod = importlib.import_module("syncedlyrics.providers.netease")
        provider = _new_provider_instance(netease_mod.NetEase)
        return True, _search_netease_verified(
            provider, query=query, title=title, artist=artist, duration_seconds=duration_seconds
        )
    if key == "lrclib":
        lrclib_mod = importlib.import_module("syncedlyrics.providers.lrclib")
        provider = _new_provider_instance(lrclib_mod.Lrclib)
        return True, _search_lrclib_verified(
            provider, query=query, title=title, artist=artist, duration_seconds=duration_seconds
        )
    return False, None


def _invoke_search(search, query: str, providers: list[str]):
    try:
        return search(query, synced_only=True, providers=providers)
    except TypeError:
        try:
            return search(query, allow_plain_format=False, providers=providers)
        except TypeError:
            return search(query, providers=providers)


def search_lrc(
    query: str,
    providers: list[str],
    *,
    title: str = "",
    artist: str = "",
    duration_seconds: float | None = None,
) -> dict:
    """Honor caller provider priority order and strictly verify candidate title/artist."""
    if importlib.util.find_spec("syncedlyrics") is None:
        return {"status": "unavailable", "reason": "syncedlyrics_missing", "lrc": ""}
    try:
        module = importlib.import_module("syncedlyrics")
        search = getattr(module, "search", None)
        if not callable(search):
            return {"status": "unavailable", "reason": "syncedlyrics_search_missing", "lrc": ""}
    except Exception:
        return {"status": "unavailable", "reason": "lyrics_provider_failed", "lrc": ""}

    use_verified = (
        bool(str(title or "").strip())
        and isinstance(module, types.ModuleType)
        and bool(getattr(module, "__file__", None))
    )
    batches = [[item] for item in providers] if providers else [[]]
    had_error = False
    # Provider libraries print diagnostics; do not contaminate worker IPC or
    # expose queries/remote error bodies to the host's public result.
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        for batch in batches:
            try:
                text = None
                handled = False
                if use_verified and len(batch) == 1:
                    handled, text = _search_verified_provider(
                        batch[0],
                        query=query,
                        title=title,
                        artist=artist,
                        duration_seconds=duration_seconds,
                    )
                if not handled:
                    text = _invoke_search(search, query, batch)
            except Exception:
                had_error = True
                continue
            if text is None or text == "":
                continue
            if not isinstance(text, str) or len(text) > MAX_LRC_CHARS:
                return {"status": "unavailable", "reason": "lyrics_provider_result_invalid", "lrc": ""}
            return {"status": "ready", "reason": "", "lrc": text}

    if had_error:
        return {"status": "unavailable", "reason": "lyrics_provider_failed", "lrc": ""}
    return {"status": "not-found", "reason": "lyrics_not_found", "lrc": ""}


PLUGIN_VERSION = "0.1.3"


def create_plugin() -> Plugin:
    plugin = Plugin("akane.lyrics.syncedlyrics", version=PLUGIN_VERSION, permissions=("network.read",))

    @plugin.service("music_lyrics", version=1).method(
        description="Search synchronized LRC for an already normalized track query.",
        effects=("network",), input_schema=INPUT_SCHEMA, output_schema=OUTPUT_SCHEMA,
    )
    def search(arguments: dict):
        return search_lrc(
            arguments["query"],
            arguments["providers"],
            title=str(arguments.get("title") or ""),
            artist=str(arguments.get("artist") or ""),
            duration_seconds=arguments.get("duration_seconds"),
        )

    return plugin
