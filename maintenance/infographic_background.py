"""Replace the default for future infographics after the image has been approved."""

import argparse
import base64
import json
from pathlib import Path

from app.config import Settings, postgres_url
from app.db import create_database
from app.infographic_documents import default_layout
from app.infographic_images import default_image, image_content, set_default


def read_background(path):
    if path.suffix.lower() == ".json":
        return base64.b64decode(
            json.loads(path.read_text("utf-8-sig"))["over"]["s"], validate=True
        )
    return path.read_bytes()


def replace(connection, path, layout=None):
    content = read_background(path)
    default_layout("0" * 64, layout)
    digest = set_default(connection, content, layout)
    if (
        default_image(connection) != digest
        or image_content(connection, digest) != content
    ):
        raise ValueError("預設背景驗證失敗")
    return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument(
        "--layout", type=json.loads, help="JSON with top, bottom, dim and blur"
    )
    args = parser.parse_args()
    settings = Settings()
    if settings.maple_py_read_only or not settings.maple_py_database_url:
        parser.error("請設定可寫入的活動資料庫")
    database = create_database(postgres_url(settings.maple_py_database_url, "maple_py"))
    try:
        with database.engine.begin() as connection:
            digest = replace(connection, args.path, args.layout)
        print("已驗證預設背景", digest)
    finally:
        database.close()


if __name__ == "__main__":
    main()
