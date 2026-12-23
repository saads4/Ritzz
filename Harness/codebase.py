"""AST-backed code search for RITZZ, with a persistent graph and vector index."""
import ast
import hashlib
import json
import os
import tempfile
from pathlib import Path

from runtime import data_dir as workspace_data_dir, setting


IGNORED_DIRECTORIES = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", "virtualenv",
    "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".tox", ".nox", ".next", "build", "dist",
    "coverage", "site-packages", ".forge", ".ritzz", "generated", "gen",
}
GENERATED_SUFFIXES = ("_pb2.py", "_generated.py", ".generated.py")
MAX_CHUNK_CHARS = 1400


class CodebaseError(RuntimeError):
    """Tell RITZZ when codebase indexing or retrieval cannot complete."""


class _CallCollector(ast.NodeVisitor):
    """Collect calls in one scope without stealing calls from nested definitions."""

    def __init__(self, root):
        """Remember the definition whose calls belong together."""
        self.root = root
        self.calls = []

    def visit_Call(self, node):
        """Save a readable call name, then keep looking inside its arguments."""
        name = _call_name(node.func)
        if name:
            self.calls.append(name)
        self.generic_visit(node)

    def visit_FunctionDef(self, node):
        """Skip nested functions; they get their own graph node."""
        if node is self.root:
            self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node):
        """Give async functions the same clean scope boundary."""
        self.visit_FunctionDef(node)

    def visit_ClassDef(self, node):
        """Keep nested classes separate from their parent's call list."""
        if node is self.root:
            self.generic_visit(node)


class _EntityVisitor(ast.NodeVisitor):
    """Turn Python definitions into graph entities and AST-aware chunks."""

    def __init__(self, source, relative_path, file_id):
        """Start the walk inside the module's file node."""
        self.source = source
        self.lines = source.splitlines()
        self.relative_path = relative_path
        self.file_id = file_id
        self.nodes = {}
        self.chunks = []
        self.parents = [file_id]
        self.scopes = []
        self.class_ids = []

    def visit_ClassDef(self, node):
        """Add a class and let its methods become child entities."""
        qualname = ".".join(self.scopes + [node.name])
        entity_id = f"entity:{self.relative_path}::{qualname}"
        parent_id = self.parents[-1]
        self.nodes[entity_id] = {
            "node_type": "class",
            "name": node.name,
            "qualname": qualname,
            "file_path": self.relative_path,
            "parent_id": parent_id,
            "class_id": entity_id,
            "start_line": node.lineno,
            "end_line": getattr(node, "end_lineno", node.lineno),
            "bases": [_source_text(base) for base in node.bases],
            "calls": _calls_in(node),
        }
        self._add_chunks(entity_id, node, class_body=True)
        self.parents.append(entity_id)
        self.scopes.append(node.name)
        self.class_ids.append(entity_id)
        for child in node.body:
            self.visit(child)
        self.class_ids.pop()
        self.scopes.pop()
        self.parents.pop()

    def visit_FunctionDef(self, node):
        """Add a function or method and keep nested definitions distinct."""
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node):
        """Index async functions just like their synchronous cousins."""
        self._visit_function(node)

    def _visit_function(self, node):
        """Record a function's scope, calls, and source chunks."""
        qualname = ".".join(self.scopes + [node.name])
        entity_id = f"entity:{self.relative_path}::{qualname}"
        parent_id = self.parents[-1]
        node_type = "method" if self.class_ids else "function"
        self.nodes[entity_id] = {
            "node_type": node_type,
            "name": node.name,
            "qualname": qualname,
            "file_path": self.relative_path,
            "parent_id": parent_id,
            "class_id": self.class_ids[-1] if self.class_ids else "",
            "start_line": node.lineno,
            "end_line": getattr(node, "end_lineno", node.lineno),
            "calls": _calls_in(node),
        }
        self._add_chunks(entity_id, node)
        self.parents.append(entity_id)
        self.scopes.append(node.name)
        for child in node.body:
            self.visit(child)
        self.scopes.pop()
        self.parents.pop()

    def _add_chunks(self, entity_id, node, class_body=False):
        """Keep chunks aligned to definitions and their direct AST statements."""
        definition = _source_lines(self.lines, node)
        if not class_body:
            self._append_ast_chunks(entity_id, node, definition)
            return

        children = [
            child for child in node.body
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        ]
        header = _definition_header(self.lines, node)
        body = "\n\n".join(_source_text(child) for child in children)
        class_source = header + (("\n" + body) if body else "")
        self._append_ast_chunks(entity_id, node, class_source, children)

    def _append_ast_chunks(self, entity_id, node, source, statements=None):
        """Split oversized definitions at statement boundaries where possible."""
        if len(source) <= MAX_CHUNK_CHARS:
            self.chunks.append((entity_id, source, node.lineno, getattr(node, "end_lineno", node.lineno)))
            return

        statements = node.body if statements is None else statements
        header = _definition_header(self.lines, node)
        groups = []
        current = []
        current_size = len(header)
        for statement in statements:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            text = _source_text(statement)
            if len(text) > MAX_CHUNK_CHARS:
                if current:
                    groups.append(current)
                    current, current_size = [], len(header)
                groups.extend([[part] for part in _split_lines(text, MAX_CHUNK_CHARS)])
                continue
            if current and current_size + len(text) > MAX_CHUNK_CHARS:
                groups.append(current)
                current, current_size = [], len(header)
            current.append(statement)
            current_size += len(text)

        if current:
            groups.append(current)
        if not groups:
            groups = [[None]]

        for group in groups:
            text_parts = [header]
            start_line = node.lineno
            end_line = getattr(node, "end_lineno", node.lineno)
            for statement in group:
                if statement is None:
                    continue
                text_parts.append(_source_text(statement))
                start_line = min(start_line, statement.lineno)
                end_line = max(end_line, getattr(statement, "end_lineno", statement.lineno))
            chunk = "\n".join(part for part in text_parts if part)
            self.chunks.append((entity_id, chunk, start_line, end_line))


