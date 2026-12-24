"""The router must not turn a request to change code into a chat reply.

The classifier is a small model emitting JSON. When its answer cannot be read,
the route falls back to plain chat -- which for "fix this bug" means the model
describes a fix it never applies. These cover the extraction that was failing
and the safety net behind it.
"""
import agents


class TestJsonExtraction:
    def test_json_quoted_inside_reasoning_does_not_break_the_real_object(self):
        raw = (
            'I could call {"command": "update_file", "arguments": {"path": "a.py"}}\n'
            "but let me decide the route first.\n"
            '</think>\n{"route": "planner"}'
        )
        assert agents._json_object(raw) == {"route": "planner"}

    def test_the_first_balanced_object_wins_without_a_marker(self):
        raw = 'Here you go:\n{"route": "llm"}\nand some trailing talk with a } brace'
        assert agents._json_object(raw) == {"route": "llm"}

    def test_a_fenced_object_still_parses(self):
        assert agents._json_object('```json\n{"route": "tools"}\n```') == {"route": "tools"}

    def test_braces_inside_strings_are_not_counted(self):
        raw = '{"note": "a } brace in text", "route": "planner"}'
        assert agents._json_object(raw)["route"] == "planner"

    def test_output_with_no_object_is_rejected(self):
        import pytest
        with pytest.raises(ValueError):
            agents._json_object("No JSON here at all.")


class TestForcedRoute:
    def test_a_request_to_run_tests_and_fix_them_is_planned(self):
        assert agents._forced_route(
            "Run the tests with python -m pytest -q. They fail. Find the cause "
            "in calculator.py and fix it, then confirm the tests pass."
        ) == "planner"

    def test_a_request_to_create_files_is_planned(self):
        assert agents._forced_route(
            "Create two files. strings.py with a function slugify(text)."
        ) == "planner"

    def test_a_question_is_left_to_the_classifier(self):
        assert agents._forced_route("What does this project do?") == ""

    def test_an_explanation_request_is_left_alone(self):
        assert agents._forced_route("Explain the architecture of this codebase") == ""

    def test_asking_how_a_fix_works_is_not_treated_as_a_fix(self):
        assert agents._forced_route("Explain how I would fix this bug") == ""

    def test_empty_input_forces_nothing(self):
        assert agents._forced_route("") == ""
