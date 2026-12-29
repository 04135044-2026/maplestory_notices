"""Read official blocks belonging to the same current method as an image."""

import sqlalchemy as sa

from app import models as m
from app.images import image_urls


def load_blocks(connection, *, menu=False):
    blocks = list(
        connection.execute(
            sa.select(
                m.method_blocks.c.method_id,
                m.original_blocks.c.structure,
                m.original_blocks.c.text,
            )
            .join(
                m.original_blocks,
                (m.original_blocks.c.source_id == m.method_blocks.c.source_id)
                & (m.original_blocks.c.snapshot_id == m.method_blocks.c.snapshot_id),
            )
            .join(
                m.activities,
                (m.activities.c.id == m.method_blocks.c.activity_id)
                & (m.activities.c.snapshot_id == m.method_blocks.c.snapshot_id),
            )
            .join(
                m.activity_versions,
                (m.activity_versions.c.id == m.method_blocks.c.activity_version_id)
                & (
                    m.activity_versions.c.source_fingerprint
                    == m.activities.c.source_fingerprint
                )
                & (
                    m.activity_versions.c.result_fingerprint
                    == m.activities.c.result_fingerprint
                ),
            )
        ).mappings()
    )
    blocks = [dict(b) for b in blocks]
    for (context,) in connection.execute(
        sa.select(m.activity_versions.c.image_context).join(
            m.activities,
            (m.activities.c.id == m.activity_versions.c.activity_id)
            & (m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id)
            & (
                m.activities.c.source_fingerprint
                == m.activity_versions.c.source_fingerprint
            )
            & (
                m.activities.c.result_fingerprint
                == m.activity_versions.c.result_fingerprint
            ),
        )
    ):
        for mid, urls in (context or {}).get("method_images", {}).items():
            blocks.append({"method_id": mid, "text": "", "structure": {"images": urls}})
    rewards = {}
    query = sa.select(m.rewards.c.method_id, m.rewards.c.name)
    if menu:
        # Only the review page needs table order. Preserve the classifier's input.
        query = query.order_by(
            m.rewards.c.method_id,
            m.rewards.c.search_context["order"].as_integer(),
            m.rewards.c.id,
        )
    for mid, name in connection.execute(query):
        rewards.setdefault(mid, []).append(name)
    return [{**b, "reward_names": rewards.get(b["method_id"], [])} for b in blocks]


def context(connection, url, blocks=None):
    if blocks is None:
        blocks = index(load_blocks(connection))
    return blocks.get(url, {"candidates": [], "equipment": False})


def index(blocks):
    blocks = list(blocks)
    methods, names, equipment = {}, {}, set()
    texts = {}
    for b in blocks:
        texts.setdefault(b["method_id"], []).append(
            str(b["text"]) + " " + str(b["structure"])
        )
    for block in blocks:
        for url in image_urls(block["structure"]):
            methods.setdefault(url, set()).add(block["method_id"])
            if "裝備" in block["text"]:
                equipment.add(url)
        official = " ".join(texts[block["method_id"]])
        for name in block.get("reward_names", []):
            if name and name in official and not name.strip().isdigit():
                names.setdefault(block["method_id"], {})[name] = None
    return {
        url: {
            "candidates": list(
                dict.fromkeys(n for mid in mids for n in names.get(mid, {}))
            ),
            "equipment": url in equipment,
        }
        for url, mids in methods.items()
    }
