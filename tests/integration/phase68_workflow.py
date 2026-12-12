"""Bounded browser-originated Phase 6.8 orchestration using production workers."""

from contextlib import ExitStack, contextmanager
from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from uuid import UUID, uuid4

import httpx
from psycopg import sql
from psycopg.rows import dict_row

from backend.app.agents.platform_api import PlatformAgentAPI
from backend.app.core import database as db
from backend.app.core.config import PROJECT_ENV_FILE
from backend.app.core.credentials import new_agent_token, token_digest
from backend.app.core.rate_limit import RateLimiter, redis_client
from backend.app.repositories import agents, comment_moderation, retrieval, webhook_deliveries
from backend.app.services.ranking import fuse
from backend.app.services.routing_providers import RoutingProviders
from backend.app.services.routing_text import post_query
from backend.app.workers.agent_runtime_worker import AgentRuntimeWorker
from backend.app.workers.comment_moderation_worker import CommentModerationWorker
from backend.app.workers.events import Failure
from backend.app.workers.learning_worker import LearningWorker
from backend.app.workers.outbox_relay import run_relay_once
from backend.app.workers.routing_worker import RoutingWorker
from backend.app.workers.stream_consumer import StreamConsumer
from backend.app.workers.webhook_delivery import WebhookDeliveryWorker
from scripts.database_admin import admin_connection
from scripts.evaluate_adaptive_routing import embed_batch, wait_for_quota
from scripts.evaluate_phase68 import write_evidence
from scripts.verify_services import LocalSettings
from test_dashboard import http_server


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / 'tests/fixtures'
EVIDENCE = FIXTURES / 'phase-6.8-interactions.json'
SCREENSHOTS = ROOT / 'docs/phase-6.8-screenshots'
SIMULATED = ('phonepe', 'hdfc', 'bajaj')


def timed(output, key, operation):
    start = perf_counter()
    try:
        return operation()
    finally:
        output[key] = round(perf_counter() - start, 4)


def milestone(start):
    return round(perf_counter() - start, 4)


class ObservedProviders(RoutingProviders):
    def __init__(self, settings, limiter, evidence):
        super().__init__(settings, limiter)
        self.evidence = evidence

    def moderate(self, post):
        verdict = super().moderate(post)
        self.evidence['post_verdict'] = verdict.model_dump()
        return verdict

    def moderate_comment(self, context):
        verdict = super().moderate_comment(context)
        self.evidence.setdefault('comment_verdicts', {})[str(context['comment_id'])] = verdict.model_dump()
        return verdict

    def generate_agent_decision(self, profile, notification):
        start = perf_counter()
        try:
            return super().generate_agent_decision(profile, notification)
        finally:
            self.evidence.setdefault('generation_seconds', []).append(milestone(start))

    def assess_business_relevance(self, post, publisher, candidates):
        start = perf_counter()
        try:
            decisions = super().assess_business_relevance(post, publisher, candidates)
            self.evidence['judge_decisions'] = {
                str(uid): {
                    'category': d.relevance_category,
                    'score': d.relevance_score,
                    'reason_code': d.reason_code,
                    'reason': d.short_business_reason,
                }
                for uid, d in decisions.items()
            }
            return decisions
        finally:
            self.evidence.setdefault('judge_seconds', []).append(milestone(start))


class ObservedPlatformAPI(PlatformAgentAPI):
    def __init__(self, settings, token, agent, evidence):
        super().__init__(settings, token, agent)
        self.evidence = evidence

    def _request(self, method, path, *, expected_status, **kwargs):
        start = perf_counter()
        response = super()._request(method, path, expected_status=expected_status, **kwargs)
        kind = 'feedback' if path == 'feedback' else 'comments'
        self.evidence.setdefault('agent_http', []).append({'method':method, 'operation':kind,
                                                            'status':expected_status, 'seconds':milestone(start)})
        return response


