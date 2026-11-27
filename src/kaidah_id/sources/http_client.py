# Purpose: Rate-limited, quota-guarded HTTP client wrapper over httpx for Badan Bahasa upstream services.
# Data & Logic Flow: Checks SQLite daily quota caps before dispatch, enforces minimum inter-request intervals, executes GET/POST with exponential backoff on transient failures, and returns httpx.Response or raises structured errors.
# Key Components: QuotaExceededError, UpstreamNetworkError, RateLimitedClient

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

import httpx

from kaidah_id.db.repository import KaidahRepository

DEFAULT_DAILY_CAPS: dict[str, int] = {"kbbi": 80}
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
DEFAULT_USER_AGENT = "kaidah-id/0.1.0 (+https://ejaan.kemendikdasmen.go.id/)"


def _utc_today() -> str:
    """Return the current UTC date formatted as YYYY-MM-DD."""
    return datetime.now(UTC).strftime("%Y-%m-%d")


class QuotaExceededError(Exception):
    """Raised when a daily upstream lookup quota cap has been reached."""

    code = "ERR_QUOTA_EXCEEDED"

    def __init__(
        self,
        service: str,
        used: int,
        cap: int,
        usage_date: str,
    ) -> None:
        self.service = service
        self.used = used
        self.cap = cap
        self.usage_date = usage_date
        super().__init__(
            f"{self.code}: Daily quota exceeded for service '{service}' "
            f"({used}/{cap} on {usage_date})"
        )


class UpstreamNetworkError(Exception):
    """Raised when an upstream HTTP request fails due to transport or server errors."""

    code = "ERR_UPSTREAM_NETWORK"

    def __init__(
        self,
        url: str,
        message: str,
        *,
        status_code: int | None = None,
        cause: Exception | None = None,
    ) -> None:
        self.url = url
        self.status_code = status_code
        self.cause = cause
        super().__init__(f"{self.code}: {message}")


class RateLimitedClient:
    """HTTP client enforcing per-client request pacing, retries, and SQLite daily quota caps."""

    def __init__(
        self,
        repo: KaidahRepository,
        min_interval_s: float = 1.5,
        daily_caps: dict[str, int] | None = None,
        transport: httpx.BaseTransport | None = None,
        *,
        timeout_s: float = 20.0,
        max_retries: int = 2,
        backoff_base_s: float = 0.5,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        date_fn: Callable[[], str] | None = None,
    ) -> None:
        self.repo = repo
        self.min_interval_s = max(0.0, float(min_interval_s))
        self.daily_caps = (
            dict(DEFAULT_DAILY_CAPS) if daily_caps is None else dict(daily_caps)
        )
        self.max_retries = max(0, int(max_retries))
        self.backoff_base_s = max(0.0, float(backoff_base_s))
        self._clock = clock or time.monotonic
        self._sleep_fn = sleep_fn or time.sleep
        self._date_fn = date_fn or _utc_today
        self._last_request_at: float | None = None
        self._client = httpx.Client(
            transport=transport,
            timeout=timeout_s,
            headers={"User-Agent": DEFAULT_USER_AGENT},
        )

    def __enter__(self) -> RateLimitedClient:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying httpx client."""
        self._client.close()

    def _consume_quota(self, service: str | None) -> None:
        if not service:
            return
        usage_date = self._date_fn()
        cap = self.daily_caps.get(service)
        if cap is not None:
            used = self.repo.get_quota(service, usage_date)
            if used >= cap:
                raise QuotaExceededError(
                    service=service,
                    used=used,
                    cap=cap,
                    usage_date=usage_date,
                )
        self.repo.increment_quota(service, usage_date)

    def _wait_for_interval(self) -> None:
        if self.min_interval_s <= 0.0:
            return
        if self._last_request_at is not None:
            elapsed = self._clock() - self._last_request_at
            remaining = self.min_interval_s - elapsed
            if remaining > 0.0:
                self._sleep_fn(remaining)
        self._last_request_at = self._clock()

    def _request(
        self,
        method: str,
        url: str,
        *,
        service: str | None = None,
        headers: Mapping[str, str] | None = None,
        data: Mapping[str, Any] | None = None,
        cookies: Mapping[str, str] | None = None,
        follow_redirects: bool = True,
    ) -> httpx.Response:
        self._consume_quota(service)

        for attempt in range(self.max_retries + 1):
            self._wait_for_interval()
            try:
                response = self._client.request(
                    method,
                    url,
                    headers=headers,
                    data=data,
                    cookies=cookies,
                    follow_redirects=follow_redirects,
                )
            except httpx.HTTPError as exc:
                if attempt < self.max_retries:
                    self._sleep_fn(self.backoff_base_s * (2**attempt))
                    continue
                raise UpstreamNetworkError(
                    url=url,
                    message=f"{method} {url} failed: {exc}",
                    cause=exc,
                ) from exc

            if response.status_code in RETRYABLE_STATUS_CODES:
                if attempt < self.max_retries:
                    self._sleep_fn(self.backoff_base_s * (2**attempt))
                    continue
                raise UpstreamNetworkError(
                    url=url,
                    status_code=response.status_code,
                    message=(
                        f"{method} {url} returned HTTP {response.status_code} "
                        f"after {attempt + 1} attempt(s)"
                    ),
                )
            return response

        raise UpstreamNetworkError(
            url=url,
            message=f"{method} {url} exhausted retry attempts",
        )

    def get(
        self,
        url: str,
        service: str | None = None,
        headers: Mapping[str, str] | None = None,
        *,
        cookies: Mapping[str, str] | None = None,
        follow_redirects: bool = True,
    ) -> httpx.Response:
        """Execute a rate-limited, quota-checked HTTP GET request."""
        return self._request(
            "GET",
            url,
            service=service,
            headers=headers,
            cookies=cookies,
            follow_redirects=follow_redirects,
        )

    def post(
        self,
        url: str,
        data: Mapping[str, Any] | None = None,
        service: str | None = None,
        headers: Mapping[str, str] | None = None,
        *,
        cookies: Mapping[str, str] | None = None,
        follow_redirects: bool = True,
    ) -> httpx.Response:
        """Execute a rate-limited, quota-checked HTTP POST request."""
        return self._request(
            "POST",
            url,
            service=service,
            headers=headers,
            data=data,
            cookies=cookies,
            follow_redirects=follow_redirects,
        )
