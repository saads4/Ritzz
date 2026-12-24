/**
 * A Yjs provider for RITZZ Core's document socket.
 *
 * The backend speaks base64 CRDT updates inside JSON frames rather than the
 * y-websocket binary protocol (see docs/api.md), so this is the small client
 * half of that handshake: send our state vector on connect, apply whatever the
 * server says we are missing, and forward every local update.
 *
 * Both sides are CRDTs, so the order updates arrive in does not matter and a
 * reconnection cannot lose work that was already acknowledged.
 */
import * as Y from "yjs";
import { documentSocketUrl } from "@/lib/ritzz";

type Status = "connecting" | "connected" | "readonly" | "closed" | "error";

export interface RemoteChange {
  actor?: { id: string; name: string; avatar_color?: string };
  reason?: string;
}

interface ProviderOptions {
  workspaceId: string;
  path: string;
  doc: Y.Doc;
  onStatus?: (status: Status, detail?: string) => void;
  onSynced?: () => void;
  onRemoteChange?: (change: RemoteChange) => void;
}

const toBase64 = (bytes: Uint8Array): string => {
  let binary = "";
  bytes.forEach((byte) => {
    binary += String.fromCharCode(byte);
  });
  return btoa(binary);
};

const fromBase64 = (value: string): Uint8Array => {
  const binary = atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return bytes;
};

/** Keeps one Y.Doc in step with the server's copy of one file. */
export class DocumentProvider {
  readonly doc: Y.Doc;
  readonly text: Y.Text;
  canEdit = false;
  synced = false;

  private socket: WebSocket | null = null;
  private closed = false;
  private retry = 0;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private readonly options: ProviderOptions;
  private readonly onDocUpdate: (update: Uint8Array, origin: unknown) => void;

  constructor(options: ProviderOptions) {
    this.options = options;
    this.doc = options.doc;
    this.text = this.doc.getText("content");
    this.onDocUpdate = (update, origin) => {
      // Updates that came from the server must not be echoed straight back.
      if (origin === this) return;
      this.send({ type: "update", update: toBase64(update) });
    };
    this.doc.on("update", this.onDocUpdate);
    this.connect();
  }

  private connect(): void {
    if (this.closed) return;
    this.options.onStatus?.("connecting");
    const socket = new WebSocket(
      documentSocketUrl(this.options.workspaceId, this.options.path),
    );
    this.socket = socket;

    socket.onopen = () => {
      this.retry = 0;
      // Tell the server what we already have so it only sends the difference.
      this.send({ type: "state", state: toBase64(Y.encodeStateVector(this.doc)) });
    };

    socket.onmessage = (event) => {
      let frame: Record<string, unknown>;
      try {
        frame = JSON.parse(event.data as string);
      } catch {
        return;
      }
      if (frame.type === "sync" || frame.type === "update") {
        if (typeof frame.update === "string") {
          Y.applyUpdate(this.doc, fromBase64(frame.update), this);
        }
        if (frame.type === "sync") {
          this.canEdit = Boolean(frame.can_edit);
          this.synced = true;
          this.options.onStatus?.(this.canEdit ? "connected" : "readonly");
          this.options.onSynced?.();
        } else {
          this.options.onRemoteChange?.({
            actor: frame.actor as RemoteChange["actor"],
            reason: frame.reason as string | undefined,
          });
        }
      } else if (frame.type === "rejected") {
        this.canEdit = false;
        this.options.onStatus?.("readonly", String(frame.reason ?? ""));
      }
    };

    socket.onclose = (event) => {
      this.socket = null;
      if (this.closed) return;
      if (event.code === 4403 || event.code === 4401) {
        this.options.onStatus?.("error", event.reason || "You cannot open this file.");
        return;
      }
      this.options.onStatus?.("connecting");
      this.scheduleRetry();
    };

    socket.onerror = () => {
      this.options.onStatus?.("connecting");
    };
  }

  private scheduleRetry(): void {
    this.retry = Math.min(this.retry + 1, 6);
    const delay = Math.min(500 * 2 ** (this.retry - 1), 10000);
    this.retryTimer = setTimeout(() => this.connect(), delay);
  }

  private send(frame: Record<string, unknown>): void {
    if (this.socket?.readyState === WebSocket.OPEN) {
      this.socket.send(JSON.stringify(frame));
    }
  }

  /** Ask the server to write this document to the working tree now. */
  save(): void {
    this.send({ type: "save" });
  }

  /** Stop syncing and release the socket. */
  destroy(): void {
    this.closed = true;
    if (this.retryTimer) clearTimeout(this.retryTimer);
    this.doc.off("update", this.onDocUpdate);
    this.socket?.close();
    this.socket = null;
    this.options.onStatus?.("closed");
  }
}
