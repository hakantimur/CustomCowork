import json
from datetime import datetime, timezone
from typing import Literal
from zoneinfo import ZoneInfo

ISTANBUL = ZoneInfo("Europe/Istanbul")


def format_timestamp(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(ISTANBUL)
    offset = local.utcoffset()
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    hours = abs(total_minutes) // 60
    return local.strftime("%Y-%m-%d %H:%M") + f" {sign}{hours:02d}"


def format_user(name: str, user_id: str) -> str:
    return f"{name} ({user_id})"


def truncate(text: str, limit: int = 1500) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"…[truncated, {len(text)} chars total]"


def render(data, response_format: Literal["markdown", "json"] = "markdown") -> str:
    if response_format == "json":
        return json.dumps(data, indent=2, ensure_ascii=False)
    return render_markdown(data)


def render_markdown(data) -> str:
    if isinstance(data, list):
        lines = []
        for i, item in enumerate(data, start=1):
            lines.append(f"{i}. " + render_markdown(item).replace("\n", "\n   "))
        return "\n".join(lines) if lines else "(no results)"
    if isinstance(data, dict):
        return "\n".join(f"- {key}: {value}" for key, value in data.items())
    return str(data)
