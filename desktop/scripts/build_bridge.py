import json
import os
import platform
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

DESKTOP = Path(__file__).resolve().parents[1]
ROOT = DESKTOP.parent
TAURI = DESKTOP / "src-tauri"


def native_target():
    arch = platform.machine().lower()
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(arch, arch)
    suffix = {"win32": "pc-windows-msvc", "linux": "unknown-linux-gnu", "darwin": "apple-darwin"}
    if sys.platform not in suffix or arch not in {"x86_64", "aarch64"}:
        raise RuntimeError("Build on a supported 64-bit Windows, Linux or macOS host")
    target = f"{arch}-{suffix[sys.platform]}"
    if os.environ.get("TAURI_ENV_TARGET_TRIPLE", target) != target:
        raise RuntimeError("Build the Python bridge on the target platform")
    return target


def version():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    package = json.loads((DESKTOP / "package.json").read_text(encoding="utf-8"))
    cargo = tomllib.loads((TAURI / "Cargo.toml").read_text(encoding="utf-8"))["package"]
    if not project["version"] == package["version"] == cargo["version"]:
        raise RuntimeError("Python, desktop and Cargo versions must match")
    return project["version"]


def verify(binary, release):
    with tempfile.TemporaryDirectory() as directory:
        env = dict(os.environ, HOME=directory, USERPROFILE=directory)
        for key in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
            env.pop(key, None)

        def run(*args, data=b""):
            return subprocess.run(
                [binary, *args], input=data, cwd=directory, env=env, check=True, timeout=90,
                stdout=subprocess.PIPE,
            ).stdout

        if json.loads(run("--check-bundle")) != release:
            raise RuntimeError("The embedded deployment archive differs from the server sources")
        profile = {"kind": "direct", "name": "Local", "address": "http://127.0.0.1:8000"}
        requests = [{"action": "session"}, {"action": "save", "server": profile}, {"action": "servers"}]
        data = b"".join(json.dumps(item).encode() + b"\n" for item in requests)
        session, saved, servers = map(json.loads, run(data=data).splitlines())
        if session != {"result": None} or servers != {"result": [saved["result"]]}:
            raise RuntimeError("The packaged bridge failed its offline check")


def build():
    import PyInstaller.__main__

    sys.path.insert(0, str(ROOT))
    from logwarden.deployment.bundle import _sources, build_bundle

    target = native_target()
    release = build_bundle(version()).release.model_dump(mode="json")
    suffix = ".exe" if sys.platform == "win32" else ""
    output = TAURI / "binaries" / f"logwarden-bridge-{target}{suffix}"
    output.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        work = Path(directory)
        data = []
        for name in _sources(ROOT):
            data.extend(["--add-data", f"{ROOT / name}{os.pathsep}{Path(name).parent.as_posix()}"])
        PyInstaller.__main__.run([
            "--collect-submodules", "asyncssh", "--onefile", "--console", "--noupx", "--log-level", "WARN",
            "--name", "logwarden-bridge", "--paths", str(ROOT),
            "--distpath", str(work), "--workpath", str(work / "build"), "--specpath", str(work),
            *data, str(DESKTOP / "scripts" / "bridge_entry.py"),
        ])
        binary = work / f"logwarden-bridge{suffix}"
        verify(binary, release)
        binary.replace(output)
    print(f"Verified {output.name} with {release['file_count']} server files")


if __name__ == "__main__":
    build()
