"""Agent sessions, approvals and version control over the HTTP API.

The LangGraph run itself needs a local model and minutes of wall clock, so the
graph is replaced here by a stand-in that uses the *real* harness runtime hooks
— `emit`, `request_approval` and the file tools — against the real workspace.
What these tests cover is therefore the integration this service owns: event
streaming, transcript persistence, the approval round-trip, and the agent's
writes reaching the shared document.
"""
import json
import threading

import pytest

from server.agentcore import runner as runner_module
from server.harness_bridge import harness_runtime
from server.realtime.collab import documents


def _sse_events(response) -> list[dict]:
    """Parse the data frames out of a Server-Sent Events body."""
    events = []
    for line in response.text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


@pytest.fixture()
def fake_graph(monkeypatch):
    """Replace the LangGraph run with a scripted one using the real hooks."""

    def install(script):
        def stream_turn(user_input, session_id=None, resume_task_id=""):
            yield from script(user_input)

        monkeypatch.setattr(runner_module.harness_agents, "stream_turn", stream_turn)
        monkeypatch.setattr(
            runner_module.harness_agents, "final_message",
            lambda merged: merged.get("final", "Done."),
        )
        monkeypatch.setattr(
            runner_module.harness_agents, "run_status_for",
            lambda merged: merged.get("status", "completed"),
        )

    return install


def _workspace(client, owner, name="Agent"):
    """Create a workspace and return its id."""
    return client.post(
        "/api/workspaces", json={"name": name}, headers=owner["headers"]
    ).json()["id"]


def test_agent_sessions_are_listed_shared_or_private(client, make_user):
    """A shared session is the workspace's; a private one is its author's."""
    owner = make_user("Ada")
    other = make_user("Ben")
    workspace = _workspace(client, owner)
    client.post(
        f"/api/workspaces/{workspace}/members",
        json={"email": other["email"], "role": "editor"},
        headers=owner["headers"],
    )

    shared = client.post(
        f"/api/workspaces/{workspace}/agent/sessions",
        json={"title": "Shared", "visibility": "shared"},
        headers=owner["headers"],
    )
    assert shared.status_code == 201
    private = client.post(
        f"/api/workspaces/{workspace}/agent/sessions",
        json={"title": "Private", "visibility": "private"},
        headers=owner["headers"],
    ).json()

    visible = client.get(
        f"/api/workspaces/{workspace}/agent/sessions", headers=other["headers"]
    ).json()
    assert [item["title"] for item in visible] == ["Shared"]

    refused = client.get(
        f"/api/workspaces/{workspace}/agent/sessions/{private['id']}",
        headers=other["headers"],
    )
    assert refused.status_code == 403


def test_a_run_streams_events_and_persists_its_transcript(
    client, make_user, fake_graph
):
    """Events reach a subscriber and are replayable after the run."""
    owner = make_user("Ada")
    workspace = _workspace(client, owner)

    def script(user_input):
        harness_runtime.emit("codebase", "Indexed 2 files.", changed_files=["main.py"])
        yield "retrieve", {"retrieval_context": "main.py: greet()"}
        yield "intent_router", {"route": "llm"}
        yield "__end__", {"final": f"You asked: {user_input}", "status": "completed"}

    fake_graph(script)
    session = client.post(
        f"/api/workspaces/{workspace}/agent/sessions",
        json={"title": "Explain"}, headers=owner["headers"],
    ).json()["id"]

    base = f"/api/workspaces/{workspace}/agent/sessions/{session}"
    accepted = client.post(
        f"{base}/messages", json={"message": "What is here?"},
        headers=owner["headers"],
    )
    assert accepted.status_code == 202, accepted.text

    _wait_for_idle(client, owner, base)

    detail = client.get(base, headers=owner["headers"]).json()
    kinds = [item["kind"] for item in detail["messages"]]
    assert kinds[0] == "message" and detail["messages"][0]["role"] == "user"
    assert "context" in kinds, kinds
    assert "run.started" in kinds, kinds
    assert detail["messages"][-1]["message"] == "You asked: What is here?"
    assert detail["session"]["status"] == "idle"


