"""Question routing and degree-weighted passage neighborhoods over a fixed corpus."""

import json
import re
from collections import Counter, defaultdict
from functools import cached_property
from time import perf_counter

import numpy as np

from qrag.evidence import mentions
from qrag.experiments.artifacts import value_hash, write_json
from qrag.retrieval import reciprocal_rank_fusion

VERSION = 1
TOPICS = "spherical-mean-v1"


def unit_rows(vectors):
    vectors = np.asarray(vectors, dtype=np.float32)
    if vectors.ndim != 2 or not len(vectors) or not np.isfinite(vectors).all():
        raise ValueError("Expected finite nonempty embedding rows")
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if np.any(norms <= 0):
        raise ValueError("Expected nonzero embedding rows")
    return vectors / norms


def fit_clusters(vectors, count):
    """Deterministic spherical k-means with farthest-first initialization."""
    vectors = unit_rows(vectors)
    seeds = [0]
    while len(seeds) < count:
        similarity = (vectors @ vectors[seeds].T).max(axis=1)
        similarity[seeds] = np.inf
        farthest = int(np.argmin(similarity))
        if similarity[farthest] >= 1 - 1e-6:
            break
        seeds.append(farthest)
    centers = vectors[seeds]
    for _ in range(25):
        labels = (vectors @ centers.T).argmax(axis=1)
        means = []
        for i in sorted(set(labels)):
            members = vectors[labels == i]
            mean = members.mean(axis=0)
            means.append(mean if np.linalg.norm(mean) > 1e-7 else members[0])
        updated = unit_rows(means)
        if centers.shape == updated.shape and np.allclose(centers, updated, atol=1e-6):
            break
        centers = updated
    return centers, (vectors @ centers.T).argmax(axis=1)


class PassageNetwork:
    """Bipartite entity postings allow bounded exploration without materializing all pairs."""

    def __init__(self, documents, max_degree=32):
        titles = {}
        terminal = None
        for doc in documents:
            title = re.sub(r"\s*\([^)]*\)", "", doc.title).strip().casefold()
            phrase = re.findall(r"\w+", title)
            if not phrase or len("".join(phrase)) < 3:
                continue
            node = titles
            for token in phrase:
                node = node.setdefault(token, {})
            node[terminal] = " ".join(phrase)
        postings = defaultdict(list)
        for doc in documents:
            tokens = re.findall(r"\w+", doc.text.casefold())
            entities = {
                " ".join(re.findall(r"\w+", m["entity"])) for m in mentions(doc, ())
            }
            entities.add(" ".join(re.findall(r"\w+", doc.title.casefold())))
            for start in range(len(tokens)):
                node = titles
                for i in range(start, len(tokens)):
                    node = node.get(tokens[i])
                    if node is None:
                        break
                    if terminal in node:
                        entities.add(node[terminal])
            for entity in sorted(entities):
                if len(entity) >= 3:
                    postings[entity].append(doc.id)
        self.postings = {
            entity: members
            for entity, members in postings.items()
            if 2 <= len(members) <= max_degree
        }
        self.entities = defaultdict(list)
        for entity, members in self.postings.items():
            for doc_id in members:
                self.entities[doc_id].append(entity)

    def neighbors(self, seeds, excluded, limit):
        scores = Counter()
        for rank, seed in enumerate(seeds, 1):
            for entity in self.entities.get(seed, ()):
                members = self.postings[entity]
                weight = 1 / (rank * (len(members) - 1))
                for neighbor in members:
                    if neighbor not in excluded:
                        scores[neighbor] += weight
        return sorted(scores, key=lambda doc_id: (-scores[doc_id], doc_id))[:limit]


