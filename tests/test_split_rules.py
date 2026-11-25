"""Pure manual split validation and offline Node parity."""

import hashlib
import json
from copy import deepcopy

import pytest
from test_node_import import frozen_backup as frozen_backup

from app.config import ROOT
from app.node_backup.catalog import load_catalog
from app.node_backup.html import merge_manual
from app.split_rules import SplitError, manual_activity, review_document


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
    "change,status",
    [
        ({"fingerprint": ["old"]}, 409),
        ({"method": [""]}, 422),
        ({"method": ["x" * 101]}, 422),
        ({"title": ["x" * 101]}, 422),
        ({"own": []}, 422),
        ({"shared": ["B1"]}, 422),
        ({"own": ["B999"]}, 422),
        ({"parent": ["foreign"]}, 422),
        ({"target": ["foreign"]}, 422),
        ({"title": [""]}, 422),
    ],
)
def test_manual_validation(change, status):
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
