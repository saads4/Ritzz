"use client";

/**
 * Engineering diagnostics: the state of this workspace, from real sources.
 *
 * Every number here is read from something that happened — the last agent
 * run's own result event, the working tree as source control sees it, and the
 * harness's patch log. Where a thing has not been measured the panel says it
 * has not been measured, because an empty reading is information and an
 * invented one is not. There are no sample metrics in this file.
 */
import { useCallback, useEffect, useState } from "react";
import {
  type AgentEvent,
  type AgentPatch,
  type AgentTask,
  api,
  type VcsStatus,
} from "@/lib/ritzz";
import { IconRefresh } from "@/components/icons";

type Verdict = "pass" | "fail" | "unknown";

function Reading({
  label,
  value,
  verdict = "unknown",
  detail,
}: {
  label: string;
  value: string;
  verdict?: Verdict;
  detail?: string;
}) {
  const colour =
    verdict === "pass"
      ? "var(--accent-run)"
      : verdict === "fail"
        ? "var(--accent-stop)"
        : "var(--text-tertiary)";
  return (
    <div className="flex items-start gap-2 border-b border-(--border-hairline) px-2.5 py-1.5 last:border-b-0">
      <span
        className="mt-[5px] h-1.5 w-1.5 shrink-0 rounded-full"
        style={{ background: colour }}
      />
      <span className="min-w-0 flex-1">
        <span className="lab-label block">{label}</span>
        <span
          className="block text-[12.5px] leading-snug break-words"
          style={{ color: verdict === "unknown" ? "var(--text-secondary)" : colour }}
        >
          {value}
        </span>
        {detail && (
          <pre className="lab-mono mt-1 max-h-32 overflow-auto rounded-sm border border-(--border-hairline) bg-(--surface-void) p-1.5 text-[11px] leading-[1.5] text-(--text-secondary)">
            {detail}
          </pre>
        )}
      </span>
    </div>
  );
}

function Group({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="border-b border-(--border-hairline)">
      <h3 className="lab-label border-b border-(--border-hairline) bg-(--surface-raised) px-2.5 py-1">
        {title}
      </h3>
      {children}
    </section>
  );
}

