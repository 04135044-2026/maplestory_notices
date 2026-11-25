"""Management HTML remains usable before JavaScript enhancement."""

from bs4 import BeautifulSoup

from app.corrections import ACTIONS, FIELDS, ORIGINS
from app.main import templates


def test_no_script_forms_prefill_multiple_facts_and_render_original_images():
    fields = [
        {
            "key": key,
            "label": label,
            "current": {
                "facts": ["First line", "Second line"] if key == "steps" else []
            },
            "latest": None,
            "changed": False,
            "history": [],
        }
        for key, label in FIELDS.items()
    ]
    html = templates.env.get_template("manage.html").render(
        note={
            "id": "activity",
            "title": "Activity",
            "management": {
                "methods": [
                    {
                        "id": "method",
                        "title": "Method",
                        "fields": fields,
                        "sources": [
                            {
                                "structure": {"rows": [["Official table"]]},
                                "images": [{"src": "/images/abc", "caption": "Image"}],
                            }
                        ],
                    }
                ],
                "orphans": [],
            },
        },
        actions=ACTIONS,
        origins=ORIGINS,
        open_method="method",
        read_only=False,
    )
    page = BeautifulSoup(html, "html.parser")
    assert page.select_one("#method").has_attr("open")
    summary = page.select_one("#method > summary").get_text()
    assert "個人修正" not in summary and "待確認" not in summary
    assert (
        page.select_one('[data-field="steps"] textarea').get_text()
        == "First line\nSecond line"
    )
    assert "（沒有自動摘要）" in page.select_one('[data-field="limits"]').get_text()
    assert len(page.select(".correction-editor")) == 7
    assert not page.select(".correction-editor[hidden], .correction-history")
    assert (
        page.select_one(".manage-originals table").get_text(strip=True)
        == "Official table"
    )
    image = page.select_one(".manage-originals img")
    assert image["src"] == "/images/abc" and not image.has_attr("data-src")
