import ipaddress
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass
from urllib.parse import urlsplit

import certifi
import httpcore
import httpx

from ..schemas.api import domain

DNS_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="webhook-dns")
RESERVED_SUFFIXES = {"example", "invalid", "localhost", "local", "onion", "test"}


class WebhookFailure(Exception):
    def __init__(
        self, code: str, *, permanent: bool, retry_after: float = 0, http_status: int | None = None,
    ):
        self.code = code
        self.permanent = permanent
        self.retry_after = retry_after
        self.http_status = http_status
        super().__init__(code)


@dataclass(frozen=True)
class WebhookResponse:
    status_code: int
    headers: httpx.Headers


def _is_reserved_name(host: str) -> bool:
    labels = host.rstrip(".").lower().split(".")
    return bool(labels) and labels[-1] in RESERVED_SUFFIXES


def _lookup(host: str, port: int):
    return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)


def resolve_public_addresses(
    host: str,
    port: int = 443,
    *,
    timeout: float = 3,
    resolver=None,
) -> list[str]:
    try:
        canonical_host = domain(host)
    except (UnicodeError, ValueError):
        raise WebhookFailure("invalid_destination", permanent=True) from None
    if canonical_host != host.lower().rstrip(".") or port != 443 or _is_reserved_name(canonical_host):
        raise WebhookFailure("reserved_or_invalid_destination", permanent=True)
    try:
        if resolver is None:
            answer = DNS_EXECUTOR.submit(_lookup, canonical_host, port).result(timeout=timeout)
        else:
            answer = resolver(canonical_host, port, type=socket.SOCK_STREAM)
    except FutureTimeout:
        raise WebhookFailure("dns_timeout", permanent=False) from None
    except (OSError, ValueError):
        raise WebhookFailure("dns_failure", permanent=False) from None
    addresses = []
    for item in answer:
        try:
            address = ipaddress.ip_address(item[4][0].split("%", 1)[0])
        except (IndexError, ValueError, TypeError):
            raise WebhookFailure("invalid_dns_answer", permanent=True) from None
        if not address.is_global:
            raise WebhookFailure("non_public_destination", permanent=True)
        normalized = str(address)
        if normalized not in addresses:
            addresses.append(normalized)
        if len(addresses) > 16:
            raise WebhookFailure("too_many_dns_addresses", permanent=True)
    if not addresses:
        raise WebhookFailure("dns_empty_answer", permanent=False)
    return addresses


class PinnedNetworkBackend(httpcore.SyncBackend):
    def __init__(
        self, hostname: str, addresses: list[str], *, connect_timeout: float, response_timeout: float,
    ):
        self.hostname = hostname
        self.addresses = addresses
        self.connect_timeout = connect_timeout
        self.response_timeout = response_timeout

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        if host.lower().rstrip(".") != self.hostname or port != 443:
            raise httpcore.ConnectError("Unexpected destination.")
        started = time.monotonic()
        connect_deadline = started + (
            timeout if isinstance(timeout, (int, float)) else self.connect_timeout
        )
        response_deadline = started + self.connect_timeout + self.response_timeout
        for address in self.addresses:
            remaining = connect_deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                stream = super().connect_tcp(
                    address, port, timeout=remaining, local_address=local_address,
                    socket_options=socket_options,
                )
                return _DeadlineNetworkStream(stream, response_deadline)
            except (OSError, httpcore.ConnectError):
                continue
        raise httpcore.ConnectError("Pinned destination connection failed.")


class _DeadlineNetworkStream:
    def __init__(self, stream, deadline: float):
        self.stream = stream
        self.deadline = deadline

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self.stream.read(max_bytes, timeout=self._remaining(timeout))

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self.stream.write(buffer, timeout=self._remaining(timeout))

    def start_tls(self, ssl_context, server_hostname: str | None = None, timeout: float | None = None):
        stream = self.stream.start_tls(
            ssl_context, server_hostname=server_hostname, timeout=self._remaining(timeout),
        )
        return _DeadlineNetworkStream(stream, self.deadline)

    def close(self) -> None:
        self.stream.close()

    def get_extra_info(self, info):
        return self.stream.get_extra_info(info)

    def _remaining(self, timeout: float | None) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise httpcore.ReadTimeout("Webhook response deadline exceeded.")
        return min(remaining, timeout) if timeout is not None else remaining


class _LimitedResponseStream(httpx.SyncByteStream):
    def __init__(self, response: httpcore.Response, *, limit: int, deadline: float):
        self.response = response
        self.limit = limit
        self.deadline = deadline

    def __iter__(self):
        size = 0
        for chunk in self.response.stream:
            if time.monotonic() > self.deadline:
                raise WebhookFailure(
                    "response_timeout", permanent=False, http_status=self.response.status,
                )
            size += len(chunk)
            if size > self.limit:
                raise WebhookFailure(
                    "response_too_large", permanent=True, http_status=self.response.status,
                )
            yield chunk

    def close(self):
        self.response.close()


