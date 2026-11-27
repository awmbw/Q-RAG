"""Exercise the real index and router using small deterministic text embeddings."""

import importlib.util
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from test_retrieval import WordTokenizer

from qrag.corpus import CorpusRetriever
from qrag.data import Document
from qrag_extensions.cluster_retrieval import (
    ClusterRetriever,
    PassageNetwork,
    fit_clusters,
)


class ExampleEncoder:
    tokenizer = WordTokenizer()
    max_tokens = 240
    identity = {"model": "toy-routing-fixture"}

    def encode(self, texts, kind="document"):
        return np.asarray(
            [
                [0, 1, 0]
                if "orchid" in text.lower()
                else [0, 0, 1]
                if "unseen" in text.lower()
                else [1, 0, 0]
                for text in texts
            ],
            dtype=np.float32,
        )


class ClusterRetrievalTests(unittest.TestCase):
    def test_fitting_handles_identical_and_antipodal_queries(self):
        centers, assigned = fit_clusters([[1, 0], [1, 0]], 12)
        np.testing.assert_array_equal(centers, [[1, 0]])
        np.testing.assert_array_equal(assigned, [0, 0])
        centers, _ = fit_clusters([[1, 0], [-1, 0]], 1)
        np.testing.assert_array_equal(centers, [[1, 0]])

    def test_graph_ignores_hubs_and_respects_expansion_budget(self):
        docs = [
            Document(
                "film", "Film Cedar", "Maya Rao directed Film Cedar. Festival City."
            ),
            Document("maya", "Maya Rao", "She was born in India. Festival City."),
            Document("other", "Orchid Garden", "Flower exhibits. Festival City."),
        ]
        graph = PassageNetwork(docs, max_degree=2)
        self.assertNotIn("festival city", graph.postings)
        self.assertEqual(graph.neighbors(["film"], {"film"}, 1), ["maya"])
        self.assertEqual(graph.neighbors(["film"], {"film", "maya"}, 1), [])

    @unittest.skipUnless(
        all(importlib.util.find_spec(p) for p in ("faiss", "rank_bm25")),
        "optional retrieval dependencies",
    )
    def test_fit_restore_route_graph_and_fallback(self):
        with TemporaryDirectory() as temp:
            base = Path(temp)
            docs = [
                Document("a", "Film Cedar", "Maya Rao directed Film Cedar."),
                Document("b", "Maya Rao", "She was born in India."),
                Document("c", "Orchids", "An orchid is a flower."),
                Document("d", "Unrelated", "A song ends here."),
            ]
            corpus = CorpusRetriever.build(base / "corpus", docs, ExampleEncoder())
            artifact = base / "clusters.json"
            router = ClusterRetriever.build(
                corpus, ["Film Cedar", "Orchid flower"], count=2, depth=1
            )
            router.save(artifact)
            router = ClusterRetriever.load(corpus, artifact)
            _, baseline = router.retrieve("Film Cedar", 1)
            _, graph = router.retrieve("Film Cedar", 1, expand=True)
            self.assertEqual(baseline["cluster_id"], graph["cluster_id"])
            self.assertEqual(baseline["graph_additions"], 0)
            self.assertGreaterEqual(graph["graph_additions"], 1)
            self.assertIsNone(graph["fallback_reason"])
            other, meta = router.retrieve("Unseen question", 2)
            self.assertEqual(meta["fallback_reason"], "weak_cluster_match")
            self.assertEqual(other, corpus.retrieve("Unseen question", 2)[0])
            _, meta = router.retrieve("Film Cedar", 2)
            self.assertEqual(meta["fallback_reason"], "shortlist_too_small")
            altered = CorpusRetriever.build(base / "other", docs[:-1], ExampleEncoder())
            with self.assertRaisesRegex(ValueError, "does not match"):
                ClusterRetriever.load(altered, artifact)
            artifact.write_text(
                artifact.read_text().replace('"cluster-01"', '"tampered"')
            )
            with self.assertRaisesRegex(ValueError, "checksum"):
                ClusterRetriever.load(corpus, artifact)
