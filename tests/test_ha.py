"""The permission light (buddy_ha.py): ha.json, when the webhook fires and with what, the night rule, failures that never
reach the broker, the real HTTP request against a local server (no redirects followed), and the wiring in buddy.py.

The webhook id is a secret: a marker planted in it must never reach a log, a printed line or a repr."""
import asyncio
import http.server
import json
import logging
import os
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import buddy  # noqa: E402
import buddy_ha  # noqa: E402
from buddy_core import Approval, ApprovalBroker  # noqa: E402
from buddy_ha import HaConfig, PermissionLight, load_config, parse_config, post_webhook, start_light  # noqa: E402

SECRET = "MARCA-SECRETA-webhook-4f9a2c"
URL = f"http://192.0.2.10:8123/api/webhook/{SECRET}"


def ask(broker, approval_id="h1", source="hermes"):
    got = []
    broker.submit(Approval(id=approval_id, tool="Bash", hint="ls", source=source), got.append)
    return got


class Recorder:
    """Stands in for the HTTP request: records (url, payload) and answers `status` (or raises `error`)."""

    def __init__(self, status=200, error=None):
        self.calls = []
        self.status = status
        self.error = error

    def __call__(self, url, payload):
        self.calls.append((url, dict(payload)))
        if self.error is not None:
            raise self.error
        return self.status

    @property
    def states(self):
        return [p["estado"] for _, p in self.calls]


async def settle(light):
    for _ in range(50):
        await asyncio.sleep(0.01)
        if light._task is None or light._task.done():
            return
    raise AssertionError("the light never finished sending")


def run(coro):
    return asyncio.run(coro)


# --- ha.json ------------------------------------------------------------------------------------


def test_a_full_config_parses():
    config = parse_config({"webhook": URL, "light": "light.escritorio", "night": True})
    assert config == HaConfig(webhook=URL, light="light.escritorio", night=True)
    assert config.host == "192.0.2.10:8123"


def test_light_and_night_are_optional_and_night_defaults_to_no():
    config = parse_config({"webhook": URL})
    assert config.light == "" and config.night is False
    assert parse_config({"webhook": URL, "light": None}).light == ""


@pytest.mark.parametrize("data,words", [
    ([], "objeto JSON"),
    ({}, "falta webhook"),
    ({"webhook": ""}, "falta webhook"),
    ({"webhook": 5}, "falta webhook"),
    ({"webhook": "ftp://ha/api/webhook/" + "a" * 20}, "http"),
    ({"webhook": "http:///api/webhook/" + "a" * 20}, "host"),
    ({"webhook": "http://ha:8123/api/states/" + "a" * 20}, "/api/webhook/"),
    ({"webhook": "http://ha:8123/api/webhook/corto"}, "al menos"),
    ({"webhook": "http://ha:8123/api/webhook/" + "a" * 20 + "/x"}, "letras"),
    ({"webhook": "http://ha:8123/api/webhook/" + "a" * 20 + "?x=1"}, "consulta"),
    ({"webhook": "http://yo:clave@ha:8123/api/webhook/" + "a" * 20}, "usuario"),
    ({"webhook": URL, "light": "switch.cafetera"}, "entity_id"),
    ({"webhook": URL, "light": "light.Sala Grande"}, "entity_id"),
    ({"webhook": URL, "night": "no"}, "true o false"),
    ({"webhook": URL, "token": "x"}, "no conozco token"),
])
def test_a_wrong_config_is_refused_in_words_that_never_carry_the_id(data, words):
    with pytest.raises(ValueError) as caught:
        parse_config(data)
    assert words in str(caught.value)
    assert SECRET not in str(caught.value)


def test_the_repr_never_shows_the_id():
    config = parse_config({"webhook": URL, "light": "light.escritorio"})
    assert SECRET not in repr(config) and SECRET not in str(config)


def write(path, data, mode=0o600):
    path.write_text(json.dumps(data) if not isinstance(data, str) else data)
    os.chmod(path, mode)
    return path


def test_load_off_reads_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    write(tmp_path / "ha.json", {"webhook": URL})
    assert load_config("off") == (None, "", "")


