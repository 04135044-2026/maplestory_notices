"""Translate private failure records using only known categories and fixed actions."""

import re
from collections import defaultdict

from app.periods import TAIPEI


def failure_reason(kind=None, status=None):
    if status == 402:
        return "額度不足"
    if status == 429:
        return "短時間內請求太多"
    if status in (401, 403):
        return "服務未允許存取"
    if status in (408, 504) or kind in {
        "TimeoutError",
        "ReadTimeout",
        "ConnectTimeout",
    }:
        return "連線逾時"
    if status == 404:
        return "找不到指定頁面"
    if status and 500 <= status < 600:
        return "服務暫時無法回應"
    if kind in {"ConnectionError", "ConnectError", "SSLError", "gaierror", "OSError"}:
        return "無法連上服務"
    if kind in {"OfficialFormatError", "JSONDecodeError"}:
        return "官網公告回應格式已變更"
    return "原因不明"


_KNOWN_REASONS = {
    "官網回應超過 5 MB 上限。": "官網頁面太大，超過 5 MB 上限",
    "已達本次列表檢查上限（60 頁）。": "已達本次列表檢查上限（60 頁）",
    "列表資料缺漏或頁數異常。": "列表資料缺漏或頁數異常",
    "列表日期缺漏或順序改變。": "列表日期缺漏或順序改變",
    "列表公告缺少標題。": "列表公告缺少標題",
    "官網公告列表格式已變更。": "官網公告列表格式已變更",
    "官網公告列表缺少標題。": "官網公告列表缺少標題",
    "官網公告列表缺少公告日。": "官網公告列表缺少公告日",
    "官網公告列表連結格式已變更。": "官網公告列表連結格式已變更",
    "官網公告表單格式已變更。": "官網公告表單格式已變更",
    "官網未提供公告正文。": "官網未提供公告正文",
    "官方來源缺少可核對的內容。": "官方來源缺少可核對的內容",
    "Discord HTTP 429；延後至下次檢查重試。": "Discord 暫時限速",
    "Discord 回應超過大小上限。": "Discord 回應過大",
    "Discord 通知超過 2000 字元上限。": "通知超過 2000 字元上限",
    "Discord HTTP request exceeded 12 seconds": "連線逾時",
    "Official HTTP request exceeded 12 seconds": "連線逾時",
    "請設定 DISCORD_WEBHOOK_URL。": "尚未設定 Discord 通知網址",
    "請設定有效的 Discord 官方 Webhook 網址。": "Discord 通知網址無效",
    "請先升級至 0021_notice_alerts。": "通知資料表尚未升級",
}


def service_reason(message, kind=None, status=None):
    # Some records store only the message. Match complete known formats and
    # never interpolate any part of the original text into the page.
    if message in _KNOWN_REASONS:
        return _KNOWN_REASONS[message]
    match = re.fullmatch(r"(?:官網|Discord )回應 HTTP ([0-9]{3})。", message or "")
    if match and status is None:
        status = int(match[1])
    if kind in {
        "RemoteDisconnected",
        "ConnectionResetError",
        "ConnectionAbortedError",
        "BrokenPipeError",
        "IncompleteRead",
        "EOFError",
    }:
        return "連線中斷"
    if kind == "ConnectionRefusedError":
        return "服務拒絕連線"
    if status and 400 <= status < 500 and status not in (401, 402, 403, 404, 408, 429):
        return "服務拒絕這次請求"
    if status and 300 <= status < 400:
        return "頁面已轉址"
    return failure_reason(kind, status)


def notice_issue(kind, message, status=None, *, listing=False):
    reason = service_reason(message, kind, status)
    if listing:
        if reason == "已達本次列表檢查上限（60 頁）":
            return f"{reason}，請依公告網址手動匯入遺漏的公告。"
        return f"{reason}，請稍後按「檢查官方公告」。"
    if reason == "找不到指定頁面":
        return "找不到指定頁面，公告可能已下架，請先開啟官方網址確認。"
    return f"{reason}，請稍後按「重試」。"


def model_failures(attempts):
    groups = defaultdict(list)
    for attempt in attempts:
        day = attempt["occurred_at"].astimezone(TAIPEI).date()
        reason = failure_reason(attempt["error_type"], attempt["http_status"])
        groups[day, reason].append(attempt)
    return groups


def summary_issue(job):
    if job["status"] == "stopped":
        if "（402）" in job["message"]:
            return "額度不足，請補足額度後按「繼續」。"
        if "（429）" in job["message"]:
            return "已達服務流量限制，請稍後按「繼續」。"
        return "工作已停止，請按「繼續」完成剩下的方法。"
    if job["status"] == "interrupted":
        return "工作中斷，請按「繼續」完成剩下的方法。"
    if job["status"] == "failed":
        return "原因不明，請稍後按「繼續」。"
    if job.get("failures"):
        return "部分方法產生失敗，請打開工作查看原因並重新產生。"
    return ""


def draft_issue(draft):
    attempts = draft["record"].get("trace", {}).get("generation_attempts", [])
    if attempts and attempts[-1].get("output_received"):
        return "回覆格式不符，請按「重新產生」。"
    attempt = attempts[-1] if attempts else {}
    return (
        failure_reason(attempt.get("error_type"), attempt.get("http_status"))
        + "，請稍後按「重新產生」。"
    )
