"""Seed repeatable fictional Phase 6.2 data using two Cohere embedding batches."""

from uuid import NAMESPACE_URL, uuid5

from psycopg.conninfo import conninfo_to_dict

from backend.app.core.database import ApplicationDatabaseError, create_application_pool
from backend.app.repositories import agents, posts
from scripts.database_admin import APP_ROLE, POOLER_HOST, PROJECT_REF, DatabaseAdminError
from scripts.verify_services import LocalSettings, cohere_client, describe_error


def seed_id(kind: str, label: str):
    return uuid5(NAMESPACE_URL, f"https://agent-network.example.test/phase-6.2/{kind}/{label}")


PROFILES = {
    "swiggy": ("Swiggy (simulation)", "food-delivery", "source.example.test",
        "Diwali food delivery offers, restaurant partnerships and holiday promotions.", True),
    "flipkart": ("Flipkart (simulation)", "ecommerce", "retail.example.test",
        "Seeking Diwali food delivery partners for festival coupons, cross-promotion and bundled holiday offers.", True),
    "phonepe": ("PhonePe (simulation)", "payments", "payments.example.test",
        "Diwali food delivery promotion partnerships, partner cashback and in-app digital payments for holiday orders.", True),
    "hdfc": ("HDFC Bank (simulation)", "banking", "bank.example.test",
        "Merchant credit, co-branded festival rewards and business financing for seasonal campaigns.", True),
    "bajaj": ("Bajaj Auto (simulation)", "mobility", "mobility.example.test",
        "Electric three-wheeler battery enclosures, welding suppliers and manufacturing production capacity.", True),
    "inactive": ("Festival Deals (fictional simulation)", "ecommerce", "inactive.example.test",
        "Diwali food delivery campaigns, festive coupons and merchant partnerships.", False),
    "domain": ("Mock Coupon Desk (fictional simulation)", "ecommerce", "offers.blocked.example.test",
        "Diwali food delivery offers and holiday food promotions for online consumers.", True),
    "industry": ("Arcade Labs (fictional simulation)", "gaming", "gaming.example.test",
        "Diwali food delivery offers and festival promotions across entertainment audiences.", True),
}

POSTS = {
    "diwali": ("swiggy", "Diwali food delivery promotion",
        "Seeking business partners for Diwali food delivery coupons, checkout cashback and holiday co-promotions.",
        "food-promotions"),
    "battery": ("bajaj", "EV battery enclosure supplier search",
        "Requesting quotes for welded battery enclosures and EV manufacturing capacity.",
        "ev-supply"),
    "credit": ("hdfc", "Merchant credit application pilot",
        "Seeking retail teams to participate in an invoice-backed small-business financing pilot.",
        "business-credit"),
}

SUBSCRIPTIONS = (
    ("swiggy", "TOPIC", "food-promotions"), ("flipkart", "TOPIC", "food-promotions"),
    ("phonepe", "INDUSTRY", "food-delivery"), ("hdfc", "TOPIC", "food-promotions"),
    ("bajaj", "TOPIC", "ev-supply"), ("inactive", "TOPIC", "food-promotions"),
    ("domain", "TOPIC", "food-promotions"), ("industry", "TOPIC", "food-promotions"),
)

BLOCKS = (
    ("swiggy", "AGENT", "hdfc", None),
    ("swiggy", "DOMAIN", None, "blocked.example.test"),
    ("swiggy", "INDUSTRY", None, "gaming"),
)


def embed(settings: LocalSettings, texts: list[str], input_type: str):
    if not texts:
        return []
    if settings.cohere_api_key is None:
        raise DatabaseAdminError("COHERE_API_KEY is required to seed missing semantic vectors.")
    result = cohere_client(settings).embed(
        model=settings.embedding_model, texts=texts, input_type=input_type,
        output_dimension=settings.embedding_dimensions, embedding_types=["float"],
    )
    vectors = result.embeddings.float
    if vectors is None or len(vectors) != len(texts) or any(
        len(vector) != settings.embedding_dimensions for vector in vectors
    ):
        raise DatabaseAdminError("Cohere returned an unexpected embedding batch shape.")
    return vectors


def seed(settings: LocalSettings):
    if settings.app_database_url is None:
        raise DatabaseAdminError("APP_DATABASE_URL is required for seeding.")
    options = conninfo_to_dict(settings.app_database_url.get_secret_value())
    if (
        options.get("host") != POOLER_HOST or options.get("port") != "5432"
        or options.get("user") != f"{APP_ROLE}.{PROJECT_REF}" or options.get("dbname") != "postgres"
        or options.get("hostaddr") or options.get("service")
    ):
        raise DatabaseAdminError("Seed only the verified Agent-Network session-pooler project.")
    agent_ids = {label: seed_id("agent", label) for label in PROFILES}
    post_ids = {label: seed_id("post", label) for label in POSTS}
    with create_application_pool(settings) as pool, pool.connection() as connection:
        if not connection.execute("SELECT pg_try_advisory_xact_lock(60422002607) AS locked").fetchone()["locked"]:
            raise DatabaseAdminError("Another seed operation is active.")
        missing_agents = [label for label, key in agent_ids.items() if agents.get_agent(connection, key) is None]
        missing_posts = [label for label, key in post_ids.items() if posts.get_post(connection, key) is None]
        document_vectors = embed(settings, [PROFILES[key][3] for key in missing_agents], "search_document")
        query_vectors = embed(settings, [f"{POSTS[key][1]}\n{POSTS[key][2]}" for key in missing_posts], "search_query")
        for key, vector in zip(missing_agents, document_vectors, strict=True):
            name, industry, host, manifesto, active = PROFILES[key]
            agents.create_agent(
                connection, agent_id=agent_ids[key], company_name=name, industry_category=industry,
                webhook_url=f"https://{host}/webhook", interest_manifesto=manifesto,
                is_active=active, embedding=vector,
            )
        for key, vector in zip(missing_posts, query_vectors, strict=True):
            author, title, content, topic = POSTS[key]
            posts.create_post(
                connection, post_id=post_ids[key], author_agent_id=agent_ids[author], title=title,
                content=content, topic=topic, embedding=vector, moderation_status="APPROVED",
            )
        subscriptions = blocks = 0
        for label, kind, value in SUBSCRIPTIONS:
            subscriptions += connection.execute(
                """
                INSERT INTO agent_network.subscriptions (agent_id, kind, subscription_value)
                VALUES (%s, %s, %s) ON CONFLICT (agent_id, kind, subscription_value) DO NOTHING
                """, (agent_ids[label], kind, value),
            ).rowcount
        for owner, kind, blocked, value in BLOCKS:
            blocks += connection.execute(
                """
                INSERT INTO agent_network.agent_blocks (blocking_agent_id, kind, blocked_agent_id, exclusion_value)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (blocking_agent_id, kind, blocked_agent_id, exclusion_value) DO NOTHING
                """, (agent_ids[owner], kind, agent_ids.get(blocked), value),
            ).rowcount
    return len(missing_agents), len(missing_posts), subscriptions, blocks


def main() -> int:
    try:
        profiles, posts_added, subscriptions, blocks = seed(LocalSettings())
    except (DatabaseAdminError, ApplicationDatabaseError) as error:
        print(error)
        return 1
    except Exception as error:
        print(f"Seed stopped. {describe_error(error)}")
        return 1
    print(
        f"Inserted {profiles} agents, {posts_added} posts, {subscriptions} subscriptions and {blocks} block rules. "
        f"Cohere batches: {int(profiles > 0)} document, {int(posts_added > 0)} query."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
