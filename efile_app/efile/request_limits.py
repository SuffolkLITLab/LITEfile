"""Refuse a request body that is too large, before Django receives it.

Django's ASGI handler writes the whole body to a temporary file before any view,
sign-in check or per-file limit runs. These caps stop an oversized upload at its
declared length, or as soon as the bytes received pass the cap, so it does not
cost disk space or server time. They are a backstop: the upload pages check the
same limits in the browser, and the views still check each file.
"""

import json
import re

from django.conf import settings

# Room for multipart boundaries, form fields and handoff metadata.
FORM_OVERHEAD_BYTES = 1024 * 1024

_BATCH_UPLOAD = re.compile(r"/jurisdiction/[^/]+/(?:upload-documents|document-checklist)/")
_ONE_FILE_UPLOAD = re.compile(r"/jurisdiction/[^/]+/waiver-documents/")
_HANDOFF = re.compile(r"/api/handoffs/v1/(?:documents/)?")


def body_limit(path):
    """The most bytes a request to ``path`` may send."""
    if _BATCH_UPLOAD.fullmatch(path):
        files = settings.DOCUMENT_PREPARATION_BATCH_BYTES
    elif _ONE_FILE_UPLOAD.fullmatch(path):
        files = settings.MAX_FILE_SIZE
    elif _HANDOFF.fullmatch(path):
        files = settings.LITEFILE_HANDOFF_MAX_DOCUMENTS * settings.MAX_FILE_SIZE
    else:
        # No other route takes files, and Django already limits other data.
        files = settings.DATA_UPLOAD_MAX_MEMORY_SIZE
    return files + FORM_OVERHEAD_BYTES


async def _refuse(send):
    body = json.dumps(
        {"success": False, "error": "This upload is too large. Choose fewer or smaller files and try again."}
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class RequestBodyLimit:
    """ASGI middleware that applies ``body_limit`` to each HTTP request."""

    def __init__(self, application):
        self.application = application

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.application(scope, receive, send)
            return
        limit = body_limit(scope["path"])
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            await _refuse(send)
            return
        received = 0
        too_large = False

        async def limited_receive():
            nonlocal received, too_large
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # Django stops reading, discards what it saved and sends
                    # nothing, which leaves the answer to this middleware.
                    too_large = True
                    return {"type": "http.disconnect"}
            return message

        await self.application(scope, limited_receive, send)
        if too_large:
            await _refuse(send)
