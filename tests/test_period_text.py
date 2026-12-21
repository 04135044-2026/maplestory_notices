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


@pytest.mark.parametrize("method", [False, True])
def test_inline_activity_dates_override_notice(method):
    from app.periods import timeline
    from app.rule_splitting import split_notice

    html = (
        '<div class="content"><h1>2026聖誕節</h1><div><h3>活動時間：</h3>'
        "<p>2026/12/12 09:00 ~ 2026/12/29 23:59</p></div>"
        "<div><h3>2026聖誕節</h3><h2>【小雪人的幸福】 活動日期： 12/16 ~ 12/29</h2>"
        "<p>可獲得獎勵</p></div></div>"
    )
    item = split_notice(
        {
            "id": "test",
            "url": "https://example.invalid",
            "title": "2026聖誕節",
            "kind": "version",
        },
        html,
        "v2",
    )[0]
    before = deepcopy(item)
    result = timeline(item, item["methods"][0] if method else None)
    assert period_text(result["participation"]) == "2026/12/16 ～ 12/29（時刻未載明）"
    assert item == before
