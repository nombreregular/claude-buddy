"""The desk panel (buddy_desk.py): its file, the buttons, POST /desk on the screen server, view.desk and the CLI flag.

Nothing here talks to a real Home Assistant: the panel's `post` is a stand-in that records what would be sent, and one test
points a real panel at a local HTTP server to check the wire (JSON body, no redirects followed)."""
import asyncio
import http.server as hserver
import json
import logging
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import buddy  # noqa: E402
import buddy_desk  # noqa: E402
from buddy_desk import BUTTONS, COOLDOWN_S, SHOW_S, DeskConfig, DeskPanel, load_config, parse_config  # noqa: E402
from buddy_ui import DESK_RATE_MAX  # noqa: E402
from test_ui import Rig, run, serving  # noqa: E402
from ui_client import http  # noqa: E402

SECRET_ID = "desk-SECRET-id-0123456789abcdef"
WEBHOOK = f"http://192.168.1.20:8123/api/webhook/{SECRET_ID}"


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path / "state")


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Post:
    """Records every request; answers `status`, or raises `error` when set."""

    def __init__(self, status=200, error=None):
        self.status, self.error, self.calls = status, error, []

    def __call__(self, url, payload):
        self.calls.append((url, payload))
        if self.error is not None:
            raise self.error
        return self.status


def panel(post=None, clock=None, buttons=BUTTONS, notice=None):
    return DeskPanel(DeskConfig(webhook=WEBHOOK, buttons=tuple(buttons)), post=post or Post(), clock=clock or Clock(),
                     notice=notice)


async def settle(p):
    for _ in range(50):
        if not p._tasks:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the request never finished")


# --- the file ------------------------------------------------------------------------------


def test_a_good_file_gives_the_webhook_and_all_buttons_by_default():
    config = parse_config({"webhook": WEBHOOK})
    assert config.webhook == WEBHOOK and config.buttons == BUTTONS
    assert parse_config({"webhook": WEBHOOK, "buttons": ["monitor_mac", "prender_pc"]}).buttons == ("monitor_mac", "prender_pc")


def test_the_secret_id_never_shows_in_the_config_repr_or_its_host():
    config = parse_config({"webhook": WEBHOOK})
    assert SECRET_ID not in repr(config) and config.host == "192.168.1.20:8123"


@pytest.mark.parametrize("data", [
    [], "x", {}, {"webhook": ""}, {"webhook": WEBHOOK, "extra": 1},
    {"webhook": "ftp://h/api/webhook/" + SECRET_ID}, {"webhook": "http:///api/webhook/" + SECRET_ID},
    {"webhook": "http://u:p@h/api/webhook/" + SECRET_ID}, {"webhook": WEBHOOK + "?a=1"}, {"webhook": WEBHOOK + "#f"},
    {"webhook": "http://h/api/services/light/turn_on"}, {"webhook": "http://h/api/webhook/short"},
    {"webhook": "http://h/api/webhook/has space and more chars"},
    {"webhook": WEBHOOK, "buttons": []}, {"webhook": WEBHOOK, "buttons": "prender_pc"},
    {"webhook": WEBHOOK, "buttons": ["apagar_casa"]}, {"webhook": WEBHOOK, "buttons": ["prender_pc", "prender_pc"]},
    {"webhook": WEBHOOK, "buttons": [1]},
])
def test_a_wrong_file_is_refused_without_ever_quoting_the_id(data):
    with pytest.raises(ValueError) as caught:
        parse_config(data)
    assert SECRET_ID not in str(caught.value)


