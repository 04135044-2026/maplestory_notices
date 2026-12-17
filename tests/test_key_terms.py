"""Public rule examples, exclusions and safe shared fact rendering."""

import re
from copy import deepcopy

import pytest
from bs4 import BeautifulSoup

from app.key_terms import highlight_key_terms
from app.main import templates
from app.resets import reset_spans


@pytest.mark.parametrize(
    "annotated",
    [
        "以【帳號】為單位進行",
        "每個【角色】【每天】可以完成【1次】，【每週最多5次】",
        "【活動期間最多完成25次】",
        "每狩獵【500隻等級範圍怪物】，就會發動一次技能",
        "領取創建獎勵每個【帳號】【最多可領取5次】",
        "挑戰連接每個【帳號】【只能參與1次】",
        "靈魂雅努斯技能支援每個【帳號】僅能以一個【角色】參與",
        "【活動期間只能完成1次】任務",
        "擊破紀錄，【每週最多紀錄一次】",
        "挑戰者幸運箱【每週最多可以獲得100個】",
        "會於【每週四0:00初始化】【(活動首周除外)】",
        "【活動開始後的首個星期四也會初始化】",
        "任務進行狀態於【每週四0:00初始化】。【(活動首周除外)】",
        "可獲得數量於【每週三0點初始化】",
        "以【角色】為單位進行",
        "每個【角色】【每天】登入技能可發動次數會增加【10次】，【最多累積50次】",
        "【每日】可以完成【二次】",
        "【一天】可以領取【兩個】",
        "【一週】完成【三次】，【每月】完成【四次】",
        "【僅限一次】",
        "消滅【1,000隻等級範圍怪物】",
        "【每週星期四0：00增加5次】",
        "【每週三0點增加10個】",
        "【每週三0點增加10點】",
        "【每週三0點增加10隻】",
        "【隔天初始化】",
        "【(活動首週除外)】",
        "【（首個週四不會初始化）】",
        "【首個週四除外】",
        "每週數量【於星期四0:00初始化】",
        "HEXA矩陣初始化卷軸",
        "每週BOSS攻略次數初始化票券",
        "技能初始化",
        "可以初始化1次",
        "擁有500隻等級範圍怪物",
        "不含被初始化數量",
        "轉移時相關任務全部初始化",
        "4/20 23:59",
        "未正常初始化",
    ],
)
def test_public_examples_preserve_exact_text(annotated):
    raw = annotated.replace("【", "").replace("】", "")
    expected = re.findall("【(.*?)】", annotated)
    soup = BeautifulSoup(str(highlight_key_terms(raw, "限制")), "html.parser")
    assert [s.get_text() for s in soup.select("strong.key-term")] == expected
    assert soup.get_text() == raw
    assert all(tag.name == "strong" for tag in soup.find_all())


@pytest.mark.parametrize(
    "label", ["獎勵", "條件", "成本", "付費條件", "待確認", "標題", ""]
)
def test_other_labels_are_escaped_without_highlights(label):
    raw = '<img src=x onerror="alert(1)"> & 每天最多1次'
    soup = BeautifulSoup(str(highlight_key_terms(raw, label)), "html.parser")
    assert not soup.find_all()
    assert soup.get_text() == raw


@pytest.mark.parametrize("label", ["參加資格", "步驟", "限制"])
def test_manual_and_rule_facts_share_safe_template_rendering(label):
    raw = "<script>alert(1)</script> & 以帳號為單位進行，每天最多1次"
    fact = {"label": label, "text": raw, "manual": True, "needs_review": False}
    before = deepcopy(fact)
    note = {
        "id": "example",
        "title": "標示範例",
        "methods": [{"id": "method"}],
        "display": {
            "methods": {
                "method": {
                    "groups": [
                        {"label": label, "facts": [fact]},
                        {
                            "label": "獎勵",
                            "facts": [
                                {"label": "獎勵", "text": raw},
                                {"label": "待確認", "text": raw},
                            ],
                        },
                    ]
                }
            }
        },
    }
    render = templates.env.get_template("activity.html").render(
        note=note, read_only=True
    )
    soup = BeautifulSoup(render, "html.parser")
    assert soup.select_one(".fact-text").get_text() == raw
    assert [s.get_text() for s in soup.select(".key-term")] == ["帳號", "每天最多1次"]
    assert not soup.select(".fact-text script")
    assert soup.select_one(".badge").get_text() == "個人修正"
    assert not soup.select(
        '[data-label="獎勵"] .key-term, [data-label="待確認"] .key-term'
    )
    assert fact == before


