"""Bounded real PostgreSQL/Redis load measurement with mock model responses."""

from concurrent.futures import ThreadPoolExecutor
import os
from statistics import median
from threading import Barrier
from time import perf_counter
from uuid import UUID, uuid4

import pytest
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from psycopg import Error as PsycopgError
from psycopg_pool import PoolTimeout, TooManyRequests
from psycopg.rows import dict_row
from redis.exceptions import RedisError

from backend.app.core.credentials import new_agent_token, token_digest
from backend.app.core.database import create_application_pool, create_worker_pool
from backend.app.core.rate_limit import redis_client
from backend.app.main import create_app
from backend.app.repositories import agents
from backend.app.services.routing_providers import Verdict
from backend.app.workers.outbox_relay import run_relay_once
from backend.app.workers.routing_worker import RoutingWorker
from backend.app.workers.stream_consumer import StreamConsumer
from scripts.database_admin import admin_connection
from scripts.evaluate_phase68 import write_evidence
from scripts.verify_services import LocalSettings
from phase68_workflow import FIXTURES, clear_fixture, timed


pytestmark = pytest.mark.skipif(os.environ.get('AGENT_NETWORK_PHASE68_LOAD') != '1', reason='Enable the bounded live infrastructure benchmark explicitly.')
VECTOR = [1.0] + [0.0] * 1535


class FixedProviders:
    def moderate(self, _post):
        return Verdict(verdict='APPROVE', reason='OK')

    def embed(self, _text):
        return VECTOR

    def rerank(self, _query, documents):
        return {index: .90 for index in range(len(documents))}