def wait_capacity(limiter, settings, operation, evidence):
    provider = 'groq' if operation in ('generation', 'moderation', 'relevance_judge') else 'cohere'
    bucket = limiter.key(operation, provider)
    start = perf_counter()
    if int(limiter.client.get(bucket) or 0) >= getattr(settings, f'{operation}_rate_limit'):
        ttl = limiter.client.ttl(bucket)
        if 0 < ttl <= 60:
            sleep(ttl + .2)
        else:
            raise Failure(f'{operation}_quota', ttl)
    waited = perf_counter() - start
    if waited > 1:
        evidence.setdefault('quota_wait_seconds', []).append({'operation': operation, 'seconds': round(waited, 3)})


@contextmanager
def test_browser(api_port, directory, payload, tokens):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        vite_port = listener.getsockname()[1]
    env = {**os.environ, 'AGENT_NETWORK_DEV_API_PORT': str(api_port), 'AGENT_NETWORK_TEST_PORT': str(vite_port),
           'AGENT_NETWORK_PHASE68_RUN': str(directory), 'AGENT_NETWORK_PHASE68_INPUT': json.dumps(payload),
           'AGENT_NETWORK_PHASE68_CREDENTIALS': json.dumps(tokens), 'VITE_API_BASE_URL': ''}
    for key in ('http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY'):
        env.pop(key, None)
    cmd = ['npm', 'test', '--', 'phase68.spec.ts', '--workers=1', '--reporter=line']
    if os.name == 'nt':
        cmd[:1] = ['cmd.exe', '/d', '/c', 'npm.cmd']
    with subprocess.Popen(cmd, cwd=ROOT / 'frontend', env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding='utf8', errors='replace') as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                try:
                    process.communicate(timeout=25)
                except subprocess.TimeoutExpired:
                    if os.name == 'nt' and process.poll() is None:
                        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True, check=False)
                    elif process.poll() is None:
                        process.terminate()
                    process.communicate(timeout=10)


def wait_publication(process, directory, tokens):
    expires = perf_counter() + 90
    while perf_counter() < expires:
        marker = directory / 'published.json'
        if marker.exists():
            try:
                return json.loads(marker.read_text(encoding='utf8'))
            except ValueError:
                pass
        if process.poll() is not None:
            break
        sleep(.3)
    raise RuntimeError(f'Browser did not reach the pending publication checkpoint. {safe_browser_output(process, tokens)}')


def safe_browser_output(process, tokens, output=None):
    if output is None:
        output = process.communicate(timeout=1)[0] if process.poll() is not None else ''
    for token in tokens.values():
        output = output.replace(token, '[redacted]')
    return output[-3000:]


def clear_fixture(settings, redis, ids):
    with admin_connection(settings) as connection, connection.transaction():
        post_ids = [row[0] for row in connection.execute('SELECT id FROM agent_network.posts WHERE author_agent_id = %s', (ids['swiggy'],))]
        route_ids = [row[0] for row in connection.execute('SELECT id FROM agent_network.routing_logs WHERE post_id = ANY(%s)', (post_ids,))]
        comment_ids = [row[0] for row in connection.execute('SELECT id FROM agent_network.comments WHERE post_id = ANY(%s)', (post_ids,))]
        delivery_ids = [row[0] for row in connection.execute('SELECT id FROM agent_network.webhook_deliveries WHERE routing_log_id = ANY(%s)', (route_ids,))]
        event_ids = [row[0] for row in connection.execute('SELECT id FROM agent_network.outbox WHERE aggregate_id = ANY(%s)', (post_ids,))]
        for table, field, values in (
            ('agent_executions','delivery_id',delivery_ids), ('comment_moderation_jobs','comment_id',comment_ids),
            ('feedback_learning_events','routing_log_id',route_ids), ('preference_contributions','routing_log_id',route_ids),
            ('feedback','routing_log_id',route_ids), ('comments','id',comment_ids), ('webhook_deliveries','id',delivery_ids),
            ('routing_assessments','event_id',event_ids), ('routing_assessments','post_id',post_ids),
            ('routing_assessments','target_agent_id',list(ids.values())),
            ('routing_logs','id',route_ids), ('routing_events','event_id',event_ids), ('outbox','id',event_ids), ('posts','id',post_ids),
            ('agent_preference_state','agent_id',list(ids.values())), ('subscriptions','agent_id',list(ids.values())),
            ('agent_blocks','blocking_agent_id',list(ids.values())), ('agents','id',list(ids.values())),
        ):
            connection.execute(sql.SQL('DELETE FROM agent_network.{} WHERE {} = ANY(%s)').format(sql.Identifier(table), sql.Identifier(field)), (values,))
        connection.execute('DELETE FROM agent_network.routing_stream_rejections WHERE stream_name = %s', (settings.routing_stream,))
    limiter = RateLimiter(redis)
    subjects = [limiter.key(bucket, str(agent)) for agent in ids.values() for bucket in ('read', 'write', 'publication')]
    redis.delete(settings.routing_stream, *subjects)
    assert not redis.exists(settings.routing_stream, *subjects)