class CodebaseKnowledgeBase:
    """Keep one workspace's code graph and Chroma index in sync."""

    def __init__(self, root=None, data_dir=None, embed_model=None):
        """Open persistent local storage without contacting Ollama yet."""
        self.root = Path(root or Path.cwd()).resolve()
        configured_path = (
            data_dir
            or setting("CODEBASE_PATH")
            or workspace_data_dir(self.root) / "codebase"
        )
        self.data_dir = Path(configured_path)
        if not self.data_dir.is_absolute():
            self.data_dir = self.root / self.data_dir
        self.data_dir = self.data_dir.resolve()
        self.embed_model = embed_model or setting("EMBED_MODEL", "nomic-embed-text")
        try:
            import networkx
            import chromadb
        except ImportError as exc:
            raise CodebaseError(
                "Codebase search needs NetworkX and ChromaDB; install the RITZZ requirements."
            ) from exc
        self._nx = networkx
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.graph_path = self.data_dir / "graph.json"
        self.manifest_path = self.data_dir / "manifest.json"
        self.graph_manifest_path = self.data_dir / "graph_manifest.json"
        self.manifest = self._read_json(self.manifest_path, {})
        self.graph_manifest = self._read_json(self.graph_manifest_path, {})
        self.graph = self._load_graph()
        try:
            self.client = chromadb.PersistentClient(path=str(self.data_dir / "chroma"))
            self.collection = self.client.get_or_create_collection("forge_code_chunks")
        except Exception as exc:
            raise CodebaseError(f"Could not open the persistent code vector index: {exc}") from exc

    def close(self):
        """Close Chroma's local database handles when RITZZ shuts down."""
        self.client.close()

    def index(self):
        """Parse and embed only source files whose content has changed."""
        try:
            graph_report = self.refresh_graph()
            report = self._index()
            report["graph_refresh"] = graph_report
            return report
        except CodebaseError:
            raise
        except Exception as exc:
            raise CodebaseError(f"Codebase indexing failed: {exc}") from exc

    def refresh_graph(self):
        """Refresh AST entities without requiring Ollama embeddings."""
        sources = self._scan_sources()
        hashes = {
            path: hashlib.sha256(text.encode("utf-8")).hexdigest()
            for path, text in sources.items()
        }
        changed = sorted(
            path for path, digest in hashes.items()
            if self.graph_manifest.get(path) != digest
        )
        deleted = sorted(set(self.graph_manifest) - set(sources))
        if not changed and not deleted:
            return {"changed_files": [], "deleted_files": [], "parse_errors": []}

        nodes = {
            node_id: dict(data)
            for node_id, data in self.graph.nodes(data=True)
            if data.get("node_type") in {"file", "class", "function", "method"}
        }
        next_manifest = dict(self.graph_manifest)
        errors = []
        applied = []
        for path in changed:
            try:
                parsed, _ = self._parse_file(path, sources[path])
            except SyntaxError as exc:
                errors.append(f"{path}: line {exc.lineno}: {exc.msg}")
                continue
            except UnicodeError as exc:
                errors.append(f"{path}: could not decode as UTF-8: {exc}")
                continue
            nodes = {
                node_id: data for node_id, data in nodes.items()
                if data.get("file_path") != path
            }
            nodes.update(parsed)
            next_manifest[path] = hashes[path]
            applied.append(path)

        for path in deleted:
            nodes = {
                node_id: data for node_id, data in nodes.items()
                if data.get("file_path") != path
            }
            next_manifest.pop(path, None)

        self.graph = self._rebuild_graph(nodes)
        self._save_graph()
        self._write_json(self.graph_manifest_path, next_manifest)
        self.graph_manifest = next_manifest
        return {
            "changed_files": applied,
            "deleted_files": deleted,
            "parse_errors": errors,
        }

    def affected_entities(self, file_paths, max_nodes=100):
        """Find changed files and nearby graph entities for impact summaries."""
        paths = {Path(path).as_posix() for path in file_paths}
        seeds = [
            node_id for node_id, data in self.graph.nodes(data=True)
            if data.get("node_type") == "file" and data.get("file_path") in paths
        ]
        selected = []
        visited = set()
        queue = [(node_id, 0) for node_id in seeds]
        graph = self.graph.to_undirected()
        while queue and len(selected) < max_nodes:
            node_id, depth = queue.pop(0)
            if node_id in visited:
                continue
            visited.add(node_id)
            data = self.graph.nodes[node_id]
            if data.get("node_type") in {"file", "class", "function", "method"}:
                selected.append({
                    "id": node_id,
                    "node_type": data.get("node_type", ""),
                    "name": data.get("qualname", data.get("name", "")),
                    "file_path": data.get("file_path", ""),
                    "start_line": data.get("start_line", 1),
                })
            if depth < 2:
                queue.extend(
                    (neighbor, depth + 1)
                    for neighbor in sorted(graph.neighbors(node_id))
                    if neighbor not in visited
                )
        selected_ids = {item["id"] for item in selected}
        for item in selected:
            item["relationships"] = [
                {
                    "relation": edge.get("relation", ""),
                    "target": self.graph.nodes[target].get(
                        "qualname", self.graph.nodes[target].get("name", target)
                    ),
                }
                for _, target, edge in self.graph.out_edges(item["id"], data=True)
                if target in selected_ids
            ]
        return selected

    def graph_snapshot(
        self, file_filter="", node_type="", relationship="", highlight_files=None,
        max_nodes=800,
    ):
        """Build a bounded, source-aware graph payload for the local viewer."""
        highlights = {Path(path).as_posix() for path in (highlight_files or [])}
        candidates = []
        for node_id, data in sorted(self.graph.nodes(data=True)):
            path = data.get("file_path", "")
            if file_filter and file_filter.lower() not in path.lower():
                continue
            if node_type and data.get("node_type") != node_type:
                continue
            candidates.append((node_id, data))
            if len(candidates) >= max_nodes:
                break

        allowed = {node_id for node_id, _ in candidates}
        nodes = []
        for node_id, data in candidates:
            path = data.get("file_path", "")
            start = int(data.get("start_line", 1) or 1)
            end = int(data.get("end_line", start) or start)
            source = ""
            if path:
                source_path = (self.root / path).resolve()
                try:
                    inside_root = os.path.commonpath(
                        [str(self.root), str(source_path)]
                    ) == str(self.root)
                except ValueError:
                    inside_root = False
                if inside_root and source_path.is_file():
                    try:
                        lines = source_path.read_text(encoding="utf-8").splitlines()
                        source = "\n".join(lines[max(0, start - 1):min(end, start + 59)])
                    except (OSError, UnicodeError):
                        source = "Source could not be read."
            nodes.append({
                "id": node_id,
                "node_type": data.get("node_type", "symbol"),
                "name": data.get("qualname", data.get("name", node_id)),
                "file_path": path,
                "start_line": start,
                "end_line": end,
                "highlighted": path in highlights,
                "source": source,
            })

        edges = []
        for source, target, data in self.graph.edges(data=True):
            relation = data.get("relation", "")
            if source not in allowed or target not in allowed:
                continue
            if relationship and relation != relationship:
                continue
            edges.append({
                "source": source,
                "target": target,
                "relation": relation,
            })
        return {
            "nodes": nodes,
            "edges": edges,
            "highlight_files": sorted(highlights),
            "truncated": self.graph.number_of_nodes() > len(nodes),
        }

    def write_visualization(
        self, file_filter="", node_type="", relationship="", highlight_files=None,
        open_browser=True,
    ):
        """Refresh the AST graph and open a dependency-aware local HTML viewer."""
        import webbrowser

        refresh = self.refresh_graph()
        snapshot = self.graph_snapshot(
            file_filter, node_type, relationship, highlight_files
        )
        payload = json.dumps(snapshot, ensure_ascii=False).replace("<", "\\u003c")
        document = f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>RITZZ Knowledge Graph</title>
