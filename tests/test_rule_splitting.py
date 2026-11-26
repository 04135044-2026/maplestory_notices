"""Initial rules use source structure; legacy outputs stay byte-for-byte equal."""

from copy import deepcopy
from urllib.parse import urlsplit

import pytest
from test_node_import import frozen_backup as frozen_backup

from app.node_backup.catalog import split_event
from app.node_backup.html import DATE, ELIGIBILITY, OFFICIAL, digest, review_blocks
from app.node_backup.primary import primary_catalog
from app.periods import timeline
from app.rule_splitting import normalize_roles, split_notice


def cases(backup):
    source = backup.json("activity-source.json") or backup.json("summary.json")
    for n in backup.json("discovery.json")["entries"].values():
        if (
            n["kind"] == "version"
            and urlsplit(n["url"]).hostname != "maplestory.beanfun.com"
        ):
            yield (
                n,
                backup.text(
                    source["snapshot"] if n["url"] == OFFICIAL else n["snapshot"]
                ),
            )


def test_frozen_legacy_outputs_and_initial_coverage(frozen_backup):
    rescued, retained = 0, 0
    for notice, html in cases(frozen_backup):
        old = (
            primary_catalog(html)
            if notice["url"] == OFFICIAL
            else split_event(html, notice)
        )
        if notice["url"] == OFFICIAL:
            for item in old:
                item["local"] = [
                    s for s in item["sources"] if s.get("scope") == "活動共用條件與說明"
                ]
                item["date"] = next(
                    (s for s in item["local"] if DATE.search(s["text"])), None
                )
        assert split_notice(notice, html, "node") == old
        initial = split_notice(notice, html, "v1")
        if old:
            retained += 1
            assert len(initial) >= len(old), notice["title"]
        else:
            rescued += bool(initial)
        assert len({a["id"] for a in initial}) == len(initial)
        for activity in initial:
            assert activity["id"] == "beanfun-event-" + digest(
                notice["url"] + "\n" + activity["title"]
            )
            assert len({m["id"] for m in activity["methods"]}) == len(
                activity["methods"]
            )
            assert all(m["sourceIds"] for m in activity["methods"])
            assert all(
                not set(m["sourceIds"]) & set(m["sharedSourceIds"])
                for m in activity["methods"]
            )
    assert retained == 15 and rescued >= 7


def test_primary_template_is_url_independent_and_games_own_their_dates(frozen_backup):
    notice, html = next((n, h) for n, h in cases(frozen_backup) if n["url"] == OFFICIAL)
    renamed = {
        **notice,
        "url": "https://beanfun-event.beanfun.com/EventAD_Mobile/EventAD?eventAdId=999999",
    }
    initial = split_notice(renamed, html, "v1")
    games = {a["title"]: a for a in initial}
    for title in [
        "搖滾音樂節演出！",
        "享受墮落城市搖滾音樂節",
        "極限RUSH",
        "三眼章魚直火燒烤",
        "甩頭冠軍",
        "消除壓力！",
        "墮落城市贓物商店",
        "搖滾音樂節幸運箱",
        "墮落城市官方周邊商店",
    ]:
        game = games[title]
        assert game["methods"][0]["sourceIds"]
        assert any(
            s["id"] in game["methods"][0]["sourceIds"] and DATE.search(s["text"])
            for s in game["sources"]
        )
    assert timeline(games["甩頭冠軍"])["participation"]["start"]["date"].endswith(
        "-10-28"
    )
    assert timeline(games["三眼章魚直火燒烤"])["participation"]["start"][
        "date"
    ].endswith("-10-21")


def test_challenger_intro_headings_do_not_become_every_methods_shared_content(
    frozen_backup,
):
    notice, html = next(
        (n, h) for n, h in cases(frozen_backup) if n["id"] == "718f1389679bbf00245aebc0"
    )
    items = split_notice(notice, html, "v1")
    level = next(m for a in items for m in a["methods"] if m["title"] == "等級任務")
    assert level["sourceIds"]
    for activity in items:
        for method in activity["methods"]:
            assert len(method["sharedSourceIds"]) <= 15
            assert not set(level["sourceIds"]) & set(method["sharedSourceIds"])
            assert any(
                "挑戰者轉移區" in b["text"]
                and "拍賣" in b["text"]
                and b["id"] in method["sharedSourceIds"]
                for b in activity["sources"]
            )


