"""Run and reconstruct the paired cluster-routing evaluation from compact records."""

import argparse
import importlib.metadata
import json
from dataclasses import replace
from pathlib import Path
from time import perf_counter

import numpy as np

from qrag.config import ExperimentConfig
from qrag.corpus import CorpusRetriever, corpus_id
from qrag.data import QueryInput, load_examples
from qrag.datasets import score_answer, score_evidence
from qrag.evaluation import paired_interval
from qrag.evidence import build_evidence, interaction_problem
from qrag.experiments.artifacts import file_hash, source_hash, value_hash, write_json
from qrag.models import LocalModels
from qrag.optimization import select_milp
from qrag.retrieval import ChunkEncoder, chunk_document
from qrag_extensions.cluster_retrieval import ClusterRetriever

CONFIG = Path("configs/extensions/cluster_retrieval_v1.json")


def answer_score(row, metric="answer_f1"):
    return row.get("metrics", {}).get(metric, 0.0)


def summary(records, manifest):
    config = manifest["config"]
    groups = {}
    for dataset in config["datasets"]:
        methods = {}
        by_method = {}
        for method in config["conditions"]:
            rows = [
                r for r in records if r["dataset"] == dataset and r["method"] == method
            ]
            question_ids = {r["question_id"] for r in rows}
            expected = set(manifest["datasets"][dataset]["evaluation_ids"])
            if question_ids != expected or len(rows) != len(expected):
                raise ValueError(
                    f"Incomplete or duplicated records in {dataset}/{method}"
                )
            by_method[method] = {r["question_id"]: answer_score(r) for r in rows}
            good = [r for r in rows if r["status"] == "success"]
            route = [r["routing"] for r in rows]
            gaps = [r["milp_gap"] for r in rows if r.get("milp_gap") is not None]
            methods[method] = {
                "questions": len(rows),
                "failures": len(rows) - len(good),
                "answer_f1": float(np.mean([answer_score(r) for r in rows])),
                "answer_em": float(
                    np.mean([answer_score(r, "answer_em") for r in rows])
                ),
                "candidate_support_recall": float(
                    np.mean([r["candidate_recall"] for r in rows])
                ),
                "selected_support_recall": float(
                    np.mean([r.get("selected_recall", 0.0) for r in rows])
                ),
                "retrieval_median_ms": float(
                    np.median([r["retrieval_ms"] for r in rows])
                ),
                "retrieval_p95_ms": float(
                    np.percentile([r["retrieval_ms"] for r in rows], 95)
                ),
                "before_generation_median_ms": float(
                    np.median([r["before_generation_ms"] for r in rows])
                ),
                "milp_median_ms_successful_only": float(
                    np.median([r["milp_ms"] for r in good])
                )
                if good
                else None,
                "milp_mean_relative_gap_available_only": float(np.mean(gaps))
                if gaps
                else None,
                "milp_gap_count": len(gaps),
                "milp_certified_fraction": sum(r["milp_optimal"] for r in good)
                / len(rows),
                "mean_pair_count": float(
                    np.mean([r["pair_count"] for r in rows if "pair_count" in r])
                )
                if any("pair_count" in r for r in rows)
                else None,
                "shortlist_routes": sum(
                    bool(p.get("cluster_id")) and not p.get("fallback_reason")
                    for p in route
                ),
                "fallbacks": sum(bool(p.get("fallback_reason")) for p in route),
                "graph_questions_with_added_candidates": sum(
                    p.get("graph_candidates_returned", 0) > 0 for p in route
                ),
            }
        groups[dataset] = {
            "methods": methods,
            "paired_f1_differences": {
                f"{a}_vs_{b}": paired_interval(by_method[a], by_method[b])
                for a, b in [
                    ("cluster25", "hybrid25"),
                    ("cluster_graph25", "hybrid25"),
                    ("cluster_graph25", "cluster25"),
                    ("hybrid25", "hybrid50"),
                    ("cluster_graph25", "hybrid50"),
                ]
            },
            "setup": {
                k: v
                for k, v in manifest["datasets"][dataset].items()
                if k.endswith("seconds")
                or k
                in {"source_documents", "retained_clusters", "usable_entity_postings"}
            },
        }
    return {"config": config, "datasets": groups, "records": len(records)}


