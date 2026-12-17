"""Official sentence variants with synthetic periods, outside held-out R1-R5."""

from copy import deepcopy
from datetime import datetime

import pytest

from app.periods import TAIPEI
from app.resets import reset_rules


def participation(start="2030-06-03T09:00", end="2030-07-01T23:59"):
    return {
        side: {
            "date": value[:10],
            "exact": int(
                datetime.fromisoformat(value).replace(tzinfo=TAIPEI).timestamp() * 1000
            ),
        }
        for side, value in (("start", start), ("end", end))
    }


def parse(text, **kwargs):
    return reset_rules(
        [{"source_id": "official", "text": text, **kwargs}], participation()
    )


@pytest.mark.parametrize(
    "text,weekday,clock,action,subject",
    [
        ("可獲得數量於每週三0點初始化", 2, "00:00", "初始化", "可獲得數量"),
        ("紀錄會於每週三0點進行初始化", 2, "00:00", "初始化", "紀錄"),
        ("任務進行狀態於每週三0點初始化", 2, "00:00", "初始化", "任務進行狀態"),
        ("會於每週星期四0:00初始化", 3, "00:00", "初始化", "公告未寫對象"),
        (
            "可購買次數會在每週四0:00增加10個(可累積)",
            3,
            "00:00",
            "增加10個",
            "可購買次數",
        ),
        ("會在每週星期四0:00增加25,000隻", 3, "00:00", "增加25,000隻", "公告未寫對象"),
        ("進度會於每週日0：00重置", 6, "00:00", "初始化", "進度"),
        ("每週天上午 9:30初始化", 6, "09:30", "初始化", "公告未寫對象"),
        ("每週一下午 1:05增加2次", 0, "13:05", "增加2次", "公告未寫對象"),
        ("每週二晚上 9:00增加3點", 1, "21:00", "增加3點", "公告未寫對象"),
        ("每週五凌晨 12:00初始化", 4, "00:00", "初始化", "公告未寫對象"),
        ("每週六中午 12:00初始化", 5, "12:00", "初始化", "公告未寫對象"),
    ],
)
def test_sentence_variants(text, weekday, clock, action, subject):
    (rule,) = parse(text)["rules"]
    assert (rule["weekday"], rule["time"]) == (weekday, clock)
    assert rule["details"] == [
        {"subject": subject, "action": action, "source_id": "official", "text": text}
    ]
    assert rule["first_week"] == "首週：公告未寫"
    assert rule["first"].weekday() == weekday
    assert rule["first"] >= datetime(2030, 6, 3, 9, tzinfo=TAIPEI)
    assert rule["until"] == datetime(2030, 7, 1, 23, 59, tzinfo=TAIPEI)


@pytest.mark.parametrize(
    "first",
    [
        "(活動首周除外)",
        "(活動首週除外)",
        "(活動的首個週四除外)",
        "(活動開始後的首個週四除外)",
        "首個星期四除外",
        "\n※每週任務在活動開始的首個週四不會初始化。",
    ],
)
def test_first_week_only_skipped_when_explicit_in_same_method(first):
    text = "每週可簽到次數會於每週四0:00初始化。"
    (normal,) = parse(text)["rules"]
    (skipped,) = parse(text + first)["rules"]
    assert (skipped["first"] - normal["first"]).days == 7
    assert skipped["first_week"] == "活動首週除外"
    assert normal["first_week"] == "首週：公告未寫"


@pytest.mark.parametrize("text", ["首個星期四也會初始化", "首個週四也會初始化"])
def test_explicit_include_and_conflicting_weekday(text):
    (rule,) = parse("每週四0:00初始化。" + text)["rules"]
    assert rule["first"].day == 6
    assert rule["first_week"] == "首週也會初始化"
    result = parse("每週三0:00初始化。" + text)
    assert not result["rules"] and result["pending"]


@pytest.mark.parametrize(
    "text",
    [
        "每週BOSS攻略次數初始化票券",
        "部分玩家格蘭蒂斯每日任務未正常初始化進行補償",
        "每週三0:00初始化票券",
        "每週三0:00技能初始化",
        "每週三0:00初始化卷軸",
        "每週三0:00未正常初始化進行補償",
        "每週三0:00不會初始化",
        "每週三0:00不再初始化",
        "每週三0:00不重置",
        "每週三0:00不初始化",
        "取消每週三0:00初始化",
        "停用每週三0:00初始化",
        "每週三0:00 UTC初始化",
        "每週三0:00 GMT初始化",
        "每週三24:00初始化",
        "每週三0:60初始化",
        "每週三0:000初始化",
        "每天登入可發動次數會增加10次",
        "每週三下午13:00初始化",
    ],
)
def test_non_resets_invalid_times_and_unspecified_daily_time(text):
    assert not parse(text)["rules"]


@pytest.mark.parametrize(
    "extra", [{"kind": "table"}, {"structure": {"rows": [["每週三0:00初始化"]]}}]
)
def test_tables_do_not_supply_resets_or_first_week_rules(extra):
    assert not parse("每週三0:00初始化", **extra)["rules"]
    sources = [{"text": "每週四0:00初始化"}, {"text": "首個週四除外", **extra}]
    (rule,) = reset_rules(sources, participation())["rules"]
    assert rule["first_week"] == "首週：公告未寫"


