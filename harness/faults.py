"""Staged failures for M2 (D-030): a tool exception and an API failure, each fired once per run.

Like D-002's and D-025's faults, each one is recorded with a fault_injected event when it fires
(the orchestrator passes `on_fire`, which emits it), so a staged failure is never mistaken for
a real one.

- ToolFault: the first call to one tool raises before the tool does anything, so the model
  sees the error and nothing was written (D-028: tool errors go to the model).
- ApiFault: wraps the client; the first model call fails with an HTTP error status, exactly
  as the SDK would raise it (D-028: 529 is retried by code).
"""

from collections.abc import Callable

import anthropic
import httpx2  # the HTTP library the SDK is built on; its errors are made from these objects

_REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
_STATUS_ERRORS = {
    400: anthropic.BadRequestError,
    401: anthropic.AuthenticationError,
    429: anthropic.RateLimitError,
    500: anthropic.InternalServerError,
    529: anthropic.OverloadedError,
}


def api_status_error(status: int, message: str | None = None) -> anthropic.APIStatusError:
    """The exception the SDK raises for an HTTP error status, e.g. 529 → OverloadedError."""
    response = httpx2.Response(status, request=_REQUEST)
    cls = _STATUS_ERRORS.get(status, anthropic.APIStatusError)
    return cls(message or f"HTTP {status}", response=response, body=None)


class InjectedToolError(OSError):
    pass


class ToolFault:
    """Makes the first call to `tool` raise. Passed to every Toolbox of the run."""

    def __init__(self, tool: str, on_fire: Callable[[str], None]):
        self.tool, self.on_fire, self.fired = tool, on_fire, False

    def __call__(self, name: str, input: dict) -> None:
        if self.fired or name != self.tool:
            return
        self.fired = True
        self.on_fire(f"first {self.tool} call ({input.get('path', '?')}) raised before doing anything")
        raise InjectedToolError(f"injected fault: {self.tool} failed before doing anything; nothing was changed")


class ApiFault:
    """A client whose first model call fails with `status`; every other call goes to the real client."""

    def __init__(self, client, status: int, on_fire: Callable[[str], None]):
        self.client, self.status, self.on_fire, self.fired = client, status, on_fire, False

    def with_options(self, **options) -> "_FaultyRequest":
        return _FaultyRequest(self, self.client.with_options(**options))


class _FaultyRequest:
    def __init__(self, fault: ApiFault, inner):
        self.fault, self.inner = fault, inner
        self.messages = self  # the agent loop calls client.with_options(...).messages.create(...)

    def create(self, **kwargs):
        f = self.fault
        if not f.fired:
            f.fired = True
            f.on_fire(f"model call failed with HTTP {f.status}")
            raise api_status_error(f.status, f"injected fault: HTTP {f.status}")
        return self.inner.messages.create(**kwargs)
