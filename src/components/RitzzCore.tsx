"use client";

/**
 * The RITZZ core: one emblem that serves as logo, avatar, status light and
 * loading indicator.
 *
 * It is a reactor read as an engineering drawing — concentric rings, a
 * triangular aperture and six alignment ticks — drawn as plain geometry so it
 * stays crisp at 14px in a toolbar and at 96px on the sign-in screen. The only
 * thing that changes between states is which ring moves and what colour the
 * aperture is, and every state here corresponds to something the backend
 * actually reported: nothing animates unless a run said it is happening.
 */

export type CoreState =
  | "idle"
  | "thinking"
  | "executing"
  | "verifying"
  | "completed"
  | "error";

/** What each state means, and how it reads. Shared with the status pill. */
export const CORE_STATES: Record<
  CoreState,
  { label: string; colour: string; description: string }
> = {
  idle: { label: "Idle", colour: "var(--accent)", description: "Ready" },
  thinking: {
    label: "Thinking",
    colour: "var(--accent)",
    description: "Reading the project and reasoning",
  },
  executing: {
    label: "Executing",
    colour: "var(--accent-strong)",
    description: "Running tools against the workspace",
  },
  verifying: {
    label: "Verifying",
    colour: "var(--accent-amber)",
    description: "Checking the result",
  },
  completed: {
    label: "Completed",
    colour: "var(--accent-run)",
    description: "Finished",
  },
  error: {
    label: "Error",
    colour: "var(--accent-stop)",
    description: "Stopped on a fault",
  },
};

interface RitzzCoreProps {
  size?: number;
  state?: CoreState;
  /** Draw the outer ticks. Off below ~20px, where they turn to mush. */
  detailed?: boolean;
  className?: string;
}

export default function RitzzCore({
  size = 20,
  state = "idle",
  detailed,
  className = "",
}: RitzzCoreProps) {
  const colour = CORE_STATES[state].colour;
  const showTicks = detailed ?? size >= 20;
  const active = state === "thinking" || state === "executing" || state === "verifying";

  return (
    <span
      className={`relative inline-flex shrink-0 items-center justify-center ${className}`}
      style={{ width: size, height: size }}
      title={`RITZZ — ${CORE_STATES[state].label}`}
    >
      <svg
        viewBox="0 0 48 48"
        width={size}
        height={size}
        fill="none"
        aria-hidden="true"
        className={state === "executing" ? "ritzz-spin-fast" : active ? "ritzz-spin-slow" : ""}
        style={{ transition: "color 240ms ease", color: colour }}
      >
        {/* Outer housing. */}
        <circle cx="24" cy="24" r="22" stroke="currentColor" strokeOpacity="0.28" strokeWidth="1" />
        {showTicks &&
          [0, 60, 120, 180, 240, 300].map((angle) => (
            <line
              key={angle}
              x1="24"
              y1="2.5"
              x2="24"
              y2="6.5"
              stroke="currentColor"
              strokeOpacity="0.45"
              strokeWidth="1.4"
              transform={`rotate(${angle} 24 24)`}
            />
          ))}
        {/* Inner race, broken into arcs so rotation is legible. */}
        <circle
          cx="24"
          cy="24"
          r="16"
          stroke="currentColor"
          strokeOpacity="0.55"
          strokeWidth="1.2"
          strokeDasharray="18 9"
        />
        <circle cx="24" cy="24" r="10.5" stroke="currentColor" strokeOpacity="0.8" strokeWidth="1" />
      </svg>

      {/* The aperture sits still while the housing turns. */}
      <svg
        viewBox="0 0 48 48"
        width={size}
        height={size}
        fill="none"
        aria-hidden="true"
        className="absolute inset-0"
        style={{ transition: "color 240ms ease", color: colour }}
      >
        <path
          d="M24 15.5 L31.5 29 L16.5 29 Z"
          stroke="currentColor"
          strokeWidth="1.6"
          strokeLinejoin="round"
          fill="currentColor"
          fillOpacity={state === "idle" ? 0.16 : 0.3}
          className={state === "thinking" ? "ritzz-breathe" : ""}
        />
      </svg>

      {/* A single soft bloom, only while something is actually happening. */}
      {active && (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 rounded-full"
          style={{ boxShadow: `0 0 ${size / 2}px ${colour}`, opacity: 0.28 }}
        />
      )}
    </span>
  );
}

/** The core plus its state in words, for panel headers. */
export function CoreStatus({
  state,
  detail,
  size = 18,
}: {
  state: CoreState;
  detail?: string;
  size?: number;
}) {
  const meta = CORE_STATES[state];
  return (
    <span className="flex min-w-0 items-center gap-2">
      <RitzzCore size={size} state={state} />
      <span className="flex min-w-0 flex-col leading-tight">
        <span className="text-[12px] font-semibold tracking-[0.14em] text-(--text-primary)">
          RITZZ
        </span>
        <span className="truncate text-[10.5px] tracking-wide" style={{ color: meta.colour }}>
          {(detail || meta.description).toUpperCase()}
        </span>
      </span>
    </span>
  );
}
