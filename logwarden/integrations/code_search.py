from collections import Counter
from pathlib import PurePosixPath
from time import monotonic
from typing import NamedTuple

from pygments.lexers import get_lexer_by_name
from pygments.token import Comment, Name, String

from logwarden.evidence.code import source_lines
from logwarden.evidence.code_search import MAX_MATCHES, MatchKind, SymbolMatch
from logwarden.evidence.filters import SENSITIVE

LANGUAGES = {
    ".py": "python", ".pyw": "python", ".pyi": "python",
    ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".scala": "scala",
    ".js": "javascript", ".cjs": "javascript", ".mjs": "javascript", ".jsx": "jsx",
    ".ts": "typescript", ".cts": "typescript", ".mts": "typescript", ".tsx": "tsx",
}
WEB = {"javascript", "typescript", "jsx", "tsx"}
METHOD_PREFIXES = {
    "", "{", "}", ";", ",", "*", "async", "static", "public", "private", "protected", "override", "abstract",
    "get", "set",
}
MAX_LINE_LENGTH = 4096
MAX_TOKENS = 20000


class Token(NamedTuple):
    text: str
    line: int
    name: bool
    function: bool


def _tokens(text: str, language: str, deadline: float) -> list[Token]:
    lexer = get_lexer_by_name(language)
    line = 1
    tokens = []
    for _, kind, value in lexer.get_tokens_unprocessed(text):
        if len(tokens) >= MAX_TOKENS or monotonic() >= deadline:
            raise TimeoutError("Source search limit reached")
        if value.strip() and kind not in Comment:
            if kind in String:
                tokens.append(Token("", line, False, False))
            elif kind in Name.Namespace:
                tokens.extend(Token(part, line, True, False) for part in value.split("."))
            else:
                tokens.append(Token(value, line, kind in Name, kind in Name.Function))
        line += value.count("\n")
    return tokens


def _after_params(tokens: list[Token], start: int) -> str:
    depth = 0
    for index in range(start, min(start + 128, len(tokens) - 1)):
        text = tokens[index].text
        if text == "(":
            depth += 1
        elif text == ")":
            depth -= 1
        if depth == 0:
            return tokens[index + 1].text
    return ""


def _kind(tokens: list[Token], index: int, language: str) -> MatchKind:
    previous = tokens[index - 1].text if index else ""
    following = tokens[index + 1].text if index + 1 < len(tokens) else ""
    if previous in {"class", "interface", "record", "enum", "trait", "object"}:
        return "class_definition"
    if previous in {"def", "fun", "function"} or tokens[index].function:
        return "function_definition"
    if language in WEB and following == "=" and index + 2 < len(tokens):
        start = index + 2
        if tokens[start].text == "async":
            start += 1
        if start < len(tokens) and (tokens[start].text == "function" or _after_params(tokens, start) == "=>"):
            return "function_definition"
    if following == "(":
        if language in WEB and previous in METHOD_PREFIXES:
            if _after_params(tokens, index + 1) in {"{", ":"}:
                return "function_definition"
        return "call"
    return "reference"


def find_symbols(path: str, raw: bytes, symbols: set[str], deadline: float) -> list[SymbolMatch]:
    language = LANGUAGES.get(PurePosixPath(path).suffix.lower())
    if not language:
        return []
    lines = source_lines(raw)
    if any(len(line) > MAX_LINE_LENGTH for line in lines):
        raise OverflowError("Source line too long")
    tokens = _tokens("\n".join(lines), language, deadline)
    matches = {}
    counts = Counter()
    filtered = {}
    for index, token in enumerate(tokens):
        if not token.name or token.text not in symbols:
            continue
        if token.line not in filtered:
            filtered[token.line] = bool(SENSITIVE.search(lines[token.line - 1]))
        if filtered[token.line]:
            continue
        kind = _kind(tokens, index, language)
        key = (token.line, token.text, kind)
        if key not in matches and counts[kind] <= MAX_MATCHES:
            matches[key] = SymbolMatch(symbol=token.text, kind=kind, path=path, line_number=token.line)
            counts[kind] += 1
    return list(matches.values())
