"""State file: missing = empty, round trip, corrupt never overwritten, atomic writes."""

import json

import pytest

from freshness_monitor import state as state_module
from freshness_monitor.state import StateError, client_baselines, empty_state, load_state, save_state


def test_missing_state_is_empty(tmp_path):
    assert load_state(tmp_path / "state" / "baselines.json") == empty_state()


def test_round_trip(tmp_path):
    path = tmp_path / "state" / "baselines.json"
    data = empty_state()
    data["clients"]["demo"] = {"tables": {"main.t": {"count": 5, "recorded_at": "2026-11-30T21:00:00Z"}},
                               "files": {}}
    save_state(path, data)
    assert load_state(path) == data
    assert client_baselines(load_state(path), "demo")["tables"]["main.t"]["count"] == 5
    assert client_baselines(load_state(path), "other") == {"tables": {}, "files": {}}


@pytest.mark.parametrize("content", ["{broken", '{"version": 99, "clients": {}}', "[]"])
def test_unusable_state_is_an_error_and_left_unchanged(tmp_path, content):
    path = tmp_path / "baselines.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(StateError, match="left unchanged"):
        load_state(path)
    assert path.read_text(encoding="utf-8") == content


def test_failed_write_keeps_the_previous_state_and_leaves_no_temp_file(tmp_path, monkeypatch):
    path = tmp_path / "baselines.json"
    good = empty_state()
    good["clients"]["demo"] = {"tables": {}, "files": {}}
    save_state(path, good)

    def crash(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(state_module.json, "dump", crash)
    with pytest.raises(OSError, match="disk full"):
        save_state(path, empty_state())
    assert json.loads(path.read_text(encoding="utf-8")) == good
    assert [p.name for p in tmp_path.iterdir()] == ["baselines.json"]
