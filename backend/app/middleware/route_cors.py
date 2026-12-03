"""Separate CORS policies for public and private API routes."""

from starlette.middleware.cors import CORSMiddleware


class RouteCORSMiddleware:
    def __init__(self, app, trusted_origins):
        self.app = app

        self.public_cors = CORSMiddleware(
            app,
            allow_origins=["*"],
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["Server-Timing"],
        )

        self.private_cors = CORSMiddleware(
            app,
            allow_origins=trusted_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["Server-Timing"],
        )

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")

        if path in (
            "/v1/chat/completions",
            "/v1/models",
        ):
            await self.public_cors(scope, receive, send)
        else:
            await self.private_cors(scope, receive, send)
