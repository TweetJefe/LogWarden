import json
import platform
import sys
import tomllib

import pytest

from desktop.scripts import build_bridge


@pytest.mark.parametrize(("system", "machine", "triple"), [
    ("win32", "AMD64", "x86_64-pc-windows-msvc"),
    ("linux", "x86_64", "x86_64-unknown-linux-gnu"),
    ("darwin", "arm64", "aarch64-apple-darwin"),
])
def test_native_bridge_target(monkeypatch, system, machine, triple):
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    monkeypatch.setenv("TAURI_ENV_TARGET_TRIPLE", triple)
    assert build_bridge.native_target() == triple
    monkeypatch.setenv("TAURI_ENV_TARGET_TRIPLE", "other")
    with pytest.raises(RuntimeError, match="target platform"):
        build_bridge.native_target()


def test_release_config_uses_versioned_native_bridge():
    release = json.loads((build_bridge.TAURI / "tauri.release.conf.json").read_text(encoding="utf-8"))
    package = json.loads((build_bridge.DESKTOP / "package.json").read_text(encoding="utf-8"))
    assert build_bridge.version() == package["version"]
    assert release["bundle"]["active"]
    assert release["bundle"]["externalBin"] == ["binaries/logwarden-bridge"]
    assert "build:bridge" in release["build"]["beforeBuildCommand"]


def test_reject_inconsistent_server_version(monkeypatch, tmp_path):
    project = tmp_path / "pyproject.toml"
    original = tomllib.loads((build_bridge.ROOT / project.name).read_text(encoding="utf-8"))
    project.write_text(f'[project]\nversion = "{original["project"]["version"]}-different"\n', encoding="utf-8")
    monkeypatch.setattr(build_bridge, "ROOT", tmp_path)
    with pytest.raises(RuntimeError, match="versions must match"):
        build_bridge.version()
