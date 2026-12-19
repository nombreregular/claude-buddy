"""The plan usage meter: the board (percentages and seconds left, stale numbers, threshold alerts), POST /usage on the Hermes
listener, the view's `usage`, the notices a crossing leaves, and the page's meter.

The board and the hub run on the fake clock of the core, so thirty minutes of silence cost nothing. The browser test runs the page for real
in a headless Chromium (it skips when there is none), with the battery of test_page_notice.py. A marker planted in a label must never reach a log."""
import json
import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import buddy_i18n  # noqa: E402
from buddy_core import MAX_USAGE_WINDOWS, USAGE_ALERT_LEVELS, USAGE_STALE_S, UsageBoard  # noqa: E402
from buddy_hermes import CENSUS_RATE_MAX  # noqa: E402
from buddy_ui import UIHub  # noqa: E402
from page_runner import needs_chromium  # noqa: E402
from test_hermes import TOKEN, auth, error_of, hermes  # noqa: E402
from test_page_notice import HELPERS  # noqa: E402
from test_page_tasks import assert_all, battery  # noqa: E402
from test_ui import PAGE, Rig, run  # noqa: E402
from ui_client import http  # noqa: E402


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path / "state")


def five(pct, resets_in=3 * 3600):
    return ("five_hour", "", pct, resets_in)


def week(pct, resets_in=2 * 86400):
    return ("week", "", pct, resets_in)


def model(pct, label="Fable", resets_in=2 * 86400):
    return ("week_model", label, pct, resets_in)


def push(server, body, token=TOKEN, **kw):
    headers = {"Content-Type": "application/json", **auth(token), **kw.pop("headers", {})}
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    return http(server, "POST", "/usage", headers=headers, body=data, **kw)


def snapshot(*windows):
    return {"v": 1, "windows": [{"key": k, "label": label, "pct": pct, "resets_in": left} if label else
                                {"key": k, "pct": pct, "resets_in": left} for k, label, pct, left in windows]}


# --- the board ----------------------------------------------------------------------------------------------------


def test_the_board_starts_empty_and_keeps_what_it_is_given(rig):
    board = rig.core.usage
    assert board.current() is None
    board.replace([five(10, 480), week(63, 20280), model(87)])
    windows, age = board.current()
    assert [(w.key, w.label, w.pct) for w in windows] == [("five_hour", "", 10.0), ("week", "", 63.0), ("week_model", "Fable", 87.0)]
    assert age == 0 and board.resets_in(windows[0]) == 480
    rig.t += 100
    assert board.current()[1] == 100 and board.resets_in(windows[0]) == 380


def test_numbers_out_of_range_are_clamped_and_junk_windows_are_dropped(rig):
    board = rig.core.usage
    board.replace([five(140, 99999999), week(-5, 100), ("nope", "", 50, 100), week(50, 0), model(1, "x" * 99)])
    windows, _ = board.current()
    by = {(w.key, w.label): w for w in windows}
    assert by[("five_hour", "")].pct == 100.0 and board.resets_in(by[("five_hour", "")]) == 8 * 86400
    assert by[("week", "")].pct == 0.0
    assert len(by) == 3 and ("week_model", "x" * 16) in by  # the unknown key and the window with nothing left are gone, the label is cut


def test_at_most_four_windows_are_kept(rig):
    rig.core.usage.replace([five(1), week(2), model(3, "A"), model(4, "B"), model(5, "C")])
    assert len(rig.core.usage.current()[0]) == MAX_USAGE_WINDOWS == 4


def test_a_snapshot_replaces_the_last_one_whole(rig):
    board = rig.core.usage
    board.replace([five(10), week(60)])
    board.replace([five(20)])
    assert [(w.key, w.pct) for w in board.current()[0]] == [("five_hour", 20.0)]


def test_numbers_nobody_refreshes_disappear_and_a_window_disappears_when_it_resets(rig):
    board = rig.core.usage
    board.replace([five(10, 600), week(60, 86400)])
    rig.t += 601
    assert [w.key for w in board.current()[0]] == ["week"]  # the session reset on its own clock
    rig.t += USAGE_STALE_S
    assert board.current() is None  # and a stale percentage is worse than none
    board.replace([five(11)])
    assert board.current() is not None


