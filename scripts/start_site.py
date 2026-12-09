"""Use .venv Python (pythonw for Task Scheduler); keep the website foreground."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.site_start import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
