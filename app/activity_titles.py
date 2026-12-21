"""Display activity names without changing saved titles or identity."""

import re

_DATE = r"(?:\d{4}/)?\d{1,2}/\d{1,2}(?:\s+\d{1,2}:\d{2})?"
INLINE_PERIOD = re.compile(
    rf"^\s*(【[^】\n]+】)\s*活動(?:日期|時間|期間)[：:]\s*"
    rf"{_DATE}\s*[~～至－–-]\s*{_DATE}\s*$"
)


def activity_title(value):
    """Only remove a complete, explicitly labelled inline date range."""
    match = INLINE_PERIOD.fullmatch(value) if isinstance(value, str) else None
    return match[1] if match else value
