import gzip
import hashlib
import io
import re
import stat
import tarfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, ConfigDict, Field

from logwarden.deployment.schemas import ReleaseVersion

SOURCE_ROOT = Path(__file__).resolve().parents[2]
ROOT_FILES = ("Dockerfile", ".dockerignore", "compose.yaml", "pyproject.toml", "uv.lock", "alembic.ini")
REQUIRED_MODULES = {
    "logwarden/__init__.py", "logwarden/main.py", "logwarden/cli.py",
    "logwarden/workers/celery_app.py", "logwarden/workers/tasks.py",
    "migrations/env.py", "migrations/script.py.mako",
}
MAX_FILES = 4096
MAX_SOURCE_BYTES = 32 * 1024 * 1024


class BundleError(ValueError):
    pass


class Release(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    version: ReleaseVersion
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    file_count: int = Field(strict=True, gt=0, le=MAX_FILES)
    size_bytes: int = Field(strict=True, gt=0)

    @property
    def directory(self) -> PurePosixPath:
        return PurePosixPath("releases", f"{self.version}-{self.sha256}")


@dataclass(frozen=True, slots=True)
class DeploymentBundle:
    release: Release
    content: bytes = field(repr=False)


def _check_path(path: Path, *, directory: bool = False) -> int:
    info = path.lstat()
    if path.is_junction() or stat.S_ISLNK(info.st_mode):
        raise BundleError("Links are not supported in deployment sources")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise BundleError("Expected a deployment source directory")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise BundleError("Expected a regular deployment source file")
    return info.st_size


def _modules(package: Path):
    _check_path(package, directory=True)
    for entry in package.iterdir():
        if entry.name in {"__pycache__", "tests", "desktop", "deployment"}:
            continue
        if re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*\.py", entry.name):
            yield entry
        elif re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", entry.name) and entry.is_dir():
            _check_path(entry, directory=True)
            if (entry / "__init__.py").is_file():
                yield from _modules(entry)


def _sources(root: Path) -> list[str]:
    _check_path(root, directory=True)
    _check_path(root / "migrations", directory=True)
    versions = root / "migrations" / "versions"
    _check_path(versions, directory=True)
    revisions = [p for p in versions.iterdir() if re.fullmatch(r"[a-zA-Z0-9_]+\.py", p.name)]
    if not any(p.name != "__init__.py" for p in revisions):
        raise BundleError("Missing Alembic revisions")
    names = set(ROOT_FILES) | {"migrations/env.py", "migrations/script.py.mako"}
    names.update(p.relative_to(root).as_posix() for p in revisions)
    names.update(p.relative_to(root).as_posix() for p in _modules(root / "logwarden"))
    if not REQUIRED_MODULES <= names or len(names) > MAX_FILES:
        raise BundleError("Invalid server source inventory")
    return sorted(names)


def _server_compose(data: bytes) -> bytes:
    replacements = (
        (b"${LOGWARDEN_POSTGRES_PASSWORD:-logwarden}", b"${LOGWARDEN_POSTGRES_PASSWORD:?Missing database password}", 2),
        (b"${JWT_SECRET_KEY:-}", b"${JWT_SECRET_KEY:?Missing JWT secret}", 1),
        (b"PROVIDER_ENCRYPTION_KEY:\n", b"PROVIDER_ENCRYPTION_KEY: ${PROVIDER_ENCRYPTION_KEY:?Missing provider key}\n", 2),
        (b"${LOG_SOURCE_ROOT:-./data/log-sources}", b"${LOG_SOURCE_ROOT:?Missing log source}", 1),
        (b"${GIT_SOURCE_ROOT:-./data/git-sources}", b"../../data/git-sources", 1),
    )
    data = data.replace(b"\r\n", b"\n")
    for local, server, count in replacements:
        if data.count(local) != count:
            raise BundleError("Unexpected Compose template")
        data = data.replace(local, server)
    return data


def build_bundle(version: str, *, root: Path = SOURCE_ROOT) -> DeploymentBundle:
    try:
        names = _sources(root)
        remaining = MAX_SOURCE_BYTES
        output = io.BytesIO()
        with gzip.GzipFile(fileobj=output, mode="wb", mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w") as archive:
                for name in names:
                    path = root / name
                    size = _check_path(path)
                    if size > remaining:
                        raise BundleError("Deployment sources exceed size limit")
                    with path.open("rb") as stream:
                        data = stream.read(size + 1)
                    if len(data) != size:
                        raise BundleError("Deployment source changed during packaging")
                    remaining -= size
                    if name == "pyproject.toml":
                        project = tomllib.loads(data.decode("utf-8"))["project"]
                        if project["name"] != "logwarden" or project["version"] != version.removeprefix("v"):
                            raise BundleError("Requested version does not match local sources")
                    if name == "compose.yaml":
                        data = _server_compose(data)
                    member = tarfile.TarInfo(name)
                    member.size = len(data)
                    member.mode = 0o644
                    archive.addfile(member, io.BytesIO(data))
        content = output.getvalue()
        release = Release(
            version=version, sha256=hashlib.sha256(content).hexdigest(),
            file_count=len(names), size_bytes=len(content),
        )
        return DeploymentBundle(release, content)
    except BundleError:
        raise
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError):
        raise BundleError("Cannot build deployment bundle") from None
