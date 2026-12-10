from pathlib import Path
from uuid import uuid4

class LocalLogStorage:
    def __init__(self, directory: Path) -> None:
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)


    def save(self, content: bytes) -> str:
        storage_key = f"{uuid4().hex}.jsonl"
        path = self.directory / storage_key

        file = path.open("xb")

        try:
            with file:
                file.write(content)
        except Exception:
            path.unlink(missing_ok=True)
            raise

        return storage_key