def workload(base, count, redis, app, worker):
    run = uuid4().hex
    ids = {'swiggy':uuid4(), 'recipient':uuid4()}
    token = new_agent_token()
    topic = f'phase68-load-{run[:12]}'
    settings = base.model_copy(update={'app_env':'test','routing_stream':f'agent-network:test:phase68:load:{run}',
                                       'routing_group':f'phase68-{run}','worker_batch_size':10})
    seconds = {}
    start = perf_counter()
    try:
        with app.connection() as connection, connection.transaction():
            for label, id in ids.items():
                agents.create_agent(connection, agent_id=id, company_name=f'Phase 6.8 load fixture {label}', industry_category=topic,
                    webhook_url=f'https://load-{id.hex[:8]}.example.test/inbox', interest_manifesto='Controlled logistics operations.',
                    embedding=VECTOR, api_key_hash=token_digest(token) if label == 'swiggy' else None)
            agents.set_subscription(connection, agent_id=ids['recipient'], kind='TOPIC', subscription_value=topic)
        header = {'Authorization':f'Bearer {token}'}
        duplicate = count < 10
        indices = list(range(count)) + ([0] if duplicate else [])
        barrier = Barrier(len(indices))
        application = create_app(settings)
        dependency_errors = []

        async def record_dependency_error(_request, error):
            dependency_errors.append(type(error).__name__)
            return JSONResponse({'error': {'code': 'service_unavailable'}}, status_code=503)

        for error_type in (PoolTimeout, TooManyRequests, PsycopgError, RedisError):
            application.add_exception_handler(error_type, record_dependency_error)

        with TestClient(application) as api:
            profile = api.get(f"/api/v1/agents/{ids['swiggy']}", headers=header)
            assert profile.status_code == 200, (profile.status_code, profile.text, dependency_errors)
            ready = api.get('/ready')
            assert ready.status_code == 200, (ready.status_code, ready.text, dependency_errors)

            def publish(index):
                barrier.wait(timeout=15)
                begun = perf_counter()
                response = api.post('/api/v1/posts', headers={**header, 'Idempotency-Key':f'{run}-{index}'}, json={
                    'title':f'Controlled logistics operation {index}', 'topic':topic, 'content':'Synthetic queue measurement for logistics operations.'})
                elapsed = perf_counter() - begun
                assert response.status_code == 202, (response.status_code, response.text, dependency_errors)
                return elapsed, response.status_code, response.json()

            with ThreadPoolExecutor(max_workers=len(indices)) as executor:
                receipts = list(executor.map(publish, indices))
        times = sorted(item[0] for item in receipts)
        events = sorted({UUID(item[2]['event_id']) for item in receipts})
        posts = sorted({UUID(item[2]['post_id']) for item in receipts})
        assert len(events) == len(posts) == count
        consumer = StreamConsumer(worker, redis, settings)
        consumer.ensure_group()
        relay = timed(seconds, 'relay', lambda: run_relay_once(worker, redis, settings, event_ids=events))
        assert len(relay) == count and all(row.outcome == 'published' for row in relay)
        accepted = timed(seconds, 'consume', consumer.receive_once)
        assert accepted == (count, 0) and redis.xpending(settings.routing_stream, settings.routing_group)['pending'] == 0
        worker_count = min(count, 2)
        routing_settings = settings.model_copy(update={'worker_batch_size': (count + worker_count - 1) // worker_count})

        def drain_routing():
            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                batches = executor.map(lambda _: RoutingWorker(worker, FixedProviders(), routing_settings).run_once(), range(worker_count))
                return [result for batch in batches for result in batch]

        processed = timed(seconds, 'routing', drain_routing)
        assert len(processed) == count and all(row.outcome == 'processed' and row.selected == [ids['recipient']] for row in processed)
        with admin_connection(settings) as database:
            database.row_factory = dict_row
            rows = database.execute("""SELECT o.id,o.attempt_count AS outbox_attempt_count,
                r.received_at-o.published_at AS handoff,r.finished_at-r.received_at AS completion,
                o.published_at-o.created_at AS outbox_wait,r.attempt_count AS routing_attempt_count,r.status
                FROM agent_network.outbox o JOIN agent_network.routing_events r ON r.event_id=o.id WHERE o.id=ANY(%s)""", (events,)).fetchall()
            deliveries = database.execute('SELECT count(*) AS count FROM agent_network.webhook_deliveries WHERE event_id=ANY(%s)', (events,)).fetchone()['count']
        assert len(rows) == deliveries == count and all(
            row['status'] == 'COMPLETED' and row['routing_attempt_count'] == 1 for row in rows
        )
        return {'logical_publications':count,'http_accepted':sum(status == 202 for _,status,_ in receipts),
                'publication_failures':sum(status != 202 for _,status,_ in receipts),
                'duplicate_suppressed':int(duplicate),'outbox_count':len(relay),
                'routing_workers':worker_count,
                'outbox_failures':sum(item.outcome != 'published' for item in relay),
                'stream_rejections':accepted[1],
                'routing_failures':sum(item.outcome != 'processed' for item in processed),
                'outbox_retries':sum(max(0,row['outbox_attempt_count']-1) for row in rows),
                'routing_retries':sum(max(0,row['routing_attempt_count']-1) for row in rows),
                'acked':accepted[0],'completed':len(processed),'queued_deliveries':deliveries,
                'delivery_processing':'not run; queued jobs only',
                'acceptance_median_seconds':round(median(times),4),'acceptance_max_seconds':round(max(times),4),
                'outbox_created_to_published_median_seconds':round(median(row['outbox_wait'].total_seconds() for row in rows),4),
                'redis_published_to_accepted_median_seconds':round(median(row['handoff'].total_seconds() for row in rows),4),
                'ledger_accepted_to_complete_median_seconds':round(median(row['completion'].total_seconds() for row in rows),4),
                'recorded_stage_seconds':seconds,'elapsed_seconds':round(perf_counter()-start,4)}
    finally:
        clear_fixture(settings, redis, ids)


def test_bounded_live_publication_load():
    base = LocalSettings()
    output = {'provider_mode':'deterministic mocks', 'results':[]}
    try:
        with redis_client(base) as redis, create_application_pool(base) as app, create_worker_pool(base) as worker:
            for count in (1, 5, 10):
                result = workload(base, count, redis, app, worker)
                output['results'].append(result)
                print(f"{count} publications: {result['completed']} completed, {result['queued_deliveries']} delivery jobs", flush=True)
    finally:
        write_evidence(FIXTURES / 'phase-6.8-concurrency.json', output)
