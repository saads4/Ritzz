"""Accounts, workspaces, membership roles and file operations."""


def test_signup_login_and_session(client, make_user):
    """A new account can sign in and identify itself."""
    user = make_user("Ada")
    assert client.get("/api/auth/me").status_code == 401

    me = client.get("/api/auth/me", headers=user["headers"])
    assert me.status_code == 200
    assert me.json()["email"] == user["email"]

    duplicate = client.post(
        "/api/auth/signup",
        json={"email": user["email"], "name": "Ada", "password": "a-good-password"},
    )
    assert duplicate.status_code == 409

    bad = client.post(
        "/api/auth/login", json={"email": user["email"], "password": "wrong-password"}
    )
    assert bad.status_code == 401
    assert "Incorrect email or password" in bad.json()["detail"]


def test_workspace_creation_seeds_a_working_tree(client, make_user):
    """A new workspace starts with runnable files and an owner."""
    owner = make_user("Ada")
    created = client.post(
        "/api/workspaces", json={"name": "Payments"}, headers=owner["headers"]
    )
    assert created.status_code == 201, created.text
    workspace = created.json()
    assert workspace["role"] == "owner"
    assert workspace["member_count"] == 1

    tree = client.get(
        f"/api/workspaces/{workspace['id']}/files", headers=owner["headers"]
    ).json()
    names = {node["name"] for node in tree["tree"]}
    assert {"main.py", "README.md"} <= names


def test_members_roles_and_agent_permission_boundary(client, make_user):
    """Roles gate the API, and the harness sees the same role."""
    owner = make_user("Ada")
    editor = make_user("Ben")
    viewer = make_user("Cleo")
    stranger = make_user("Dev")

    workspace = client.post(
        "/api/workspaces", json={"name": "Shared"}, headers=owner["headers"]
    ).json()
    base = f"/api/workspaces/{workspace['id']}"

    for person, role in ((editor, "editor"), (viewer, "viewer")):
        added = client.post(
            f"{base}/members",
            json={"email": person["email"], "role": role},
            headers=owner["headers"],
        )
        assert added.status_code == 201, added.text
        assert added.json()["status"] == "added"

    members = client.get(f"{base}/members", headers=owner["headers"]).json()
    assert {item["role"] for item in members} == {"owner", "editor", "viewer"}

    # A non-member sees nothing at all.
    assert client.get(f"{base}/files", headers=stranger["headers"]).status_code == 403

    # A viewer may read but not write.
    assert client.get(f"{base}/files", headers=viewer["headers"]).status_code == 200
    blocked = client.put(
        f"{base}/files/content",
        json={"path": "main.py", "content": "print('nope')"},
        headers=viewer["headers"],
    )
    assert blocked.status_code == 403
    assert "viewer role" in blocked.json()["detail"]

    # An editor may write.
    allowed = client.put(
        f"{base}/files/content",
        json={"path": "main.py", "content": "print('yes')"},
        headers=editor["headers"],
    )
    assert allowed.status_code == 200

    # An editor cannot manage membership; an admin can.
    assert client.post(
        f"{base}/members",
        json={"email": stranger["email"], "role": "editor"},
        headers=editor["headers"],
    ).status_code == 403
    promoted = client.patch(
        f"{base}/members/{editor['id']}", json={"role": "admin"}, headers=owner["headers"]
    )
    assert promoted.status_code == 200
    assert client.post(
        f"{base}/members",
        json={"email": stranger["email"], "role": "editor"},
        headers=editor["headers"],
    ).status_code == 201

    # Nobody may remove the owner, and nobody may grant above their own role.
    assert client.delete(
        f"{base}/members/{owner['id']}", headers=editor["headers"]
    ).status_code == 409
    assert client.post(
        f"{base}/members", json={"email": "x@example.com", "role": "owner"},
        headers=editor["headers"],
    ).status_code == 403

    # The harness policy must reach the same verdict for the same roles.
    from server.harness_bridge import harness_runtime
    from permission import check

    with harness_runtime.bind(root=".", actor={"id": viewer["id"], "name": "Cleo",
                                               "role": "viewer"}):
        assert check("write_file", {"path": "main.py"})[0] == "deny"
    with harness_runtime.bind(root=".", actor={"id": editor["id"], "name": "Ben",
                                               "role": "editor"}):
        assert check("write_file", {"path": "main.py"})[0] == "ask"


def test_file_lifecycle_and_path_safety(client, make_user):
    """Files can be created, saved, renamed and deleted, and cannot escape."""
    owner = make_user("Ada")
    workspace = client.post(
        "/api/workspaces", json={"name": "Files"}, headers=owner["headers"]
    ).json()
    base = f"/api/workspaces/{workspace['id']}/files"
    headers = owner["headers"]

    assert client.post(
        base, json={"path": "src/utils/helpers.py", "type": "file"}, headers=headers
    ).status_code == 201
    assert client.put(
        f"{base}/content",
        json={"path": "src/utils/helpers.py", "content": "VALUE = 1\n"},
        headers=headers,
    ).status_code == 200
    read = client.get(
        f"{base}/content", params={"path": "src/utils/helpers.py"}, headers=headers
    )
    assert read.json()["content"] == "VALUE = 1\n"

    renamed = client.patch(
        base,
        json={"path": "src/utils/helpers.py", "new_path": "src/utils/tools.py"},
        headers=headers,
    )
    assert renamed.status_code == 200
    assert client.get(
        f"{base}/content", params={"path": "src/utils/helpers.py"}, headers=headers
    ).status_code == 404

    assert client.post(
        base, json={"path": "src/utils/tools.py", "type": "file"}, headers=headers
    ).status_code == 409

    for escape in ("../outside.py", "..\\outside.py", "src/../../outside.py"):
        response = client.put(
            f"{base}/content", json={"path": escape, "content": "x"}, headers=headers
        )
        assert response.status_code == 400, f"{escape} was not rejected"

    removed = client.delete(base, params={"path": "src"}, headers=headers)
    assert removed.status_code == 200
    assert "src/utils/tools.py" in removed.json()["removed"]


def test_activity_feed_records_contributions(client, make_user):
    """Every change is attributed in the workspace activity feed."""
    owner = make_user("Ada")
    workspace = client.post(
        "/api/workspaces", json={"name": "Tracked"}, headers=owner["headers"]
    ).json()
    base = f"/api/workspaces/{workspace['id']}"
    client.post(
        f"{base}/files", json={"path": "notes.md", "type": "file"},
        headers=owner["headers"],
    )
    feed = client.get(f"{base}/activity", headers=owner["headers"]).json()
    kinds = {item["kind"] for item in feed}
    assert "file.created" in kinds and "workspace.created" in kinds
    assert all(item["actor_name"] == "Ada" for item in feed if item["actor_id"])
