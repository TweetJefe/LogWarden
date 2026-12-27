import subprocess
from datetime import UTC, datetime, timedelta
from time import monotonic

import pytest
from pydantic import ValidationError

from logwarden.core.config import Settings
from logwarden.evidence.code_search import MAX_MATCHES, CodeSearchQuery, query_from_frames
from logwarden.evidence.schemas import GitContext
from logwarden.evidence.stack_trace import parse_stack_trace
from logwarden.integrations.code_search import find_symbols
from logwarden.integrations.git import MAX_SEARCH_FILES, GitClient
from logwarden.services.schemas import DeploymentCreate
from tests.support.git_history import build_history

WHEN = datetime(2026, 1, 2, tzinfo=UTC)


@pytest.fixture
def client(tmp_path):
    return GitClient(Settings(_env_file=None, database_url="postgresql://localhost/test", git_source_root=tmp_path))


def pinned(tmp_path, tree):
    path = tmp_path / "app"
    commits = [(WHEN - timedelta(hours=2), "Deployed"), (WHEN - timedelta(hours=1), "Later")]
    build_history(path, commits, trees=[tree, {"future.py": b"def charge(): pass\n"}])
    sha = subprocess.check_output(["git", "rev-parse", "HEAD~1"], cwd=path, text=True).strip()
    return GitContext(git_repository="app", deployment=DeploymentCreate(commit_sha=sha, deployed_at=WHEN))


def test_search_uses_exact_deployed_revision_and_returns_only_locations(client, tmp_path):
    context = pinned(tmp_path, {
        "src/payments.py": b"class Billing:\r\n    async def charge(self):\r\n        return 42\r\n",
        "src/routes.py": b"from payments import Billing\nclient = Billing()\nclient.charge()\ncb = client.charge\n",
        "wrong.py": b"def recharge(): pass\n# charge()\nexample = 'charge()'\nCharge()\n",
        "secrets.py": b"charge()\n", "binary.py": b"\x00charge()", "node_modules/dist.js": b"charge()",
        "private.py": b"password = charge()\n", "notes.md": b"charge()\n",
    })
    (tmp_path / "app/dirty.py").write_text("charge()", encoding="utf-8")
    query = CodeSearchQuery(symbols=("charge", "Billing"))
    result = client.search_code(context, query)
    assert result.commit_sha == context.deployment.commit_sha
    assert result.status == "available" and not result.truncated
    assert [(m.path, m.symbol, m.kind, m.line_number) for m in result.matches] == [
        ("src/payments.py", "Billing", "class_definition", 1),
        ("src/payments.py", "charge", "function_definition", 2),
        ("src/routes.py", "Billing", "call", 2),
        ("src/routes.py", "charge", "call", 3),
        ("src/routes.py", "Billing", "reference", 1),
        ("src/routes.py", "charge", "reference", 4),
    ]
    assert "return 42" not in result.model_dump_json() and "client." not in result.model_dump_json()


@pytest.mark.parametrize(("extension", "source"), [
    ("java", "public class Billing {\n public boolean charge(int n) { return provider.charge(n); }\n}"),
    ("kt", "class Billing {\n fun charge() { provider.charge() }\n}"),
    ("scala", "class Billing {\n def charge() = provider.charge()\n}"),
    ("js", "class Billing {\n charge(n) { return provider.charge(n); }\n}"),
    ("ts", "class Billing {\n async charge(n: number): Promise<void> { provider.charge(n); }\n}"),
])
def test_identifies_declarations_and_calls_without_string_and_comment_hits(extension, source):
    text = source + '\n/* charge() */\n// Billing\n"charge()"\n'
    results = find_symbols("src/file." + extension, text.encode(), {"charge", "Billing"}, monotonic() + 5)
    assert [(m.kind, m.line_number) for m in results] == [
        ("class_definition", 1), ("function_definition", 2), ("call", 2),
    ]


def test_js_arrow_function_and_alias():
    source = b"export const charge = async (item) => api.charge(item)\nconst fn = charge"
    matches = find_symbols("src/api.ts", source, {"charge"}, monotonic() + 5)
    assert [m.kind for m in matches] == ["function_definition", "call", "reference"]


def test_empty_result_is_distinct_from_missing_revision(client, tmp_path):
    context = pinned(tmp_path, {"app.py": b"pass\n"})
    query = CodeSearchQuery(symbols=("charge",))
    result = client.search_code(context, query)
    assert result.status == "available" and not result.matches and not result.truncated
    missing = DeploymentCreate(commit_sha="f" * 40, deployed_at=WHEN)
    assert client.search_code(GitContext(git_repository="app", deployment=missing), query).status == "unavailable"
    assert client.search_code(GitContext(git_repository="app"), query) is None


@pytest.mark.parametrize("symbols", [
    (), ("",), ("--all",), ("*.py",), ("a.b",), ("../charge",), ("x\ncharge",), ("api_key",),
    ("9invalid",), ("a" * 129,), ("a", "b", "c", "d", "e", "f", "g"),
])
def test_query_only_accepts_bounded_identifiers(symbols):
    with pytest.raises(ValidationError):
        CodeSearchQuery(symbols=symbols)


def test_matching_stack_frame_supplies_method_and_class(client, tmp_path):
    path = "src/main/java/team/Billing.java"
    context = pinned(tmp_path, {path: b"class Billing {\n void charge() {}\n}"})
    traces = (
        parse_stack_trace("at team.Billing.charge(Billing.java:2)", 14),
        parse_stack_trace("at other.Team.submit(Team.java:2)", 17),
    )
    code = client.capture_code(context, traces)
    assert query_from_frames(code, traces).symbols == ("charge", "Billing")
    assert query_from_frames(code, traces[1:]) is None


def test_preferred_file_and_declarations_survive_limits(client, tmp_path):
    tree = {f"x{i}.py": b"charge()\n" * 5 for i in range(MAX_SEARCH_FILES + 1)}
    tree["z.py"] = b"def charge(): pass\n"
    result = client.search_code(
        pinned(tmp_path, tree), CodeSearchQuery(symbols=("charge",)), preferred_paths=("z.py",),
    )
    assert result.truncated and len(result.matches) == MAX_MATCHES
    assert result.matches[0].path == "z.py" and result.matches[0].kind == "function_definition"


def test_ternary_call_is_not_a_typescript_method_declaration():
    source = b"const result = ready ? charge() : fallback()"
    match, = find_symbols("src/api.ts", source, {"charge"}, monotonic() + 5)
    assert match.kind == "call"


def test_invalid_or_expensive_sources_do_not_hide_other_files(client, tmp_path):
    tree = {"large.py": b"charge()" * 2000, "valid.py": b"charge()\n"}
    result = client.search_code(pinned(tmp_path, tree), CodeSearchQuery(symbols=("charge",)))
    assert result.status == "available" and result.truncated
    assert [m.path for m in result.matches] == ["valid.py"]


def test_search_does_not_read_a_partial_identifier_match(client, tmp_path):
    tree = {f"x{i}.py": b"recharge()\n" for i in range(MAX_SEARCH_FILES + 1)}
    tree["z.py"] = b"charge()\n"
    result = client.search_code(pinned(tmp_path, tree), CodeSearchQuery(symbols=("charge",)))
    assert not result.truncated and [m.path for m in result.matches] == ["z.py"]