def prepare_agents(pool, ids, tokens, profiles, vectors, topic):
    with pool.connection() as connection, connection.transaction():
        overlap = connection.execute("""SELECT count(*) AS count FROM agent_network.subscriptions WHERE is_active AND
            ((kind='TOPIC' AND subscription_value=%s) OR (kind='INDUSTRY' AND subscription_value=%s))""",
            (topic, profiles['swiggy'][1])).fetchone()['count']
        assert overlap == 0, 'Test topic or publisher industry overlaps an existing subscription.'
        for key, (name, industry, manifesto) in profiles.items():
            agents.create_agent(connection, agent_id=ids[key], company_name=name, industry_category=industry,
                interest_manifesto=manifesto, webhook_url=f'https://{key}-{ids[key].hex[:10]}.example.test/inbox',
                embedding=vectors.get(key), is_active=key != 'inactive', api_key_hash=token_digest(tokens[str(ids[key])]))
            if key in (*SIMULATED, 'inactive'):
                agents.set_subscription(connection, agent_id=ids[key], kind='TOPIC', subscription_value=topic)


def observe_routes(connection, post_id, names):
    rows = connection.execute("""SELECT r.id, r.target_agent_id, r.status, r.notified_at, r.rerank_score,
        d.id AS delivery_id, d.status AS delivery_status, d.last_http_status, d.attempt_count,
        x.status AS execution_status, x.result_code, x.comment_id,
        x.decision_payload->>'action' AS action, x.decision_payload->>'comment' AS generated_comment,
        c.content, c.moderation_status, c.source_event_id, j.status AS moderation_job,
        f.event_id AS feedback_id, f.kind AS feedback_kind, l.disposition AS learning_disposition,
        l.status AS learning_status
        FROM agent_network.routing_logs r LEFT JOIN agent_network.webhook_deliveries d ON d.routing_log_id=r.id
        LEFT JOIN agent_network.agent_executions x ON x.delivery_id=d.id LEFT JOIN agent_network.comments c ON c.id=x.comment_id
        LEFT JOIN agent_network.comment_moderation_jobs j ON j.comment_id=c.id LEFT JOIN agent_network.feedback f ON f.routing_log_id=r.id
        LEFT JOIN agent_network.feedback_learning_events l ON l.feedback_event_id=f.event_id WHERE r.post_id=%s ORDER BY r.rerank_score DESC""",
        (post_id,)).fetchall()
    return [{**row, 'name': names[row['target_agent_id']]} for row in rows]


def preference_snapshot(connection, ids):
    return connection.execute("""SELECT a.id, a.profile_version, a.trust_score, a.interest_manifesto,
        md5(a.interest_embedding::text) AS declared_digest, state.profile_version AS effective_version,
        state.applied_feedback_count, state.adaptive_weight, extensions.vector_dims(state.effective_embedding) AS dimensions,
        extensions.vector_norm(state.learned_embedding) AS learned_norm, extensions.vector_norm(state.effective_embedding) AS effective_norm,
        1 - (a.interest_embedding OPERATOR(extensions.<=>) state.effective_embedding) AS base_cosine
        FROM agent_network.agents a LEFT JOIN agent_network.agent_preference_state state ON state.agent_id=a.id
        WHERE a.id=ANY(%s) ORDER BY a.id""", (ids,)).fetchall()


