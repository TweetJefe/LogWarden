import asyncio
import json
import re
from dataclasses import dataclass, field

from pydantic_ai import Tool

from logwarden.evidence.code_search import CodeSearchQuery, SymbolMatch, valid_symbol
from logwarden.evidence.filters import SENSITIVE
from logwarden.evidence.schemas import GitContext
from logwarden.integrations.git import GitClient
from logwarden.investigations.metrics import RunBudget, current_step

MAX_TOOL_MATCHES = 6


@dataclass(slots=True)
class CodeToolSource:
    client: GitClient
    context: GitContext
    budget: RunBudget = field(init=False, repr=False)
    calls_used: int = field(default=0, init=False)
    bytes_used: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self.budget = RunBudget(self.client.max_http_attempts, self.client.max_output_tokens, self.client.max_input_bytes)

    @property
    def remaining_calls(self) -> int:
        if not self.client.code_tools_enabled or self.bytes_used >= self.client.max_tool_bytes:
            return 0
        return self.client.max_tool_calls - self.calls_used

    def take_call(self) -> bool:
        if not self.remaining_calls:
            return False
        self.calls_used += 1
        if (step := current_step.get()) is not None:
            step.tool_calls += 1
        return True

    def allows_context(self, code: dict | None) -> bool:
        release = self.context.deployment
        return bool(
            self.client.include_context and release and self.context.git_repository and code
            and code.get("commit_sha") == release.commit_sha
            and code.get("deployed_at") == release.deployed_at.isoformat()
        )

    def tools_for(self, payload: str) -> tuple[Tool, ...]:
        if not self.remaining_calls:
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

    def tools(self) -> tuple[Tool, ...]:
        search = Tool(
            self.search_code, prepare=self._prepare_search, sequential=True,
            description="Search once for an exact identifier from a stack snippet in the deployed revision.",
        )
        read = Tool(
            self.read_code, prepare=self._prepare_read, sequential=True,
            description="Read one short deployed code window using a match_id returned by search_code.",
        )
        return (search, read)[:self.source.remaining_calls]

    async def _prepare_search(self, ctx, definition):
        return None if self.searched or not self.source.remaining_calls else definition

    async def _prepare_read(self, ctx, definition):
        return definition if self.matches and not self.read and self.source.remaining_calls else None

    def _bounded(self, data: dict) -> dict:
        size = len(json.dumps(data, ensure_ascii=False).encode("utf-8"))
        if self.source.bytes_used + size > self.source.client.max_tool_bytes:
            return {"status": "unavailable"}
        self.source.bytes_used += size
        if (step := current_step.get()) is not None:
            step.tool_bytes += size
        return data

    async def search_code(self, symbol: str) -> dict:
        allowed = not self.searched and symbol in self.names
        self.searched = True
        if not self.source.take_call() or not allowed:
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
        if not self.source.take_call() or not allowed:
            return {"status": "unavailable"}
        match = self.matches[match_id - 1]
        window = await asyncio.to_thread(self.source.client.read_match, self.source.context, match)
        if not window:
            return {"status": "unavailable"}
        start, lines = window
        return self._bounded({"status": "available", "match_id": match_id, "start_line": start, "lines": lines})
