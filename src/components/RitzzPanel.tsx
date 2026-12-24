"use client";

/**
 * The RITZZ panel: a conversation with the agent, beside the code.
 *
 * Everything in here comes from the real run — the transcript is replayed from
 * `agent_messages`, the live events arrive over Server-Sent Events as the
 * LangGraph nodes finish, and the diffs and task states are the agent's own.
 * Nothing is simulated: if no event says a file was written, the panel does
 * not say one was.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  type AgentEvent,
  type AgentSessionSummary,
  type AgentTask,
  type Approval,
  agentStreamUrl,
  api,
  canEdit,
  type Role,
} from "@/lib/ritzz";
import DiffView from "@/components/DiffView";
import { useToast } from "@/components/ToastProvider";
import { IconClose, IconPlus, IconRefresh } from "@/components/icons";

interface RitzzPanelProps {
  workspaceId: string;
  role: Role;
  /** Called when RITZZ changes a file, so the IDE can refresh its tree. */
  onFilesChanged: (paths: string[]) => void;
  onCollapse: () => void;
}

/** How each event kind reads in the transcript. */
const EVENT_STYLES: Record<
  string,
  { label: string; tone: "thinking" | "action" | "result" | "error" | "plain" }
> = {
  "run.started": { label: "Started", tone: "plain" },
  context: { label: "Project context", tone: "thinking" },
  reasoning: { label: "Reasoning", tone: "thinking" },
  plan: { label: "Plan", tone: "action" },
  generate: { label: "Generating", tone: "action" },
  verify: { label: "Verification", tone: "result" },
  debug: { label: "Debugging", tone: "action" },
  tool: { label: "Tool", tone: "action" },
  tools: { label: "Tools", tone: "action" },
  patch: { label: "Proposed change", tone: "action" },
  tasks: { label: "Tasks", tone: "plain" },
  "approval.requested": { label: "Needs your approval", tone: "action" },
  "approval.resolved": { label: "Decision", tone: "result" },
  result: { label: "Result", tone: "result" },
  error: { label: "Error", tone: "error" },
  step: { label: "Step", tone: "plain" },
};

const TONE_CLASS = {
  thinking: "border-(--border-hairline) text-(--text-secondary)",
  action: "border-(--accent)/40 text-(--text-primary)",
  result: "border-emerald-500/40 text-(--text-primary)",
  error: "border-(--accent-stop)/50 text-(--accent-stop)",
  plain: "border-(--border-hairline) text-(--text-tertiary)",
};

