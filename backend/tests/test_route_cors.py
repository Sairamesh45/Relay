"""Tests for RouteCORSMiddleware separating public and private CORS policies."""

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from app.middleware.route_cors import RouteCORSMiddleware


def _build_app(trusted_origins=None):
    async def ok_endpoint(request):
        return JSONResponse({"ok": True})

    app = Starlette(
        routes=[
            Route("/v1/models", ok_endpoint, methods=["GET"]),
            Route("/v1/chat/completions", ok_endpoint, methods=["POST"]),
            Route("/api/v1/auth/me", ok_endpoint, methods=["GET"]),
        ]
    )
    app.add_middleware(
        RouteCORSMiddleware,
        trusted_origins=trusted_origins or ["https://app.example.com"],
    )
    return app


def test_public_gateway_routes_allow_any_origin_without_credentials():
    client = TestClient(_build_app())

    for path, method in [("/v1/models", "GET"), ("/v1/chat/completions", "POST")]:
        resp = client.options(
            path,
            headers={
                "Origin": "https://untrusted.example.org",
                "Access-Control-Request-Method": method,
            },
        )
        assert resp.status_code == 200
        assert resp.headers.get("access-control-allow-origin") == "*"
        assert resp.headers.get("access-control-allow-credentials") is None


def test_private_routes_allow_only_trusted_origins_with_credentials():
    client = TestClient(_build_app(["https://app.example.com"]))

    trusted_resp = client.options(
        "/api/v1/auth/me",
        headers={
            "Origin": "https://app.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert trusted_resp.status_code == 200
    assert (
        trusted_resp.headers.get("access-control-allow-origin")
        == "https://app.example.com"
    )
    assert trusted_resp.headers.get("access-control-allow-credentials") == "true"

    untrusted_resp = client.options(
        "/api/v1/auth/me",
        headers={
            "Origin": "https://evil.example.org",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert untrusted_resp.headers.get("access-control-allow-origin") is None


@pytest.mark.asyncio
async def test_non_http_scope_passes_through():
    called = False

    async def dummy_app(scope, receive, send):
        nonlocal called
        called = True

    middleware = RouteCORSMiddleware(dummy_app, ["https://app.example.com"])
    await middleware({"type": "lifespan"}, None, None)
    assert called is True
