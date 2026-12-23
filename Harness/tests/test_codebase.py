"""Focused tests for Forge's persistent code graph and hybrid retrieval."""
import tempfile
import unittest
from pathlib import Path

from codebase import CodebaseKnowledgeBase


class CodebaseKnowledgeBaseTests(unittest.TestCase):
    """Exercise indexing, graph relationships, updates, and persistence."""

    def setUp(self):
        """Create a small source tree with deterministic local embeddings."""
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        (self.root / "base.py").write_text(
            "class Base:\n    pass\n", encoding="utf-8"
        )
        (self.root / "service.py").write_text(
            "from base import Base\n\n"
            "class Service(Base):\n"
            "    def helper(self):\n"
            "        return 'ready'\n\n"
            "    def run(self):\n"
            "        return self.helper()\n",
            encoding="utf-8",
        )
        (self.root / ".venv").mkdir()
        (self.root / ".venv" / "ignored.py").write_text(
            "def ignored():\n    pass\n", encoding="utf-8"
        )
        (self.root / "sample_generated.py").write_text(
            "def generated():\n    pass\n", encoding="utf-8"
        )
        self.indexer = CodebaseKnowledgeBase(self.root, self.root / ".index")
        self.indexers = [self.indexer]
        self.embedded_texts = []
        self.indexer._embed = self._fake_embed

    def _fake_embed(self, text):
        """Return repeatable vectors without needing a live Ollama server."""
        self.embedded_texts.append(text)
        return [1.0, float(len(text) % 7)]

    def tearDown(self):
        """Close the temporary directory after Chroma has flushed its files."""
        for indexer in self.indexers:
            indexer.close()
        self.temp_dir.cleanup()

    def test_builds_graph_and_retrieves_related_code(self):
        """Indexing should capture imports, inheritance, calls, and chunks."""
        report = self.indexer.index()
        graph = self.indexer.graph
        relations = {data["relation"] for _, _, data in graph.edges(data=True)}

        self.assertEqual(set(report["changed_files"]), {"base.py", "service.py"})
        self.assertEqual(report["scanned_files"], 2)
        self.assertTrue({"CONTAINS", "IMPORTS", "INHERITS", "CALLS"} <= relations)
        run_id = "entity:service.py::Service.run"
        helper_id = "entity:service.py::Service.helper"
        self.assertIn("CALLS", {
            edge["relation"] for edge in graph.get_edge_data(run_id, helper_id).values()
        })
        self.assertEqual(self.indexer.collection.count(), report["chunks_written"])
        context = self.indexer.retrieve("run helper method", limit=2)
        self.assertIn("service.py", context)
        self.assertIn("Knowledge graph relationships", context)
        filtered = self.indexer.graph_snapshot(
            file_filter="service.py", node_type="method", relationship="CALLS"
        )
        self.assertTrue(all(node["node_type"] == "method" for node in filtered["nodes"]))
        self.assertTrue(all(edge["relation"] == "CALLS" for edge in filtered["edges"]))

    def test_only_changed_files_are_reembedded_and_state_persists(self):
        """Unchanged files stay untouched and a fresh instance restores the graph."""
        first = self.indexer.index()
        self.assertEqual(len(first["changed_files"]), 2)
        first_embedding_count = len(self.embedded_texts)
        unchanged = self.indexer.index()
        self.assertEqual(unchanged["changed_files"], [])
        self.assertEqual(len(self.embedded_texts), first_embedding_count)

        (self.root / "base.py").write_text(
            "class Base:\n    def shared(self):\n        return True\n",
            encoding="utf-8",
        )
        updated = self.indexer.index()
        self.assertEqual(updated["changed_files"], ["base.py"])
        self.assertEqual(
            len(self.embedded_texts) - first_embedding_count,
            updated["chunks_written"],
        )

        reopened = CodebaseKnowledgeBase(self.root, self.root / ".index")
        self.indexers.append(reopened)
        reopened._embed = lambda text: [1.0, float(len(text) % 7)]
        restored = reopened.index()
        self.assertEqual(restored["changed_files"], [])
        self.assertIn("entity:base.py::Base", reopened.graph)
        self.assertGreater(reopened.collection.count(), 0)

        (self.root / "service.py").unlink()
        deleted = reopened.index()
        self.assertEqual(deleted["deleted_files"], ["service.py"])
        self.assertNotIn("file:service.py", reopened.graph)

    def test_graph_refresh_and_view_track_source_without_embeddings(self):
        """Refresh graph entities and render a local view without Ollama calls."""
        self.indexer.index()
        embedding_count = len(self.embedded_texts)
        (self.root / "service.py").write_text(
            "class UpdatedService:\n"
            "    def launch(self):\n"
            "        return 'current source'\n",
            encoding="utf-8",
        )

        report = self.indexer.refresh_graph()
        self.assertEqual(report["changed_files"], ["service.py"])
        self.assertIn("entity:service.py::UpdatedService.launch", self.indexer.graph)
        self.assertEqual(len(self.embedded_texts), embedding_count)
        snapshot = self.indexer.graph_snapshot(highlight_files=["service.py"])
        updated = next(
            node for node in snapshot["nodes"]
            if node["id"] == "entity:service.py::UpdatedService.launch"
        )
        self.assertTrue(updated["highlighted"])
        self.assertIn("current source", updated["source"])

        view = self.indexer.write_visualization(
            highlight_files=["service.py"], open_browser=False
        )
        html = Path(view["path"]).read_text(encoding="utf-8")
        self.assertTrue(Path(view["path"]).is_file())
        self.assertIn("Expand neighbors", html)
        self.assertIn("UpdatedService", html)
        self.assertEqual(view["nodes"], len(snapshot["nodes"]))


if __name__ == "__main__":
    unittest.main()
