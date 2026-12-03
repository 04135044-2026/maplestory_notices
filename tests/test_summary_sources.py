"""Current summary evidence accepts direct and upgraded v2 without cross joins."""

import warnings
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app import models as m
from app.config import ROOT
from app.discovery import prepare_notice
from app.node_backup.html import fingerprint
from app.notice_rules import pin_rules, record_upgrade
from app.periods import FIXED_NOW
from app.row_writer import write_rows
from app.summary_sources import load_contexts


@pytest.mark.database
def test_mixed_rule_versions_load_only_direct_and_upgraded_v2(test_database):
    html = (
        '<div class="content"><h1>Synthetic</h1><div><h3>活動時間：</h3>'
        "<p>2026/01/01 ~ 2026/12/31</p></div><div><h3>Synthetic</h3>"
        "<h2>Method</h2><p>活動日期：2026/01/01 ~ 2026/12/31</p>"
        "<p>每個帳號每週可領取測試幣十枚</p></div></div>"
    )
    with test_database.engine.connect() as conn:
        transaction = conn.begin()
        try:
            schema = "py_test_" + uuid4().hex
            conn.execute(sa.schema.CreateSchema(schema))
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes.update(connection=conn, version_table_schema=schema)
            command.upgrade(config, "head")
            ids = {}
            for index, version in enumerate(["node", "v1", "v2", "upgraded"]):
                url = (
                    f"https://maplestory-event.beanfun.com/Event/E9999000{index}/Index"
                )
                nid = fingerprint(url)[:24]
                ids[version] = nid
                conn.execute(
                    m.notices.insert().values(
                        id=nid, url=url, title="Synthetic", kind="version"
                    )
                )
                pin_rules(conn, [nid], "v1" if version == "upgraded" else version)
                rows, _ = prepare_notice(
                    url,
                    {"title": "Synthetic", "html": html},
                    FIXED_NOW,
                    rule_version="v2",
                )
                write_rows(conn, rows)
                if version == "upgraded":
                    record_upgrade(conn, nid, FIXED_NOW)
            with warnings.catch_warnings():
                warnings.simplefilter("error", sa.exc.SAWarning)
                contexts = load_contexts(conn, [ids["v2"], ids["upgraded"]])
                assert {c["notice_id"] for c in contexts} == {
                    ids["v2"],
                    ids["upgraded"],
                }
                assert len(contexts) == len({c["method_id"] for c in contexts})
                assert all(c["blocks"] and c["rule_version"] == "v2" for c in contexts)
                for rejected in (
                    [ids["node"]],
                    [ids["v1"]],
                    [ids["node"], ids["v2"]],
                    ["missing"],
                ):
                    with pytest.raises(ValueError, match="must exist and use v2"):
                        load_contexts(conn, rejected)
        finally:
            transaction.rollback()
