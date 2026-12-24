"""Presence and collaborative editing over the WebSocket endpoints."""
import base64

from pycrdt import Doc, Text


def _replica(sync_frame: dict) -> tuple[Doc, Text]:
    """Build a client-side replica from the server's opening sync frame."""
    doc = Doc()
    text = Text()
    doc["content"] = text
    doc.apply_update(base64.b64decode(sync_frame["update"]))
    return doc, text


def _local_edit(doc: Doc, edit) -> str:
    """Apply a local edit and return the base64 update to send upstream."""
    before = doc.get_state()
    with doc.transaction():
        edit()
    return base64.b64encode(doc.get_update(before)).decode("ascii")


def _workspace_with(client, owner, *collaborators):
    """Create a workspace and add each collaborator at the given role."""
    workspace = client.post(
        "/api/workspaces", json={"name": "Realtime"}, headers=owner["headers"]
    ).json()
    for person, role in collaborators:
        client.post(
            f"/api/workspaces/{workspace['id']}/members",
            json={"email": person["email"], "role": role},
            headers=owner["headers"],
        )
    return workspace


def test_presence_shows_who_is_editing_which_file(client, make_user):
    """Members see each other arrive, move between files, and leave."""
    owner = make_user("Ada")
    editor = make_user("Ben")
    workspace = _workspace_with(client, owner, (editor, "editor"))
    url = f"/ws/workspace/{workspace['id']}"

    with client.websocket_connect(f"{url}?token={owner['token']}") as ada:
        opening = ada.receive_json()
        assert opening["type"] == "presence.state"
        assert opening["payload"]["role"] == "owner"
        assert opening["payload"]["members"] == []

        with client.websocket_connect(f"{url}?token={editor['token']}") as ben:
            ben_opening = ben.receive_json()
            assert len(ben_opening["payload"]["members"]) == 1

            joined = ada.receive_json()
            assert joined["type"] == "presence.join"
            assert joined["payload"]["user"]["name"] == "Ben"

            ben.send_json({
                "type": "presence.update",
                "payload": {"path": "main.py", "cursor": {"line": 3, "column": 7}},
            })
            moved = ada.receive_json()
            assert moved["type"] == "presence.update"
            assert moved["payload"]["path"] == "main.py"
            assert moved["payload"]["cursor"] == {"line": 3, "column": 7}

            live = client.get(
                f"/api/workspaces/{workspace['id']}/presence", headers=owner["headers"]
            ).json()
            assert {item["user"]["name"] for item in live} == {"Ada", "Ben"}

        left = ada.receive_json()
        assert left["type"] == "presence.leave"
        assert left["payload"]["user"]["name"] == "Ben"


def test_simultaneous_edits_merge_without_overwriting(client, make_user):
    """Two editors typing at once both keep their work."""
    owner = make_user("Ada")
    editor = make_user("Ben")
    workspace = _workspace_with(client, owner, (editor, "editor"))
    base = f"/api/workspaces/{workspace['id']}/files"
    client.put(
        f"{base}/content",
        json={"path": "app.py", "content": "def middle():\n    return 0\n"},
        headers=owner["headers"],
    )
    doc_url = f"/ws/doc/{workspace['id']}?path=app.py"

    with client.websocket_connect(f"{doc_url}&token={owner['token']}") as ada_socket:
        ada_doc, ada_text = _replica(ada_socket.receive_json())
        with client.websocket_connect(f"{doc_url}&token={editor['token']}") as ben_socket:
            ben_doc, ben_text = _replica(ben_socket.receive_json())
            assert str(ada_text) == str(ben_text) == "def middle():\n    return 0\n"

            # Neither has seen the other's change when they make their own.
            ada_update = _local_edit(
                ada_doc, lambda: ada_text.insert(0, '"""Top of file."""\n')
            )
            ben_update = _local_edit(
                ben_doc, lambda: ben_text.__iadd__("\ndef tail():\n    return 1\n")
            )
            ada_socket.send_json({"type": "update", "update": ada_update})
            ben_socket.send_json({"type": "update", "update": ben_update})

            # Each receives the other's update and converges.
            ben_doc.apply_update(base64.b64decode(ben_socket.receive_json()["update"]))
            ada_doc.apply_update(base64.b64decode(ada_socket.receive_json()["update"]))

    merged = str(ada_text)
    assert str(ben_text) == merged
    for expected in ('"""Top of file."""', "def middle():", "def tail():"):
        assert expected in merged, f"{expected} was lost in the merge"

    # And the merge is what reaches disk, not either editor's private copy.
    saved = client.get(
        f"{base}/content", params={"path": "app.py"}, headers=owner["headers"]
    ).json()
    assert saved["content"] == merged


