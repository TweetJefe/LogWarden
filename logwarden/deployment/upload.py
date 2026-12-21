import asyncio
import re
from contextlib import suppress
from pathlib import Path, PurePosixPath
from uuid import uuid4

from logwarden.deployment.bundle import SOURCE_ROOT, BundleError, DeploymentBundle, Release, build_bundle
from logwarden.deployment.configuration import verify_configuration
from logwarden.deployment.contracts import RemoteSession
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.state import (
    DeploymentState,
    DeploymentStatus,
    DeploymentStep,
    FailureCode,
    InvalidDeploymentTransition,
)

PUBLISH = r"""
export PATH=/usr/bin:/bin
export LC_ALL=C
unset TAR_OPTIONS GZIP
umask 077
dir=$1
archive=$2
release=$3
digest=$4
uid=$(id -u)
cd -- "$dir"
[ "$(pwd -P)" = "$dir" ] || exit 20
[ "$(stat -c %u .)" = "$uid" ] || exit 21
writable=$(find . -maxdepth 0 -perm /022 -print)
[ -z "$writable" ] || exit 21
stage=
cleanup() {
    rm -f -- "$archive"
    if [ -n "$stage" ]; then
        rm -rf -- "$stage"
    fi
}
trap cleanup EXIT
[ -f .env ] && [ ! -L .env ] && [ "$(stat -c '%u:%a:%h' .env)" = "$uid:600:1" ] || exit 20
[ -f "$archive" ] && [ ! -L "$archive" ] && [ "$(stat -c '%u:%a:%h' "$archive")" = "$uid:600:1" ] || exit 21
printf '%s  %s\n' "$digest" "$archive" | sha256sum --check --status - || exit 22
[ ! -L releases ] || exit 23
mkdir -p -- releases
[ "$(stat -c '%u:%a' releases)" = "$uid:700" ] || exit 21
stage=$(mktemp -d releases/.incoming.XXXXXXXX)
(umask 022; tar --extract --gzip --no-same-owner --no-same-permissions --file="$archive" --directory="$stage")
[ ! -L "$release" ] || exit 23
if [ -e "$release" ]; then
    [ -d "$release" ] || exit 23
    diff --recursive --brief --no-dereference -- "$stage" "$release" >/dev/null || exit 23
else
    mv -Tn -- "$stage" "$release"
    [ ! -e "$stage" ] || exit 23
    stage=
fi
echo verified
""".strip()

UPLOAD_FAILURES = {
    20: FailureCode.CONFIGURATION_CONFLICT,
    21: FailureCode.PERMISSION_DENIED,
    22: FailureCode.CHECKSUM_MISMATCH,
    23: FailureCode.RELEASE_CONFLICT,
}


def publish_command(archive: PurePosixPath, release: Release) -> tuple[str, ...]:
    if not re.fullmatch(r"\.logwarden-[a-f0-9]{32}\.tar\.gz", archive.name):
        raise ValueError("Expected a deployment archive name")
    return (
        "/bin/sh", "-eu", "-c", PUBLISH, "logwarden", str(archive.parent), archive.name,
        str(release.directory), release.sha256,
    )


class ReleaseUpload:
    def __init__(self, session: RemoteSession, *, source_root: Path = SOURCE_ROOT):
        self.session = session
        self.source_root = source_root
        self._prepared: DeploymentBundle | None = None

    async def prepare(self, version: str) -> None:
        self._prepared = await asyncio.to_thread(build_bundle, version, root=self.source_root)

    async def run(self, state: DeploymentState) -> DeploymentState:
        if state.status != DeploymentStatus.RUNNING or state.step != DeploymentStep.UPLOAD or not state.diagnostics:
            raise InvalidDeploymentTransition("Release upload requires the active upload step")
        report = state.diagnostics
        root = PurePosixPath(report.install_dir)
        if report.log_source_root and PurePosixPath(report.log_source_root).is_relative_to(root / "releases"):
            return state.fail(FailureCode.CONFIGURATION_CONFLICT)
        try:
            bundle, self._prepared = self._prepared, None
            if bundle is None or bundle.release.version != state.plan.version:
                bundle = await asyncio.to_thread(build_bundle, state.plan.version, root=self.source_root)
        except BundleError:
            return state.fail(FailureCode.BUNDLE_INVALID)
        archive = root / f".logwarden-{uuid4().hex}.tar.gz"
        try:
            failure = await verify_configuration(self.session, report)
            if failure:
                return state.fail(failure)
            try:
                await self.session.upload(bundle.content, archive, mode=0o600)
                result = await self.session.execute(publish_command(archive, bundle.release), timeout=120)
            except (SSHError, asyncio.CancelledError):
                with suppress(SSHError):
                    await self.session.execute(("/bin/rm", "-f", "--", str(archive)), timeout=5)
                raise
        except SSHError as error:
            return state.fail(error.code)
        if result.exit_code or result.stdout.removesuffix("\n") != "verified":
            return state.fail(UPLOAD_FAILURES.get(result.exit_code, FailureCode.TRANSFER_FAILED))
        return state.complete_upload(bundle.release)