def test_daily_bounds_merging_and_evidence_are_immutable():
    sources = [
        {"text": t}
        for t in ["每日0:00重置", "每天0:00增加10次", "紀錄會於每週三0點進行初始化"]
    ]
    bounds = participation()
    before = deepcopy((sources, bounds))
    result = reset_rules(sources, bounds)
    assert (sources, bounds) == before
    daily, weekly = result["rules"]
    assert daily["frequency"] == "DAILY" and daily["first"].day == 4
    assert len(daily["details"]) == 2
    assert weekly["frequency"] == "WEEKLY"
    for side in ("start", "end"):
        missing = deepcopy(bounds)
        missing.pop(side)
        assert not reset_rules(sources, missing)["rules"]
    date_only = {"start": {"date": "2030-06-03"}, "end": {"date": "2030-06-10"}}
    (rule,) = reset_rules([{"text": "每週一0:00初始化"}], date_only)["rules"]
    assert rule["first"].day == 10
    assert rule["first"].hour == 0 and rule["until"].hour == 23
    assert not reset_rules(sources, participation(end="2030-06-03T09:00"))["rules"]


def test_exact_start_time_and_inclusive_end():
    bounds = participation(start="2030-06-04T09:00", end="2030-06-05T00:00")
    (rule,) = reset_rules([{"text": "每週三0點初始化"}], bounds)["rules"]
    assert rule["first"] == rule["until"]
    assert not reset_rules([{"text": "每週三0點初始化。活動首週除外"}], bounds)["rules"]
    assert not reset_rules(
        [{"text": "每週三0點初始化"}],
        participation(start="2030-06-05T00:00", end="2030-06-05T00:00"),
    )["rules"]


def test_subject_after_clock_and_separate_sentences_merge():
    (rule,) = parse("每週三0點進度會初始化；每週三0點次數重置")["rules"]
    assert [d["subject"] for d in rule["details"]] == ["進度", "次數"]


@pytest.mark.parametrize(
    "start,exception,expected",
    [
        ({"date": "2030-06-05"}, "", "2030-06-12"),
        (participation(start="2030-06-05T09:00")["start"], "", "2030-06-12"),
        (participation(start="2030-06-05T00:00")["start"], "", "2030-06-12"),
        ({"date": "2030-06-05"}, "首個週三除外", "2030-06-12"),
        (
            participation(start="2030-06-05T09:00")["start"],
            "首個週三除外",
            "2030-06-12",
        ),
        (
            participation(start="2030-06-04T09:00")["start"],
            "首個週三除外",
            "2030-06-12",
        ),
        (participation(start="2030-06-04T09:00")["start"], "", "2030-06-05"),
    ],
)
def test_first_reset_uses_date_before_start_time_and_skips_only_once(
    start, exception, expected
):
    bounds = {**participation(), "start": start}
    result = reset_rules(
        [{"text": "可獲得數量於每週三0點初始化。" + exception}], bounds
    )
    (rule,) = result["rules"]
    assert rule["first"].date().isoformat() == expected
    assert rule["first_week"] == ("活動首週除外" if exception else "首週：公告未寫")


@pytest.mark.parametrize(
    "text,subject",
    [
        (
            "⭐每天可以完成1次，每週最多5次，每週可簽到次數會於每週四0:00初始化。(活動首周除外)",
            "每週可簽到次數",
        ),
        (
            "⭐花費30楓葉點數可以購買戰鬥訓練晶片x1或特殊訓練晶片x1，可購買次數會在每週四0:00增加10個(可累積)。",
            "可購買次數",
        ),
        (
            "⭐可獲得經驗值的次數，會於每週星期四0:00初始化。(活動首周除外)",
            "可獲得經驗值的次數",
        ),
        (
            "🐙進度與可進行次數會於每週四0:00初始化，活動期間最多完成4次。",
            "進度與可進行次數",
        ),
        (
            "🦋點擊UI右側的「確認任務」按鈕，可以確認露希妲之夢任務來獲得露希妲、變身燃燒角色經驗值，任務分為每週四0:00初始化的每週任務、只能完成一次的賽季任務。",
            "公告未寫對象",
        ),
        ("※✦⭐🔥🦋進度將於每週四0:00初始化", "進度"),
        ("說明、進度將於每週四0:00初始化", "進度"),
        ("說明：進度將於每週四0:00初始化", "進度"),
        ("說明,進度將於每週四0:00初始化", "進度"),
    ],
)
def test_subject_keeps_last_noun_phrase_and_strips_symbols(text, subject):
    (rule,) = parse(text)["rules"]
    assert rule["details"][0]["subject"] == subject
    assert rule["details"][0]["text"] == text.split("。")[0]


@pytest.mark.parametrize("schedule", ["於星期四", "在星期四", "於週四", "在週四"])
def test_implicit_weekly_schedule_requires_weekly_context_in_same_sentence(schedule):
    text = (
        "🦋一天1次，一週最多5次，登入並點擊【領取骰子】就能獲得4顆骰子，每週可簽到次數"
        + schedule
        + "0:00初始化。"
    )
    (rule,) = parse(text)["rules"]
    assert (rule["frequency"], rule["weekday"], rule["time"]) == ("WEEKLY", 3, "00:00")
    assert rule["details"][0]["subject"] == "每週可簽到次數"
    assert not parse("可簽到次數" + schedule + "0:00初始化。")["rules"]
    assert not parse("每週可簽到5次。可簽到次數" + schedule + "0:00初始化。")["rules"]
