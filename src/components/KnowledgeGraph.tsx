"use client";

/**
 * The project knowledge graph, drawn as an engineering schematic.
 *
 * Nodes and edges are the harness's own AST graph for this workspace — files,
 * classes, functions, methods and the relationships between them. Layout is a
 * deterministic radial placement per file rather than a physics simulation: a
 * schematic should look the same every time it is opened, and it costs no
 * animation frames. Selecting a node opens that file in the editor at the
 * entity's line.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/ritzz";
import { IconRefresh, IconSearch } from "@/components/icons";

interface GraphNode {
  id: string;
  node_type: string;
  name: string;
  file_path: string;
  start_line: number;
  end_line: number;
  highlighted?: boolean;
  source?: string;
}

interface GraphEdge {
  source: string;
  target: string;
  relation: string;
}

/** Each entity kind gets a colour and a radius; files anchor, symbols orbit. */
const KIND = {
  file: { colour: "var(--accent)", radius: 7 },
  class: { colour: "var(--accent-amber)", radius: 5.5 },
  function: { colour: "var(--accent-strong)", radius: 4.5 },
  method: { colour: "var(--accent-run)", radius: 4 },
  symbol: { colour: "var(--text-tertiary)", radius: 3.5 },
} as const;

const kindOf = (type: string) => KIND[type as keyof typeof KIND] ?? KIND.symbol;

interface Placed extends GraphNode {
  x: number;
  y: number;
}

/**
 * Lay the graph out as one cluster per file: the file at the centre of its
 * own ring, its symbols around it, clusters spread over a golden-angle spiral
 * so they do not collide as the project grows.
 */
function layout(nodes: GraphNode[]): Placed[] {
  const byFile = new Map<string, GraphNode[]>();
  for (const node of nodes) {
    const key = node.file_path || node.id;
    const list = byFile.get(key);
    if (list) list.push(node);
    else byFile.set(key, [node]);
  }

  const placed: Placed[] = [];
  const files = [...byFile.keys()].sort();
  const golden = Math.PI * (3 - Math.sqrt(5));

  files.forEach((file, index) => {
    // Spiral the clusters outward from the middle of the canvas.
    const spread = files.length === 1 ? 0 : 120 + Math.sqrt(index) * 125;
    const angle = index * golden;
    const cx = 500 + Math.cos(angle) * spread;
    const cy = 360 + Math.sin(angle) * spread * 0.72;

    const members = byFile.get(file) ?? [];
    const anchors = members.filter((node) => node.node_type === "file");
    const orbit = members.filter((node) => node.node_type !== "file");

    anchors.forEach((node) => placed.push({ ...node, x: cx, y: cy }));
    const ringRadius = Math.min(78, 26 + orbit.length * 5);
    orbit.forEach((node, position) => {
      const step = (position / Math.max(orbit.length, 1)) * Math.PI * 2;
      placed.push({
        ...node,
        x: cx + Math.cos(step) * ringRadius,
        y: cy + Math.sin(step) * ringRadius,
      });
    });
  });

  return placed;
}

