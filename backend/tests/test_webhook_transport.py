import socket

import httpcore
import pytest

from app.services.webhook_transport import (
    PinnedNetworkBackend,
    WebhookFailure,
    resolve_public_addresses,
)


def answer(ip):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    address = (ip, 443, 0, 0) if family == socket.AF_INET6 else (ip, 443)
    return family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", address


def test_dns_resolution_returns_only_public_addresses():
    assert resolve_public_addresses(
        "hooks.example.org", resolver=lambda *_args, **_kwargs: [answer("8.8.8.8")]
    ) == ["8.8.8.8"]

    with pytest.raises(WebhookFailure, match="non_public_destination"):
        resolve_public_addresses(
            "hooks.example.org",
            resolver=lambda *_args, **_kwargs: [answer("8.8.8.8"), answer("127.0.0.1")],
        )


def test_reserved_domains_are_rejected_without_dns_lookup():
    called = False

    def resolver(*_args, **_kwargs):
        nonlocal called
        called = True
        return [answer("8.8.8.8")]

    with pytest.raises(WebhookFailure, match="reserved_or_invalid_destination"):
        resolve_public_addresses("hooks.example.test", resolver=resolver)
    assert not called


def test_connection_uses_the_prevalidated_pinned_address(monkeypatch):
    connected = []
    stream = object()

    def fake_connect(_self, host, port, **_kwargs):
        connected.append((host, port))
        return stream

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", fake_connect)
    backend = PinnedNetworkBackend(
        "hooks.example.org", ["8.8.8.8"], connect_timeout=3, response_timeout=5,
    )

    wrapped = backend.connect_tcp("hooks.example.org", 443, timeout=1)
    assert wrapped.stream is stream
    assert connected == [("8.8.8.8", 443)]
    with pytest.raises(httpcore.ConnectError):
        backend.connect_tcp("internal.example.org", 443, timeout=1)
