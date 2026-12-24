"use client";

/**
 * Search across the workspace: file names always, file contents on request.
 *
 * Names are filtered from the tree the IDE already holds, so that is instant.
 * Content search reads the files through the same authorised file API the
 * editor uses and greps them in the browser — there is no search index and
 * this does not pretend to be one, so it is bounded to a sane number of files
 * and run only when asked for.
 */
import { useCallback, useMemo, useState } from "react";
import { api, type TreeEntry } from "@/lib/ritzz";
import { IconSearch } from "@/components/icons";

/** Content search reads whole files, so keep it to a workspace-sized job. */
const MAX_FILES = 80;

interface Hit {
  path: string;
  line: number;
  text: string;
}

function flatten(entries: TreeEntry[]): string[] {
  const paths: string[] = [];
  const walk = (list: TreeEntry[]) => {
    for (const entry of list) {
      if (entry.type === "folder") walk(entry.children ?? []);
      else paths.push(entry.id);
    }
  };
  walk(entries);
  return paths.sort();
}

export default function SearchPanel({
  workspaceId,
  tree,
  onOpenFile,
}: {
  workspaceId: string;
  tree: TreeEntry[];
  onOpenFile: (path: string, line?: number) => void;
}) {
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<Hit[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const paths = useMemo(() => flatten(tree), [tree]);

  const matchingNames = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return paths.slice(0, 40);
    return paths.filter((path) => path.toLowerCase().includes(needle)).slice(0, 40);
  }, [paths, query]);

  const searchContents = useCallback(async () => {
    const needle = query.trim();
    if (!needle) return;
    setSearching(true);
    setNote(null);
    setHits(null);
    const found: Hit[] = [];
    const scanned = paths.slice(0, MAX_FILES);
    try {
      for (const path of scanned) {
        let content: string;
        try {
          content = (await api.readFile(workspaceId, path)).content;
        } catch {
          continue; // Binary or unreadable: skip it rather than fail the search.
        }
        content.split("\n").forEach((text, index) => {
          if (found.length < 200 && text.toLowerCase().includes(needle.toLowerCase())) {
            found.push({ path, line: index + 1, text: text.trim().slice(0, 160) });
          }
        });
      }
      setHits(found);
      if (paths.length > MAX_FILES) {
        setNote(`Searched the first ${MAX_FILES} of ${paths.length} files.`);
      }
    } finally {
      setSearching(false);
    }
  }, [paths, query, workspaceId]);

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="shrink-0 border-b border-(--border-hairline) p-2">
        <span className="flex items-center gap-1 rounded border border-(--border-hairline) bg-(--surface-void) px-1.5 focus-within:border-(--accent)">
          <IconSearch className="h-3 w-3 text-(--text-tertiary)" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") void searchContents();
            }}
            placeholder="Find a file, or press Enter to search contents"
            aria-label="Find in this workspace"
            className="w-full bg-transparent py-1 text-[12px] outline-none placeholder:text-(--text-tertiary)"
          />
        </span>
        <button
          onClick={() => void searchContents()}
          disabled={!query.trim() || searching}
          className="mt-1.5 w-full rounded-sm border border-(--border-hairline-strong) py-1 text-[11.5px] text-(--text-secondary) transition hover:border-(--accent) hover:text-(--accent) disabled:opacity-40"
        >
          {searching ? "Searching contents…" : "Search file contents"}
        </button>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto">
        {hits === null ? (
          <>
            <p className="lab-label px-2.5 py-1.5">
              Files {query.trim() && `· ${matchingNames.length} match`}
            </p>
            <ul>
              {matchingNames.map((path) => (
                <li key={path}>
                  <button
                    onClick={() => onOpenFile(path)}
                    className="lab-mono block w-full truncate px-2.5 py-1 text-left text-[11.5px] text-(--text-secondary) hover:bg-(--accent-tint) hover:text-(--accent)"
                  >
                    {path}
                  </button>
                </li>
              ))}
              {matchingNames.length === 0 && (
                <li className="px-2.5 py-2 text-[12px] text-(--text-tertiary)">
                  No file name matches.
                </li>
              )}
            </ul>
          </>
        ) : (
          <>
            <p className="lab-label flex items-center justify-between px-2.5 py-1.5">
              <span>{hits.length} match{hits.length === 1 ? "" : "es"}</span>
              <button
                onClick={() => setHits(null)}
                className="text-(--text-tertiary) hover:text-(--text-primary)"
              >
                Clear
              </button>
            </p>
            {note && (
              <p className="px-2.5 pb-1 text-[10.5px] text-(--text-tertiary)">{note}</p>
            )}
            <ul>
              {hits.map((hit, index) => (
                <li key={`${hit.path}-${hit.line}-${index}`}>
                  <button
                    onClick={() => onOpenFile(hit.path, hit.line)}
                    className="block w-full px-2.5 py-1 text-left hover:bg-(--accent-tint)"
                  >
                    <span className="lab-mono block truncate text-[10.5px] text-(--accent)">
                      {hit.path}:{hit.line}
                    </span>
                    <span className="lab-mono block truncate text-[11px] text-(--text-secondary)">
                      {hit.text}
                    </span>
                  </button>
                </li>
              ))}
              {hits.length === 0 && (
                <li className="px-2.5 py-2 text-[12px] text-(--text-tertiary)">
                  Nothing in the searched files contains that.
                </li>
              )}
            </ul>
          </>
        )}
      </div>
    </div>
  );
}
