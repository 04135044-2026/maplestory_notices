"""Pure manual split validation and offline Node parity."""

import hashlib
import json
from copy import deepcopy

import pytest
from test_node_import import frozen_backup as frozen_backup

from app.config import ROOT
from app.node_backup.catalog import load_catalog
from app.node_backup.html import OFFICIAL, merge_manual
from app.node_backup.primary import primary_catalog
from app.split_rules import SplitError, editor_methods, manual_activity, review_document


def test_primary_editor_matches_nodes_with_duplicate_text_and_reports_unmapped():
    html = (
        '<div class="content"><h1>公告</h1><div><h3>活動時間：</h3>'
        "<p>共用期間</p></div><div><h3>公告</h3>"
        '<p style="font-size:20pt;font-weight:700">【活動】</p>'
        "<p>活動日期：2026/11/01</p><p>活動資格：101級</p><p>重複文字</p>"
        '<p style="font-size:15pt;font-weight:700">【方法】</p>'
        "<p>重複文字</p><li>無法對應的段落</li></div>"
        "<div><h3>注意事項</h3><p>注意事項內容</p></div></div>"
    )
    items = primary_catalog(html)
    document = review_document(html)
    editors = editor_methods({"url": OFFICIAL}, html, items)
    editor = editors[0]
    duplicate_ids = [b["id"] for b in document["blocks"] if b["text"] == "重複文字"]
    assert len(duplicate_ids) == 2
    assert duplicate_ids[0] in editor["shared"]
    assert editor["own"] == [duplicate_ids[1]]
    assert editor["unmapped"] == ["無法對應的段落"]
    # An unknown source with identical text must not be guessed from its text.
    items[0]["sources"].append({"id": "P999", "text": "重複文字"})
    items[0]["methods"][0]["sourceIds"] = ["P999"]
    editor = editor_methods({"url": OFFICIAL}, html, items)[0]
    assert not editor["own"] and editor["unmapped"] == ["重複文字"]
    stale = editor_methods({"url": OFFICIAL}, html, items, stale=True)[0]
    assert stale["own"] == stale["shared"] == stale["unmapped"] == []


def test_primary_frozen_editor_mapping_counts(frozen_backup):
    html = frozen_backup.text(frozen_backup.json("activity-source.json")["snapshot"])
    editors = editor_methods({"url": OFFICIAL}, html, primary_catalog(html))
    complete = sum(not e["unmapped"] for e in editors)
    partial = sum(
        bool(e["unmapped"]) and bool(e["own"] or e["shared"]) for e in editors
    )
    missing = sum(
        bool(e["unmapped"]) and not (e["own"] or e["shared"]) for e in editors
    )
    assert (complete, partial, missing) == (14, 0, 0)


def project(items):
    return [
        {
            "id": a["id"],
            "title": a["title"],
            "images": a.get("images", []),
            "sharedImages": a.get("sharedImages", []),
            "sources": [
                {"id": s["id"], "scope": s.get("scope", "")} for s in a["sources"]
            ],
            "methods": [
                {
                    "id": m["id"],
                    "title": m["title"],
                    "kind": m["kind"],
                    "sourceIds": m.get("sourceIds", []),
                    "sharedSourceIds": m.get("sharedSourceIds", []),
                    "images": m.get("images", []),
                }
                for m in a["methods"]
            ],
        }
        for a in items
    ]


def sha(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def test_manual_activity_and_merge_match_frozen_node_oracles(frozen_backup):
    cases = json.loads(
        (ROOT / "tests/fixtures/node_manual_split.json").read_text(encoding="utf-8")
    )
    catalog = load_catalog(frozen_backup)
    notices = frozen_backup.json("discovery.json")["entries"]
    assert len(cases) == 2
    for case in cases:
        notice = notices[case["notice_id"]]
        document = review_document(frozen_backup.text(notice["snapshot"]))
        automatic = deepcopy(
            [a for a in catalog if a.get("officialUrl") == notice["url"]]
        )
        entry = manual_activity(document, case["input"], automatic, notice)
        assert entry["id"] == case["activity_id"]
        assert entry["methods"][0]["id"] == case["method_id"]
        assert sha(project([entry])) == case["manual_sha256"]
        assert sha(project(merge_manual(automatic, [entry]))) == case["merged_sha256"]


@pytest.mark.parametrize(
    "change,status,message",
    [
        ({"fingerprint": ["old"]}, 409, "來源已更新，請重新核對人工歸屬。"),
        ({"method": [""]}, 422, "方法名稱未填。"),
        ({"method": ["x" * 101]}, 422, "活動或方法名稱超過 100 字。"),
        ({"title": ["x" * 101]}, 422, "活動或方法名稱超過 100 字。"),
        ({"own": []}, 422, "未勾選任何方法內容。"),
        ({"shared": ["B1"]}, 422, "同一區塊不可同時勾選為方法內容與共用條件。"),
        ({"own": ["B999"]}, 422, "勾選的區塊不在這份公告。"),
        ({"parent": ["foreign"]}, 422, "選取的活動或方法已不在這份來源。"),
        ({"target": ["foreign"]}, 422, "選取的活動或方法已不在這份來源。"),
        ({"title": [""]}, 422, "新增活動時請填寫活動名稱。"),
        ({"method": [""], "own": []}, 422, "方法名稱未填。"),
        ({"title": ["x" * 101], "own": []}, 422, "活動或方法名稱超過 100 字。"),
        ({"own": [], "shared": ["B999"]}, 422, "未勾選任何方法內容。"),
        (
            {"own": ["B999"], "shared": ["B999"]},
            422,
            "同一區塊不可同時勾選為方法內容與共用條件。",
        ),
        ({"method": ["😀" * 51]}, 422, "活動或方法名稱超過 100 字。"),
    ],
)
def test_manual_validation(change, status, message):
    document = review_document("<p>Source</p>")
    form = {
        "fingerprint": [document["fingerprint"]],
        "title": ["Activity"],
        "method": ["Method"],
        "own": ["B1"],
        **change,
    }
    with pytest.raises(SplitError) as caught:
        manual_activity(
            document, form, [], {"id": "notice", "url": "https://example.invalid"}
        )
    assert caught.value.status == status
    assert str(caught.value) == message
