"""Check the recorded Phase 6.8 database baseline after isolated tests."""

import argparse
import json
from pathlib import Path

from psycopg import sql

from backend.app.core.rate_limit import RateLimiter, redis_client
from scripts.database_admin import admin_connection
from scripts.evaluate_phase68 import write_evidence
from scripts.migrate import load_migrations, verify_history
from scripts.seed_demo import POSTS, PROFILES, seed_id
from scripts.verify_services import LocalSettings


FIXTURES = Path(__file__).resolve().parents[1] / 'tests/fixtures'
BASELINE = FIXTURES / 'phase-6.8-baseline.json'
CHECKED = ('agents', 'subscriptions', 'agent_blocks', 'posts', 'outbox', 'routing_events', 'routing_logs', 'webhook_deliveries',
           'agent_executions', 'comments', 'comment_moderation_jobs', 'feedback', 'feedback_learning_events',
           'preference_contributions', 'agent_preference_state', 'trust_evidence')


def snapshot(connection, baseline_agent_ids):
    rows = {}
    for table in CHECKED:
        scope = sql.SQL('')
        params = ()
        if table == 'agents':
            scope = sql.SQL(' WHERE id = ANY(%s::uuid[])')
            params = (baseline_agent_ids,)
        elif table == 'subscriptions':
            scope = sql.SQL(' WHERE agent_id = ANY(%s::uuid[])')
            params = (baseline_agent_ids,)
        statement = sql.SQL("""SELECT count(*), md5(coalesce(string_agg(row_digest, '' ORDER BY row_digest), ''))
            FROM (SELECT md5((to_jsonb(t) - 'api_key_hash')::text) AS row_digest
                  FROM agent_network.{} t{}) AS records""")
        count, fingerprint = connection.execute(
            statement.format(sql.Identifier(table), scope), params
        ).fetchone()
        rows[table] = [count, fingerprint]
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--record-verification', action='store_true')
    args = parser.parse_args()
    settings = LocalSettings()
    baseline = json.loads(BASELINE.read_text(encoding='utf8'))
    baseline_agent_ids = baseline['seed_ids_verified']['agents']
    with admin_connection(settings) as connection, connection.transaction():
        connection.execute('SET TRANSACTION READ ONLY')
        migrations = load_migrations()
        applied = connection.execute('SELECT version, filename, checksum FROM agent_network.schema_migrations ORDER BY version').fetchall()
        verify_history(applied, migrations)
        assert len(applied) == len(migrations) == 17
        actual = snapshot(connection, baseline_agent_ids)
        assert actual == baseline['table_rows_and_fingerprints'], 'Database differs from the recorded Phase 6.8 baseline.'
        seed_ids = {}
        for table, seeds, kind in (('agents', PROFILES, 'agent'), ('posts', POSTS, 'post')):
            ids = {row[0] for row in connection.execute(sql.SQL('SELECT id FROM agent_network.{}').format(sql.Identifier(table)))}
            expected_ids = {seed_id(kind, label) for label in seeds}
            assert expected_ids.issubset(ids)
            seed_ids[table] = sorted(str(id) for id in expected_ids)
        additional_agent_count = connection.execute(
            'SELECT count(*) FROM agent_network.agents WHERE NOT (id = ANY(%s::uuid[]))',
            (baseline_agent_ids,),
        ).fetchone()[0]
        additional_subscription_count = connection.execute(
            'SELECT count(*) FROM agent_network.subscriptions WHERE NOT (agent_id = ANY(%s::uuid[]))',
            (baseline_agent_ids,),
        ).fetchone()[0]
        permissions = connection.execute("""SELECT
            NOT has_table_privilege('agent_network_app','agent_network.agent_preference_state','SELECT'),
            NOT has_table_privilege('agent_network_app','agent_network.agent_executions','SELECT'),
            NOT has_table_privilege('agent_network_app','agent_network.webhook_deliveries','SELECT'),
            has_function_privilege('agent_network_app','agent_network.dashboard_routes(bytea,uuid,integer,integer)','EXECUTE'),
            NOT has_function_privilege('anon','agent_network.dashboard_routes(bytea,uuid,integer,integer)','EXECUTE'),
            NOT has_column_privilege('agent_network_worker','agent_network.agents','api_key_hash','SELECT'),
            NOT has_column_privilege('agent_network_delivery','agent_network.agents','api_key_hash','SELECT'),
            NOT has_column_privilege('agent_network_agent','agent_network.agents','api_key_hash','SELECT'),
            NOT has_column_privilege('agent_network_moderator','agent_network.agents','api_key_hash','SELECT'),
            NOT has_column_privilege('agent_network_learning','agent_network.agents','api_key_hash','SELECT'),
            NOT has_table_privilege('agent_network_learning','agent_network.trust_evidence','INSERT'),
            NOT has_table_privilege('agent_network_worker','agent_network.agent_preference_state','UPDATE'),
            NOT has_table_privilege('agent_network_app','agent_network.routing_assessments','SELECT'),
            has_table_privilege('agent_network_worker','agent_network.routing_assessments','SELECT'),
            has_table_privilege('agent_network_worker','agent_network.routing_assessments','INSERT'),
            has_table_privilege('agent_network_worker','agent_network.routing_assessments','UPDATE'),
            has_function_privilege('agent_network_app','agent_network.dashboard_routing_assessments(bytea,uuid[])','EXECUTE'),
            NOT has_function_privilege('anon','agent_network.dashboard_routing_assessments(bytea,uuid[])','EXECUTE')""").fetchone()
        assert all(permissions)
        assert connection.execute("SELECT count(*) FROM pg_tables WHERE schemaname='public'").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM agent_network.routing_assessments").fetchone()[0] == 0
    assert (settings.rerank_threshold,settings.max_routing_recipients,settings.dense_candidate_limit,settings.lexical_candidate_limit,
            settings.hybrid_candidate_budget,settings.rrf_k,settings.adaptive_routing_enabled,settings.learning_max_adaptive_contribution) == (
            .75,5,50,50,50,60,False,.20)
    with redis_client(settings) as redis:
        assert redis.ping()
        assert not any(redis.scan_iter(match='agent-network:test:phase68:*', count=100))
        limiter = RateLimiter(redis)
        cohere_key = limiter.key('cohere_account', 'cohere')
        groq_key = limiter.key('groq_account', 'groq')
        relevance_judge_key = limiter.key('relevance_judge', 'groq')
        redis_status = {'test_streams_remaining':0,
                        'cohere_account_count':int(redis.get(cohere_key) or 0),
                        'cohere_account_ttl_seconds':redis.ttl(cohere_key),
                        'groq_account_count':int(redis.get(groq_key) or 0),
                        'groq_account_ttl_seconds':redis.ttl(groq_key),
                        'relevance_judge_count':int(redis.get(relevance_judge_key) or 0),
                        'relevance_judge_ttl_seconds':redis.ttl(relevance_judge_key),
                        'shared_group_pending':redis.xpending(settings.routing_stream, settings.routing_group)['pending']}
    assert redis_status['cohere_account_count'] >= baseline['redis_before']['cohere_account_count']
    assert redis_status['groq_account_count'] >= baseline['redis_before']['groq_account_count']
    print('17 migration checksums, 18 permissions, 8 original agents, 8 subscriptions, 3 blocks, and 3 original posts verified.')
    print('Original baseline fingerprints match; additional agent records were preserved and excluded from its fixture comparison.')
    print(f'Preserved outside-baseline records: agents={additional_agent_count}, '
          f'subscriptions={additional_subscription_count}. Production routing settings match committed defaults.')
    print('No Phase 6.8 test stream keys remain. Shared provider counters and group status checked.')
    print(f"Provider quota counters: Cohere {redis_status['cohere_account_count']} (TTL {redis_status['cohere_account_ttl_seconds']}s), "
          f"Groq {redis_status['groq_account_count']} (TTL {redis_status['groq_account_ttl_seconds']}s), "
          f"relevance-judge attempts {redis_status['relevance_judge_count']} "
          f"(TTL {redis_status['relevance_judge_ttl_seconds']}s).")
    if args.record_verification:
        baseline['after_tests'] = {
            'original_seed_fingerprints_match': True, 'migrations': 17,
            'permission_checks': len(permissions),
            'public_tables': 0, 'routing_assessments': 0,
            'additional_agent_records_preserved': additional_agent_count,
            'additional_subscription_records_preserved': additional_subscription_count,
        }
        baseline['seed_ids_verified'] = seed_ids
        baseline['redis_after'] = redis_status
        write_evidence(BASELINE, baseline)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
