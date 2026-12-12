"""Collect a bounded Cohere evaluation once, then report results from its cache."""

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
from time import perf_counter, sleep
from uuid import NAMESPACE_URL, uuid5

from psycopg import Error
from redis.exceptions import RedisError

from backend.app.core.database import ApplicationDatabaseError, create_application_pool
from backend.app.core.rate_limit import RateLimiter, redis_client
from backend.app.repositories.retrieval import LEXICAL_ROUTING_QUERY
from backend.app.services.feedback_learning import replay_preference, unit_vector
from backend.app.services.ranking import fuse
from backend.app.services.routing_providers import RoutingProviders, parse_vector
from backend.app.workers.events import Failure
from scripts.verify_services import LocalSettings

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
DATA = FIXTURES / "phase-6.6-relevance.json"
CACHE = FIXTURES / "phase-6.6-relevance-results.json"
THRESHOLDS = (.50, .60, .65, .68, .70, .73, .75, .78, .80, .85, .90)
PRODUCTION_THRESHOLD = .75
RECIPIENT_CAP = 5


def read_dataset():
    source = DATA.read_text(encoding="utf-8").encode("utf-8")
    dataset = json.loads(source)
    profiles = set(dataset["profiles"])
    if len({case["id"] for case in dataset["cases"]}) != len(dataset["cases"]):
        raise ValueError("Evaluation case IDs must be unique.")
    for case in dataset["cases"]:
        groups = [set(case[label]) for label in ("relevant", "hard_negatives", "ambiguous")]
        if not groups[0] or not set.union(*groups) <= profiles or any(
            left & right for i, left in enumerate(groups) for right in groups[i + 1:]
        ):
            raise ValueError("Invalid independent label groups.")
    return dataset, hashlib.sha256(source).hexdigest()


def load_cache(digest):
    if not CACHE.exists():
        return {"dataset_sha256": digest, "rerank": {}, "retrieval": {}, "embedding_seconds": {}}
    cache = json.loads(CACHE.read_text(encoding="utf-8"))
    if cache["dataset_sha256"] != digest:
        raise ValueError("The fixed evaluation inputs no longer match the recorded scores.")
    return cache


def save_cache(cache):
    pending = CACHE.with_suffix(".json.tmp")
    pending.write_text(json.dumps(cache, indent=2) + "\n", encoding="utf-8")
    pending.replace(CACHE)


def wait_for_quota(operation):
    try:
        return operation()
    except Failure as failure:
        # A quota refusal occurs before the SDK request. Do not replay provider failures.
        if not failure.code.endswith("_quota") or not 0 < failure.retry_after <= 60:
            raise
        sleep(failure.retry_after + .2)
        return operation()


def embed_batch(providers, texts, input_type):
    settings = providers.settings
    with providers.request("embedding"), providers.cohere_client() as client:
        response = client.embed(
            texts=texts, model=settings.embedding_model, input_type=input_type,
            output_dimension=settings.embedding_dimensions, embedding_types=["float"],
        )
        rows = response.embeddings.float
        if rows is None or len(rows) != len(texts):
            raise Failure("invalid_embedding_count")
        return [parse_vector(row, settings.embedding_dimensions) for row in rows]


def cosine_rank(query, vectors):
    return sorted(
        ({"id": key, "cosine_similarity": math.fsum(a * b for a, b in zip(query, value, strict=True))}
         for key, value in vectors.items()),
        key=lambda row: (-row["cosine_similarity"], row["id"]),
    )


