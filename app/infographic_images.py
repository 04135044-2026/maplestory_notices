"""Immutable copies for infographic backgrounds and reward illustrations."""

from hashlib import sha256
from io import BytesIO
from struct import error as StructError

import httpx
import sqlalchemy as sa
from PIL import Image, ImageOps
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.image_jobs import MAX_BYTES, fetch_image
from app.images import image_urls, official_image_url

UPLOAD_LIMIT = 10 * 1024 * 1024
MAX_PIXELS = 16_000_000


def validate_image(content, *, official=False):
    if len(content) > (MAX_BYTES if official else UPLOAD_LIMIT):
        raise ValueError("官方圖片超過大小限制" if official else "圖片超過 10 MB")
    formats = ["JPEG", "PNG", "WEBP"]
    if official:
        formats.append("GIF")
    try:
        with Image.open(BytesIO(content), formats=formats) as image:
            if official and max(image.size) <= 48:
                raise ValueError("這是小圖示，請選擇較大的官方圖片")
            if image.width * image.height > MAX_PIXELS or max(image.size) > 16384:
                raise ValueError("圖片尺寸過大，請縮小後再試")
            image.verify()
            mime = Image.MIME[image.format]
        with Image.open(BytesIO(content), formats=formats) as image:
            image.load()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ValueError("圖片尺寸過大，請縮小後再試") from None
    except (OSError, SyntaxError, StructError, OverflowError, IndexError):
        raise ValueError("圖片損壞或格式不符，請使用 PNG、JPEG 或 WebP") from None
    return mime


def store_image(connection, content, *, official=False):
    mime = validate_image(content, official=official)
    digest = sha256(content).hexdigest()
    connection.execute(
        insert(m.infographic_images)
        .values(digest=digest, content=content, mime=mime)
        .on_conflict_do_nothing()
    )
    return digest


def set_default(connection, content, layout=None):
    digest = store_image(connection, content)
    connection.execute(
        insert(m.infographic_defaults)
        .values(slot="top", digest=digest, layout=layout or {})
        .on_conflict_do_update(
            index_elements=["slot"], set_={"digest": digest, "layout": layout or {}}
        )
    )
    return digest


def default_image(connection):
    return connection.scalar(
        sa.select(m.infographic_defaults.c.digest).where(
            m.infographic_defaults.c.slot == "top"
        )
    )


def image_content(connection, digest):
    content = connection.scalar(
        sa.select(m.infographic_images.c.content).where(
            m.infographic_images.c.digest == digest
        )
    )
    if content is None:
        raise ValueError("找不到圖片，請重新選取")
    return content


def reward_png(content):
    with Image.open(BytesIO(content)) as image:
        buffer = BytesIO()
        icon = ImageOps.exif_transpose(image)
        icon.thumbnail((960, 200))
        icon.convert("RGBA").save(buffer, "PNG")
        return buffer.getvalue()


def official_urls(connection, activity_id):
    own = sa.select(m.activity_blocks.c.block_id).where(
        m.activity_blocks.c.activity_id == activity_id
    )
    structures = connection.scalars(
        sa.select(m.original_blocks.c.structure)
        .join(
            m.activities, m.activities.c.snapshot_id == m.original_blocks.c.snapshot_id
        )
        .where(m.activities.c.id == activity_id)
        .order_by(m.original_blocks.c.id.in_(own).desc(), m.original_blocks.c.id)
    )
    return list(
        dict.fromkeys(
            url
            for structure in structures
            for url in image_urls(structure)
            if official_image_url(url)
        )
    )


def store_official(connection, activity_id, url):
    if url not in official_urls(connection, activity_id):
        raise ValueError("請選擇這篇公告的官方圖片")
    try:
        content = fetch_image(url)
    except httpx.TimeoutException:
        raise ValueError("官方圖片下載逾時，請稍後再試或選擇其他圖片") from None
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise ValueError("官方圖片已移除，請選擇其他圖片") from None
        raise ValueError("官方圖片下載失敗，請選擇其他圖片") from None
    except httpx.HTTPError:
        raise ValueError("無法連線至官方網站，請選擇其他圖片") from None
    return store_image(connection, content, official=True)
