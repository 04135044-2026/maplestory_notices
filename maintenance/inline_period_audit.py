"""Read-only issue 74 audit, including identity-only historical differences."""

import json
from pathlib import Path

from app import period_recalculate as recalc


def main():
    output = Path(".scratch/python-rewrite/74-production-audit.jsonl")
    if output.exists():
        raise ValueError("Use a new output filename")
    original = recalc.reconcile_periods
    identity = []

    def audit(before, rows, aid):
        old, new = original(before, rows, aid)
        for row in rows:
            scope = row["method_id"], row["reward_id"], row["kind"]
            if scope in old and row != old[scope] and new.get(scope) == old[scope]:
                identity.append(
                    {
                        "activity_id": aid,
                        "scope": scope,
                        "different_fields": [k for k in row if row[k] != old[scope][k]],
                    }
                )
        return old, new

    recalc.reconcile_periods = audit
    recalc.main(["--output", str(output)])
    output.with_suffix(".identity.json").write_text(
        json.dumps(identity, ensure_ascii=False, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
