"""Server-rendered calendar fragments remain the source for local navigation."""

import json
import os
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from test_calendar_page import web as web


@pytest.mark.parametrize(
    "query", ["", "&watched=1", "&notice=n0", "&expanded=2030-06-03"]
)
def test_preloaded_days_match_direct_pages_and_normal_navigation(web, query):
    client, _, _ = web
    soup = BeautifulSoup(
        client.get("/calendar?month=2030-06" + query).text, "html.parser"
    )
    preload = soup.select_one("template[data-calendar-days]")
    assert len(preload.select("[data-calendar-panel]")) == 31
    assert (
        soup.select_one("aside > [data-calendar-panel]")["data-calendar-panel"]
        == "2030-06-02"
    )
    for day in ("2030-06-01", "2030-06-09", "2030-06-16", "2030-06-30"):
        page = BeautifulSoup(
            client.get(f"/calendar?month=2030-06&day={day}{query}").text, "html.parser"
        )
        assert str(preload.select_one(f'[data-calendar-panel="{day}"]')) == str(
            page.select_one("aside > [data-calendar-panel]")
        )
    for link in soup.select(
        ".calendar-date, .calendar-count, .calendar-sunday, "
        ".calendar-bar, .calendar-more, [rel=next], [rel=prev]"
    ):
        assert link["href"].startswith("/calendar?")
        direct = client.get(link["href"])
        assert direct.status_code == 200
    form = soup.select_one("form.calendar-filters")
    assert form["method"] == "get" and form["action"] == "/calendar"


def test_partial_requests_render_identical_full_pages_and_read_only(web):
    client, _, app = web
    for read_only in (False, True):
        app.state.read_only = read_only
        for query in (
            "month=2030-06",
            "month=2030-06&day=2030-06-09&notice=n0",
            "month=2030-07",
            "month=2030-06&watched=1&expanded=2030-06-03",
        ):
            url = "/calendar?" + query
            assert (
                client.get(url).text
                == client.get(url, headers={"Sec-Fetch-Dest": "empty"}).text
            )
        soup = BeautifulSoup(client.get("/calendar?month=2030-06").text, "html.parser")
        assert bool(soup.select_one('nav a[href="/watch"]')) is not read_only
        assert soup.select_one('script[defer][src="/partial.js"]')
        assert soup.select_one('form[data-partial="#calendar-content"]')
    for asset in (
        "/partial.js",
        "/partial.css",
        *[
            f"/loading/{name}.svg"
            for name in ("calendar", "filter", "chest", "chat", "chat-search", "notice")
        ],
    ):
        assert client.get(asset).status_code == 200
    assert client.get("/loading/missing.svg").status_code == 404
    assert client.get("/partial.txt").status_code == 404


def test_export_isolated_calendar_browser_pages(web):
    """Optional export: PARTIAL_PREVIEW_DIR=<new dir> uv run pytest ... ."""
    output = os.environ.get("PARTIAL_PREVIEW_DIR")
    if not output:
        pytest.skip("Set PARTIAL_PREVIEW_DIR to export isolated browser fixtures")
    out = Path(output)
    out.mkdir(parents=True, exist_ok=False)
    client, _, _ = web
    queries = [
        "",
        "month=2030-06",
        "month=2030-06&day=2030-06-09",
        "month=2030-06&day=2030-06-16",
        "month=2030-07",
        "month=2030-08",
        "month=2030-06&day=2030-06-09&expanded=2030-06-03",
        "month=2030-06&day=2030-06-09&watched=1",
        "month=2030-06&day=2030-06-09&notice=n0",
        "month=2030-06&day=2030-06-02&notice=n0",
    ]
    pages = []
    for i, query in enumerate(queries):
        url = "/calendar?" + query
        response = client.get(url)
        assert response.status_code == 200
        filename = f"calendar-{i}.html"
        (out / filename).write_text(response.text, encoding="utf-8")
        pages.append({"url": url, "file": filename})
    (out / "preview-manifest.json").write_text(json.dumps(pages), encoding="utf-8")
