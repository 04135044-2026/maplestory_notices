"""Image and snapshot boundaries, independent of the stage-three controls."""

from datetime import UTC
from io import BytesIO
from unittest.mock import Mock

import httpx
import pytest
from PIL import Image

from app import infographic_images as images


def picture(fmt="PNG", color="green", size=(48, 56)):
    out = BytesIO()
    Image.new("RGB", size, color).save(out, fmt)
    return out.getvalue()


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_content_over_extension(fmt):
    assert images.validate_image(picture(fmt)) == "image/" + fmt.lower()


def test_fake_image_extension():
    with pytest.raises(ValueError, match="格式"):
        images.validate_image(b"<html>not an image</html>")


def test_upload_size():
    with pytest.raises(ValueError, match="10 MB"):
        images.validate_image(b"x" * (images.UPLOAD_LIMIT + 1))


def test_excessive_pixels():
    with pytest.raises(ValueError, match="尺寸"):
        images.validate_image(picture(size=(4001, 4000)))


def test_corrupt_file():
    with pytest.raises(ValueError, match="損壞"):
        images.validate_image(picture()[:40])


@pytest.mark.parametrize(
    ("failure", "reason"), [("timeout", "逾時"), ("404", "移除"), ("html", "格式")]
)
def test_official_failure_is_local(failure, reason, monkeypatch):
    url = "https://tw.hicdn.beanfun.com/a.jpg"
    other = "https://tw.hicdn.beanfun.com/b.jpg"
    choices = Mock(return_value=[url, other])
    monkeypatch.setattr(images, "official_urls", choices)

    def download(target):
        if target == other:
            return picture()
        if failure == "timeout":
            raise httpx.ReadTimeout("timeout")
        if failure == "404":
            httpx.Response(404, request=httpx.Request("GET", target)).raise_for_status()
        return b"<!doctype html>"

    monkeypatch.setattr(images, "fetch_image", download)
    connection = Mock()
    with pytest.raises(ValueError, match=reason):
        images.store_official(connection, "a", url)
    connection.execute.assert_not_called()
    assert (
        images.store_official(connection, "a", other)
        == images.sha256(picture()).hexdigest()
    )


def test_official_host_and_notice(monkeypatch):
    assert not images.official_image_url("https://example.com/image.jpg")
    monkeypatch.setattr(images, "official_urls", lambda *_: [])
    with pytest.raises(ValueError, match="公告"):
        images.store_official(None, "a", "https://tw.hicdn.beanfun.com/other.jpg")


def test_two_crops_zoom_and_tint_change_the_background():
    import base64

    from app.infographic_svg import prepare_background

    top = picture("JPEG", "red")
    bottom = picture("WEBP", "blue")
    settings = {"zoom": 2, "height": 240, "x": 0.3, "y": 0.7}
    result = prepare_background(
        top, 0, top=settings, bottom=(bottom, settings), wash="008000"
    )
    with Image.open(BytesIO(base64.b64decode(result))) as canvas:
        for y, index in [(20, 0), (800, 1), (1800, 2)]:
            pixel = canvas.getpixel((300, y))
            assert pixel[index] == max(pixel) and pixel[index] > 100


def test_missing_background_is_plain_theme():
    from test_infographic import synthetic_note

    from app.infographic import project_infographic
    from app.infographic_svg import render_infographic

    doc = render_infographic(project_infographic(synthetic_note(), {}))
    assert "data:image/jpeg;" not in doc.svg()
    assert not doc.issues()


def test_background_rounding_at_full_width():
    from app.infographic_svg import prepare_background

    # 1080 * (109 / 1080) is slightly larger than the source.
    assert prepare_background(picture(size=(109, 90)))


def test_default_crops_and_replacement():
    from app.infographic_documents import default_layout

    layout = default_layout("a" * 64)
    assert layout["top"] == dict(digest="a" * 64, height=595, x=1, y=0, zoom=1)
    assert layout["bottom"] == dict(digest="a" * 64, height=595, x=0.03, y=1, zoom=1.2)
    assert (layout["dim"], layout["blur"]) == (0.4, 1)


def test_full_image_wash():
    from test_infographic import synthetic_note

    from app.infographic import project_infographic
    from app.infographic_documents import Crop
    from app.infographic_svg import render_infographic

    data = project_infographic(synthetic_note(), {})
    svg = render_infographic(dict(data, dim=0.5), background="abc").svg()
    for position, alpha in [(0, 0.175), (27, 0.5), (78, 0.5), (100, 0.25)]:
        assert (
            f'offset="{position}%" stop-color="#06060c" stop-opacity="{alpha}"' in svg
        )
    assert Crop(digest="a" * 64).height == 1920


def test_fade_at_both_seams():
    import base64

    from app.infographic_svg import prepare_background

    red = picture("PNG", "red")
    result = prepare_background(
        red, 0, top={"height": 1000}, bottom=(red, {"height": 500})
    )
    with Image.open(BytesIO(base64.b64decode(result))) as image:
        for y in (800, 1520):
            assert 100 < image.getpixel((500, y))[0] < 170
        assert image.getpixel((500, 999))[0] < 5
        assert image.getpixel((500, 1420))[0] < 5


def test_hidden_rgb_is_invisible():
    import base64

    from app.infographic_svg import prepare_background

    buf = BytesIO()
    Image.new("RGBA", (30, 30), (255, 0, 0, 0)).save(buf, "PNG")
    with Image.open(
        BytesIO(base64.b64decode(prepare_background(buf.getvalue(), wash="008000")))
    ) as image:
        assert image.getpixel((500, 10))[0] < 5


def test_saved_sunday_uses_taipei_day():
    from datetime import datetime

    from test_infographic import synthetic_note

    from app.infographic import project_infographic

    days = [
        dict(date="2027-01-03", state="next", offers=["A"]),
        dict(date="2027-01-10", state="future", offers=["B"]),
    ]
    values = {"document": {"snapshot": {"days": days}, "settings": {}}}
    data = project_infographic(
        synthetic_note(), values, now=datetime(2027, 1, 3, 16, tzinfo=UTC)
    )
    assert [d["state"] for d in data["days"]] == ["past", "next"]
    assert days[0]["state"] == "next"


def test_official_icon_size_threshold():
    from app.infographic_images import validate_image

    with pytest.raises(ValueError):
        validate_image(picture(size=(48, 48)), official=True)
    assert validate_image(picture(size=(49, 15)), official=True)
    assert validate_image(picture(size=(48, 48)))


def test_configurable_layout_without_lower_strip():
    from app.infographic_documents import default_layout

    overrides = {
        "top": {"x": 0.3, "height": 1920},
        "bottom": None,
        "blur": 4,
        "dim": 0.3,
    }
    current = default_layout("d" * 64, overrides)
    assert "bottom" not in current
    assert current["top"]["x"] == 0.3 and current["top"]["height"] == 1920
    assert current["blur"] == 4 and current["dim"] == 0.3
