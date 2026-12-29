"""Rate-limited HTTP client with randomized jitter and exponential backoff."""

from __future__ import annotations

import logging
import random
import time
from typing import Any, Dict, Optional, Sequence

import requests

logger = logging.getLogger(__name__)


class RateLimitedHttpClient:
    """Three-layer network safety client:
    1. Mandatory random delay between requests (default 1.5 ~ 3.0 sec).
    2. Exponential backoff on HTTP 429 / 503 or timeouts (default 10s / 30s / 60s, max 3 retries).
    3. Clean logging & caller-managed SQLite breakpoint resume.
    """

    RETRYABLE_STATUS = {429, 500, 502, 503, 504}

    def __init__(
        self,
        min_delay: float = 1.5,
        max_delay: float = 3.0,
        max_retries: int = 3,
        backoff_seconds: Sequence[int] = (10, 30, 60),
        timeout: int = 20,
        user_agent: str = "TW-Stock-Radar/1.0 (+https://github.com/tw-stock-radar)",
    ) -> None:
        self.min_delay = max(0.0, float(min_delay))
        self.max_delay = max(self.min_delay, float(max_delay))
        self.max_retries = max(1, int(max_retries))
        self.backoff_seconds = list(backoff_seconds) or [10, 30, 60]
        self.timeout = int(timeout)
        self._last_request_ts: float = 0.0
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent, "Accept": "application/json"})

    def _respect_rate_limit(self) -> None:
        if self._last_request_ts <= 0:
            return
        delay = random.uniform(self.min_delay, self.max_delay)
        elapsed = time.monotonic() - self._last_request_ts
        if elapsed < delay:
            sleep_for = delay - elapsed
            logger.debug("RateLimiter sleeping %.2fs before next request", sleep_for)
            time.sleep(sleep_for)

    def get_json(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Any:
        """Perform HTTP GET returning parsed JSON with rate limiting & exponential backoff."""
        last_error: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            self._respect_rate_limit()
            try:
                self._last_request_ts = time.monotonic()
                resp = self.session.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=self.timeout,
                )
                if resp.status_code in self.RETRYABLE_STATUS:
                    if attempt < self.max_retries:
                        wait_s = self.backoff_seconds[min(attempt, len(self.backoff_seconds) - 1)]
                        logger.warning(
                            "HTTP %s from %s (attempt %d/%d); backing off %ds",
                            resp.status_code,
                            url,
                            attempt + 1,
                            self.max_retries,
                            wait_s,
                        )
                        time.sleep(wait_s)
                        continue
                    resp.raise_for_status()

                resp.raise_for_status()
                return resp.json()
            except (requests.Timeout, requests.ConnectionError, requests.HTTPError, ValueError) as exc:
                last_error = exc
                if attempt < self.max_retries:
                    wait_s = self.backoff_seconds[min(attempt, len(self.backoff_seconds) - 1)]
                    logger.warning(
                        "Request error on %s (%s) [attempt %d/%d]; retrying in %ds",
                        url,
                        exc,
                        attempt + 1,
                        self.max_retries,
                        wait_s,
                    )
                    time.sleep(wait_s)
                else:
                    logger.error("Exhausted retries for %s: %s", url, exc)
                    raise
        if last_error:
            raise last_error
        raise RuntimeError(f"Unexpected failure fetching {url}")

    def get_text(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        timeout: Optional[int] = None,
        encoding: Optional[str] = None,
    ) -> str:
        """Perform HTTP GET returning decoded text/HTML/CSV with rate limiting & exponential backoff."""
        req_headers = {"Accept": "text/html, text/csv, text/plain, */*"}
        if headers:
            req_headers.update(headers)
        req_timeout = int(timeout) if timeout is not None else self.timeout

        last_error: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            self._respect_rate_limit()
            try:
                self._last_request_ts = time.monotonic()
                resp = self.session.get(
                    url,
                    params=params,
                    headers=req_headers,
                    timeout=req_timeout,
                )
                if resp.status_code in self.RETRYABLE_STATUS:
                    if attempt < self.max_retries:
                        wait_s = self.backoff_seconds[min(attempt, len(self.backoff_seconds) - 1)]
                        logger.warning(
                            "HTTP %s from %s (attempt %d/%d); backing off %ds",
                            resp.status_code,
                            url,
                            attempt + 1,
                            self.max_retries,
                            wait_s,
                        )
                        time.sleep(wait_s)
                        continue
                    resp.raise_for_status()

                resp.raise_for_status()
                raw = resp.content
                enc_order = (
                    (encoding, "cp950", "big5", "utf-8-sig", "utf-8")
                    if encoding
                    else ("utf-8-sig", "utf-8", "cp950", "big5")
                )
                for enc in enc_order:
                    if not enc:
                        continue
                    try:
                        return raw.decode(enc)
                    except UnicodeDecodeError:
                        continue
                return raw.decode(encoding or "utf-8", errors="replace")
            except (requests.Timeout, requests.ConnectionError, requests.HTTPError) as exc:
                last_error = exc
                if attempt < self.max_retries:
                    wait_s = self.backoff_seconds[min(attempt, len(self.backoff_seconds) - 1)]
                    logger.warning(
                        "Text request error on %s (%s) [attempt %d/%d]; retrying in %ds",
                        url,
                        exc,
                        attempt + 1,
                        self.max_retries,
                        wait_s,
                    )
                    time.sleep(wait_s)
                else:
                    logger.error("Exhausted retries for %s: %s", url, exc)
                    raise
        if last_error:
            raise last_error
        raise RuntimeError(f"Unexpected failure fetching text from {url}")
