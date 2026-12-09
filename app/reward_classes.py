"""Fixed reward taxonomy and request-local classification precedence."""

CLASSES = {
    "外觀與收藏": (
        "點裝",
        "椅子",
        "家具",
        "騎寵",
        "寵物與寵物裝備",
        "稱號與勳章",
        "傷害字型",
        "名牌與聊天戒指",
        "機器人",
        "背景與主題",
        "特效",
        "其他外觀",
    ),
    "成長與強化": (
        "裝備與飾品",
        "強化道具",
        "經驗",
        "符文／艾爾達／核心",
        "增益效果",
        "其他成長",
    ),
    "貨幣與點數": ("活動貨幣", "楓幣與點數"),
    "其他": ("便利道具", "內容未寫明的箱子", "其他"),
}
FINE_TO_BIG = {fine: big for big, values in CLASSES.items() for fine in values}
FINE_CLASSES = tuple(FINE_TO_BIG)
FINE_SQL = "fine IN (" + ",".join(repr(v) for v in FINE_CLASSES) + ")"


def resolve(name, category=None, *, terms):
    """Return the one effective classification without performing database I/O."""
    from app.search_terms import contains_terms, normalize_name, reward_type

    key = normalize_name(name)
    record = (terms.corrections or {}).get(key)
    source = "逐名稱修正"
    if not record or record.get("cleared"):
        record = next(
            (
                dict(fine=r["category"], not_item=False, uncertain=False)
                for r in terms.categories
                if r["category"] in FINE_TO_BIG and contains_terms(name, [r["term"]])
            ),
            None,
        )
        source = "類別詞"
    if record is None:
        record = (terms.classes or {}).get(key)
        source = "模型"
    if record is not None and record.get("fine") in FINE_TO_BIG:
        return {
            "fine": record["fine"],
            "big": FINE_TO_BIG[record["fine"]],
            "not_item": record.get("not_item", False),
            "uncertain": record.get("uncertain", False),
            "source": source,
        }
    big = reward_type(name, category)
    return {
        "fine": None,
        "big": big,
        "not_item": False,
        "uncertain": bool(record and record.get("uncertain")),
        "source": "舊規則",
    }
