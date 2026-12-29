"""Explicit image commands; imports and schedulers never start these jobs."""

import hashlib
import io
import json
import re
import threading
import unicodedata
import warnings
from contextlib import contextmanager
from uuid import uuid4

import httpx
import sqlalchemy as sa
from PIL import Image
from sqlalchemy.dialects.postgresql import insert

from app import image_rules
from app.image_cli import CliFailure, recognize
from app.image_names import context as name_context
from app.image_review import urls
from app.image_schema import tables
from app.images import official_image_url

images, jobs = tables(sa.MetaData())
MAX_BYTES = 12 * 1024 * 1024


def fetch_image(url):
    if not official_image_url(url):
        raise ValueError("非官方圖片")
    with httpx.stream("GET", url, timeout=30, follow_redirects=False) as response:
        response.raise_for_status()
        chunks, size = [], 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > MAX_BYTES:
                raise ValueError("圖片太大")
            chunks.append(chunk)
        return b"".join(chunks)


def inspect_image(content):
    if len(content) > MAX_BYTES:
        raise ValueError("圖片太大")
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(content)) as image:
            mime = Image.MIME.get(image.format)
            if mime not in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
                raise ValueError("不支援的圖片格式")
            if getattr(image, "n_frames", 1) > 1:
                return mime, "動畫圖片，暫不支援"
            if max(image.size) <= 48:
                return mime, "小圖示，略過"
            image.verify()
    return mime, ""


def comparable(value, field="", title=None):
    if not isinstance(value, str):
        return value
    value = unicodedata.normalize("NFKC", value)
    if field == "limit":
        value = re.sub(r"^[MW]?\s*剩餘數量\s*[:：]\s*", "", value)
    if field == "section":
        if value == "可獲得道具":
            return None
        if title and value.startswith(title):
            value = value[len(title) :].lstrip("－- ")
        elif "商店" in value:
            value = re.split(r"[－-]", value)[-1]
    if field == "title":
        value = value.replace("/", "")
    return re.sub(r"[\s|、,?×◆]", "", value)


def same_text(left, right):
    """Ignore relocation of complete lines and line wrapping, not spelling."""
    a, b = [comparable(left)], [comparable(right)]
    lines = sorted(
        {comparable(line) for text in (left, right) for line in text.splitlines()}
        - {""},
        key=len,
        reverse=True,
    )
    # Extract shared complete lines before comparing the remaining text. Counts
    # matter: a repeated reward or a missing digit must remain visible.
    for line in lines:
        if len(line) < 4:
            continue
        count = min(a[0].count(line), b[0].count(line))
        if count:
            a[0] = a[0].replace(line, "", count)
            b[0] = b[0].replace(line, "", count)
    return a == b


def differences(left, right, path=""):
    if isinstance(left, dict) and isinstance(right, dict):
        result = []
        for key in sorted(left.keys() | right.keys()):
            if key == "text" and same_text(left.get(key, ""), right.get(key, "")):
                continue
            if key == "unreadable":
                if bool(left.get(key)) != bool(right.get(key)):
                    result.append(f"{path}/{key}")
                continue
            # Compare table cells once, while retaining extra prose differences.
            if (
                key == "text"
                and left.get("kind") == right.get("kind") == "shop"
                and left.get("rows")
                and right.get("rows")
            ):
                cells = {
                    comparable(v)
                    for data in (left, right)
                    for row in data["rows"]
                    for v in row.values()
                    if isinstance(v, str) and v
                }

                def extra(data, cells=cells):
                    text = re.sub(r"[MW](?=\s*\d)", "", data["text"])
                    text = comparable(text)
                    for cell in sorted(cells, key=len, reverse=True):
                        text = text.replace(cell, "")
                    return text

                if extra(left) != extra(right):
                    result.append(f"{path}/text")
                continue
            a = comparable(left.get(key), key, left.get("title"))
            b = comparable(right.get(key), key, right.get("title"))
            result.extend(differences(a, b, f"{path}/{key}"))
        return result
    if isinstance(left, list) and isinstance(right, list):

        def key(value):
            if isinstance(value, dict):
                return json.dumps(
                    {k: comparable(v, k) for k, v in value.items()},
                    sort_keys=True,
                    ensure_ascii=False,
                )
            return str(comparable(value))

        if sorted(map(key, left)) == sorted(map(key, right)):
            return []
        return [
            p
            for i in range(max(len(left), len(right)))
            for p in differences(
                left[i] if i < len(left) else None,
                right[i] if i < len(right) else None,
                f"{path}/{i}",
            )
        ]
    return [] if comparable(left) == comparable(right) else [path]