def test_listeners_hear_each_snapshot_and_a_broken_one_does_not_stop_the_board(rig, caplog):
    board = rig.core.usage
    heard = []
    board.subscribe(lambda: heard.append(1))
    board.subscribe(lambda: 1 / 0)
    with caplog.at_level(logging.ERROR):
        board.replace([five(1)])
    assert heard == [1] and board.current() is not None


# --- the alerts ---------------------------------------------------------------------------------------------------
# (a board of their own: the hub of a rig collects the alerts the moment a snapshot arrives)


class Clocked:
    def __init__(self):
        self.t = 1000.0
        self.board = UsageBoard(lambda: self.t)


@pytest.fixture
def alone():
    return Clocked()


def test_crossing_a_threshold_queues_one_alert_and_the_first_sight_queues_none(alone):
    board = alone.board
    board.replace([five(85)])  # first sight (a restart must not repeat old news)
    assert board.take_alerts() == []
    board.replace([five(90)])
    assert board.take_alerts() == []  # still in the same band
    board.replace([five(96)])
    assert [(a[0], a[2]) for a in board.take_alerts()] == [("five_hour", 95)]
    board.replace([five(97)])
    assert board.take_alerts() == []
    assert board.take_alerts() == []


def test_a_climb_from_low_to_high_queues_both_levels_once_each(alone):
    board = alone.board
    board.replace([week(50)])
    board.replace([week(81)])
    board.replace([week(96)])
    assert [a[2] for a in board.take_alerts()] == list(USAGE_ALERT_LEVELS)
    board.replace([week(79)])
    board.replace([week(82)])
    assert board.take_alerts() == []  # the same period: it already said so


def test_a_new_period_may_alert_again(alone):
    board = alone.board
    board.replace([five(50, 3600)])
    alone.t += 600
    board.replace([five(85, 3000)])
    assert [a[2] for a in board.take_alerts()] == [80]
    alone.t += 4000  # it reset, and a new period began
    board.replace([five(10, 18000)])
    alone.t += 1000
    board.replace([five(82, 17000)])
    assert [a[2] for a in board.take_alerts()] == [80]


def test_each_window_and_each_model_keeps_its_own_count(alone):
    board = alone.board
    board.replace([five(10), model(10, "Fable"), model(10, "Opus")])
    board.replace([five(10), model(90, "Fable"), model(10, "Opus")])
    assert [(a[0], a[1]) for a in board.take_alerts()] == [("week_model", "Fable")]


# --- POST /usage --------------------------------------------------------------------------------------------------


def test_a_snapshot_is_taken_and_the_view_shows_it(rig):
    async def scenario():
        async with hermes(rig, usage=rig.core.usage) as server:
            status, headers, body = await push(server, snapshot(five(10, 480), week(63, 20280), model(87, "Fable", 20280)))
            assert status == 200 and headers["content-type"] == "application/json"
            assert json.loads(body) == {"ok": True, "windows": 3}
            assert rig.view()["usage"] == {"age_min": 0, "windows": [
                {"key": "five_hour", "pct": 10.0, "resets_min": 8},
                {"key": "week", "pct": 63.0, "resets_min": 338},
                {"key": "week_model", "pct": 87.0, "resets_min": 338, "label": "Fable"}]}

    run(scenario)


def test_the_view_says_nothing_until_a_snapshot_arrives_and_after_it_goes_stale(rig):
    assert rig.view()["usage"] is None
    rig.core.usage.replace([five(10)])
    assert rig.view()["usage"]["windows"][0]["pct"] == 10.0
    rig.t += USAGE_STALE_S + 1
    assert rig.view()["usage"] is None


def test_the_view_counts_whole_minutes_so_it_does_not_change_every_second(rig):
    rig.core.usage.replace([five(10, 3 * 3600 + 30)])
    first = json.dumps(rig.view()["usage"], sort_keys=True)
    rig.t += 20
    assert json.dumps(rig.view()["usage"], sort_keys=True) == first
    rig.t += 100
    second = rig.view()["usage"]
    assert second["age_min"] == 2 and second["windows"][0]["resets_min"] == 179