export default function RitzzPanel({
  workspaceId,
  role,
  onFilesChanged,
  onCollapse,
}: RitzzPanelProps) {
  const toast = useToast();
  const [sessions, setSessions] = useState<AgentSessionSummary[]>([]);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [tasks, setTasks] = useState<AgentTask[]>([]);
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [running, setRunning] = useState(false);
  const [prompt, setPrompt] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [deciding, setDeciding] = useState<string | null>(null);

  const transcriptRef = useRef<HTMLDivElement | null>(null);
  const changedRef = useRef<Set<string>>(new Set());
  const mayApprove = canEdit(role);

  // The stream must survive an unrelated re-render: tearing the EventSource
  // down mid-run would drop the events it was in the middle of delivering.
  const filesChangedRef = useRef(onFilesChanged);
  const loadSessionsRef = useRef<() => Promise<AgentSessionSummary[]>>(
    async () => [],
  );
  useEffect(() => {
    filesChangedRef.current = onFilesChanged;
  }, [onFilesChanged]);

  // ---- session loading --------------------------------------------------

  const loadSessions = useCallback(async () => {
    try {
      const list = await api.agentSessions(workspaceId);
      setSessions(list);
      return list;
    } catch (error) {
      toast.show(error instanceof Error ? error.message : "Couldn't load sessions.", "error");
      return [];
    }
  }, [workspaceId, toast]);

  const openSession = useCallback(
    async (id: string) => {
      setSessionId(id);
      setLoading(true);
      try {
        const detail = await api.agentSession(workspaceId, id);
        setEvents(detail.messages);
        setTasks(detail.tasks);
        setApprovals(detail.approvals);
        setRunning(detail.running);
      } catch (error) {
        toast.show(
          error instanceof Error ? error.message : "Couldn't open that session.",
          "error",
        );
      } finally {
        setLoading(false);
      }
    },
    [workspaceId, toast],
  );

  useEffect(() => {
    loadSessionsRef.current = loadSessions;
  }, [loadSessions]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const list = await loadSessions();
      if (cancelled) return;
      if (list.length > 0) {
        await openSession(list[0].id);
      } else {
        setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [loadSessions, openSession]);

  const startSession = async () => {
    try {
      const created = await api.createAgentSession(workspaceId);
      setSessions((prev) => [created, ...prev]);
      setEvents([]);
      setTasks([]);
      setApprovals([]);
      setSessionId(created.id);
    } catch (error) {
      toast.show(error instanceof Error ? error.message : "Couldn't start a session.", "error");
    }
  };

  // ---- the live stream --------------------------------------------------

  useEffect(() => {
    if (!sessionId) return;
    const source = new EventSource(agentStreamUrl(workspaceId, sessionId), {
      withCredentials: true,
    });

    source.onmessage = (message) => {
      let event: AgentEvent;
      try {
        event = JSON.parse(message.data);
      } catch {
        return;
      }
      if (event.kind === "run.started") setRunning(true);
      if (event.kind === "run.finished") {
        setRunning(false);
        // A finished run is the moment to refresh the tree once, rather than
        // on every individual write.
        const paths = Array.from(changedRef.current);
        changedRef.current.clear();
        filesChangedRef.current(paths);
        void loadSessionsRef.current();
      }
      if (event.kind === "tasks" && event.tasks) setTasks(event.tasks);
      if (event.kind === "approval.requested" && event.approval_id) {
        setApprovals((prev) => [
          ...prev.filter((item) => item.id !== event.approval_id),
          {
            id: event.approval_id!,
            session_id: sessionId,
            change_id: event.change_id ?? null,
            tool: event.tool ?? "",
            path: event.path ?? "",
            reason: event.reason ?? "",
            diff: event.diff ?? "",
            arguments: event.arguments ?? {},
            additions: event.additions ?? 0,
            deletions: event.deletions ?? 0,
            status: "pending",
            requested_by: "",
            created_at: event.at ?? new Date().toISOString(),
          },
        ]);
      }
      if (event.kind === "approval.resolved" && event.approval_id) {
        setApprovals((prev) => prev.filter((item) => item.id !== event.approval_id));
      }
      if (event.kind === "tool" && event.ok && event.path) {
        const writing = ["write_file", "generate_file", "update_file", "delete_file"];
        if (writing.includes(event.tool ?? "")) changedRef.current.add(event.path);
      }
      setEvents((prev) => [...prev, event]);
    };

    source.onerror = () => {
      // EventSource reconnects on its own; the transcript is replayed from the
      // server on the next session load, so nothing is lost here.
    };

    return () => source.close();
  }, [workspaceId, sessionId]);

  useEffect(() => {
    const node = transcriptRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [events, approvals]);

  // ---- actions ----------------------------------------------------------

  const send = async () => {
    const message = prompt.trim();
    if (!message || busy || running) return;
    let target = sessionId;
    setBusy(true);
    try {
      if (!target) {
        const created = await api.createAgentSession(workspaceId);
        setSessions((prev) => [created, ...prev]);
        target = created.id;
        setSessionId(created.id);
        // Give the stream a moment to attach before the run starts.
        await new Promise((resolve) => setTimeout(resolve, 150));
      }
      setEvents((prev) => [
        ...prev,
        { kind: "message", role: "user", message, at: new Date().toISOString() },
      ]);
      setPrompt("");
      await api.sendAgentMessage(workspaceId, target, message);
      setRunning(true);
    } catch (error) {
      toast.show(error instanceof Error ? error.message : "RITZZ could not start.", "error");
    } finally {
      setBusy(false);
    }
  };

  const decide = async (approval: Approval, approved: boolean) => {
    setDeciding(approval.id);
    try {
      const result = await api.decide(workspaceId, approval.id, approved);
      if (result.detail) toast.show(result.detail, "error");
      setApprovals((prev) => prev.filter((item) => item.id !== approval.id));
      if (approved && approval.path) changedRef.current.add(approval.path);
    } catch (error) {
      toast.show(error instanceof Error ? error.message : "Couldn't record that.", "error");
    } finally {
      setDeciding(null);
    }
  };

  const stop = async () => {
    if (!sessionId) return;
    try {
      await api.cancelAgentRun(workspaceId, sessionId);
    } catch (error) {
      toast.show(error instanceof Error ? error.message : "Couldn't stop the run.", "error");
    }
  };

  const visible = useMemo(
    () => events.filter((event) => event.kind !== "run.finished"),
    [events],
  );

  return (
    <aside className="flex h-full min-w-0 flex-col border-l border-(--border-hairline) bg-(--surface-sidebar)">
      <header className="flex h-9 shrink-0 items-center gap-2 border-b border-(--border-hairline) px-2.5">
        <span className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-(--text-tertiary)">
          <span
            className={`h-1.5 w-1.5 rounded-full ${
              running ? "animate-pulse bg-(--accent)" : "bg-(--text-tertiary)"
            }`}
          />
          RITZZ
        </span>
        <select
          aria-label="Session"
          value={sessionId ?? ""}
          onChange={(event) => openSession(event.target.value)}
          className="min-w-0 flex-1 truncate rounded border border-(--border-hairline) bg-transparent px-1.5 py-0.5 text-[11px] text-(--text-secondary) outline-none"
        >
          {sessions.length === 0 && <option value="">No sessions yet</option>}
          {sessions.map((item) => (
            <option key={item.id} value={item.id}>
              {item.title}
              {item.visibility === "private" ? " (private)" : ""}
            </option>
          ))}
        </select>
        <button
          title="New session"
          aria-label="New session"
          onClick={startSession}
          className="rounded p-1 text-(--text-secondary) hover:bg-black/[.06] hover:text-(--text-primary) dark:hover:bg-white/[.08]"
        >
          <IconPlus className="h-3.5 w-3.5" />
        </button>
        <button
          title="Reload this session"
          aria-label="Reload this session"
          onClick={() => sessionId && openSession(sessionId)}
          className="rounded p-1 text-(--text-secondary) hover:bg-black/[.06] hover:text-(--text-primary) dark:hover:bg-white/[.08]"
        >
          <IconRefresh className="h-3.5 w-3.5" />
        </button>
        <button
          title="Hide the RITZZ panel"
          aria-label="Hide the RITZZ panel"
          onClick={onCollapse}
          className="rounded p-1 text-(--text-secondary) hover:bg-black/[.06] hover:text-(--text-primary) dark:hover:bg-white/[.08]"
        >
          <IconClose className="h-3 w-3" />
        </button>
      </header>

      {tasks.length > 0 && <TaskList tasks={tasks} />}

      <div ref={transcriptRef} className="flex-1 overflow-y-auto px-2.5 py-3">
        {loading && (
          <p className="text-[12px] text-(--text-tertiary)">Loading the session…</p>
        )}
        {!loading && visible.length === 0 && (
          <div className="rounded-lg border border-dashed border-(--border-hairline-strong) px-3 py-6 text-center text-[12px] leading-relaxed text-(--text-tertiary)">
            Ask RITZZ about this project.
            <br />
            It reads the workspace, plans, edits and verifies — and every change
            it proposes comes to you as a diff first.
          </div>
        )}
        <div className="flex flex-col gap-2">
          {visible.map((event, index) => (
            <EventRow key={event.id ?? `${event.sequence ?? index}-${index}`} event={event} />
          ))}
        </div>

        {approvals.map((approval) => (
          <ApprovalCard
            key={approval.id}
            approval={approval}
            canDecide={mayApprove}
            busy={deciding === approval.id}
            onDecide={decide}
          />
        ))}
      </div>

      <footer className="shrink-0 border-t border-(--border-hairline) p-2">
        <textarea
          value={prompt}
          onChange={(event) => setPrompt(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              void send();
            }
          }}
          rows={3}
          placeholder={
            running
              ? "RITZZ is working…"
              : canEdit(role)
                ? "Ask RITZZ to explain, plan, or change this project"
                : "Ask RITZZ about this project (your role is read-only)"
          }
          className="w-full resize-none rounded-md border border-(--border-hairline-strong) bg-white px-2.5 py-2 text-[12px] leading-relaxed outline-none placeholder:text-(--text-tertiary) focus-visible:border-(--accent) dark:bg-white/[.06]"
        />
        <div className="mt-1.5 flex items-center gap-2">
          <button
            onClick={send}
            disabled={busy || running || !prompt.trim()}
            className="h-7 flex-1 rounded-md bg-(--accent) text-[12px] font-medium text-white transition hover:brightness-110 disabled:opacity-50"
          >
            {busy ? "Sending…" : running ? "Working…" : "Send"}
          </button>
          {running && (
            <button
              onClick={stop}
              className="h-7 rounded-md border border-(--accent-stop)/40 px-2.5 text-[12px] text-(--accent-stop) hover:bg-(--accent-stop)/10"
            >
              Stop
            </button>
          )}
        </div>
      </footer>
    </aside>
  );
}

function TaskList({ tasks }: { tasks: AgentTask[] }) {
  const done = tasks.filter((task) => task.status === "completed").length;
  return (
    <div className="shrink-0 border-b border-(--border-hairline) px-2.5 py-2">
      <div className="mb-1 flex items-center justify-between text-[10px] font-semibold uppercase tracking-wide text-(--text-tertiary)">
        <span>Tasks</span>
        <span>
          {done}/{tasks.length} complete
        </span>
      </div>
      <ul className="flex flex-col gap-0.5">
        {tasks.map((task) => (
          <li key={task.id} className="flex items-start gap-1.5 text-[11px] leading-snug">
            <span className="mt-[3px] shrink-0">{TASK_MARK[task.status] ?? "•"}</span>
            <span
              className={
                task.status === "failed"
                  ? "text-(--accent-stop)"
                  : task.status === "completed"
                    ? "text-(--text-secondary) line-through decoration-(--text-tertiary)"
                    : "text-(--text-primary)"
              }
            >
              {task.name}
              {task.attempts > 1 && (
                <span className="text-(--text-tertiary)"> · attempt {task.attempts}</span>
              )}
              {task.error && <span className="block text-(--accent-stop)">{task.error}</span>}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

const TASK_MARK: Record<string, string> = {
  pending: "○",
  in_progress: "◐",
  completed: "●",
  failed: "✕",
};

function EventRow({ event }: { event: AgentEvent }) {
  if (event.role === "user") {
    return (
      <div className="self-end rounded-lg rounded-br-sm bg-(--accent) px-2.5 py-1.5 text-[12px] leading-relaxed whitespace-pre-wrap text-white">
        {event.message}
      </div>
    );
  }
  if (event.kind === "message") {
    return (
      <div className="rounded-lg border border-(--border-hairline) bg-white px-2.5 py-2 text-[12px] leading-relaxed whitespace-pre-wrap dark:bg-white/[.04]">
        {event.message}
      </div>
    );
  }

  const style = EVENT_STYLES[event.kind] ?? { label: event.kind, tone: "plain" as const };
  const tone = event.ok === false || event.kind === "error" ? "error" : style.tone;

  return (
    <div className={`border-l-2 pl-2 ${TONE_CLASS[tone]}`}>
      <div className="text-[10px] font-semibold uppercase tracking-wide opacity-70">
        {style.label}
      </div>
      {event.message && (
        <div className="text-[11.5px] leading-snug whitespace-pre-wrap">{event.message}</div>
      )}
      {event.kind === "patch" && event.diff && <DiffView diff={event.diff} />}
      {event.kind === "result" && <ResultDetail event={event} />}
      {(event.stdout || event.stderr) && (
        <pre className="mt-1 max-h-40 overflow-auto rounded bg-black/40 p-1.5 font-mono text-[10.5px] text-neutral-300">
          {`${event.stdout ?? ""}${event.stderr ?? ""}`.trim()}
        </pre>
      )}
      {event.error && (
        <div className="mt-0.5 text-[11px] text-(--accent-stop)">{event.error}</div>
      )}
      {event.files && event.files.length > 0 && (
        <div className="mt-0.5 text-[10.5px] text-(--text-tertiary)">
          {event.files.join(" · ")}
        </div>
      )}
    </div>
  );
}

function ResultDetail({ event }: { event: AgentEvent }) {
  return (
    <div className="mt-0.5 flex flex-col gap-0.5 text-[11px]">
      {event.test_command && (
        <span className="text-(--text-tertiary)">
          Test command: <code className="font-mono">{event.test_command}</code>
        </span>
      )}
      {event.verification_error && (
        <span className="text-(--accent-stop)">{event.verification_error}</span>
      )}
      {event.debug_diagnosis && <span>Diagnosis: {event.debug_diagnosis}</span>}
    </div>
  );
}

function ApprovalCard({
  approval,
  canDecide,
  busy,
  onDecide,
}: {
  approval: Approval;
  canDecide: boolean;
  busy: boolean;
  onDecide: (approval: Approval, approved: boolean) => void;
}) {
  const command = typeof approval.arguments?.command === "string"
    ? (approval.arguments.command as string)
    : "";
  return (
    <div className="mt-3 rounded-lg border border-(--accent)/50 bg-(--accent-tint) p-2.5">
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-[11px] font-semibold text-(--text-primary)">
          {approval.path || approval.tool}
        </span>
        {(approval.additions > 0 || approval.deletions > 0) && (
          <span className="shrink-0 font-mono text-[10.5px]">
            <span className="text-emerald-500">+{approval.additions}</span>{" "}
            <span className="text-rose-500">−{approval.deletions}</span>
          </span>
        )}
      </div>
      <p className="mt-0.5 text-[11px] leading-snug text-(--text-secondary)">
        {approval.reason}
      </p>
      {command && (
        <pre className="mt-1 overflow-x-auto rounded bg-black/40 p-1.5 font-mono text-[11px] text-neutral-200">
          {command}
        </pre>
      )}
      {approval.diff && approval.diff !== "(No content changes.)" && (
        <DiffView diff={approval.diff} />
      )}
      <div className="mt-2 flex gap-2">
        <button
          disabled={!canDecide || busy}
          onClick={() => onDecide(approval, true)}
          className="h-7 flex-1 rounded-md bg-(--accent-run) text-[12px] font-medium text-white transition hover:brightness-110 disabled:opacity-50"
        >
          {busy ? "…" : "Accept"}
        </button>
        <button
          disabled={!canDecide || busy}
          onClick={() => onDecide(approval, false)}
          className="h-7 flex-1 rounded-md border border-(--border-hairline-strong) text-[12px] text-(--text-primary) transition hover:bg-black/[.05] disabled:opacity-50 dark:hover:bg-white/[.07]"
        >
          Reject
        </button>
      </div>
      {!canDecide && (
        <p className="mt-1 text-[10.5px] text-(--text-tertiary)">
          Your role in this workspace cannot approve changes.
        </p>
      )}
    </div>
  );
}