@contextmanager
def gate(engine):
    with engine.connect() as connection:
        acquired = connection.scalar(sa.text("SELECT pg_try_advisory_lock(160095)"))
        connection.commit()
        try:
            yield acquired
        finally:
            if acquired:
                connection.execute(sa.text("SELECT pg_advisory_unlock(160095)"))
                connection.commit()


class ImageInputFailure(Exception):
    pass


class ImageStopped(Exception):
    pass


class ImageWorker:
    def __init__(
        self,
        engine,
        *,
        enabled=False,
        read_only=False,
        fetch=fetch_image,
        cli=recognize,
    ):
        self.engine, self.enabled, self.read_only = engine, enabled, read_only
        self.fetch, self.cli = fetch, cli
        self.thread = None

    def allowed(self):
        if not self.enabled or self.read_only:
            raise PermissionError("圖片功能關閉、唯讀或處理中斷，請檢查後重試。")

    def create(self, urls, operation):
        self.allowed()
        if operation not in {"classify", "reclassify", "read"}:
            raise ValueError("Unknown operation")
        urls = list(dict.fromkeys(urls))
        if not all(official_image_url(url) for url in urls):
            raise ValueError("非官方圖片")
        with gate(self.engine) as acquired:
            if not acquired:
                raise ValueError("圖片工作執行中")
            with self.engine.begin() as c:
                if c.scalar(
                    sa.select(jobs.c.id).where(jobs.c.status.in_(["queued", "running"]))
                ):
                    raise ValueError("圖片工作執行中")
                job_id = uuid4().hex
                c.execute(
                    jobs.insert().values(
                        id=job_id, operation=operation, urls=urls, status="queued"
                    )
                )
        return job_id

    def state(self, job_id, **values):
        with self.engine.begin() as c:
            c.execute(
                jobs.update()
                .where(jobs.c.id == job_id)
                .values(**values, updated_at=sa.func.now())
            )

    def recover(self):
        if self.read_only:
            return
        with gate(self.engine) as acquired:
            if acquired:
                with self.engine.begin() as c:
                    c.execute(
                        jobs.update()
                        .where(jobs.c.status.in_(["queued", "running"]))
                        .values(
                            status="interrupted", message="工作已中斷，請明確繼續。"
                        )
                    )

    def resume(self, job_id):
        self.allowed()
        with gate(self.engine) as acquired:
            if not acquired:
                raise ValueError("圖片工作執行中")
            with self.engine.begin() as c:
                if c.scalar(
                    sa.select(jobs.c.id).where(jobs.c.status.in_(["queued", "running"]))
                ):
                    raise ValueError("圖片工作執行中")
                result = c.execute(
                    jobs.update()
                    .where(
                        jobs.c.id == job_id,
                        jobs.c.status.in_(["interrupted", "stopped", "paused"]),
                    )
                    .values(status="queued", stop_requested=False)
                )
                if not result.rowcount:
                    raise ValueError("此工作不存在或目前狀態無法繼續。")

    def stop(self, job_id):
        self.allowed()
        self.state(job_id, stop_requested=True)

    def select(self, sha, selected):
        self.allowed()
        with self.engine.begin() as c:
            c.execute(
                images.update().where(images.c.sha256 == sha).values(selected=selected)
            )

    def save(self, sha, **values):
        with self.engine.begin() as c:
            c.execute(
                insert(images)
                .values(sha256=sha, **values)
                .on_conflict_do_update(index_elements=[images.c.sha256], set_=values)
            )

    def run(self, job_id):
        self.allowed()
        with gate(self.engine) as acquired:
            if not acquired:
                return
            with self.engine.begin() as c:
                job = (
                    c.execute(sa.select(jobs).where(jobs.c.id == job_id))
                    .mappings()
                    .one()
                )
            if job["status"] != "queued":
                return
            self.state(job_id, status="running", message="")
            for index in range(job["cursor"], len(job["urls"])):
                with self.engine.begin() as c:
                    stopped = c.scalar(
                        sa.select(jobs.c.stop_requested).where(jobs.c.id == job_id)
                    )
                if stopped:
                    self.state(job_id, status="stopped")
                    return
                try:
                    self.process(job["urls"][index], job["operation"], job_id)
                    self.record(job_id, job["urls"][index], error=None)
                except ImageStopped:
                    self.state(job_id, status="stopped")
                    return
                except CliFailure as error:
                    self.record(job_id, job["urls"][index], error=error.category)
                    if error.category in {"quota", "login", "missing_cli"}:
                        self.state(job_id, status="paused", message=str(error))
                        return
                except ImageInputFailure as error:
                    self.record(job_id, job["urls"][index], error=str(error))
                except Exception:
                    self.state(
                        job_id,
                        status="interrupted",
                        message="圖片功能關閉、唯讀或處理中斷，請檢查後重試。",
                    )
                    return
                self.state(job_id, cursor=index + 1)
            self.state(job_id, status="completed")

    def record(self, job_id, url, **result):
        with self.engine.begin() as c:
            saved = dict(c.scalar(sa.select(jobs.c.results).where(jobs.c.id == job_id)))
            saved[url] = {**saved.get(url, {}), **result}
            if saved[url].get("error") is None:
                saved[url].pop("error", None)
            c.execute(jobs.update().where(jobs.c.id == job_id).values(results=saved))

    def process(self, url, operation, job_id):
        try:
            content = self.fetch(url)
            mime, message = inspect_image(content)
        except (
            httpx.HTTPError,
            ValueError,
            OSError,
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
        ) as error:
            raise ImageInputFailure(
                f"圖片輸入失敗：{type(error).__name__}: {error}"
            ) from error
        sha = hashlib.sha256(content).hexdigest()
        with self.engine.begin() as c:
            c.execute(
                insert(urls)
                .values(url=url, sha256=sha)
                .on_conflict_do_update(
                    index_elements=[urls.c.url], set_={"sha256": sha}
                )
            )
        self.record(job_id, url, sha256=sha)
        with self.engine.begin() as c:
            version = image_rules.current(c)
            row = (
                c.execute(sa.select(images).where(images.c.sha256 == sha))
                .mappings()
                .first()
            )
        row = dict(row or {})
        if operation in {"classify", "reclassify"}:
            classification = row.get("classification") or {}
            if classification.get("rule_version") == version["id"] or (
                classification and operation == "classify"
            ):
                return
            with self.engine.begin() as c:
                context = name_context(c, url)
            with Image.open(io.BytesIO(content)) as image:
                animated = getattr(image, "n_frames", 1) > 1
                tiny = max(image.size) <= 48
                if animated:
                    output = io.BytesIO()
                    image.convert("RGB").save(output, format="PNG")
                    content, mime = output.getvalue(), "image/png"
            try:
                icon_rule = next(
                    (
                        r
                        for r in version["rules"]
                        if r["description"] == image_rules.INITIAL[-1]["description"]
                    ),
                    None,
                )
                if tiny and not context["equipment"] and icon_rule:
                    result = {
                        "data": {
                            "kind": "item",
                            "title": None,
                            "group": icon_rule["group"],
                            "useful": icon_rule["group"] == "text",
                            "reason": "道具小圖示",
                            "rule_id": icon_rule["id"],
                            "pending": False,
                        }
                    }
                else:
                    result = self.cli(
                        "claude",
                        content,
                        mime,
                        classify=True,
                        rules=version["rules"],
                        candidates=context["candidates"],
                    )
                if result["data"].get("title") not in context["candidates"]:
                    result["data"]["title"] = None
            except CliFailure as error:
                self.save(sha, message=f"claude: {error.category}")
                raise
            values = {
                "classification": image_rules.merge_result(
                    classification, result, version, animated=animated
                ),
                "message": "動畫圖片，暫不支援" if animated else "",
            }
            values["selected"] = values["classification"]["data"].get("group") == "text"
            values["classification"]["candidates"] = context["candidates"]
            with self.engine.begin() as c:
                c.execute(
                    insert(images)
                    .values(sha256=sha, **values)
                    .on_conflict_do_update(
                        index_elements=[images.c.sha256],
                        set_=values,
                        where=(images.c.classification == row["classification"])
                        if row.get("classification")
                        else images.c.classification.is_(None),
                    )
                )
            return
        if message:
            self.save(sha, message=message)
            return
        if (
            not row.get("selected")
            or (row.get("classification") or {}).get("data", {}).get("group", "text")
            != "text"
        ):
            return
        for provider in ["claude", "codex"]:
            with self.engine.begin() as c:
                if c.scalar(
                    sa.select(jobs.c.stop_requested).where(jobs.c.id == job_id)
                ):
                    raise ImageStopped()
            if row.get(provider):
                continue
            try:
                row[provider] = self.cli(provider, content, mime)
                self.save(sha, **{provider: row[provider]}, message="")
            except CliFailure as error:
                self.save(
                    sha, message=f"{provider}: {error.category}；只有一家讀過或尚未讀取"
                )
                if error.category in {"quota", "login", "missing_cli"}:
                    raise
        if not row.get("claude") or not row.get("codex"):
            self.save(
                sha,
                message="只有一家讀過或尚未讀取；可重新建立讀圖工作補讀失敗的一家。",
            )
        if row.get("claude") and row.get("codex"):
            self.save(
                sha,
                differences=differences(row["claude"]["data"], row["codex"]["data"]),
                message="",
            )

    def start(self, job_id):
        self.allowed()
        self.thread = threading.Thread(
            target=self.run, args=(job_id,), daemon=True, name="image-text"
        )
        self.thread.start()
