"""HubSpot HTTP client: global rate limiting, bounded concurrency, retries.

Every HubSpot API call in the exporter goes through `HubSpotClient.request`, so the
limits below apply across all steps running in parallel:

* A sliding 10-second window caps calls at `requests_per_10s * rate_limit_safety`
  (HubSpot enforces its burst limit over a rolling 10s window).
* CRM search endpoints get a separate per-second window (HubSpot limits them separately).
* A semaphore caps in-flight requests.
* 429 responses pause *all* callers until the window clears (Retry-After if given).
* When the daily quota (from response headers or our own count) drops below the
  reserve, the client raises DailyLimitReached; the runner stops cleanly and the run
  can be resumed the next day.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from collections import deque
from typing import Any, AsyncIterator

import httpx

from .config import Config

log = logging.getLogger("http")

RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}
SEARCH_PATH = re.compile(r"^/crm/v3/objects/[^/]+/search")


# HubSpot echoes the start of the key in some errors ("This oauth-token (pat-na2-1234...)").
_TOKEN_FRAGMENT = re.compile(r"\bpat-[a-z]{2}\d-[0-9a-f-]+", re.I)


def redact(text: str) -> str:
    return _TOKEN_FRAGMENT.sub("pat-***", text or "")


class HubSpotError(Exception):
    def __init__(self, status: int, method: str, path: str, body: str):
        self.status = status
        self.method = method
        self.path = path
        self.body = redact(body)[:2000]
        super().__init__(f"HubSpot {method} {path} -> {status}: {self.body[:500]}")


class NotFound(HubSpotError):
    pass


_GRANULAR = re.compile(r'"requiredGranularScopes"\s*:\s*\[([^\]]*)\]')
_ONE_OF = re.compile(r"requires (?:one|any|all) of:?\s*\[([^\]]*)\]")


def required_scopes(body: str) -> list[str]:
    """Scopes named in a HubSpot 403 body, e.g. requiredGranularScopes ["a","b"] or
    "requires one of: [a,b]". Any one of them is enough. Empty if HubSpot names none
    (e.g. "isn't available for public use" or a plan limit)."""
    for rx in (_GRANULAR, _ONE_OF):
        m = rx.search(body or "")
        if m:
            return [x.strip().strip('"') for x in m.group(1).split(",") if x.strip().strip('"')]
    return []


class Forbidden(HubSpotError):
    """403: missing scope, or the portal's tier lacks the feature. Skips that step only."""

    @property
    def missing_scopes(self) -> list[str]:
        return required_scopes(self.body)


class UnexpectedResponse(HubSpotError):
    """A 2xx response that doesn't have the shape the endpoint documents (e.g. no `results`).

    Counted as a failure, never as "0 records".
    """


class AuthenticationFailed(Exception):
    """401: HubSpot rejected the credential (wrong, expired, or revoked key).

    Fatal for the whole run. Deliberately not a HubSpotError, so no step-level handler
    can swallow it.
    """

    def __init__(self, method: str, path: str, body: str):
        self.method, self.path, self.body = method, path, redact(body)[:500]
        super().__init__(f"HubSpot rejected the API key (401) on {method} {path}: {self.body[:300]}")


class DailyLimitReached(Exception):
    pass


class SlidingWindowLimiter:
    def __init__(self, max_calls: int, window_sec: float):
        self.max_calls = max(1, max_calls)
        self.window = window_sec
        self.calls: deque[float] = deque()
        self.lock = asyncio.Lock()

    async def acquire(self) -> None:
        while True:
            async with self.lock:
                now = time.monotonic()
                while self.calls and now - self.calls[0] >= self.window:
                    self.calls.popleft()
                if len(self.calls) < self.max_calls:
                    self.calls.append(now)
                    return
                wait = self.window - (now - self.calls[0]) + 0.01
            await asyncio.sleep(wait)