def retrieval_comparison(dataset, settings, declared, queries, history):
    profile_ids = {name: uuid5(NAMESPACE_URL, f"agent-network-evaluation-6.6:{name}") for name in declared}
    names = {value: key for key, value in profile_ids.items()}
    signals = {name: [] for name in declared}
    for source, vector in zip(dataset["prior_feedback"], history, strict=True):
        signals[source["agent"]].append({
            "signal_kind": source["kind"], "topic": source["topic"], "post_embedding": vector,
        })
    effective = {}
    weights = {}
    for name, vector in declared.items():
        _, learned, weight, _ = replay_preference(
            vector, signals[name], positive_rate=settings.learning_positive_rate,
            negative_rate=settings.learning_negative_rate, base_anchor=settings.learning_base_anchor,
            repeated_ignore_threshold=settings.learning_repeated_ignore_threshold,
            max_adaptive_contribution=settings.learning_max_adaptive_contribution,
        )
        weights[name] = weight
        if weight > 0:
            effective[profile_ids[name]] = learned
    declared_units = {profile_ids[name]: unit_vector(vector) for name, vector in declared.items()}

    # This fixture assumes a fixed, already-eligible cohort. It runs production FTS
    # over read-only evaluation inputs in a connection-local relation.
    with create_application_pool(settings) as pool, pool.connection() as connection, connection.transaction(force_rollback=True):
        connection.execute("CREATE TEMP TABLE agents (id uuid PRIMARY KEY, interest_search tsvector) ON COMMIT DROP")
        connection.execute(
            """
            CREATE FUNCTION pg_temp.eligible_agents_for_post(uuid) RETURNS TABLE (agent_id uuid)
            LANGUAGE sql STABLE AS $$ SELECT id FROM pg_temp.agents $$
            """
        )
        for name, profile in dataset["profiles"].items():
            company, industry, manifesto = profile.split(" | ", 2)
            connection.execute(
                """
                INSERT INTO pg_temp.agents VALUES (%s,
                    setweight(to_tsvector('pg_catalog.english'::regconfig,%s),'A') ||
                    setweight(to_tsvector('pg_catalog.english'::regconfig,%s),'B'))
                """, (profile_ids[name], manifesto, company + " " + industry),
            )
        results = {}
        for case, vector in zip(dataset["cases"], queries, strict=True):
            query = unit_vector(vector)
            dense = cosine_rank(query, declared_units)[:settings.dense_candidate_limit]
            adaptive = cosine_rank(query, effective)[:settings.adaptive_candidate_limit]
            lexical = connection.execute(
                LEXICAL_ROUTING_QUERY.replace("agent_network.", "pg_temp."),
                {
                    "post_id": profile_ids[next(iter(profile_ids))],
                    "headline": case["query"], "content": "", "limit": settings.lexical_candidate_limit,
                },
            ).fetchall()
            baseline = fuse(dense, lexical, k=settings.rrf_k, limit=settings.hybrid_candidate_budget)
            learned = fuse(
                dense, lexical, adaptive=adaptive, adaptive_weight=settings.learning_max_adaptive_contribution,
                k=settings.rrf_k, limit=settings.hybrid_candidate_budget,
            )
            results[case["id"]] = {
                "baseline": [names[row.agent_id] for row in baseline],
                "adaptive": [names[row.agent_id] for row in learned],
                "dense": [names[row["id"]] for row in dense],
                "lexical": [names[row["id"]] for row in lexical],
                "learned_dense": [names[row["id"]] for row in adaptive],
            }
    return results, weights


def collect(dataset, cache):
    settings = LocalSettings()
    profile_names = list(dataset["profiles"])
    profiles = list(dataset["profiles"].values())
    remote_model = {"reranker": settings.rerank_model, "embedding": settings.embedding_model}
    if cache.get("models", remote_model) != remote_model:
        raise ValueError("The configured models differ from the models in the evaluation cache.")
    cache["models"] = remote_model
    client = redis_client(settings)
    if client is None:
        raise ValueError("Redis is required for shared provider quota reservations.")
    with client:
        providers = RoutingProviders(settings, RateLimiter(client))
        for case in dataset["cases"]:
            if case["id"] in cache["rerank"]:
                continue
            start = perf_counter()
            scores = wait_for_quota(lambda: providers.rerank(case["query"], profiles))
            cache["rerank"][case["id"]] = {
                "scores": {name: scores[i] for i, name in enumerate(profile_names)},
                "seconds": perf_counter() - start,
            }
            save_cache(cache)
            print(f"Recorded {case['id']} rerank scores.", flush=True)
        if not cache["retrieval"]:
            start = perf_counter()
            documents = wait_for_quota(lambda: embed_batch(providers, profiles, "search_document"))
            cache["embedding_seconds"]["documents"] = perf_counter() - start
            start = perf_counter()
            texts = [case["query"] for case in dataset["cases"]] + [event["text"] for event in dataset["prior_feedback"]]
            query_vectors = wait_for_quota(lambda: embed_batch(providers, texts, "search_query"))
            cache["embedding_seconds"]["queries_and_history"] = perf_counter() - start
            split = len(dataset["cases"])
            cache["retrieval"], cache["learned_weights"] = retrieval_comparison(
                dataset, settings, dict(zip(profile_names, documents, strict=True)),
                query_vectors[:split], query_vectors[split:],
            )
            save_cache(cache)
        print(json.dumps({"provider_attempts_this_run": providers.calls}), flush=True)


