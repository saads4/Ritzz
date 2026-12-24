"""Shared editing: one CRDT document per open file.

Each file that somebody has open becomes a `pycrdt.Doc` held on the server.
Editors exchange CRDT updates with it over a WebSocket, so simultaneous edits
merge instead of overwriting one another, and RITZZ applies approved patches
into the very same document rather than writing behind the editors' backs.

The wire format is deliberately small: base64 CRDT updates inside JSON frames,
using Yjs state vectors so a joining client only receives what it is missing.
That is all the y-websocket handshake really does, and keeping it explicit
avoids depending on its binary framing.
"""
import asyncio
import base64
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from pycrdt import Doc, Text
from sqlalchemy import delete, select

from ..config import settings
from ..db import SessionLocal
from ..models import DocumentUpdate
from ..workspaces import store
from .hub import hub

log = logging.getLogger("ritzz.collab")

# Compact a document's update log once it grows past this many rows.
COMPACT_AFTER_UPDATES = 200


def encode(payload: bytes) -> str:
    """CRDT updates travel as base64 inside JSON frames."""
    return base64.b64encode(payload).decode("ascii")


def decode(payload: str) -> bytes:
    """Read a base64 CRDT update from a JSON frame."""
    return base64.b64decode(payload.encode("ascii"))


@dataclass
class LiveDocument:
    """One file being edited, plus everyone currently editing it."""

    workspace_id: str
    path: str
    doc: Doc
    text: Text
    sockets: dict[str, object] = field(default_factory=dict)
    dirty: bool = False
    flush_task: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending_updates: int = 0
    last_saved_sha: str = ""

    @property
    def key(self) -> tuple[str, str]:
        """The manager's dictionary key for this document."""
        return (self.workspace_id, self.path)

    def content(self) -> str:
        """The document's current text."""
        return str(self.text)


