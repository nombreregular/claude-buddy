"""tools/usage_push.py: reading the numbers (the desktop's usage card and the file tools/usage_tap.py keeps), turning times into
seconds left, and delivering them to the daemon's real listener on loopback. Standard-library tool: it runs here as a function,
the way tools/notify.py's helpers do, with the listener in this test's event loop (so the call goes through an executor)."""
import asyncio
import functools
import io
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import usage_push  # noqa: E402
from test_hermes import TOKEN, hermes  # noqa: E402
from test_ui import Rig, run  # noqa: E402

NOW = 1_793_568_000.0  # 2026-11-01 about 21:20 UTC


def iso(seconds_from_now):
    import datetime
    return (datetime.datetime.fromtimestamp(NOW + seconds_from_now, datetime.timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%S.000Z"))


def plan(*windows):
    return {"status": "ok", "plan": "Ultra", "windows": list(windows), "extraUsage": {"enabled": False, "percentUsed": 0}}


def card(label, pct, left_s=None, text=None):
    out = {"label": label, "percentUsed": pct}
    if left_s is not None:
        out["resetsAt"] = iso(left_s)
    if text is not None:
        out["resetsIn"] = text
    return out


# --- reading ------------------------------------------------------------------------------------------------------


def test_the_desktop_card_becomes_windows_with_seconds_left():
    got = usage_push.from_desktop(plan(card("5-hour limit", 10, 480), card("Weekly · all models", 63, 20280),
                                       card("Weekly · Fable", 87, 20280)), NOW)
    assert got == [{"key": "five_hour", "pct": 10.0, "resets_in": 480}, {"key": "week", "pct": 63.0, "resets_in": 20280},
                   {"key": "week_model", "pct": 87.0, "resets_in": 20280, "label": "Fable"}]


def test_the_whole_get_usage_answer_works_too_and_the_text_form_of_the_time_is_a_fallback():
    got = usage_push.from_desktop({"plan": plan(card("5-hour limit", 10, text="1h 5m"), card("Weekly · all models", 5, text="2d 3h"))}, NOW)
    assert [(w["key"], w["resets_in"]) for w in got] == [("five_hour", 3900), ("week", 183600)]


def test_what_the_screen_does_not_draw_or_cannot_be_read_is_left_out():
    got = usage_push.from_desktop(plan(
        card("Extra usage", 3, 100), card("5-hour limit", "x", 100), card("Weekly · Opus", 5, -10), card("Weekly · Sonnet", 5, text="soon"),
        {"label": 7, "percentUsed": 1}, "junk", card("Weekly · all models", True, 100), card("Weekly · Haiku", 150, 600)), NOW)
    assert got == [{"key": "week_model", "pct": 100.0, "resets_in": 600, "label": "Haiku"}]


def test_at_most_four_windows_and_a_long_model_name_is_cut():
    got = usage_push.from_desktop(plan(*[card("Weekly · Model" + "x" * 30 + str(i), i, 100) for i in range(6)]), NOW)
    assert len(got) == 4 and all(len(w["label"]) == 16 for w in got)


@pytest.mark.parametrize("raw", [None, [], "x", 3, {}, {"plan": 1}, {"windows": "x"}])
def test_anything_that_is_not_a_card_gives_nothing(raw):
    assert usage_push.from_desktop(raw, NOW) == []


def test_the_status_line_file_becomes_windows():
    saved = {"seen": int(NOW), "five_hour": {"pct": 12.5, "resets_at": int(NOW) + 600}, "seven_day": {"pct": 40, "resets_at": int(NOW) + 86400}}
    assert usage_push.from_tap(saved, NOW) == [{"key": "five_hour", "pct": 12.5, "resets_in": 600}, {"key": "week", "pct": 40.0, "resets_in": 86400}]
    saved["five_hour"]["resets_at"] = int(NOW) - 1
    assert [w["key"] for w in usage_push.from_tap(saved, NOW)] == ["week"]  # a window that already reset is not sent
    assert usage_push.from_tap({"five_hour": {"pct": "x", "resets_at": 5}}, NOW) == [] and usage_push.from_tap([], NOW) == []


# --- delivering ---------------------------------------------------------------------------------------------------


def token_file(tmp_path, text=TOKEN):
    path = tmp_path / "hermes.token"
    path.write_text(text)
    path.chmod(0o600)
    return str(path)


def call(argv, env, stdin=b"", now=NOW, usage_file="/nonexistent"):
    return usage_push.main(argv, env, io.BytesIO(stdin), now, usage_file)


async def call_in_executor(*args, **kw):
    return await asyncio.get_running_loop().run_in_executor(None, functools.partial(call, *args, **kw))


def test_the_desktop_numbers_reach_the_daemon_and_the_screen_draws_them(tmp_path, capsys):
    rig = Rig(tmp_path / "state")
    body = json.dumps(plan(card("5-hour limit", 10, 480), card("Weekly · all models", 63, 20280), card("Weekly · Fable", 87, 20280))).encode()

    async def scenario():
        async with hermes(rig, usage=rig.core.usage) as server:
            env = {"CLAUDE_BUDDY_URL": server.url, "CLAUDE_BUDDY_TOKEN_FILE": token_file(tmp_path)}
            assert await call_in_executor(["--desktop"], env, stdin=body) == 0
            return json.loads(capsys.readouterr().out)

    assert run(scenario) == {"ok": True, "windows": 3}
    assert [(w["key"], w["pct"]) for w in rig.view()["usage"]["windows"]] == [("five_hour", 10.0), ("week", 63.0), ("week_model", 87.0)]


def test_the_status_line_file_is_the_default_source(tmp_path, capsys):
    rig = Rig(tmp_path / "state")
    saved = tmp_path / "usage.json"
    saved.write_text(json.dumps({"seen": 1, "five_hour": {"pct": 22, "resets_at": int(NOW) + 3000}}))

    async def scenario():
        async with hermes(rig, usage=rig.core.usage) as server:
            env = {"CLAUDE_BUDDY_URL": server.url, "CLAUDE_BUDDY_TOKEN_FILE": token_file(tmp_path)}
            return await call_in_executor([], env, usage_file=str(saved))

    assert run(scenario) == 0
    assert rig.view()["usage"]["windows"] == [{"key": "five_hour", "pct": 22.0, "resets_min": 50}]


def test_a_daemon_that_does_not_know_the_route_is_one_fixed_phrase(tmp_path, capsys):
    rig = Rig(tmp_path / "state")

    async def scenario():
        async with hermes(rig) as server:  # from before the meter
            env = {"CLAUDE_BUDDY_URL": server.url, "CLAUDE_BUDDY_TOKEN_FILE": token_file(tmp_path)}
            return await call_in_executor(["--desktop"], env, stdin=json.dumps(plan(card("5-hour limit", 1, 60))).encode())

    assert run(scenario) == 1
    seen = capsys.readouterr()
    assert seen.out == "" and seen.err.startswith("usage_push: ") and seen.err.count("\n") == 1 and TOKEN not in seen.err


def test_nothing_to_send_and_bad_options_never_touch_the_network(tmp_path, capsys):
    env = {"CLAUDE_BUDDY_URL": "http://127.0.0.1:9", "CLAUDE_BUDDY_TOKEN_FILE": token_file(tmp_path)}
    assert call(["--desktop"], env, stdin=b"not json") == 1
    assert call(["--desktop"], env, stdin=json.dumps(plan()).encode()) == 1
    assert call([], env, usage_file=str(tmp_path / "missing.json")) == 1
    assert call(["--nope"], env) == 2
    assert call(["--help"], env) == 0
    assert "usage_push: no hay" in capsys.readouterr().err


def test_a_url_the_token_must_not_go_to_and_a_missing_token_are_refused(tmp_path, capsys):
    body = json.dumps(plan(card("5-hour limit", 1, 60))).encode()
    assert call(["--desktop"], {"CLAUDE_BUDDY_URL": "http://example.com:8766", "CLAUDE_BUDDY_TOKEN_FILE": token_file(tmp_path)}, stdin=body) == 1
    assert call(["--desktop"], {"CLAUDE_BUDDY_URL": "http://127.0.0.1:8766", "CLAUDE_BUDDY_TOKEN_FILE": str(tmp_path / "none")}, stdin=body) == 1
    err = capsys.readouterr().err
    assert TOKEN not in err and "usage_push: " in err


def test_the_tool_has_no_em_dash_and_no_import_from_the_repo():
    source = (Path(__file__).resolve().parent.parent / "tools" / "usage_push.py").read_text(encoding="utf-8")
    assert "—" not in source and "–" not in source
    assert "import buddy" not in source and "from buddy" not in source
    assert os.access(Path(__file__).resolve().parent.parent / "tools" / "usage_push.py", os.R_OK)
