"""Name normalization, reward aliases and categories shared by import and search."""

import re
import unicodedata

REWARD_TYPES = ("外觀與收藏", "成長與強化", "貨幣與點數", "其他")
STATUSES = ("尚未開始", "進行中", "仍可領獎", "尚未開領", "時間待確認", "已結束")
JS_WHITESPACE = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
WHITESPACE_TABLE = str.maketrans("", "", JS_WHITESPACE)
SEARCH_REPLACEMENTS = (("露西妲", "露希妲"), ("祕", "秘"))
APPEARANCE = re.compile(
    "椅子|外觀|點裝|服裝|家具|帽子|勳章|背景|皮膚|髮型|臉型|海報|旗幟|名牌|聊天戒指|機器人|特效|角色選擇畫面"
)
ALIASES = [
    (("附加", "附加方塊"), r"珍貴附加方塊$"),
    (("碎片",), r"靈魂艾爾達碎片(?:\([^)]*\))?(?:交換券)?$"),
    (("靈魂", "大靈魂"), r"^靈魂艾爾達$"),
    (("加速器",), r"^vip加速器$"),
    (("3倍券",), r"^經驗值3倍券\(30分(?:鐘)?\)$"),
    (("4倍券",), r"^經驗值4倍券\(30分(?:鐘)?\)$"),
    (("285水",), r"^真究極成長秘藥(?:\([^)]*\))?$"),
    (("260水",), r"^真終極成長秘藥(?:\([^)]*\))?$"),
    (("249水",), r"^極限成長秘藥(?:\([^)]*\))?$"),
    (("269水",), r"^超越成長秘藥(?:\([^)]*\))?$"),
    (("桑拿",), r"^vip桑那使用券$"),
    (("套服",), r"服裝|套服"),
]


def normalize_search(value):
    value = unicodedata.normalize("NFKC", value).lower()
    for original, replacement in SEARCH_REPLACEMENTS:
        value = value.replace(original, replacement)
    return value.translate(WHITESPACE_TABLE)


def trim_query(value):
    return value.strip(JS_WHITESPACE)


def reward_matches(reward, query):
    needle = normalize_search(query)
    if needle in {"外觀", "點裝"}:
        return (
            reward_type(reward.get("name") or "", reward.get("category"))
            == REWARD_TYPES[0]
        )
    values = [normalize_search(reward.get(k) or "") for k in ("name", "category")]
    for terms, pattern in ALIASES:
        if needle in terms:
            return any(re.search(pattern, value) for value in values)
    return any(needle in value for value in values)


def reward_type(name, category=None):
    if category or APPEARANCE.search(name):
        return REWARD_TYPES[0]
    if re.search("寶石|方塊|符文|經驗|成長|強化|艾爾達|星火|技能|EXP|加速|卷軸", name):
        return REWARD_TYPES[1]
    if re.search("硬幣|楓幣|點數|貨幣", name):
        return REWARD_TYPES[2]
    return REWARD_TYPES[3]
