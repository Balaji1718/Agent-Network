import httpx
from pydantic import TypeAdapter, ValidationError

from ..schemas.api import CommentResult, FeedbackResult, Page
from ..services.routing_providers import retry_after_seconds
from ..workers.events import Failure

COMMENT_PAGE = TypeAdapter(Page[CommentResult])
MAX_PLATFORM_RESPONSE_BYTES = 8192


class PlatformAgentAPI:
    def __init__(self, settings, token: str, agent_id, *, transport=None):
        self.settings = settings
        self.agent_id = agent_id
        self.client = httpx.Client(
            base_url=settings.trusted_platform_api_url + "/api/v1/",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
            timeout=settings.provider_timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    def close(self):
        self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def create_comment(self, post_id, source_event_id, content) -> CommentResult:
        body = self._request(
            "POST",
            f"posts/{post_id}/comments",
            json_body={"source_event_id": str(source_event_id), "content": content},
            expected_status=201,
        )
        try:
            result = CommentResult.model_validate_json(body)
        except (ValidationError, ValueError):
            raise Failure("invalid_platform_comment_response", permanent=True) from None
        if (
            result.post_id != post_id
            or result.author_agent_id != self.agent_id
            or result.content != content
        ):
            raise Failure("platform_comment_mismatch", permanent=True)
        return result

    def comment_status(self, post_id, comment_id) -> CommentResult:
        offset = 0
        while offset <= 10000:
            body = self._request(
                "GET",
                f"posts/{post_id}/comments",
                params={"limit": 100, "offset": offset},
                expected_status=200,
            )
            try:
                page = COMMENT_PAGE.validate_json(body)
            except (ValidationError, ValueError):
                raise Failure("invalid_platform_comments_response", permanent=True) from None
            for comment in page.items:
                if comment.id == comment_id:
                    return comment
            if page.next_offset is None:
                break
            offset = page.next_offset
        raise Failure("platform_comment_not_found", permanent=True)

    def submit_feedback(
        self, *, routing_log_id, event_id, kind: str, comment_id=None,
    ) -> FeedbackResult:
        body = self._request(
            "POST",
            "feedback",
            json_body={
                "routing_log_id": str(routing_log_id),
                "event_id": str(event_id),
                "kind": kind,
                "comment_id": str(comment_id) if comment_id is not None else None,
            },
            expected_status=201,
        )
        try:
            result = FeedbackResult.model_validate_json(body)
        except (ValidationError, ValueError):
            raise Failure("invalid_platform_feedback_response", permanent=True) from None
        if (
            result.routing_log_id != routing_log_id
            or result.event_id != event_id
            or result.kind != kind
            or result.comment_id != comment_id
        ):
            raise Failure("platform_feedback_mismatch", permanent=True)
        return result

    def _request(self, method, path, *, expected_status: int, json_body=None, params=None):
        try:
            with self.client.stream(method, path, json=json_body, params=params) as response:
                content_length = response.headers.get("content-length")
                if content_length is not None:
                    try:
                        if int(content_length) > MAX_PLATFORM_RESPONSE_BYTES:
                            raise Failure("platform_response_too_large", permanent=True)
                    except ValueError:
                        raise Failure("invalid_platform_response", permanent=True) from None
                content = bytearray()
                for chunk in response.iter_bytes():
                    if len(content) + len(chunk) > MAX_PLATFORM_RESPONSE_BYTES:
                        raise Failure("platform_response_too_large", permanent=True)
                    content.extend(chunk)
                status = response.status_code
                headers = response.headers
        except Failure:
            raise
        except httpx.TimeoutException:
            raise Failure("platform_api_timeout") from None
        except httpx.TransportError:
            raise Failure("platform_api_unavailable") from None
        if status != expected_status:
            if status in (408, 425, 429) or 500 <= status <= 599:
                raise Failure(
                    "platform_api_retryable",
                    retry_after_seconds(headers.get("retry-after")),
                )
            raise Failure("platform_api_rejected", permanent=True)
        return bytes(content)
