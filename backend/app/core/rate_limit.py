from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from .config import Settings

COUNTER_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
local ttl = redis.call('TTL', KEYS[1])
if ttl < 0 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
    ttl = tonumber(ARGV[1])
end
return {count, ttl}
"""


def redis_client(settings: Settings) -> Redis | None:
    if settings.redis_url is None:
        return None
    return Redis.from_url(
        settings.redis_url.get_secret_value(), protocol=2, ssl_cert_reqs="required",
        ssl_check_hostname=True, socket_timeout=1.5, socket_connect_timeout=1.5,
        retry=Retry(NoBackoff(), 0), max_connections=16,
    )


class RateLimiter:
    def __init__(self, client: Redis, *, prefix: str = "agent-network:api-rate:v1"):
        self.client = client
        self.prefix = prefix

    def key(self, bucket: str, subject: str) -> str:
        return f"{self.prefix}:{bucket}:{subject}"

    def consume(self, bucket: str, subject: str, *, limit: int, window: int) -> int:
        count, ttl = self.client.eval(COUNTER_SCRIPT, 1, self.key(bucket, subject), window)
        return max(1, ttl) if count > limit else 0

    def ready(self) -> bool:
        return self.client.ping() is True


def provider_delay(limiter, settings: Settings, operation: str) -> int:
    provider = "groq" if operation in {"moderation", "generation", "relevance_judge"} else "cohere"
    wait = limiter.consume(
        operation, provider, limit=getattr(settings, f"{operation}_rate_limit"), window=settings.rate_window_seconds,
    )
    if wait:
        return wait
    if provider == "groq":
        return limiter.consume(
            "groq_account", provider, limit=settings.groq_account_rate_limit,
            window=settings.groq_account_window_seconds,
        )
    return limiter.consume(
        "cohere_account", provider, limit=settings.cohere_account_rate_limit,
        window=settings.cohere_account_window_seconds,
    )