<style>
body{{margin:0;background:#10151d;color:#e8edf5;font:14px Segoe UI,Arial,sans-serif}}
header{{padding:14px 18px;background:#1a2330;display:flex;gap:12px;align-items:center;flex-wrap:wrap}}
input,select,button{{background:#0d1219;color:#e8edf5;border:1px solid #465366;border-radius:5px;padding:7px}}
button{{cursor:pointer}}main{{display:grid;grid-template-columns:minmax(0,1fr) 340px;height:calc(100vh - 60px)}}
svg{{width:100%;height:100%;background:#0d1219}}aside{{padding:14px;overflow:auto;border-left:1px solid #334052}}
pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#0d1219;padding:10px;border-radius:5px}}
.edge{{stroke:#62728a;stroke-width:1.2;opacity:.65}}.edge.highlight{{stroke:#e58d35;stroke-width:2.6;opacity:1}}
.node{{cursor:pointer}}.node circle{{fill:#3984d6;stroke:#dbeafe;stroke-width:1}}
.node.highlight circle{{fill:#e58d35;stroke:#fff2d6;stroke-width:3}}.node text{{fill:#eef3fb;font-size:10px;pointer-events:none}}
</style>
<header><strong>RITZZ · Knowledge Graph</strong><input id="search" placeholder="Search symbol or file">
<input id="file" placeholder="Filter file path"><select id="type"><option value="">All node types</option></select>
<select id="relation"><option value="">All relationships</option></select>
<button id="expand">Expand neighbors</button><button id="all">Show filtered nodes</button>
<span id="summary"></span></header>
<main><svg id="graph" viewBox="0 0 1200 800"></svg><aside><h3 id="title">Select a node</h3>
<pre id="details">Click a node to inspect its location, source, and relationships.</pre></aside></main>
<script>
const graphData={payload};
const svg=document.getElementById("graph"), details=document.getElementById("details");
const typeSelect=document.getElementById("type"), relSelect=document.getElementById("relation");
const visible=new Set(graphData.nodes.slice(0,150).map(n=>n.id)); let selected=null;
function fill(select, values){{for(const value of values){{const option=document.createElement("option");option.value=value;option.textContent=value;select.append(option)}}}}
fill(typeSelect,[...new Set(graphData.nodes.map(n=>n.node_type))].sort());
fill(relSelect,[...new Set(graphData.edges.map(e=>e.relation))].sort());
function filtered(){{const q=document.getElementById("search").value.toLowerCase(), f=document.getElementById("file").value.toLowerCase();
return graphData.nodes.filter(n=>visible.has(n.id)&&(!typeSelect.value||n.node_type===typeSelect.value)&&
(!f||n.file_path.toLowerCase().includes(f))&&(!q||n.name.toLowerCase().includes(q)||n.file_path.toLowerCase().includes(q)))}}
function draw(){{svg.replaceChildren();const q=document.getElementById("search").value||document.getElementById("file").value;
const nodes=filtered(), ids=new Set(nodes.map(n=>n.id));
if(q)for(const n of graphData.nodes.filter(n=>(!typeSelect.value||n.node_type===typeSelect.value)&&
(!document.getElementById("file").value||n.file_path.toLowerCase().includes(document.getElementById("file").value.toLowerCase()))&&
(!document.getElementById("search").value||n.name.toLowerCase().includes(document.getElementById("search").value.toLowerCase())||
n.file_path.toLowerCase().includes(document.getElementById("search").value.toLowerCase())))){{if(!ids.has(n.id)){{nodes.push(n);ids.add(n.id)}}}}
const rows=Math.ceil(nodes.length/10);svg.setAttribute("viewBox",`0 0 1200 ${{Math.max(800,rows*65+60)}}`);
const highlighted=new Set(graphData.nodes.filter(n=>n.highlighted).map(n=>n.id));
const positions=new Map(nodes.map((n,i)=>[n.id,{{x:60+(i%10)*115,y:55+Math.floor(i/10)*65}}]));
for(const e of graphData.edges.filter(e=>ids.has(e.source)&&ids.has(e.target)&&(!relSelect.value||e.relation===relSelect.value))){{
const a=positions.get(e.source),b=positions.get(e.target),line=document.createElementNS("http://www.w3.org/2000/svg","line");
line.setAttribute("x1",a.x);line.setAttribute("y1",a.y);line.setAttribute("x2",b.x);line.setAttribute("y2",b.y);
line.setAttribute("class","edge"+(highlighted.has(e.source)||highlighted.has(e.target)?" highlight":""));
line.append(Object.assign(document.createElementNS("http://www.w3.org/2000/svg","title"),{{textContent:e.relation}}));svg.append(line)}}
for(const n of nodes){{const p=positions.get(n.id),g=document.createElementNS("http://www.w3.org/2000/svg","g");
g.setAttribute("transform",`translate(${{p.x}},${{p.y}})`);g.setAttribute("class","node"+(n.highlighted?" highlight":""));
const c=document.createElementNS("http://www.w3.org/2000/svg","circle");c.setAttribute("r",n.node_type==="file"?10:7);g.append(c);
const t=document.createElementNS("http://www.w3.org/2000/svg","text");t.setAttribute("x",12);t.setAttribute("y",4);t.textContent=(n.name||n.id).slice(0,28);g.append(t);
g.onclick=()=>{{selected=n.id;document.getElementById("title").textContent=n.name;details.textContent=JSON.stringify(n,null,2);draw()}};svg.append(g)}}
document.getElementById("summary").textContent=`${{nodes.length}} shown / ${{graphData.nodes.length}} indexed${{graphData.truncated?" (limited)":""}}`}}
document.getElementById("expand").onclick=()=>{{if(!selected)return;let frontier=[selected],seen=new Set(frontier);
for(let depth=0;depth<2;depth++){{const next=[];for(const e of graphData.edges){{if(frontier.includes(e.source)&&!seen.has(e.target))next.push(e.target);
if(frontier.includes(e.target)&&!seen.has(e.source))next.push(e.source)}}for(const id of next){{seen.add(id);visible.add(id)}}frontier=next}}draw()}};
document.getElementById("all").onclick=()=>{{for(const n of graphData.nodes)visible.add(n.id);draw()}};
for(const id of ["search","file","type","relation"])document.getElementById(id).addEventListener("input",draw);
document.getElementById("summary").textContent=graphData.highlight_files.length?"Highlighted: "+graphData.highlight_files.join(", "):"";
draw();
</script></html>"""
        output = self.data_dir / "knowledge-graph.html"
        output.write_text(document, encoding="utf-8")
        opened = webbrowser.open(output.as_uri()) if open_browser else False
        return {
            "path": str(output),
            "nodes": len(snapshot["nodes"]),
            "edges": len(snapshot["edges"]),
            "truncated": snapshot["truncated"],
            "refreshed": refresh,
            "browser_opened": opened,
        }

    def _index(self):
        """Apply file changes, then persist the refreshed graph and manifest."""
        sources = self._scan_sources()
        current_hashes = {path: hashlib.sha256(text.encode("utf-8")).hexdigest()
                          for path, text in sources.items()}
        changed = sorted(
            path for path, digest in current_hashes.items()
            if self.manifest.get(path) != digest
        )
        deleted = sorted(set(self.manifest) - set(sources))
        report = {
            "scanned_files": len(sources),
            "changed_files": [],
            "deleted_files": deleted,
            "chunks_written": 0,
            "parse_errors": [],
        }
        if not changed and not deleted:
            return report

        nodes = {
            node_id: dict(data)
            for node_id, data in self.graph.nodes(data=True)
            if data.get("node_type") in {"file", "class", "function", "method"}
        }
        next_manifest = dict(self.manifest)

        for relative_path in changed:
            source = sources[relative_path]
            try:
                parsed_nodes, chunks = self._parse_file(relative_path, source)
            except SyntaxError as exc:
                report["parse_errors"].append(
                    f"{relative_path}: line {exc.lineno}: {exc.msg}"
                )
                continue
            except UnicodeError as exc:
                report["parse_errors"].append(f"{relative_path}: could not decode as UTF-8: {exc}")
                continue

            chunk_ids = []
            if chunks:
                embeddings = [self._embed(chunk[1]) for chunk in chunks]
                counters = {}
                for entity_id, _, _, _ in chunks:
                    index = counters.get(entity_id, 0)
                    counters[entity_id] = index + 1
                    chunk_ids.append(_chunk_id(entity_id, index))
                metadatas = []
                documents = []
                for entity_id, text, start_line, end_line in chunks:
                    entity = parsed_nodes.get(entity_id, {})
                    documents.append(text)
                    metadatas.append({
                        "file_path": relative_path,
                        "entity_id": entity_id,
                        "entity_type": entity.get("node_type", "module"),
                        "symbol": entity.get("qualname", relative_path),
                        "start_line": int(start_line),
                        "end_line": int(end_line),
                    })
                old_ids = self.collection.get(where={"file_path": relative_path}).get("ids", [])
                self.collection.upsert(
                    ids=chunk_ids, documents=documents, metadatas=metadatas, embeddings=embeddings
                )
                stale_ids = [item for item in old_ids if item not in set(chunk_ids)]
                if stale_ids:
                    self.collection.delete(ids=stale_ids)
            else:
                self.collection.delete(where={"file_path": relative_path})

            for node_id, data in list(nodes.items()):
                if data.get("file_path") == relative_path:
                    del nodes[node_id]
            nodes.update(parsed_nodes)
            next_manifest[relative_path] = current_hashes[relative_path]
            report["changed_files"].append(relative_path)
            report["chunks_written"] += len(chunks)

        for relative_path in deleted:
            self.collection.delete(where={"file_path": relative_path})
            next_manifest.pop(relative_path, None)
            for node_id, data in list(nodes.items()):
                if data.get("file_path") == relative_path:
                    del nodes[node_id]

        self.graph = self._rebuild_graph(nodes)
        self._save_graph()
        self._write_json(self.manifest_path, next_manifest)
        self.manifest = next_manifest
        return report

    def retrieve(self, query, limit=5, max_context_chars=14000):
        """Find semantically similar chunks, then add their graph neighbours."""
        if not query.strip() or self.collection.count() == 0:
            return "No indexed code chunks are available yet."
        try:
            matches = self.collection.query(
                query_embeddings=[self._embed(query)],
                n_results=max(1, limit),
                include=["documents", "metadatas", "distances"],
            )
            direct = []
            seeds = []
            for chunk_id, document, metadata in zip(
                (matches.get("ids") or [[]])[0],
                (matches.get("documents") or [[]])[0],
                (matches.get("metadatas") or [[]])[0],
            ):
                if metadata.get("entity_id"):
                    seeds.append(metadata["entity_id"])
                direct.append((chunk_id, document, metadata))

            related_ids = self._connected_entities(seeds)
            related = []
            if related_ids:
                related = self.collection.get(
                    where={"entity_id": {"$in": related_ids}},
                    include=["documents", "metadatas"],
                )
            sections = []
            seen = set()
            for chunk_id, document, metadata in direct:
                sections.append(_format_chunk(metadata, document, "Semantic match"))
                seen.add(chunk_id)
            for chunk_id, document, metadata in zip(
                related.get("ids", []),
                related.get("documents", []),
                related.get("metadatas", []),
            ):
                if chunk_id not in seen:
                    sections.append(_format_chunk(metadata, document, "Connected code"))
                    seen.add(chunk_id)
            graph_context = self._format_graph_context(set(seeds) | set(related_ids))
            context = "\n\n".join(sections)
            if graph_context:
                context += "\n\nKnowledge graph relationships:\n" + graph_context
            return context[:max_context_chars]
        except CodebaseError:
            raise
        except Exception as exc:
            raise CodebaseError(f"Codebase retrieval failed: {exc}") from exc

    def _scan_sources(self):
        """Find Python source while skipping environments, caches, and generated files."""
        sources = {}
        for current, directories, filenames in os.walk(self.root):
            directories[:] = sorted(
                name for name in directories
                if name not in IGNORED_DIRECTORIES and not name.startswith(".")
            )
            for filename in filenames:
                if not filename.endswith(".py") or filename.endswith(GENERATED_SUFFIXES):
                    continue
                path = Path(current) / filename
                relative_path = path.relative_to(self.root).as_posix()
                try:
                    sources[relative_path] = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    sources[relative_path] = path.read_bytes().decode("utf-8", errors="replace")
        return sources

    def _parse_file(self, relative_path, source):
        """Create a file node, definition nodes, and AST-aligned code chunks."""
        tree = ast.parse(source, filename=relative_path)
        for node in ast.walk(tree):
            node._source = source
        file_id = f"file:{relative_path}"
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.extend({"module": item.name, "level": 0} for item in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.append({
                    "module": node.module or "",
                    "level": node.level,
                    "names": [item.name for item in node.names],
                })

        file_node = {
            "node_type": "file",
            "name": relative_path,
            "file_path": relative_path,
            "imports": imports,
            "calls": [],
            "start_line": 1,
            "end_line": max(1, len(source.splitlines())),
        }
        visitor = _EntityVisitor(source, relative_path, file_id)
        visitor.visit(tree)
        file_node["calls"] = _calls_in(tree, skip_definitions=True)
        nodes = {file_id: file_node, **visitor.nodes}
        chunks = []
        module_statements = [
            node for node in tree.body
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        ]
        if module_statements:
            module_text = "\n\n".join(_source_text(node) for node in module_statements)
            if module_text.strip():
                chunks.extend(_split_module(file_id, module_statements))
        chunks.extend(visitor.chunks)
        return nodes, chunks

    def _rebuild_graph(self, nodes):
        """Resolve imports, calls, and inheritance against current local entities."""
        graph = self._nx.MultiDiGraph()
        for node_id, data in nodes.items():
            graph.add_node(node_id, **data)
        for node_id, data in nodes.items():
            parent_id = data.get("parent_id")
            if parent_id in graph:
                graph.add_edge(parent_id, node_id, relation="CONTAINS")

        paths = {
            data["file_path"]: node_id for node_id, data in nodes.items()
            if data.get("node_type") == "file"
        }
        by_name = {}
        for node_id, data in nodes.items():
            if data.get("node_type") in {"class", "function", "method"}:
                by_name.setdefault(data.get("name", ""), []).append(node_id)

        for file_id, data in nodes.items():
            if data.get("node_type") != "file":
                continue
            for item in data.get("imports", []):
                module = item["module"]
                target_path = _resolve_import_path(data["file_path"], item, paths)
                if target_path:
                    target_id = paths[target_path]
                    graph.add_edge(file_id, target_id, relation="IMPORTS", symbol=module)
                    graph.add_edge(file_id, target_id, relation="DEPENDS_ON")
                else:
                    module_id = f"module:{module or '<relative>'}"
                    graph.add_node(module_id, node_type="module", name=module or "<relative>")
                    graph.add_edge(file_id, module_id, relation="IMPORTS")

        for node_id, data in nodes.items():
            if data.get("node_type") not in {"file", "class", "function", "method"}:
                continue
            for call in data.get("calls", []):
                target_id = _resolve_symbol(call, data, nodes, by_name)
                if target_id:
                    graph.add_edge(node_id, target_id, relation="CALLS", symbol=call)
                    target_path = nodes[target_id].get("file_path")
                    if target_path and target_path != data.get("file_path"):
                        graph.add_edge(paths[data["file_path"]], paths[target_path], relation="DEPENDS_ON")
                else:
                    symbol_id = f"symbol:{call}"
                    graph.add_node(symbol_id, node_type="symbol", name=call, external=True)
                    graph.add_edge(node_id, symbol_id, relation="CALLS", symbol=call)

            if data.get("node_type") == "class":
                for base in data.get("bases", []):
                    target_id = _resolve_named_entity(base, data, nodes, by_name)
                    if target_id:
                        graph.add_edge(node_id, target_id, relation="INHERITS")
                        target_path = nodes[target_id].get("file_path")
                        if target_path and target_path != data.get("file_path"):
                            graph.add_edge(paths[data["file_path"]], paths[target_path], relation="DEPENDS_ON")
                    else:
                        symbol_id = f"symbol:{base}"
                        graph.add_node(symbol_id, node_type="symbol", name=base, external=True)
                        graph.add_edge(node_id, symbol_id, relation="INHERITS")
        return graph

    def _connected_entities(self, seeds, max_nodes=10):
        """Walk nearby graph edges so retrieval includes related definitions."""
        selected = []
        visited = set()
        queue = [(seed, 0) for seed in seeds]
        undirected = self.graph.to_undirected()
        while queue and len(selected) < max_nodes:
            node_id, depth = queue.pop(0)
            if node_id in visited or node_id not in self.graph:
                continue
            visited.add(node_id)
            data = self.graph.nodes[node_id]
            if data.get("node_type") in {"file", "class", "function", "method"}:
                selected.append(node_id)
            if depth >= 2:
                continue
            neighbours = sorted(undirected.neighbors(node_id))
            queue.extend(
                (neighbor, depth + 1) for neighbor in neighbours
                if self.graph.nodes[neighbor].get("node_type")
                in {"file", "class", "function", "method"}
            )
        return selected

    def _format_graph_context(self, entity_ids):
        """Describe selected graph nodes and their meaningful relationships."""
        chosen = {node_id for node_id in entity_ids if node_id in self.graph}
        if not chosen:
            return ""
        rows = []
        for node_id in sorted(chosen):
            data = self.graph.nodes[node_id]
            rows.append(f"- {data.get('node_type')}: {data.get('qualname', data.get('name'))} "
                        f"({data.get('file_path', '')})")
            for source, target, edge in self.graph.in_edges(node_id, data=True):
                if source in chosen:
                    rows.append(f"  {self.graph.nodes[source].get('name')} "
                                f"--{edge.get('relation')}--> {data.get('name')}")
            for source, target, edge in self.graph.out_edges(node_id, data=True):
                if target in chosen:
                    rows.append(f"  {data.get('name')} --{edge.get('relation')}--> "
                                f"{self.graph.nodes[target].get('name')}")
        return "\n".join(rows)

    def _embed(self, text):
        """Ask the configured local Ollama embedding model for one vector."""
        try:
            from ollama import embeddings
            return embeddings(model=self.embed_model, prompt=text)["embedding"]
        except Exception as exc:
            raise CodebaseError(
                f"Ollama embedding failed for model '{self.embed_model}': {exc}"
            ) from exc

    def _load_graph(self):
        """Restore the saved graph, or start with an empty one."""
        graph = self._nx.MultiDiGraph()
        if not self.graph_path.exists():
            return graph
        try:
            content = self._read_json(self.graph_path, {"nodes": [], "edges": []})
            graph.add_nodes_from((item["id"], item["data"]) for item in content["nodes"])
            graph.add_edges_from(
                (item["source"], item["target"], item["data"])
                for item in content["edges"]
            )
            return graph
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise CodebaseError(f"Could not read the saved code knowledge graph: {exc}") from exc

    def _save_graph(self):
        """Write graph nodes and edges as portable JSON."""
        content = {
            "nodes": [
                {"id": node_id, "data": data}
                for node_id, data in self.graph.nodes(data=True)
            ],
            "edges": [
                {"source": source, "target": target, "data": data}
                for source, target, data in self.graph.edges(data=True)
            ],
        }
        self._write_json(self.graph_path, content)

    @staticmethod
    def _read_json(path, default):
        """Load a small JSON state file when it is present."""
        if not path.exists():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CodebaseError(f"Could not read index state at {path}: {exc}") from exc

    @staticmethod
    def _write_json(path, content):
        """Save index state atomically so an interrupted run keeps the prior copy."""
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=path.parent, delete=False
            ) as handle:
                json.dump(content, handle, ensure_ascii=False, indent=2)
                temp_path = Path(handle.name)
            os.replace(temp_path, path)
        except OSError as exc:
            if temp_path and temp_path.exists():
                temp_path.unlink()
            raise CodebaseError(f"Could not save index state at {path}: {exc}") from exc


def _call_name(node):
    """Turn a call target into a stable dotted name."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _call_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return _source_text(node)


def _calls_in(node, skip_definitions=False):
    """Collect call names without counting calls from nested definitions."""
    collector = _CallCollector(node)
    if skip_definitions:
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                collector.visit(child)
        return collector.calls
    collector.visit(node)
    return collector.calls


def _source_text(node):
    """Return original source for one AST node when available."""
    return ast.get_source_segment(getattr(node, "_source", ""), node) or ast.unparse(node)


def _source_lines(lines, node):
    """Slice the original source by AST line numbers."""
    start = min([node.lineno] + [item.lineno for item in getattr(node, "decorator_list", [])])
    end = getattr(node, "end_lineno", node.lineno)
    return "\n".join(lines[start - 1:end])


def _definition_header(lines, node):
    """Keep a definition's signature and decorators with each large chunk."""
    start = min([node.lineno] + [item.lineno for item in getattr(node, "decorator_list", [])])
    body = getattr(node, "body", [])
    first_body_line = min((child.lineno for child in body), default=node.lineno + 1)
    return "\n".join(lines[start - 1:max(start, first_body_line - 1)])


def _split_lines(text, max_chars):
    """Split one unusually large statement into readable line-sized parts."""
    result = []
    current = []
    size = 0
    for line in text.splitlines():
        if current and size + len(line) + 1 > max_chars:
            result.append("\n".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line) + 1
    if current:
        result.append("\n".join(current))
    return result


def _split_module(file_id, statements):
    """Keep module-level code in chunks without splitting its AST statements."""
    chunks = []
    current = []
    size = 0
    start_line = statements[0].lineno
    end_line = start_line
    for statement in statements:
        part = _source_text(statement)
        if current and size + len(part) > MAX_CHUNK_CHARS:
            chunks.append((file_id, "\n\n".join(current), start_line, end_line))
            current, size = [], 0
        current.append(part)
        size += len(part)
        end_line = getattr(statement, "end_lineno", statement.lineno)
    if current:
        chunks.append((file_id, "\n\n".join(current), start_line, end_line))
    return chunks


def _chunk_id(entity_id, index):
    """Build a Chroma-safe ID that stays stable for unchanged chunk positions."""
    digest = hashlib.sha1(entity_id.encode("utf-8")).hexdigest()
    return f"{digest}-{index}"


def _format_chunk(metadata, document, label):
    """Give retrieved source a compact, readable heading."""
    return (
        f"{label}: {metadata.get('file_path')} :: {metadata.get('symbol')} "
        f"(lines {metadata.get('start_line')}-{metadata.get('end_line')})\n"
        f"```python\n{document}\n```"
    )


def _resolve_import_path(source_path, import_item, known_paths):
    """Map an import to an indexed local Python file when one exists."""
    module = import_item.get("module", "")
    level = import_item.get("level", 0)
    if level:
        package = list(Path(source_path).parent.parts)
        keep = max(0, len(package) - level + 1)
        parts = package[:keep] + ([item for item in module.split(".") if item] if module else [])
    else:
        parts = [item for item in module.split(".") if item]
    if not parts:
        return None
    module_path = "/".join(parts)
    candidates = [module_path + ".py", module_path + "/__init__.py"]
    for name in import_item.get("names", []):
        candidates.extend((module_path + "/" + name + ".py",
                           module_path + "/" + name + "/__init__.py"))
    return next((candidate for candidate in candidates if candidate in known_paths), None)


def _resolve_symbol(call, source_data, nodes, by_name):
    """Resolve local function calls, including a class's self-method calls."""
    if call.startswith(("self.", "cls.")) and source_data.get("class_id"):
        method_name = call.rsplit(".", 1)[-1]
        class_id = source_data["class_id"]
        match = next(
            (node_id for node_id, data in nodes.items()
             if data.get("parent_id") == class_id and data.get("name") == method_name),
            None,
        )
        if match:
            return match
    return _resolve_named_entity(call, source_data, nodes, by_name)


def _resolve_named_entity(name, source_data, nodes, by_name):
    """Prefer a same-file symbol and otherwise accept only an unambiguous name."""
    terminal = name.rsplit(".", 1)[-1]
    candidates = by_name.get(terminal, [])
    if not candidates:
        return None
    same_file = [
        node_id for node_id in candidates
        if nodes[node_id].get("file_path") == source_data.get("file_path")
    ]
    if len(same_file) == 1:
        return same_file[0]
    return candidates[0] if len(candidates) == 1 else None
