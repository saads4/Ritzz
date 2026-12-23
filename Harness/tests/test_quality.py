"""Tests for quality analyzer normalization and approval wiring."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import agents
import tools as tools_module
import quality
from codebase import CodebaseKnowledgeBase
from permission import check
from tools import TOOL_MAP, TOOL_SCHEMA


class CodeQualityTests(unittest.TestCase):
    """Verify analyzer findings share a useful report shape."""

    def test_normalizes_available_analyzer_outputs(self):
        """Parse representative diagnostics from all requested analyzers."""
        responses = [
            {"returncode": 1, "stdout": json.dumps([{
                "filename": "sample.py",
                "code": "E501",
                "message": "Line too long",
                "location": {"row": 4, "column": 1},
                "fix": None,
            }]), "stderr": ""},
            {"returncode": 2, "stdout": json.dumps([{
                "type": "fatal",
                "path": "sample.py",
                "line": 6,
                "column": 2,
                "message-id": "W0612",
                "message": "Unused variable",
            }]), "stderr": ""},
            {"returncode": 1, "stdout": "sample.py:8:3: error: Incompatible return value [return-value]\n", "stderr": ""},
            {"returncode": 1, "stdout": json.dumps({"results": [{
                "filename": "sample.py",
                "line_number": 10,
                "test_id": "B101",
                "issue_severity": "HIGH",
                "issue_confidence": "MEDIUM",
                "issue_text": "Use of assert",
                "more_info": "Avoid assertions for validation.",
            }]}), "stderr": ""},
            {"returncode": 0, "stdout": json.dumps({"sample.py": [{
                "type": "function",
                "name": "complex",
                "lineno": 12,
                "complexity": 12,
                "rank": "C",
            }]}), "stderr": ""},
            {"returncode": 0, "stdout": json.dumps({"sample.py": {
                "mi": 48.0, "rank": "C", "comment": "Low maintainability"
            }}), "stderr": ""},
        ]
        with patch.object(quality, "run_command", side_effect=responses):
            report = quality.analyze_project()

        self.assertEqual(report["summary"]["total_findings"], 6)
        self.assertEqual(len(report["tools"]), 6)
        self.assertEqual(report["findings"][0]["severity"], "critical")
        self.assertTrue(all(item["file"] == "sample.py" for item in report["findings"]))
        self.assertTrue(all("suggested_fix" in item for item in report["findings"]))
        self.assertEqual(
            {item["line"] for item in report["findings"] if item["line"] is not None},
            {4, 6, 8, 10, 12},
        )

    def test_quality_tool_is_registered_and_approval_gated(self):
        """Expose analysis through the agent schema without bypassing permissions."""
        names = {item["function"]["name"] for item in TOOL_SCHEMA}
        self.assertIn("analyze_code_quality", TOOL_MAP)
        self.assertIn("analyze_code_quality", names)
        self.assertEqual(check("analyze_code_quality", {})[0], "ask")
        self.assertEqual(check("rollback_file_change", {"change_id": "id"})[0], "ask")
        self.assertIn("visualize_knowledge_graph", TOOL_MAP)
        self.assertIn("list_task_progress", TOOL_MAP)

    def test_direct_edits_run_tests_and_route_failures_to_debugger(self):
        """Check changed code with the existing test runner before continuing."""
        results = [{"tool": "update_file", "result": {"ok": True}}]
        failed_test = {
            "tool": "run_tests",
            "arguments": {"command": "pytest -q", "timeout": 180},
            "result": {"ok": False, "stderr": "test failure"},
        }
        state = {"test_command": "", "test_summary": "", "debug_error": ""}
        selector = patch.object(agents, "_select_test_command", return_value="pytest -q")
        runner = patch.object(agents, "_execute_action", return_value=failed_test)
        with selector, runner as run_action:
            entry, summary, error, _, command = agents._run_build_checks(
                state, "direct_edit", results
            )

        self.assertEqual(entry, failed_test)
        self.assertEqual(command, "pytest -q")
        self.assertIn("Tests failed", summary)
        self.assertEqual(error, summary)
        self.assertEqual(run_action.call_args.args[0]["name"], "run_tests")
        self.assertEqual(
            agents.route_after_tools({
                "tool_purpose": "direct_edit",
                "test_result": failed_test["result"],
            }),
            "debugger",
        )

    def test_patch_approval_rejection_rollback_and_overwrite_guard(self):
        """Review unified diffs, log decisions, and protect later file edits."""
        with tempfile.TemporaryDirectory(dir=tools_module.PROJECT) as root:
            path = Path(root) / "sample.py"
            path.write_text("def value():\n    return 'old'\n", encoding="utf-8")
            relative = path.relative_to(tools_module.PROJECT).as_posix()
            state_path = Path(root) / "forge_state.json"
            action = {
                "name": "update_file",
                "arguments": {
                    "path": relative,
                    "old_text": "return 'old'",
                    "new_text": "return 'new'",
                },
            }
            history = agents.get_history()
            with (
                patch.object(history, "pg", None),
                patch.object(history, "state_path", state_path),
                patch.object(agents, "_patch_impact", return_value=[]),
                patch.object(
                    agents, "_refresh_index_after_patch",
                    return_value={"graph_refresh": {"changed_files": [relative]}},
                ),
                patch.object(agents, "request_approval", return_value=True),
            ):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    applied = agents._execute_action(action)
                self.assertTrue(applied["result"]["ok"])
                self.assertIn("+    return 'new'", output.getvalue())
                change_id = applied["result"]["change_id"]
                self.assertEqual(history.get_patch(change_id)["status"], "applied")

                with contextlib.redirect_stdout(io.StringIO()):
                    rollback = agents._execute_action({
                        "name": "rollback_file_change",
                        "arguments": {"change_id": change_id},
                    })
                self.assertTrue(rollback["result"]["ok"])
                self.assertIn("return 'old'", path.read_text(encoding="utf-8"))

                with contextlib.redirect_stdout(io.StringIO()) as deletion:
                    deleted = agents._execute_action({
                        "name": "delete_file", "arguments": {"path": relative},
                    })
                self.assertTrue(deleted["result"]["ok"])
                self.assertIn("+++ /dev/null", deletion.getvalue())
                self.assertFalse(path.exists())
                with contextlib.redirect_stdout(io.StringIO()):
                    restored = agents._execute_action({
                        "name": "rollback_file_change",
                        "arguments": {"change_id": deleted["result"]["change_id"]},
                    })
                self.assertTrue(restored["result"]["ok"])
                self.assertTrue(path.is_file())

                created_path = Path(root) / "created.py"
                created_relative = created_path.relative_to(tools_module.PROJECT).as_posix()
                with contextlib.redirect_stdout(io.StringIO()) as additions:
                    created = agents._execute_action({
                        "name": "generate_file",
                        "arguments": {
                            "path": created_relative,
                            "content": "def added():\n    return True\n",
                        },
                    })
                self.assertTrue(created["result"]["ok"])
                self.assertIn("--- /dev/null", additions.getvalue())
                self.assertIn("+def added", additions.getvalue())
                with contextlib.redirect_stdout(io.StringIO()):
                    removed = agents._execute_action({
                        "name": "rollback_file_change",
                        "arguments": {"change_id": created["result"]["change_id"]},
                    })
                self.assertTrue(removed["result"]["ok"])
                self.assertFalse(created_path.exists())

                with patch.object(agents, "request_approval", return_value=False):
                    rejected = agents._execute_action(action)
                self.assertTrue(rejected["result"]["approval_denied"])
                self.assertEqual(history.get_patch(rejected["result"]["change_id"])["status"], "rejected")
                self.assertIn("return 'old'", path.read_text(encoding="utf-8"))

                def edit_while_waiting(name, arguments, reason, preview=None):
                    """Simulate another process changing the file during approval."""
                    self.assertEqual(name, "update_file")
                    self.assertEqual(arguments["path"], relative)
                    self.assertTrue(reason)
                    self.assertIn("return 'new'", preview["diff"])
                    path.write_text("external edit\n", encoding="utf-8")
                    return True

                with patch.object(agents, "request_approval", side_effect=edit_while_waiting):
                    conflict = agents._execute_action(action)
                self.assertFalse(conflict["result"]["ok"])
                self.assertIn("changed after review", conflict["result"]["error"])
                self.assertEqual(path.read_text(encoding="utf-8"), "external edit\n")

    def test_applied_patch_refreshes_the_actual_ast_graph(self):
        """Successful file application updates indexed graph entities immediately."""
        with tempfile.TemporaryDirectory(dir=tools_module.PROJECT) as root:
            root_path = Path(root)
            source = root_path / "module.py"
            source.write_text("def before():\n    return 1\n", encoding="utf-8")
            indexer = CodebaseKnowledgeBase(root_path, root_path / ".index")

            def fake_embed(text):
                """Return a stable local vector for the patch-index test."""
                return [1.0, float(len(text) % 5)]

            indexer._embed = fake_embed
            indexer.index()
            relative = source.relative_to(tools_module.PROJECT).as_posix()
            state_path = root_path / "forge_state.json"
            try:
                with (
                    patch.object(agents, "get_codebase", return_value=indexer),
                    patch.object(agents, "_patch_impact", return_value=[]),
                    patch.object(agents.get_history(), "pg", None),
                    patch.object(agents.get_history(), "state_path", state_path),
                    patch.object(agents, "request_approval", return_value=True),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    result = agents._execute_action({
                        "name": "update_file",
                        "arguments": {
                            "path": relative,
                            "old_text": "def before():\n    return 1",
                            "new_text": "def after():\n    return 2",
                        },
                    })
                self.assertTrue(result["result"]["ok"])
                self.assertIn("entity:module.py::after", indexer.graph)
                self.assertNotIn("entity:module.py::before", indexer.graph)
            finally:
                indexer.close()

    def test_patch_preserves_windows_line_endings(self):
        """Keep CRLF files unchanged outside the approved source lines."""
        with tempfile.TemporaryDirectory(dir=tools_module.PROJECT) as root:
            path = Path(root) / "windows.py"
            original = b"def value():\r\n    return 'old'\r\n"
            path.write_bytes(original)
            relative = path.relative_to(tools_module.PROJECT).as_posix()
            with (
                patch.object(agents, "_patch_impact", return_value=[]),
                patch.object(agents, "_refresh_index_after_patch", return_value={}),
                patch.object(agents, "request_approval", return_value=True),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                result = agents._execute_action({
                    "name": "update_file",
                    "arguments": {
                        "path": relative,
                        "old_text": "return 'old'",
                        "new_text": "return 'new'",
                    },
                })

            self.assertTrue(result["result"]["ok"])
            updated = path.read_bytes()
            self.assertEqual(updated.count(b"\r\n"), 2)
            self.assertNotIn(b"\n", updated.replace(b"\r\n", b""))

    def test_task_progress_persists_and_resumes_by_task_id(self):
        """Save task IDs locally and restore the existing graph at its next stage."""
        with tempfile.TemporaryDirectory(dir=tools_module.PROJECT) as root:
            state_path = Path(root) / "forge_state.json"
            tasks = [
                {
                    "id": "task-first", "name": "Create model",
                    "description": "Implement the model.", "dependencies": [],
                    "affected_files": ["model.py"], "status": "in_progress",
                    "attempts": 0, "error": "",
                },
                {
                    "id": "task-tests", "name": "Test model",
                    "description": "Verify the model.", "dependencies": ["task-first"],
                    "affected_files": ["tests.py"], "status": "pending",
                    "attempts": 0, "error": "",
                },
            ]
            state = {
                "user_input": "Implement and test the model.",
                "tasks": tasks, "files": [{"path": "model.py"}],
                "file_index": 0, "generated_files": {}, "build_active": True,
                "pending_actions": [], "tool_results": [], "tool_purpose": "build_write",
            }
            store = agents.get_history()
            with (
                patch.object(store, "pg", None),
                patch.object(store, "state_path", state_path),
            ):
                store.save_task_run("run-one", "run-one", state, tasks, "in_progress")
                self.assertEqual(store.list_tasks()[0]["id"], "task-first")
                restored = agents._resume_state("task-first")

            self.assertTrue(restored["resume_mode"])
            self.assertEqual(restored["session_id"], "run-one")
            self.assertEqual(agents.route_after_resume(restored), "generator")
            plan = {
                "tasks": [
                    {"name": "One", "description": "First."},
                    {"name": "Two", "description": "Second.", "depends_on": ["One"]},
                ]
            }
            normalized = agents._normalise_tasks(
                plan, [{"path": "one.py"}, {"path": "two.py"}]
            )
            self.assertNotEqual(normalized[0]["id"], normalized[1]["id"])
            self.assertEqual(normalized[1]["dependencies"], [normalized[0]["id"]])
            completed = agents._task_status_for_write(
                {"tasks": normalized},
                [
                    {"tool": "write_file", "arguments": {"path": "one.py"}, "result": {"ok": True}},
                    {"tool": "write_file", "arguments": {"path": "two.py"}, "result": {"ok": True}},
                ],
                {"ok": True},
                "pytest -q",
            )
            self.assertTrue(all(task["status"] == "completed" for task in completed))
            retry = [dict(normalized[0], status="failed", attempts=0)]
            agents._task_progress(retry, ["one.py"], "in_progress", retry=True)
            self.assertEqual(retry[0]["attempts"], 1)

    def test_resumed_task_continues_through_the_existing_langgraph(self):
        """Resume saved work through generation, approval, tests, and completion."""
        class FakeCodebase:
            """Provide retrieval context without touching a live vector service."""

            def index(self):
                """Report a clean graph refresh."""
                return {"changed_files": [], "deleted_files": [], "parse_errors": []}

            def retrieve(self, query):
                """Return a small context string for the resumed request."""
                return f"Saved graph context for {query}."

        def execute(action):
            """Return successful outcomes for file and test tool calls."""
            result = {"ok": True, "returncode": 0}
            return {
                "tool": action["name"],
                "arguments": action.get("arguments", {}),
                "result": result,
            }

        state = agents._initial_state("Implement the saved model.", "run-resume")
        state.update({
            "resume_mode": True,
            "route": "resume",
            "build_active": True,
            "plan": {"project_summary": "Saved model build."},
            "files": [{"path": "model.py", "purpose": "Implement the model."}],
            "file_index": 0,
            "generated_files": {},
            "tasks": [{
                "id": "task-resume", "name": "Implement model",
                "description": "Create model.py.", "dependencies": [],
                "affected_files": ["model.py"], "status": "in_progress",
                "attempts": 0, "error": "",
            }],
            "test_command": "pytest -q",
            "tool_purpose": "build_write",
        })
        responses = [
            SimpleNamespace(message=SimpleNamespace(
                content="def answer():\n    return 42", tool_calls=[]
            )),
            SimpleNamespace(message=SimpleNamespace(content="[DONE]", tool_calls=[])),
        ]
        with (
            patch.object(agents, "get_codebase", return_value=FakeCodebase()),
            patch.object(agents, "_model", side_effect=responses),
            patch.object(agents, "_execute_action", side_effect=execute),
            patch.object(agents.history, "record"),
            patch.object(agents.history, "save_task_run"),
        ):
            result = agents.app.invoke(state, config={"recursion_limit": 20})

        self.assertEqual(result["tasks"][0]["status"], "completed")
        self.assertEqual(result["test_summary"], "Tests passed: pytest -q")
