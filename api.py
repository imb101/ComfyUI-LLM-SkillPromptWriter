"""HTTP routes the node's frontend uses to read the prompt library.

Routes registered on ``PromptServer.instance.routes`` are served both at
``/promptlib/...`` and ``/api/promptlib/...``; the frontend uses the latter via
``api.fetchApi``.
"""

from __future__ import annotations

import logging

from aiohttp import web

from . import store


def register_routes():
    try:
        from server import PromptServer

        routes = PromptServer.instance.routes
    except Exception as exc:  # pragma: no cover
        logging.warning("[PromptLib] could not register routes: %s", exc)
        return

    @routes.get("/promptlib/prompts")
    async def promptlib_prompts(request):
        keyword = request.rel_url.query.get("q", "")
        try:
            return web.json_response(
                {"q": keyword, "prompts": store.list_prompts(keyword)}
            )
        except Exception as exc:
            logging.exception("[PromptLib] failed to list prompts")
            return web.json_response({"error": str(exc)}, status=500)

    @routes.get("/promptlib/versions")
    async def promptlib_versions(request):
        name = request.rel_url.query.get("name", "")
        keyword = request.rel_url.query.get("q", "")
        try:
            return web.json_response(
                {
                    "name": name,
                    "q": keyword,
                    "versions": store.get_versions(name, keyword),
                }
            )
        except Exception as exc:
            logging.exception("[PromptLib] failed to list versions")
            return web.json_response({"error": str(exc)}, status=500)

    @routes.post("/promptlib/delete")
    async def promptlib_delete(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "expected a JSON body"}, status=400)
        name = (body or {}).get("name", "")
        try:
            return web.json_response({"deleted": store.delete_prompt(name)})
        except Exception as exc:
            logging.exception("[PromptLib] failed to delete prompt")
            return web.json_response({"error": str(exc)}, status=500)

    @routes.post("/promptlib/star")
    async def promptlib_star(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "expected a JSON body"}, status=400)
        body = body or {}
        name = (body or {}).get("name", "")
        starred = bool(body.get("starred", False))
        try:
            return web.json_response({"ok": store.set_starred(name, starred)})
        except Exception as exc:
            logging.exception("[PromptLib] failed to star prompt")
            return web.json_response({"error": str(exc)}, status=500)
