"""Private progress API, true worker transitions and migration backfill."""

from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from alembic import command
from bs4 import BeautifulSoup
from test_player_qa import answer
from test_site_qa import post
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db

from app import models as m


def test_status_api_queue_order_minimal_payload_and_noscript(web):
    first = post(web).headers["location"]
    web.tick[0] += timedelta(seconds=1)
    second = post(web).headers["location"]
    assert web.client.get(first + "/status").json() == {
        "status": "pending",
        "step": "queued",
        "queue_position": 0,
    }
    assert web.client.get(second + "/status").json()["queue_position"] == 1
    soup = BeautifulSoup(web.client.get(second).text, "html.parser")
    assert soup.select_one("meta[http-equiv=refresh]").parent.name == "noscript"
    assert soup.select_one("meta[http-equiv=refresh]")["content"] == "2"
    assert soup.select_one("[aria-live=polite]")
    assert soup.select_one('script[src="/qa/progress.js"]')
    assert "前面還有 1 題" in soup.get_text()
    assert web.client.get("/qa/missing/status").status_code == 404
    assert (
        web.client.post(first + "/status", data={"action": "poll"}).status_code == 405
    )
    assert (
        web.client.get("/qa/progress.js")
        .headers["content-type"]
        .startswith("text/javascript")
    )
    web.app.state.read_only = True
    for path in [first + "/status", "/qa/missing/status", "/qa/progress.js"]:
        assert web.client.get(path).status_code == 404
    web.app.state.read_only = False


def test_real_search_then_thinking_and_done_not_in_model_transaction(web):
    url = post(web).headers["location"]
    qid = url.rsplit("/", 1)[-1]
    seen = []
    original_loader = web.worker.embedding_loader

    def load(revision):
        seen.append(
            web.conn.scalar(
                sa.select(m.qa_questions.c.step).where(m.qa_questions.c.id == qid)
            )
        )
        return original_loader(revision)

    web.worker.embedding_loader = load
    original_factory = web.worker.generator_factory

    def factory(source, observer):
        generator = original_factory(source, observer)
        original_generate = generator.generate

        def generate(messages, **kwargs):
            seen.append(
                web.conn.scalar(
                    sa.select(m.qa_questions.c.step).where(m.qa_questions.c.id == qid)
                )
            )
            return original_generate(messages, **kwargs)

        generator.generate = generate
        return generator

    web.worker.generator_factory = factory
    web.model.outputs.append(answer([web.block]))
    assert web.worker.run_once()
    assert seen == ["searching", "thinking"]
    assert web.client.get(url + "/status").json() == {
        "status": "done",
        "step": "done",
        "queue_position": 0,
    }
    page = web.client.get(url).text
    assert "qa/progress.js" not in page and 'http-equiv="refresh"' not in page


def test_step_backfill_preserves_old_statuses_and_scopes(summary_db):
    conn, _, config, _ = summary_db
    command.downgrade(config, "0019_site_player_qa")
    for status in ["pending", "running", "done", "failed"]:
        # Schema translation is provided by the test's connection.
        conn.execute(
            m.qa_questions.insert().values(
                id=status,
                question="old",
                status=status,
                asked_at=datetime.now(UTC),
                now=datetime.now(UTC),
                key_source="網站",
            )
        )
    command.upgrade(config, "head")
    assert dict(
        conn.execute(sa.select(m.qa_questions.c.status, m.qa_questions.c.step)).all()
    ) == {
        "pending": "queued",
        "running": "searching",
        "done": "done",
        "failed": "failed",
    }
    assert all(conn.scalars(sa.select(m.qa_questions.c.include_all)))
