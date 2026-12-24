"use client";

/** Renders a unified diff the way a reviewer reads one: by line, in colour. */
interface DiffViewProps {
  diff: string;
  /** Collapse long diffs to this many lines until the reader expands them. */
  maxLines?: number;
}

export default function DiffView({ diff, maxLines = 24 }: DiffViewProps) {
  const lines = diff.replace(/\n$/, "").split("\n");
  const truncated = lines.length > maxLines;

  return (
    <details open={!truncated} className="group">
      <summary
        className={`text-[11px] text-(--text-tertiary) cursor-pointer select-none ${
          truncated ? "" : "hidden"
        }`}
      >
        {lines.length} diff lines — click to {truncated ? "expand" : "collapse"}
      </summary>
      <pre className="mt-1 overflow-x-auto rounded-md bg-black/40 p-2 font-mono text-[11px] leading-[1.5]">
        {lines.map((line, index) => (
          <div key={index} className={lineClass(line)}>
            {line || " "}
          </div>
        ))}
      </pre>
    </details>
  );
}

function lineClass(line: string): string {
  if (line.startsWith("+++") || line.startsWith("---")) {
    return "text-neutral-500";
  }
  if (line.startsWith("@@")) return "text-sky-400";
  if (line.startsWith("+")) return "bg-emerald-500/15 text-emerald-300";
  if (line.startsWith("-")) return "bg-rose-500/15 text-rose-300";
  return "text-neutral-400";
}
