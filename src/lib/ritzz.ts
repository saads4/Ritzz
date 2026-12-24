/**
 * The browser's view of RITZZ Core.
 *
 * Every call carries the session cookie, so the backend's role checks apply to
 * the IDE exactly as they do to a script. Errors come back as FastAPI's
 * `{detail}`, which `request` turns into an Error with that message so callers
 * can show the server's own wording rather than inventing one.
 */

export const API_BASE =
  process.env.NEXT_PUBLIC_RITZZ_API_URL?.replace(/\/$/, "") || "http://localhost:8000";

export interface User {
  id: string;
  email: string;
  name: string;
  avatar_color: string;
}

export interface Workspace {
  id: string;
  name: string;
  description: string;
  owner_id: string;
  default_branch: string;
  role: Role;
  member_count: number;
  created_at: string;
  updated_at: string;
}

export type Role = "owner" | "admin" | "editor" | "viewer";

export const ROLE_RANK: Record<Role, number> = {
  viewer: 0,
  editor: 1,
  admin: 2,
  owner: 3,
};

export function canEdit(role: Role | undefined): boolean {
  return role ? ROLE_RANK[role] >= ROLE_RANK.editor : false;
}

export interface TreeEntry {
  id: string;
  name: string;
  type: "file" | "folder";
  children?: TreeEntry[];
}

export interface FileMetadata {
  updated_at: string;
  updated_by: string | null;
  updated_by_name?: string | null;
  size: number;
}

export interface Member {
  user_id: string;
  name: string;
  email: string;
  avatar_color: string;
  role: Role;
  joined_at: string;
}

export interface Presence {
  connection_id: string;
  user: User & { role: Role };
  path: string;
  cursor: { line: number; column: number } | null;
  selection: { startLine: number; startColumn: number; endLine: number; endColumn: number } | null;
  joined_at: string;
}

export interface AgentSessionSummary {
  id: string;
  title: string;
  visibility: "shared" | "private";
  status: string;
  created_by: string;
  created_by_name: string;
  created_at: string;
  updated_at: string;
  last_run_id: string | null;
}

/** One entry in the RITZZ panel's transcript — a turn, or something it did. */
export interface AgentEvent {
  id?: number | string;
  role?: "user" | "assistant" | "agent" | "system";
  kind: string;
  message?: string;
  at?: string;
  sequence?: number;
  run_id?: string;
  session_id?: string;
  /** Set on tool events. */
  tool?: string;
  ok?: boolean;
  path?: string;
  error?: string;
  returncode?: number | null;
  stdout?: string;
  stderr?: string;
  arguments?: Record<string, unknown>;
  /** Set on patch and approval events. */
  approval_id?: string;
  change_id?: string;
  diff?: string;
  additions?: number;
  deletions?: number;
  reason?: string;
  approved?: boolean;
  command?: string;
  /** Set on plan and task events. */
  tasks?: AgentTask[];
  plan?: { project_summary?: string; files?: unknown[] };
  files?: string[];
  test_command?: string;
  /** Set on result events. */
  test_summary?: string;
  verification_error?: string;
  debug_error?: string;
  debug_diagnosis?: string;
  status?: string;
  author_name?: string;
  synced_files?: string[];
  route?: string;
  node?: string;
}

export interface AgentTask {
  id: string;
  name: string;
  description?: string;
  status: "pending" | "in_progress" | "completed" | "failed";
  attempts: number;
  affected_files: string[];
  error?: string;
}

export interface Approval {
  id: string;
  session_id: string;
  change_id: string | null;
  tool: string;
  path: string;
  reason: string;
  diff: string;
  arguments: Record<string, unknown>;
  additions: number;
  deletions: number;
  status: string;
  requested_by: string;
  created_at: string;
}

/** One file change RITZZ has already applied, from the harness's own log. */
export interface AgentPatch {
  change_id?: string;
  session_id?: string;
  path?: string;
  status?: string;
  rollback_of?: string | null;
  created_at?: string;
}

