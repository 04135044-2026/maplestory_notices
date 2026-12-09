"""Lock the maintainer-approved reward classification evaluation labels."""

import hashlib
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GOLD_SHA256 = "9ff0a9685fde1ec6ff8588820ba9ff9532ed044b3100407d9b590de361cfef93"

# Ticket 49 section C; runtime classification is implemented in stage 3.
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


def test_reviewed_reward_classes_gold_is_frozen_and_consistent():
    raw = (ROOT / "eval/reward-classes-gold.jsonl").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == GOLD_SHA256
    assert b"\r" not in raw and raw.endswith(b"\n")
    rows = [json.loads(line) for line in raw.decode("utf-8").splitlines()]
    assert len(rows) == 119
    assert Counter(row["split"] for row in rows) == {"dev": 40, "test": 79}
    assert len({row["id"] for row in rows}) == len(rows)
    fine_to_big = {fine: big for big, values in CLASSES.items() for fine in values}
    for row in rows:
        assert row["fine"] in fine_to_big, row["id"]
        assert row["big"] == fine_to_big[row["fine"]], row["id"]
        assert row["not_item"] is False, row["id"]