@pytest.mark.parametrize("body", [
    {"windows": []},  # no v
    {"v": 2, "windows": []},
    {"v": True, "windows": []},
    {"v": 1},
    {"v": 1, "windows": "x"},
    {"v": 1, "windows": ["x"]},
    {"v": 1, "windows": [{"key": "month", "pct": 1, "resets_in": 1}]},
    {"v": 1, "windows": [{"key": "five_hour", "pct": "10", "resets_in": 1}]},
    {"v": 1, "windows": [{"key": "five_hour", "pct": True, "resets_in": 1}]},
    {"v": 1, "windows": [{"key": "five_hour", "pct": 1}]},
    {"v": 1, "windows": [{"key": "five_hour", "pct": 1, "resets_in": None}]},
    {"v": 1, "windows": [{"key": "week_model", "label": 7, "pct": 1, "resets_in": 1}]},
    {"v": 1, "windows": [{"key": "five_hour", "pct": 1, "resets_in": 1}] * 5},
])
def test_a_wrong_shape_is_a_400_and_changes_nothing(rig, body):
    rig.core.usage.replace([five(33)])

    async def scenario():
        async with hermes(rig, usage=rig.core.usage) as server:
            status, _, answer = await push(server, body)
            assert status == 400 and error_of(answer)
            assert rig.view()["usage"]["windows"][0]["pct"] == 33.0

    run(scenario)


def test_not_a_number_is_refused_and_a_big_one_is_clamped(rig):
    async def scenario():
        async with hermes(rig, usage=rig.core.usage) as server:
            for bad in (b'{"v":1,"windows":[{"key":"week","pct":NaN,"resets_in":5}]}',
                        b'{"v":1,"windows":[{"key":"week","pct":Infinity,"resets_in":5}]}',
                        b'{"v":1,"windows":[{"key":"week","pct":5,"resets_in":-Infinity}]}', b"[]", b"not json"):
                assert (await push(server, bad))[0] == 400
            assert (await push(server, snapshot(week(1e9, 1e12))))[0] == 200
            window = rig.view()["usage"]["windows"][0]
            assert window["pct"] == 100.0 and window["resets_min"] == 8 * 24 * 60

    run(scenario)


def test_it_needs_the_token_the_right_method_and_a_board(rig):
    async def scenario():
        async with hermes(rig, usage=rig.core.usage) as server:
            assert (await push(server, snapshot(five(1)), token=None))[0] == 403
            assert (await push(server, snapshot(five(1)), token="wrong-token-wrong-token-1234"))[0] == 403
            assert (await http(server, "GET", "/usage", headers=auth()))[0] == 405
            assert (await push(server, snapshot(five(1)), headers={"Content-Type": "text/plain"}))[0] == 415
            assert rig.view()["usage"] is None
        async with hermes(rig) as server:  # a daemon that was not given a board
            assert (await push(server, snapshot(five(1))))[0] == 404

    run(scenario)


def test_it_has_the_budget_of_the_census_and_leaves_the_hooks_alone(rig):
    async def scenario():
        async with hermes(rig, usage=rig.core.usage, tasks=rig.core.tasks) as server:
            for _ in range(CENSUS_RATE_MAX):
                assert (await push(server, snapshot(five(1))))[0] == 200
            assert (await push(server, snapshot(five(1))))[0] == 429
            headers = {"Content-Type": "application/json", **auth()}
            status, _, _ = await http(server, "POST", "/session", headers=headers,
                                      body=json.dumps({"id": "s1", "project": "p", "tool": "", "what": ""}).encode())
            assert status == 200

    run(scenario)


def test_a_label_never_reaches_a_log(rig, caplog):
    marker = "ZXQ-MARKER"

    async def scenario():
        async with hermes(rig, usage=rig.core.usage) as server:
            with caplog.at_level(logging.DEBUG):
                assert (await push(server, snapshot(model(90, marker))))[0] == 200
                assert (await push(server, {"v": 1, "windows": [{"key": marker, "pct": 1, "resets_in": 1}]}))[0] == 400
                rig.view()

    run(scenario)
    assert marker not in caplog.text


# --- the alerts reach the screen as notices -----------------------------------------------------------------------


