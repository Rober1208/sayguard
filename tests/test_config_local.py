"""local.yaml: merged over the base config, written only through update_local (docs/INTERFACES.md, section 2)."""
from __future__ import annotations

import threading
from pathlib import Path

import pytest
import yaml

from sayguard import config
from sayguard.config import (SettingsOff, apply_overrides, deep_merge, effective, load_config, read_local,
                             update_local)


@pytest.fixture
def base(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    monkeypatch.setenv("SAYGUARD_TEST_SECRETS", "1")
    p = tmp_path / "base.yaml"
    p.write_text(yaml.safe_dump({
        "local_file": "@work/state-base/local.yaml",
        "site_name": "Base",
        "detector": {"backend": "ultralytics", "conf": 0.25, "imgsz": 640},
        "cameras": [{"id": "cam01", "name": "Gate", "zone": "gate", "source": "@work/videos/cam01.mp4"}],
        "zones": {"gate": {"en": "Gate"}},
    }), encoding="utf-8")
    return p


def lf(tmp_path: Path) -> Path:
    return tmp_path / "state-base" / "local.yaml"


def test_without_local_yaml_the_base_is_used(base):
    cfg = load_config(base)
    assert cfg["site_name"] == "Base" and cfg["cameras"][0]["source"] == "@work/videos/cam01.mp4"
    assert read_local(cfg) == {} and "_local_error" not in cfg


def test_local_yaml_merges_mappings_and_replaces_lists(base, tmp_path):
    lf(tmp_path).parent.mkdir()
    lf(tmp_path).write_text("detector: {conf: 0.4}\ncameras: []\nzones: {yard: {en: Yard}}\n"
                            "local_file: '@work/elsewhere.yaml'\n", encoding="utf-8")
    cfg = load_config(base)
    assert cfg["detector"] == {"backend": "ultralytics", "conf": 0.4, "imgsz": 640}   # key by key
    assert cfg["cameras"] == []                                                      # a list replaces
    assert set(cfg["zones"]) == {"gate", "yard"}
    assert cfg["local_file"] == "@work/state-base/local.yaml"                        # never from local.yaml
    assert load_config(base, use_local=False)["cameras"][0]["id"] == "cam01"


def test_update_local_keeps_other_keys_and_their_order(base, tmp_path):
    cfg = load_config(base)
    update_local(cfg, lambda d: d.update(zeta=1, alpha={"b": 2, "a": 1}))
    update_local(cfg, lambda d: d["alpha"].update(c=3))
    text = lf(tmp_path).read_text(encoding="utf-8")
    assert list(yaml.safe_load(text)) == ["zeta", "alpha"] and list(yaml.safe_load(text)["alpha"]) == ["b", "a", "c"]
    update_local(cfg, lambda d: d.update(name="倉庫"))
    assert "倉庫" in lf(tmp_path).read_text(encoding="utf-8")                      # UTF-8, not escapes


def test_update_local_writes_nothing_when_fn_raises(base, tmp_path):
    cfg = load_config(base)
    update_local(cfg, lambda d: d.update(a=1))
    before = lf(tmp_path).read_bytes()

    def bad(d):
        d["a"] = 2
        raise ValueError("no")

    with pytest.raises(ValueError):
        update_local(cfg, bad)
    assert lf(tmp_path).read_bytes() == before


def test_update_local_without_local_file_is_settings_off(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    p = tmp_path / "plain.yaml"
    p.write_text("site_name: x\ncameras: []\n", encoding="utf-8")
    cfg = load_config(p)
    with pytest.raises(SettingsOff):
        update_local(cfg, lambda d: d.update(a=1))
    assert read_local(cfg) == {}


def test_update_local_retries_a_file_held_open(base, tmp_path, monkeypatch):
    cfg = load_config(base)
    update_local(cfg, lambda d: d.update(a=1))
    real, calls = config.os.replace, []

    def busy_twice(src, dst):
        calls.append(dst)
        if len(calls) <= 2:
            raise PermissionError(13, "in use by a scanner")
        return real(src, dst)

    monkeypatch.setattr(config.os, "replace", busy_twice)
    monkeypatch.setattr(config.time, "sleep", lambda s: None)
    update_local(cfg, lambda d: d.update(a=2))
    assert len(calls) == 3 and yaml.safe_load(lf(tmp_path).read_text(encoding="utf-8")) == {"a": 2}


def test_one_writer_at_a_time(base, tmp_path):
    cfg = load_config(base)
    update_local(cfg, lambda d: d.update(n=0))

    def bump(d):
        n = d["n"]
        threading.Event().wait(0.001)
        d["n"] = n + 1

    threads = [threading.Thread(target=lambda: [update_local(cfg, bump) for _ in range(10)]) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert read_local(cfg)["n"] == 40


@pytest.mark.parametrize("content", [b"cameras: [unclosed\n", b"- just\n- a list\n", b"\xff\xfe\x00bad"])
def test_an_unreadable_local_yaml_is_set_aside(base, tmp_path, content):
    lf(tmp_path).parent.mkdir()
    lf(tmp_path).write_bytes(content)
    cfg = load_config(base)
    assert cfg["cameras"][0]["id"] == "cam01"                  # the base config
    assert "set aside" in cfg["_local_error"]
    assert not lf(tmp_path).exists()
    bad = list(lf(tmp_path).parent.glob("local.yaml.bad-*"))
    assert len(bad) == 1 and bad[0].read_bytes() == content     # nothing the owner saved is lost


def test_effective_sees_a_write_at_once(base):
    cfg = load_config(base)
    assert "shifts" not in effective(cfg)
    update_local(cfg, lambda d: d.update(shifts=[{"id": "day", "start": "06:00", "end": "14:00"}]))
    assert effective(cfg)["shifts"][0]["id"] == "day"
    assert effective(cfg)["site_name"] == "Base"


def test_apply_overrides_and_deep_merge():
    cfg = {"detector": {"backend": "ultralytics", "conf": 0.25}}
    assert apply_overrides(cfg, {"detector.backend": "hailo", "a.b.c": 1}) is cfg
    assert cfg == {"detector": {"backend": "hailo", "conf": 0.25}, "a": {"b": {"c": 1}}}
    base = {"x": {"y": [1, 2], "z": 1}}
    out = deep_merge(base, {"x": {"y": [3]}})
    assert out == {"x": {"y": [3], "z": 1}} and base == {"x": {"y": [1, 2], "z": 1}}


def test_the_stage1_configs_load_as_before():
    """configs/site.yaml and configs/warehouse.yaml have no local_file: nothing is merged and every camera
    source stays exactly as written (files under @work)."""
    root = Path(config.ROOT) / "configs"
    for name in ("site.yaml", "warehouse.yaml"):
        raw = yaml.safe_load((root / name).read_text(encoding="utf-8"))
        cfg = load_config(root / name)
        assert "local_file" not in raw
        assert [c["source"] for c in cfg["cameras"]] == [c["source"] for c in raw["cameras"]]
        assert not any(c.get("needs_password") for c in cfg["cameras"])


def test_dev_local_is_site_yaml_plus_local_file():
    root = Path(config.ROOT) / "configs"
    site = yaml.safe_load((root / "site.yaml").read_text(encoding="utf-8"))
    dev = yaml.safe_load((root / "dev_local.yaml").read_text(encoding="utf-8"))
    assert dev.pop("local_file") == "@work/state-dev_local/local.yaml"
    for k in ("rules_file", "events_db", "snapshots_dir"):
        assert dev.pop(k).startswith("@work/state-dev_local/")
        site.pop(k)
    assert dev == site
