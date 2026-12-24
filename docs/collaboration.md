# Collaboration model

Three things have to hold for several developers and an AI agent to share one
workspace safely: simultaneous edits must merge, permissions must mean the same
thing everywhere, and the agent must be a participant rather than an exception.

## Simultaneous editing

Each open file becomes a `pycrdt.Doc` on the server
([`server/realtime/collab.py`](../server/realtime/collab.py)). Editors hold a
Yjs replica, exchange CRDT updates over `/ws/doc/{id}`, and converge.

```
Ada's editor ──update──▶ ┌───────────────┐ ──update──▶ Ben's editor
Ben's editor ──update──▶ │ LiveDocument  │
RITZZ patch  ──text────▶ │ pycrdt.Doc    │ ──debounce──▶ disk + VCS
                         └───────────────┘
```

Why a CRDT and not last-write-wins: the original IDE autosaved a whole file
every 900 ms, so two people on one file silently overwrote each other. A CRDT
makes concurrent insertions commute, so both edits survive without either user
resolving anything.

**Verified, not assumed.** `test_simultaneous_edits_merge_without_overwriting`
has two clients each edit a file without seeing the other's change, then
asserts both edits are present, both clients converge on identical text, and
the merge — not either private copy — is what reaches disk.

### Persistence and flushing

Every update is appended to `document_updates`, so a server restart rebuilds
the document exactly. The log is compacted to one snapshot row past 200
updates. Text is written to disk after a debounce (`RITZZ_FLUSH_DEBOUNCE`,
2 s), and `flush_workspace` forces a save before anything that reads the tree,
such as a commit or a run.

Disk is authoritative. If recording a file's metadata fails, the save still
stands and the failure is logged — the alternative loses a developer's work to
a bookkeeping error.

## Presence

`/ws/workspace/{id}` carries presence on one connection per member
([`server/realtime/hub.py`](../server/realtime/hub.py)). Each connection
publishes the file it has open plus cursor and selection, which is what drives
the avatar list, remote cursors, and "who is editing which file".

Presence is intentionally not Yjs awareness. Cursors belong with the other UI
messaging, and a single JSON channel keeps the document socket purely about
document state.

## Roles

| Role | Read | Edit files | Run / use tools | Manage members | Delete workspace |
|---|---|---|---|---|---|
| `owner` | ✓ | ✓ | ✓ | ✓ | ✓ |
| `admin` | ✓ | ✓ | ✓ | ✓ | — |
| `editor` | ✓ | ✓ | ✓ | — | — |
| `viewer` | ✓ | — | — | — | — |

A role is enforced in **two** places that must never disagree:

1. [`server/deps.py`](../server/deps.py) — `Member.require()` gates every HTTP
   route and the document socket's `can_edit` flag.
2. [`Harness/permission.py`](../Harness/permission.py) — `_role_decision()`
   runs **before** the per-tool policy, so a viewer's request to write a file is
   denied by name rather than merely queued for approval.

This is the answer to "a user should never be able to use RITZZ to bypass their
IDE permissions". The agent does not carry its own authority; it executes with
the identity of the member who asked, which `runtime.bind(actor=...)` supplies.

`test_members_roles_and_agent_permission_boundary` asserts both gates reach the
same verdict for the same roles, and the document-socket test confirms a viewer
receives the file, is told `can_edit: false`, has an update rejected, and
leaves the stored content unchanged.

## The agent as a participant

An approved RITZZ patch does not overwrite a file. `apply_server_text` diffs
against the **live** document text and applies the change as a collaborative
edit, so it:

- merges with whatever people are typing elsewhere in the file,
- appears instantly in every open editor, attributed to RITZZ,
- reaches disk through the same debounced flush as a human edit.

The harness already refused to write a file whose SHA-256 changed after the
diff was reviewed. Routing patches through the CRDT extends that guarantee from
"the file has not changed since review" to "other people's concurrent work is
preserved as well".

### Offsets are UTF-8 bytes, not characters

A Yrs text — which is what `pycrdt` wraps — counts UTF-8 bytes in `len`,
`insert` and `remove_range`. Python counts characters. `_changed_region`
therefore compares the **encoded** forms and snaps both ends back to a
character boundary before handing offsets to the document.

This is not a detail: the two units agree only while a file is pure ASCII. When
they were mixed, saving over the starter `main.py` — whose docstring contains
an em dash — deleted two bytes too few and left stray characters behind, and
other inputs truncated the file outright.
`test_server_side_writes_keep_non_ascii_text_intact` pins it.

## In the browser

[`src/lib/collab.ts`](../src/lib/collab.ts) is the client half: it sends its
Yjs state vector on connect, applies whatever the server says it is missing,
and forwards every local update. [`CollabEditor`](../src/components/CollabEditor.tsx)
binds that `Y.Text` to the Monaco model with `y-monaco`, so two people in one
line both keep their work.

Remote carets come from the **presence** socket rather than Yjs awareness,
because the server already tracks where each member is and the same data drives
the avatars and the status bar. One caveat worth knowing: a socket replaced by
React's double-invoked effect must not clear the live one, or presence is sent
into a closed connection and silently dropped.

## Concurrency control

| Risk | Mitigation |
|---|---|
| Two editors on one file | CRDT merge |
| Agent patch vs live typing | Patch applied into the same CRDT document |
| Agent patch vs stale review | SHA-256 recheck at write time (`tools._check_expected`) |
| Flush vs agent write vs save | One `threading.Lock` per file in `workspaces/store.py` |
| Two agent runs in one workspace | Per-workspace knowledge base and history, acquired under a lock |
| Reader starvation on SQLite | WAL journal mode, 10 s busy timeout |

## Attribution

Every change is attributable. `activity` records who created, renamed, deleted
or saved each path; `workspace_files.updated_by` carries the last editor into
the file tree; `commits.author_id` and `commits.agent_session_id` separate human
commits from approved agent changes; and `approval_requests` keeps who
requested, who approved, and when it was applied as three distinct columns.