class HubSpotClient:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.base = cfg.hubspot_base_url.rstrip("/")
        self.limiter = SlidingWindowLimiter(int(cfg.requests_per_10s * cfg.rate_limit_safety), 10.0)
        self.search_limiter = SlidingWindowLimiter(max(1, cfg.search_requests_per_sec - 1), 1.0)
        self.sem = asyncio.Semaphore(cfg.derived_concurrency)
        self.download_sem = asyncio.Semaphore(cfg.file_download_concurrency)
        self._pause_until = 0.0
        self._daily_stop = False
        limits = httpx.Limits(max_connections=cfg.derived_concurrency + cfg.file_download_concurrency + 4)
        # Auth: a static token (Service Key / private app), or a personal access key that is
        # exchanged for a short-lived access token and refreshed before it expires.
        self._token: str | None = cfg.hubspot_token or None
        self._token_expires = float("inf") if self._token else 0.0
        self._token_lock = asyncio.Lock()
        self.client = httpx.AsyncClient(
            base_url=self.base,
            headers={
                "Accept": "application/json",
                "User-Agent": "hubspot-full-export/1.0",
            },
            timeout=httpx.Timeout(cfg.request_timeout, connect=30.0),
            limits=limits,
        )
        # A separate client, without the HubSpot token, for signed/CDN file URLs.
        self.download_client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=30.0), follow_redirects=True)
        # Stats
        self.calls_made = 0
        self.calls_429 = 0
        self.calls_retried = 0
        self.daily_remaining: int | None = None
        self.window_remaining: int | None = None
        self.started = time.monotonic()

    async def close(self) -> None:
        await self.client.aclose()
        await self.download_client.aclose()

    # ------------------------------------------------------------------ auth

    async def access_token(self, force: bool = False) -> str:
        if self._token and not force and time.time() < self._token_expires - 300:
            return self._token
        async with self._token_lock:
            if self._token and not force and time.time() < self._token_expires - 300:
                return self._token
            pak = self.cfg.personal_access_key
            if not pak:
                if self._token:
                    return self._token
                raise SystemExit("No HubSpot credential configured")
            for attempt in range(1, self.cfg.max_retries + 1):
                try:
                    resp = await self.client.post("/localdevauth/v1/auth/refresh",
                                                  json={"encodedOAuthRefreshToken": pak})
                except httpx.TransportError:
                    await asyncio.sleep(_backoff(attempt))
                    continue
                if resp.status_code == 200:
                    data = resp.json()
                    self._token = data["oauthAccessToken"]
                    self._token_expires = int(data.get("expiresAtMillis", 0)) / 1000 or time.time() + 1800
                    log.info("personal access key exchanged; token valid until %s",
                             time.strftime("%H:%M:%S", time.localtime(self._token_expires)))
                    return self._token
                if resp.status_code in RETRYABLE_STATUS:
                    await asyncio.sleep(_backoff(attempt))
                    continue
                raise AuthenticationFailed("POST", "/localdevauth/v1/auth/refresh",
                                           "personal access key exchange failed: " + resp.text[:300])
            raise HubSpotError(503, "POST", "/localdevauth/v1/auth/refresh", "token exchange kept failing")

    # ------------------------------------------------------------------ core

    def _check_daily(self) -> None:
        if self._daily_stop:
            raise DailyLimitReached("Daily API limit reserve reached")
        if self.calls_made >= self.cfg.daily_limit - self.cfg.daily_reserve:
            self._daily_stop = True
            raise DailyLimitReached(f"Made {self.calls_made} calls; daily budget {self.cfg.daily_limit} minus reserve reached")

    async def _wait_pause(self) -> None:
        delay = self._pause_until - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)

    def _read_rate_headers(self, resp: httpx.Response) -> None:
        h = resp.headers
        try:
            if "x-hubspot-ratelimit-daily-remaining" in h:
                self.daily_remaining = int(h["x-hubspot-ratelimit-daily-remaining"])
                if self.daily_remaining <= self.cfg.daily_reserve:
                    self._daily_stop = True
            if "x-hubspot-ratelimit-remaining" in h:
                self.window_remaining = int(h["x-hubspot-ratelimit-remaining"])
                # Someone else (another integration on the same app) may be eating the window.
                if self.window_remaining <= 2:
                    interval = int(h.get("x-hubspot-ratelimit-interval-milliseconds", "10000")) / 1000
                    self._pause_until = max(self._pause_until, time.monotonic() + min(interval, 10.0) / 2)
        except ValueError:
            pass

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        raw: bool = False,
        ok_statuses: tuple[int, ...] = (),
        headers: dict[str, str] | None = None,
        files: Any = None,
        data: Any = None,
    ) -> Any:
        """Make one API call with retries. Returns parsed JSON (or bytes when raw=True).

        Returns None for 204 or for statuses listed in ok_statuses.
        """
        attempt = 0
        refreshed = False
        is_search = bool(SEARCH_PATH.match(path))
        while True:
            hdrs = {"Authorization": f"Bearer {await self.access_token()}", **(headers or {})}
            self._check_daily()
            await self._wait_pause()
            if is_search:
                await self.search_limiter.acquire()
            await self.limiter.acquire()
            try:
                async with self.sem:
                    self.calls_made += 1
                    resp = await self.client.request(method, path, params=_clean(params), json=json_body,
                                                     headers=hdrs, files=files, data=data)
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                attempt += 1
                if attempt > self.cfg.max_retries:
                    raise
                self.calls_retried += 1
                delay = _backoff(attempt)
                log.warning("network error %s %s (%s); retry %d in %.1fs", method, path, exc.__class__.__name__, attempt, delay)
                await asyncio.sleep(delay)
                continue

            self._read_rate_headers(resp)
            status = resp.status_code

            if status < 300:
                if status == 204 or not resp.content:
                    return None
                if raw:
                    return resp.content
                return resp.json()

            if status in ok_statuses:
                return None

            body = resp.text
            if status == 429:
                self.calls_429 += 1
                if "DAILY" in body.upper() and "policyName" in body:
                    self._daily_stop = True
                    raise DailyLimitReached(f"HubSpot reported daily limit: {body[:300]}")
                retry_after = _retry_after(resp) or 10.0
                self._pause_until = max(self._pause_until, time.monotonic() + retry_after)
                attempt += 1
                if attempt > self.cfg.max_retries * 2:
                    raise HubSpotError(status, method, path, body)
                log.warning("429 on %s %s; all requests paused %.1fs (attempt %d)", method, path, retry_after, attempt)
                continue

            if status in RETRYABLE_STATUS:
                attempt += 1
                if attempt > self.cfg.max_retries:
                    raise HubSpotError(status, method, path, body)
                self.calls_retried += 1
                delay = _backoff(attempt)
                log.warning("%d on %s %s; retry %d in %.1fs", status, method, path, attempt, delay)
                await asyncio.sleep(delay)
                continue

            if status == 401 and self.cfg.personal_access_key and not refreshed:
                refreshed = True
                await self.access_token(force=True)
                continue
            if status == 401:
                raise AuthenticationFailed(method, path, body)
            if status == 403:
                raise Forbidden(status, method, path, body)
            if status == 404:
                raise NotFound(status, method, path, body)
            raise HubSpotError(status, method, path, body)

    async def get(self, path: str, params: dict[str, Any] | None = None, **kw: Any) -> Any:
        return await self.request("GET", path, params=params, **kw)

    async def post(self, path: str, body: Any, params: dict[str, Any] | None = None, **kw: Any) -> Any:
        return await self.request("POST", path, params=params, json_body=body, **kw)

    # ------------------------------------------------------------- pagination

    async def paginate_after(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        results_key: str = "results",
        start_after: str | None = None,
        limit: int = 100,
        meta: dict | None = None,
    ) -> AsyncIterator[tuple[list[dict], str | None]]:
        """Yield (records, next_cursor) for cursor-paged GET endpoints.

        Follows `paging.next.after`; some endpoints (HubDB rows) page with
        `paging.next.offset` instead, which is encoded as an "offset:N" cursor.
        A page without the `results_key` list raises UnexpectedResponse.
        If `meta` is given, the collection size HubSpot reports (`total`) is stored in it.
        """
        cursor = start_after
        seen: set[str] = set()
        while True:
            p = dict(params or {})
            p.setdefault("limit", limit)
            if cursor:
                if str(cursor).startswith("offset:"):
                    p["offset"] = str(cursor)[7:]
                else:
                    p["after"] = cursor
            data = await self.get(path, p)
            records = results_of(data, results_key, "GET", path)
            if meta is not None and isinstance(data.get("total"), int):
                meta["total"] = data["total"]
            nxt = (data.get("paging") or {}).get("next") or {}
            if nxt.get("after"):
                cursor = str(nxt["after"])
            elif nxt.get("offset") is not None and records:
                cursor = f"offset:{nxt['offset']}"
            else:
                cursor = None
            # Some endpoints (conversations, account activity) keep returning the same
            # "next" cursor on an empty last page; a repeated cursor means we're done.
            if cursor is not None:
                if cursor in seen or (not records and cursor == (str(start_after) if start_after else None)):
                    log.debug("%s: cursor %s repeated, treating as last page", path, cursor)
                    cursor = None
                else:
                    seen.add(cursor)
            yield records, cursor
            if not cursor:
                return

    # ---------------------------------------------------------------- download

    async def download_to_file(self, url: str, fh, *, authenticated: bool = False) -> int:
        """Stream a (signed / CDN) URL into an open binary file. Returns bytes written.

        Not counted against the API limiter; bounded by FILE_DOWNLOAD_CONCURRENCY.
        `authenticated` sends the HubSpot key (for HubSpot-hosted URLs such as call
        recordings); never set it for third-party hosts.
        """
        headers = {"Authorization": f"Bearer {await self.access_token()}"} if authenticated else None
        attempt = 0
        while True:
            fh.seek(0)
            fh.truncate()
            try:
                async with self.download_sem:
                    async with self.download_client.stream("GET", url, headers=headers) as resp:
                        if resp.status_code in RETRYABLE_STATUS:
                            raise httpx.HTTPStatusError(f"status {resp.status_code}", request=resp.request, response=resp)
                        if resp.status_code >= 400:
                            raise HubSpotError(resp.status_code, "GET", _strip_query(url), "")
                        size = 0
                        async for chunk in resp.aiter_bytes(1024 * 1024):
                            fh.write(chunk)
                            size += len(chunk)
                        fh.flush()
                        return size
            except (httpx.TransportError, httpx.TimeoutException, httpx.HTTPStatusError) as exc:
                attempt += 1
                if attempt > self.cfg.max_retries:
                    raise
                delay = _backoff(attempt)
                log.warning("download error %s (%s); retry %d in %.1fs", _strip_query(url), exc, attempt, delay)
                await asyncio.sleep(delay)

    def stats(self) -> dict[str, Any]:
        elapsed = max(1.0, time.monotonic() - self.started)
        return {
            "calls": self.calls_made,
            "calls_per_10s": round(self.calls_made / elapsed * 10, 1),
            "429s": self.calls_429,
            "retries": self.calls_retried,
            "daily_remaining_header": self.daily_remaining,
        }


