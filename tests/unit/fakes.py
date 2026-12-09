"""A fake model client for unit tests: plays back scripted replies, records every request."""

from types import SimpleNamespace as NS

import anthropic
import httpx2  # the HTTP library the SDK uses; its errors are built from these objects

_REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
_STATUS_ERRORS = {
    400: anthropic.BadRequestError, 401: anthropic.AuthenticationError, 429: anthropic.RateLimitError,
    500: anthropic.InternalServerError, 529: anthropic.OverloadedError,
}


def api_error(status):
    """The exception the SDK raises for an HTTP error status, e.g. api_error(529) → OverloadedError."""
    response = httpx2.Response(status, request=_REQUEST)
    return _STATUS_ERRORS.get(status, anthropic.APIStatusError)(f"HTTP {status}", response=response, body=None)


def connection_error():
    return anthropic.APIConnectionError(request=_REQUEST)


def tool_use(name, input, id="tu"):
    return NS(type="tool_use", name=name, input=input, id=id)


def reply(*blocks):
    return NS(content=list(blocks), stop_reason="tool_use", usage=NS(input_tokens=10, output_tokens=5))


def text_reply(text="I'm done"):
    return NS(content=[NS(type="text", text=text)], stop_reason="end_turn", usage=NS(input_tokens=1, output_tokens=1))


class FakeClient:
    """Each create() call returns the next scripted item (or raises it, if it's an exception)."""

    def __init__(self, script):
        self.script = iter(script)
        self.requests = []
        self.options = []  # what with_options() was called with, per request
        self.messages = self

    def with_options(self, **kwargs):
        self.options.append(kwargs)
        return self

    def create(self, **kwargs):
        # Snapshot: the loop keeps appending to the same conversation list after this call.
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        item = next(self.script)
        if isinstance(item, Exception):
            raise item
        return item