def test_load_auto_without_a_file_is_silently_off(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert load_config("auto") == (None, "", "")


def test_load_auto_reads_the_default_file(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "claude-buddy").mkdir()
    write(tmp_path / "claude-buddy" / "ha.json", {"webhook": URL, "light": "light.escritorio"})
    config, complaint, _ = load_config("auto")
    assert config.light == "light.escritorio" and complaint == ""


def test_a_named_file_that_is_missing_is_a_warning(tmp_path):
    config, complaint, style = load_config(str(tmp_path / "nada.json"))
    assert config is None and "no existe" in complaint and style == "33"


def test_broken_json_and_a_wrong_config_are_warnings_without_the_id(tmp_path):
    config, complaint, _ = load_config(str(write(tmp_path / "a.json", '{"webhook": "%s",' % URL)))
    assert config is None and "JSON" in complaint and SECRET not in complaint
    config, complaint, _ = load_config(str(write(tmp_path / "b.json", {"webhook": URL, "light": "switch.x"})))
    assert config is None and "entity_id" in complaint and SECRET not in complaint


def test_a_file_others_can_read_works_with_a_warning(tmp_path):
    path = write(tmp_path / "ha.json", {"webhook": URL}, mode=0o644)
    config, complaint, style = load_config(str(path))
    assert config is not None and "chmod 600" in complaint and style == "33"
    assert SECRET not in complaint


# --- when it fires ------------------------------------------------------------------------------


def test_the_first_permission_asks_and_an_empty_queue_says_done():
    async def body():
        broker, post = ApprovalBroker(), Recorder()
        light = PermissionLight(parse_config({"webhook": URL, "light": "light.escritorio"}), post=post)
        light.attach(broker)
        ask(broker, "h1")
        await settle(light)
        ask(broker, "h2")  # a second one while the first waits: no new blink
        await settle(light)
        broker.decide("hermes:h1", "once")
        await settle(light)
        assert post.states == ["pide"]
        broker.decide("hermes:h2", "deny")
        await settle(light)
        light.close()
        return post
    post = run(body())
    assert post.states == ["pide", "listo"]
    assert post.calls[0] == (URL, {"estado": "pide", "pendientes": 1, "luz": "light.escritorio"})
    assert post.calls[1] == (URL, {"estado": "listo", "pendientes": 0, "luz": "light.escritorio"})


def test_without_a_light_the_payload_leaves_luz_out():
    async def body():
        broker, post = ApprovalBroker(), Recorder()
        light = PermissionLight(parse_config({"webhook": URL}), post=post)
        light.attach(broker)
        ask(broker)
        await settle(light)
        return post
    assert run(body()).calls[0][1] == {"estado": "pide", "pendientes": 1}


def test_a_withdrawn_permission_counts_as_done():
    async def body():
        broker, post = ApprovalBroker(), Recorder()
        light = PermissionLight(parse_config({"webhook": URL}), post=post)
        light.attach(broker)
        ask(broker, "h1")
        await settle(light)
        broker.withdraw("hermes", "h1")
        await settle(light)
        return post
    assert run(body()).states == ["pide", "listo"]


def test_a_permission_that_comes_and_goes_at_once_sends_nothing():
    async def body():
        broker, post = ApprovalBroker(), Recorder()
        light = PermissionLight(parse_config({"webhook": URL}), post=post)
        light.attach(broker)
        ask(broker, "h1")
        broker.decide("hermes:h1", "once")
        await settle(light)
        return post
    assert run(body()).calls == []


def test_a_permission_already_waiting_when_it_attaches_blinks():
    async def body():
        broker, post = ApprovalBroker(), Recorder()
        ask(broker)
        light = PermissionLight(parse_config({"webhook": URL}), post=post)
        light.attach(broker)
        await settle(light)
        return post
    assert run(body()).states == ["pide"]


def test_close_stops_listening():
    async def body():
        broker, post = ApprovalBroker(), Recorder()
        light = PermissionLight(parse_config({"webhook": URL}), post=post)
        light.attach(broker)
        light.close()
        ask(broker)
        await asyncio.sleep(0.05)
        return post
    assert run(body()).calls == []


# --- night --------------------------------------------------------------------------------------


def test_at_night_it_stays_dark_by_default_and_says_so_once():
    async def body():
        broker, post, said = ApprovalBroker(), Recorder(), []
        light = PermissionLight(parse_config({"webhook": URL}), post=post, is_night=lambda: True, notice=said.append)
        light.attach(broker)
        ask(broker, "h1")
        ask(broker, "h2")
        await settle(light)
        broker.decide("hermes:h1", "once")
        broker.decide("hermes:h2", "once")
        await settle(light)
        return post, said
    post, said = run(body())
    assert post.calls == []  # no blink, so no "listo" either
    assert said == ["luz: es de noche, no parpadea"]


def test_a_permission_that_started_at_night_stays_dark_when_the_night_ends():
    async def body():
        night = [True]
        broker, post = ApprovalBroker(), Recorder()
        light = PermissionLight(parse_config({"webhook": URL}), post=post, is_night=lambda: night[0])
        light.attach(broker)
        ask(broker, "h1")
        night[0] = False
        ask(broker, "h2")  # the queue was never empty: it is still the night's run
        await settle(light)
        assert post.calls == []
        broker.decide("hermes:h1", "once")
        broker.decide("hermes:h2", "once")
        ask(broker, "h3")  # a new run, by day
        await settle(light)
        return post
    assert run(body()).states == ["pide"]


def test_with_night_true_it_blinks_at_night():
    async def body():
        broker, post = ApprovalBroker(), Recorder()
        light = PermissionLight(parse_config({"webhook": URL, "night": True}), post=post, is_night=lambda: True)
        light.attach(broker)
        ask(broker)
        await settle(light)
        return post
    assert run(body()).states == ["pide"]


def test_a_broken_clock_counts_as_day_and_never_breaks_the_broker():
    def boom():
        raise RuntimeError("clock")

    async def body():
        broker, post = ApprovalBroker(), Recorder()
        light = PermissionLight(parse_config({"webhook": URL}), post=post, is_night=boom)
        light.attach(broker)
        ask(broker)
        await settle(light)
        return broker, post
    broker, post = run(body())
    assert post.states == ["pide"] and len(broker.pending()) == 1


# --- failures -----------------------------------------------------------------------------------


def test_a_dead_home_assistant_never_touches_the_approval(caplog):
    async def body():
        broker, post, said = ApprovalBroker(), Recorder(error=TimeoutError("timed out")), []
        light = PermissionLight(parse_config({"webhook": URL}), post=post, notice=said.append)
        light.attach(broker)
        got = ask(broker)
        await settle(light)
        assert broker.decide("hermes:h1", "once")
        await settle(light)
        return post, said, got
    with caplog.at_level(logging.DEBUG):
        post, said, got = run(body())
    assert got == ["once"]
    assert post.states == ["pide", "listo"]  # one try each, no retries
    assert said == ["luz: Home Assistant en 192.0.2.10:8123 no contestó (TimeoutError)"]  # said once, not per failure
    assert all(SECRET not in r.getMessage() for r in caplog.records)


def test_an_error_status_is_said_once_and_a_recovery_too():
    async def body():
        broker, post, said = ApprovalBroker(), Recorder(status=404), []
        light = PermissionLight(parse_config({"webhook": URL}), post=post, notice=said.append)
        light.attach(broker)
        ask(broker, "h1")
        await settle(light)
        broker.decide("hermes:h1", "once")
        await settle(light)
        post.status = 200
        ask(broker, "h2")
        await settle(light)
        return said
    assert run(body()) == ["luz: Home Assistant en 192.0.2.10:8123 contestó 404",
                           "luz: Home Assistant en 192.0.2.10:8123 contesta de nuevo"]


# --- the real request ---------------------------------------------------------------------------


class Hook(http.server.BaseHTTPRequestHandler):
    seen = []
    answer = 200
    location = None

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        Hook.seen.append((self.path, self.headers.get("Content-Type"), json.loads(self.rfile.read(length))))
        self.send_response(Hook.answer)
        if Hook.location:
            self.send_header("Location", Hook.location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def ha_server():
    Hook.seen, Hook.answer, Hook.location = [], 200, None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hook)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_post_webhook_sends_json(ha_server):
    status = post_webhook(f"{ha_server}/api/webhook/{SECRET}", {"estado": "pide", "pendientes": 1})
    assert status == 200
    assert Hook.seen == [(f"/api/webhook/{SECRET}", "application/json", {"estado": "pide", "pendientes": 1})]


def test_post_webhook_never_follows_a_redirect(ha_server):
    Hook.answer, Hook.location = 307, f"{ha_server}/otro-lado"
    assert post_webhook(f"{ha_server}/api/webhook/{SECRET}", {"estado": "pide"}) == 307
    assert [path for path, _, _ in Hook.seen] == [f"/api/webhook/{SECRET}"]


def test_post_webhook_ignores_proxies_from_the_environment(ha_server, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    assert post_webhook(f"{ha_server}/api/webhook/{SECRET}", {"estado": "pide"}) == 200


def test_post_webhook_gives_up_fast_when_nobody_answers():
    with pytest.raises(OSError):
        post_webhook(f"http://127.0.0.1:9/api/webhook/{SECRET}", {"estado": "pide"}, timeout=0.5)


def test_the_light_reaches_a_real_server(ha_server):
    async def body():
        broker = ApprovalBroker()
        light = PermissionLight(parse_config({"webhook": f"{ha_server}/api/webhook/{SECRET}", "light": "light.escritorio"}))
        light.attach(broker)
        ask(broker)
        await settle(light)
        broker.decide("hermes:h1", "once")
        await settle(light)
    run(body())
    assert [body["estado"] for _, _, body in Hook.seen] == ["pide", "listo"]


# --- wiring -------------------------------------------------------------------------------------


def test_the_flag():
    assert buddy.parse_args([]).ha is None
    assert buddy.parse_args(["--ha", "OFF"]).ha == "off"
    assert buddy.parse_args(["--ha", "~/ha.json"]).ha == "~/ha.json"
    with pytest.raises(SystemExit):
        buddy.parse_args(["--ha", " "])


def test_start_light_says_what_it_does_without_the_id(tmp_path):
    path = write(tmp_path / "ha.json", {"webhook": URL, "light": "light.escritorio"})
    lines = []

    async def body():
        broker = ApprovalBroker()
        light = start_light(str(path), (23 * 3600, 7 * 3600), broker, lambda window: False,
                            lambda text, style="": lines.append(text))
        assert light is not None
        light.close()
    run(body())
    assert lines == ["Luz de permiso: Home Assistant en 192.0.2.10:8123, luz light.escritorio, parpadea menos de noche (23:00-07:00)"]
    assert all(SECRET not in line for line in lines)


def test_start_light_off_and_broken(tmp_path):
    lines = []
    say = lambda text, style="": lines.append(text)  # noqa: E731
    assert start_light("off", None, ApprovalBroker(), lambda w: False, say) is None
    assert lines == []
    assert start_light(str(tmp_path / "nada.json"), None, ApprovalBroker(), lambda w: False, say) is None
    assert len(lines) == 1 and lines[0].startswith("Luz apagada")


def test_the_hub_answers_the_window_on_its_clock(tmp_path):
    from buddy_ui import UIHub
    hub = UIHub(system_time=lambda: 23.5 * 3600)
    assert hub.in_window((23 * 3600, 7 * 3600)) is True
    assert hub.in_window((8 * 3600, 20 * 3600)) is False
    assert hub.in_window(None) is False


def test_the_demo_story_blinks_once_for_its_permission_and_says_done(tmp_path):
    """buddy.py demo --ha is how the light is tried at home: its scripted permission must fire pide, then listo."""
    import buddy_demo
    from buddy_core import BuddyCore
    from buddy_ui import UIHub

    async def body():
        core = BuddyCore(tmp_path / "state", lambda data: None, broker=ApprovalBroker())
        hub = UIHub(lang="en")
        hub.bind(core, buddy_demo.Radio())
        demo = buddy_demo.Demo(core, hub, "en", started=0.0)
        post = Recorder()
        light = PermissionLight(parse_config({"webhook": URL, "light": "light.escritorio"}), post=post)
        light.attach(core.broker)
        for second in range(0, buddy_demo.PERMISSION_UNTIL_S + 2):
            demo.step(float(second))
            await settle(light)
        light.close()
        hub.close()
        hub.unbind()
        core.close()
        return post
    assert run(body()).states == ["pide", "listo"]


def test_the_demo_takes_the_flag_and_leaves_the_light_off_without_it():
    assert buddy.parse_args(["demo"]).ha is None
    assert buddy.parse_args(["demo", "--ha", "auto"]).ha == "auto"