def test_shared_reset_offsets_and_inverted_subject_without_calendar_changes():
    # Different data from the reserved acceptance cases.
    text = "數量每週五0：00初始化可領取額度。（活動首週除外）"
    assert [text[a:b] for a, b in reset_spans(text)] == [
        "每週五0：00初始化",
        "（活動首週除外）",
    ]


@pytest.mark.parametrize("unit", ["帳號", "角色", "伺服器", "世界"])
@pytest.mark.parametrize("pattern", ["以{}為單位進行", "每個{}可獲得福利"])
def test_unit_vocabulary(unit, pattern):
    raw = pattern.format(unit)
    soup = BeautifulSoup(str(highlight_key_terms(raw, "參加資格")), "html.parser")
    assert [s.get_text() for s in soup.select(".key-term")] == [unit]
    assert soup.get_text() == raw


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("最多可簽到5次", ["最多可簽到5次"]),
        ("每次開放派對樂園最多贊助20次", ["最多贊助20次"]),
        ("僅能領取一次獎勵", ["僅能領取一次"]),
        ("每個帳號限領1次", ["帳號", "限領1次"]),
        ("最多累積至14次", ["最多累積至14次"]),
        ("伺服器轉移最多可轉移5個角色", ["最多可轉移5個"]),
        ("最多獲得1份", ["最多獲得1份"]),
        ("結界核心最多可強化到12階段", []),
        ("可以初始化1次", []),
        ("重新建立職業角色後，任務進度全部初始化", []),
        ("活動期間最多25次", ["活動期間最多25次"]),
        ("活動期間只能完成1次", ["活動期間只能完成1次"]),
        ("於活動期間僅限轉換1次", ["僅限轉換1次"]),
        ("活動期間若系統發生問題…", []),
        ("可在活動期間內購買", []),
        ("於活動期間將陰陽扇轉換", []),
        ("完成每日任務和每週任務", []),
        ("每日任務一天1次", ["一天", "1次"]),
        (
            "每週任務於每週四0:00初始化（活動首周除外）",
            ["每週四0:00初始化", "（活動首周除外）"],
        ),
        ("點選【每日準備慶典】", []),
        ("點選【每週準備慶典】", []),
        ("每週任務的獎勵每週可以領取1次", ["每週", "1次"]),
        # Bound the newly generalized verbs and keep punctuation/units outside.
        ("最多可以各累積至兩份", ["最多可以各累積至兩份"]),
        ("最多累積至超過5次", []),
        ("最多可，簽到5次", []),
        ("最多可、簽到5次", []),
        ("最多可！簽到5次", []),
        ("最多可_簽到5次", []),
        ("僅能以一個角色參與", ["角色"]),
        ("活動期間1次", ["活動期間", "1次"]),
        ("點選【每日最多領取1次】後，每日可以領取1次", ["每日", "1次"]),
        ("點選【每週四0:00初始化】", []),
        ("最多【按鈕】5次", []),
        ("每週四0:00【重置資訊】初始化", ["每週"]),
    ],
)
def test_review_round_one_rules_preserve_text(raw, expected):
    soup = BeautifulSoup(str(highlight_key_terms(raw, "限制")), "html.parser")
    assert [s.get_text() for s in soup.select("strong.key-term")] == expected
    assert soup.get_text() == raw
