"""Name normalization, reward aliases and categories shared by import and search."""

import re
import unicodedata

from app.term_defaults import BUILTIN_TERMS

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
CATEGORY_SYNONYMS = {
    "服裝": "點裝",
    "帽子": "點裝",
    "勳章": "稱號與勳章",
    "背景": "背景與主題",
    "皮膚": "其他外觀",
    "髮型": "其他外觀",
    "臉型": "其他外觀",
    "名牌": "名牌與聊天戒指",
    "聊天戒指": "名牌與聊天戒指",
    "角色選擇畫面": "背景與主題",
}
# Question-only vocabulary. Never use this mapping to classify reward names.
QUESTION_CATEGORY_SYNONYMS = {
    **dict.fromkeys(
        (
            "衣服",
            "時裝",
            "套服",
            "套裝",
            "披風",
            "手套",
            "鞋子",
            "耳環",
            "眼飾",
            "臉飾",
            "上衣",
            "褲子",
        ),
        ("點裝",),
    ),
    "武器": ("點裝", "裝備與飾品"),
    "輔助武器": ("點裝", "裝備與飾品"),
    "座椅": ("椅子",),
    "傢俱": ("家具",),
    "坐騎": ("騎寵",),
    "稱號": ("稱號與勳章",),
    "勛章": ("稱號與勳章",),
    "字型": ("傷害字型",),
    "名片戒指": ("名牌與聊天戒指",),
    "對話框": ("名牌與聊天戒指",),
    "ㄐㄐ人": ("機器人",),
    "登入畫面": ("背景與主題",),
    **dict.fromkeys(("膚色", "美髮", "整形"), ("其他外觀",)),
}
FULL_FINE_SYNONYMS = frozenset(
    ("服裝", "衣服", "時裝", "座椅", "傢俱", "坐騎", "字型", "ㄐㄐ人", "名片戒指")
)
SCOPE_LABELS = {"勛章": "勳章"}


def normalize_search(value):
    value = unicodedata.normalize("NFKC", value).lower()
    for original, replacement in SEARCH_REPLACEMENTS:
        value = value.replace(original, replacement)
    return value.translate(WHITESPACE_TABLE)


def trim_query(value):
    return value.strip(JS_WHITESPACE)


def normalize_name(value):
    # Preserve line boundaries until parentheses have been removed. Search
    # normalization removes whitespace, which would otherwise join broken pairs.
    lines = unicodedata.normalize("NFKC", value).splitlines(keepends=True)
    cleaned = []
    for line in lines:
        while True:
            clean = re.sub(r"\([^()\r\n]*\)", "", line)
            if clean == line:
                break
            line = clean
        cleaned.append(line)
    return normalize_search("".join(cleaned))


def contains_terms(value, also_find, exclude_terms=()):
    remaining = normalize_name(value)
    for excluded in sorted(
        (normalize_name(s) for s in exclude_terms), key=len, reverse=True
    ):
        if excluded:
            remaining = remaining.replace(excluded, "")
    return any(word and word in remaining for word in map(normalize_name, also_find))


def literal_contains(value, query):
    """Keep searchable parenthetical details, with a stripped-name fallback."""
    needle = normalize_search(query)
    return needle in normalize_search(value) or contains_terms(value, [query])


