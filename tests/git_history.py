import os
import subprocess
from datetime import datetime
from pathlib import Path


def build_history(repository: Path, commits: list[tuple[datetime, str]]) -> None:
    repository.mkdir(parents=True)
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    subprocess.run(["git", "init", "--quiet", "-b", "main"], cwd=repository, env=env, check=True)
    stream = bytearray()
    for when, message in commits:
        data = message.encode("utf-8")
        stream.extend(
            f"commit refs/heads/main\ncommitter QA <local@example.test> {int(when.timestamp())} +0000\n"
            f"data {len(data)}\n".encode()
        )
        stream.extend(data + b"\n\n")
    subprocess.run(
        ["git", "fast-import", "--quiet"], input=bytes(stream), cwd=repository, env=env, check=True,
    )
