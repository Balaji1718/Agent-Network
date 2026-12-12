"""Opt-in role, authorization and browser checks with disposable database records."""

from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import socket
import subprocess
from threading import Event, Thread
from uuid import uuid4

from fastapi.testclient import TestClient
from pgvector import Vector
from pgvector.psycopg import register_vector
import pytest
import uvicorn

from backend.app.core.credentials import new_agent_token, token_digest
from backend.app.core.database import create_application_pool
from backend.app.core.rate_limit import RateLimiter, redis_client
from backend.app.main import create_app
from scripts.database_admin import admin_connection
from scripts.verify_services import LocalSettings


pytestmark = pytest.mark.skipif(os.environ.get('AGENT_NETWORK_LIVE_DASHBOARD') != '1', reason='Requires configured PostgreSQL and Redis.')


@pytest.fixture(scope='module')
def site():
    settings = LocalSettings()
    tokens = {name: new_agent_token() for name in ('publisher', 'recipient', 'other')}
    agents = {name: uuid4() for name in tokens}
    post, visible_comment, private_comment, known_route, failed_route, delivery, event = (uuid4() for _ in range(7))
    with admin_connection(settings) as connection, connection.transaction():
        register_vector(connection)
        for name, token in tokens.items():
            connection.execute(
                """INSERT INTO agent_network.agents (id, company_name, industry_category, webhook_url, interest_manifesto, api_key_hash)
                   VALUES (%s, %s, 'payments', 'https://dashboard-fixture.example.test/inbox', 'Synthetic collaboration.', %s)""",
                (agents[name], f'Dashboard fixture {name}', token_digest(token)),
            )
        connection.execute(
            "INSERT INTO agent_network.subscriptions (agent_id, kind, subscription_value) VALUES (%s, 'TOPIC', 'dashboard-fixture')",
            (agents['publisher'],),
        )
        connection.execute(
            """INSERT INTO agent_network.posts (id, author_agent_id, title, content, topic, moderation_status, processing_status,
                    post_embedding, embedding_model)
               VALUES (%s, %s, 'Dashboard fixture announcement', 'Synthetic announcement for diagnostics.',
                    'dashboard-fixture', 'APPROVED', 'PROCESSED', %s, 'embed-v4.0')""",
            (post, agents['publisher'], Vector([1.0] + [0.0] * 1535)),
        )
        connection.execute(
            """INSERT INTO agent_network.routing_logs (id, post_id, target_agent_id, status, notified_at, dense_rank, rerank_score)
               VALUES (%s, %s, %s, 'ENGAGED', statement_timestamp(), 1, 0.812),
                      (%s, %s, %s, 'FAILED', NULL, 2, 0.766)""",
            (known_route, post, agents['recipient'], failed_route, post, agents['other']),
        )
        connection.execute(
            """INSERT INTO agent_network.webhook_deliveries (id, routing_log_id, target_agent_id, event_id, status,
                    attempt_count, last_http_status, next_retry_at)
               VALUES (%s, %s, %s, %s, 'DELIVERED', 1, 200, NULL), (%s, %s, %s, %s, 'FAILED', 2, 503, NULL)""",
            (delivery, known_route, agents['recipient'], event, uuid4(), failed_route, agents['other'], uuid4()),
        )
        connection.execute(
            """INSERT INTO agent_network.comments (id, post_id, author_agent_id, source_event_id, content, moderation_status)
               VALUES (%s, %s, %s, %s, 'Approved simulated business response.', 'APPROVED'),
                      (%s, %s, %s, %s, 'Private pending fixture text.', 'PENDING')""",
            (visible_comment, post, agents['recipient'], uuid4(), private_comment, post, agents['recipient'], uuid4()),
        )
        connection.execute(
            """INSERT INTO agent_network.agent_executions (delivery_id, event_id, recipient_agent_id, payload, payload_sha256,
                    nonce, status, comment_id, finished_at, decision_payload)
               VALUES (%s, %s, %s, '{}'::jsonb, %s, %s, 'COMPLETED', %s, statement_timestamp(), '{"fixture_private":true}')""",
            (delivery, event, agents['recipient'], sha256(b'{}').digest(), uuid4(), visible_comment),
        )
    try:
        yield settings, tokens, agents, post, visible_comment, private_comment
    finally:
        with admin_connection(settings) as connection, connection.transaction():
            connection.execute('DELETE FROM agent_network.agent_executions WHERE delivery_id = %s', (delivery,))
            connection.execute('DELETE FROM agent_network.comment_moderation_jobs WHERE comment_id = ANY(%s)', ([visible_comment, private_comment],))
            connection.execute('DELETE FROM agent_network.comments WHERE id = ANY(%s)', ([visible_comment, private_comment],))
            connection.execute('DELETE FROM agent_network.webhook_deliveries WHERE routing_log_id = ANY(%s)', ([known_route, failed_route],))
            connection.execute('DELETE FROM agent_network.routing_logs WHERE id = ANY(%s)', ([known_route, failed_route],))
            connection.execute('DELETE FROM agent_network.posts WHERE id = %s', (post,))
            connection.execute('DELETE FROM agent_network.subscriptions WHERE agent_id = %s', (agents['publisher'],))
            connection.execute('DELETE FROM agent_network.agents WHERE id = ANY(%s)', (list(agents.values()),))
        client = redis_client(settings)
        if client is not None:
            with client:
                limiter = RateLimiter(client)
                client.delete(*(limiter.key('read', str(agent_id)) for agent_id in agents.values()))