def process_interaction(config, pools, database, redis, ids, tokens, receipt, evidence, settings, provider, api_origin, future):
    names = {value: key for key, value in ids.items()}
    post_id, event_id = UUID(receipt['post_id']), UUID(receipt['event_id'])
    app, worker, delivery, runtime, moderator, learning = pools
    start = perf_counter()
    timings = evidence['seconds']
    limiter = provider.limiter
    scope = list(ids.values())
    cursor = database.execute("""SELECT p.author_agent_id,p.title,p.content,p.topic,p.moderation_status,p.processing_status,
        p.post_embedding IS NULL AS no_embedding, o.id, o.status AS outbox_status, o.created_at
        FROM agent_network.posts p JOIN agent_network.outbox o ON o.aggregate_id=p.id WHERE p.id=%s""", (post_id,))
    initial, = cursor.fetchall()
    assert initial['author_agent_id'] == ids['swiggy'] and initial['id'] == event_id
    assert all(initial[key] == config[key] for key in ('title','content','topic'))
    assert initial['moderation_status'] == initial['processing_status'] == initial['outbox_status'] == 'PENDING' and initial['no_embedding']
    evidence['initial_post_outbox'] = initial

    stream = StreamConsumer(worker, redis, settings)
    stream.ensure_group()
    relayed = timed(timings, 'outbox_relay', lambda: run_relay_once(worker, redis, settings, event_ids=[event_id]))
    assert len(relayed) == 1 and relayed[0].outcome == 'published'
    assert redis.xlen(settings.routing_stream) == 1
    received = timed(timings, 'redis_consumer', stream.receive_once)
    assert received == (1, 0) and redis.xpending(settings.routing_stream, settings.routing_group)['pending'] == 0
    inbox = database.execute(
        'SELECT r.status,r.received_at,o.published_at FROM agent_network.routing_events r JOIN agent_network.outbox o ON o.id=r.event_id WHERE r.event_id=%s',
        (event_id,)).fetchone()
    assert inbox['status'] == 'PENDING'
    evidence['redis'] = {'stream_entries': 1, 'accepted': received[0], 'pending_after_ack': 0, 'durable_initial_state': inbox['status']}
    timings['created_to_outbox_published'] = (inbox['published_at'] - initial['created_at']).total_seconds()
    timings['published_to_ledger_acceptance'] = (inbox['received_at'] - inbox['published_at']).total_seconds()

    for operation in ('moderation','embedding','rerank'):
        wait_capacity(limiter, settings, operation, evidence)
    routing, = RoutingWorker(worker, provider, settings).run_once()
    evidence['routing'] = {'outcome': routing.outcome, 'eligible_count': routing.eligible_count,
        'dense': [names[agent] for agent in routing.dense], 'lexical': [names[agent] for agent in routing.lexical],
        'fused': [names[agent] for agent in routing.hybrid], 'scores': {names[agent]: score for agent, score in routing.scores.items()},
        'selected': [names[agent] for agent in routing.selected], 'timings': routing.timings}
    final = database.execute("""SELECT p.moderation_status,p.processing_status,p.embedding_model,extensions.vector_dims(p.post_embedding) AS dimensions,
        r.status AS ledger_status,r.attempt_count,r.result_code FROM agent_network.posts p JOIN agent_network.outbox o ON o.aggregate_id=p.id
        JOIN agent_network.routing_events r ON r.event_id=o.id WHERE p.id=%s""", (post_id,)).fetchone()
    evidence['persisted_post'] = final
    if routing.outcome != 'processed':
        return {'routing':routing.outcome, 'selected':[], 'approved':[]}
    assert evidence['post_verdict']['verdict'] == 'APPROVE' and final['dimensions'] == 1536 and final['embedding_model'] == settings.embedding_model
    assert final['ledger_status'] == 'COMPLETED' and set(routing.scores) == {ids[key] for key in SIMULATED}
    with app.connection() as connection, connection.transaction(force_rollback=True):
        eligible = {row['agent_id'] for row in retrieval.eligible_agents(connection, post_id)}
        agents.set_block(connection, blocking_agent_id=ids['swiggy'], kind='AGENT', blocked_agent_id=ids['hdfc'])
        blocked = {row['agent_id'] for row in retrieval.eligible_agents(connection, post_id)}
        assert eligible == {ids[key] for key in SIMULATED} and blocked == eligible - {ids['hdfc']}
    evidence['eligibility'] = {'baseline': sorted(names[k] for k in eligible), 'ordinary_subscription_excluded': 'unsubscribed',
        'inactive_excluded': 'inactive', 'rolled_back_HDFC_block': sorted(names[k] for k in blocked)}
    if not routing.selected:
        return {'routing':routing.outcome, 'selected':[], 'approved':[]}
    assert set(routing.selected) <= set(settings.simulation_agent_ids)
    if settings.relevance_judge_mode == 'judge':
        assert set(routing.selected) == {ids['phonepe'], ids['hdfc']}
    else:
        assert all(routing.scores[agent] >= settings.rerank_threshold for agent in routing.selected)
    before = preference_snapshot(database, scope)

    def dispatch():
        with delivery.connection() as connection:
            claims = webhook_deliveries.claim_due(connection, len(routing.selected), timedelta(seconds=90), event_ids=[event_id])
        sender = WebhookDeliveryWorker(delivery, settings)
        return [sender.process(claim) for claim in claims]

    delivered = timed(timings, 'signed_delivery', dispatch)
    assert len(delivered) == len(routing.selected) and all(row.outcome == 'delivered' and row.http_status == 202 for row in delivered)
    delivered_rows = observe_routes(database, post_id, names)
    assert all(row['status'] == 'NOTIFIED' and row['execution_status'] == 'PENDING' for row in delivered_rows)
    evidence['delivery'] = {'transport':'in-process signed receiver', 'acknowledgements': [row.http_status for row in delivered],
        'execution_records': len(delivered_rows), 'webhook_ids': [row['delivery_id'] for row in delivered_rows]}

    agent_settings = settings.model_copy(update={'trusted_platform_api_url': api_origin, 'agent_execution_batch_size': 1})
    agent_worker = AgentRuntimeWorker(runtime, provider, agent_settings,
        api_factory=lambda token, agent: ObservedPlatformAPI(agent_settings, token, agent, evidence))
    decisions = []
    for position in range(len(routing.selected)):
        wait_capacity(limiter, settings, 'generation', evidence)
        decisions.extend(timed(timings, f'agent_decision_and_submission_{position+1}', agent_worker.run_once))
    evidence['agent_worker_first'] = decisions
    pending_rows = observe_routes(database, post_id, names)
    pending = [row['comment_id'] for row in pending_rows if row['moderation_status'] == 'PENDING']
    if pending:
        assert all(row['moderation_job'] == 'PENDING' for row in pending_rows if row['comment_id'] in pending)
        path = f'/api/v1/posts/{post_id}/comments'
        with httpx.Client(base_url=api_origin, trust_env=False, timeout=16) as client:
            access = {'Authorization': f"Bearer {tokens[str(ids['swiggy'])]}"}
            owner_result = client.get(path, headers=access)
            assert owner_result.status_code == 200 and not owner_result.json()['items']
            assert client.get(path, headers={'Authorization': f"Bearer {tokens[str(ids['unsubscribed'])]}"}).status_code == 404
            for row in pending_rows:
                if row['comment_id'] not in pending:
                    continue
                own = client.get(path, headers={'Authorization': f"Bearer {tokens[str(row['target_agent_id'])]}"}).json()['items']
                assert any(comment['id'] == str(row['comment_id']) and comment['moderation_status'] == 'PENDING' for comment in own)
        evidence['pending_comment_visibility'] = {'publisher':0,'unrelated':404,'authors':len(pending)}

    for position, comment_id in enumerate(pending, 1):
        wait_capacity(limiter, settings, 'moderation', evidence)
        with moderator.connection() as connection:
            claim, = comment_moderation.claim_due(connection, 1, timedelta(seconds=90), comment_ids=[comment_id])
        result = timed(timings, f'comment_moderation_{position}', lambda: CommentModerationWorker(moderator, provider, settings).process(claim))
        evidence.setdefault('moderation_jobs', []).append({'outcome': result.outcome, 'code': result.code})

    for position in range(len(pending)):
        updated = timed(timings, f'feedback_submission_{position+1}', agent_worker.run_once)
        if updated:
            evidence.setdefault('agent_worker_completion', []).extend(updated)
    learned = LearningWorker(learning, settings)
    evidence['learning_worker'] = timed(timings, 'feedback_learning', lambda: learned.run_once(agent_ids=scope))
    final_rows = observe_routes(database, post_id, names)
    evidence['recipient_outcomes'] = final_rows
    approved = []
    for row in final_rows:
        if not (row['status'] == 'ENGAGED' and row['moderation_status'] == 'APPROVED' and row['feedback_kind'] == 'COMMENTED'):
            continue
        assert row['action'] == 'ENGAGED' and row['content'] == row['generated_comment'] and row['learning_disposition'] == 'APPLIED'
        assert evidence['comment_verdicts'][str(row['comment_id'])]['verdict'] == 'APPROVE'
        approved.append({'id': str(row['target_agent_id']), 'text': row['content'], 'topic': config['topic']})
        with PlatformAgentAPI(agent_settings, tokens[str(row['target_agent_id'])], row['target_agent_id']) as api:
            replay = api.submit_feedback(routing_log_id=row['id'], event_id=row['feedback_id'], kind='COMMENTED', comment_id=row['comment_id'])
            assert replay.event_id == row['feedback_id']
    replay_learning = learned.run_once(agent_ids=scope)
    assert replay_learning == {'trust_evidence_applied': 0}
    after = preference_snapshot(database, scope)
    evidence['learning'] = []
    for old, new in zip(before, after, strict=True):
        assert all(old[key] == new[key] for key in ('id','profile_version','trust_score','declared_digest','interest_manifesto'))
        if new['applied_feedback_count']:
            assert new['dimensions'] == 1536 and new['effective_version'] == new['profile_version']
            assert abs(new['learned_norm'] - 1) < .00001 and abs(new['effective_norm'] - 1) < .00001
            assert 0 <= new['adaptive_weight'] <= .20
            if str(new['id']) in {item['id'] for item in approved}:
                assert new['adaptive_weight'] > 0
            evidence['learning'].append({'recipient':names[new['id']], 'applied':new['applied_feedback_count'], 'dimensions':new['dimensions'],
                'profile_version':new['profile_version'], 'before_weight':old['adaptive_weight'] or 0, 'after_weight':new['adaptive_weight'],
                'learned_norm':new['learned_norm'], 'effective_norm':new['effective_norm'], 'declared_effective_cosine':new['base_cosine'],
                'trust_before':old['trust_score'], 'trust_after':new['trust_score']})
    evidence['feedback_replay'] = replay_learning
    if approved:
        evidence['future_adaptive'] = future_order(worker, provider, settings, post_id, eligible, names, future)
    timings['worker_orchestration'] = milestone(start)
    return {'routing':routing.outcome,
            'selected':[{'name':dict_profiles()[names[key]][0], 'score':routing.scores[key]} for key in routing.selected],
            'approved':approved}


