import asyncio
import json
import re
from dataclasses import dataclass, field

from pydantic_ai import Tool

from logwarden.evidence.code_search import CodeSearchQuery, SymbolMatch, valid_symbol
from logwarden.evidence.filters import SENSITIVE
from logwarden.evidence.schemas import GitContext
from logwarden.integrations.git import GitClient

MAX_TOOL_MATCHES = 6
MAX_TOOL_BYTES = 4096


@dataclass(frozen=True, slots=True)
class CodeToolSource:
    client: GitClient
    context: GitContext

    def allows_context(self, code: dict | None) -> bool:
        release = self.context.deployment
        return bool(
            self.client.include_context and release and self.context.git_repository and code
            and code.get("commit_sha") == release.commit_sha
            and code.get("deployed_at") == release.deployed_at.isoformat()
        )

    def tools_for(self, payload: str) -> tuple[Tool, ...]:
        if not self.client.code_tools_enabled:
            return ()
        code = json.loads(payload).get("code_context")
        if not self.allows_context(code):
            return ()
        names = {
            name for snippet in code["snippets"] for line in snippet["lines"] if not SENSITIVE.search(line)
            for name in re.findall(r"[\w$]+", line) if valid_symbol(name)
        }
        if not names:
            return ()
        return CodeTools(self, names).tools()


@dataclass(slots=True)
class CodeTools:
    source: CodeToolSource
    names: set[str]
    searched: bool = False
    read: bool = False
    matches: list[SymbolMatch] = field(default_factory=list)
    remaining: int = MAX_TOOL_BYTES

    def tools(self) -> tuple[Tool, ...]:
        return (
            Tool(self.search_code, prepare=self._prepare_search, sequential=True,
                 description="Search once for an exact identifier from a stack snippet in the deployed revision."),
            Tool(self.read_code, prepare=self._prepare_read, sequential=True,
                 description="Read one short deployed code window using a match_id returned by search_code."),
        )

    async def _prepare_search(self, ctx, definition):
        return None if self.searched else definition

    async def _prepare_read(self, ctx, definition):
        return definition if self.matches and not self.read else None

    def _bounded(self, data: dict) -> dict:
        size = len(json.dumps(data, ensure_ascii=False).encode("utf-8"))
        if size > self.remaining:
            return {"status": "unavailable"}
        self.remaining -= size
        return data

    async def search_code(self, symbol: str) -> dict:
        allowed = not self.searched and symbol in self.names
        self.searched = True
        if not allowed:
            return {"status": "unavailable"}
        result = await asyncio.to_thread(
            self.source.client.search_code, self.source.context, CodeSearchQuery(symbols=(symbol,)),
        )
        if not result or result.status != "available" or result.commit_sha != self.source.context.deployment.commit_sha:
            return {"status": "unavailable"}
        selected = result.matches[:MAX_TOOL_MATCHES]
        data = self._bounded({
            "status": "available",
            "truncated": result.truncated or len(result.matches) > len(selected),
            "matches": [
                {"match_id": index, "file": match.path.rsplit("/", 1)[-1],
                 "line_number": match.line_number, "kind": match.kind}
                for index, match in enumerate(selected, 1)
            ],
        })
        if data["status"] == "available":
            self.matches.extend(selected)
        return data

    async def read_code(self, match_id: int) -> dict:
        allowed = not self.read and 1 <= match_id <= len(self.matches)
        self.read = True
        if not allowed:
            return {"status": "unavailable"}
        match = self.matches[match_id - 1]
        window = await asyncio.to_thread(self.source.client.read_match, self.source.context, match)
        if not window:
            return {"status": "unavailable"}
        start, lines = window
        return self._bounded({"status": "available", "match_id": match_id, "start_line": start, "lines": lines})