def test_auto_without_a_file_is_silently_off_and_off_never_reads(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert load_config("auto") == (None, "", "")
    (tmp_path / "claude-buddy").mkdir()
    (tmp_path / "claude-buddy" / "desk.json").write_text(json.dumps({"webhook": WEBHOOK}))
    assert load_config("off") == (None, "", "")
    config, complaint, _ = load_config("auto")
    assert config is not None and "chmod 600" in complaint  # the default umask leaves it readable: a warning, not a stop
    (tmp_path / "claude-buddy" / "desk.json").chmod(0o600)
    assert load_config("auto")[1] == ""


def test_a_named_file_that_is_missing_or_broken_is_one_complaint_and_no_panel(tmp_path):
    config, complaint, style = load_config(str(tmp_path / "nope.json"))
    assert config is None and "no existe" in complaint and style == "33"
    bad = tmp_path / "bad.json"
    bad.write_text("{nope")
    assert load_config(str(bad))[0] is None and "JSON" in load_config(str(bad))[1]
    bad.write_text(json.dumps({"webhook": "http://h/api/webhook/x"}))
    config, complaint, _ = load_config(str(bad))
    assert config is None and "contraseña" in complaint


# --- the panel --------------------------------------------------------------------------------


def test_a_tap_sends_only_the_button_name_and_the_view_says_how_it_went():
    async def scenario():
        post, clock = Post(), Clock()
        p = panel(post, clock)
        heard = []
        p.subscribe(lambda: heard.append(p.view()["last"]))
        assert p.view() == {"buttons": list(BUTTONS), "last": None}
        assert p.press("prender_pc") == "sending"
        assert p.view()["last"] == {"button": "prender_pc", "state": "sending", "age": 0}
        await settle(p)
        assert post.calls == [(WEBHOOK, {"accion": "prender_pc"})]
        assert p.view()["last"]["state"] == "sent" and heard[-1]["state"] == "sent"
        clock.t += SHOW_S + 0.1
        assert p.view()["last"] is None  # the outcome fades; the buttons stay

    run(scenario)


def test_the_same_button_again_inside_the_cooldown_is_a_bounce_and_another_button_is_not():
    async def scenario():
        post, clock = Post(), Clock()
        p = panel(post, clock)
        assert p.press("monitor_pc") == "sending"
        assert p.press("monitor_pc") == "busy"
        assert p.press("monitor_mac") == "sending"
        await settle(p)
        clock.t += COOLDOWN_S
        assert p.press("monitor_pc") == "sending"
        await settle(p)
        assert [c[1]["accion"] for c in post.calls] == ["monitor_pc", "monitor_mac", "monitor_pc"]

    run(scenario)


def test_a_button_the_file_did_not_turn_on_is_refused_and_nothing_is_sent():
    async def scenario():
        post = Post()
        p = panel(post, buttons=["monitor_mac"])
        for name in ("prender_pc", "apagar_casa", "", "__proto__"):
            with pytest.raises(ValueError):
                p.press(name)
        assert post.calls == []

    run(scenario)


def test_home_assistant_down_or_saying_no_is_failed_and_one_line_until_it_answers_again():
    async def scenario():
        said = []
        post, clock = Post(error=OSError("refused")), Clock()
        p = panel(post, clock, notice=said.append)
        p.press("prender_pc")
        await settle(p)
        assert p.view()["last"]["state"] == "failed"
        clock.t += COOLDOWN_S
        p.press("prender_pc")
        await settle(p)
        assert len(said) == 1 and "no contestó" in said[0] and SECRET_ID not in said[0]
        post.error, post.status = None, 500
        p.press("monitor_pc")
        await settle(p)
        assert p.view()["last"]["state"] == "failed" and len(said) == 1  # still failing: no new line
        post.status = 200
        p.press("monitor_mac")
        await settle(p)
        assert p.view()["last"]["state"] == "sent" and "de nuevo" in said[-1]

    run(scenario)


def test_the_outcome_of_an_older_tap_never_overwrites_a_newer_one():
    async def scenario():
        gate = threading.Event()

        def slow(url, payload):
            if payload["accion"] == "prender_pc":
                gate.wait(2)
            return 200

        p = DeskPanel(DeskConfig(webhook=WEBHOOK), post=slow, clock=Clock())
        p.press("prender_pc")
        p._clock.t += 1
        p.press("monitor_pc")
        await asyncio.sleep(0.05)
        assert p.view()["last"]["button"] == "monitor_pc"
        gate.set()
        await settle(p)
        assert p.view()["last"]["button"] == "monitor_pc"

    run(scenario)


class _Hook(hserver.BaseHTTPRequestHandler):
    got = []

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        _Hook.got.append((self.path, self.headers["Content-Type"], json.loads(body)))
        if self.path.endswith("redirect-me-0123456789"):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/elsewhere")
        else:
            self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def test_the_real_request_is_a_json_post_and_a_redirect_is_not_followed():
    server = hserver.HTTPServer(("127.0.0.1", 0), _Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_port}/api/webhook/"
        _Hook.got.clear()
        assert buddy_desk.post_webhook(base + "good-id-0123456789", {"accion": "monitor_pc"}) == 200
        assert buddy_desk.post_webhook(base + "redirect-me-0123456789", {"accion": "monitor_mac"}) == 302
        assert [g[2] for g in _Hook.got] == [{"accion": "monitor_pc"}, {"accion": "monitor_mac"}]
        assert all(g[1] == "application/json" for g in _Hook.got)
    finally:
        server.shutdown()


# --- the screen: view.desk and POST /desk ----------------------------------------------------------


def desk_request(server, button, **kw):
    headers = {"Content-Type": "application/json", "X-Buddy-Token": server.token, **kw.pop("headers", {})}
    body = kw.pop("body", json.dumps({"button": button}).encode())
    return http(server, "POST", "/desk", headers=headers, body=body, **kw)


def test_without_a_panel_the_view_says_null_and_post_desk_is_404(rig):
    assert rig.view()["desk"] is None

    async def scenario():
        async with serving(rig) as server:
            assert (await desk_request(server, "prender_pc"))[0] == 404

    run(scenario)


def test_a_tap_on_the_screen_reaches_the_panel_and_the_view(rig):
    async def scenario():
        post = Post()
        p = panel(post)
        rig.hub.attach_desk(p)
        async with serving(rig) as server:
            status, _, body = await desk_request(server, "monitor_pc")
            assert status == 200 and json.loads(body) == {"ok": True, "state": "sending"}
            assert json.loads((await desk_request(server, "monitor_pc"))[2]) == {"ok": True, "state": "busy"}
            await settle(p)
            assert rig.view()["desk"]["last"]["state"] == "sent"
            assert rig.view()["desk"]["buttons"] == list(BUTTONS)
        assert post.calls == [(WEBHOOK, {"accion": "monitor_pc"})]
        assert rig.core.broker.pending() == []  # nothing about permissions moved

    run(scenario)


def test_post_desk_keeps_the_rules_of_the_other_screen_routes(rig):
    async def scenario():
        post = Post()
        rig.hub.attach_desk(panel(post))
        async with serving(rig) as server:
            assert (await desk_request(server, "prender_pc", headers={"X-Buddy-Token": "wrong"}))[0] == 403
            assert (await desk_request(server, "prender_pc", headers={"Content-Type": "text/plain"}))[0] == 415
            assert (await desk_request(server, "prender_pc", host="evil.example:8765"))[0] == 403
            assert (await desk_request(server, "prender_pc", headers={"Origin": "http://evil.example"}))[0] == 403
            assert (await desk_request(server, "prender_pc", body=b"{nope"))[0] == 400
            assert (await desk_request(server, "x", body=json.dumps({"button": 3}).encode()))[0] == 400
            assert (await desk_request(server, "apagar_casa"))[0] == 400
            assert (await http(server, "GET", "/desk"))[0] == 405
        assert post.calls == []

    run(scenario)


def test_post_desk_has_its_own_budget(rig):
    async def scenario():
        rig.hub.attach_desk(panel(Post(), buttons=BUTTONS))
        async with serving(rig) as server:
            codes = [(await desk_request(server, BUTTONS[i % 3]))[0] for i in range(DESK_RATE_MAX + 1)]
            assert codes[:DESK_RATE_MAX] == [200] * DESK_RATE_MAX and codes[-1] == 429

    run(scenario)


# --- the CLI -----------------------------------------------------------------------------------


def test_the_flag_takes_auto_off_or_a_file():
    assert buddy.parse_args(["--desk", "OFF"]).desk == "off"
    assert buddy.parse_args(["--desk", "~/d.json"]).desk == "~/d.json"
    assert buddy.parse_args([]).desk is None
    with pytest.raises(SystemExit):
        buddy.parse_args(["--desk", " "])


def test_start_desk_says_the_host_and_never_the_url(tmp_path, caplog):
    f = tmp_path / "desk.json"
    f.write_text(json.dumps({"webhook": WEBHOOK, "buttons": ["monitor_mac"]}))
    f.chmod(0o600)
    said = []
    caplog.set_level(logging.DEBUG)
    p = buddy_desk.start_desk(str(f), lambda text, style="": said.append(text))
    assert p is not None and p.config.buttons == ("monitor_mac",)
    assert said == ["Escritorio: Home Assistant en 192.168.1.20:8123, botones monitor_mac"]
    assert SECRET_ID not in caplog.text
