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
import RitzzPanel, { type AgentSnapshot } from "@/components/RitzzPanel";
import GitPanel from "@/components/GitPanel";
import KnowledgeGraph from "@/components/KnowledgeGraph";
import DiagnosticsPanel from "@/components/DiagnosticsPanel";
import SearchPanel from "@/components/SearchPanel";
import RitzzCore, { CORE_STATES } from "@/components/RitzzCore";
import {
  IconBell,
  IconBranch,
  IconDiagnostics,
  IconFiles,
  IconGear,
  IconGraph,
  IconPanelRight,
  IconPlay,
  IconSearch,
  IconTerminal,
  IconUser,
} from "@/components/icons";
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

/** The left rail: one view at a time, like a workbench's tool rack. */
const RAIL = [
  { id: "files", label: "Explorer", Icon: IconFiles },
  { id: "git", label: "Source control", Icon: IconBranch },
  { id: "search", label: "Search", Icon: IconSearch },
  { id: "graph", label: "Knowledge graph", Icon: IconGraph },
  { id: "diagnostics", label: "Diagnostics", Icon: IconDiagnostics },
  { id: "settings", label: "Workspace", Icon: IconGear },
] as const;

type RailId = (typeof RAIL)[number]["id"];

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
  const [sidebar, setSidebar] = useState<RailId>("files");
  const [ritzzOpen, setRitzzOpen] = useState(true);
  const [treeRevision, setTreeRevision] = useState(0);

  // Where to scroll when a graph node or search hit is opened.
  const [revealLine, setRevealLine] = useState<number | null>(null);

  // What RITZZ is doing, lifted out of the panel so the toolbar, the graph and
  // the diagnostics view can all read the same real run state.
  const [agent, setAgent] = useState<AgentSnapshot>({
    events: [],
    tasks: [],
    running: false,
    state: "idle",
    changedFiles: [],
  });

  // Room activity, kept for the notifications tray. These are real socket
  // messages; nothing is added that the server did not send.
  const [notices, setNotices] = useState<{ at: number; text: string }[]>([]);
  const [tray, setTray] = useState<"none" | "notices" | "account" | "switcher">("none");
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);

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
        const payload = message as unknown as {
          path?: string;
          action?: string;
          by?: string;
        };
        if (payload.path) {
          setNotices((previous) =>
            [
              {
                at: Date.now(),
                text: `${payload.by ?? "Someone"} ${payload.action ?? "changed"} ${payload.path}`,
              },
              ...previous,
            ].slice(0, 20),
          );
        }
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

  /** Open a file by path, optionally scrolling to a line. */
  const openPath = useCallback(
    (path: string, line?: number) => {
      setOpenPaths((previous) =>
        previous.includes(path) ? previous : [...previous, path],
      );
      setActivePath(path);
      setRevealLine(line ?? null);
    },
    [],
  );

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

  // A brief, honest startup sequence: these lines describe what is actually
  // being awaited, and it ends the moment the workspace is open.
  if (loading) {
    return (
      <div className="lab-grid flex min-h-screen flex-1 flex-col items-center justify-center gap-4 bg-(--surface-panel)">
        <RitzzCore size={72} state="thinking" detailed />
        <div className="flex flex-col items-center gap-1">
          <span className="text-[14px] font-semibold tracking-[0.3em] text-(--text-primary)">
            RITZZ
          </span>
          <span className="lab-mono text-[11px] tracking-wide text-(--accent)">
            BRINGING THE WORKSPACE ONLINE
          </span>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="lab-grid flex min-h-screen flex-1 flex-col items-center justify-center gap-3 bg-(--surface-panel) px-6 text-center">
        <RitzzCore size={44} state="error" detailed />
        <p className="text-[14px] text-(--accent-stop)">{error}</p>
        <Link href="/" className="text-[13px] text-(--accent) hover:underline">
          Back to your workspaces
        </Link>
      </div>
    );
  }

  const coreMeta = CORE_STATES[agent.state];
  const breadcrumbs = activePath ? activePath.split("/") : [];

  return (
    <div
      className="flex h-screen flex-col overflow-hidden bg-(--surface-panel)"
      onClick={() => tray !== "none" && setTray("none")}
    >
      {/* ---- top navigation: identity, project, room, account ---------- */}
      <header className="lab-edge-top relative z-30 flex h-11 shrink-0 items-center gap-2 border-b border-(--border-hairline) bg-(--surface-toolbar) px-2.5">
        <Link href="/" title="Your workspaces" className="flex items-center gap-2">
          <RitzzCore size={22} state={agent.state} />
          <span className="hidden flex-col leading-none sm:flex">
            <span className="text-[13px] font-semibold tracking-[0.22em] text-(--text-primary)">
              RITZZ
            </span>
            <span className="lab-label mt-[3px] text-[9.5px]">Engineering lab</span>
          </span>
        </Link>

        <span className="mx-1 h-5 w-px shrink-0 bg-(--border-hairline)" aria-hidden="true" />

        {/* Workspace switcher */}
        <div className="relative min-w-0">
          <button
            onClick={(event) => {
              event.stopPropagation();
              setTray(tray === "switcher" ? "none" : "switcher");
              if (workspaces.length === 0) {
                void api.workspaces().then(setWorkspaces).catch(() => undefined);
              }
            }}
            className="flex min-w-0 items-center gap-1.5 rounded-sm border border-transparent px-1.5 py-1 transition hover:border-(--border-hairline) hover:bg-white/[.04]"
          >
            <span className="truncate text-[13.5px] font-medium text-(--text-primary)">
              {workspace?.name}
            </span>
            <span className="text-[10px] text-(--text-tertiary)">▾</span>
          </button>
          {tray === "switcher" && (
            <div
              onClick={(event) => event.stopPropagation()}
              className="ritzz-rise absolute left-0 top-full mt-1 max-h-80 w-64 overflow-y-auto rounded-sm border border-(--border-hairline-strong) bg-(--surface-raised) py-1 shadow-2xl shadow-black/60"
            >
              <p className="lab-label px-2.5 py-1">Workspaces</p>
              {workspaces.length === 0 && (
                <p className="px-2.5 py-1.5 text-[12px] text-(--text-tertiary)">Loading…</p>
              )}
              {workspaces.map((item) => (
                <Link
                  key={item.id}
                  href={`/workspace/${item.id}`}
                  className={`block truncate px-2.5 py-1.5 text-[12.5px] transition hover:bg-(--accent-tint) hover:text-(--accent) ${
                    item.id === workspaceId
                      ? "text-(--accent)"
                      : "text-(--text-secondary)"
                  }`}
                >
                  {item.name}
                  <span className="lab-mono ml-1.5 text-[10px] text-(--text-tertiary)">
                    {item.role}
                  </span>
                </Link>
              ))}
              <Link
                href="/"
                className="mt-1 block border-t border-(--border-hairline) px-2.5 py-1.5 text-[12px] text-(--text-tertiary) hover:text-(--accent)"
              >
                All workspaces…
              </Link>
            </div>
          )}
        </div>

        <span className="lab-mono flex shrink-0 items-center gap-1 rounded-sm border border-(--border-hairline) px-1.5 py-0.5 text-[10.5px] text-(--text-secondary)">
          <IconBranch className="h-2.5 w-2.5 text-(--accent)" />
          {workspace?.default_branch}
        </span>
        <span className="lab-label hidden shrink-0 md:block">{effectiveRole}</span>

        {/* Collaborators in the room */}
        <div className="ml-2 flex shrink-0 items-center">
          <div className="flex items-center -space-x-1.5">
            {socket.members.slice(0, 6).map((item) => (
              <span
                key={item.connection_id}
                title={`${item.user.name}${item.path ? ` — ${item.path}` : ""}`}
                className="flex h-5 w-5 items-center justify-center rounded-full border border-(--surface-toolbar) text-[10px] font-semibold text-(--surface-void)"
                style={{ background: item.user.avatar_color || "var(--accent)" }}
              >
                {item.user.name.slice(0, 1).toUpperCase()}
              </span>
            ))}
          </div>
          {!socket.connected && (
            <span className="lab-mono ml-2 text-[10.5px] text-(--accent-amber)">
              RECONNECTING…
            </span>
          )}
        </div>

        <div className="ml-auto flex shrink-0 items-center gap-1.5">
          {/* RITZZ state, read from the same snapshot the panel publishes. */}
          <span
            className="hidden items-center gap-1.5 rounded-sm border px-1.5 py-1 lg:flex"
            style={{ borderColor: `color-mix(in srgb, ${coreMeta.colour} 45%, transparent)` }}
            title={coreMeta.description}
          >
            <span
              className={`h-1.5 w-1.5 rounded-full ${agent.running ? "ritzz-breathe" : ""}`}
              style={{ background: coreMeta.colour }}
            />
            <span className="lab-mono text-[10.5px]" style={{ color: coreMeta.colour }}>
              {coreMeta.label.toUpperCase()}
            </span>
          </span>

          <button
            onClick={() => setSidebar("search")}
            title="Search the workspace"
            aria-label="Search the workspace"
            className="rounded-sm p-1.5 text-(--text-secondary) transition hover:bg-white/[.06] hover:text-(--accent)"
          >
            <IconSearch className="h-3.5 w-3.5" />
          </button>

          {/* Notifications: real room activity only. */}
          <div className="relative">
            <button
              onClick={(event) => {
                event.stopPropagation();
                setTray(tray === "notices" ? "none" : "notices");
              }}
              title="Workspace activity"
              aria-label="Workspace activity"
              className="relative rounded-sm p-1.5 text-(--text-secondary) transition hover:bg-white/[.06] hover:text-(--accent)"
            >
              <IconBell className="h-3.5 w-3.5" />
              {notices.length > 0 && (
                <span className="absolute right-1 top-1 h-1.5 w-1.5 rounded-full bg-(--accent-amber)" />
              )}
            </button>
            {tray === "notices" && (
              <div
                onClick={(event) => event.stopPropagation()}
                className="ritzz-rise absolute right-0 top-full mt-1 max-h-80 w-72 overflow-y-auto rounded-sm border border-(--border-hairline-strong) bg-(--surface-raised) py-1 shadow-2xl shadow-black/60"
              >
                <p className="lab-label px-2.5 py-1">Workspace activity</p>
                {notices.length === 0 ? (
                  <p className="px-2.5 py-2 text-[12px] text-(--text-tertiary)">
                    Nothing yet. File changes by RITZZ and your collaborators
                    appear here.
                  </p>
                ) : (
                  notices.map((notice) => (
                    <p
                      key={notice.at}
                      className="truncate px-2.5 py-1 text-[12px] text-(--text-secondary)"
                    >
                      <span className="lab-mono mr-1.5 text-[10px] text-(--text-tertiary)">
                        {new Date(notice.at).toLocaleTimeString([], { hour12: false })}
                      </span>
                      {notice.text}
                    </p>
                  ))
                )}
              </div>
            )}
          </div>

          {/* Account */}
          <div className="relative">
            <button
              onClick={(event) => {
                event.stopPropagation();
                setTray(tray === "account" ? "none" : "account");
              }}
              title={user?.name}
              aria-label="Account and settings"
              className="rounded-sm p-1.5 text-(--text-secondary) transition hover:bg-white/[.06] hover:text-(--accent)"
            >
              <IconUser className="h-3.5 w-3.5" />
            </button>
            {tray === "account" && (
              <div
                onClick={(event) => event.stopPropagation()}
                className="ritzz-rise absolute right-0 top-full mt-1 w-56 rounded-sm border border-(--border-hairline-strong) bg-(--surface-raised) py-1 shadow-2xl shadow-black/60"
              >
                <p className="truncate px-2.5 py-1 text-[12.5px] text-(--text-primary)">
                  {user?.name}
                </p>
                <p className="lab-mono truncate px-2.5 pb-1.5 text-[10.5px] text-(--text-tertiary)">
                  {user?.email}
                </p>
                <button
                  onClick={() => {
                    setTray("none");
                    setSidebar("settings");
                  }}
                  className="block w-full border-t border-(--border-hairline) px-2.5 py-1.5 text-left text-[12px] text-(--text-secondary) hover:text-(--accent)"
                >
                  Workspace settings
                </button>
                <button
                  onClick={async () => {
                    await api.logout().catch(() => undefined);
                    router.replace("/login");
                  }}
                  className="block w-full px-2.5 py-1.5 text-left text-[12px] text-(--text-secondary) hover:text-(--accent-stop)"
                >
                  Sign out
                </button>
              </div>
            )}
          </div>

          <button
            onClick={invite}
            className="rounded-sm border border-(--border-hairline-strong) px-2 py-1 text-[12px] text-(--text-secondary) transition hover:border-(--accent) hover:text-(--accent)"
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
            className="flex items-center gap-1.5 rounded-sm border border-(--accent-run)/60 bg-(--accent-mint-tint) px-2 py-1 text-[12px] font-semibold tracking-wide text-(--accent-run) transition hover:bg-(--accent-run)/25 disabled:opacity-40"
          >
            <IconPlay className="h-3 w-3" />
            {running ? "RUNNING…" : "RUN"}
          </button>
          {!ritzzOpen && (
            <button
              onClick={() => setRitzzOpen(true)}
              title="Show the RITZZ panel"
              className="flex items-center gap-1.5 rounded-sm border border-(--accent)/60 bg-(--accent-tint) px-2 py-1 text-[12px] font-semibold tracking-wide text-(--accent) transition hover:bg-(--accent)/25"
            >
              <IconPanelRight className="h-3 w-3" />
              RITZZ
            </button>
          )}
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        {/* ---- activity rail ------------------------------------------- */}
        <nav
          aria-label="Workspace views"
          className="flex w-10 shrink-0 flex-col items-center gap-0.5 border-r border-(--border-hairline) bg-(--surface-void) py-1.5"
        >
          {RAIL.map(({ id, label, Icon }) => (
            <button
              key={id}
              onClick={() => setSidebar(id)}
              title={label}
              aria-label={label}
              aria-pressed={sidebar === id}
              className={`relative flex h-8 w-8 items-center justify-center rounded-sm transition ${
                sidebar === id
                  ? "bg-(--accent-tint) text-(--accent)"
                  : "text-(--text-tertiary) hover:bg-white/[.05] hover:text-(--text-secondary)"
              }`}
            >
              {sidebar === id && (
                <span className="absolute left-0 h-4 w-[2px] rounded-r bg-(--accent)" />
              )}
              <Icon className="h-4 w-4" />
            </button>
          ))}
          <button
            onClick={() => setDrawer(drawer === "terminal" ? null : "terminal")}
            title="Terminal"
            aria-label="Terminal"
            className={`mt-auto flex h-8 w-8 items-center justify-center rounded-sm transition ${
              drawer === "terminal"
                ? "bg-(--accent-tint) text-(--accent)"
                : "text-(--text-tertiary) hover:bg-white/[.05] hover:text-(--text-secondary)"
            }`}
          >
            <IconTerminal className="h-4 w-4" />
          </button>
        </nav>

        {/* ---- the rail's panel ---------------------------------------- */}
        <section
          style={{ width: sidebarResize.width }}
          className="flex shrink-0 flex-col border-r border-(--border-hairline) bg-(--surface-sidebar)"
        >
          <header className="flex h-7 shrink-0 items-center justify-between border-b border-(--border-hairline) px-2.5">
            <span className="lab-label">
              {RAIL.find((item) => item.id === sidebar)?.label}
            </span>
            {sidebar === "files" && (
              <span className="lab-mono text-[10px] text-(--text-tertiary)">
                {tree.length} root item{tree.length === 1 ? "" : "s"}
              </span>
            )}
          </header>

          <div className="min-h-0 flex-1 overflow-hidden">
            {sidebar === "files" && (
              <FileTree
                tree={tree}
                activeFileId={activePath}
                onOpenFile={openFile}
                onCreateNode={createNode}
                onRenameNode={renameNode}
                onDeleteNode={deleteNode}
              />
            )}
            {sidebar === "git" && (
              <GitPanel
                workspaceId={workspaceId}
                role={effectiveRole}
                revision={treeRevision}
                onCheckout={() => void loadTree().catch(() => undefined)}
              />
            )}
            {sidebar === "search" && (
              <SearchPanel
                workspaceId={workspaceId}
                tree={tree}
                onOpenFile={openPath}
              />
            )}
            {sidebar === "graph" && (
              <KnowledgeGraph
                workspaceId={workspaceId}
                highlightedFiles={agent.changedFiles}
                onOpenFile={openPath}
              />
            )}
            {sidebar === "diagnostics" && (
              <DiagnosticsPanel
                workspaceId={workspaceId}
                events={agent.events}
                tasks={agent.tasks}
                revision={treeRevision}
              />
            )}
            {sidebar === "settings" && (
              <dl className="flex flex-col gap-2 px-2.5 py-2 text-[12px]">
                {[
                  ["Workspace", workspace?.name ?? ""],
                  ["Identifier", workspaceId],
                  ["Default branch", workspace?.default_branch ?? ""],
                  ["Your role", effectiveRole],
                  ["Members in the room", String(socket.members.length)],
                  ["Document channel", socket.connected ? "connected" : "reconnecting"],
                ].map(([label, value]) => (
                  <div key={label}>
                    <dt className="lab-label">{label}</dt>
                    <dd className="lab-mono break-all text-(--text-secondary)">{value}</dd>
                  </div>
                ))}
                <button
                  onClick={invite}
                  className="mt-1 rounded-sm border border-(--border-hairline-strong) py-1 text-[12px] text-(--text-secondary) transition hover:border-(--accent) hover:text-(--accent)"
                >
                  Invite a collaborator
                </button>
              </dl>
            )}
          </div>
        </section>

        <div
          onMouseDown={sidebarResize.startDrag}
          className="w-1 cursor-col-resize bg-transparent transition-colors hover:bg-(--accent)/40"
          role="separator"
          aria-orientation="vertical"
        />

        {/* ---- the workspace itself ------------------------------------ */}
        <main className="flex min-w-0 flex-1 flex-col">
          <Tabs
            tabs={tabs}
            activeId={activePath}
            onSelect={setActivePath}
            onClose={closeTab}
          />

          {/* Breadcrumbs: where this file sits in the project. */}
          {activePath && (
            <div className="flex h-6 shrink-0 items-center gap-1 border-b border-(--border-hairline) bg-(--surface-panel) px-2.5">
              {breadcrumbs.map((part, index) => (
                <span key={index} className="flex items-center gap-1">
                  {index > 0 && (
                    <span className="text-[10px] text-(--text-tertiary)">/</span>
                  )}
                  <span
                    className={`lab-mono text-[10.5px] ${
                      index === breadcrumbs.length - 1
                        ? "text-(--text-secondary)"
                        : "text-(--text-tertiary)"
                    }`}
                  >
                    {part}
                  </span>
                </span>
              ))}
              {peersHere.length > 0 && (
                <span className="lab-mono ml-auto text-[10.5px] text-(--accent)">
                  {peersHere.map((item) => item.user.name).join(", ")} editing here
                </span>
              )}
            </div>
          )}

          <div className="min-h-0 flex-1">
            {activePath ? (
              <CollabEditor
                workspaceId={workspaceId}
                path={activePath}
                peers={peersHere}
                revealLine={revealLine}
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
              <div className="lab-grid flex h-full flex-col items-center justify-center gap-3 bg-(--surface-editor)">
                <RitzzCore size={56} state="idle" detailed />
                <p className="text-[13.5px] text-(--text-secondary)">
                  Open a file to start building.
                </p>
                <p className="max-w-xs text-center text-[12px] leading-relaxed text-(--text-tertiary)">
                  Or ask RITZZ in the console on the right — it reads this whole
                  project before it answers.
                </p>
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
                className="shrink-0 border-t border-(--border-hairline) bg-(--surface-panel)"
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

          {/* ---- status bar ---------------------------------------------- */}
          <div className="flex h-6 shrink-0 items-center gap-1 border-t border-(--border-hairline) bg-(--surface-toolbar) px-2">
            {(["console", "terminal"] as const).map((item) => (
              <button
                key={item}
                onClick={() => setDrawer(drawer === item ? null : item)}
                className={`rounded-sm px-2 py-0.5 text-[11px] font-semibold uppercase tracking-[0.08em] transition ${
                  drawer === item
                    ? "bg-(--accent-tint) text-(--accent)"
                    : "text-(--text-tertiary) hover:text-(--text-secondary)"
                }`}
              >
                {item}
              </button>
            ))}
            <span className="lab-mono ml-auto flex items-center gap-3 text-[10.5px] text-(--text-tertiary)">
              {peersHere.length > 0 && (
                <span className="text-(--accent)">
                  {peersHere.map((item) => item.user.name).join(", ")} here too
                </span>
              )}
              <span
                className="flex items-center gap-1"
                style={{
                  color:
                    docStatus === "connected"
                      ? "var(--accent-run)"
                      : docStatus === "readonly"
                        ? "var(--accent-amber)"
                        : "var(--text-tertiary)",
                }}
              >
                <span
                  className="h-1.5 w-1.5 rounded-full"
                  style={{ background: "currentColor" }}
                />
                {docStatus === "connected"
                  ? "LIVE"
                  : docStatus === "readonly"
                    ? "READ-ONLY"
                    : docStatus === "connecting"
                      ? "CONNECTING…"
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
                onActivity={setAgent}
              />
            </div>
          </>
        )}
      </div>
    </div>
  );
}