def run(config, output):
    model_config = replace(
        ExperimentConfig(),
        device="cuda",
        generator_dtype="float16",
        seed=config["seed"],
    )
    model = LocalModels(model_config)
    model.prepare()
    encoder = ChunkEncoder(
        model.embedder,
        output / "embeddings.sqlite",
        model_config.embedding_model,
        model_config.embedding_revision,
    )
    records = []
    identity = {
        "config": config,
        "config_sha256": file_hash(CONFIG),
        "frozen_core_sha256": source_hash(),
        "extension_sha256": file_hash(Path("src/qrag_extensions/cluster_retrieval.py")),
        "runner_sha256": file_hash(Path(__file__)),
        "embedding_revision": model_config.embedding_revision,
        "generator_revision": model_config.generator_revision,
        "generator_dtype": model_config.generator_dtype,
        "device": model.device,
        "gpu": model.torch.cuda.get_device_name(0),
        "software": {
            p: importlib.metadata.version(p)
            for p in (
                "numpy",
                "scipy",
                "torch",
                "transformers",
                "faiss-cpu",
                "rank-bm25",
                "sentence-transformers",
            )
        },
        "latency_scope": "Model-ready and embedding-warm. Offline cluster and graph build separately timed. Rotated routing order, no overlapping inference jobs. Before-generation time includes the retrieval, features and solve stages of this runner.",
        "datasets": {},
    }
    try:
        splits = json.loads(Path("configs/splits/corpus_v1.json").read_text())[
            "datasets"
        ]
        for dataset in config["datasets"]:
            directory = Path("data/processed/research")
            dev_path = directory / f"{dataset}_development.json"
            eval_path = directory / f"{dataset}_evaluation.json"
            dev = load_examples(dev_path)[: config["development_questions"]]
            evaluation = load_examples(eval_path)[: config["evaluation_questions"]]
            corpus = CorpusRetriever(Path(".cache") / f"corpus_{dataset}", encoder)
            if corpus.manifest != splits[dataset]["corpus"] or any(
                file_hash(path) != splits[dataset]["inputs"][str(path)]
                for path in (dev_path, eval_path)
            ):
                raise ValueError(f"Frozen corpus or input split changed for {dataset}")
            # The graph and shortlist fit consume only source text and development questions.
            start = perf_counter()
            router = ClusterRetriever.build(
                corpus,
                [q.question for q, _ in dev],
                config["clusters"],
                config["training_retrieval_depth"],
                config["cluster_shortlist"],
                unique_titles=dataset == "hotpotqa",
            )
            fit_seconds = perf_counter() - start
            router.save(output / f"{dataset}_clusters.json")
            router = ClusterRetriever.load(corpus, output / f"{dataset}_clusters.json")
            start = perf_counter()
            graph = router.network
            graph_seconds = perf_counter() - start
            identity["datasets"][dataset] = {
                "development_sha256": file_hash(dev_path),
                "evaluation_sha256": file_hash(eval_path),
                "development_ids": [q.id for q, _ in dev],
                "evaluation_ids": [q.id for q, _ in evaluation],
                "corpus_signature": value_hash(corpus.manifest),
                "cluster_artifact_sha256": file_hash(
                    output / f"{dataset}_clusters.json"
                ),
                "source_documents": len(corpus.documents),
                "retained_clusters": len(router.payload["clusters"]),
                "usable_entity_postings": len(graph.postings),
                "offline_cluster_fit_seconds": fit_seconds,
                "offline_graph_build_seconds": graph_seconds,
            }
            assert set(identity["datasets"][dataset]["development_ids"]).isdisjoint(
                identity["datasets"][dataset]["evaluation_ids"]
            )
            encoder.encode([q.question for q, _ in evaluation], kind="query")
            for first in range(0, len(corpus.documents), 128):
                docs = corpus.documents[first : first + 128]
                encoder.encode(
                    [
                        c.embedding_text
                        for d in docs
                        for c in chunk_document(
                            d, encoder.tokenizer, encoder.max_tokens
                        )
                    ]
                )
            methods = list(config["conditions"])
            for offset, (original, labels) in enumerate(evaluation):
                labels = replace(
                    labels,
                    supporting_ids=frozenset(
                        corpus_id(d.title, d.text)
                        for d in original.documents
                        if d.id in labels.supporting_ids
                    ),
                )
                generations = {}
                shift = offset % len(methods)
                for method in methods[shift:] + methods[:shift]:
                    start = perf_counter()
                    count = config["conditions"][method]
                    if method.startswith("cluster"):
                        docs, routing = router.retrieve(
                            original.question,
                            count,
                            expand=method == "cluster_graph25",
                            threshold=config["route_threshold"],
                        )
                    else:
                        docs, routing = corpus.retrieve(
                            original.question,
                            count,
                            unique_titles=dataset == "hotpotqa",
                        )
                    row = {
                        "dataset": dataset,
                        "question_id": original.id,
                        "method": method,
                        "candidate_count": len(docs),
                        "retrieval_ms": routing["seconds"] * 1000,
                        "candidate_recall": score_evidence(docs, labels)[
                            "document_recall"
                        ],
                        "routing": {
                            k: v
                            for k, v in routing.items()
                            if k
                            in {
                                "cluster_id",
                                "cluster_similarity",
                                "fallback_reason",
                                "graph_additions",
                                "graph_candidates_returned",
                            }
                        },
                        "candidate_ids_sha256": value_hash([d.id for d in docs]),
                    }
                    try:
                        query = QueryInput(original.id, original.question, docs)
                        relevance, similarities, _ = encoder.score(query)
                        complementarity, _, _ = build_evidence(query, relevance)
                        problem = interaction_problem(
                            relevance,
                            similarities,
                            config["k"],
                            config["gamma"],
                            complementarity,
                            config["alpha"],
                            config["beta"],
                        )
                        selection = select_milp(problem, config["milp_seconds"])
                        row.update(
                            {
                                "pair_count": int(np.count_nonzero(problem.pairs)),
                                "milp_ms": selection.seconds * 1000,
                                "milp_optimal": selection.optimal,
                                "milp_gap": selection.relative_gap,
                                "solver_status": selection.status,
                            }
                        )
                        if selection.indices is None:
                            raise RuntimeError(
                                "MILP did not return a feasible selection"
                            )
                        problem.validate_selection(selection.indices)
                        selected = tuple(
                            sorted(
                                (docs[i] for i in selection.indices), key=lambda d: d.id
                            )
                        )
                        row["before_generation_ms"] = (perf_counter() - start) * 1000
                        key = tuple(d.id for d in selected)
                        reused = key in generations
                        if not reused:
                            generations[key] = model.generate(query, selected)["answer"]
                        row.update(
                            {
                                "status": "success",
                                "metrics": score_answer(generations[key], labels),
                                "selected_recall": score_evidence(selected, labels)[
                                    "document_recall"
                                ],
                                "selected_ids": key,
                                "generation_reused": reused,
                            }
                        )
                    except (ValueError, RuntimeError) as error:
                        row.update(
                            {
                                "status": "error",
                                "error_type": type(error).__name__,
                                "error": str(error),
                                "before_generation_ms": (perf_counter() - start) * 1000,
                            }
                        )
                    records.append(row)
                if (offset + 1) % 10 == 0:
                    print(dataset, offset + 1, "queries evaluated", flush=True)
                    write_json(
                        output / "partial.json",
                        {"manifest": identity, "records": records},
                    )
        assert all(r["candidate_recall"] is not None for r in records)
        result = summary(records, identity)
        write_json(
            output / "receipt.json",
            {"manifest": identity, "summary": result, "records": records},
        )
        print(json.dumps(result, indent=2), flush=True)
    finally:
        encoder.cache.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=Path("results/cluster_retrieval_v1")
    )
    parser.add_argument(
        "--verify",
        type=Path,
        help="Recalculate and compare the summary without model loading",
    )
    args = parser.parse_args()
    if args.verify:
        receipt = json.loads(args.verify.read_text())
        rebuilt = summary(receipt["records"], receipt["manifest"])
        if rebuilt != receipt["summary"]:
            raise ValueError("Saved summary does not reconstruct")
        print(f"Verified {rebuilt['records']} cluster retrieval records")
    else:
        run(json.loads(CONFIG.read_text()), args.output)


if __name__ == "__main__":
    main()