def test_intro_content_is_first_method_but_conditions_remain_shared_and_ids_stable():
    html = (
        '<div class="content"><h1>Page</h1><div><h3>活動時間：</h3>'
        "<p>2026/11/01 ~ 2026/12/01</p></div>"
        "<div><h3>Page</h3><p>參加條件：101級</p><p>一般說明</p>"
        '<p style="font-size:20pt;font-weight:bold">【活動甲】</p>'
        "<p>活動日期：11/02 ~ 11/30</p>"
        "<p>【方法甲】</p><p>獲得獎勵甲</p><p>【方法乙】：說明</p><p>獲得獎勵乙</p>"
        "</div><div><h3>編輯紀錄</h3><p>11/03 更新</p></div>"
        "<div><h3>注意事項</h3><p>注意</p></div></div>"
    )
    notice = {
        "id": "n",
        "url": "https://beanfun-event.beanfun.com/EventAD_Mobile/EventAD?eventAdId=999999",
        "kind": "version",
        "title": "Page",
    }
    items = split_notice(notice, html, "v1")
    shared_text = {
        b["text"]
        for a in items
        for m in a["methods"]
        for b in a["sources"]
        if b["id"] in m["sharedSourceIds"]
    }
    assert {"參加條件：101級", "11/03 更新", "注意"} <= shared_text
    assert not {"一般說明", "獲得獎勵甲", "獲得獎勵乙"} & shared_text
    first = items[0]["methods"][0]
    assert first["title"] == "Page"
    assert [
        b["text"] for b in items[0]["sources"] if b["id"] in first["sourceIds"]
    ] == ["一般說明"]
    assert first["id"] == items[0]["id"] + "-method-" + digest("\nPage")
    changed = split_notice(notice, html.replace("獲得獎勵甲", "獲得新獎勵"), "v1")
    assert [(a["id"], [m["id"] for m in a["methods"]]) for a in items] == [
        (a["id"], [m["id"] for m in a["methods"]]) for a in changed
    ]
    assert not split_notice(notice, html, "v1", has_agents=True)
    assert not split_notice(
        {**notice, "url": "https://maplestory.beanfun.com/bulletin?bid=999999"},
        html,
        "v1",
    )


@pytest.mark.parametrize(
    "nid,title,first_activity,start,end",
    [
        ("1b246684202cb6b64fe7c54d", "露希妲的神祕庭園", "成長肥料商店", 6, 19),
        ("3fdc8269d79a1516aa998371", "全新BOSS－瑪麗西亞", "邁向紅月", 5, 14),
    ],
)
def test_frozen_intro_gameplay_and_boss_loot_are_owned_not_shared(
    frozen_backup, nid, title, first_activity, start, end
):
    notice, html = next((n, h) for n, h in cases(frozen_backup) if n["id"] == nid)
    items = split_notice(notice, html, "v1")
    activity = items[0]
    method = activity["methods"][0]
    assert activity["title"] == first_activity
    assert method["title"] == title
    expected = {
        b["id"]
        for _, b in review_blocks(html)[1]
        if start <= int(b["id"][1:]) <= end
        and not DATE.search(b["text"])
        and not ELIGIBILITY.search(b["text"])
    }
    assert expected and expected <= set(method["sourceIds"])
    assert all(
        not expected & set(m["sharedSourceIds"]) for a in items for m in a["methods"]
    )
    assert method["id"] == activity["id"] + "-method-" + digest("\n" + title)