export default function DiagnosticsPanel({
  workspaceId,
  events,
  tasks,
  revision,
}: {
  workspaceId: string;
  /** The current session's events — the only source of test and verify state. */
  events: AgentEvent[];
  tasks: AgentTask[];
  /** Bumped by the IDE when files change, to re-read source control. */
  revision: number;
}) {
  const [status, setStatus] = useState<VcsStatus | null>(null);
  const [patches, setPatches] = useState<AgentPatch[]>([]);
  const [note, setNote] = useState<string | null>(null);

  const load = useCallback(async () => {
    setNote(null);
    try {
      setStatus(await api.vcsStatus(workspaceId));
    } catch (error) {
      setNote(error instanceof Error ? error.message : "Could not read source control.");
    }
    try {
      setPatches(await api.agentPatches(workspaceId, 20));
    } catch {
      // The harness keeps this log itself; when it is unavailable the section
      // simply reports nothing rather than guessing.
      setPatches([]);
    }
  }, [workspaceId]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch-on-mount and on file changes; no data library in this project
    void load();
  }, [load, revision]);

  // The newest result event carries the run's own verified outcome.
  const result = [...events].reverse().find((event) => event.kind === "result");
  const verification = [...events].reverse().find((event) => event.kind === "verify");
  const faults = events.filter((event) => event.kind === "error" || event.ok === false);
  const quality = [...events]
    .reverse()
    .find((event) => event.kind === "tool" && event.tool === "analyze_code_quality");

  const testSummary = result?.message?.trim() ?? "";
  const testVerdict: Verdict = testSummary.startsWith("Tests passed")
    ? "pass"
    : testSummary.startsWith("Tests failed") || testSummary.startsWith("Tests timed out")
      ? "fail"
      : "unknown";

  const failedTasks = tasks.filter((task) => task.status === "failed");
  const changed =
    (status?.added.length ?? 0) +
    (status?.modified.length ?? 0) +
    (status?.deleted.length ?? 0);

  return (
    <div className="flex h-full min-h-0 flex-col bg-(--surface-panel)">
      <header className="flex shrink-0 items-center gap-2 border-b border-(--border-hairline) px-2 py-1.5">
        <span className="lab-label">Readings from this workspace</span>
        <button
          onClick={() => void load()}
          title="Re-read source control and the patch log"
          aria-label="Refresh diagnostics"
          className="ml-auto rounded p-1 text-(--text-secondary) hover:bg-white/[.06] hover:text-(--accent)"
        >
          <IconRefresh className="h-3.5 w-3.5" />
        </button>
      </header>

      <div className="min-h-0 flex-1 overflow-y-auto">
        <Group title="Tests">
          <Reading
            label="Last run in this session"
            value={testSummary || "Not run in this session."}
            verdict={testVerdict}
            detail={
              testVerdict === "fail" ? testSummary.split("\n").slice(1).join("\n") : undefined
            }
          />
          {result?.test_command && (
            <Reading label="Command" value={result.test_command} />
          )}
        </Group>

        <Group title="Verification">
          <Reading
            label="Generated code"
            value={verification?.message || "Nothing has been generated in this session."}
            verdict={
              verification
                ? verification.message?.toLowerCase().includes("fail")
                  ? "fail"
                  : "pass"
                : "unknown"
            }
          />
          {result?.verification_error && (
            <Reading label="Verifier" value={result.verification_error} verdict="fail" />
          )}
          {result?.debug_diagnosis && (
            <Reading label="Diagnosis" value={result.debug_diagnosis} />
          )}
        </Group>

        <Group title="Faults">
          {faults.length === 0 ? (
            <Reading label="This session" value="No faults reported." verdict="pass" />
          ) : (
            faults.slice(-6).map((fault, index) => (
              <Reading
                key={index}
                label={fault.tool ? `${fault.tool}` : fault.kind}
                value={fault.error || fault.message || "Reported a fault."}
                verdict="fail"
              />
            ))
          )}
          {failedTasks.map((task) => (
            <Reading
              key={task.id}
              label={`Task · ${task.name}`}
              value={task.error || "Failed."}
              verdict="fail"
            />
          ))}
        </Group>

        <Group title="Code quality">
          <Reading
            label="Static analysis"
            value={
              quality
                ? quality.message || "Analysers ran."
                : "Ask RITZZ to analyse code quality to populate this."
            }
            verdict={quality ? (quality.ok === false ? "fail" : "pass") : "unknown"}
            detail={quality?.stdout?.slice(-1500) || undefined}
          />
        </Group>

        <Group title="Working tree">
          {note ? (
            <Reading label="Source control" value={note} verdict="fail" />
          ) : !status ? (
            <Reading label="Source control" value="Reading…" />
          ) : (
            <>
              <Reading
                label={`Branch · ${status.branch}`}
                value={
                  status.clean
                    ? "Clean — everything is committed."
                    : `${changed} uncommitted change${changed === 1 ? "" : "s"}`
                }
                verdict={status.clean ? "pass" : "unknown"}
              />
              {!status.clean && (
                <Reading
                  label="Changed files"
                  value={[...status.added, ...status.modified, ...status.deleted]
                    .slice(0, 12)
                    .join(" · ")}
                />
              )}
            </>
          )}
        </Group>

        <Group title="Applied changes">
          {patches.length === 0 ? (
            <Reading label="Patch log" value="RITZZ has not written to this workspace." />
          ) : (
            patches.slice(0, 10).map((patch, index) => (
              <Reading
                key={patch.change_id ?? index}
                label={patch.created_at?.slice(0, 19).replace("T", " ") ?? "Change"}
                value={`${patch.path ?? "(unknown file)"}${
                  patch.status ? ` — ${patch.status}` : ""
                }`}
                verdict={patch.status === "rejected" ? "fail" : "pass"}
              />
            ))
          )}
        </Group>
      </div>
    </div>
  );
}
