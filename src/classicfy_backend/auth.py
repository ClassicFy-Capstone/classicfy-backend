"""Verify each access token with the configured Supabase Auth server."""

import re
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from classicfy_backend.config import Settings

bearer = HTTPBearer(auto_error=False, description="Supabase Auth access token")
AUTH_TIMEOUT = httpx.Timeout(5.0)
TOKEN_REJECTIONS = {
    "bad_jwt", "invalid_jwt", "jwt_expired", "no_authorization",
    "user_not_found", "session_not_found", "session_expired", "user_banned",
}


def unavailable() -> HTTPException:
    return HTTPException(status_code=503, detail="Authentication service unavailable")


def unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401, detail="Invalid or missing access token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_auth_settings() -> Settings:
    return Settings()


def create_auth_client() -> httpx.Client:
    return httpx.Client(timeout=AUTH_TIMEOUT, follow_redirects=False, trust_env=False)


def get_current_user(
    request: Request,
    _credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    settings: Annotated[Settings, Depends(get_auth_settings)],
) -> UUID:
    headers = request.headers.getlist("authorization")
    if len(headers) != 1:
        raise unauthorized()
    match = re.fullmatch(r"(?i:Bearer) ([A-Za-z0-9\-._~+/]+=*)", headers[0])
    if match is None:
        raise unauthorized()

    # A configured origin is trusted server configuration, never request input.
    try:
        configured_url = settings.supabase_url or ""
        urlsplit(configured_url)  # Reject malformed bracketed hosts before URL normalization.
        origin = httpx.URL(configured_url)
        key = (settings.supabase_publishable_key.get_secret_value()
               if settings.supabase_publishable_key else "")
        if (any(char.isspace() for char in configured_url)
                or origin.scheme != "https" or not origin.host or origin.userinfo
                or origin.path not in ("", "/") or origin.query or origin.fragment
                or not key.strip() or key != key.strip()
                or not key.isascii() or any(ord(char) < 33 or ord(char) == 127 for char in key)):
            raise unavailable()
        # No shared cookie jar/session; redirects and environment proxies are disabled.
        with create_auth_client() as client:
            response = client.get(
                str(origin.copy_with(path="/auth/v1/user")),
                headers={"apikey": key, "Authorization": f"Bearer {match[1]}"},
            )
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise unavailable() from None

    if response.status_code != 200:
        # Unknown denials may mean a wrong API key/configuration. Fail closed as 503.
        try:
            error = response.json()
        except ValueError:
            error = None
        # GoTrue's initial API uses numeric `code` plus `error_code`;
        # the 2024-01-01 API uses a string `code` instead.
        error_code = error.get("error_code", error.get("code")) if isinstance(error, dict) else None
        if (response.status_code in (401, 403) and isinstance(error, dict)
                and isinstance(error_code, str) and error_code in TOKEN_REJECTIONS):
            raise unauthorized()
        raise unavailable()

    try:
        user = response.json()
        if not isinstance(user, dict) or not isinstance(user.get("id"), str):
            raise ValueError
        user_id = UUID(user["id"])
        if user_id.int == 0 or type(user.get("is_anonymous")) is not bool:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise unavailable() from None
    if user["is_anonymous"]:
        raise HTTPException(status_code=403, detail="Anonymous users are not allowed")
    return user_id


CurrentUser = Annotated[UUID, Depends(get_current_user)]
