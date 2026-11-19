# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Connector plumbing (design 9.2, task M1): the HTTP client, the token, the circuit breaker and the outbox.

- Token: read from the environment variable `token_env` on every call (a rotated token needs no restart), or, when
  `token_keyring` names a keyring service and the optional `keyring` package is installed, from that service under
  the same name. It is sent as `Authorization: Bearer` and never written anywhere: the HTTP log line records method,
  path and status only, and every error text is redacted before it reaches an event.
- Transport: `urllib.request`, JSON in and out, a timeout, no redirects (a redirect would carry the token to another
  address), a bounded response size. No new dependency.
- Failure: every error is a `ConnectorError` with a `kind`. Three consecutive failures open the circuit for the rest
  of the run; `auth` (401, 403 or no token) opens it at once. Callers fall back to the built-in answer.
- Outbox: writes Mahmoud OS must eventually see (escalations, council mirrors, allowance releases) are queued as
  append-only events and flushed between run iterations, so an outage delays them instead of losing them. A write
  whose outcome is unknown (a timeout after sending) is never repeated when repeating could create a duplicate.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

LOG = logging.getLogger("agent_factory.connectors")
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
FAILURE_THRESHOLD = 3
MAX_DELIVERY_FAILURES = 5
RETRYABLE = frozenset({"unreachable", "throttled", "unavailable", "auth", "circuit"})
AMBIGUOUS = frozenset({"timeout", "network", "server"})


class ConnectorError(RuntimeError):
    """`kind`: auth, unreachable, timeout, network, throttled, unavailable, server, rejected, schema, circuit."""

    def __init__(self, kind: str, detail: str, status: int | None = None, answer: Any = None):
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail
        self.status = status
        self.answer = answer  # the parsed JSON body of an HTTP error, when it had one (never logged)


def read_token(token_env: str, token_keyring: str | None = None) -> str | None:
    value = (os.environ.get(token_env) or "").strip()
    if value or not token_keyring:
        return value or None
    try:
        import keyring  # optional; never a dependency of agent-factory
    except ImportError:
        return None
    try:
        stored = keyring.get_password(token_keyring, token_env)
    except Exception:  # noqa: BLE001 - a broken keyring backend means "no token", never a crash
        return None
    return (stored or "").strip() or None


def redact(text: str, *secrets: str | None) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102 - stdlib signature
        return None  # urllib then raises HTTPError for the 3xx status


NO_REDIRECTS = urllib.request.build_opener(_NoRedirect)  # every request that may carry the token uses this


def _kind_of(status: int) -> str:
    if status in (401, 403):
        return "auth"
    if status == 429:
        return "throttled"
    if status == 503:
        return "unavailable"  # refused before processing: safe to send again
    if status >= 500:
        return "server"  # 500, and a gateway's 502/504 after the upstream may have committed: outcome unknown
    return "rejected"


def _network_kind(reason: Any) -> str:
    if isinstance(reason, TimeoutError):
        return "timeout"
    if isinstance(reason, ConnectionRefusedError | socket.gaierror):
        return "unreachable"  # nothing reached the server: safe to send again
    return "network"


def _error_body(exc: urllib.error.HTTPError) -> Any:
    try:
        raw = exc.read(64 * 1024)
        return json.loads(raw.decode("utf-8")) if raw else None
    except (OSError, ValueError, http.client.HTTPException):
        return None


class Http:
    """One JSON call per `call`; the token is resolved per call by `token()`."""

    def __init__(self, base_url: str, timeout: float, token: Callable[[], str | None], user_agent: str):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._token = token
        self.user_agent = user_agent

    def call(self, method: str, path: str, *, query: Mapping[str, str] | None = None, body: Any = None) -> Any:
        token = self._token()
        if not token:
            raise ConnectorError("auth", "no token in the configured environment variable or keyring")
        url = self.base_url + path + ("?" + urllib.parse.urlencode(dict(query)) if query else "")
        headers = {"Accept": "application/json", "Authorization": f"Bearer {token}", "User-Agent": self.user_agent}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)  # noqa: S310 - http(s) only
        status: int | str = "error"
        try:
            with NO_REDIRECTS.open(request, timeout=self.timeout) as response:  # nosec B310 - scheme checked in config
                status = response.status
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            status = exc.code
            answer = _error_body(exc)
            raise ConnectorError(
                _kind_of(exc.code), f"HTTP {exc.code} from {method} {path}", exc.code, answer
            ) from None
        except urllib.error.URLError as exc:
            kind = _network_kind(exc.reason)
            raise ConnectorError(kind, f"{method} {path}: {redact(str(exc.reason), token)}") from None
        except TimeoutError:
            raise ConnectorError("timeout", f"{method} {path}: timed out after {self.timeout}s") from None
        except OSError as exc:
            raise ConnectorError("network", f"{method} {path}: {redact(str(exc), token)}") from None
        except http.client.HTTPException as exc:  # e.g. IncompleteRead: a truncated (chunked) response
            raise ConnectorError("network", f"{method} {path}: {type(exc).__name__}") from None
        finally:
            LOG.info("mahmoud-os %s %s -> %s", method, path, status)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ConnectorError("schema", f"{method} {path}: response larger than {MAX_RESPONSE_BYTES} bytes")
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ConnectorError("schema", f"{method} {path}: response is not JSON") from None