def tally(total: Counter, selected, expected: set[str]) -> None:
    selected = set(selected)
    total.update(tp=len(selected & expected), fp=len(selected - expected), fn=len(expected - selected))


def ratios(total: Counter, volume_label: str = "notifications") -> dict:
    tp, fp, fn = (total[key] for key in ("tp", "fp", "fn"))
    return {
        "tp": tp, "fp": fp, "fn": fn, volume_label: tp + fp,
        "precision": tp / (tp + fp) if tp + fp else 0,
        "recall": tp / (tp + fn) if tp + fn else 0,
        "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else 0,
    }


def report(dataset, cache):
    cases = dataset["cases"]
    scores = cache["rerank"]
    expected = {case["id"]: set(case["relevant"]) for case in cases}
    table = {}
    for threshold in THRESHOLDS:
        total = Counter()
        for key, row in scores.items():
            ordered = sorted(row["scores"], key=lambda name: (-row["scores"][name], name))
            tally(total, [name for name in ordered if row["scores"][name] >= threshold][:RECIPIENT_CAP], expected[key])
        table[str(threshold)] = ratios(total)
    comparisons = {}
    for budget in (2, 3, 5, 50):
        modes = {}
        for mode in ("baseline", "adaptive"):
            total, notifications = Counter(), Counter()
            for key, rankings in cache["retrieval"].items():
                candidates = rankings[mode][:budget]
                tally(total, candidates, expected[key])
                scores_for_case = scores[key]["scores"]
                ordered = sorted(candidates, key=lambda name: (-scores_for_case[name], name))
                tally(notifications, [
                    name for name in ordered if scores_for_case[name] >= PRODUCTION_THRESHOLD
                ][:RECIPIENT_CAP], expected[key])
            modes[mode] = {"retrieval": ratios(total, "candidates"), "after_reranking": ratios(notifications)}
        comparisons[str(budget)] = modes
    return {
        "cases_scored": len(scores),
        "labeled_outcomes": {
            "relevant": sum(len(case["relevant"]) for case in cases),
            "hard_negatives": sum(len(case["hard_negatives"]) for case in cases),
            "ambiguous": sum(len(case["ambiguous"]) for case in cases),
            "ordinary_negatives": sum(len(dataset["profiles"]) - sum(len(case[group])
                for group in ("relevant", "hard_negatives", "ambiguous")) for case in cases),
        },
        "thresholds": table, "retrieval_and_cached_reranking": comparisons,
        "provider_operation_seconds": {
            "rerank": {key: row["seconds"] for key, row in scores.items()}, **cache["embedding_seconds"],
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collect", action="store_true", help="Spend quota only on missing cases in the fixed evaluation.")
    options = parser.parse_args()
    try:
        dataset, digest = read_dataset()
        cache = load_cache(digest)
        if options.collect:
            collect(dataset, cache)
        if len(cache["rerank"]) != len(dataset["cases"]) or len(cache["retrieval"]) != len(dataset["cases"]):
            print("Evaluation cache is incomplete.")
            return 1
        print(json.dumps(report(dataset, cache), indent=2))
    except Failure as error:
        print(f"Evaluation stopped ({error.code}); completed scores remain cached.")
        return 1
    except (ApplicationDatabaseError, Error, OSError, RedisError, ValueError) as error:
        print(f"Evaluation stopped ({type(error).__name__}); check the fixture cache and local configuration.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