def test_an_approved_write_reaches_the_shared_document(
    client, make_user, fake_graph
):
    """RITZZ's write lands in the live document, not only on disk."""
    owner = make_user("Ada")
    workspace = _workspace(client, owner)
    client.put(
        f"/api/workspaces/{workspace}/files/content",
        json={"path": "main.py", "content": "ORIGINAL = 1\n"},
        headers=owner["headers"],
    )

    def script(user_input):
        from tools import execute_tool

        result = execute_tool("write_file", {"path": "main.py",
                                             "content": "CHANGED = 2\n"})
        if result.get("needs_approval"):
            granted = harness_runtime.request_approval(
                "write_file", {"path": "main.py"}, "Writing project files.",
                {"change_id": "c1", "path": "main.py",
                 "diff": "-ORIGINAL = 1\n+CHANGED = 2\n",
                 "additions": 1, "deletions": 1},
            )
            result = (
                execute_tool("write_file", {"path": "main.py",
                                            "content": "CHANGED = 2\n"},
                             approved=True)
                if granted
                else {"ok": False, "approval_denied": True}
            )
        result = dict(result)
        result["change_id"] = "c1"
        yield "tools", {
            "tool_results": [
                {"tool": "write_file",
                 "arguments": {"path": "main.py", "content": "CHANGED = 2\n"},
                 "result": result}
            ]
        }
        yield "__end__", {"final": "Applied.", "status": "completed"}

    fake_graph(script)
    session = client.post(
        f"/api/workspaces/{workspace}/agent/sessions",
        json={"title": "Edit"}, headers=owner["headers"],
    ).json()["id"]
    base = f"/api/workspaces/{workspace}/agent/sessions/{session}"

    assert client.post(
        f"{base}/messages", json={"message": "Change main.py"},
        headers=owner["headers"],
    ).status_code == 202

    approval = _wait_for_approval(client, owner, workspace)
    assert approval["path"] == "main.py"
    assert "CHANGED = 2" in approval["diff"]

    decided = client.post(
        f"/api/workspaces/{workspace}/agent/approvals/{approval['id']}",
        json={"approved": True}, headers=owner["headers"],
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["delivered"] is True

    _wait_for_idle(client, owner, base)

    # The file changed, and the live document a collaborator is editing agrees.
    content = client.get(
        f"/api/workspaces/{workspace}/files/content?path=main.py",
        headers=owner["headers"],
    ).json()
    assert content["content"] == "CHANGED = 2\n"
    assert content["live"] is True
    live = documents.peek(workspace, "main.py")
    assert live is not None and live.content() == "CHANGED = 2\n"


def test_a_rejected_change_writes_nothing(client, make_user, fake_graph):
    """Rejecting an approval leaves the workspace exactly as it was."""
    owner = make_user("Ada")
    workspace = _workspace(client, owner)
    client.put(
        f"/api/workspaces/{workspace}/files/content",
        json={"path": "main.py", "content": "KEEP = 1\n"},
        headers=owner["headers"],
    )

    def script(user_input):
        from tools import execute_tool

        granted = harness_runtime.request_approval(
            "write_file", {"path": "main.py"}, "Writing project files.",
            {"change_id": "c2", "path": "main.py", "diff": "+WIPED = 0\n"},
        )
        if granted:
            execute_tool("write_file", {"path": "main.py", "content": "WIPED = 0\n"},
                         approved=True)
        yield "__end__", {"final": "Nothing was applied.", "status": "completed"}

    fake_graph(script)
    session = client.post(
        f"/api/workspaces/{workspace}/agent/sessions",
        json={"title": "Reject"}, headers=owner["headers"],
    ).json()["id"]
    base = f"/api/workspaces/{workspace}/agent/sessions/{session}"
    client.post(f"{base}/messages", json={"message": "Wipe it"},
                headers=owner["headers"])

    approval = _wait_for_approval(client, owner, workspace)
    client.post(
        f"/api/workspaces/{workspace}/agent/approvals/{approval['id']}",
        json={"approved": False, "note": "no"}, headers=owner["headers"],
    )
    _wait_for_idle(client, owner, base)

    content = client.get(
        f"/api/workspaces/{workspace}/files/content?path=main.py",
        headers=owner["headers"],
    ).json()
    assert content["content"] == "KEEP = 1\n"

    # The same decision cannot be made twice.
    again = client.post(
        f"/api/workspaces/{workspace}/agent/approvals/{approval['id']}",
        json={"approved": True}, headers=owner["headers"],
    )
    assert again.status_code == 409


def test_a_viewer_cannot_approve_a_change(client, make_user, fake_graph):
    """Approval is an edit, so a read-only member may not give it."""
    owner = make_user("Ada")
    viewer = make_user("Cleo")
    workspace = _workspace(client, owner)
    client.post(
        f"/api/workspaces/{workspace}/members",
        json={"email": viewer["email"], "role": "viewer"},
        headers=owner["headers"],
    )

    def script(user_input):
        harness_runtime.request_approval(
            "write_file", {"path": "main.py"}, "Writing project files.",
            {"change_id": "c3", "path": "main.py", "diff": "+X = 1\n"},
        )
        yield "__end__", {"final": "Done.", "status": "completed"}

    fake_graph(script)
    session = client.post(
        f"/api/workspaces/{workspace}/agent/sessions",
        json={"title": "Guard"}, headers=owner["headers"],
    ).json()["id"]
    base = f"/api/workspaces/{workspace}/agent/sessions/{session}"
    client.post(f"{base}/messages", json={"message": "Edit"},
                headers=owner["headers"])

    approval = _wait_for_approval(client, owner, workspace)
    refused = client.post(
        f"/api/workspaces/{workspace}/agent/approvals/{approval['id']}",
        json={"approved": True}, headers=viewer["headers"],
    )
    assert refused.status_code == 403
    client.post(
        f"/api/workspaces/{workspace}/agent/approvals/{approval['id']}",
        json={"approved": False}, headers=owner["headers"],
    )
    _wait_for_idle(client, owner, base)


def test_version_control_round_trip(client, make_user):
    """Commit, diff, branch and checkout against the shared working tree."""
    owner = make_user("Ada")
    workspace = _workspace(client, owner, "VCS")
    base = f"/api/workspaces/{workspace}/vcs"
    headers = owner["headers"]

    status = client.get(f"{base}/status", headers=headers).json()
    assert set(status["added"]) == {"main.py", "README.md"}
    assert status["clean"] is False

    first = client.post(f"{base}/commits", json={"message": "Initial"},
                        headers=headers)
    assert first.status_code == 201, first.text
    assert client.get(f"{base}/status", headers=headers).json()["clean"] is True
    assert client.post(f"{base}/commits", json={"message": "Nothing"},
                       headers=headers).status_code == 409

    client.put(
        f"/api/workspaces/{workspace}/files/content",
        json={"path": "main.py", "content": "VALUE = 42\n"}, headers=headers,
    )
    dirty = client.get(f"{base}/status", headers=headers).json()
    assert dirty["modified"] == ["main.py"]
    diff = client.get(f"{base}/diff?path=main.py", headers=headers).json()
    assert "+VALUE = 42" in diff["diff"]

    assert client.post(f"{base}/branches", json={"name": "feature"},
                       headers=headers).status_code == 201
    assert client.post(f"{base}/branches", json={"name": "feature"},
                       headers=headers).status_code == 409
    # Switching away would lose the uncommitted change, so it is refused.
    assert client.post(f"{base}/branches/feature/checkout",
                       headers=headers).status_code == 409

    second = client.post(f"{base}/commits", json={"message": "Second"},
                         headers=headers)
    assert second.status_code == 201
    assert client.post(f"{base}/branches/feature/checkout",
                       headers=headers).status_code == 200
    restored = client.get(
        f"/api/workspaces/{workspace}/files/content?path=main.py", headers=headers
    ).json()
    assert "VALUE = 42" not in restored["content"]

    detail = client.get(f"{base}/commits/{second.json()['id']}",
                        headers=headers).json()
    assert [item["path"] for item in detail["files"]] == ["main.py"]
    assert len(client.get(f"{base}/commits?branch=main", headers=headers).json()) == 2


def test_a_viewer_cannot_commit(client, make_user):
    """Source control respects the same roles as the file API."""
    owner = make_user("Ada")
    viewer = make_user("Cleo")
    workspace = _workspace(client, owner, "VCS roles")
    client.post(
        f"/api/workspaces/{workspace}/members",
        json={"email": viewer["email"], "role": "viewer"},
        headers=owner["headers"],
    )
    refused = client.post(
        f"/api/workspaces/{workspace}/vcs/commits",
        json={"message": "Mine now"}, headers=viewer["headers"],
    )
    assert refused.status_code == 403
    assert client.get(
        f"/api/workspaces/{workspace}/vcs/status", headers=viewer["headers"]
    ).status_code == 200


# ---- helpers -------------------------------------------------------------


def _wait_for_approval(client, user, workspace, timeout=10.0):
    """Poll until the run parks on an approval, or fail the test."""
    deadline = threading.Event()
    for _ in range(int(timeout * 20)):
        pending = client.get(
            f"/api/workspaces/{workspace}/agent/approvals",
            headers=user["headers"],
        ).json()
        if pending:
            return pending[0]
        deadline.wait(0.05)
    raise AssertionError("RITZZ never requested approval.")


def _wait_for_idle(client, user, base, timeout=15.0):
    """Poll until the session reports it is no longer running."""
    waiter = threading.Event()
    for _ in range(int(timeout * 20)):
        detail = client.get(base, headers=user["headers"]).json()
        if not detail["running"]:
            return detail
        waiter.wait(0.05)
    raise AssertionError("The agent run never finished.")