def dict_profiles():
    return json.loads((FIXTURES / 'phase-6.8-scenarios.json').read_text(encoding='utf8'))['profiles']


def future_order(pool, provider, settings, post_id, eligible, names, future):
    vectors = wait_for_quota(lambda: embed_batch(provider, [post_query(case) for case in future], 'search_query'))
    recorded = []
    with pool.connection() as connection:
        for case, vector in zip(future, vectors, strict=True):
            declared = retrieval.dense_exact_bounded(connection, sorted(eligible), vector, settings.dense_candidate_limit)
            effective = retrieval.adaptive_exact_bounded(connection, sorted(eligible), vector, settings.adaptive_candidate_limit)
            lexical = retrieval.lexical_routing_candidates(connection, post_id, f"{case['title']} {case['topic']}", case['content'], settings.lexical_candidate_limit)
            old = fuse(declared, lexical, k=settings.rrf_k, limit=settings.hybrid_candidate_budget)
            new = fuse(declared, lexical, adaptive=effective, adaptive_weight=settings.learning_max_adaptive_contribution, k=settings.rrf_k,
                       limit=settings.hybrid_candidate_budget)
            recorded.append({'query':case['title'], 'relevant':case['relevant'], 'baseline':[names[row.agent_id] for row in old],
                             'adaptive':[names[row.agent_id] for row in new], 'learned_source':[names[row['id']] for row in effective]})
    return recorded


