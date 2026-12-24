"use client";

/**
 * Monaco bound to a shared CRDT document.
 *
 * The text itself is a Y.Text synced by `DocumentProvider`; y-monaco keeps the
 * editor model and that text in step, so two people typing in the same line
 * both keep their work. Remote carets are drawn from the workspace presence
 * socket rather than Yjs awareness, because the server already tracks where
 * every member is and that same data drives the file tree and the header.
 */
import { useEffect, useRef, useState } from "react";
import MonacoEditor, { type OnMount } from "@monaco-editor/react";
import type { editor } from "monaco-editor";
import * as Y from "yjs";
import { DocumentProvider } from "@/lib/collab";
import { getLangConfig } from "@/lib/languageMap";
import type { Presence } from "@/lib/ritzz";

export interface CursorPosition {
  line: number;
  col: number;
}

interface CollabEditorProps {
  workspaceId: string;
  path: string;
  /** Collaborators whose carets should appear in this file. */
  peers: Presence[];
  onCursorChange?: (position: CursorPosition) => void;
  onSelectionChange?: (selection: Record<string, number>) => void;
  onStatusChange?: (status: string, detail?: string) => void;
  onRemoteChange?: (actorName: string, reason?: string) => void;
  /** Scroll to this line when it changes, for graph and search navigation. */
  revealLine?: number | null;
}

const MONACO_LANGUAGES: Record<string, string> = {
  javascript: "javascript",
  typescript: "typescript",
  python: "python",
  cpp: "cpp",
  c: "c",
  java: "java",
  html: "html",
  css: "css",
};

function languageFor(path: string): string {
  const configured = getLangConfig(path);
  if (configured) return MONACO_LANGUAGES[configured.cmLanguage] ?? "plaintext";
  const extension = path.split(".").pop()?.toLowerCase() ?? "";
  if (extension === "jsx") return "javascript";
  if (extension === "tsx") return "typescript";
  if (extension === "md") return "markdown";
  if (extension === "json") return "json";
  if (extension === "yml" || extension === "yaml") return "yaml";
  return "plaintext";
}