class DocumentManager:
    """Opens, syncs, persists and closes the workspace's live documents."""

    def __init__(self) -> None:
        """Start with nothing open."""
        self._documents: dict[tuple[str, str], LiveDocument] = {}
        self._guard = asyncio.Lock()

    # ---- lifecycle -------------------------------------------------------

    async def get(self, workspace_id: str, path: str) -> LiveDocument:
        """Return the live document for a path, loading it if needed."""
        key = (workspace_id, store.normalise(path))
        async with self._guard:
            document = self._documents.get(key)
            if document is None:
                document = await asyncio.to_thread(self._load, workspace_id, key[1])
                self._documents[key] = document
        return document

    def peek(self, workspace_id: str, path: str) -> LiveDocument | None:
        """Return a document only if it is already open."""
        return self._documents.get((workspace_id, store.normalise(path)))

    def _load(self, workspace_id: str, path: str) -> LiveDocument:
        """Rebuild a document from its saved updates, or seed it from disk."""
        doc = Doc()
        text = Text()
        doc["content"] = text
        rows = 0
        with SessionLocal() as session:
            saved = session.scalars(
                select(DocumentUpdate)
                .where(
                    DocumentUpdate.workspace_id == workspace_id,
                    DocumentUpdate.path == path,
                )
                .order_by(DocumentUpdate.id)
            ).all()
            rows = len(saved)
            for row in saved:
                try:
                    doc.apply_update(row.payload)
                except Exception as exc:  # a corrupt row must not kill the file
                    log.warning("Skipped a stored update for %s: %s", path, exc)

        if rows == 0:
            try:
                disk = store.read_text(workspace_id, path)
            except (OSError, store.WorkspacePathError):
                disk = ""
            if disk:
                with doc.transaction():
                    text += disk
        return LiveDocument(
            workspace_id=workspace_id,
            path=path,
            doc=doc,
            text=text,
            pending_updates=rows,
            last_saved_sha=store.sha256_text(str(text)),
        )

    async def close_if_idle(self, document: LiveDocument) -> None:
        """Flush and drop a document once the last editor disconnects."""
        if document.sockets:
            return
        await self.flush(document, force=True)
        async with self._guard:
            if not document.sockets:
                self._documents.pop(document.key, None)

    # ---- editing ---------------------------------------------------------

    async def apply_client_update(
        self, document: LiveDocument, update: bytes, origin_id: str, actor: dict
    ) -> None:
        """Merge an editor's update, persist it, and fan it out."""
        async with document.lock:
            document.doc.apply_update(update)
            document.dirty = True
        await asyncio.to_thread(self._persist_update, document, update)
        await self._fanout(document, update, exclude=origin_id, actor=actor)
        self._schedule_flush(document)

    async def apply_server_text(
        self, workspace_id: str, path: str, new_text: str, actor: dict, reason: str = "write"
    ) -> "LiveDocument":
        """Push text written outside the editor into the shared document.

        Used by file saves over REST and by approved RITZZ patches, so an
        agent edit lands as a normal collaborative change that merges with
        whatever people are typing elsewhere in the file.
        """
        document = await self.get(workspace_id, path)
        async with document.lock:
            current = document.content()
            if current == new_text:
                document.last_saved_sha = store.sha256_text(new_text)
                return document
            before = document.doc.get_state()
            # Replace only the span that actually differs, so an edit elsewhere
            # in the file is untouched and merges as usual.
            start, end_before, end_after = _changed_region(current, new_text)
            replacement = new_text.encode("utf-8")[start:end_after].decode("utf-8")
            with document.doc.transaction():
                if end_before > start:
                    del document.text[start:end_before]
                if replacement:
                    document.text.insert(start, replacement)
            update = document.doc.get_update(before)
            document.dirty = True
        await asyncio.to_thread(self._persist_update, document, update)
        await self._fanout(document, update, exclude=None, actor=actor, reason=reason)
        self._schedule_flush(document)
        return document

    async def _fanout(
        self, document: LiveDocument, update: bytes, exclude: str | None,
        actor: dict, reason: str = "edit",
    ) -> None:
        """Send one update to every other editor of this document."""
        frame = {
            "type": "update",
            "update": encode(update),
            "actor": actor,
            "reason": reason,
        }
        dead = []
        for socket_id, socket in list(document.sockets.items()):
            if socket_id == exclude:
                continue
            try:
                await socket.send_json(frame)
            except Exception:
                dead.append(socket_id)
        for socket_id in dead:
            document.sockets.pop(socket_id, None)

    # ---- persistence -----------------------------------------------------

    def _persist_update(self, document: LiveDocument, update: bytes) -> None:
        """Append one update, compacting the log when it gets long."""
        with SessionLocal() as session:
            session.add(
                DocumentUpdate(
                    workspace_id=document.workspace_id,
                    path=document.path,
                    payload=update,
                )
            )
            session.commit()
        document.pending_updates += 1
        if document.pending_updates > COMPACT_AFTER_UPDATES:
            self._compact(document)

    def _compact(self, document: LiveDocument) -> None:
        """Replace a long update log with one snapshot of the same state."""
        snapshot = document.doc.get_update()
        with SessionLocal() as session:
            session.execute(
                delete(DocumentUpdate).where(
                    DocumentUpdate.workspace_id == document.workspace_id,
                    DocumentUpdate.path == document.path,
                )
            )
            session.add(
                DocumentUpdate(
                    workspace_id=document.workspace_id,
                    path=document.path,
                    payload=snapshot,
                    is_snapshot=True,
                )
            )
            session.commit()
        document.pending_updates = 1

    def _schedule_flush(self, document: LiveDocument) -> None:
        """Write to disk shortly after typing stops, not on every keystroke."""
        if document.flush_task and not document.flush_task.done():
            document.flush_task.cancel()
        document.flush_task = asyncio.create_task(self._flush_later(document))

    async def _flush_later(self, document: LiveDocument) -> None:
        """Wait out the debounce window, then save."""
        try:
            await asyncio.sleep(settings.flush_debounce_seconds)
        except asyncio.CancelledError:
            return
        await self.flush(document)

    async def flush(self, document: LiveDocument, force: bool = False) -> bool:
        """Write the document to the workspace's working tree."""
        if not document.dirty and not force:
            return False
        async with document.lock:
            content = document.content()
            document.dirty = False
        digest = store.sha256_text(content)
        if digest == document.last_saved_sha and not force:
            return False
        try:
            await asyncio.to_thread(
                store.write_text, document.workspace_id, document.path, content
            )
        except (OSError, store.WorkspacePathError) as exc:
            log.warning("Could not save %s: %s", document.path, exc)
            return False
        document.last_saved_sha = digest
        await asyncio.to_thread(self._record_metadata, document, content)
        await hub.broadcast(
            document.workspace_id,
            "file.saved",
            {
                "path": document.path,
                "sha256": digest,
                "size": len(content.encode("utf-8")),
                "saved_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        return True

    def _record_metadata(self, document: LiveDocument, content: str) -> None:
        """Keep the file's stored size and hash in step with what was saved.

        The file on disk is what matters, so a bookkeeping failure here is
        logged and shrugged off rather than allowed to abort the save.
        """
        try:
            with SessionLocal() as session:
                store.touch_metadata(
                    session, document.workspace_id, document.path, content, None
                )
                session.commit()
        except Exception as exc:
            log.warning("Saved %s but could not record its metadata: %s",
                        document.path, exc)

    async def flush_workspace(self, workspace_id: str) -> list[str]:
        """Save every open document in a workspace, before a commit or a run."""
        saved = []
        for (owner, path), document in list(self._documents.items()):
            if owner != workspace_id:
                continue
            if await self.flush(document, force=True):
                saved.append(path)
        return saved

    async def forget(self, workspace_id: str, path: str) -> None:
        """Drop a deleted file's document and its stored updates."""
        key = (workspace_id, store.normalise(path))
        async with self._guard:
            document = self._documents.pop(key, None)
        if document and document.flush_task:
            document.flush_task.cancel()
        await asyncio.to_thread(self._delete_updates, workspace_id, key[1])

    def _delete_updates(self, workspace_id: str, path: str) -> None:
        """Remove a path's stored CRDT history."""
        with SessionLocal() as session:
            session.execute(
                delete(DocumentUpdate).where(
                    DocumentUpdate.workspace_id == workspace_id,
                    DocumentUpdate.path == path,
                )
            )
            session.commit()

    async def rename(self, workspace_id: str, old_path: str, new_path: str) -> None:
        """Follow a renamed file so open editors keep their history."""
        await self.forget(workspace_id, old_path)
        await self.forget(workspace_id, new_path)


def _changed_region(before: str, after: str) -> tuple[int, int, int]:
    """Find the span that differs, as UTF-8 byte offsets into both strings.

    The offsets are bytes because that is what a Yrs text uses: `len`,
    `insert` and `remove_range` all count UTF-8 bytes, not Python characters.
    Mixing the two silently corrupts any file containing a character above
    U+007F, so the comparison is done on the encoded bytes and both ends are
    snapped back to a character boundary.
    """
    first = before.encode("utf-8")
    second = after.encode("utf-8")

    start = 0
    limit = min(len(first), len(second))
    while start < limit and first[start] == second[start]:
        start += 1
    # A shared prefix can end inside a multi-byte character; step back to its
    # first byte so neither offset splits one.
    while start > 0 and start < len(first) and (first[start] & 0xC0) == 0x80:
        start -= 1

    end_before = len(first)
    end_after = len(second)
    while (
        end_before > start
        and end_after > start
        and first[end_before - 1] == second[end_after - 1]
    ):
        end_before -= 1
        end_after -= 1
    # Likewise, a shared suffix can start mid-character.
    while end_before < len(first) and (first[end_before] & 0xC0) == 0x80:
        end_before += 1
        end_after += 1
    return start, end_before, min(end_after, len(second))


documents = DocumentManager()
