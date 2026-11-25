"""Adapt a validated Node backup to shared row inputs and its import report."""

from app.node_backup.catalog import load_catalog
from app.node_backup.html import fingerprint
from app.periods import FIXED_NOW
from app.row_builder import build_rows, timestamp

IMPORT_REVISION = 8


def prepare(backup):
    entries = backup.json("discovery.json", {"entries": {}})["entries"]
    analysis = backup.json("notice-analysis.json", {})
    images = backup.json("official-images.json", {})
    summaries = backup.json("activity-methods.json", {}).get("methods", {})
    items = load_catalog(backup)
    notice_for_url, owner, captured = {}, {}, {}

    def snapshot_refs(value, notice_id):
        if isinstance(value, dict):
            if value.get("snapshot"):
                name = value["snapshot"]
                if name in owner and owner[name] != notice_id:
                    raise ValueError("Snapshot belongs to conflicting notices")
                owner[name] = notice_id
                if timestamp(value.get("capturedAt")):
                    captured[name] = timestamp(value["capturedAt"])
            for nested in value.values():
                snapshot_refs(nested, notice_id)
        elif isinstance(value, list):
            for nested in value:
                snapshot_refs(nested, notice_id)

    for notice in entries.values():
        notice_for_url[notice["url"]] = notice["id"]
        snapshot_refs(notice, notice["id"])
    for entry in analysis.values():
        if notice_id := notice_for_url.get(entry["url"]):
            snapshot_refs(entry, notice_id)
    primary = backup.json("activity-source.json") or backup.json("summary.json")
    primary_notice = next(
        (e["id"] for e in entries.values() if e.get("existing")), None
    )
    if primary and primary_notice:
        owner[primary["snapshot"]] = primary_notice
        for name in backup.files:
            if name.startswith("19129-"):
                owner[name] = primary_notice
    rows, diagnostics = build_rows(
        notices=entries,
        snapshot_data={
            name: {
                "notice_id": owner.get(name),
                "html": content,
                "captured_at": captured.get(name),
            }
            for name, content in backup.files.items()
            if name.endswith(".html")
        },
        # load_catalog already reconciled the Node manual split records.
        items=items,
        comparison_time=FIXED_NOW,
        image_records=images,
        image_assets={
            name[6:]: content
            for name, content in backup.files.items()
            if name.startswith("image-")
        },
        analysis=analysis,
        summaries=summaries,
    )
    rejected = diagnostics["rejected_facts"]
    omitted_names = [
        "calendar-exports.json",
        "schedule.json",
        "source-update.json",
        "jobs.json",
        "pending-codex-batch.json",
        "model-preferences.json",
    ]
    omitted = {}
    single_objects = {
        "schedule.json",
        "source-update.json",
        "model-preferences.json",
        "pending-codex-batch.json",
    }
    for name in omitted_names:
        if name in backup.files:
            value = backup.json(name)
            omitted[name] = {
                "present": True,
                "records": len(value)
                if name not in single_objects and isinstance(value, (dict, list))
                else int(value is not None),
                "unit": "object" if name in single_objects else "record",
                "bytes": len(backup.files[name]),
            }
            if name in single_objects and isinstance(value, dict):
                omitted[name]["fields"] = len(value)
        else:
            omitted[name] = {"present": False, "records": 0}
    root_summary = backup.json("summary.json", {})
    for index, (kind, fact) in enumerate(root_summary.get("summary", {}).items()):
        rejected.append(
            {
                "activity_id": None,
                "method_id": None,
                "index": index,
                "kind": kind,
                "source_id": fact.get("source") if isinstance(fact, dict) else None,
                "reason": "legacy_single_method_summary_has_no_unambiguous_method_id",
                "fact_fingerprint": fingerprint(fact),
            }
        )
    report = {
        "import_revision": IMPORT_REVISION,
        "backup_sha256": backup.sha256,
        "counts": {
            name: len(values)
            for name, values in rows.items()
            if name != "import_batches"
        },
        "agent_original_blocks_recovered": diagnostics[
            "agent_original_blocks_recovered"
        ],
        "needs_reanalysis": diagnostics["needs_reanalysis"],
        "rejected_facts": rejected,
        "processing_metadata_rejections": diagnostics["processing_metadata_rejections"],
        "omitted_second_layer": omitted,
        "theme": {
            "present": False,
            "reason": "Node theme is browser-local; not included in this backup",
        },
        "manual_edits_present": "manual-edits.json" in backup.files,
        "status_comparison": diagnostics["status_comparison"],
        "models_called": 0,
        "vectors_created": 0,
        "image_storage": (
            "Immutable bytes in image_assets; URLs and ownership in image_links"
        ),
    }
    rows["import_batches"][(backup.sha256,)] = {
        "sha256": backup.sha256,
        "report": report,
    }
    return rows, report
