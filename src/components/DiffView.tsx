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
        className={`text-[12px] text-(--text-tertiary) cursor-pointer select-none ${
          truncated ? "" : "hidden"
        }`}
      >
        {lines.length} diff lines — click to {truncated ? "expand" : "collapse"}
      </summary>
      <pre className="lab-mono mt-1 overflow-x-auto rounded-sm border border-(--border-hairline) bg-(--surface-void) p-2 text-[12px] leading-[1.5]">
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
    return "text-(--text-tertiary)";
  }
  if (line.startsWith("@@")) return "text-(--accent) bg-(--accent-tint)";
  if (line.startsWith("+")) return "bg-(--accent-mint-tint) text-(--accent-run)";
  if (line.startsWith("-")) return "bg-(--accent-stop-tint) text-(--accent-stop)";
  return "text-neutral-400";
}