class SearchTerms:
    """One request's active terminology; no I/O, patterns or fuzzy matching."""

    def __init__(
        self,
        aliases=None,
        categories=(),
        *,
        classes=None,
        corrections=None,
        slot_index=None,
        slot_corrections=None,
    ):
        if aliases is None:
            aliases = [
                {"term": t, "also_find": list(a), "exclude_terms": list(e)}
                for t, a, e in BUILTIN_TERMS
            ]
        self.aliases = {normalize_name(r["term"]): r for r in aliases}
        self.categories = tuple(categories)
        self.classes, self.corrections = classes, corrections
        self.slot_index = slot_index or {}
        self.slot_corrections = slot_corrections or {}

    def slot_targets(self, question):
        from app.cash_slots import requested_slots

        if self.classes is None or not self.slot_index:
            return set()
        targets = self.category_targets(question)
        if not (
            "點裝" in targets
            or "外觀與收藏" in targets
            or self.category_labels(question) == ["外觀"]
        ):
            return set()
        return requested_slots(question)

    def cash_slot(self, name):
        from app.cash_slot_store import resolve_slot

        return resolve_slot(name, self.slot_index, self.slot_corrections)

    def slot_matches(self, name, question):
        targets = self.slot_targets(question)
        return not targets or self.cash_slot(name)["slot"] in targets

    def classify(self, name, category=None):
        from app.reward_classes import resolve

        return resolve(name, category, terms=self)

    def matches_category(self, name, question):
        """Known classes take precedence over expanded category keywords."""
        from app.reward_classes import FINE_CLASSES

        labels = self.category_labels(question)
        keywords = {*FINE_CLASSES, *REWARD_TYPES, *APPEARANCE.pattern.split("|")}
        if self.classes is not None:
            keywords.update(QUESTION_CATEGORY_SYNONYMS)
        resolved = self.classify(name)
        if resolved["fine"] == "點裝" and not self.slot_matches(name, question):
            return False
        if (
            resolved["fine"] is not None
            and name not in keywords
            and literal_contains(question, name)
            and normalize_name(name)
        ):
            return not resolved["not_item"]
        if resolved["not_item"]:
            return False
        if self.classes is None or resolved["fine"] is None:
            return contains_terms(name, self.category_words(question))
        if labels == ["外觀"]:
            return resolved["big"] == REWARD_TYPES[0]
        targets = self.category_targets(question)
        if not targets.intersection({*FINE_CLASSES, *REWARD_TYPES}):
            return contains_terms(name, self.category_words(question))
        return resolved["fine"] in targets or resolved["big"] in targets

    def category_targets(self, question):
        labels = self.category_labels(question)
        targets = {
            fine for label in labels for fine in self.label_targets(label, question)
        }
        targets.update(r["category"] for r in self.categories if r["term"] in labels)
        return targets

    def label_targets(self, label, question):
        if self.classes is not None and label in QUESTION_CATEGORY_SYNONYMS:
            targets = QUESTION_CATEGORY_SYNONYMS[label]
            if label in ("武器", "輔助武器") and "點裝" in normalize_name(question):
                return ("點裝",)
            return targets
        return (CATEGORY_SYNONYMS.get(label, label),)

    def matched_aliases(self, question):
        needle = normalize_name(question)
        return [r for term, r in self.aliases.items() if term in needle]

    def expand_query(self, question):
        words = list(
            dict.fromkeys(
                s for row in self.matched_aliases(question) for s in row["also_find"]
            )
        )
        return question + ("\n" + " ".join(words) if words else "")

    def category_labels(self, question):
        from app.reward_classes import FINE_CLASSES

        needle = normalize_name(question)
        if "外觀" in needle or self.classes is None and "點裝" in needle:
            return ["外觀"]
        return list(
            dict.fromkeys(
                term
                for term in (
                    *APPEARANCE.pattern.split("|"),
                    *REWARD_TYPES[:-1],
                    *(FINE_CLASSES if self.classes is not None else ()),
                    *(QUESTION_CATEGORY_SYNONYMS if self.classes is not None else ()),
                    *(r["term"] for r in self.categories),
                )
                if normalize_name(term) in needle
                and not (
                    self.classes is not None
                    and term in QUESTION_CATEGORY_SYNONYMS
                    and any(
                        normalize_name(fine) in needle
                        for fine in (
                            *QUESTION_CATEGORY_SYNONYMS[term],
                            *(
                                longer
                                for longer in QUESTION_CATEGORY_SYNONYMS
                                if term != longer and term in longer
                            ),
                        )
                    )
                )
            )
        )

    def category_words(self, question):
        labels = self.category_labels(question)
        if labels == ["外觀"]:
            from app.reward_classes import CLASSES

            return [
                *APPEARANCE.pattern.split("|"),
                *(CLASSES[REWARD_TYPES[0]] if self.classes is not None else ()),
                *(
                    r["term"]
                    for r in self.categories
                    if self.classes is None or r["category"] in CLASSES[REWARD_TYPES[0]]
                ),
            ]
        if self.classes is not None:
            existing = [
                label for label in labels if label not in QUESTION_CATEGORY_SYNONYMS
            ]
            covered = {
                fine
                for label in existing
                for fine in self.label_targets(label, question)
            }
            covered.update(
                row["category"] for row in self.categories if row["term"] in existing
            )
            # Keep legacy literal table matching when its scope already covers
            # a new synonym. Labels and classified reward targets still include it.
            labels = [
                label
                for label in labels
                if label not in QUESTION_CATEGORY_SYNONYMS
                or not set(self.label_targets(label, question)) <= covered
            ]
        return list(
            dict.fromkeys(
                [
                    *labels,
                    *(
                        fine
                        for label in labels
                        if self.classes is not None
                        and label in QUESTION_CATEGORY_SYNONYMS
                        for fine in self.label_targets(label, question)
                    ),
                    *(r["term"] for r in self.categories if r["category"] in labels),
                ]
            )
        )


def reward_matches(reward, query, *, terms=None):
    terms = terms if terms is not None else SearchTerms()
    needle = normalize_name(query)
    if terms.classes is not None:
        resolved = terms.classify(reward.get("name") or "", reward.get("category"))
        if resolved["not_item"]:
            return False
        if resolved["fine"] == "點裝" and terms.slot_targets(query):
            if not terms.slot_matches(reward.get("name") or "", query):
                return False
            from app.cash_slots import SLOT_WORDS

            if needle in SLOT_WORDS or needle.removeprefix("點裝") in SLOT_WORDS:
                return True
        if needle == "點裝":
            return resolved["fine"] == "點裝"
        if needle in QUESTION_CATEGORY_SYNONYMS and resolved[
            "fine"
        ] in terms.label_targets(needle, query):
            return True
        if needle and needle in {
            normalize_name(resolved["fine"] or ""),
            normalize_name(resolved["big"]),
        }:
            return True
    values = [reward.get(k) or "" for k in ("name", "category")]
    if alias := terms.aliases.get(needle):
        return any(
            contains_terms(v, alias["also_find"], alias["exclude_terms"])
            for v in values
        )
    if needle in {"外觀", "點裝"}:
        return (
            reward_type(reward.get("name") or "", reward.get("category"), terms=terms)
            == REWARD_TYPES[0]
        )
    return any(literal_contains(value, query) for value in values) or any(
        normalize_name(row["category"]) == needle
        and any(contains_terms(v, [row["term"]]) for v in values)
        for row in terms.categories
    )


def reward_type(name, category=None, *, terms=None):
    if terms is not None and terms.classes is not None:
        return terms.classify(name, category)["big"]
    if (
        category
        or APPEARANCE.search(normalize_search(name))
        or terms
        and any(contains_terms(name, [r["term"]]) for r in terms.categories)
    ):
        return REWARD_TYPES[0]
    if re.search("寶石|方塊|符文|經驗|成長|強化|艾爾達|星火|技能|EXP|加速|卷軸", name):
        return REWARD_TYPES[1]
    if re.search("硬幣|楓幣|點數|貨幣", name):
        return REWARD_TYPES[2]
    return REWARD_TYPES[3]