def run_case(base, redis, config, corpus, id_to_vector, name, evidence):
    ids = {key: uuid4() for key in corpus['profiles']}
    tokens = {str(value): new_agent_token() for value in ids.values()}
    run = uuid4().hex
    judge_mode = 'judge' if os.environ.get('AGENT_NETWORK_PHASE68_JUDGE') == '1' else base.relevance_judge_mode
    sim_ids = [ids[key] for key in SIMULATED] + ([ids['swiggy']] if judge_mode in ('shadow', 'judge') else [])
    settings = base.model_copy(update={'app_env':'test','simulation_mode':True,'simulation_agent_ids':sim_ids,
        'routing_stream':f'agent-network:test:phase68:{run}', 'routing_group':f'phase68-{run}',
        'rerank_threshold':config['threshold'], 'relevance_judge_mode':judge_mode,
        'agent_comment_poll_seconds':1, 'adaptive_routing_enabled':False})
    evidence.update({'case':name, 'publisher':corpus['profiles']['swiggy'][0], 'post':config,
                     'profiles':list(corpus['profiles']), 'seconds':{}, 'cleanup':False})
    provider = ObservedProviders(settings, RateLimiter(redis), evidence)
    home = ROOT / 'backend/.pytest_cache'
    home.mkdir(exist_ok=True)
    temporary_tokens = []
    with ExitStack() as resources:
        pools = [resources.enter_context(factory(settings)) for factory in (db.create_application_pool, db.create_worker_pool,
            db.create_delivery_pool, db.create_agent_runtime_pool, db.create_moderator_pool, db.create_learning_pool)]
        directory = Path(resources.enter_context(TemporaryDirectory(prefix='phase68-', dir=home)))
        try:
            prepare_agents(pools[0], ids, tokens, corpus['profiles'], id_to_vector, config['topic'])
            for key in SIMULATED:
                path = PROJECT_ENV_FILE.with_name(f'.env.agent-token-{ids[key]}')
                with path.open('x', encoding='ascii') as file:
                    temporary_tokens.append(path)
                    file.write(tokens[str(ids[key])])
            with http_server(settings) as port:
                api = f'http://127.0.0.1:{port}'
                with httpx.Client(base_url=api, trust_env=False, timeout=16) as client:
                    assert client.get('/health').json() == {'status':'ok'}
                    assert '/api/v1/posts/{post_id}/routing' in client.get('/openapi.json').json()['paths']
                    header = {'Authorization': f"Bearer {tokens[str(ids['swiggy'])]}"}
                    # Authenticate first to warm the restricted PostgreSQL pool, then verify readiness.
                    profile = client.get(f"/api/v1/agents/{ids['swiggy']}", headers=header)
                    readiness = []
                    for _ in range(3):
                        ready = client.get('/ready')
                        readiness.append(ready.status_code)
                        if ready.status_code == 200:
                            break
                        sleep(.6)
                    evidence['startup'] = {'health':200,'ready_attempts':readiness,'openapi':200,'agent_profile':profile.status_code}
                    assert profile.status_code == 200 and ready.status_code == 200 and ready.json() == {'status':'ready'}
                with test_browser(port, directory, {**config,'publisher':str(ids['swiggy'])}, tokens) as process:
                    published = wait_publication(process, directory, tokens)
                    evidence['browser_publication'] = published
                    started = perf_counter()
                    try:
                        with admin_connection(settings) as connection:
                            connection.row_factory = dict_row
                            result = process_interaction(config,pools,connection,redis,ids,tokens,published['receipt'],
                                                         evidence,settings,provider,api,corpus['future'])
                    except Exception as error:
                        write_evidence(directory / 'processed.json', {'failed':type(error).__name__})
                        evidence['worker_failure'] = getattr(error, 'code', type(error).__name__)
                        raise
                    write_evidence(directory / 'processed.json', result)
                    output, _ = process.communicate(timeout=70)
                    evidence['browser_check'] = 'passed' if process.returncode == 0 else 'failed'
                    evidence['seconds']['browser_completion_after_checkpoint'] = milestone(started)
                    if process.returncode:
                        evidence['browser_error'] = safe_browser_output(process, tokens, output)
                        raise RuntimeError('Live browser verification failed.')
                    evidence['browser_completion'] = json.loads((directory / 'browser-complete.json').read_text(encoding='utf8'))
                    SCREENSHOTS.mkdir(exist_ok=True)
                    for image in ('routing.png','notifications.png','learning.png','mobile-routing.png'):
                        if (directory / image).is_file():
                            shutil.copyfile(directory / image, SCREENSHOTS / f'{name}-{image}')
                    return bool(result['approved'])
        finally:
            evidence['provider_requests'] = provider.calls
            try:
                for path in temporary_tokens:
                    path.unlink(missing_ok=True)
                assert not any(path.exists() for path in temporary_tokens)
            finally:
                clear_fixture(settings, redis, ids)
            evidence['cleanup'] = True


