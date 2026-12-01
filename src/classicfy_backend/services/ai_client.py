"""HTTP client for POST /user-embeddings/calculate (AI server never touches the DB)."""

from typing import Any

import httpx

from classicfy_backend.config import Settings

CALCULATE_PATH = "/user-embeddings/calculate"


class TransientEmbeddingError(Exception):
    """Worth a limited retry: connection/timeout, 429, 5xx, temporary DB failure."""


class PermanentEmbeddingError(Exception):
    """Retrying the same input cannot help: 4xx, malformed response, bad data."""


def build_http_client(settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    timeout = httpx.Timeout(
        connect=settings.ai_connect_timeout_seconds, read=settings.ai_read_timeout_seconds,
        write=settings.ai_read_timeout_seconds, pool=settings.ai_connect_timeout_seconds,
    )
    return httpx.AsyncClient(
        base_url=settings.ai_server_url or "", timeout=timeout, transport=transport,
        follow_redirects=False,
    )


class AIClient:
    def __init__(self, http: httpx.AsyncClient):
        self.http = http

    async def calculate(self, payload: dict[str, Any]) -> Any:
        """Return the decoded JSON body of a 200 response; classify every failure."""
        try:
            response = await self.http.post(CALCULATE_PATH, json=payload)
        except httpx.TransportError:  # connect/read timeouts, network errors
            raise TransientEmbeddingError("AI server unreachable") from None
        status = response.status_code
        if status == 429 or status >= 500:
            raise TransientEmbeddingError(f"AI server returned {status}")
        if status != 200:
            raise PermanentEmbeddingError(f"AI server rejected the request with {status}")
        try:
            return response.json()
        except ValueError:
            raise PermanentEmbeddingError("AI response is not JSON") from None
