"""Acceptance commands restricted to an existing private maple_test schema."""

import argparse
import json
import re

import sqlalchemy as sa

from app.config import Settings, postgres_url
from app.db import create_database
from app.image_jobs import ImageWorker, images, jobs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", required=True)
    parser.add_argument(
        "--enable", action="store_true", help="Explicitly enable subscription calls"
    )
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ["classify", "read"]:
        command = sub.add_parser(name)
        command.add_argument(
            "manifest", help="JSON array of official URLs; choose 10 first"
        )
        command.add_argument("--limit", type=int, default=10)
    for name in ["run", "resume", "stop"]:
        sub.add_parser(name).add_argument("job")
    sub.add_parser("status")
    sub.add_parser("recover")
    select = sub.add_parser("select")
    select.add_argument("sha")
    select.add_argument("value", choices=["yes", "no"])
    args = parser.parse_args()
    if not re.fullmatch(r"py_test_[a-f0-9]{32}", args.schema):
        parser.error("Use an existing private py_test_<32 hex> schema")
    settings = Settings(maple_py_database_url=None)
    database = create_database(
        postgres_url(settings.maple_test_database_url, "maple_test")
    )
    engine = database.engine.execution_options(schema_translate_map={None: args.schema})
    worker = ImageWorker(
        engine, enabled=args.enable, read_only=settings.maple_py_read_only
    )
    try:
        with engine.connect() as c:
            if c.scalar(sa.text("SELECT current_database()")) != "maple_test":
                raise ValueError("Test database required")
        if args.action in {"classify", "read"}:
            urls = json.loads(open(args.manifest, encoding="utf8").read())
            if not isinstance(urls, list) or args.limit < 1:
                parser.error("Manifest must be an array; limit must be positive")
            print(worker.create(urls[: args.limit], args.action))
        elif args.action == "status":
            with engine.connect() as c:
                print(
                    json.dumps(
                        {
                            "jobs": [
                                dict(r) for r in c.execute(sa.select(jobs)).mappings()
                            ],
                            "drafts": [
                                dict(r) for r in c.execute(sa.select(images)).mappings()
                            ],
                        },
                        ensure_ascii=False,
                        default=str,
                    )
                )
        elif args.action == "select":
            worker.select(args.sha, args.value == "yes")
        elif args.action == "recover":
            worker.recover()
        else:
            getattr(worker, args.action)(args.job)
    finally:
        database.close()


if __name__ == "__main__":
    main()
