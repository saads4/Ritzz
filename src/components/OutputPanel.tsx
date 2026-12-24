"use client";

export interface RunResult {
  stdout: string;
  stderr: string;
  exitCode: number;
  compileStderr?: string;
  error?: string;
  status?: string;
  time?: string | null;
  memory?: number | null;
}

interface OutputPanelProps {
  running: boolean;
  result: RunResult | null;
  stdin: string;
  onStdinChange: (value: string) => void;
}

export default function OutputPanel({ running, result, stdin, onStdinChange }: OutputPanelProps) {
  const status = running
    ? { color: "bg-amber-400", label: "Running" }
    : result?.error || (result && result.exitCode !== 0)
      ? { color: "bg-(--accent-stop)", label: `Exit ${result?.exitCode ?? "—"}` }
      : result
        ? { color: "bg-(--accent-run)", label: "Succeeded" }
        : { color: "bg-(--text-tertiary)", label: "Idle" };

  return (
    <div className="h-full flex flex-col bg-(--surface-panel) text-(--text-primary) font-(family-name:--font-mono) text-[13.5px]">
      <div className="flex items-center gap-2 px-3 h-8 border-b border-(--border-hairline) text-(--text-tertiary) uppercase tracking-[0.08em] text-[11px] shrink-0 font-(family-name:--font-ui)">
        <span className={`w-2 h-2 rounded-full ${status.color}`} />
        <span>Console</span>
        <span className="ml-auto normal-case tracking-normal text-(--text-tertiary)">{status.label}</span>
      </div>
      {result && !result.error && (
        <div className="flex gap-3 px-3 py-2 border-b border-(--border-hairline) text-[12px] text-(--text-tertiary)">
          <span>{result.status ?? status.label}</span>
          {result.time && <span>{result.time}s</span>}
          {result.memory != null && <span>{result.memory} KB</span>}
        </div>
      )}
      <div className="border-b border-white/10 p-2 shrink-0">
        <label className="block text-[11px] uppercase tracking-[0.08em] text-(--text-tertiary) mb-1">Stdin</label>
        <textarea
          value={stdin}
          onChange={(event) => onStdinChange(event.target.value)}
          placeholder="Input passed to the next run"
          rows={2}
          className="w-full resize-y rounded border border-(--border-hairline) bg-(--surface-void) px-2 py-1.5 text-(--text-primary) outline-none placeholder:text-(--text-tertiary) focus:border-(--accent)"
        />
      </div>
      <div className="flex-1 overflow-auto p-3 whitespace-pre-wrap leading-relaxed">
        {running && <div className="text-(--accent)">Running…</div>}

        {!running && !result && (
          <div className="text-(--text-tertiary) font-(family-name:--font-ui)">Run a file to see output here.</div>
        )}

        {!running && result?.error && <div className="text-red-400">{result.error}</div>}

        {!running && result && !result.error && (
          <>
            {result.compileStderr && (
              <div className="text-yellow-400 mb-2">{result.compileStderr}</div>
            )}
            {result.stdout && <div className="text-(--text-primary)">{result.stdout}</div>}
            {result.stderr && <div className="text-red-400">{result.stderr}</div>}
            {!result.stdout && !result.stderr && !result.compileStderr && (
              <div className="text-(--text-tertiary) font-(family-name:--font-ui)">(no output)</div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