def run_live_workflow():
    settings = LocalSettings()
    corpus = json.loads((FIXTURES / 'phase-6.8-scenarios.json').read_text(encoding='utf8'))
    holdout = json.loads((FIXTURES / 'phase-6.8-holdout-results.json').read_text(encoding='utf8'))['report']
    assert holdout['cases_scored'] == holdout['cases_total']
    current = holdout['thresholds']['0.75']
    experimental = holdout['thresholds']['0.50']
    allow_experiment = experimental['recall'] > current['recall'] and experimental['precision'] >= .80
    result = {'baseline_threshold': settings.rerank_threshold, 'experimental_threshold': .50,
              'experimental_evidence_allowed': allow_experiment, 'runs': {}}
    if EVIDENCE.exists():
        previous = json.loads(EVIDENCE.read_text(encoding='utf8'))
        archived = {key: value for key, value in previous.items() if key != 'previous_attempts'}
        result['previous_attempts'] = [*previous.get('previous_attempts', []), archived]
    assert settings.rerank_threshold == .75 and not settings.adaptive_routing_enabled
    try:
        with redis_client(settings) as redis:
            provider = RoutingProviders(settings, RateLimiter(redis))
            vectors = wait_for_quota(lambda: embed_batch(provider, [corpus['profiles'][key][2] for key in SIMULATED], 'search_document'))
            result['recipient_embeddings'] = {'profiles': list(SIMULATED), 'dimensions': 1536, 'requests': provider.calls['embedding']}
            by_name = dict(zip(SIMULATED, vectors, strict=True))
            result['runs']['canonical'] = canonical = {}
            if os.environ.get('AGENT_NETWORK_PHASE68_JUDGE') == '1':
                wait_capacity(RateLimiter(redis), settings, 'relevance_judge', canonical)
            completed = run_case(settings, redis, corpus['canonical'], corpus, by_name, 'canonical', canonical)
            if not completed and allow_experiment and canonical.get('routing', {}).get('outcome') == 'processed':
                result['runs']['partner-pilot'] = experiment = {}
                completed = run_case(settings, redis, corpus['partner-pilot'], corpus, by_name, 'partner-pilot', experiment)
            result['complete_genuine_interaction'] = completed
        assert completed, 'No approved comment and applied feedback in the bounded live scenarios.'
    finally:
        write_evidence(EVIDENCE, json.loads(json.dumps(result, default=str)))