class Circuit:
    """Consecutive failures open the circuit for the rest of the run; an auth failure opens it at once."""

    def __init__(self, threshold: int = FAILURE_THRESHOLD):
        self.threshold = threshold
        self.failures = 0
        self.reason: str | None = None
        self._lock = threading.Lock()

    @property
    def open(self) -> bool:
        return self.reason is not None

    def success(self) -> None:
        with self._lock:
            if self.reason is None:
                self.failures = 0

    def failure(self, error: ConnectorError) -> bool:
        """Count a failure; True when this one opened the circuit."""
        with self._lock:
            if self.reason is not None:
                return False
            self.failures += 1
            if error.kind == "auth" or self.failures >= self.threshold:
                self.reason = f"{error.kind} after {self.failures} consecutive failure(s): {error.detail}"
                return True
            return False


# ---------------------------------------------------------------------------------------------------------------
# Small response checks: a connector answer that does not have the shape the adapter reads is a failure.


def expect(value: Any, shape: Mapping[str, Any], where: str) -> dict[str, Any]:
    """`shape` maps a key to a type or a tuple of types (`type(None)` for optional keys that may be absent)."""
    if not isinstance(value, dict):
        raise ConnectorError("schema", f"{where}: expected an object, got {type(value).__name__}")
    for key, types in shape.items():
        allowed = types if isinstance(types, tuple) else (types,)
        present = value.get(key)
        if present is None and type(None) in allowed:
            continue
        if not isinstance(present, allowed) or isinstance(present, bool) and bool not in allowed:
            raise ConnectorError("schema", f"{where}: `{key}` has the wrong type")
    return value


def expect_list(value: Any, where: str) -> list[Any]:
    if not isinstance(value, list):
        raise ConnectorError("schema", f"{where}: expected a list, got {type(value).__name__}")
    return value


# ---------------------------------------------------------------------------------------------------------------
# Outbox on the append-only events table


QUEUED, PROGRESS, DELIVERED, FAILED, ABANDONED = (
    "connector.queued",
    "connector.progress",
    "connector.delivered",
    "connector.failed",
    "connector.abandoned",
)


@dataclass
class Job:
    id: str
    ticket_id: str | None
    use: str
    op: str
    payload: dict[str, Any]
    failures: int = 0
    progress: dict[str, Any] = field(default_factory=dict)


def _by_id(events: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        out.setdefault(str(event["data"].get("id")), []).append(event)
    return out


def queued_ids(store: Any, ticket_id: str | None = None) -> set[str]:
    return {str(e["data"].get("id")) for e in store.events(ticket_id, QUEUED)}


def enqueue(store: Any, ticket_id: str | None, job_id: str, use: str, op: str, payload: dict[str, Any]) -> bool:
    """Queue a write once per `job_id`; False when it was queued before."""
    if job_id in queued_ids(store, ticket_id):
        return False
    store.event(ticket_id, QUEUED, {"id": job_id, "use": use, "op": op, "payload": payload})
    return True


def pending(store: Any) -> list[Job]:
    done = set(_by_id(store.events(None, DELIVERED))) | set(_by_id(store.events(None, ABANDONED)))
    failures = _by_id(store.events(None, FAILED))
    progress = _by_id(store.events(None, PROGRESS))
    jobs = []
    for event in store.events(None, QUEUED):
        data = event["data"]
        job_id = str(data.get("id"))
        if job_id in done:
            continue
        merged: dict[str, Any] = {}
        for step in progress.get(job_id, []):
            merged.update(step["data"].get("state") or {})
        jobs.append(
            Job(
                id=job_id,
                ticket_id=event.get("ticket_id"),
                use=str(data.get("use")),
                op=str(data.get("op")),
                payload=dict(data.get("payload") or {}),
                failures=len(failures.get(job_id, [])),
                progress=merged,
            )
        )
    return jobs


def delivered(store: Any, ticket_id: str | None, job_id: str) -> dict[str, Any] | None:
    for event in reversed(store.events(ticket_id, DELIVERED)):
        if event["data"].get("id") == job_id:
            return dict(event["data"].get("result") or {})
    return None