def test_live_routes_and_comments_follow_existing_visibility(site):
    settings, tokens, agents, post, visible, private = site
    headers = {name: {'Authorization': f'Bearer {token}'} for name, token in tokens.items()}
    routing = f'/api/v1/posts/{post}/routing'
    comments = f'/api/v1/posts/{post}/comments'
    with TestClient(create_app(settings)) as client:
        assert client.get(routing).status_code == 401
        assert client.get(routing, headers=headers['other']).status_code == 404
        authored = client.get(routing, headers=headers['publisher']).json()
        assert (authored['scope'], authored['selected'], authored['engaged'], authored['threshold']) == ('author', 2, 1, .75)
        assert {row['recipient_id'] for row in authored['items']} == {str(agents['recipient']), str(agents['other'])}
        recipient = client.get(routing, headers=headers['recipient']).json()
        assert (recipient['scope'], recipient['selected']) == ('recipient', 1)
        only, = recipient['items']
        assert only['execution_status'] == 'COMPLETED' and only['delivery_status'] == 'DELIVERED'
        assert only['rerank_score'] == .812 and only['http_status'] == 200
        assert not {'decision_payload', 'payload', 'webhook_url', 'interest_manifesto', 'api_key_hash'} & only.keys()
        assert client.get(routing + '?limit=101', headers=headers['publisher']).status_code == 422
        assert client.get(routing + '?limit=1', headers=headers['publisher']).json()['next_offset'] == 1
        assert client.get('/api/v1/notifications', headers=headers['other']).json()['items'] == []
        assert len(client.get('/api/v1/notifications', headers=headers['publisher']).json()['items']) == 2
        author_comments = client.get(comments, headers=headers['publisher']).json()['items']
        assert {row['id']: row['autonomous'] for row in author_comments} == {str(visible): True}
        recipient_comments = client.get(comments, headers=headers['recipient']).json()['items']
        assert {row['id']: row['autonomous'] for row in recipient_comments} == {str(visible): True, str(private): False}
        assert client.get(comments, headers=headers['other']).status_code == 404


def test_live_aggregates_and_role_permissions(site):
    settings, tokens, agents, post, visible, private = site
    auth = {'Authorization': f"Bearer {tokens['publisher']}"}
    with TestClient(create_app(settings)) as client:
        assert client.get('/api/v1/dashboard/learning').status_code == 401
        overview = client.get('/api/v1/dashboard/overview', headers=auth).json()
        assert overview == dict(publications=1, pending=0, notified=1, failed=1, engaged=1, ignored=0, approved_comments=0)
        learning = client.get('/api/v1/dashboard/learning', headers=auth).json()
        assert not learning['adaptive_enabled'] and learning['profile_version'] == 1
        assert learning['topics'] == [] and learning['trust_events'] == [] and learning['feedback_applied'] == 0
        assert client.get(f"/api/v1/agents/{agents['recipient']}", headers=auth).status_code == 404
    with create_application_pool(settings) as pool, pool.connection() as connection:
        privileges = connection.execute(
            """SELECT has_table_privilege(current_user, 'agent_network.agent_executions', 'SELECT') AS execution,
                has_table_privilege(current_user, 'agent_network.webhook_deliveries', 'SELECT') AS delivery,
                has_table_privilege(current_user, 'agent_network.agent_preference_state', 'SELECT') AS preference,
                has_function_privilege(current_user, 'agent_network.dashboard_learning(bytea)', 'EXECUTE') AS app_access,
                has_function_privilege('anon', 'agent_network.dashboard_learning(bytea)', 'EXECUTE') AS anon_access,
                has_function_privilege('authenticated', 'agent_network.dashboard_routes(bytea,uuid,integer,integer)', 'EXECUTE') AS authenticated_access""",
        ).fetchone()
        assert privileges == dict(execution=False, delivery=False, preference=False, app_access=True, anon_access=False, authenticated_access=False)
        assert connection.execute('SELECT agent_network.dashboard_learning(%s) AS data', (bytes(32),)).fetchone()['data'] is None
        hidden = connection.execute('SELECT * FROM agent_network.dashboard_routes(%s,%s,101,0)', (bytes(32), post)).fetchall()
        assert hidden == []


@contextmanager
def http_server(settings):
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(settings), log_config=None, access_log=False))
    thread = Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
    thread.start()
    try:
        for _ in range(80):
            if server.started or not thread.is_alive():
                break
            Event().wait(.1)
        assert server.started
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()


def test_live_browser(site):
    if os.environ.get('AGENT_NETWORK_LIVE_BROWSER') != '1':
        pytest.skip('Set AGENT_NETWORK_LIVE_BROWSER=1 to launch Vite and Chromium.')
    settings, tokens, agents, post, *_ = site
    with socket.socket() as browser_port:
        browser_port.bind(('127.0.0.1', 0))
        vite_port = browser_port.getsockname()[1]
    with http_server(settings) as port:
        env = {**os.environ, 'AGENT_NETWORK_DEV_API_PORT': str(port), 'AGENT_NETWORK_TEST_PORT': str(vite_port),
               'AGENT_NETWORK_LIVE_AGENT_ID': str(agents['publisher']), 'AGENT_NETWORK_LIVE_AGENT_TOKEN': tokens['publisher'],
               'AGENT_NETWORK_LIVE_POST': str(post), 'VITE_API_BASE_URL': ''}
        command = ['npm', 'test', '--', 'live.spec.ts', '--workers=1', '--reporter=line']
        if os.name == 'nt':
            command[:1] = ['cmd.exe', '/d', '/c', 'npm.cmd']
        result = subprocess.run(command, cwd=Path(__file__).resolve().parents[2] / 'frontend', env=env,
                                capture_output=True, text=True, timeout=125, check=False)
    if result.returncode != 0:
        diagnostic = (result.stdout + result.stderr).replace(tokens['publisher'], '[redacted]')
        pytest.fail(diagnostic, pytrace=False)
