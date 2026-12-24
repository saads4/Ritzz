"""Repeated tool calls in one round must not look like a failed write.

A small model sometimes emits the same call twice in a single round. The first
write succeeds and the second is refused because the file now exists; before
this was handled, the build checks read that refusal as a failed write and
skipped the test run entirely.
"""
import agents


def test_identical_calls_in_one_round_run_once():
    actions = [
        {"name": "generate_file", "arguments": {"path": "a.py", "content": "x = 1\n"}},
        {"name": "generate_file", "arguments": {"path": "a.py", "content": "x = 1\n"}},
        {"name": "generate_file", "arguments": {"path": "b.py", "content": "y = 2\n"}},
    ]
    kept = agents._dedupe_actions(actions)
    assert [action["arguments"]["path"] for action in kept] == ["a.py", "b.py"]


def test_calls_differing_in_arguments_are_both_kept():
    actions = [
        {"name": "read_file", "arguments": {"path": "a.py"}},
        {"name": "read_file", "arguments": {"path": "b.py"}},
    ]
    assert len(agents._dedupe_actions(actions)) == 2


def _checks(results, monkeypatch):
    calls = []
    monkeypatch.setattr(agents, "_execute_action", lambda action: calls.append(action) or {
        "tool": "run_tests", "arguments": action["arguments"],
        "result": {"ok": True, "stdout": "1 passed"},
    })
    monkeypatch.setattr(agents, "_select_test_command", lambda state: "python -m pytest -q")
    entry, summary, _error, _applied, _command = agents._run_build_checks(
        {"test_summary": "", "test_command": "", "messages": []}, "build_write", results,
    )
    return entry, summary, calls


def _write(path, ok, error=""):
    return {
        "tool": "generate_file", "arguments": {"path": path},
        "result": {"ok": ok, **({"error": error} if error else {})},
    }


def test_tests_run_when_a_redundant_write_is_refused(monkeypatch):
    results = [
        _write("a.py", True),
        _write("a.py", False, "a.py already exists; use update_file or write_file."),
    ]
    entry, summary, calls = _checks(results, monkeypatch)
    assert entry is not None, "the file was written, so the tests should have run"
    assert len(calls) == 1
    assert "Tests passed" in summary


def test_tests_are_still_skipped_when_a_file_never_got_written(monkeypatch):
    results = [_write("a.py", True), _write("b.py", False, "disk error")]
    entry, summary, calls = _checks(results, monkeypatch)
    assert entry is None
    assert calls == []
    assert summary == "Tests were not run because one or more file writes failed."


def test_leaked_reasoning_is_split_off_the_answer():
    raw = "First I check the file.\nThen I fix it.\n</think>\n\nI fixed `add` to return a + b."
    reasoning, answer = agents.split_thinking(raw)
    assert answer == "I fixed `add` to return a + b."
    assert "First I check the file." in reasoning
    assert "</think>" not in reasoning


def test_a_plain_answer_is_left_alone():
    assert agents.split_thinking("All done.") == ("", "All done.")


def test_reasoning_with_no_answer_is_still_shown():
    result = {"messages": [{"content": "I thought about it at length.\n</think>"}]}
    assert agents.final_message(result) == "I thought about it at length."


class TestArgumentChecks:
    """A wrong argument should teach the model, not raise TypeError at it."""

    def test_an_unknown_argument_names_what_the_tool_accepts(self):
        import tools
        complaint = tools.check_arguments("analyze_code_quality", {"file": "a.py"})
        assert "does not take file" in complaint
        assert "timeout" in complaint

    def test_a_missing_required_argument_is_reported(self):
        import tools
        assert "requires command" in tools.check_arguments("run_command", {})

    def test_a_correct_call_passes(self):
        import tools
        assert tools.check_arguments("analyze_code_quality", {"timeout": 60}) == ""

    def test_internal_arguments_are_not_complained_about(self):
        import tools
        assert tools.check_arguments(
            "write_file",
            {"path": "a.py", "content": "x = 1\n", "_expected_sha256": "abc",
             "session_id": "s1"},
        ) == ""

    def test_a_bad_call_never_reaches_the_tool(self):
        import tools
        result = tools.execute_tool("analyze_code_quality", {"file": "a.py"})
        assert result["ok"] is False
        assert result["invalid_arguments"] is True
        assert "TypeError" not in result["error"]


def test_no_writes_means_no_claim_about_writes(monkeypatch):
    """A run that changed nothing must not report that writes failed."""
    monkeypatch.setattr(agents, "_select_test_command", lambda state: "")
    entry, summary, _error, _applied, _command = agents._run_build_checks(
        {"test_summary": "", "test_command": "", "messages": []}, "direct", [],
    )
    assert entry is None
    assert "writes failed" not in summary
    assert summary == "No files were changed."


class TestTestDetection:
    """The suite to run belongs to the bound workspace, not the server."""

    def test_a_workspace_with_tests_is_detected(self, tmp_path):
        import runtime
        (tmp_path / "test_thing.py").write_text("def test_ok():\n    assert True\n")
        token = runtime.set_workspace(tmp_path)
        try:
            assert agents._select_test_command({"test_command": ""}) == "python -m pytest -q"
        finally:
            runtime.reset_workspace(token)

    def test_a_workspace_without_tests_detects_nothing(self, tmp_path):
        import runtime
        (tmp_path / "main.py").write_text("x = 1\n")
        token = runtime.set_workspace(tmp_path)
        try:
            assert agents._select_test_command({"test_command": ""}) == ""
        finally:
            runtime.reset_workspace(token)

    def test_a_planner_command_still_wins(self):
        assert agents._select_test_command(
            {"test_command": "pytest -x"}) == "pytest -x"


def test_a_test_run_the_model_asked_for_is_reported(monkeypatch):
    """A run_tests the model issued itself must not be reported as 'no suite'."""
    monkeypatch.setattr(agents, "_select_test_command", lambda state: "")
    results = [
        {"tool": "update_file", "arguments": {"path": "calculator.py"},
         "result": {"ok": True}},
        {"tool": "run_tests", "arguments": {"command": "python -m pytest -q"},
         "result": {"ok": True, "stdout": "1 passed"}},
    ]
    entry, summary, error, _applied, command = agents._run_build_checks(
        {"test_summary": "", "test_command": "", "messages": []},
        "direct_edit", results,
    )
    assert "No test suite detected" not in summary
    assert summary == "Tests passed: python -m pytest -q"
    assert command == "python -m pytest -q"
    assert error == ""
    assert len(results) == 2, "the existing run must not be duplicated"


def test_a_failing_run_the_model_asked_for_becomes_a_debug_error(monkeypatch):
    monkeypatch.setattr(agents, "_select_test_command", lambda state: "")
    results = [
        {"tool": "update_file", "arguments": {"path": "a.py"}, "result": {"ok": True}},
        {"tool": "run_tests", "arguments": {"command": "python -m pytest -q"},
         "result": {"ok": False, "stdout": "1 failed", "returncode": 1}},
    ]
    _entry, summary, error, _applied, _command = agents._run_build_checks(
        {"test_summary": "", "test_command": "", "messages": []},
        "direct_edit", results,
    )
    assert "Tests failed" in summary
    assert error == summary