class ClusterRetriever:
    """Reuse candidate IDs only. Every new question gets its own scores and selection."""

    def __init__(self, corpus, payload):
        self.corpus = corpus
        self.payload = payload
        if (
            payload["version"] != VERSION
            or payload["corpus_signature"] != value_hash(corpus.manifest)
            or payload["algorithm"] != TOPICS
        ):
            raise ValueError("Cluster artifact does not match the corpus or recipe")
        clusters = payload["clusters"]
        self.centers = unit_rows([c["centroid"] for c in clusters])
        if self.centers.shape[1] != corpus.index.index.d:
            raise ValueError("Cluster embedding dimensions do not match the corpus")
        for c in clusters:
            ids = c["candidate_ids"]
            if len(ids) != len(set(ids)) or not set(ids) <= corpus.positions.keys():
                raise ValueError("Cluster artifact contains invalid candidate IDs")
        self.positions = defaultdict(list)
        for i, chunk in enumerate(corpus.index.rows):
            self.positions[chunk["source_id"]].append(i)

    @cached_property
    def network(self):
        return PassageNetwork(self.corpus.documents)

    @classmethod
    def build(
        cls, corpus, questions, count=12, depth=15, shortlist=80, unique_titles=False
    ):
        questions = list(dict.fromkeys(question.strip() for question in questions))
        if (
            not questions
            or any(not q for q in questions)
            or min(count, depth, shortlist) < 1
        ):
            raise ValueError(
                "Expected nonempty questions and positive clustering limits"
            )
        vectors = corpus.encoder.encode(questions, kind="query")
        centers, labels = fit_clusters(vectors, count)
        evidence = defaultdict(Counter)
        for question, label in zip(questions, labels, strict=True):
            docs, _ = corpus.retrieve(question, depth, unique_titles=unique_titles)
            for rank, doc in enumerate(docs, 1):
                evidence[int(label)][doc.id] += 1 / rank
        recipe = {
            "version": VERSION,
            "algorithm": TOPICS,
            "corpus_signature": value_hash(corpus.manifest),
            "training_signature": value_hash(questions),
            "training_questions": len(questions),
            "requested_clusters": count,
            "seed_depth": depth,
            "shortlist_limit": shortlist,
            "unique_titles": unique_titles,
        }
        clusters = []
        for i, center in enumerate(centers):
            votes = evidence[i]
            if not votes:
                continue
            ids = sorted(votes, key=lambda doc_id: (-votes[doc_id], doc_id))[:shortlist]
            signature = {"centroid": center.tolist(), "candidate_ids": ids}
            clusters.append(
                {
                    **signature,
                    "cluster_id": f"cluster-{i + 1:02d}",
                    "cluster_signature": value_hash(signature),
                    "training_members": int(np.sum(labels == i)),
                }
            )
        return cls(corpus, {**recipe, "clusters": clusters})

    def save(self, path):
        write_json(path, {"payload": self.payload, "sha256": value_hash(self.payload)})

    @classmethod
    def load(cls, corpus, path):
        bundle = json.loads(path.read_text())
        if value_hash(bundle["payload"]) != bundle["sha256"]:
            raise ValueError("Cluster artifact checksum mismatch")
        return cls(corpus, bundle["payload"])

    def rank(self, question, vector, candidate_ids):
        # BM25 corpus statistics are retained. Only these positions are scored.
        corpus = self.corpus
        indices = sorted({corpus.positions[doc_id] for doc_id in candidate_ids})
        docs = [corpus.documents[i] for i in indices]
        groups = [self.positions[doc.id] for doc in docs]
        offsets = np.cumsum([0, *(len(group) for group in groups[:-1])])
        positions = np.asarray([i for group in groups for i in group], dtype=np.int64)
        chunks = corpus.index.index.reconstruct_batch(positions)
        dense = np.maximum.reduceat(chunks @ vector, offsets)
        lexical = corpus.bm25.get_batch_scores(
            re.findall(r"\w+", question.casefold()), indices
        )
        scores = reciprocal_rank_fusion(np.asarray(dense), np.asarray(lexical))
        return tuple(docs[int(i)] for i in np.argsort(-scores, kind="stable"))

    def retrieve(
        self, question, count, *, expand=False, threshold=0.4, unique_titles=None
    ):
        started = perf_counter()
        if count < 1 or not 0 <= threshold <= 1:
            raise ValueError("Invalid cluster retrieval settings")
        unique = (
            self.payload["unique_titles"] if unique_titles is None else unique_titles
        )
        vector = unit_rows(self.corpus.encoder.encode([question], kind="query"))[0]
        similarities = self.centers @ vector
        order = np.argsort(-similarities, kind="stable")
        chosen = self.payload["clusters"][int(order[0])]
        similarity = float(similarities[order[0]])
        shortlist = chosen["candidate_ids"]
        diagnostics = {
            "mode": "cluster_graph" if expand else "cluster",
            "query_signature": value_hash(
                {"text": question, "embedding": self.corpus.encoder.identity}
            ),
            "cluster_id": chosen["cluster_id"],
            "cluster_signature": chosen["cluster_signature"],
            "cluster_similarity": similarity,
            "threshold": threshold,
            "prioritized_clusters": [
                self.payload["clusters"][int(i)]["cluster_id"] for i in order[:3]
            ],
            "shortlist_size": len(shortlist),
            "graph_additions": 0,
            "graph_candidates_returned": 0,
            "fallback_reason": None,
        }
        if similarity < threshold:
            diagnostics["fallback_reason"] = "weak_cluster_match"
        else:
            ranked = self.rank(question, vector, shortlist)
            if expand:
                added = self.network.neighbors(
                    [d.id for d in ranked[:5]], set(shortlist), 25
                )
                diagnostics["graph_additions"] = len(added)
                if added:
                    ranked = self.rank(question, vector, [*shortlist, *added])
            if unique:
                by_title = {}
                for doc in ranked:
                    by_title.setdefault(doc.title, doc)
                ranked = tuple(by_title.values())
            if len(ranked) >= min(count, len(self.corpus.documents)):
                selected = ranked[:count]
                diagnostics["graph_candidates_returned"] = sum(
                    d.id not in shortlist for d in selected
                )
            else:
                diagnostics["fallback_reason"] = "shortlist_too_small"
        if diagnostics["fallback_reason"] is not None:
            selected, _ = self.corpus.retrieve(question, count, unique_titles=unique)
        return selected, {
            **diagnostics,
            "requested": count,
            "returned": len(selected),
            "corpus_documents": len(self.corpus.documents),
            "candidate_ids": [d.id for d in selected],
            "seconds": perf_counter() - started,
        }