export default function CollabEditor({
  workspaceId,
  path,
  peers,
  onCursorChange,
  onSelectionChange,
  onStatusChange,
  onRemoteChange,
  revealLine,
}: CollabEditorProps) {
  const editorRef = useRef<editor.IStandaloneCodeEditor | null>(null);
  const monacoRef = useRef<typeof import("monaco-editor") | null>(null);
  const providerRef = useRef<DocumentProvider | null>(null);
  // y-monaco pulls in monaco-editor itself, which cannot be loaded on the
  // server, so the binding is imported when the browser needs it.
  const bindingRef = useRef<{ destroy: () => void } | null>(null);
  const decorationsRef = useRef<editor.IEditorDecorationsCollection | null>(null);
  const [ready, setReady] = useState(false);

  const handleMount: OnMount = (instance, monaco) => {
    editorRef.current = instance;
    monacoRef.current = monaco;
    // Keep the editor on the same graphite as the surrounding chrome: Monaco's
    // stock dark theme is a different grey and reads as a pasted-in window.
    monaco.editor.defineTheme("ritzz-lab", {
      base: "vs-dark",
      inherit: true,
      rules: [
        { token: "comment", foreground: "5c7080", fontStyle: "italic" },
        { token: "keyword", foreground: "22d3ee" },
        { token: "string", foreground: "3ddc97" },
        { token: "number", foreground: "f0a92b" },
        { token: "type", foreground: "67e8f9" },
        { token: "function", foreground: "9bd7ff" },
      ],
      colors: {
        "editor.background": "#0a0d11",
        "editor.foreground": "#e4ecf2",
        "editorLineNumber.foreground": "#39505f",
        "editorLineNumber.activeForeground": "#22d3ee",
        "editorCursor.foreground": "#22d3ee",
        "editor.selectionBackground": "#22d3ee33",
        "editor.lineHighlightBackground": "#111a21",
        "editorIndentGuide.background1": "#16222b",
        "editorIndentGuide.activeBackground1": "#24414f",
        "editorWidget.background": "#11161c",
        "editorWidget.border": "#1d2a33",
        "editorGutter.background": "#0a0d11",
        "scrollbarSlider.background": "#1d2a3399",
        "scrollbarSlider.hoverBackground": "#22d3ee44",
      },
    });
    monaco.editor.setTheme("ritzz-lab");
    setReady(true);
    const position = instance.getPosition();
    onCursorChange?.({
      line: position?.lineNumber ?? 1,
      col: position?.column ?? 1,
    });
    instance.onDidChangeCursorPosition((event) => {
      onCursorChange?.({ line: event.position.lineNumber, col: event.position.column });
    });
    instance.onDidChangeCursorSelection((event) => {
      onSelectionChange?.({
        startLine: event.selection.startLineNumber,
        startColumn: event.selection.startColumn,
        endLine: event.selection.endLineNumber,
        endColumn: event.selection.endColumn,
      });
    });
    instance.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => {
      providerRef.current?.save();
    });
  };

  // One provider and binding per open file; both are torn down on every change
  // so a closed tab stops holding a socket.
  useEffect(() => {
    const instance = editorRef.current;
    const model = instance?.getModel();
    if (!ready || !instance || !model) return;

    const doc = new Y.Doc();
    const provider = new DocumentProvider({
      workspaceId,
      path,
      doc,
      onStatus: (status, detail) => {
        onStatusChange?.(status, detail);
        instance.updateOptions({ readOnly: status === "readonly" });
      },
      onSynced: () => {
        void import("y-monaco").then(({ MonacoBinding }) => {
          if (providerRef.current !== provider) return;
          bindingRef.current?.destroy();
          bindingRef.current = new MonacoBinding(
            provider.text,
            model,
            new Set([instance]),
            null,
          );
        });
      },
      onRemoteChange: (change) => {
        onRemoteChange?.(change.actor?.name ?? "Someone", change.reason);
      },
    });
    providerRef.current = provider;

    return () => {
      bindingRef.current?.destroy();
      bindingRef.current = null;
      provider.destroy();
      providerRef.current = null;
      doc.destroy();
    };
    // onStatusChange / onRemoteChange are refs in practice; re-binding on every
    // render would drop the socket mid-keystroke.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready, workspaceId, path]);

  // Remote carets and selections, redrawn whenever presence changes.
  useEffect(() => {
    const instance = editorRef.current;
    const monaco = monacoRef.current;
    if (!instance || !monaco) return;
    if (!decorationsRef.current) {
      decorationsRef.current = instance.createDecorationsCollection();
    }
    const here = peers.filter((peer) => peer.path === path && peer.cursor);
    const decorations: editor.IModelDeltaDecoration[] = [];
    here.forEach((peer, index) => {
      const colour = peer.user.avatar_color || "#0a84ff";
      const className = `peer-caret-${index % 8}`;
      ensureCaretStyle(className, colour, peer.user.name);
      const line = peer.cursor?.line ?? 1;
      const column = peer.cursor?.column ?? 1;
      decorations.push({
        range: new monaco.Range(line, column, line, column),
        options: {
          className: `${className}-caret`,
          beforeContentClassName: `${className}-label`,
          stickiness: 1,
        },
      });
      const selection = peer.selection;
      if (
        selection &&
        (selection.startLine !== selection.endLine ||
          selection.startColumn !== selection.endColumn)
      ) {
        decorations.push({
          range: new monaco.Range(
            selection.startLine,
            selection.startColumn,
            selection.endLine,
            selection.endColumn,
          ),
          options: { className: `${className}-selection` },
        });
      }
    });
    decorationsRef.current.set(decorations);
  }, [peers, path, ready]);

  // Jumping to an entity from the graph or a search hit.
  useEffect(() => {
    const instance = editorRef.current;
    if (!ready || !instance || !revealLine) return;
    instance.revealLineInCenter(revealLine);
    instance.setPosition({ lineNumber: revealLine, column: 1 });
    instance.focus();
  }, [revealLine, ready, path]);

  return (
    <div className="h-full bg-(--surface-editor)">
      <MonacoEditor
        key={path}
        theme="ritzz-lab"
        language={languageFor(path)}
        onMount={handleMount}
        height="100%"
        options={{
          automaticLayout: true,
          fontSize: 14,
          fontFamily: "var(--font-mono)",
          minimap: { enabled: false },
          padding: { top: 8 },
          tabSize: 2,
          wordWrap: "on",
          scrollBeyondLastLine: false,
        }}
      />
    </div>
  );
}

const injected = new Set<string>();

/** Add one collaborator's caret colours to the page once. */
function ensureCaretStyle(className: string, colour: string, name: string): void {
  const key = `${className}:${colour}:${name}`;
  if (injected.has(key)) return;
  injected.add(key);
  const existing = document.getElementById(`style-${className}`);
  existing?.remove();
  const style = document.createElement("style");
  style.id = `style-${className}`;
  style.textContent = `
    .${className}-caret { border-left: 2px solid ${colour}; margin-left: -1px; }
    .${className}-selection { background: ${colour}33; }
    .${className}-label::before {
      content: "${name.replace(/"/g, "")}";
      position: absolute;
      transform: translateY(-100%);
      background: ${colour};
      color: #fff;
      font-size: 11px;
      line-height: 1.4;
      padding: 0 4px;
      border-radius: 3px 3px 3px 0;
      white-space: nowrap;
      pointer-events: none;
      z-index: 10;
    }
  `;
  document.head.appendChild(style);
}
