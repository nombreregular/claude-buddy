"""Shared for every test: the daemons the tests start must never reach the owner's Home Assistant.

`--ha auto` (the default) reads ~/.config/claude-buddy/ha.json: on a Pi where the permission light is set up, every
permission a test puts in the queue would blink the real bulb. Pointing XDG_CONFIG_HOME at an empty folder (inherited by
the subprocesses the tests start) keeps that file out of reach; tests/test_ha.py sets its own when it needs one."""
import pytest


@pytest.fixture(autouse=True)
def no_home_assistant(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("xdg-config")))
