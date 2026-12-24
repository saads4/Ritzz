"use client";

/**
 * Source control for the shared working tree: what changed, commit, branches,
 * and the history — including which commits came from RITZZ.
 */
import { useCallback, useEffect, useState } from "react";
import {
  api,
  canEdit,
  type CommitSummary,
  type Role,
  type VcsStatus,
} from "@/lib/ritzz";
import DiffView from "@/components/DiffView";
import { useToast } from "@/components/ToastProvider";
import { useDialog } from "@/components/DialogProvider";
import { IconRefresh } from "@/components/icons";

interface GitPanelProps {
  workspaceId: string;
  role: Role;
  /** Bumped by the page whenever the tree changes, to re-read the status. */
  revision: number;
  onCheckout: () => void;
}

export default function GitPanel({
  workspaceId,
  role,
  revision,
  onCheckout,
}: GitPanelProps) {
  const toast = useToast();
  const dialog = useDialog();
  const [status, setStatus] = useState<VcsStatus | null>(null);
  const [commits, setCommits] = useState<CommitSummary[]>([]);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [openDiff, setOpenDiff] = useState<{ path: string; diff: string } | null>(null);
  const mayCommit = canEdit(role);

  const refresh = useCallback(async () => {
    try {
      const [state, log] = await Promise.all([
        api.vcsStatus(workspaceId),
        api.commits(workspaceId, 20),
      ]);
      setStatus(state);
      setCommits(log);
    } catch (error) {
      toast.show(
        error instanceof Error ? error.message : "Couldn't read source control.",
        "error",
      );
    }
  }, [workspaceId, toast]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- re-reads source control when the tree changes
    void refresh();
  }, [refresh, revision]);

  const commit = async () => {
    const text = message.trim();
    if (!text) return;
    setBusy(true);
    try {
      const result = await api.commit(workspaceId, text);
      toast.show(`Committed ${result.changes.length} file(s).`, "success");
      setMessage("");
      await refresh();
    } catch (error) {
      toast.show(error instanceof Error ? error.message : "Couldn't commit.", "error");
    } finally {
      setBusy(false);
    }
  };

  const newBranch = async () => {
    const name = await dialog.prompt({
      title: "New branch",
      label: "Branch name",
      placeholder: "feature/login",
      confirmLabel: "Create",
    });
    if (!name) return;
    try {
      await api.createBranch(workspaceId, name.trim());
      await refresh();
      toast.show(`Created ${name.trim()}.`, "success");
    } catch (error) {
      toast.show(error instanceof Error ? error.message : "Couldn't create it.", "error");
    }
  };

  const switchTo = async (branch: string) => {
    if (!status || branch === status.branch) return;
    try {
      await api.checkout(workspaceId, branch);
      await refresh();
      onCheckout();
      toast.show(`Switched to ${branch}.`, "success");
    } catch (error) {
      toast.show(error instanceof Error ? error.message : "Couldn't switch.", "error");
    }
  };

  const showDiff = async (path: string) => {
    try {
      const result = await api.fileDiff(workspaceId, path);
      setOpenDiff(result);
    } catch (error) {
      toast.show(error instanceof Error ? error.message : "No diff available.", "error");
    }
  };

  const changes = status
    ? [
        ...status.added.map((path) => ({ path, change: "A" })),
        ...status.modified.map((path) => ({ path, change: "M" })),
        ...status.deleted.map((path) => ({ path, change: "D" })),
      ]
    : [];

  return (
    <div className="flex h-full flex-col text-[12px]">
      <div className="flex h-8 shrink-0 items-center justify-between gap-2 px-2.5">
        <span className="text-[11px] font-semibold uppercase tracking-wide text-(--text-tertiary)">
          Source control
        </span>
        <button
          title="Refresh"
          aria-label="Refresh source control"
          onClick={refresh}
          className="rounded p-1 text-(--text-secondary) hover:bg-black/[.06] hover:text-(--text-primary) dark:hover:bg-white/[.08]"
        >
          <IconRefresh className="h-3.5 w-3.5" />
        </button>
      </div>

      <div className="flex-1 overflow-y-auto px-2.5 pb-3">
        <div className="mb-2 flex items-center gap-1.5">
          <select
            aria-label="Branch"
            value={status?.branch ?? ""}
            onChange={(event) => switchTo(event.target.value)}
            disabled={!mayCommit}
            className="min-w-0 flex-1 rounded border border-(--border-hairline) bg-transparent px-1.5 py-1 text-[11px] outline-none disabled:opacity-60"
          >
            {(status?.branches ?? []).map((branch) => (
              <option key={branch.name} value={branch.name}>
                {branch.name}
              </option>
            ))}
          </select>
          <button
            onClick={newBranch}
            disabled={!mayCommit}
            className="rounded border border-(--border-hairline) px-2 py-1 text-[11px] text-(--text-secondary) hover:text-(--text-primary) disabled:opacity-60"
          >
            New
          </button>
        </div>

        <div className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-(--text-tertiary)">
          Changes ({changes.length})
        </div>
        {changes.length === 0 && (
          <p className="mb-3 text-[11px] text-(--text-tertiary)">
            Nothing has changed since the last commit.
          </p>
        )}
        <ul className="mb-3 flex flex-col">
          {changes.map((item) => (
            <li key={`${item.change}-${item.path}`}>
              <button
                onClick={() => showDiff(item.path)}
                className="flex w-full items-center gap-1.5 rounded px-1 py-0.5 text-left hover:bg-black/[.05] dark:hover:bg-white/[.06]"
              >
                <span
                  className={`w-3 shrink-0 font-mono text-[11px] ${
                    item.change === "A"
                      ? "text-emerald-500"
                      : item.change === "D"
                        ? "text-rose-500"
                        : "text-amber-500"
                  }`}
                >
                  {item.change}
                </span>
                <span className="truncate text-[11.5px]">{item.path}</span>
              </button>
            </li>
          ))}
        </ul>

        {openDiff && (
          <div className="mb-3 rounded border border-(--border-hairline) p-1.5">
            <div className="mb-1 flex items-center justify-between">
              <span className="truncate font-mono text-[11px]">{openDiff.path}</span>
              <button
                onClick={() => setOpenDiff(null)}
                className="text-[11px] text-(--text-tertiary) hover:text-(--text-primary)"
              >
                Close
              </button>
            </div>
            <DiffView diff={openDiff.diff} />
          </div>
        )}

        <textarea
          value={message}
          onChange={(event) => setMessage(event.target.value)}
          rows={2}
          disabled={!mayCommit}
          placeholder="Commit message"
          className="w-full resize-none rounded-md border border-(--border-hairline-strong) bg-white px-2 py-1.5 text-[11.5px] outline-none placeholder:text-(--text-tertiary) focus-visible:border-(--accent) disabled:opacity-60 dark:bg-white/[.06]"
        />
        <button
          onClick={commit}
          disabled={!mayCommit || busy || !message.trim() || changes.length === 0}
          className="mt-1.5 h-7 w-full rounded-md bg-(--accent) text-[12px] font-medium text-white transition hover:brightness-110 disabled:opacity-50"
        >
          {busy ? "Committing…" : `Commit ${changes.length} file(s)`}
        </button>

        <div className="mt-4 mb-1 text-[10px] font-semibold uppercase tracking-wide text-(--text-tertiary)">
          History
        </div>
        <ul className="flex flex-col gap-1">
          {commits.length === 0 && (
            <li className="text-[11px] text-(--text-tertiary)">No commits yet.</li>
          )}
          {commits.map((entry) => (
            <li key={entry.id} className="leading-snug">
              <div className="truncate text-[11.5px]">{entry.message}</div>
              <div className="text-[10.5px] text-(--text-tertiary)">
                {new Date(entry.created_at).toLocaleString()} · {entry.changed_files ?? 0} file(s)
                {entry.agent_session_id ? " · RITZZ" : ""}
              </div>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
