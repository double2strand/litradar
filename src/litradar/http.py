"""Polite HTTP client: pacing, retries, and clear failures."""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass
from typing import Callable

import httpx

SleepFn = Callable[[float], None]


class HttpError(RuntimeError):
    def __init__(self, message: str, *, url: str, status: int | None = None):
        super().__init__(message)
        self.url = url
        self.status = status


@dataclass
class HttpResponse:
    status_code: int
    text: str
    headers: dict[str, str]
    url: str

    def json(self) -> object:
        try:
            return json.loads(self.text)
        except json.JSONDecodeError as exc:
            raise HttpError(f"Invalid JSON from {self.url}", url=self.url) from exc


class HttpClient:
    """GET/POST with a minimum interval and retries on 429 and 5xx.

    `sleep` and `transport` are injection points for tests. Retries honour
    `Retry-After` up to `max_retry_wait` seconds so a daily job cannot stall
    for the multi-minute pauses some CDNs request.
    """

    def __init__(
        self,
        *,
        user_agent: str,
        timeout: float = 45.0,
        max_retries: int = 3,
        min_interval: float = 0.34,
        max_retry_wait: float = 20.0,
        sleep: SleepFn = time.sleep,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.user_agent = user_agent
        self.max_retries = max_retries
        self.min_interval = min_interval
        self.max_retry_wait = max_retry_wait
        self._sleep = sleep
        self._last = 0.0
        self._client = httpx.Client(
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
            headers={"User-Agent": user_agent, "Accept": "*/*"},
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def get(
        self,
        url: str,
        *,
        params: dict | None = None,
        headers: dict | None = None,
        max_retries: int | None = None,
        max_retry_wait: float | None = None,
    ) -> HttpResponse:
        return self._request(
            "GET",
            url,
            params=params,
            headers=headers,
            max_retries=max_retries,
            max_retry_wait=max_retry_wait,
        )

    def post(
        self,
        url: str,
        *,
        data: dict | None = None,
        json_body: dict | None = None,
        params: dict | None = None,
        headers: dict | None = None,
        max_retries: int | None = None,
        max_retry_wait: float | None = None,
    ) -> HttpResponse:
        return self._request(
            "POST",
            url,
            params=params,
            data=data,
            json_body=json_body,
            headers=headers,
            max_retries=max_retries,
            max_retry_wait=max_retry_wait,
        )

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict | None,
        data: dict | None = None,
        json_body: dict | None = None,
        headers: dict | None,
        max_retries: int | None,
        max_retry_wait: float | None,
    ) -> HttpResponse:
        retries = self.max_retries if max_retries is None else max_retries
        wait_cap = self.max_retry_wait if max_retry_wait is None else max_retry_wait
        attempt = 0
        while True:
            self._pace()
            try:
                raw = self._client.request(
                    method, url, params=params, data=data, json=json_body, headers=headers
                )
            except httpx.HTTPError as exc:
                if attempt >= retries:
                    raise HttpError(f"Request failed for {url}: {exc}", url=url) from exc
                self._backoff(attempt, None, wait_cap)
                attempt += 1
                continue
            response = HttpResponse(
                status_code=raw.status_code,
                text=raw.text,
                headers={k.lower(): v for k, v in raw.headers.items()},
                url=str(raw.url),
            )
            if response.status_code in {429, 500, 502, 503, 504} and attempt < retries:
                self._backoff(attempt, response.headers.get("retry-after"), wait_cap)
                attempt += 1
                continue
            return response

    def _pace(self) -> None:
        if self.min_interval <= 0:
            return
        wait = self.min_interval - (time.monotonic() - self._last)
        if wait > 0:
            self._sleep(wait)
        self._last = time.monotonic()

    def _backoff(self, attempt: int, retry_after: str | None, wait_cap: float) -> None:
        wait = min(wait_cap, (2**attempt) + random.random() * 0.3)
        if retry_after:
            try:
                wait = min(wait_cap, float(retry_after))
            except ValueError:
                pass
        if wait > 0:
            self._sleep(wait)
