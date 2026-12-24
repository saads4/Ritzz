"use client";

/**
 * The one workspace socket: who is here, where they are, and what changed.
 *
 * Presence, tree changes, saves, activity and agent notices all arrive on this
 * connection, so a page subscribes once and routes by message type. It
 * reconnects with a backoff, because losing presence should never require a
 * refresh.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { type Presence, type Role, workspaceSocketUrl } from "@/lib/ritzz";

export interface WorkspaceMessage {
  type: string;
  payload: Record<string, unknown>;
}

interface Options {
  workspaceId: string | null;
  onMessage?: (message: WorkspaceMessage) => void;
}

export interface WorkspaceSocket {
  members: Presence[];
  you: Presence | null;
  role: Role | null;
  connected: boolean;
  /** Tell everyone else which file this member is in, and where the caret is. */
  updatePresence: (payload: {
    path?: string;
    cursor?: { line: number; column: number } | null;
    selection?: Record<string, number> | null;
  }) => void;
}

export function useWorkspaceSocket({ workspaceId, onMessage }: Options): WorkspaceSocket {
  const [members, setMembers] = useState<Presence[]>([]);
  const [you, setYou] = useState<Presence | null>(null);
  const [role, setRole] = useState<Role | null>(null);
  const [connected, setConnected] = useState(false);

  const socketRef = useRef<WebSocket | null>(null);
  const handlerRef = useRef(onMessage);

  // Kept in a ref so a new handler never tears the socket down mid-session.
  useEffect(() => {
    handlerRef.current = onMessage;
  }, [onMessage]);

  useEffect(() => {
    if (!workspaceId) return;
    let closed = false;
    let retry = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const connect = () => {
      if (closed) return;
      const socket = new WebSocket(workspaceSocketUrl(workspaceId));
      socketRef.current = socket;

      socket.onopen = () => {
        retry = 0;
        setConnected(true);
      };

      socket.onmessage = (event) => {
        let message: WorkspaceMessage;
        try {
          message = JSON.parse(event.data as string);
        } catch {
          return;
        }
        const payload = message.payload ?? {};
        switch (message.type) {
          case "presence.state":
            setYou((payload.you as Presence) ?? null);
            setMembers((payload.members as Presence[]) ?? []);
            setRole((payload.role as Role) ?? null);
            break;
          case "presence.join":
            setMembers((prev) => [
              ...prev.filter((item) => item.connection_id !== payload.connection_id),
              payload as unknown as Presence,
            ]);
            break;
          case "presence.update":
            setMembers((prev) =>
              prev.some((item) => item.connection_id === payload.connection_id)
                ? prev.map((item) =>
                    item.connection_id === payload.connection_id
                      ? (payload as unknown as Presence)
                      : item,
                  )
                : [...prev, payload as unknown as Presence],
            );
            break;
          case "presence.leave":
            setMembers((prev) =>
              prev.filter((item) => item.connection_id !== payload.connection_id),
            );
            break;
          default:
            break;
        }
        handlerRef.current?.(message);
      };

      socket.onclose = () => {
        // A socket this effect already replaced must not clear the live one:
        // React runs effects twice in development, so the first connection's
        // close event arrives after the second is already in the ref.
        if (socketRef.current !== socket) return;
        setConnected(false);
        socketRef.current = null;
        if (closed) return;
        retry = Math.min(retry + 1, 6);
        timer = setTimeout(connect, Math.min(500 * 2 ** (retry - 1), 10000));
      };
    };

    connect();
    return () => {
      closed = true;
      if (timer) clearTimeout(timer);
      const open = socketRef.current;
      socketRef.current = null;
      open?.close();
    };
  }, [workspaceId]);

  const updatePresence = useCallback<WorkspaceSocket["updatePresence"]>((payload) => {
    const socket = socketRef.current;
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: "presence.update", payload }));
    }
  }, []);

  return { members, you, role, connected, updatePresence };
}