export default function KnowledgeGraph({
  workspaceId,
  highlightedFiles,
  onOpenFile,
}: {
  workspaceId: string;
  /** Files RITZZ has proposed changing, drawn as impacted. */
  highlightedFiles?: string[];
  onOpenFile: (path: string, line?: number) => void;
}) {
  const [nodes, setNodes] = useState<GraphNode[]>([]);
  const [edges, setEdges] = useState<GraphEdge[]>([]);
  const [loading, setLoading] = useState(true);
  const [problem, setProblem] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [kinds, setKinds] = useState<Set<string>>(new Set());
  const [selected, setSelected] = useState<GraphNode | null>(null);

  const [view, setView] = useState({ zoom: 1, x: 0, y: 0 });
  const [dragging, setDragging] = useState(false);
  const dragFrom = useRef<{ x: number; y: number; vx: number; vy: number } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setProblem(null);
    try {
      const result = (await api.knowledgeGraph(workspaceId)) as unknown as {
        nodes: GraphNode[];
        edges: GraphEdge[];
      };
      setNodes(result.nodes ?? []);
      setEdges(result.edges ?? []);
    } catch (error) {
      setProblem(
        error instanceof Error ? error.message : "The knowledge graph is unavailable.",
      );
    } finally {
      setLoading(false);
    }
  }, [workspaceId]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch-on-mount; no data library in this project
    void load();
  }, [load]);

  const impacted = useMemo(
    () => new Set((highlightedFiles ?? []).map((path) => path.replace(/\\/g, "/"))),
    [highlightedFiles],
  );

  const availableKinds = useMemo(
    () => [...new Set(nodes.map((node) => node.node_type))].sort(),
    [nodes],
  );

  const visible = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    return nodes.filter((node) => {
      if (kinds.size > 0 && !kinds.has(node.node_type)) return false;
      if (!needle) return true;
      return (
        node.name.toLowerCase().includes(needle) ||
        node.file_path.toLowerCase().includes(needle)
      );
    });
  }, [nodes, filter, kinds]);

  const placed = useMemo(() => layout(visible), [visible]);
  const positions = useMemo(
    () => new Map(placed.map((node) => [node.id, node])),
    [placed],
  );

  const drawnEdges = useMemo(
    () =>
      edges.filter(
        (edge) => positions.has(edge.source) && positions.has(edge.target),
      ),
    [edges, positions],
  );

  const toggleKind = (kind: string) =>
    setKinds((current) => {
      const next = new Set(current);
      if (next.has(kind)) next.delete(kind);
      else next.add(kind);
      return next;
    });

  // ---- pan and zoom ------------------------------------------------------

  const onWheel = (event: React.WheelEvent) => {
    event.preventDefault();
    setView((current) => ({
      ...current,
      zoom: Math.min(3.5, Math.max(0.3, current.zoom * (event.deltaY < 0 ? 1.12 : 0.89))),
    }));
  };

  const onPointerDown = (event: React.PointerEvent) => {
    dragFrom.current = { x: event.clientX, y: event.clientY, vx: view.x, vy: view.y };
    setDragging(true);
    (event.target as Element).setPointerCapture?.(event.pointerId);
  };

  const onPointerMove = (event: React.PointerEvent) => {
    const from = dragFrom.current;
    if (!from) return;
    setView((current) => ({
      ...current,
      x: from.vx + (event.clientX - from.x) / current.zoom,
      y: from.vy + (event.clientY - from.y) / current.zoom,
    }));
  };

  const endDrag = () => {
    dragFrom.current = null;
    setDragging(false);
  };

  return (
    <div className="flex h-full min-h-0 flex-col bg-(--surface-panel)">
      <header className="flex shrink-0 items-center gap-1.5 border-b border-(--border-hairline) px-2 py-1.5">
        <span className="lab-mono text-[10.5px] text-(--text-tertiary)">
          {visible.length}/{nodes.length} nodes · {drawnEdges.length} links
        </span>
        <button
          onClick={() => void load()}
          title="Rebuild the graph from the current files"
          aria-label="Rebuild the graph"
          className="ml-auto rounded p-1 text-(--text-secondary) hover:bg-white/[.06] hover:text-(--accent)"
        >
          <IconRefresh className="h-3.5 w-3.5" />
        </button>
        <button
          onClick={() => setView({ zoom: 1, x: 0, y: 0 })}
          className="rounded border border-(--border-hairline) px-1.5 py-0.5 text-[10.5px] text-(--text-secondary) hover:text-(--accent)"
        >
          Reset view
        </button>
      </header>

      <div className="flex shrink-0 items-center gap-1 border-b border-(--border-hairline) px-2 py-1.5">
        <span className="flex min-w-0 flex-1 items-center gap-1 rounded border border-(--border-hairline) bg-(--surface-void) px-1.5">
          <IconSearch className="h-3 w-3 text-(--text-tertiary)" />
          <input
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            placeholder="Filter by name or file"
            aria-label="Filter graph nodes"
            className="w-full bg-transparent py-1 text-[12px] outline-none placeholder:text-(--text-tertiary)"
          />
        </span>
      </div>

      {availableKinds.length > 0 && (
        <div className="flex shrink-0 flex-wrap gap-1 border-b border-(--border-hairline) px-2 py-1.5">
          {availableKinds.map((kind) => {
            const on = kinds.size === 0 || kinds.has(kind);
            return (
              <button
                key={kind}
                onClick={() => toggleKind(kind)}
                className="flex items-center gap-1 rounded-sm border px-1.5 py-0.5 text-[10.5px] capitalize transition"
                style={{
                  borderColor: on ? kindOf(kind).colour : "var(--border-hairline)",
                  color: on ? kindOf(kind).colour : "var(--text-tertiary)",
                  opacity: on ? 1 : 0.6,
                }}
              >
                <span
                  className="h-1.5 w-1.5 rounded-full"
                  style={{ background: kindOf(kind).colour }}
                />
                {kind}
              </button>
            );
          })}
        </div>
      )}

      <div className="relative min-h-0 flex-1 overflow-hidden lab-grid">
        {loading && (
          <p className="absolute inset-0 flex items-center justify-center text-[12px] text-(--text-tertiary)">
            Reading the project graph…
          </p>
        )}
        {problem && !loading && (
          <p className="absolute inset-0 flex items-center justify-center px-6 text-center text-[12px] text-(--accent-stop)">
            {problem}
          </p>
        )}
        {!loading && !problem && placed.length === 0 && (
          <p className="absolute inset-0 flex items-center justify-center text-[12px] text-(--text-tertiary)">
            Nothing to show yet — the graph indexes Python files.
          </p>
        )}

        <svg
          viewBox="0 0 1000 720"
          className="h-full w-full cursor-grab active:cursor-grabbing"
          onWheel={onWheel}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={endDrag}
          onPointerLeave={endDrag}
        >
          <g
            transform={`translate(500 360) scale(${view.zoom}) translate(${view.x - 500} ${view.y - 360})`}
            style={{ transition: dragging ? "none" : "transform 160ms ease-out" }}
          >
            {drawnEdges.map((edge, index) => {
              const from = positions.get(edge.source)!;
              const to = positions.get(edge.target)!;
              const live =
                selected && (selected.id === edge.source || selected.id === edge.target);
              return (
                <line
                  key={index}
                  x1={from.x}
                  y1={from.y}
                  x2={to.x}
                  y2={to.y}
                  stroke={live ? "var(--accent)" : "var(--border-hairline-strong)"}
                  strokeWidth={live ? 1.3 : 0.8}
                  strokeOpacity={live ? 0.9 : 0.5}
                />
              );
            })}

            {placed.map((node) => {
              const kind = kindOf(node.node_type);
              const isImpacted = node.highlighted || impacted.has(node.file_path);
              const isSelected = selected?.id === node.id;
              return (
                <g
                  key={node.id}
                  transform={`translate(${node.x} ${node.y})`}
                  className="cursor-pointer"
                  onClick={() => setSelected(node)}
                  onDoubleClick={() =>
                    node.file_path && onOpenFile(node.file_path, node.start_line)
                  }
                >
                  {isImpacted && (
                    <circle
                      r={kind.radius + 5}
                      fill="none"
                      stroke="var(--accent-amber)"
                      strokeWidth="1"
                      strokeDasharray="3 2"
                    />
                  )}
                  <circle
                    r={kind.radius}
                    fill={kind.colour}
                    fillOpacity={isSelected ? 0.95 : 0.6}
                    stroke={kind.colour}
                    strokeWidth={isSelected ? 2 : 1}
                  />
                  {(node.node_type === "file" || isSelected || view.zoom > 1.6) && (
                    <text
                      x={kind.radius + 4}
                      y={3}
                      className="lab-mono"
                      fontSize={node.node_type === "file" ? 10 : 9}
                      fill={isSelected ? "var(--text-primary)" : "var(--text-secondary)"}
                    >
                      {node.name.length > 34 ? `${node.name.slice(0, 33)}…` : node.name}
                    </text>
                  )}
                </g>
              );
            })}
          </g>
        </svg>

        <p className="pointer-events-none absolute bottom-1.5 left-2 text-[10px] text-(--text-tertiary)">
          Drag to pan · scroll to zoom · double-click a node to open it
        </p>
      </div>

      {selected && (
        <aside className="shrink-0 border-t border-(--border-hairline) bg-(--surface-raised) px-2.5 py-2">
          <div className="flex items-baseline gap-2">
            <span
              className="lab-label"
              style={{ color: kindOf(selected.node_type).colour }}
            >
              {selected.node_type}
            </span>
            <span className="truncate text-[12.5px] font-medium text-(--text-primary)">
              {selected.name}
            </span>
            <button
              onClick={() => setSelected(null)}
              className="ml-auto text-[10.5px] text-(--text-tertiary) hover:text-(--text-primary)"
            >
              Close
            </button>
          </div>
          {selected.file_path && (
            <button
              onClick={() => onOpenFile(selected.file_path, selected.start_line)}
              className="lab-mono mt-0.5 block truncate text-[11px] text-(--accent) hover:underline"
            >
              {selected.file_path}:{selected.start_line}
            </button>
          )}
          {selected.source && (
            <pre className="lab-mono mt-1.5 max-h-28 overflow-auto rounded-sm border border-(--border-hairline) bg-(--surface-void) p-1.5 text-[11px] leading-[1.5] text-(--text-secondary)">
              {selected.source}
            </pre>
          )}
        </aside>
      )}
    </div>
  );
}