def results_of(data: Any, key: str, method: str, path: str) -> list:
    """The record list of a 2xx response, or UnexpectedResponse if it isn't there.

    A missing or non-list `results` is a failure, never "0 records".
    """
    if not isinstance(data, dict) or not isinstance(data.get(key), list):
        shape = sorted(data)[:10] if isinstance(data, dict) else type(data).__name__
        raise UnexpectedResponse(200, method, path, f"expected a '{key}' list in the response, got: {shape}")
    return data[key]


def _clean(params: dict[str, Any] | None) -> dict[str, Any] | None:
    if not params:
        return params
    out: dict[str, Any] = {}
    for k, v in params.items():
        if v is None:
            continue
        if isinstance(v, bool):
            v = "true" if v else "false"
        out[k] = v
    return out


def _backoff(attempt: int) -> float:
    return min(120.0, (2 ** min(attempt, 7)) * 0.5) * (0.5 + random.random())


def _retry_after(resp: httpx.Response) -> float | None:
    val = resp.headers.get("retry-after")
    if val:
        try:
            return max(1.0, float(val))
        except ValueError:
            return None
    try:
        interval = resp.headers.get("x-hubspot-ratelimit-interval-milliseconds")
        if interval:
            return int(interval) / 1000
    except ValueError:
        pass
    return None


def _strip_query(url: str) -> str:
    return url.split("?", 1)[0]


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)
