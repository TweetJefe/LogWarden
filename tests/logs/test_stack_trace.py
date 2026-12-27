import json

import pytest

from logwarden.evidence.stack_trace import MAX_FRAMES, parse_stack_trace
from logwarden.investigations.report_input import prepare_lines
from logwarden.investigations.schemas import InvestigationResult
from logwarden.logs.parser import parse_jsonl
from logwarden.workers.runner import analyze_snapshot
from tests.support.reports import snapshot


PYTHON = (
    "Traceback (most recent call last):\r\n"
    '  File "src/payments/api.py", line 37, in checkout\r\n'
    "    return charge(amount)\r\n"
    '  File "C:\\Users\\private\\app\\database.py", line 92, in acquire\r\n'
    "    raise TimeoutError(details)\r\n"
    "TimeoutError: local-only details"
)


def test_python_trace_preserves_frame_order_without_absolute_paths_or_code():
    trace = parse_stack_trace(PYTHON, 101)
    assert trace.log_line_number == 101 and trace.language == "python"
    assert trace.exception_type == "TimeoutError" and not trace.truncated
    assert [(f.file_path, f.function, f.line_number) for f in trace.frames] == [
        ("src/payments/api.py", "checkout", 37), ("database.py", "acquire", 92),
    ]
    for excluded in ("Users", "private", "charge(amount)", "details"):
        assert excluded not in trace.model_dump_json()


def test_jvm_trace_recognizes_module_class_method_and_cause():
    trace = parse_stack_trace(
        "java.lang.IllegalStateException: failure\n"
        "\tat com.shop.Checkout$Handler.handle(Checkout.java:82) ~[classes/:na]\n"
        "\tat com.shop.Proxy.call(Unknown Source)\n"
        "Caused by: java.sql.SQLTimeoutException: busy\n"
        "\tat java.sql@21/java.sql.DriverManager.getConnection(DriverManager.java:702)\n"
        "\tat com.shop.Db.acquire(Db.kt:15)\n"
        "\t... 3 more", 4,
    )
    assert trace.language == "jvm" and trace.exception_type == "java.sql.SQLTimeoutException"
    assert [(f.file_path, f.function, f.line_number) for f in trace.frames] == [
        ("Checkout.java", "com.shop.Checkout$Handler.handle", 82),
        ("DriverManager.java", "java.sql.DriverManager.getConnection", 702),
        ("Db.kt", "com.shop.Db.acquire", 15),
    ]


def test_node_trace_includes_columns_and_skips_native_frames():
    trace = parse_stack_trace(
        "TypeError: invalid input\n"
        "    at async Checkout.run (file:///srv/payments/checkout.ts:40:9)\n"
        "    at node:internal/process/task_queues:95:5\n"
        "    at ./src/index.mjs:5:12", 8,
    )
    assert trace.language == "typescript" and trace.exception_type == "TypeError"
    assert [(f.file_path, f.function, f.line_number, f.column_number) for f in trace.frames] == [
        ("checkout.ts", "Checkout.run", 40, 9), ("src/index.mjs", None, 5, 12),
    ]


@pytest.mark.parametrize("text", [
    "Nothing happened in worker.py:7", 'File "<string>", line 1, in <module>',
    'File "../src/app.py", line 7, in main', 'File "/opt/../app.py", line 7, in main',
    'File ".git/hooks/run.py", line 7, in main', 'File "bad.py", line 0, in main',
    'File "bad.py", line -8, in main', 'File "bad.py", line ' + "9" * 10000,
    "at main (https://example.org/app.js:1:4)", "at main (src/app.js?query=value:12:8)",
    "at main (src/secret.js:4:2)", "at app.run(Unknown Source)", "at app.run(Native Method)",
])
def test_bad_locations_are_not_used_as_evidence(text):
    assert parse_stack_trace(text, 1) is None


def test_bounds_preserve_frames_near_exception_in_each_format():
    count = MAX_FRAMES + 5
    python = "\n".join(f'File "app.py", line {n}, in run' for n in range(1, count + 1))
    jvm = "\n".join(f"at app.Main.run(Main.java:{n})" for n in range(1, count + 1))
    for raw, first in ((python, 6), (jvm, 1)):
        trace = parse_stack_trace(raw, 1)
        assert trace.truncated and len(trace.frames) == MAX_FRAMES
        assert trace.frames[0].line_number == first


@pytest.mark.parametrize("field", [
    "stack_trace", "stacktrace", "stackTrace", "exc_info", "traceback", "stack", "exception", "error.stack_trace", "exception.stacktrace",
])
def test_jsonl_trace_is_local_and_linked_to_original_log_line(field):
    evidence = snapshot([("ERROR", "checkout failed")])
    line = evidence.lines[0]
    line.line_number = 45
    line.raw_line = json.dumps({**json.loads(line.raw_line), field: PYTHON})
    parsed, = parse_jsonl(line.raw_line)
    assert parsed.entry.stack_trace == PYTHON
    result = analyze_snapshot(evidence)
    assert result == InvestigationResult.model_validate_json(result.model_dump_json())
    trace, = result.stack_traces
    assert trace.log_line_number == result.errors[0].line_number == 45
    assert result.errors[0].message == "checkout failed"
    assert prepare_lines(evidence)[0]["message"] == "checkout failed"
    assert "database.py" not in json.dumps(prepare_lines(evidence))


def test_inline_message_fallback_and_nested_trace_on_an_http_error():
    evidence = snapshot([("ERROR", PYTHON), ("INFO", "failed request")])
    first, second = evidence.lines
    first.raw_line = json.dumps({**json.loads(first.raw_line), "stack_trace": {"invalid": True}})
    second.raw_line = json.dumps({
        **json.loads(second.raw_line), "status_code": 503, "error": {"stack": "at handler (src/api.js:3:8)"},
    })
    result = analyze_snapshot(evidence)
    assert [(t.log_line_number, t.language) for t in result.stack_traces] == [(1, "python"), (2, "javascript")]
    assert len(result.errors) == 1 and result.analyzed_lines == 2


def test_plain_logs_and_previous_results_keep_the_original_shape():
    result = analyze_snapshot(snapshot([("ERROR", "unavailable")]))
    stored = result.model_dump(mode="json")
    assert "stack_traces" not in stored
    assert InvestigationResult.model_validate(stored).stack_traces == ()


def test_model_sees_short_inline_context_without_source_or_machine_paths():
    evidence = snapshot([("ERROR", PYTHON), ("ERROR", PYTHON + "\nAuthorization: Bearer hidden")])
    line, = prepare_lines(evidence)
    assert line["line_number"] == 1
    assert line["message"] == "TimeoutError [stack: api.py:37 in checkout, database.py:92 in acquire]"
    assert analyze_snapshot(evidence).errors[0].message == PYTHON


def test_node_windows_file_uri_is_reduced_to_a_filename():
    trace = parse_stack_trace("at async run (file:///C:/Users/local/project/main.ts:31:5)", 8)
    frame, = trace.frames
    assert frame.file_path == "main.ts" and frame.column_number == 5
