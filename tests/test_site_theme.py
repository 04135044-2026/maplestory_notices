"""Shared navigation works without scripts and preserves read-only boundaries."""

import re
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from starlette.requests import Request

from app.main import templates


@pytest.mark.parametrize("read_only", [False, True])
@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/calendar",
        "/watch",
        "/qa",
        "/terms",
        "/discover",
        "/rewards/classes",
        "/stats/models",
    ],
)
def test_shared_navigation(path, read_only):
    request = Request({"type": "http", "path": path, "headers": []})
    html = templates.env.get_template("base.html").render(
        request=request, read_only=read_only
    )
    soup = BeautifulSoup(html, "html.parser")
    assert soup.select_one("header .brand svg[aria-hidden=true]")
    for nav in soup.select("nav.site-nav"):
        links = {a["href"] for a in nav.select(":scope > a")}
        assert links == (
            {"/", "/calendar"} if read_only else {"/", "/calendar", "/watch", "/qa"}
        )
    menus = soup.select("details.admin-menu")
    assert len(menus) == (0 if read_only else 2)
    for menu in menus:
        assert menu.parent.name == "nav"
        assert menu.select_one("summary").get_text(strip=True) == "管理"
        assert {a["href"] for a in menu.select("a")} == {
            "/discover",
            "/terms",
            "/rewards/classes",
            "/stats/models",
        }
        assert not menu.select("[onclick], [tabindex='-1']")
    assert "非官方網站" in soup.footer.text
    assert "以官方公告為準" in soup.footer.text


def test_colors_are_centralized_and_text_has_contrast():
    base = Path("app/templates/base.html").read_text(encoding="utf-8")
    root = re.search(r":root\s*\{([^}]+)", base)[1]
    colors = dict(re.findall(r"(--[\w-]+):\s*(#[0-9a-fA-F]{6})", root))
    assert colors["--brand"] == "#96643a"
    assert colors["--deep"] == "#7c5130"
    assert colors["--wash"] == "#f9f4ec"
    assert colors["--line"] == "#e8dcc9"
    assert colors["--warning"] == "#f0c869"
    assert "background: var(--remind); color: var(--ink)" in base
    assert colors["--remind"] == colors["--warning"]
    assert "a { color: var(--deep);" in base
    for file in Path("app/templates").glob("*.html"):
        text = file.read_text(encoding="utf-8")
        if file.name == "base.html":
            text = text.replace(root, "")
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", text), file

    def luminance(color):
        channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [
            c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            for c in channels
        ]
        return sum(c * w for c, w in zip(linear, [0.2126, 0.7152, 0.0722], strict=True))

    partial = Path("app/static/partial.css").read_text(encoding="utf-8")
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgb\(", partial)
    for foreground, background in [
        ("--ink", "--wash"),
        ("--muted", "--surface"),
        ("--brand", "--surface"),
        ("--surface", "--brand"),
        ("--ink", "--warning"),
        ("--deep", "--soft"),
        ("--muted", "--soft"),
        ("--danger", "--danger-wash"),
        ("--ink", "--remind"),
    ]:
        a, b = sorted([luminance(colors[foreground]), luminance(colors[background])])
        assert (b + 0.05) / (a + 0.05) >= 4.5