export interface CommitSummary {
  id: string;
  branch: string;
  parent_id: string | null;
  author_id: string;
  message: string;
  agent_session_id: string | null;
  created_at: string;
  changed_files?: number;
}

export interface VcsStatus {
  branch: string;
  head: CommitSummary | null;
  added: string[];
  modified: string[];
  deleted: string[];
  clean: boolean;
  default_branch: string;
  branches: { name: string; head_commit_id: string | null; head_message: string }[];
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    credentials: "include",
    headers:
      init.body === undefined ? undefined : { "Content-Type": "application/json" },
    ...init,
  });
  if (response.status === 204) return undefined as T;
  const text = await response.text();
  const body = text ? JSON.parse(text) : null;
  if (!response.ok) {
    const detail =
      typeof body?.detail === "string"
        ? body.detail
        : Array.isArray(body?.detail)
          ? body.detail.map((item: { msg?: string }) => item.msg).join("; ")
          : `Request failed (${response.status}).`;
    const error = new Error(detail) as Error & { status?: number };
    error.status = response.status;
    throw error;
  }
  return body as T;
}

const json = (value: unknown) => JSON.stringify(value);

export const api = {
  /** Who is signed in, or null when nobody is. */
  async me(): Promise<User | null> {
    try {
      return await request<User>("/api/auth/me");
    } catch {
      return null;
    }
  },
  login: (email: string, password: string) =>
    request<User>("/api/auth/login", { method: "POST", body: json({ email, password }) }),
  signup: (email: string, name: string, password: string) =>
    request<User>("/api/auth/signup", {
      method: "POST",
      body: json({ email, name, password }),
    }),
  logout: () => request<void>("/api/auth/logout", { method: "POST" }),

  workspaces: () => request<Workspace[]>("/api/workspaces"),
  workspace: (id: string) => request<Workspace>(`/api/workspaces/${id}`),
  createWorkspace: (name: string, description = "") =>
    request<Workspace>("/api/workspaces", {
      method: "POST",
      body: json({ name, description }),
    }),
  deleteWorkspace: (id: string) =>
    request<void>(`/api/workspaces/${id}`, { method: "DELETE" }),

  members: (id: string) => request<Member[]>(`/api/workspaces/${id}/members`),
  invite: (id: string, email: string, role: Role) =>
    request<{ status: string }>(`/api/workspaces/${id}/members`, {
      method: "POST",
      body: json({ email, role }),
    }),
  presence: (id: string) => request<Presence[]>(`/api/workspaces/${id}/presence`),
  activity: (id: string, limit = 30) =>
    request<unknown[]>(`/api/workspaces/${id}/activity?limit=${limit}`),

  tree: (id: string) =>
    request<{ tree: TreeEntry[]; metadata: Record<string, FileMetadata>; role: Role }>(
      `/api/workspaces/${id}/files`,
    ),
  readFile: (id: string, path: string) =>
    request<{ path: string; content: string; live: boolean }>(
      `/api/workspaces/${id}/files/content?path=${encodeURIComponent(path)}`,
    ),
  writeFile: (id: string, path: string, content: string) =>
    request<{ path: string; saved: boolean }>(`/api/workspaces/${id}/files/content`, {
      method: "PUT",
      body: json({ path, content }),
    }),
  createEntry: (id: string, path: string, type: "file" | "folder") =>
    request<{ path: string }>(`/api/workspaces/${id}/files`, {
      method: "POST",
      body: json({ path, type }),
    }),
  renameEntry: (id: string, path: string, newPath: string) =>
    request<{ path: string }>(`/api/workspaces/${id}/files`, {
      method: "PATCH",
      body: json({ path, new_path: newPath }),
    }),
  deleteEntry: (id: string, path: string) =>
    request<{ removed: string[] }>(
      `/api/workspaces/${id}/files?path=${encodeURIComponent(path)}`,
      { method: "DELETE" },
    ),

  agentSessions: (id: string) =>
    request<AgentSessionSummary[]>(`/api/workspaces/${id}/agent/sessions`),
  createAgentSession: (id: string, title = "New session", visibility = "shared") =>
    request<AgentSessionSummary>(`/api/workspaces/${id}/agent/sessions`, {
      method: "POST",
      body: json({ title, visibility }),
    }),
  agentSession: (id: string, sessionId: string) =>
    request<{
      session: AgentSessionSummary;
      messages: AgentEvent[];
      tasks: AgentTask[];
      approvals: Approval[];
      running: boolean;
    }>(`/api/workspaces/${id}/agent/sessions/${sessionId}`),
  deleteAgentSession: (id: string, sessionId: string) =>
    request<void>(`/api/workspaces/${id}/agent/sessions/${sessionId}`, {
      method: "DELETE",
    }),
  sendAgentMessage: (id: string, sessionId: string, message: string) =>
    request<{ run_id: string; status: string }>(
      `/api/workspaces/${id}/agent/sessions/${sessionId}/messages`,
      { method: "POST", body: json({ message }) },
    ),
  cancelAgentRun: (id: string, sessionId: string) =>
    request<{ cancelled: boolean }>(
      `/api/workspaces/${id}/agent/sessions/${sessionId}/cancel`,
      { method: "POST" },
    ),
  approvals: (id: string) =>
    request<Approval[]>(`/api/workspaces/${id}/agent/approvals`),
  decide: (id: string, approvalId: string, approved: boolean, note = "") =>
    request<Approval & { delivered: boolean; detail: string | null }>(
      `/api/workspaces/${id}/agent/approvals/${approvalId}`,
      { method: "POST", body: json({ approved, note }) },
    ),
  knowledgeGraph: (id: string) =>
    request<{ nodes: unknown[]; edges: unknown[] }>(
      `/api/workspaces/${id}/agent/insight/graph`,
    ),
  agentPatches: (id: string, limit = 30) =>
    request<AgentPatch[]>(
      `/api/workspaces/${id}/agent/insight/patches?limit=${limit}`,
    ),

  vcsStatus: (id: string) => request<VcsStatus>(`/api/workspaces/${id}/vcs/status`),
  commits: (id: string, limit = 30) =>
    request<CommitSummary[]>(`/api/workspaces/${id}/vcs/commits?limit=${limit}`),
  commit: (id: string, message: string) =>
    request<CommitSummary & { changes: { path: string; change: string }[] }>(
      `/api/workspaces/${id}/vcs/commits`,
      { method: "POST", body: json({ message }) },
    ),
  commitDetail: (id: string, commitId: string) =>
    request<CommitSummary & { files: { path: string; change: string; diff: string }[] }>(
      `/api/workspaces/${id}/vcs/commits/${commitId}`,
    ),
  fileDiff: (id: string, path: string) =>
    request<{ path: string; diff: string }>(
      `/api/workspaces/${id}/vcs/diff?path=${encodeURIComponent(path)}`,
    ),
  branches: (id: string) =>
    request<{ current: string; branches: { name: string; head_message: string }[] }>(
      `/api/workspaces/${id}/vcs/branches`,
    ),
  createBranch: (id: string, name: string) =>
    request<{ name: string }>(`/api/workspaces/${id}/vcs/branches`, {
      method: "POST",
      body: json({ name }),
    }),
  checkout: (id: string, branch: string) =>
    request<{ branch: string; files: number }>(
      `/api/workspaces/${id}/vcs/branches/${encodeURIComponent(branch)}/checkout`,
      { method: "POST" },
    ),
};

/** The WebSocket URL for a workspace's presence and event channel. */
export function workspaceSocketUrl(workspaceId: string): string {
  return `${API_BASE.replace(/^http/, "ws")}/ws/workspace/${workspaceId}`;
}

/** The WebSocket URL for one file's shared document. */
export function documentSocketUrl(workspaceId: string, path: string): string {
  return `${API_BASE.replace(/^http/, "ws")}/ws/doc/${workspaceId}?path=${encodeURIComponent(path)}`;
}

/** The Server-Sent Events URL carrying one agent session's run. */
export function agentStreamUrl(workspaceId: string, sessionId: string): string {
  return `${API_BASE}/api/workspaces/${workspaceId}/agent/sessions/${sessionId}/stream`;
}
