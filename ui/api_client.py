from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class ApiCallResult:
    method: str
    url: str
    status_code: int | None
    elapsed_ms: float
    request_headers: dict[str, str]
    request_body: dict[str, Any] | None
    response_headers: dict[str, str]
    response_json: Any
    response_text: str
    error: str | None


def call_api(
    *,
    base_url: str,
    path: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    client_id: str | None = None,
    timeout: float = 15.0,
) -> ApiCallResult:
    url = f"{base_url.rstrip('/')}{path}"
    headers: dict[str, str] = {}
    if client_id:
        headers["X-Client-ID"] = client_id

    start = time.perf_counter()
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(method=method, url=url, json=payload, headers=headers)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        try:
            json_data = response.json()
        except ValueError:
            json_data = None

        return ApiCallResult(
            method=method,
            url=url,
            status_code=response.status_code,
            elapsed_ms=elapsed_ms,
            request_headers=headers,
            request_body=payload,
            response_headers=dict(response.headers),
            response_json=json_data,
            response_text=response.text,
            error=None,
        )
    except httpx.HTTPError as exc:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return ApiCallResult(
            method=method,
            url=url,
            status_code=None,
            elapsed_ms=elapsed_ms,
            request_headers=headers,
            request_body=payload,
            response_headers={},
            response_json=None,
            response_text="",
            error=str(exc),
        )
