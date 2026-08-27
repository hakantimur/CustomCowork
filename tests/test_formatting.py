from datetime import datetime, timezone

from execution_hub.formatting import format_timestamp, format_user, render, truncate


def test_format_timestamp_naive_is_treated_as_utc():
    dt = datetime(2026, 8, 27, 10, 45)  # 10:45 UTC -> 13:45 +03
    assert format_timestamp(dt) == "2026-08-27 13:45 +03"


def test_format_timestamp_aware():
    dt = datetime(2026, 8, 27, 10, 45, tzinfo=timezone.utc)
    assert format_timestamp(dt) == "2026-08-27 13:45 +03"


def test_format_user():
    assert format_user("Mustafa Şahin", "U0AK8UHKV4L") == "Mustafa Şahin (U0AK8UHKV4L)"


def test_truncate_short_text_unchanged():
    assert truncate("short", limit=1500) == "short"


def test_truncate_long_text():
    text = "x" * 2000
    result = truncate(text, limit=1500)
    assert result.startswith("x" * 1500)
    assert result.endswith("…[truncated, 2000 chars total]")
    assert len(result) < len(text)


def test_render_json():
    out = render({"a": 1}, "json")
    assert out == '{\n  "a": 1\n}'


def test_render_markdown_dict():
    out = render({"channel": "#dev-team", "count": 3}, "markdown")
    assert "channel: #dev-team" in out
    assert "count: 3" in out


def test_render_markdown_list():
    out = render([{"a": 1}, {"a": 2}], "markdown")
    assert "1." in out
    assert "2." in out
