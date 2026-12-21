import hashlib
import io
import os
import tarfile
import tomllib

import pytest

from logwarden.deployment.bundle import (
    REQUIRED_MODULES,
    ROOT_FILES,
    SOURCE_ROOT,
    BundleError,
    build_bundle,
)


@pytest.fixture
def sources(tmp_path):
    for name in (*ROOT_FILES, *REQUIRED_MODULES, "logwarden/workers/__init__.py", "migrations/versions/abc_init.py"):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"fixture")
    (tmp_path / "pyproject.toml").write_text('[project]\nname="logwarden"\nversion="1.0"\n')
    (tmp_path / "compose.yaml").write_bytes((SOURCE_ROOT / "compose.yaml").read_bytes())
    return tmp_path


def test_server_bundle_matches_build_inputs_and_requires_server_secrets():
    version = tomllib.loads((SOURCE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    bundle = build_bundle("v" + version)
    assert bundle.release.sha256 == hashlib.sha256(bundle.content).hexdigest()
    assert bundle.release.size_bytes == len(bundle.content)
    assert "content=" not in repr(bundle)
    with tarfile.open(fileobj=io.BytesIO(bundle.content), mode="r:gz") as archive:
        names = archive.getnames()
        assert len(names) == bundle.release.file_count
        assert names == sorted(set(names))
        assert set(ROOT_FILES) | REQUIRED_MODULES <= set(names)
        for directory in ("api", "providers", "incidents", "investigations", "workers"):
            assert f"logwarden/{directory}/__init__.py" in names
        assert {path.relative_to(SOURCE_ROOT).as_posix() for path in (SOURCE_ROOT / "migrations/versions").glob("*.py")} <= set(names)
        assert all(m.isfile() and m.mode == 0o644 and m.mtime == 0 for m in archive)
        assert not any(name.startswith(("logwarden/desktop/", "logwarden/deployment/")) for name in names)
        compose = archive.extractfile("compose.yaml").read().decode()
        assert compose.count("${LOGWARDEN_POSTGRES_PASSWORD:?") == 2
        assert "${JWT_SECRET_KEY:?" in compose and compose.count("${PROVIDER_ENCRYPTION_KEY:?") == 2
        assert ":-logwarden" not in compose and "../../data/git-sources" in compose


def test_unrelated_files_and_timestamps_do_not_affect_archive(sources):
    first = build_bundle("1.0", root=sources)
    for name in (
        ".env", ".git/config", "private.key", "data/logs/test.jsonl", "tests/test.py", "docs/manual.md",
        "logwarden/.env.py", "logwarden/__pycache__/x.py", "logwarden/desktop/main.py",
        "logwarden/deployment/secrets.py", "logwarden/data/local.py", "migrations/versions/private.env",
    ):
        path = sources / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("unrelated")
    os.utime(sources / "Dockerfile", (1_700_000_000, 1_700_000_000))
    assert build_bundle("1.0", root=sources) == first
    (sources / "logwarden/main.py").write_text("new content")
    assert build_bundle("1.0", root=sources).release.sha256 != first.release.sha256


@pytest.mark.parametrize("name", ["uv.lock", "logwarden/main.py", "migrations/versions/abc_init.py", "Dockerfile"])
def test_missing_input_aborts_without_local_path(sources, name):
    (sources / name).unlink()
    with pytest.raises(BundleError) as error:
        build_bundle("1.0", root=sources)
    assert str(sources) not in str(error.value)


def test_refuse_hard_links_and_unrecognized_compose_template(sources):
    (sources / "logwarden/local.py").hardlink_to(sources / "Dockerfile")
    with pytest.raises(BundleError):
        build_bundle("v1.0", root=sources)
    (sources / "logwarden/local.py").unlink()
    (sources / "compose.yaml").write_bytes(b"services: {}")
    with pytest.raises(BundleError):
        build_bundle("v1.0", root=sources)


def test_reject_oversized_sources_and_mismatched_release(sources, monkeypatch):
    with pytest.raises(BundleError):
        build_bundle("v2.0", root=sources)
    monkeypatch.setattr("logwarden.deployment.bundle.MAX_SOURCE_BYTES", 1)
    with pytest.raises(BundleError):
        build_bundle("1.0", root=sources)