class DNSPinnedHTTPTransport(httpx.BaseTransport):
    def __init__(
        self,
        hostname: str,
        *,
        connect_timeout: float,
        response_timeout: float,
        max_response_bytes: int,
        addresses: list[str],
    ):
        self.hostname = hostname.lower().rstrip(".")
        self.connect_timeout = connect_timeout
        self.response_timeout = response_timeout
        self.max_response_bytes = max_response_bytes
        backend = PinnedNetworkBackend(
            self.hostname,
            addresses,
            connect_timeout=connect_timeout,
            response_timeout=response_timeout,
        )
        context = ssl.create_default_context(cafile=certifi.where())
        self.pool = httpcore.ConnectionPool(
            ssl_context=context,
            max_connections=1,
            max_keepalive_connections=0,
            keepalive_expiry=0,
            retries=0,
            network_backend=backend,
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if (
            request.url.scheme != "https"
            or request.url.host.lower().rstrip(".") != self.hostname
            or request.url.port not in (None, 443)
            or request.url.query
        ):
            raise WebhookFailure("destination_mismatch", permanent=True)
        core_request = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        try:
            response = self.pool.handle_request(core_request)
        except httpcore.TimeoutException:
            raise WebhookFailure("request_timeout", permanent=False) from None
        except httpcore.ConnectError:
            raise WebhookFailure("connect_failure", permanent=False) from None
        except httpcore.NetworkError:
            raise WebhookFailure("network_failure", permanent=False) from None
        except httpcore.RemoteProtocolError:
            raise WebhookFailure("invalid_response", permanent=False) from None

        headers = httpx.Headers(response.headers)
        content_lengths = headers.get_list("content-length")
        if len(content_lengths) > 1:
            response.close()
            raise WebhookFailure("invalid_response", permanent=False, http_status=response.status)
        if content_lengths:
            try:
                if int(content_lengths[0]) > self.max_response_bytes:
                    response.close()
                    raise WebhookFailure(
                        "response_too_large", permanent=True, http_status=response.status,
                    )
            except ValueError:
                response.close()
                raise WebhookFailure(
                    "invalid_response", permanent=False, http_status=response.status,
                ) from None
        if headers.get("content-encoding", "identity").lower() not in ("", "identity"):
            response.close()
            raise WebhookFailure(
                "compressed_response_rejected", permanent=True, http_status=response.status,
            )
        stream = _LimitedResponseStream(
            response,
            limit=self.max_response_bytes,
            deadline=time.monotonic() + self.response_timeout,
        )
        return httpx.Response(
            status_code=response.status,
            headers=headers,
            stream=stream,
            extensions=response.extensions,
        )

    def close(self):
        self.pool.close()


class ExternalWebhookTransport:
    def __init__(self, settings, *, resolver=None):
        self.settings = settings
        self.resolver = resolver

    def post(self, url: str, body: bytes, headers: dict[str, str]) -> WebhookResponse:
        if len(body) > self.settings.webhook_max_request_bytes:
            raise WebhookFailure("request_too_large", permanent=True)
        parsed = urlsplit(url)
        try:
            hostname = domain(parsed.hostname or "")
            port = parsed.port or 443
        except (UnicodeError, ValueError):
            raise WebhookFailure("invalid_destination", permanent=True) from None
        if (
            parsed.scheme != "https"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or port != 443
            or parsed.hostname != hostname
        ):
            raise WebhookFailure("invalid_destination", permanent=True)
        addresses = resolve_public_addresses(
            hostname, port, timeout=self.settings.webhook_connect_timeout_seconds, resolver=self.resolver,
        )
        transport = DNSPinnedHTTPTransport(
            hostname,
            connect_timeout=self.settings.webhook_connect_timeout_seconds,
            response_timeout=self.settings.webhook_response_timeout_seconds,
            max_response_bytes=self.settings.webhook_max_response_bytes,
            addresses=addresses,
        )
        timeout = httpx.Timeout(
            connect=self.settings.webhook_connect_timeout_seconds,
            read=self.settings.webhook_response_timeout_seconds,
            write=self.settings.webhook_connect_timeout_seconds,
            pool=self.settings.webhook_connect_timeout_seconds,
        )
        try:
            with httpx.Client(
                transport=transport,
                timeout=timeout,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                response = client.post(
                    url,
                    content=body,
                    headers={**headers, "Accept-Encoding": "identity"},
                )
                response.read()
                return WebhookResponse(response.status_code, response.headers)
        except WebhookFailure:
            raise
        except httpx.TimeoutException:
            raise WebhookFailure("request_timeout", permanent=False) from None
        except httpcore.TimeoutException:
            raise WebhookFailure("request_timeout", permanent=False) from None
        except httpcore.NetworkError:
            raise WebhookFailure("network_failure", permanent=False) from None
        except httpx.TransportError:
            raise WebhookFailure("network_failure", permanent=False) from None
