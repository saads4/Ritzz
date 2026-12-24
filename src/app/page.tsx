"use client";

/**
 * The workspace list: shared projects from RITZZ Core, plus the local-folder
 * mode for editing a directory on this machine without a backend.
 */
import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { api, type User, type Workspace } from "@/lib/ritzz";
import { IconFolder, IconTrash } from "@/components/icons";
import { useToast } from "@/components/ToastProvider";
import { useDialog } from "@/components/DialogProvider";
import { isFileSystemAccessSupported } from "@/lib/localFs";
import { saveDirectoryHandle } from "@/lib/localHandleStore";
import { setPendingDirectoryHandle } from "@/lib/pendingLocalHandle";

export default function Home() {
  const router = useRouter();
  const toast = useToast();
  const dialog = useDialog();

  const [user, setUser] = useState<User | null>(null);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [loading, setLoading] = useState(true);
  const [newName, setNewName] = useState("");
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [localFsSupported, setLocalFsSupported] = useState(false);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- feature detection must run client-side to avoid an SSR/hydration mismatch
    setLocalFsSupported(isFileSystemAccessSupported());
  }, []);

  const load = useCallback(async () => {
    try {
      const account = await api.me();
      if (!account) {
        router.replace("/login");
        return;
      }
      setUser(account);
      setWorkspaces(await api.workspaces());
      setError(null);
    } catch (problem) {
      setError(
        problem instanceof Error
          ? `${problem.message} Is RITZZ Core running on port 8000?`
          : "Could not reach RITZZ Core.",
      );
    } finally {
      setLoading(false);
    }
  }, [router]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch-on-mount; no data library in this project
    void load();
  }, [load]);

  const createWorkspace = async () => {
    if (creating) return;
    setCreating(true);
    try {
      const workspace = await api.createWorkspace(newName.trim() || "Untitled Workspace");
      setNewName("");
      router.push(`/workspace/${workspace.id}`);
    } catch (problem) {
      toast.show(
        problem instanceof Error ? problem.message : "Couldn't create the workspace.",
        "error",
      );
    } finally {
      setCreating(false);
    }
  };

  const openLocalFolder = async () => {
    if (!localFsSupported) {
      toast.show(
        "Local folder editing needs Chrome or Edge — not supported in this browser.",
        "error",
      );
      return;
    }
    try {
      const handle = await window.showDirectoryPicker({ mode: "readwrite" });
      await saveDirectoryHandle(handle);
      setPendingDirectoryHandle(handle);
      router.push("/local");
    } catch (problem) {
      if (problem instanceof DOMException && problem.name === "AbortError") return;
      toast.show("Couldn't open that folder.", "error");
    }
  };

  const removeWorkspace = async (workspace: Workspace) => {
    const confirmed = await dialog.confirm({
      title: `Delete "${workspace.name}"?`,
      message:
        "This permanently deletes the workspace, its files and its history for every collaborator. This can't be undone.",
      confirmLabel: "Delete",
      destructive: true,
    });
    if (!confirmed) return;
    setDeletingId(workspace.id);
    try {
      await api.deleteWorkspace(workspace.id);
      setWorkspaces((previous) => previous.filter((item) => item.id !== workspace.id));
    } catch (problem) {
      toast.show(
        problem instanceof Error ? problem.message : "Couldn't delete the workspace.",
        "error",
      );
    } finally {
      setDeletingId(null);
    }
  };

  const signOut = async () => {
    await api.logout().catch(() => undefined);
    router.replace("/login");
  };

  return (
    <div className="flex min-h-screen flex-1 flex-col items-center bg-(--surface-panel) px-6 py-20 text-(--text-primary)">
      <div className="w-full max-w-xl">
        <div className="mb-8 flex items-start justify-between gap-4">
          <div>
            <h1 className="mb-1 text-[28px] font-semibold tracking-tight">RITZZ</h1>
            <p className="text-[13px] text-(--text-secondary)">
              Your collaborative AI coding environment — edit together, and build
              with RITZZ.
            </p>
          </div>
          {user && (
            <div className="shrink-0 text-right">
              <div className="text-[12px] text-(--text-secondary)">{user.name}</div>
              <button
                onClick={signOut}
                className="text-[11px] text-(--text-tertiary) hover:text-(--accent)"
              >
                Sign out
              </button>
            </div>
          )}
        </div>

        {error && (
          <div className="mb-6 rounded-lg border border-(--accent-stop)/30 bg-(--accent-stop)/10 px-3.5 py-3 text-[13px] leading-relaxed text-(--accent-stop)">
            {error}
          </div>
        )}

        <div className="mb-10 flex gap-2">
          <input
            className="h-9 flex-1 rounded-md border border-(--border-hairline-strong) bg-white px-3 text-[13px] outline-none placeholder:text-(--text-tertiary) focus-visible:border-(--accent) disabled:opacity-60 dark:bg-white/[.06]"
            placeholder="New workspace name"
            value={newName}
            disabled={creating}
            onChange={(event) => setNewName(event.target.value)}
            onKeyDown={(event) => event.key === "Enter" && createWorkspace()}
          />
          <button
            onClick={createWorkspace}
            disabled={creating}
            className="h-9 min-w-[76px] rounded-md bg-(--accent) px-4 text-[13px] font-medium text-white transition hover:brightness-110 disabled:opacity-60"
          >
            {creating ? "Creating…" : "Create"}
          </button>
        </div>

        <button
          onClick={openLocalFolder}
          title={localFsSupported ? undefined : "Needs Chrome or Edge"}
          className="mb-10 flex h-11 w-full items-center justify-center gap-2 rounded-lg border border-dashed border-(--border-hairline-strong) text-[13px] font-medium text-(--text-secondary) transition-colors hover:border-(--accent) hover:text-(--accent)"
        >
          <IconFolder className="h-4 w-4" />
          Open a Local Folder
        </button>

        <h2 className="mb-3 text-[11px] font-semibold uppercase tracking-wide text-(--text-tertiary)">
          Your Workspaces
        </h2>

        {loading && (
          <div className="flex flex-col gap-1.5">
            {[0, 1, 2].map((index) => (
              <div
                key={index}
                className="h-[52px] animate-pulse rounded-lg bg-black/[.04] dark:bg-white/[.05]"
              />
            ))}
          </div>
        )}

        {!loading && workspaces.length === 0 && !error && (
          <div className="rounded-lg border border-dashed border-(--border-hairline-strong) px-4 py-8 text-center text-[13px] text-(--text-tertiary)">
            No workspaces yet — create one above to get started.
          </div>
        )}

        <div className="flex flex-col gap-1.5">
          {workspaces.map((workspace) => (
            <div
              key={workspace.id}
              className="group flex items-center gap-3 rounded-lg border border-(--border-hairline) bg-white px-3.5 py-2.5 text-[13px] transition-colors hover:bg-black/[.03] dark:bg-white/[.04] dark:hover:bg-white/[.07]"
            >
              <button
                onClick={() => router.push(`/workspace/${workspace.id}`)}
                className="flex min-w-0 flex-1 items-center gap-3 text-left"
              >
                <span className="text-(--accent)">
                  <IconFolder className="h-5 w-5" />
                </span>
                <span className="min-w-0 flex-1">
                  <div className="truncate font-medium">{workspace.name}</div>
                  <div className="mt-0.5 text-[11px] text-(--text-tertiary)">
                    {workspace.role} · {workspace.member_count} member
                    {workspace.member_count === 1 ? "" : "s"} ·{" "}
                    {new Date(workspace.updated_at).toLocaleString()}
                  </div>
                </span>
              </button>
              {workspace.role === "owner" && (
                <button
                  title="Delete workspace"
                  aria-label={`Delete ${workspace.name}`}
                  onClick={() => removeWorkspace(workspace)}
                  disabled={deletingId === workspace.id}
                  className="rounded-md p-1.5 text-(--text-tertiary) opacity-0 transition hover:bg-(--accent-stop)/10 hover:text-(--accent-stop) focus-visible:opacity-100 group-hover:opacity-100 disabled:opacity-60"
                >
                  <IconTrash className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
