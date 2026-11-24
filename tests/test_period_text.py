from copy import deepcopy

import pytest

from app.periods import FIXED_NOW, activity_state, period_text


@pytest.mark.parametrize(
    "prefix",
    ["活動日期", "活動時間", "參加期間", "領獎期間", "開領", "開領時間", "效果到期"],
)
def test_unparsed_period_collapses_repeated_leading_label_only(prefix):
    period = {
        "source": {"id": "source", "text": f"{prefix}：{prefix}:{prefix}：年份待確認"}
    }
    before = deepcopy(period)
    state = activity_state({"participation": period}, FIXED_NOW)
    assert period_text(period) == f"{prefix}：年份待確認（時間待確認）"
    assert period == before
    assert activity_state({"participation": period}, FIXED_NOW) == state


@pytest.mark.parametrize(
    "text",
    [
        "活動日期：單一前綴",
        "活動日期：活動日期原文為7/30 ~ 9/9",
        "說明內文：活動日期：活動日期：",
        "活動日期：領獎期間：不同前綴",
    ],
)
def test_unparsed_period_keeps_single_distinct_or_nonleading_labels(text):
    assert (
        period_text({"source": {"id": "source", "text": text}})
        == text + "（時間待確認）"
    )


def test_parsed_period_precision_is_not_changed_by_prefix_cleanup():
    assert (
        period_text(
            {
                "source": {"text": "活動日期：活動日期：2026/01/01"},
                "start": {"date": "2026-01-01", "exact": None},
            }
        )
        == "2026/01/01（時刻未載明）"
    )
