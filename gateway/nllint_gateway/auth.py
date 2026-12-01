import json
import re
from base64 import urlsafe_b64decode, urlsafe_b64encode
from dataclasses import dataclass, replace
from hashlib import sha256
from hmac import compare_digest, digest
from secrets import token_urlsafe
from time import time
from typing import Literal
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from .db import Database
from .settings import Settings

bearer = HTTPBearer(auto_error=False)
session_router = APIRouter(prefix="/api/session")
SESSION = "nllint_session"
OAUTH_STATE = "nllint_github_state"
CALLBACK = "/api/session/github/callback"
SESSION_SECONDS = 12 * 60 * 60


@dataclass(frozen=True)
class Principal:
    user_id: int
    origin: Literal["api", "webapp", "ide", "mcp", "cli"]
    key_id: int | None = None


def digest_key(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def mint_key() -> str:
    return f"nllint_{token_urlsafe(32)}"


async def authenticate_key(
    db: Database, settings: Settings, token: str | None
) -> Principal:
    if token and token.startswith("nllint_") and len(token) == 50:
        row = await db.lookup_key(digest_key(token))
        if row and settings.allows(row["user_id"]):
            return Principal(row["user_id"], "api", row["key_id"])
    raise HTTPException(401, "Valid gateway API key required")


async def client_key(
    request: Request, auth: HTTPAuthorizationCredentials | None = Depends(bearer)
) -> int:
    state = request.app.state
    principal = await authenticate_key(
        state.db, state.settings, auth.credentials if auth else None
    )
    if request.headers.get("X-NLLint-Client") == "cli":
        principal = replace(principal, origin="cli")
    request.state.principal = principal
    assert principal.key_id is not None
    return principal.key_id


def sign(value: str, audience: str, settings: Settings) -> str:
    key = settings.nllint_session_secret.get_secret_value()
    return digest(key.encode(), f"{audience}:{value}".encode(), "sha256").hex()


def pack(claims, audience: str, request: Request) -> str:
    value = urlsafe_b64encode(json.dumps(claims).encode()).decode()
    return f"{value}.{sign(value, audience, request.app.state.settings)}"


def unpack(payload: str, audience: str, request: Request):
    if len(payload) > 4096 or "." not in payload:
        return None
    value, mac = payload.rsplit(".", 1)
    if not compare_digest(
        mac.encode(), sign(value, audience, request.app.state.settings).encode()
    ):
        return None
    claims = json.loads(urlsafe_b64decode(value))
    return claims if claims["exp"] > time() else None


async def operator(
    request: Request, auth: HTTPAuthorizationCredentials | None = Depends(bearer)
):
    settings = request.app.state.settings
    if (
        not settings.oauth_enabled
        and settings.nllint_admin_token
        and auth is not None
        and compare_digest(
            auth.credentials.encode(),
            settings.nllint_admin_token.get_secret_value().encode(),
        )
    ):
        await request.app.state.db.register(0)
        request.state.principal = Principal(0, "api")
        return 0
    session = unpack(request.cookies.get(SESSION, ""), "session", request)
    if session is not None and settings.allows(session["id"]):
        if (
            request.method not in {"GET", "HEAD"}
            and request.headers.get("X-NLLint-UI") != "1"
        ):
            raise HTTPException(403, "Missing control-plane header")
        request.state.principal = Principal(session["id"], "webapp")
        return session["id"]
    raise HTTPException(401, "Sign in required")


def cookie(response, request, name, value, max_age, path, *, secure=None):
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        httponly=True,
        secure=secure
        if secure is not None
        else request.app.state.settings.nllint_app_url.startswith("https://"),
        samesite="lax",
        path=path,
    )


async def issue_session(request, response, user_id, *, secure=None):
    await request.app.state.db.register(user_id)
    claims = {"id": user_id, "exp": int(time()) + SESSION_SECONDS}
    cookie(
        response,
        request,
        SESSION,
        pack(claims, "session", request),
        SESSION_SECONDS,
        "/api",
        secure=secure,
    )


class Login(BaseModel):
    token: str = Field(max_length=4096)


@session_router.get("/method")
async def method(request: Request):
    settings = request.app.state.settings
    return {
        "github": settings.oauth_enabled,
        "app_url": settings.nllint_app_url,
        "remote_dev_origin": settings.nllint_remote_dev_origin,
    }


@session_router.get("")
async def session_status(
    request: Request, auth: HTTPAuthorizationCredentials | None = Depends(bearer)
):
    try:
        user_id = await operator(request, auth)
    except HTTPException as error:
        if error.status_code != 401:
            raise
        return {"authenticated": False}
    return {"authenticated": True, "user_id": str(user_id)}


@session_router.post("", status_code=204)
async def login(body: Login, request: Request, response: Response):
    settings = request.app.state.settings
    if (
        settings.oauth_enabled
        or settings.nllint_admin_token is None
        or request.headers.get("X-NLLint-UI") != "1"
        or not compare_digest(
            body.token.encode(), settings.nllint_admin_token.get_secret_value().encode()
        )
    ):
        raise HTTPException(401, "Invalid local development token")
    await issue_session(request, response, 0)


@session_router.delete("", status_code=204)
async def logout(request: Request, response: Response):
    if request.headers.get("X-NLLint-UI") != "1":
        raise HTTPException(403, "Missing control-plane header")
    response.delete_cookie(SESSION, path="/api")


