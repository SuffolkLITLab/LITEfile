import asyncio
import json

import pytest
from django.core.asgi import get_asgi_application
from django.test import override_settings
from django.urls import reverse

from efile.request_limits import FORM_OVERHEAD_BYTES, RequestBodyLimit, body_limit

MB = 1024 * 1024


@pytest.mark.parametrize(
    ("url", "files"),
    [
        (reverse("upload_documents", kwargs={"jurisdiction": "illinois"}), 50 * MB),
        (reverse("document_checklist", kwargs={"jurisdiction": "illinois"}), 50 * MB),
        (reverse("waiver_documents", kwargs={"jurisdiction": "vermont"}), 25 * MB),
        (reverse("external_handoff"), 500 * MB),
        (reverse("handoff_replace_documents"), 500 * MB),
        (reverse("payment", kwargs={"jurisdiction": "illinois"}), 2621440),
        ("/api/payment-fees/", 2621440),
    ],
)
def test_only_upload_routes_accept_files(url, files):
    assert body_limit(url) == files + FORM_OVERHEAD_BYTES


def send_request(application, chunks, headers=()):
    """Call an ASGI application with a body in ``chunks``; return what it sent and read."""
    messages = [
        {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
        for index, chunk in enumerate(chunks)
    ]
    read, sent = [], []

    async def receive():
        if messages:
            read.append(messages[0])
            return messages.pop(0)
        await asyncio.sleep(3600)

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/jurisdiction/illinois/waiver-documents/",
        "query_string": b"",
        "headers": [(b"host", b"testserver"), *headers],
    }
    asyncio.run(application(scope, receive, send))
    return sent, read


@pytest.fixture
def small_limits():
    with override_settings(MAX_FILE_SIZE=0):
        yield FORM_OVERHEAD_BYTES


async def echo_length(scope, receive, send):
    length = 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return
        length += len(message["body"])
        if not message["more_body"]:
            break
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": str(length).encode()})


def test_a_body_at_the_limit_arrives_whole(small_limits):
    sent, _ = send_request(RequestBodyLimit(echo_length), [b"x" * (small_limits - 1), b"x"])
    assert sent[0]["status"] == 200
    assert sent[1]["body"] == str(small_limits).encode()


def test_a_declared_oversize_body_is_refused_unread(small_limits):
    headers = [(b"content-length", str(small_limits + 1).encode())]
    sent, read = send_request(RequestBodyLimit(echo_length), [b"x"], headers)
    assert sent[0]["status"] == 413
    assert "too large" in json.loads(sent[1]["body"])["error"]
    assert read == []


@pytest.mark.parametrize("application", [echo_length, get_asgi_application()], ids=["plain", "django"])
def test_an_undeclared_oversize_body_stops_at_the_limit(small_limits, application):
    sent, read = send_request(RequestBodyLimit(application), [b"x" * small_limits, b"x", b"x" * 100])
    assert [message["type"] for message in sent] == ["http.response.start", "http.response.body"]
    assert sent[0]["status"] == 413
    assert len(read) == 2
