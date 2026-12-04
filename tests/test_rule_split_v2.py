"""Horizontal separators group activities without changing legacy split results."""

import pytest

from app.periods import timeline
from app.rule_splitting import split_notice

NOTICE = {
    "id": "synthetic",
    "url": "https://example.invalid/event",
    "title": "Page",
    "kind": "version",
}


def page(body):
    return (
        '<div class="content"><h1>Page</h1><div><h3>活動時間：</h3>'
        "<p>2026/03/01 ~ 2026/05/01</p></div><div><h3>Page</h3>" + body + "</div></div>"
    )


def section(title, content="", level=2):
    return f"<h{level}>{title}</h{level}>" + content


def dated(start="2026/03/01", label="活動日期"):
    return f"<p>{label}：{start} ~ 2026/04/30</p><p>可獲得測試幣</p>"


def split(body, version="v2"):
    return split_notice(NOTICE, page(body), version)


def names(items):
    return [(a["title"], [m["title"] for m in a["methods"]]) for a in items]


def coverage(items):
    return {
        bid
        for a in items
        for m in a["methods"]
        for bid in m["sourceIds"] + m["sharedSourceIds"]
    }


def split_content(items):
    # Period inference metadata does not change splitting or summary inputs.
    return [
        {k: v for k, v in item.items() if k not in {"period_rule", "period_reference"}}
        for item in items
    ]


def test_without_horizontal_separator_output_is_exactly_v1():
    body = section("Normal", dated()) + section("Encore", dated("2026/04/01"))
    assert split_content(split(body)) == split_content(split(body, "v1"))
    assert split("<hr>" + body, "v1") == split(body, "v1")


@pytest.mark.parametrize("label", ["活動日期", "活動時間", "活動期間"])
def test_titles_within_separator_merge_and_keep_each_methods_own_dates(label):
    body = (
        section("Normal", dated(label=label))
        + section("Encore", dated("2026/04/01", label))
        + section("How it works", "<p>方法說明</p>", 4)
        + "<hr>"
        + section("Other", dated())
    )
    result, old = split(body), split(body, "v1")
    assert names(result) == [
        ("Normal", ["Normal", "Encore", "How it works"]),
        ("Other", ["Other"]),
    ]
    activity = result[0]
    assert (
        timeline(activity, activity["methods"][0])["participation"]["start"]["date"]
        == "2026-03-01"
    )
    assert (
        timeline(activity, activity["methods"][1])["participation"]["start"]["date"]
        == "2026-04-01"
    )
    assert activity["id"] == old[0]["id"]
    assert activity["methods"][0]["id"] == old[0]["methods"][0]["id"]
    assert coverage(result) == coverage(old)


def test_dated_title_starts_activity_when_current_first_title_has_no_date():
    body = (
        section("Overview", "<p>總說明</p>")
        + section("Dated", dated(), 4)
        + section("Encore", dated("2026/04/01"))
        + "<hr>"
    )
    assert names(split(body)) == [
        ("Overview", ["Overview"]),
        ("Dated", ["Dated", "Encore"]),
    ]


def test_first_title_after_separator_uses_initial_independence_rule():
    body = (
        section("First", dated())
        + "<hr>"
        + section("Shop", dated(), 4)
        + "<hr>"
        + section("Independent", dated() + "<p>參加條件：101級</p>", 4)
        + "<hr>"
        + section("Another major", "<p>沒有自己的日期</p>")
    )
    assert names(split(body)) == [
        ("First", ["First", "Shop"]),
        ("Independent", ["Independent"]),
        ("Another major", ["Another major"]),
    ]


def test_no_section_date_means_one_activity_despite_global_period():
    body = section("First", "<p>玩法</p>") + "<hr>" + section("Shop", "<p>商店</p>")
    result = split(body)
    assert names(result) == [("Page", ["First", "Shop"])]
    assert coverage(result) == coverage(split(body, "v1"))


@pytest.mark.parametrize("image_in_heading", [False, True])
def test_heading_only_activity_is_omitted_but_images_preserve_activity(
    image_in_heading,
):
    image = '<img src="https://tw.hicdn.beanfun.com/test/image.png">'
    picture = (
        section("Picture" + image) if image_in_heading else section("Picture", image)
    )
    body = section("First", dated()) + "<hr>" + section("Empty") + "<hr>" + picture
    result, old = split(body), split(body, "v1")
    assert names(result) == [("First", ["First"]), ("Picture", ["Picture"])]
    removed = coverage(old) - coverage(result)
    assert len(removed) == 1
    assert {b["text"] for a in old for b in a["sources"] if b["id"] in removed} == {
        "Empty"
    }
    assert result[-1]["methods"][0]["images"]


def test_unheaded_text_is_content_and_not_an_empty_heading():
    assert names(split("<p>只有玩法說明</p><hr>")) == [("Page", ["Page"])]


def test_hr_outside_announcement_does_not_change_v1():
    html = "<hr>" + page(
        section("First", "<p>玩法</p>") + section("Other", "<p>玩法</p>")
    )
    assert split_content(split_notice(NOTICE, html, "v2")) == split_content(
        split_notice(NOTICE, html, "v1")
    )