def test_a_crossing_leaves_a_warn_notice_in_the_language_of_the_screen(rig):
    rig.core.usage.replace([five(50, 5400), model(50, "Fable", 2 * 86400)])
    rig.view()
    rig.hub.refresh()
    rig.core.usage.replace([five(82, 5400), model(96, "Fable", 2 * 86400)])
    rig.hub.refresh()
    notes = {n["id"]: n for n in rig.view()["notices"]}
    assert set(notes) == {"uso-five_hour-80", "uso-week_model-95"}  # a jump from 50 to 96 says the highest level it reached
    assert notes["uso-five_hour-80"]["title"] == "Sesión de 5 h al 82%"
    assert notes["uso-five_hour-80"]["body"] == "Se reinicia en 1 h 30 min."
    assert notes["uso-five_hour-80"]["kind"] == "warn" and notes["uso-five_hour-80"]["source"] == "uso"
    assert notes["uso-week_model-95"]["title"] == "Semana de Fable al 96%"


def test_the_notice_speaks_english_when_the_screen_does(tmp_path):
    rig = Rig(tmp_path / "state")
    rig.hub.unbind()
    rig.hub = UIHub(lang="en")
    rig.hub.bind(rig.core, rig.radio)
    rig.core.usage.replace([week(50, 600)])
    rig.hub.refresh()
    rig.core.usage.replace([week(81, 600)])
    rig.hub.refresh()
    note = rig.view()["notices"][0]
    assert (note["title"], note["body"], note["source"]) == ("Week at 81%", "Resets in 10 min.", "usage")


def test_a_crossing_is_said_once_even_if_the_notice_was_dismissed(rig):
    rig.core.usage.replace([five(50)])
    rig.hub.refresh()
    rig.core.usage.replace([five(85)])
    rig.hub.refresh()
    assert rig.hub.dismiss("uso-five_hour-80") == "dismissed"
    rig.core.usage.replace([five(86)])
    rig.hub.refresh()
    assert rig.view()["notices"] == []


def test_every_usage_text_of_the_daemon_exists_in_both_languages_and_names_its_placeholders():
    for key in ("usage.source", "usage.alert.five_hour", "usage.alert.week", "usage.alert.week_model", "usage.alert.resets"):
        assert key in buddy_i18n.TABLE["es"] and key in buddy_i18n.TABLE["en"]
    assert "{label}" in buddy_i18n.TABLE["es"]["usage.alert.week_model"] and "{pct}" in buddy_i18n.TABLE["en"]["usage.alert.week"]


def test_the_board_class_is_what_the_hub_and_the_core_share(rig):
    assert isinstance(rig.core.usage, UsageBoard)


# --- the page -----------------------------------------------------------------------------------------------------

