"""五段 Cron：分 时 日 月 周。周日可用 0 或 7。"""

import re
from datetime import datetime, timedelta

_PART = re.compile(r"^(\*|\d+)(?:-(\d+))?(?:/(\d+))?$")


class CronError(ValueError):
    pass


def _field(expr, min_v, max_v, alias7=False):
    values = set()
    for raw in expr.split(","):
        part = raw.strip()
        if alias7:
            part = re.sub(r"\b7\b", "0", part)
        match = _PART.fullmatch(part)
        if not match:
            raise CronError(f"无法解析 Cron 字段：{expr}")
        start_s, end_s, step_s = match.group(1), match.group(2), match.group(3)
        step = int(step_s) if step_s else 1
        if step <= 0:
            raise CronError("Cron 步长必须大于 0")
        if start_s == "*":
            start, end = min_v, max_v
        else:
            start = int(start_s)
            end = int(end_s) if end_s else (max_v if step != 1 else start)
        if start < min_v or end > max_v or start > end:
            raise CronError(f"Cron 字段超出范围：{part}")
        values.update(range(start, end + 1, step))
    if not values:
        raise CronError(f"Cron 字段为空：{expr}")
    return values


def parse(expr):
    fields = (expr or "").split()
    if len(fields) != 5:
        raise CronError("Cron 需要 5 段：分 时 日 月 周")
    minute = _field(fields[0], 0, 59)
    hour = _field(fields[1], 0, 23)
    dom = _field(fields[2], 1, 31)
    month = _field(fields[3], 1, 12)
    dow = _field(fields[4], 0, 6, alias7=True)
    return {
        "minute": minute,
        "hour": hour,
        "dom": dom,
        "month": month,
        "dow": dow,
        "dom_any": fields[2] == "*",
        "dow_any": fields[4] == "*",
    }


def match(parsed, when):
    if when.month not in parsed["month"]:
        return False
    if when.hour not in parsed["hour"] or when.minute not in parsed["minute"]:
        return False
    cron_dow = (when.weekday() + 1) % 7
    dom_ok = when.day in parsed["dom"]
    dow_ok = cron_dow in parsed["dow"]
    if parsed["dom_any"] and parsed["dow_any"]:
        return True
    if parsed["dom_any"]:
        return dow_ok
    if parsed["dow_any"]:
        return dom_ok
    return dom_ok or dow_ok


def next_time(expr, after):
    parsed = parse(expr)
    cur = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    limit = cur + timedelta(days=366)
    while cur <= limit:
        if match(parsed, cur):
            return cur
        cur += timedelta(minutes=1)
    raise CronError("未来一年内没有匹配的执行时间")


def preview(expr, count=5, after=None):
    after = after or datetime.now()
    found = []
    cursor = after
    for _ in range(count):
        nxt = next_time(expr, cursor)
        found.append(nxt)
        cursor = nxt
    return found