@pytest.mark.parametrize("named", [False, True])
def test_intro_with_only_date_and_eligibility_does_not_create_empty_main_method(named):
    section = "<p>【方法】</p><p>方法內容</p>" if named else ""
    html = (
        '<div class="content"><h1>Page</h1><div><h3>Page</h3>'
        "<p>活動日期：2026/11/02 ~ 2026/11/30</p><p>參加條件：101級</p>"
        + section
        + "</div></div>"
    )
    notice = {
        "id": "n",
        "url": "https://example.invalid/event",
        "kind": "version",
        "title": "Metadata title",
    }
    items = split_notice(notice, html, "v1")
    if not named:
        assert items == []
    else:
        assert [m["title"] for m in items[0]["methods"]] == ["方法"]
        assert items[0]["methods"][0]["sourceIds"]
        assert timeline(items[0])["participation"]["start"]["date"] == "2026-11-02"
        assert all(
            not DATE.search(b["text"]) and not ELIGIBILITY.search(b["text"])
            for b in items[0]["sources"]
            if b["id"] in items[0]["methods"][0]["sourceIds"]
        )


def test_image_intro_merges_with_same_named_section_without_changing_identity():
    intro_image = "https://tw.hicdn.beanfun.com/test/intro.png"
    body_image = "https://tw.hicdn.beanfun.com/test/body.png"
    html = (
        '<div class="content"><h1>Page</h1><div><h3>Page</h3>'
        f'<img src="{intro_image}">'
        '<p style="font-size:20pt;font-weight:bold">【Page】</p><p>玩法</p>'
        f'<img src="{body_image}"></div></div>'
    )
    notice = {
        "id": "n",
        "url": "https://example.invalid/event",
        "kind": "version",
        "title": "Metadata title",
    }
    items = split_notice(notice, html, "v1")
    assert len(items) == 1 and len(items[0]["methods"]) == 1
    method = items[0]["methods"][0]
    assert method["title"] == "Page"
    assert method["images"] == [intro_image, body_image]
    assert len(method["sourceIds"]) == len(set(method["sourceIds"]))
    assert method["id"] == items[0]["id"] + "-method-" + digest("\nPage")


def test_unheaded_page_title_does_not_reclassify_intro_notes_as_named_settings():
    html = (
        '<div class="content"><h1>基本設定</h1><div><h3>基本設定</h3>'
        "<p>活動日期：2026/11/02 ~ 2026/11/30</p><p>※開頭玩法說明</p></div></div>"
    )
    notice = {
        "id": "n",
        "url": "https://example.invalid/event",
        "kind": "version",
        "title": "基本設定",
    }
    items = split_notice(notice, html, "v1")
    assert len(items) == 1
    first = items[0]["methods"][0]
    assert first["title"] == "基本設定"
    assert [
        b["text"] for b in items[0]["sources"] if b["id"] in first["sourceIds"]
    ] == ["※開頭玩法說明"]


def test_role_normalization_uses_section_owner_and_promotes_universal_blocks():
    def method(mid, ids):
        return {"id": mid, "sourceIds": ids, "sharedSourceIds": ["B1", "B1", "B3"]}

    items = [
        {
            "id": "a",
            "methods": [
                method("m1", ["B1", "B2", "B3"]),
                method("m2", ["B1", "B2", "B4"]),
                method("m3", ["B1", "B5"]),
            ],
        },
        {"id": "b", "methods": [method("m4", ["B2", "B6"])]},
    ]
    owners = {
        "B1": ("a", "m1"),
        "B2": ("a", "m2"),
        "B3": ("a", "m1"),
        "B4": ("a", "m2"),
        "B5": ("a", "m3"),
        "B6": ("b", "m4"),
    }
    normalized = normalize_roles(deepcopy(items), owners)
    first, second, third = normalized[0]["methods"]
    assert first["sourceIds"] == ["B3"]
    assert "B2" in second["sourceIds"] and "B1" in third["sharedSourceIds"]
    assert normalized[1]["methods"][0]["sourceIds"] == ["B6"]
    assert all(
        len(m["sharedSourceIds"]) == len(set(m["sharedSourceIds"]))
        and not set(m["sourceIds"]) & set(m["sharedSourceIds"])
        for a in normalized
        for m in a["methods"]
    )


def test_unsupported_rule_generation_is_rejected():
    with pytest.raises(ValueError, match="Unsupported split rule version"):
        split_notice({"url": "u", "kind": "version"}, "", "future")
