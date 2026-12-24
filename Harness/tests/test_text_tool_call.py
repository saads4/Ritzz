"""A call the model typed out should be taken up, but only when unambiguous.

Small local models answer "fix this bug" with the JSON for update_file instead
of emitting a call, which ends the turn with the work only described. Picking
that up must not turn prose about a tool into an action.
"""
import agents


class TestAccepted:
    def test_the_exact_reply_test_3_produced(self):
        action = agents._text_tool_call(
            '{\n  "name": "update_file",\n  "path": "calculator.py",\n'
            '  "old_text": "return a - b",\n  "new_text": "return a + b"\n}'
        )
        assert action == {
            "name": "update_file",
            "arguments": {"path": "calculator.py",
                          "old_text": "return a - b",
                          "new_text": "return a + b"},
            "source": "text",
        }

    def test_arguments_nested_under_their_own_key(self):
        action = agents._text_tool_call(
            '{"name": "read_file", "arguments": {"path": "a.py"}}')
        assert action["arguments"] == {"path": "a.py"}

    def test_a_fenced_call_is_unwrapped(self):
        action = agents._text_tool_call('```json\n{"name": "project_tree"}\n```')
        assert action["name"] == "project_tree"

    def test_reasoning_before_the_call_is_dropped(self):
        action = agents._text_tool_call(
            'I should edit the file.\n</think>\n{"name": "read_file", "path": "a.py"}')
        assert action["name"] == "read_file"


class TestRejected:
    def test_prose_that_merely_mentions_a_call_is_not_run(self):
        assert agents._text_tool_call(
            'You could call {"name": "delete_file", "path": "a.py"} to remove it.'
        ) is None

    def test_an_unknown_tool_is_not_run(self):
        assert agents._text_tool_call('{"name": "rm_rf", "path": "/"}') is None

    def test_bad_arguments_are_not_run(self):
        assert agents._text_tool_call(
            '{"name": "analyze_code_quality", "file": "a.py"}') is None

    def test_a_missing_required_argument_is_not_run(self):
        assert agents._text_tool_call('{"name": "run_command"}') is None

    def test_plain_text_is_not_a_call(self):
        assert agents._text_tool_call("I fixed the bug in calculator.py.") is None

    def test_malformed_json_is_not_a_call(self):
        assert agents._text_tool_call('{"name": "read_file", "path":}') is None


def test_a_written_call_sends_the_turn_to_the_tools_node():
    state = {"pending_actions": [{"name": "update_file", "arguments": {}}],
             "tool_calls": [], "tool_rounds": 1}
    assert agents.route_after_llm(state) == "tools"


def test_a_plain_answer_still_ends_the_turn():
    assert agents.route_after_llm(
        {"tool_calls": [], "pending_actions": [], "tool_rounds": 1}) == agents.END
