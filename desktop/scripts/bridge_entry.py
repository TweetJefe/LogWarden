import asyncio
import sys
import tomllib

from logwarden.deployment.bundle import SOURCE_ROOT, build_bundle
from logwarden.desktop.bridge import main


if __name__ == "__main__":
    if sys.argv[1:] == ["--check-bundle"]:
        version = tomllib.loads((SOURCE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        print(build_bundle(version).release.model_dump_json())
    else:
        asyncio.run(main())