METER_JS = r"""
  var box = $('usage'), cells = Array.prototype.slice.call(box.children);
  function on() { return cells.filter(function (c) { return c.classList.contains('on'); }); }
  function txt(c, sel) { return c.querySelector(sel).textContent; }
  function bar(c) { return c.querySelector('.um-bar i').style.transform; }
  var base = JSON.parse(JSON.stringify(view));
  ok('a view with no usage draws no meter and keeps the old foot', !box.classList.contains('on') && on().length === 0
    && !document.body.classList.contains('has-usage') && cs(document.querySelector('.foot')).display !== 'none' && cs(box).display === 'none');

  put(V({ usage: { age_min: 0, windows: [{ key: 'five_hour', pct: 38.4, resets_min: 179 }, { key: 'week', pct: 52, resets_min: 3180 },
                                         { key: 'week_model', label: 'Opus', pct: 83, resets_min: 3180 }] } }));
  ok('three windows draw three cells and the meter takes the foot place', on().length === 3 && box.classList.contains('on')
    && document.body.classList.contains('has-usage') && cs(document.querySelector('.foot')).display === 'none');
  ok('names, rounded percentages and the time left are text', txt(on()[0], '.um-n') === 'Sesión' && txt(on()[0], 'b') === '38%'
    && txt(on()[0], '.um-r') === 'reinicia en 2 h' && txt(on()[1], '.um-n') === 'Semana' && txt(on()[1], '.um-r') === 'reinicia en 2 d'
    && txt(on()[2], '.um-n') === 'Sem. Opus' && txt(on()[2], 'b') === '83%', on().map(function (c) { return c.textContent; }).join(' / '));
  ok('the bar is a transform of the percentage', bar(on()[0]) === 'scaleX(0.384)' && bar(on()[1]) === 'scaleX(0.52)', bar(on()[0]) + ' ' + bar(on()[1]));
  ok('amber from 80 and red from 95, calm below', !on()[0].classList.contains('mid') && !on()[0].classList.contains('hi')
    && on()[2].classList.contains('mid') && !on()[2].classList.contains('hi'));
  put(V({ usage: { age_min: 1, windows: [{ key: 'five_hour', pct: 99.6, resets_min: 5 }] } }));
  ok('99.6 is red, reads 100% and fits the whole bar; the others are hidden', on().length === 1 && on()[0].classList.contains('hi')
    && txt(on()[0], 'b') === '100%' && bar(on()[0]) === 'scaleX(0.996)' && txt(on()[0], '.um-r') === 'reinicia en 5 min');
  ok('the cell is inside the column and the feed leaves room for it', px(on()[0]).y + px(on()[0]).h <= 480 && px(box).h > 30 && px($('feed')).h < 285);
  ok('the cells sit under the counters and do not overlap', px(box).y >= px(document.querySelector('.pills')).y + px(document.querySelector('.pills')).h - .5);
  put(V({ usage: { age_min: 20, windows: [{ key: 'week', pct: 10, resets_min: 90 }] } }));
  ok('numbers older than 15 minutes fade', box.classList.contains('old'));
  put(V({ usage: { age_min: 14, windows: [{ key: 'week', pct: 10, resets_min: 90 }] } }));
  ok('and 14 minutes do not', !box.classList.contains('old'));
  put(V({ usage: { age_min: 0, windows: [{ key: 'week', pct: 10, resets_min: 90 }, { key: 'week', pct: 11, resets_min: 90 }, { key: 'week', pct: 12, resets_min: 90 },
                                         { key: 'week', pct: 13, resets_min: 90 }, { key: 'week', pct: 14, resets_min: 90 }] } }));
  ok('a fifth window is never drawn', on().length === 4);
  put(V({ usage: { age_min: 0, windows: [{ key: 'week_model', label: '<img src=x onerror=1>', pct: 'abc', resets_min: -3 }, { key: 'x', pct: 500, resets_min: 'zz' }] } }));
  ok('hostile values are only text and never break the meter', on().length === 2 && !box.querySelector('img') && txt(on()[0], 'b') === '0%'
    && txt(on()[1], 'b') === '100%' && txt(on()[0], '.um-n').indexOf('<img') >= 0, on().map(function (c) { return c.textContent; }).join(' / '));
  put(V({ usage: null }));
  ok('when the numbers stop, the meter goes and the foot comes back', on().length === 0 && !box.classList.contains('on')
    && !document.body.classList.contains('has-usage') && cs(document.querySelector('.foot')).display !== 'none');
  put(V({ usage: { age_min: 0, windows: [{ key: 'five_hour', pct: 10, resets_min: 60 }] } }));
  tap($('feed-list'));
  ok('a tap on the meter reaches nothing (no network call)', calls.length === 0, calls.length);
"""


@needs_chromium
def test_the_meter_draws_the_view_the_way_the_daemon_sends_it(tmp_path):
    assert_all(battery(tmp_path, HELPERS + METER_JS, query="demo=busy", budget=3000), 10)


def test_the_page_keeps_the_meter_to_text_and_transforms():
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("/* ---------------- medidor de uso")
    block = page[start:page.index("/* ---------------- avisos", start)]
    code = "\n".join(line.split("//")[0] for line in block.split("*/", 1)[1].splitlines())
    assert "innerHTML" not in code and "insertAdjacentHTML" not in code
    assert "style.transform" in code and "style.width" not in code and "style.height" not in code
    css_start = page.index("/* el medidor de uso del plan")
    css = page[css_start:page.index("/* la placa de Buddy", css_start)]
    assert "transition:transform" in css and "transition:width" not in css and "—" not in css
