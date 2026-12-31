"""Preview current routine matches. Only --apply stores derived evidence."""

import argparse
import json

from app.config import Settings, postgres_url
from app.db import create_database
from app.routine_store import available, rebuild


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", choices=["maple_py", "maple_test"], default="maple_py"
    )
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    settings = Settings()
    if args.apply and args.database == "maple_py" and settings.maple_py_read_only:
        raise PermissionError("Read-only database")
    url = getattr(settings, args.database + "_database_url")
    db = create_database(postgres_url(url, args.database))
    try:
        with db.engine.begin() as connection:
            if not args.apply:
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            if not available(connection):
                raise ValueError("Upgrade to 0034 before matching routine times")
            report = rebuild(connection, apply=args.apply)
            for row in report:
                print(json.dumps(row, ensure_ascii=False))
            print(
                json.dumps(
                    {"apply": args.apply, "changes": sum(r["changed"] for r in report)}
                )
            )
    finally:
        db.close()


if __name__ == "__main__":
    main()
