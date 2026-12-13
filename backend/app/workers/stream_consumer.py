from uuid import uuid4

from pydantic import ValidationError
from redis.exceptions import ResponseError

from ..repositories import routing_events
from .events import PostPublished

ACK_SCRIPT = """
local acknowledged = redis.call('XACK', KEYS[1], ARGV[1], unpack(ARGV, 2))
if acknowledged == #ARGV - 1 and #redis.call('XINFO','GROUPS',KEYS[1]) == 1 then
    redis.call('XDEL', KEYS[1], unpack(ARGV, 2))
end
return acknowledged
"""


class StreamConsumer:
    def __init__(self, pool, redis, settings):
        self.pool = pool
        self.redis = redis
        self.settings = settings
        self.stream = settings.routing_stream
        self.group = settings.routing_group
        self.batch_size = settings.worker_batch_size
        self.idle = settings.stream_recovery_idle_ms
        self.name = "worker-" + uuid4().hex
        self.recovery_cursor = "0-0"

    def ensure_group(self) -> None:
        try:
            self.redis.xgroup_create(self.stream, self.group, id="0-0", mkstream=True)
        except ResponseError as error:
            if not str(error).startswith("BUSYGROUP"):
                raise

    def entries(self):
        entries = []
        if self.redis.xpending(self.stream, self.group)["pending"]:
            result = self.redis.xautoclaim(
                self.stream, self.group, self.name, self.idle, start_id=self.recovery_cursor, count=self.batch_size,
            )
            self.recovery_cursor, entries = result[:2]
        remaining = self.batch_size - len(entries)
        if remaining > 0:
            response = self.redis.xreadgroup(self.group, self.name, {self.stream: ">"}, count=remaining)
            entries.extend(item for _, batch in response or [] for item in batch)
        return entries

    def receive_once(self) -> tuple[int, int]:
        entries = self.entries()
        if not entries:
            return 0, 0
        valid_count = rejected_count = 0
        acked_ids = []
        with self.pool.connection() as connection:
            for entry_id, fields in entries:
                payload = fields.get(b"event") if isinstance(fields, dict) else None
                try:
                    event = (
                        PostPublished.model_validate_json(payload)
                        if isinstance(payload, bytes) and len(payload) <= 2048 and len(fields) == 1 else None
                    )
                except ValidationError:
                    event = None
                if (
                    event is not None
                    and self.settings.simulation_mode
                    and self.settings.simulation_agent_ids
                    and event.author_agent_id not in self.settings.simulation_agent_ids
                ):
                    continue
                if event is not None and routing_events.accept_event(connection, self.stream, event):
                    valid_count += 1
                else:
                    routing_events.reject_entry(
                        connection, self.stream, entry_id.decode("ascii"),
                        "invalid_envelope" if event is None else "unverified_event",
                    )
                    rejected_count += 1
                acked_ids.append(entry_id)
        # Every handled entry now has a recoverable database handoff or a durable rejection.
        if acked_ids:
            self.redis.eval(ACK_SCRIPT, 1, self.stream, self.group, *acked_ids)
        return valid_count, rejected_count
