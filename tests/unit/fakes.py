"""A fake model client for unit tests: plays back scripted replies, records every request."""

from types import SimpleNamespace as NS

import anthropic

from harness.faults import _REQUEST, api_status_error


def api_error(status):
    """The exception the SDK raises for an HTTP error status, e.g. api_error(529) → OverloadedError."""
    return api_status_error(status)


def connection_error():
    return anthropic.APIConnectionError(request=_REQUEST)


class SimulatedCrash(BaseException):
    """Stands in for a killed process: not an Exception, so no handler in the harness catches it."""


def crash():
    raise SimulatedCrash()


def tool_use(name, input, id="tu"):
    return NS(type="tool_use", name=name, input=input, id=id)


def reply(*blocks):
    return NS(content=list(blocks), stop_reason="tool_use", usage=NS(input_tokens=10, output_tokens=5))


def searched(query, urls=("https://example.com/a",), id="srv"):
    """The two blocks of one server-side web search (D-044): the call, then its results."""
    return (NS(type="server_tool_use", name="web_search", input={"query": query}, id=id),
            NS(type="web_search_tool_result", tool_use_id=id, content=[NS(url=u) for u in urls]))


def search_failed(query, code="max_uses_exceeded", id="srv"):
    return (NS(type="server_tool_use", name="web_search", input={"query": query}, id=id),
            NS(type="web_search_tool_result", tool_use_id=id, content=NS(error_code=code)))


def paused(*blocks):
    """The server stopped its own tool loop mid-turn; the client sends the conversation back as is."""
    return NS(content=list(blocks), stop_reason="pause_turn", usage=NS(input_tokens=1, output_tokens=1))


def text_reply(text="I'm done"):
    return NS(content=[NS(type="text", text=text)], stop_reason="end_turn", usage=NS(input_tokens=1, output_tokens=1))


class FakeClient:
    """Each create() call returns the next scripted item (or raises it, if it's an exception)."""

    def __init__(self, script):
        self.script = iter(script)
        self.requests = []
        self.options = []  # what with_options() was called with, per request
        self.messages = self
        self.beta = self  # client.beta.messages.create: same fake

    def with_options(self, **kwargs):
        self.options.append(kwargs)
        return self

    def create(self, **kwargs):
        # Snapshot: the loop keeps appending to the same conversation list after this call.
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        item = next(self.script)
        if isinstance(item, BaseException):
            raise item
        return item
