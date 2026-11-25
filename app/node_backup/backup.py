import base64
import binascii
import hashlib
import json
import re
from pathlib import Path

RECORDS = {
    "activity-catalog.json",
    "activity-methods.json",
    "activity-source.json",
    "calendar-exports.json",
    "discovery.json",
    "notice-analysis.json",
    "jobs.json",
    "manual-edits.json",
    "manual-split.json",
    "model-preferences.json",
    "official-images.json",
    "pending-codex-batch.json",
    "schedule.json",
    "source-corrections.json",
    "source-update.json",
    "status.json",
    "summary.json",
    "watches.json",
}
FILE = re.compile(
    r"(?:19129-[a-zA-Z0-9-]+|(?:discovered|official)-[a-f0-9]{64})\.html|image-[a-f0-9]{64}|manual-split-[a-f0-9]{20}\.json"
)


class Backup:
    def __init__(self, raw: bytes):
        if len(raw) > 128 * 1024 * 1024:
            raise ValueError("Backup exceeds 128 MiB")
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError):
            raise ValueError("Backup must be valid UTF-8 JSON") from None
        if (
            not isinstance(data, dict)
            or data.get("format") != "maplestory-notices-backup"
        ):
            raise ValueError("Unsupported backup format")
        if type(data.get("version")) is not int or data["version"] != 1:
            raise ValueError("Unsupported backup version; expected 1")
        if not isinstance(data.get("files"), list):
            raise ValueError("Backup files must be an array")
        self.sha256 = hashlib.sha256(raw).hexdigest()
        self.created_at = data.get("createdAt")
        self.files, self._json = {}, {}
        seen = set()
        for item in data["files"]:
            name = item.get("name") if isinstance(item, dict) else None
            if (
                not isinstance(name, str)
                or name not in RECORDS
                and not FILE.fullmatch(name)
            ):
                raise ValueError("Backup contains an unsupported file name")
            if name.lower() in seen:
                raise ValueError("Backup contains duplicate file names")
            seen.add(name.lower())
            try:
                content = base64.b64decode(item["data"], validate=True)
            except (ValueError, KeyError, TypeError, binascii.Error):
                raise ValueError(f"Invalid base64 data: {name}") from None
            sha = hashlib.sha256(content).hexdigest()
            if base64.b64encode(content).decode() != item["data"]:
                raise ValueError(f"Noncanonical base64 data: {name}")
            if (
                sha != item.get("sha256")
                or name.startswith("image-")
                and name != "image-" + sha
            ):
                raise ValueError(f"File checksum mismatch: {name}")
            self.files[name] = content
            if name.endswith(".json"):
                try:
                    self._json[name] = json.loads(content)
                except (ValueError, UnicodeError):
                    raise ValueError(f"Invalid saved JSON: {name}") from None
                value = self._json[name]
                if name not in {
                    "status.json",
                    "pending-codex-batch.json",
                } and not isinstance(value, dict):
                    raise ValueError(f"Saved JSON must be an object: {name}")
        for record in self._json.get("watches.json", {}).values():
            if not isinstance(record, dict) or not all(
                isinstance(record.get(key), str) for key in ("label", "version")
            ):
                raise ValueError("Invalid watches.json record")
        for record in self._json.get("manual-edits.json", {}).values():
            if not isinstance(record, dict) or not isinstance(
                record.get("fields"), dict
            ):
                raise ValueError("Invalid manual-edits.json fields")
            for edit in record["fields"].values():
                if not isinstance(edit, dict) or not isinstance(edit.get("text"), str):
                    raise ValueError("Invalid manual-edits.json text")
                baseline = edit.get("baseline", {})
                if not isinstance(baseline, dict):
                    raise ValueError("Invalid manual-edits.json baseline")
                if "version" in baseline and not isinstance(baseline["version"], str):
                    raise ValueError("Invalid manual-edits.json baseline version")
                for key in ("facts", "sources"):
                    if key in baseline and (
                        not isinstance(baseline[key], list)
                        or not all(isinstance(text, str) for text in baseline[key])
                    ):
                        raise ValueError("Invalid manual-edits.json baseline text")
        self._check_references(self._json)

    def _check_references(self, value):
        if isinstance(value, dict):
            if value.get("snapshot") is not None and (
                not isinstance(value["snapshot"], str)
                or value["snapshot"] not in self.files
            ):
                raise ValueError("Backup is missing a referenced snapshot")
            for nested in value.values():
                self._check_references(nested)
        elif isinstance(value, list):
            for nested in value:
                self._check_references(nested)

    @classmethod
    def read(cls, path: Path):
        return cls(path.read_bytes())

    def json(self, name, default=None):
        return json.loads(json.dumps(self._json.get(name, default), ensure_ascii=False))

    def text(self, name):
        return self.files[name].decode("utf-8")
