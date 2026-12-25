"""Synthetic-only scale seed and libpq result payload measurement."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from random import Random
from time import perf_counter

import sqlalchemy as sa

from app import models as m
from app.watch import watch_key

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)


@dataclass
class RequestMeasurement:
    queries: list = field(default_factory=list)
    seconds: float = 0

    @property
    def rows(self):
        return sum(q["rows"] for q in self.queries)

    @property
    def bytes_without_html(self):
        return sum(q["bytes"] for q in self.queries if not q["includes_html"])

    @property
    def bytes(self):
        return sum(q["bytes"] for q in self.queries)


def result_size(result):
    """Count raw libpq field payloads, before Python/SQLAlchemy conversion."""
    return result.ntuples, sum(
        len(value)
        for row in range(result.ntuples)
        for col in range(result.nfields)
        if (value := result.get_value(row, col)) is not None
    )


@contextmanager
def measure_request(connection):
    measurement = RequestMeasurement()

    def capture(conn, cursor, statement, parameters, context, executemany):
        # These pages use buffered synchronous psycopg cursors. Fail explicitly
        # rather than silently undercount if a future route starts streaming.
        if getattr(cursor, "name", None):
            raise AssertionError("Server-side cursors need a streaming meter")
        result = cursor.pgresult
        rows, size = result_size(result) if result is not None else (0, 0)
        measurement.queries.append(
            dict(
                sql=statement,
                rows=rows,
                bytes=size,
                includes_html=any(
                    result.fname(c) in (b"html", b"notice_html")
                    and result.ftable(c) != 0
                    for c in range(result.nfields)
                )
                if result
                else False,
            )
        )

    sa.event.listen(connection, "after_cursor_execute", capture)
    start = perf_counter()
    try:
        yield measurement
    finally:
        measurement.seconds = perf_counter() - start
        sa.event.remove(connection, "after_cursor_execute", capture)


def seed_scale(connection):
    """No backups, production connections, wall clock, or model calls."""
    assert connection.engine.url.database == "maple_test"
    schema = connection.get_execution_options()["schema_translate_map"][None]
    assert schema.startswith("py_test_")
    rng = Random(80)
    rows = {
        name: []
        for name in (
            "notices",
            "source_snapshots",
            "activities",
            "activity_versions",
            "original_blocks",
            "activity_blocks",
            "methods",
            "method_versions",
            "method_blocks",
            "rewards",
            "periods",
        )
    }
    rows["cash_slot_names"] = []
    rows["notice_rule_versions"] = [dict(notice_id="n0", rule_version="v2")]
    # Shared snapshots have a long-tailed size distribution; bytea is returned
    # in PostgreSQL's hex format, so its measured wire payload is twice this.
    sizes = [30877] * 102
    for i in range(33):
        sizes[i] = 110000 + (i % 8) * 48000
    sizes[0] = 554469
    sizes[-1] += 9000000 - sum(sizes)
    assignments = [0] * 11 + [1 + i % 32 for i in range(103)]
    factor = 24700000 / sum(sizes[i] for i in assignments)
    for i in range(33):
        sizes[i] = int(sizes[i] * factor)
    delta = sizes[0] - 238000
    sizes[0] = 238000
    sizes[1] += delta * assignments.count(0) // assignments.count(1)
    sizes[40] = 554469
    # Keep the overall snapshot total near 9 MB as well.
    sizes[101] += 9000000 - sum(sizes)
    for i in range(151):
        rows["notices"].append(
            dict(
                id=f"n{i}",
                url=f"https://example.invalid/{i}",
                title=f"公告 {i}",
                kind="event",
            )
        )
    for i, size in enumerate(sizes):
        rows["source_snapshots"].append(
            dict(
                id=f"s{i}",
                notice_id=f"n{i}",
                filename=f"{i}.html",
                sha256="0" * 64,
                html=b"<p>" + b"x" * (size - 7) + b"</p>",
            )
        )
    lengths = [20] * 19943
    lengths[0] = 7278
    for i in range(1, 997):
        lengths[i] = 59
    lengths[102] += 3000
    remaining = 590688 - sum(lengths)
    for i in range(997, 9997):
        extra = min(remaining, rng.randint(15, 24))
        lengths[i] += extra
        remaining -= extra
    lengths[-1] += remaining
    blocks = [[] for _ in range(102)]
    for j, length in enumerate(lengths):
        sid = j % 102
        source = f"b{j}"
        text = ("每週活動日期 2026/12/01 至 2026/12/31 楓幣獎勵 共用條款 " * 200)[
            :length
        ]
        rows["original_blocks"].append(
            dict(
                id=source,
                snapshot_id=f"s{sid}",
                source_id=source,
                kind="paragraph",
                text=text,
                structure=dict(
                    id=source,
                    text=text,
                    tag="p",
                    attributes={"synthetic": "x" * 100},
                    children=[],
                ),
            )
        )
        blocks[sid].append(source)
    mids = [[] for _ in range(114)]
    for j in range(293):
        mids[j % 110].append(f"m{j}")
    for i in range(114):
        sid = assignments[i]
        rows["activities"].append(
            dict(
                id=f"a{i}",
                notice_id=f"n{sid}",
                snapshot_id=f"s{sid}",
                title=("星期天楓之谷" if i == 0 else f"楓幣活動 {i}"),
                catalog_order=i,
                needs_reanalysis=False,
                source_fingerprint="0" * 64,
                result_fingerprint="0" * 64,
            )
        )
    for j in range(160):
        i = j if j < 114 else j - 114
        sid = assignments[i]
        vid = f"v{i}" if j < 114 else f"old{i}"
        sources = blocks[sid][1 : 1 + (20 + (j < 36) if j < 114 else 55)]
        rows["activity_versions"].append(
            dict(
                id=vid,
                activity_id=f"a{i}",
                snapshot_id=f"s{sid}",
                payload=dict(
                    title=("星期天楓之谷" if i == 0 else f"楓幣活動 {i}"),
                    page_title=("星期天楓之谷" if i == 0 else f"楓幣活動 {i}"),
                    template="manual",
                    method_ids=mids[i],
                    source_ids=sources,
                ),
                source_fingerprint=("0" if j < 114 else "1") * 64,
                result_fingerprint=("0" if j < 114 else "1") * 64,
            )
        )
        for source in sources:
            rows["activity_blocks"].append(
                dict(
                    activity_id=f"a{i}",
                    activity_version_id=vid,
                    snapshot_id=f"s{sid}",
                    source_id=source,
                    block_id=source,
                )
            )
    method_pairs = [(j, f"v{j % 110}") for j in range(293)]
    method_pairs += [(j, f"old{j % 110}") for j in range(293) if j % 110 < 46][:94]
    for j in range(293):
        rows["methods"].append(
            dict(id=f"m{j}", activity_id=f"a{j % 110}", title="每日任務")
        )
    for k, (j, vid) in enumerate(method_pairs):
        i = j % 110
        sid = assignments[i]
        version = next(v for v in rows["activity_versions"] if v["id"] == vid)
        rows["method_versions"].append(
            dict(
                method_id=f"m{j}",
                activity_version_id=vid,
                activity_id=f"a{i}",
                snapshot_id=f"s{sid}",
            )
        )
        for source in version["payload"]["source_ids"][
            : (6 + (k < 182) if k < 293 else 45 + (k < 327))
        ]:
            rows["method_blocks"].append(
                dict(
                    method_id=f"m{j}",
                    activity_version_id=vid,
                    activity_id=f"a{i}",
                    snapshot_id=f"s{sid}",
                    source_id=source,
                    role="own",
                )
            )
    for j in range(1654):
        mid = j % 293
        i = mid % 110
        source = blocks[assignments[i]][1]
        rows["rewards"].append(
            dict(
                id=f"r{j}",
                activity_version_id=f"v{i}",
                method_id=f"m{mid}",
                activity_id=f"a{i}",
                snapshot_id=f"s{assignments[i]}",
                source_id=source,
                name=f"楓幣獎勵 {j}",
                quantity="10",
            )
        )
    scopes = [(i, None) for i in range(114)] + [(j % 110, f"m{j}") for j in range(293)]
    for j in range(5249):
        current = j < 1592
        if current:
            i, mid = scopes[j % 407]
            kind = ["participation", "claim", "opening", "effect"][j // 407]
        else:
            i, mid = (j - 1592) % 46, None
            kind = "participation"
        source = blocks[assignments[i]][1]
        end = "2026-12-31" if i < 110 else "2025-12-31"
        rows["periods"].append(
            dict(
                id=f"p{j}",
                activity_version_id=f"v{i}" if current else f"old{i}",
                activity_id=f"a{i}",
                method_id=mid,
                snapshot_id=f"s{assignments[i]}",
                source_id=source,
                source_present=True,
                kind=kind,
                start_date=date(2025, 1, 1),
                end_date=date.fromisoformat(end),
                data={
                    "start": {"date": "2025-01-01"},
                    "end": {"date": end},
                    "source_id": source,
                },
                search_context={"source_text": "活動日期 2025/01/01 至 " + end},
            )
        )
    for j in range(26604):
        rows["cash_slot_names"].append(
            dict(
                normalized_name=f"合成現金道具名稱第{j:05d}號",
                item_id=str(1000000 + j),
                slot="帽子",
                batch="synthetic-scale-80",
                imported_at=NOW,
            )
        )
    for row in rows["activity_versions"]:
        row["note_context"] = dict(
            eligibility=None,
            shared_eligibility=None,
            makeup=[],
            period_sources={},
            source_order=row["payload"]["source_ids"],
            fact_order=[],
            agent_run_id=None,
        )
        row["image_context"] = dict(
            images=[],
            announcement=False,
            snapshot=None,
            shop_images=[],
            method_images={mid: [] for mid in row["payload"]["method_ids"]},
        )
        row["note_context"]["period_sources"] = {
            scope: {
                kind: row["payload"]["source_ids"][0]
                for kind in ["participation", "claim", "opening", "effect"]
            }
            for scope in ["activity", *row["payload"]["method_ids"]]
        }
        row["watch_context"] = [
            dict(
                id=row["activity_id"],
                kind="activity",
                label=row["payload"]["title"],
                version="0" * 64,
                url="/activities/" + row["activity_id"],
            )
        ]
        for reward in rows["rewards"]:
            if reward["activity_id"] == row["activity_id"]:
                row["watch_context"].append(
                    dict(
                        id=watch_key(
                            row["activity_id"],
                            reward["method_id"],
                            reward["name"],
                            None,
                        ),
                        kind="reward",
                        label=reward["name"],
                        version="0" * 64,
                        url="/activities/"
                        + row["activity_id"]
                        + "#"
                        + reward["method_id"],
                    )
                )
    for j, row in enumerate(rows["rewards"]):
        row["search_context"] = dict(order=j, type="獎勵", possible=False)
    block_text = {b["id"]: b["text"] for b in rows["original_blocks"]}
    activity_characters = {
        v["activity_id"]: sum(
            len(block_text[source]) for source in v["payload"]["source_ids"]
        )
        for v in rows["activity_versions"][:114]
    }
    for name, records in rows.items():
        for offset in range(0, len(records), 500):
            connection.execute(
                m.metadata.tables[name].insert().values(records[offset : offset + 500])
            )
    return dict(
        characters=sum(lengths),
        average=sum(lengths) / 114,
        longest=max(activity_characters, key=activity_characters.get),
        activity_characters=activity_characters,
        html_activity_bytes=sum(sizes[i] for i in assignments),
        counts={k: len(v) for k, v in rows.items()},
    )