@session_router.get("/github/start", include_in_schema=False)
async def github_start(request: Request):
    settings = request.app.state.settings
    if not settings.oauth_enabled:
        raise HTTPException(404, "GitHub sign-in is disabled")
    destination = request.query_params.get("next", "/")
    if (
        len(destination) > 2048
        or not destination.startswith("/")
        or destination.startswith("//")
        or "\\" in destination
        or any(ord(char) < 32 for char in destination)
    ):
        destination = "/"
    path = urlsplit(destination).path
    if path not in {
        "/",
        "/traces",
        "/pipelines",
        "/api-keys",
        "/agentic-labelers",
        "/eval-sets",
    } and not path.startswith(("/traces/", "/pipelines/", "/find-ranges/")):
        destination = "/"
    callback_host = urlsplit(settings.nllint_app_url).hostname
    if (
        callback_host in {"127.0.0.1", "localhost", "::1"}
        and request.url.hostname != callback_host
    ):
        start_url = settings.nllint_app_url + "/api/session/github/start"
        return RedirectResponse(
            f"{start_url}?{urlencode({'next': destination})}", status_code=303
        )
    dev_challenge = request.query_params.get("dev_challenge")
    if dev_challenge is not None and (
        not settings.nllint_remote_dev_origin
        or not re.fullmatch(r"[A-Za-z0-9_-]{43}", dev_challenge)
    ):
        raise HTTPException(400, "Remote Vite sign-in is unavailable")
    nonce, verifier = token_urlsafe(32), token_urlsafe(32)
    challenge = (
        urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    params = {
        "client_id": settings.github_client_id,
        "redirect_uri": settings.nllint_app_url + CALLBACK,
        "state": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    response = RedirectResponse(
        "https://github.com/login/oauth/authorize?" + urlencode(params), status_code=303
    )
    claims = {
        "nonce": nonce,
        "verifier": verifier,
        "destination": destination,
        "dev_challenge": dev_challenge,
        "exp": int(time()) + 600,
    }
    cookie(
        response, request, OAUTH_STATE, pack(claims, "oauth", request), 600, CALLBACK
    )
    return response


@session_router.get("/github/callback", include_in_schema=False)
async def github_callback(request: Request, code: str = "", state: str = ""):
    settings = request.app.state.settings
    if not settings.oauth_enabled:
        raise HTTPException(404, "GitHub sign-in is disabled")
    if not code or len(code) > 2048:
        raise HTTPException(
            401, "GitHub did not return an authorization code. Start sign-in again."
        )
    claims = unpack(request.cookies.get(OAUTH_STATE, ""), "oauth", request)
    if not claims:
        raise HTTPException(
            401,
            "The sign-in cookie is missing or expired. Start sign-in again in the same browser.",
        )
    if not compare_digest(state.encode(), claims["nonce"].encode()):
        raise HTTPException(
            401, "This sign-in attempt has been superseded. Start sign-in again."
        )
    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as http:
            token = (
                (
                    await http.post(
                        "https://github.com/login/oauth/access_token",
                        data={
                            "client_id": settings.github_client_id,
                            "client_secret": settings.github_client_secret.get_secret_value(),
                            "code": code,
                            "redirect_uri": settings.nllint_app_url + CALLBACK,
                            "code_verifier": claims["verifier"],
                        },
                        headers={"Accept": "application/json"},
                    )
                )
                .raise_for_status()
                .json()["access_token"]
            )
            profile = (
                (
                    await http.get(
                        "https://api.github.com/user",
                        headers={
                            "Authorization": f"Bearer {token}",
                            "Accept": "application/vnd.github+json",
                        },
                    )
                )
                .raise_for_status()
                .json()
            )
            user_id = int(profile["id"])
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as error:
        raise HTTPException(502, "GitHub sign-in failed") from error
    if not settings.allows(user_id):
        raise HTTPException(403, "This GitHub account is outside the gateway allowlist")
    if (
        dev_challenge := claims.get("dev_challenge")
    ) and settings.nllint_remote_dev_origin:
        ticket = pack(
            {
                "id": user_id,
                "challenge": dev_challenge,
                "origin": settings.nllint_remote_dev_origin,
                "exp": int(time()) + 60,
            },
            "dev-session",
            request,
        )
        response = RedirectResponse(
            settings.nllint_remote_dev_origin
            + "/#"
            + urlencode({"dev_ticket": ticket}),
            status_code=303,
        )
        response.delete_cookie(OAUTH_STATE, path=CALLBACK)
        return response
    destination = (settings.nllint_dev_ui_url or "") + claims["destination"]
    response = RedirectResponse(destination, status_code=303)
    response.delete_cookie(OAUTH_STATE, path=CALLBACK)
    await issue_session(request, response, user_id)
    return response


class DevExchange(BaseModel):
    ticket: str = Field(max_length=4096)
    verifier: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


@session_router.post("/dev/exchange", status_code=204)
async def exchange_dev_session(body: DevExchange, request: Request, response: Response):
    settings = request.app.state.settings
    origin = settings.nllint_remote_dev_origin
    if (
        not origin
        or request.headers.get("origin") != origin
        or request.headers.get("X-NLLint-UI") != "1"
    ):
        raise HTTPException(403, "Remote Vite sign-in is unavailable for this origin")
    claims = unpack(body.ticket, "dev-session", request)
    challenge = (
        urlsafe_b64encode(sha256(body.verifier.encode()).digest()).rstrip(b"=").decode()
    )
    if (
        not claims
        or claims["origin"] != origin
        or not settings.allows(claims["id"])
        or not compare_digest(challenge, claims["challenge"])
    ):
        raise HTTPException(401, "Remote Vite sign-in expired or could not be verified")
    await issue_session(request, response, claims["id"], secure=False)
