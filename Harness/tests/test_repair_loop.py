"""A build with two bad files must be able to converge.

The verifier used to keep only the last failing path, so the generator
repaired that one file over and over while the other file's error stayed in
the report. The run could never verify and died at the repair cap.
"""
import agents


def _verify(generated, **state):
    return agents.verifier_node(
        {"generated_files": generated, "tasks": [], "messages": [],
         "session_id": "test", **state}
    )


def test_the_first_failing_file_is_repaired_first():
    updates = _verify({"a.py": "def f(:\n", "b.py": "def g(:\n"})
    assert updates["repair_file_path"] == "a.py"
    assert "a.py" in updates["verification_error"]
    assert "b.py" in updates["verification_error"]


def test_a_file_that_used_its_budget_yields_to_the_next_one():
    updates = _verify(
        {"a.py": "def f(:\n", "b.py": "def g(:\n"},
        repair_counts={"a.py": agents.MAX_REPAIRS},
    )
    assert updates["repair_file_path"] == "b.py"


def test_the_run_stops_once_every_failing_file_is_exhausted():
    updates = _verify(
        {"a.py": "def f(:\n", "b.py": "def g(:\n"},
        repair_counts={"a.py": agents.MAX_REPAIRS, "b.py": agents.MAX_REPAIRS},
    )
    assert updates["repair_file_path"] == ""
    assert agents.route_after_verifier(updates) == agents.END


def test_a_repairable_failure_goes_back_to_the_generator():
    updates = _verify({"a.py": "def f(:\n"})
    assert agents.route_after_verifier(updates) == "generator"


def test_valid_files_are_queued_for_writing():
    updates = _verify({"a.py": "x = 1\n", "data.json": '{"ok": true}'})
    assert updates["verification_error"] == ""
    assert agents.route_after_verifier(updates) == "tools"
    assert {action["arguments"]["path"] for action in updates["pending_actions"]} == {
        "a.py", "data.json"}


def test_an_empty_generated_file_is_a_failure():
    updates = _verify({"a.py": "   \n"})
    assert "empty" in updates["verification_error"]
    assert updates["repair_file_path"] == "a.py"
