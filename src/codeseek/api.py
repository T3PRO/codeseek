"""A small web page for the search. Made for one person on one machine."""

from __future__ import annotations

from dataclasses import asdict
from importlib.resources import files
from typing import Annotated, Any

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .index import Index


def create_app(index: Index, title: str) -> FastAPI:
    app = FastAPI(title="codeseek")
    # Without this, a web page in the same browser could read the code with DNS rebinding.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    page = files("codeseek").joinpath("page.html").read_text("utf-8")

    @app.get("/", response_class=HTMLResponse)
    def home() -> HTMLResponse:
        rules = "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'"
        return HTMLResponse(page, headers={"Content-Security-Policy": rules})

    @app.get("/about")
    def about() -> dict[str, Any]:
        count, symbols = index.size()
        return {"title": title, "files": count, "symbols": symbols}

    @app.get("/search")
    def search(
        q: Annotated[str, Query(min_length=1, max_length=500)],
        language: str | None = None,
        folder: str = "",
        limit: Annotated[int, Query(ge=1, le=50)] = 10,
    ) -> list[dict[str, Any]]:
        return [asdict(hit) for hit in index.search(q, limit, language or None, folder)]

    @app.get("/callers")
    def callers(name: Annotated[str, Query(min_length=1, max_length=200)]) -> list[dict[str, Any]]:
        return [asdict(hit) for hit in index.callers(name)]

    return app
