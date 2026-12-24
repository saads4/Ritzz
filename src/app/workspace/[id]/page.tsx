"use client";

/**
 * The RITZZ IDE: a shared coding workspace with the agent beside it.
 *
 * Files come from RITZZ Core, the editor is a CRDT document shared with every
 * other collaborator in the room, and the right-hand panel is a live
 * conversation with the LangGraph agent working on this same workspace.
 */
import { use, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import FileTree, { type OpResult } from "@/components/FileTree";
import Tabs, { type OpenTab } from "@/components/Tabs";
import CollabEditor, { type CursorPosition } from "@/components/CollabEditor";
import OutputPanel, { type RunResult } from "@/components/OutputPanel";
import TerminalPanel from "@/components/TerminalPanel";
import RitzzPanel from "@/components/RitzzPanel";
import GitPanel from "@/components/GitPanel";
import { IconBack, IconPlay } from "@/components/icons";
import { useToast } from "@/components/ToastProvider";
import { useDialog } from "@/components/DialogProvider";
import { useResizableHeight, useResizableWidth } from "@/lib/useResizableWidth";
import { useWorkspaceSocket, type WorkspaceMessage } from "@/lib/useWorkspaceSocket";
import { isRunnable } from "@/lib/languageMap";
import {
  api,
  type Role,
  type TreeEntry,
  type User,
  type Workspace,
} from "@/lib/ritzz";

function TrafficLights() {
  return (
    <div className="flex items-center gap-2" aria-hidden="true">
      <span className="h-3 w-3 rounded-full bg-[#ff5f57]" />
      <span className="h-3 w-3 rounded-full bg-[#febc2e]" />
      <span className="h-3 w-3 rounded-full bg-[#28c840]" />
    </div>
  );
}

const parentOf = (path: string) => {
  const index = path.lastIndexOf("/");
  return index === -1 ? "" : path.slice(0, index);
};

export default function WorkspacePage({ params }: { params: Promise<{ id: string }> }) {
  const { id: workspaceId } = use(params);
  const router = useRouter();
  const toast = useToast();
  const dialog = useDialog();

  const [user, setUser] = useState<User | null>(null);
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [tree, setTree] = useState<TreeEntry[]>([]);
  const [role, setRole] = useState<Role>("viewer");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [openPaths, setOpenPaths] = useState<string[]>([]);
  const [activePath, setActivePath] = useState<string | null>(null);
  const [cursor, setCursor] = useState<CursorPosition | null>(null);
  const [docStatus, setDocStatus] = useState<string>("connecting");

  const [running, setRunning] = useState(false);
  const [runResult, setRunResult] = useState<RunResult | null>(null);
  const [stdin, setStdin] = useState("");
  const [drawer, setDrawer] = useState<"console" | "terminal" | null>("console");
  const [sidebar, setSidebar] = useState<"files" | "git">("files");
  const [ritzzOpen, setRitzzOpen] = useState(true);
  const [treeRevision, setTreeRevision] = useState(0);

  const sidebarResize = useResizableWidth("ritzz.sidebarWidth", 240, 170, 460, "right");
  const panelResize = useResizableWidth("ritzz.panelWidth", 400, 300, 720, "left");
  const drawerResize = useResizableHeight("ritzz.drawerHeight", 200, 120, 520, "up");

  // Closing a tab needs to know which file was active without re-creating
  // the handler on every selection change.
  const activePathRef = useRef<string | null>(null);
  useEffect(() => {
    activePathRef.current = activePath;
  }, [activePath]);

  // ---- loading ----------------------------------------------------------

  const loadTree = useCallback(async () => {
    const result = await api.tree(workspaceId);
    setTree(result.tree);
    setRole(result.role);
    setTreeRevision((value) => value + 1);
    return result;
  }, [workspaceId]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const account = await api.me();
        if (!account) {
          router.replace("/login");
          return;
        }
        const details = await api.workspace(workspaceId);
        const files = await api.tree(workspaceId);
        if (cancelled) return;
        setUser(account);
        setWorkspace(details);
        setTree(files.tree);
        setRole(files.role);
      } catch (problem) {
        if (!cancelled) {
          setError(
            problem instanceof Error
              ? problem.message
              : "Could not open this workspace.",
          );
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [workspaceId, router]);

  // ---- the workspace socket ---------------------------------------------

  const onSocketMessage = useCallback(
    (message: WorkspaceMessage) => {
      if (message.type === "tree.changed") {
        void loadTree().catch(() => undefined);
      } else if (message.type === "vcs.changed") {
        setTreeRevision((value) => value + 1);
      } else if (message.type === "workspace.deleted") {
        toast.show("This workspace was deleted.", "error");
        router.replace("/");
      }
    },
    [loadTree, router, toast],
  );

  const socket = useWorkspaceSocket({ workspaceId, onMessage: onSocketMessage });
  const effectiveRole = socket.role ?? role;

  // Tell the room which file this member is looking at. This re-runs when the
  // socket reconnects too, because presence sent before it opened is dropped.
  const announce = socket.updatePresence;
  const connected = socket.connected;
  useEffect(() => {
    if (!connected) return;
    announce({ path: activePath ?? "" });
  }, [activePath, connected, announce]);

  // ---- files -------------------------------------------------------------

  const openFile = useCallback((entry: { id: string; type: "file" | "folder" }) => {
    if (entry.type !== "file") return;
    setOpenPaths((previous) =>
      previous.includes(entry.id) ? previous : [...previous, entry.id],
    );
    setActivePath(entry.id);
  }, []);

  const closeTab = (path: string) => {
    setOpenPaths((previous) => {
      const next = previous.filter((item) => item !== path);
      if (activePathRef.current === path) {
        setActivePath(next.length > 0 ? next[next.length - 1] : null);
      }
      return next;
    });
  };

  const createNode = async (
    parentId: string | null,
    name: string,
    type: "file" | "folder",
  ): Promise<OpResult> => {
    const path = parentId ? `${parentId}/${name}` : name;
    try {
      await api.createEntry(workspaceId, path, type);
      await loadTree();
      if (type === "file") openFile({ id: path, type: "file" });
      return { ok: true };
    } catch (problem) {
      return {
        ok: false,
        error: problem instanceof Error ? problem.message : "Couldn't create it.",
      };
    }
  };

  const renameNode = async (id: string, name: string): Promise<OpResult> => {
    const parent = parentOf(id);
    const next = parent ? `${parent}/${name}` : name;
    try {
      await api.renameEntry(workspaceId, id, next);
      await loadTree();
      setOpenPaths((previous) => previous.map((item) => (item === id ? next : item)));
      setActivePath((current) => (current === id ? next : current));
      return { ok: true };
    } catch (problem) {
      return {
        ok: false,
        error: problem instanceof Error ? problem.message : "Couldn't rename it.",
      };
    }
  };

  const deleteNode = async (id: string): Promise<OpResult> => {
    try {
      const result = await api.deleteEntry(workspaceId, id);
      await loadTree();
      setOpenPaths((previous) =>
        previous.filter((item) => !result.removed.includes(item) && item !== id),
      );
      setActivePath((current) =>
        current && (result.removed.includes(current) || current === id) ? null : current,
      );
      return { ok: true };
    } catch (problem) {
      return {
        ok: false,
        error: problem instanceof Error ? problem.message : "Couldn't delete it.",
      };
    }
  };

  // ---- running -----------------------------------------------------------

  const run = async () => {
    if (!activePath || running) return;
    setRunning(true);
    setDrawer("console");
    setRunResult(null);
    try {
      // Read through the API so the run uses the shared document's text, not a
      // stale local copy.
      const file = await api.readFile(workspaceId, activePath);
      const response = await fetch("/api/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          filename: activePath.split("/").pop(),
          content: file.content,
          stdin,
        }),
      });
      const body = await response.json();
      setRunResult(
        response.ok
          ? body
          : { stdout: "", stderr: "", exitCode: 1, error: body.error ?? "Run failed." },
      );
    } catch {
      setRunResult({
        stdout: "",
        stderr: "",
        exitCode: 1,
        error: "Couldn't reach the executor. Is it running on port 4000?",
      });
    } finally {
      setRunning(false);
    }
  };

  const invite = async () => {
    const email = await dialog.prompt({
      title: "Invite a collaborator",
      label: "Email address",
      placeholder: "teammate@example.com",
      confirmLabel: "Invite",
    });
    if (!email) return;
    try {
      const result = await api.invite(workspaceId, email.trim(), "editor");
      toast.show(
        result.status === "invited"
          ? "Invitation saved — they will join when they sign up."
          : "Added to this workspace.",
        "success",
      );
    } catch (problem) {
      toast.show(
        problem instanceof Error ? problem.message : "Couldn't invite them.",
        "error",
      );
    }
  };

  // RITZZ changed files: reload the tree, and let the editor's CRDT socket
  // deliver the new text for anything already open.
  const onAgentFilesChanged = useCallback(
    (paths: string[]) => {
      void loadTree().catch(() => undefined);
      if (paths.length > 0) {
        toast.show(`RITZZ updated ${paths.length} file(s).`, "success");
      }
    },
    [loadTree, toast],
  );

  const tabs: OpenTab[] = useMemo(
    () =>
      openPaths.map((path) => ({
        id: path,
        name: path.split("/").pop() ?? path,
        dirty: false,
      })),
    [openPaths],
  );

  const peers = useMemo(
    () => socket.members.filter((item) => item.user.id !== user?.id),
    [socket.members, user?.id],
  );

  const peersHere = useMemo(
    () => (activePath ? peers.filter((item) => item.path === activePath) : []),
    [peers, activePath],
  );

  if (loading) {
    return (
      <div className="flex min-h-screen flex-1 items-center justify-center bg-(--surface-panel) text-[13px] text-(--text-secondary)">
        Opening the workspace…
      </div>
    );
  }

  if (error) {
    return (
      <div className="flex min-h-screen flex-1 flex-col items-center justify-center gap-3 bg-(--surface-panel) px-6 text-center">
        <p className="text-[13px] text-(--accent-stop)">{error}</p>
        <Link href="/" className="text-[12px] text-(--accent) hover:underline">
          Back to your workspaces
        </Link>
      </div>
    );
  }

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-(--surface-panel)">
      <header className="flex h-10 shrink-0 items-center gap-3 border-b border-(--border-hairline) bg-(--surface-toolbar) px-3">
        <TrafficLights />
        <Link
          href="/"
          title="Back to your workspaces"
          className="ml-1 rounded p-1 text-(--text-secondary) hover:bg-black/[.06] hover:text-(--text-primary) dark:hover:bg-white/[.08]"
        >
          <IconBack className="h-3.5 w-3.5" />
        </Link>
        <span className="truncate text-[13px] font-medium">{workspace?.name}</span>
        <span className="rounded border border-(--border-hairline) px-1.5 py-0.5 text-[10.5px] text-(--text-tertiary)">
          {workspace?.default_branch}
        </span>
        <span className="text-[11px] text-(--text-tertiary)">{effectiveRole}</span>

        <div className="ml-2 flex items-center -space-x-1.5">
          {socket.members.slice(0, 6).map((item) => (
            <span
              key={item.connection_id}
              title={`${item.user.name}${item.path ? ` — ${item.path}` : ""}`}
              className="flex h-5 w-5 items-center justify-center rounded-full border border-(--surface-toolbar) text-[9px] font-semibold text-white"
              style={{ background: item.user.avatar_color || "#0a84ff" }}
            >
              {item.user.name.slice(0, 1).toUpperCase()}
            </span>
          ))}
          {!socket.connected && (
            <span className="ml-2 text-[10.5px] text-(--accent-stop)">reconnecting…</span>
          )}
        </div>

        <div className="ml-auto flex items-center gap-2">
          <button
            onClick={invite}
            className="rounded-md border border-(--border-hairline-strong) px-2.5 py-1 text-[12px] text-(--text-secondary) hover:text-(--text-primary)"
          >
            Invite
          </button>
          <button
            onClick={run}
            disabled={!activePath || !isRunnable(activePath) || running}
            title={
              activePath && isRunnable(activePath)
                ? "Run this file in the sandbox"
                : "Open a runnable file to use Run"
            }
            className="flex items-center gap-1.5 rounded-md bg-(--accent-run) px-2.5 py-1 text-[12px] font-medium text-white transition hover:bg-(--accent-run-hover) disabled:opacity-50"
          >
            <IconPlay className="h-3 w-3" />
            {running ? "Running…" : "Run"}
          </button>
          {!ritzzOpen && (
            <button
              onClick={() => setRitzzOpen(true)}
              className="rounded-md bg-(--accent) px-2.5 py-1 text-[12px] font-medium text-white hover:brightness-110"
            >
              RITZZ
            </button>
          )}
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        <nav
          style={{ width: sidebarResize.width }}
          className="flex shrink-0 flex-col border-r border-(--border-hairline) bg-(--surface-sidebar)"
        >
          <div className="flex shrink-0 gap-1 border-b border-(--border-hairline) p-1">
            {(["files", "git"] as const).map((item) => (
              <button
                key={item}
                onClick={() => setSidebar(item)}
                className={`flex-1 rounded px-2 py-1 text-[11px] font-medium capitalize ${
                  sidebar === item
                    ? "bg-(--accent-tint) text-(--accent)"
                    : "text-(--text-secondary) hover:text-(--text-primary)"
                }`}
              >
                {item === "git" ? "Source control" : "Files"}
              </button>
            ))}
          </div>
          <div className="min-h-0 flex-1">
            {sidebar === "files" ? (
              <FileTree
                tree={tree}
                activeFileId={activePath}
                onOpenFile={openFile}
                onCreateNode={createNode}
                onRenameNode={renameNode}
                onDeleteNode={deleteNode}
              />
            ) : (
              <GitPanel
                workspaceId={workspaceId}
                role={effectiveRole}
                revision={treeRevision}
                onCheckout={() => void loadTree().catch(() => undefined)}
              />
            )}
          </div>
        </nav>

        <div
          onMouseDown={sidebarResize.startDrag}
          className="w-1 cursor-col-resize bg-transparent transition-colors hover:bg-(--accent)/40"
          role="separator"
          aria-orientation="vertical"
        />

        <main className="flex min-w-0 flex-1 flex-col">
          <Tabs
            tabs={tabs}
            activeId={activePath}
            onSelect={setActivePath}
            onClose={closeTab}
          />
          <div className="min-h-0 flex-1">
            {activePath ? (
              <CollabEditor
                workspaceId={workspaceId}
                path={activePath}
                peers={peersHere}
                onCursorChange={(position) => {
                  setCursor(position);
                  socket.updatePresence({
                    path: activePath,
                    cursor: { line: position.line, column: position.col },
                  });
                }}
                onSelectionChange={(selection) =>
                  socket.updatePresence({ path: activePath, selection })
                }
                onStatusChange={(status, detail) => {
                  setDocStatus(status);
                  if (status === "error" && detail) toast.show(detail, "error");
                }}
              />
            ) : (
              <div className="flex h-full items-center justify-center bg-(--surface-editor) text-[13px] text-neutral-500">
                Open a file to start editing.
              </div>
            )}
          </div>

          {drawer && (
            <>
              <div
                onMouseDown={drawerResize.startDrag}
                className="h-1 cursor-row-resize transition-colors hover:bg-(--accent)/40"
                role="separator"
                aria-orientation="horizontal"
              />
              <div
                style={{ height: drawerResize.height }}
                className="shrink-0 border-t border-(--border-hairline)"
              >
                {drawer === "console" ? (
                  <OutputPanel
                    running={running}
                    result={runResult}
                    stdin={stdin}
                    onStdinChange={setStdin}
                  />
                ) : (
                  <TerminalPanel
                    filename={activePath ?? undefined}
                    running={running}
                    result={
                      runResult
                        ? {
                            stdout: runResult.stdout,
                            stderr: runResult.stderr,
                            exitCode: runResult.exitCode,
                            error: runResult.error,
                          }
                        : null
                    }
                    onRun={run}
                  />
                )}
              </div>
            </>
          )}

          <div className="flex h-7 shrink-0 items-center gap-1 border-t border-(--border-hairline) bg-(--surface-toolbar) px-2">
            {(["console", "terminal"] as const).map((item) => (
              <button
                key={item}
                onClick={() => setDrawer(drawer === item ? null : item)}
                className={`rounded px-2 py-0.5 text-[11px] capitalize ${
                  drawer === item
                    ? "bg-(--accent-tint) text-(--accent)"
                    : "text-(--text-secondary) hover:text-(--text-primary)"
                }`}
              >
                {item}
              </button>
            ))}
            <span className="ml-auto flex items-center gap-3 text-[11px] text-(--text-tertiary)">
              {peersHere.length > 0 && (
                <span>
                  {peersHere.map((item) => item.user.name).join(", ")} here too
                </span>
              )}
              <span>
                {docStatus === "connected"
                  ? "Live"
                  : docStatus === "readonly"
                    ? "Read-only"
                    : docStatus === "connecting"
                      ? "Connecting…"
                      : "—"}
              </span>
              {cursor && (
                <span>
                  Ln {cursor.line}, Col {cursor.col}
                </span>
              )}
            </span>
          </div>
        </main>

        {ritzzOpen && (
          <>
            <div
              onMouseDown={panelResize.startDrag}
              className="w-1 cursor-col-resize transition-colors hover:bg-(--accent)/40"
              role="separator"
              aria-orientation="vertical"
            />
            <div style={{ width: panelResize.width }} className="shrink-0">
              <RitzzPanel
                workspaceId={workspaceId}
                role={effectiveRole}
                onFilesChanged={onAgentFilesChanged}
                onCollapse={() => setRitzzOpen(false)}
              />
            </div>
          </>
        )}
      </div>
    </div>
  );
}
