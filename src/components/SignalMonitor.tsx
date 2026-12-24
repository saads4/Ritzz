"use client";

/**
 * The signal monitor: what RITZZ has actually done this session, as a trace.
 *
 * Every tick is one real event from the run's own stream — there is no
 * synthetic activity and no idle animation to make the panel look busy. When
 * nothing has happened the monitor says so, which is the honest reading.
 */
import { useMemo } from "react";
import type { AgentEvent } from "@/lib/ritzz";

/** The channels a run reports on, in the order they usually fire. */
const CHANNELS = [
  { id: "retrieval", label: "Retrieval", colour: "var(--accent)" },
  { id: "reasoning", label: "Reasoning", colour: "var(--accent)" },
  { id: "tools", label: "Tools", colour: "var(--accent-strong)" },
  { id: "files", label: "Files", colour: "var(--accent-amber)" },
  { id: "tests", label: "Tests", colour: "var(--accent-run)" },
  { id: "verify", label: "Verification", colour: "var(--accent-amber)" },
] as const;

type ChannelId = (typeof CHANNELS)[number]["id"];

/** Which channel an event kind belongs to, or none if it is not activity. */
function channelOf(event: AgentEvent): ChannelId | null {
  switch (event.kind) {
    case "context":
      return "retrieval";
    case "reasoning":
    case "plan":
      return "reasoning";
    case "tool":
    case "tools":
      return event.tool === "run_tests" ? "tests" : "tools";
    case "patch":
    case "generate":
      return "files";
    case "verify":
      return "verify";
    case "result":
      return event.test_command ? "tests" : "verify";
    default:
      return null;
  }
}

export default function SignalMonitor({
  events,
  running,
}: {
  events: AgentEvent[];
  running: boolean;
}) {
  const { trace, counts, faults } = useMemo(() => {
    const trace: { channel: ChannelId; ok: boolean; label: string }[] = [];
    const counts = new Map<ChannelId, number>();
    let faults = 0;
    for (const event of events) {
      if (event.kind === "error" || event.ok === false) faults += 1;
      const channel = channelOf(event);
      if (!channel) continue;
      counts.set(channel, (counts.get(channel) ?? 0) + 1);
      trace.push({
        channel,
        ok: event.ok !== false && event.kind !== "error",
        label: `${channel}: ${(event.message ?? "").slice(0, 60)}`,
      });
    }
    return { trace: trace.slice(-48), counts, faults };
  }, [events]);

  return (
    <section className="border-b border-(--border-hairline) px-2.5 py-2">
      <div className="mb-1.5 flex items-baseline justify-between">
        <span className="lab-label">Signal</span>
        <span className="lab-mono text-[10.5px] text-(--text-tertiary)">
          {trace.length} events
          {faults > 0 && (
            <span className="text-(--accent-stop)"> · {faults} fault{faults > 1 ? "s" : ""}</span>
          )}
        </span>
      </div>

      {/* The trace: one tick per event, oldest left. */}
      <div
        className={`relative flex h-7 items-end gap-[2px] overflow-hidden rounded-sm border border-(--border-hairline) bg-(--surface-void) px-1 py-1 ${
          running ? "ritzz-sweep" : ""
        }`}
      >
        {trace.length === 0 ? (
          <span className="self-center px-1 text-[10.5px] text-(--text-tertiary)">
            No activity recorded in this session.
          </span>
        ) : (
          trace.map((tick, index) => {
            const channel = CHANNELS.find((item) => item.id === tick.channel);
            // Position in the channel order gives the bar its height, so the
            // trace reads as a sequence of stages rather than noise.
            const rank = CHANNELS.findIndex((item) => item.id === tick.channel);
            return (
              <span
                key={index}
                title={tick.label}
                className="w-[3px] shrink-0 rounded-[1px]"
                style={{
                  height: `${32 + rank * 11}%`,
                  background: tick.ok ? channel?.colour : "var(--accent-stop)",
                  opacity: tick.ok ? 0.55 + (index / Math.max(trace.length, 1)) * 0.45 : 0.9,
                }}
              />
            );
          })
        )}
      </div>

      {/* Per-channel totals, so the trace can be read without hovering. */}
      <ul className="mt-1.5 grid grid-cols-3 gap-x-2 gap-y-0.5">
        {CHANNELS.map((channel) => {
          const count = counts.get(channel.id) ?? 0;
          return (
            <li
              key={channel.id}
              className="flex items-center gap-1 text-[10.5px]"
              style={{ opacity: count ? 1 : 0.35 }}
            >
              <span
                className="h-1 w-1 shrink-0 rounded-full"
                style={{ background: channel.colour }}
              />
              <span className="truncate text-(--text-secondary)">{channel.label}</span>
              <span className="lab-mono ml-auto text-(--text-tertiary)">{count}</span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
