"""Image and snapshot boundaries, independent of the stage-three controls."""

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
