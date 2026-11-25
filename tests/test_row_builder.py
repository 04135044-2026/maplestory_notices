"""Build a real activity page from plain data, without a Node Backup object."""

import base64
import json
from copy import deepcopy
from datetime import UTC, datetime

import pytest

from app.config import ROOT
from app.node_backup.catalog import split_event
from app.periods import FIXED_NOW
from app.row_builder import build_rows


@pytest.mark.parametrize("manual", [False, True])
def test_activity_page_rows_from_plain_inputs_without_model_results(manual):
    path = ROOT / "data/eval/node-expanded-2026-11-23T09-44-41-593Z.json"
    if not path.exists():
        pytest.skip("The private frozen snapshot is unavailable")
    files = {
        record["name"]: record for record in json.loads(path.read_bytes())["files"]
    }
    registry = json.loads(base64.b64decode(files["discovery.json"]["data"]))
    notice = registry["entries"]["1b246684202cb6b64fe7c54d"]
    name = notice["snapshot"]
    html = base64.b64decode(files[name]["data"])
    items = split_event(html.decode("utf-8"), notice)
    assert len(items) == 1
    for item in items:
        item["discoverySnapshot"] = name
    original = deepcopy(items)
    captured = datetime(2026, 11, 23, tzinfo=UTC)
    rows, diagnostics = build_rows(
        notices={notice["id"]: notice},
        snapshot_data={
            name: {"notice_id": notice["id"], "html": html, "captured_at": captured}
        },
        items=[] if manual else items,
        manual_splits=items if manual else (),
        comparison_time=FIXED_NOW,
    )
    activity = next(iter(rows["activities"].values()))
    assert len(rows["activities"]) == 1
    assert activity["id"] == items[0]["id"]
    assert activity["notice_id"] == notice["id"]
    assert activity["needs_reanalysis"] is False
    snapshot = next(iter(rows["source_snapshots"].values()))
    assert snapshot["html"] == html and snapshot["captured_at"] == captured
    expected_methods = {
        method["id"] for method in items[0]["methods"] if method["kind"] == "method"
    }
    assert {row["id"] for row in rows["methods"].values()} == expected_methods
    assert rows["original_blocks"] and rows["method_blocks"]
    assert rows["periods"] and rows["rewards"] and rows["image_links"]
    assert all(row["snapshot_id"] == snapshot["id"] for row in rows["periods"].values())
    assert not rows["facts"] and not rows["processing_runs"]
    assert (
        not rows["import_batches"]
        and not rows["watches"]
        and not rows["correction_versions"]
    )
    assert not diagnostics["needs_reanalysis"]
    assert not diagnostics["processing_metadata_rejections"]
    assert diagnostics["status_comparison"]["fixed_now"] == FIXED_NOW.isoformat()
    assert items == original
