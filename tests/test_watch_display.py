"""Search-card watch controls stay outside links and preserve keyboard order."""

import re
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from test_overview import activity

from app.main import templates
from app.overview import reward_context


def card_page(*, read_only=False):
    rows = []
    for index, (saved, changed) in enumerate(
        [(False, False), (True, False), (True, True)]
    ):
        rows.append(
            activity(
                str(index),
                kind="reward",
                needs_reanalysis=True,
                reward={"name": "測試獎勵", "type": "其他"},
                watch={
                    "id": str(index),
                    "kind": "reward",
                    "saved": saved,
                    "changed": changed,
                },
            )
        )
    rows.append(activity("plain"))
    return templates.get_template("index.html").render(
        results=rows,
        query="測試",
        status="",
        type="",
        statuses=[],
        reward_types=[],
        configured=True,
        reward_context=reward_context,
        overview=None,
        read_only=read_only,
        request=SimpleNamespace(
            url=SimpleNamespace(path="/", query="q=test&watched=1"),
            query_params={"q": "test", "watched": "1"},
        ),
    )


def test_card_forms_belong_to_their_card_outside_its_link_in_tab_order():
    page = BeautifulSoup(card_page(), "html.parser")
    cards = page.select(".result-with-watch")
    assert len(cards) == 4
    for index, card in enumerate(cards[:3]):
        link = card.select_one(":scope > a.result-card")
        controls = card.select_one(":scope > .card-watch-controls")
        assert controls and link.find_next_sibling() is controls
        assert len(card.select('form[action="/watch"]')) == 1
        assert not link.select("button, form, input")
        assert len(link.select("article > *")) == 7
        assert card.select_one('form[action="/watch"] input[name="id"]')[
            "value"
        ] == str(index)
        assert card.select_one('input[name="back"]')["value"] == "/?q=test&watched=1"
        assert len(controls.select('form[action="/watch/seen"]')) == int(index == 2)
        focusable = card.select("a, button, input:not([type=hidden]), [tabindex]")
        assert focusable[0] is link
        assert all(node.name == "button" for node in focusable[1:])
        assert not card.select("[tabindex]")
        assert card.select_one(".card-kind .badge").text == "獎勵"
        assert card.select_one(".card-kind .needs-review").text == "需重新整理"
    assert not cards[-1].select("form, .card-watch-controls")
    status = cards[2].select_one('.card-watch-controls [role="status"]')
    assert status.text == "來源已更新"
    assert status["aria-label"] == status["title"] == "關注項目的來源已更新"
    assert [button.text for button in cards[2].select("button")] == [
        "取消關注",
        "已看過",
    ]


def test_read_only_search_cards_have_no_forms():
    page = BeautifulSoup(card_page(read_only=True), "html.parser")
    assert not page.select(
        'form[method="post"], button:not(form[role="search"] button)'
    )
    assert not page.select("input[name=watched]")
    assert not page.select(
        ".card-watch-controls, .has-watch-controls, .has-watch-updates"
    )
    assert "來源已更新" not in str(page)
    assert "我的關注" not in str(page)


def test_card_controls_use_original_font_padding_and_reserve_text_space():
    page = BeautifulSoup(card_page(), "html.parser")
    rules = {
        selector.strip(): declarations
        for selector, declarations in re.findall(
            r"([^{}]+)\{([^{}]*)\}", page.style.text
        )
    }
    assert "font: inherit" in rules["input, select, button"]
    assert "padding: .6rem" in rules["input, select, button"]
    assert "padding: .15rem .5rem" in rules[".badge"]
    assert ".has-watch-controls .card-kind" not in rules
    assert ".has-watch-controls .card-kind .badge" not in rules
    for property_name in ("font-size", "line-height", "padding"):
        assert property_name not in rules[".card-watch-controls button"]
    assert "flex-direction: column" in rules[".card-watch-controls"]
    assert "margin-inline-end" in rules[".has-watch-controls .card-title"]
    assert (
        "margin-inline-end"
        in rules[".has-watch-updates .reward-context, .has-watch-updates .result-state"]
    )
    assert page.select_one(".has-watch-updates .card-title")["title"] == "測試獎勵"


@pytest.mark.parametrize("read_only", [False, True])
def test_other_watch_locations_keep_full_status_and_normal_forms(read_only):
    html = templates.get_template("components.html").module.watch_controls(
        {"id": "activity", "kind": "activity", "saved": True, "changed": True},
        "/watch",
        read_only,
    )
    view = BeautifulSoup(html, "html.parser")
    if read_only:
        assert not view.get_text(strip=True)
    else:
        assert view.select_one('[role="status"]').text == "關注項目的來源已更新"
    assert len(view.select("form")) == (0 if read_only else 2)
    assert not view.select(".card-watch-controls")
