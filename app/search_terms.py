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

    def __init__(self, aliases=None, categories=(), *, classes=None, corrections=None):
        if aliases is None:
            aliases = [
                {"term": t, "also_find": list(a), "exclude_terms": list(e)}
                for t, a, e in BUILTIN_TERMS
            ]
        self.aliases = {normalize_name(r["term"]): r for r in aliases}
        self.categories = tuple(categories)
        self.classes, self.corrections = classes, corrections

    def classify(self, name, category=None):
        from app.reward_classes import resolve

        return resolve(name, category, terms=self)

    def matches_category(self, name, question):
        """Known classes take precedence over expanded category keywords."""
        from app.reward_classes import FINE_CLASSES

        labels = self.category_labels(question)
        if self.classes is not None and labels == ["點裝"]:
            resolved = self.classify(name)
            return resolved["fine"] == "點裝" and not resolved["not_item"]
        keywords = {*FINE_CLASSES, *REWARD_TYPES, *APPEARANCE.pattern.split("|")}
        resolved = self.classify(name)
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
        synonyms = {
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
        targets = {synonyms.get(label, label) for label in labels}
        targets.update(r["category"] for r in self.categories if r["term"] in labels)
        return targets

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
        if "點裝" in needle:
            return ["點裝"]
        return list(
            dict.fromkeys(
                term
                for term in (
                    *APPEARANCE.pattern.split("|"),
                    *REWARD_TYPES[:-1],
                    *(FINE_CLASSES if self.classes is not None else ()),
                    *(r["term"] for r in self.categories),
                )
                if normalize_name(term) in needle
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
        return list(
            dict.fromkeys(
                [
                    *labels,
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
        if terms.category_labels(query) == ["點裝"]:
            return resolved["fine"] == "點裝"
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
