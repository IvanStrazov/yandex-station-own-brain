"""Клиент к API бота подсказок (leisure-bot): афиша событий города."""
import httpx

from . import config


async def find_events(params: dict) -> dict:
    """POST /events к leisure-bot. params: city, day/date, category, evening, only_free, limit."""
    body = {k: v for k, v in params.items() if v is not None}
    body.setdefault("limit", 12)
    try:
        async with httpx.AsyncClient(timeout=config.LEISURE_TIMEOUT) as client:
            resp = await client.post(f"{config.LEISURE_API_URL}/events", json=body)
    except Exception as exc:
        return {"error": f"events api: {exc}", "events": []}
    if resp.status_code != 200:
        return {"error": f"http {resp.status_code}: {resp.text[:150]}", "events": []}
    try:
        return resp.json()
    except Exception as exc:
        return {"error": f"bad json: {exc}", "events": []}
