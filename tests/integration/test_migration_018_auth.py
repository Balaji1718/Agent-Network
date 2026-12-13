"""SQL-level authorization verification for proposed migration 018 in a rolled-back transaction."""

import os
from pathlib import Path
from uuid import UUID

import pytest

from scripts.database_admin import admin_connection
from scripts.verify_services import LocalSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("AGENT_NETWORK_VERIFY_MIGRATION_018") != "1",
    reason="Enable live rolled-back SQL authorization verification for migration 018 explicitly.",
)

MIGRATION_018 = Path(__file__).resolve().parents[2] / "backend/migrations/018_publisher_routing_assessments.sql"
SWIGGY_ID = UUID("4794ea9e-681c-4528-8821-75febcf723d9")
PHONEPE_ID = UUID("83c4d5af-9a33-44f4-8726-8b73aa222b9c")
DEMO_POST_ID = UUID("679836dc-b5cb-53f3-abbe-ebe5ede5f875")


def test_migration_018_sql_authorization_in_rolled_back_transaction():
    settings = LocalSettings()
    sql_text = MIGRATION_018.read_text(encoding="utf-8")
    with admin_connection(settings) as conn:
        conn.autocommit = False
        try:
            conn.execute(sql_text)
            swiggy_digest = conn.execute(
                "SELECT api_key_hash FROM agent_network.agents WHERE id = %s", (SWIGGY_ID,),
            ).fetchone()[0]
            phonepe_digest = conn.execute(
                "SELECT api_key_hash FROM agent_network.agents WHERE id = %s", (PHONEPE_ID,),
            ).fetchone()[0]
            other_digest = conn.execute(
                "SELECT api_key_hash FROM agent_network.agents WHERE id <> ALL(%s::uuid[]) LIMIT 1",
                ([SWIGGY_ID, PHONEPE_ID],),
            ).fetchone()[0]

            # 1. Role privilege checks
            assert conn.execute(
                "SELECT has_function_privilege('agent_network_app', 'agent_network.dashboard_post_assessments(bytea, uuid)', 'EXECUTE')"
            ).fetchone()[0] is True
            for role in (
                "PUBLIC", "anon", "agent_network_worker", "agent_network_delivery",
                "agent_network_agent", "agent_network_moderator", "agent_network_learning",
            ):
                if role == "PUBLIC":
                    priv = conn.execute(
                        "SELECT NOT EXISTS (SELECT 1 FROM information_schema.routine_privileges WHERE routine_schema='agent_network' AND routine_name='dashboard_post_assessments' AND grantee='PUBLIC')"
                    ).fetchone()[0]
                else:
                    priv = not conn.execute(
                        "SELECT has_function_privilege(%s, 'agent_network.dashboard_post_assessments(bytea, uuid)', 'EXECUTE')",
                        (role,),
                    ).fetchone()[0]
                assert priv, f"Role {role} must not have EXECUTE privilege"

            # 2. Publisher receives all 3 shortlisted assessments (selected + excluded)
            pub_rows = conn.execute(
                "SELECT target_agent_id, final_selected FROM agent_network.dashboard_post_assessments(%s, %s)",
                (swiggy_digest, DEMO_POST_ID),
            ).fetchall()
            assert len(pub_rows) == 3
            assert any(not row[1] for row in pub_rows) and sum(1 for row in pub_rows if row[1]) == 2

            # 3. Notified recipient, unrelated agent, invalid token -> 0 rows
            assert conn.execute(
                "SELECT count(*) FROM agent_network.dashboard_post_assessments(%s, %s)",
                (phonepe_digest, DEMO_POST_ID),
            ).fetchone()[0] == 0
            assert conn.execute(
                "SELECT count(*) FROM agent_network.dashboard_post_assessments(%s, %s)",
                (other_digest, DEMO_POST_ID),
            ).fetchone()[0] == 0
            assert conn.execute(
                "SELECT count(*) FROM agent_network.dashboard_post_assessments(%s, %s)",
                (b"invalid-token-digest", DEMO_POST_ID),
            ).fetchone()[0] == 0

            # 4. Inactive publisher -> 0 rows
            conn.execute("UPDATE agent_network.agents SET is_active = false WHERE id = %s", (SWIGGY_ID,))
            assert conn.execute(
                "SELECT count(*) FROM agent_network.dashboard_post_assessments(%s, %s)",
                (swiggy_digest, DEMO_POST_ID),
            ).fetchone()[0] == 0
        finally:
            conn.rollback()
