"""Run a bounded held-out evaluation and reuse the recorded results offline."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter
from uuid import NAMESPACE_URL, uuid5

from pgvector import Vector

from backend.app.core.database import create_worker_pool
from backend.app.core.rate_limit import RateLimiter, redis_client
from backend.app.repositories.retrieval import DENSE_QUERY, LEXICAL_ROUTING_QUERY
from backend.app.services.ranking import fuse
from backend.app.services.routing_providers import RoutingProviders
from backend.app.services.routing_text import post_query, recipient_document
from backend.app.workers.events import Failure
from scripts.evaluate_adaptive_routing import embed_batch, wait_for_quota
from scripts.verify_services import LocalSettings

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / 'tests/fixtures/phase-6.8-holdout.json'
RESULTS = DATASET.with_name('phase-6.8-holdout-results.json')
THRESHOLDS = (.40, .45, .50, .55, .60, .65, .70, .75, .80)
MAX_REQUESTS = 14
RECIPIENT_CAP = 5


def write_evidence(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    temporary.replace(path)


def load_dataset():
    original = DATASET.read_text(encoding='utf8')
    data = json.loads(original)
    profiles = {name: dict(zip(('company_name', 'industry_category', 'interest_manifesto'), values, strict=True))
                for name, values in data['profiles'].items()}
    cases = data['cases']
    if not 1 <= len(cases) <= MAX_REQUESTS or len({case['id'] for case in cases}) != len(cases):
        raise ValueError('Evaluation case count or case IDs are invalid.')
    for case in cases:
        groups = [set(case[key]) for key in ('relevant', 'hard', 'ambiguous', 'ineligible')]
        if not set.union(*groups) <= profiles.keys() or sum(map(len, groups)) != len(set.union(*groups)):
            raise ValueError('Held-out labels overlap or reference an unknown profile.')
    return cases, profiles, sha256(original.encode()).hexdigest()


def fixture_id(label):
    return uuid5(NAMESPACE_URL, f'agent-network-phase68/{label}')


def retrieval_order(pool, settings, cases, profiles, documents, vectors):
    ids = {key: fixture_id(key) for key in profiles}
    labels = {value: key for key, value in ids.items()}
    with pool.connection() as connection, connection.transaction(force_rollback=True):
        connection.execute("""CREATE TEMP TABLE agents (id uuid PRIMARY KEY, interest_embedding extensions.vector(1536), interest_search tsvector) ON COMMIT DROP""")
        connection.execute('CREATE TEMP TABLE permitted (post_id uuid, agent_id uuid) ON COMMIT DROP')
        connection.execute('CREATE FUNCTION pg_temp.eligible_agents_for_post(uuid) RETURNS TABLE (agent_id uuid) LANGUAGE sql STABLE AS $$ SELECT permitted.agent_id FROM pg_temp.permitted WHERE post_id = $1 $$')
        with connection.cursor() as cursor:
            cursor.executemany("""INSERT INTO pg_temp.agents VALUES (%s,%s,
                setweight(to_tsvector('pg_catalog.english',%s),'A') || setweight(to_tsvector('pg_catalog.english',%s),'B'))""",
                [(ids[key], Vector(vector), profile['interest_manifesto'], profile['company_name'] + ' ' + profile['industry_category'])
                 for (key, profile), vector in zip(profiles.items(), documents, strict=True)])
            cursor.executemany('INSERT INTO pg_temp.permitted VALUES (%s,%s)',
                [(fixture_id(case['id']), value) for case in cases for key, value in ids.items() if key not in case['ineligible']])
        result = {}
        for case, vector in zip(cases, vectors, strict=True):
            post = fixture_id(case['id'])
            dense = connection.execute(DENSE_QUERY.replace('agent_network.', 'pg_temp.'),
                {'post_id': post, 'embedding': Vector(vector), 'limit': settings.dense_candidate_limit}).fetchall()
            dense.sort(key=lambda row: (row['cosine_distance'], row['id']))
            lexical = connection.execute(LEXICAL_ROUTING_QUERY.replace('agent_network.', 'pg_temp.'), {'post_id': post,
                'headline': f"{case['title']} {case['topic']}", 'content': case['content'], 'limit': settings.lexical_candidate_limit}).fetchall()
            fused = fuse(dense, lexical, limit=settings.hybrid_candidate_budget, k=settings.rrf_k)
            result[case['id']] = {'dense': [labels[row['id']] for row in dense], 'lexical': [labels[row['id']] for row in lexical],
                                  'fused': [labels[row.agent_id] for row in fused]}
            assert set(result[case['id']]['fused']) == set(profiles) - case['ineligible'].keys()
        return result


def collect(cases, profiles, cache):
    settings = LocalSettings()
    models = {'rerank': settings.rerank_model, 'embed': settings.embedding_model, 'dimensions': settings.embedding_dimensions}
    if cache.get('models', models) != models:
        raise ValueError('Configured models differ from existing evidence.')
    cache['models'] = models
    with redis_client(settings) as redis:
        provider = RoutingProviders(settings, RateLimiter(redis))
        try:
            if not cache.get('retrieval'):
                inputs = [recipient_document(profile) for profile in profiles.values()]
                documents = wait_for_quota(lambda: embed_batch(provider, inputs, 'search_document'))
                vectors = wait_for_quota(lambda: embed_batch(provider, [post_query(case) for case in cases], 'search_query'))
                with create_worker_pool(settings) as pool:
                    cache['retrieval'] = retrieval_order(pool, settings, cases, profiles, documents, vectors)
                write_evidence(RESULTS, cache)
            for case in cases:
                key = case['id']
                if key in cache['scores']:
                    continue
                ids = cache['retrieval'][key]['fused']
                start = perf_counter()
                output = wait_for_quota(lambda: provider.rerank(post_query(case), [recipient_document(profiles[agent]) for agent in ids]))
                cache['scores'][key] = {'values': {agent: output[i] for i, agent in enumerate(ids)},
                                       'operation_seconds': round(perf_counter() - start, 3)}
                write_evidence(RESULTS, cache)
                print(f'Recorded {key}', flush=True)
        finally:
            cache['requests'] = dict(Counter(cache.get('requests', {})) + Counter(provider.calls))
            write_evidence(RESULTS, cache)
            print('Requests this run', provider.calls, flush=True)


def summarize(cases, profiles, cache):
    comparisons = {}
    for threshold in THRESHOLDS:
        counts = Counter(dict.fromkeys(('tp', 'fp', 'fn', 'hard_fp', 'ambiguous_notifications', 'notifications'), 0))
        scenarios = {}
        for case in cases:
            key = case['id']
            if key not in cache['scores']:
                continue
            raw = cache['scores'][key]['values']
            picked = [name for name, score in sorted(raw.items(), key=lambda pair: (-pair[1], fixture_id(pair[0]))) if score >= threshold][:RECIPIENT_CAP]
            selected, relevant = set(picked), set(case['relevant'])
            false_positive = selected - relevant - set(case['ambiguous'])
            missed = relevant - selected
            counts.update(tp=len(selected & relevant), fp=len(false_positive), fn=len(missed),
                          hard_fp=len(false_positive & set(case['hard'])), ambiguous_notifications=len(selected & set(case['ambiguous'])), notifications=len(selected))
            scenarios[key] = {'selected': picked, 'false_positives': sorted(false_positive), 'false_negatives': sorted(missed)}
        tp, fp, fn = (counts[key] for key in ('tp', 'fp', 'fn'))
        comparisons[f'{threshold:.2f}'] = {**counts, 'precision': tp/(tp+fp) if tp+fp else 0,
            'recall': tp/(tp+fn) if tp+fn else 0, 'f1': 2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else 0, 'scenarios': scenarios}
    return {
        'cases_scored': len(cache['scores']), 'cases_total': len(cases), 'profile_count': len(profiles),
        'label_counts': {key: sum(len(case[key]) for case in cases) for key in ('relevant','hard','ambiguous','ineligible')},
        'coverage': {source: sum(len(set(case['relevant']) & set(cache.get('retrieval', {}).get(case['id'], {}).get(source, [])))
                                for case in cases) for source in ('dense', 'lexical', 'fused')},
        'thresholds': comparisons, 'requests': cache.get('requests', {}),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--collect', action='store_true', help='Collect only missing evidence with the shared provider quotas.')
    args = parser.parse_args()
    cases, profiles, digest = load_dataset()
    cache = json.loads(RESULTS.read_text(encoding='utf8')) if RESULTS.exists() else {'dataset_sha256': digest, 'scores': {}}
    if cache['dataset_sha256'] != digest:
        parser.error('Source labels differ from the recorded evidence.')
    try:
        if args.collect:
            collect(cases, profiles, cache)
    except Failure as error:
        print(f'Provider collection stopped ({error.code}). Recorded cases remain available.')
        return 1
    report = summarize(cases, profiles, cache)
    if args.collect:
        cache['report'] = report
        write_evidence(RESULTS, cache)
    print(json.dumps({**report, 'thresholds': {key: {k: v for k, v in value.items() if k != 'scenarios'}
                                                for key, value in report['thresholds'].items()}}, indent=2))
    return 0 if report['cases_scored'] == len(cases) else 1


if __name__ == '__main__':
    raise SystemExit(main())