def test_viewers_cannot_edit_a_shared_document(client, make_user):
    """A read-only member receives the document but cannot change it."""
    owner = make_user("Ada")
    viewer = make_user("Cleo")
    workspace = _workspace_with(client, owner, (viewer, "viewer"))
    client.put(
        f"/api/workspaces/{workspace['id']}/files/content",
        json={"path": "app.py", "content": "ORIGINAL = True\n"},
        headers=owner["headers"],
    )
    url = f"/ws/doc/{workspace['id']}?path=app.py&token={viewer['token']}"

    with client.websocket_connect(url) as socket:
        opening = socket.receive_json()
        assert opening["can_edit"] is False
        doc, text = _replica(opening)
        assert str(text) == "ORIGINAL = True\n"

        update = _local_edit(doc, lambda: text.insert(0, "SNEAKY = 1\n"))
        socket.send_json({"type": "update", "update": update})
        rejection = socket.receive_json()
        assert rejection["type"] == "rejected"
        assert "read-only" in rejection["reason"]

    stored = client.get(
        f"/api/workspaces/{workspace['id']}/files/content",
        params={"path": "app.py"}, headers=owner["headers"],
    ).json()
    assert stored["content"] == "ORIGINAL = True\n"


def test_non_members_are_refused_both_sockets(client, make_user):
    """Someone outside the workspace cannot open either socket."""
    from starlette.websockets import WebSocketDisconnect
    import pytest

    owner = make_user("Ada")
    stranger = make_user("Dev")
    workspace = _workspace_with(client, owner)

    for url in (
        f"/ws/workspace/{workspace['id']}?token={stranger['token']}",
        f"/ws/doc/{workspace['id']}?path=main.py&token={stranger['token']}",
    ):
        with pytest.raises(WebSocketDisconnect) as refused:
            with client.websocket_connect(url) as socket:
                socket.receive_json()
        assert refused.value.code == 4403


def test_server_side_writes_keep_non_ascii_text_intact(client, make_user):
    """A save must not corrupt text above U+007F.

    A Yrs text counts UTF-8 bytes, while Python counts characters. When the
    two were mixed, writing over a file containing an em dash — which the
    starter `main.py` has — truncated or wiped it, so this pins the units.
    """
    owner = make_user("Ada")
    workspace = client.post(
        "/api/workspaces", json={"name": "Unicode"}, headers=owner["headers"]
    ).json()["id"]
    base = f"/api/workspaces/{workspace}/files/content"

    for content in (
        "KEEP = 1\n",                       # replaces the em-dash starter file
        "# caf\u00e9 \u2014 r\u00e9sum\u00e9\n",
        "# caf\u00e9 \u2014 r\u00e9sum\u00e9 \U0001F600\n",
        "a\U0001F600b\n",
        "",
    ):
        assert client.put(
            base, json={"path": "main.py", "content": content},
            headers=owner["headers"],
        ).status_code == 200
        read = client.get(f"{base}?path=main.py", headers=owner["headers"]).json()
        assert read["content"] == content, f"round trip changed {content!r}"
