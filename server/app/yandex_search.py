"""Клиент Yandex Search API (обычный веб-поиск, XML) с лимитом 1 rps.
Дополнительно подгружает текст верхних страниц выдачи (не только сниппеты)."""
import asyncio
import base64
import html as _html
import re as _re
import time
import xml.etree.ElementTree as ET

import httpx

from . import config, http_client

_lock = asyncio.Lock()
_last_ts = 0.0
_UA = http_client.USER_AGENT


async def _throttle() -> None:
    """Не чаще YANDEX_RPS запросов в секунду на весь сервис."""
    global _last_ts
    min_interval = 1.0 / max(config.YANDEX_RPS, 0.1)
    async with _lock:
        now = time.monotonic()
        wait = min_interval - (now - _last_ts)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_ts = time.monotonic()


def _text(el) -> str:
    return "".join(el.itertext()).strip() if el is not None else ""


def _parse(xml_bytes: bytes, limit: int) -> list:
    """Разбираем Яндексовый XML-ответ в [{title, url, snippet}]."""
    results = []
    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return results
    for doc in root.iter("doc"):
        url = (doc.findtext("url") or "").strip()
        title = _text(doc.find("title"))
        passages = doc.find("passages")
        if passages is not None:
            snippet = " ".join(_text(p) for p in passages.findall("passage")).strip()
        else:
            snippet = _text(doc.find("headline"))
        if url and (title or snippet):
            results.append({"title": title, "url": url, "snippet": snippet})
            if len(results) >= limit:
                break
    return results


def _html_to_text(raw: str, limit: int) -> str:
    """Грубое извлечение читаемого текста из HTML."""
    raw = _re.sub(r"(?is)<(script|style|noscript|template|svg)[^>]*>.*?</\1>", " ", raw)
    raw = _re.sub(r"(?is)<br\s*/?>", "\n", raw)
    raw = _re.sub(r"(?is)</(p|div|li|h[1-6]|tr|section|article)>", "\n", raw)
    raw = _re.sub(r"(?is)<[^>]+>", " ", raw)
    txt = _html.unescape(raw)
    txt = _re.sub(r"[ \t\f\v]+", " ", txt)
    txt = _re.sub(r"\n[ \t]*\n\s*", "\n", txt)
    return txt.strip()[:limit]


async def _fetch_page(client: httpx.AsyncClient, url: str, limit: int) -> str:
    try:
        r = await client.get(
            url, timeout=config.FETCH_TIMEOUT, headers={"User-Agent": _UA},
            follow_redirects=True,
        )
    except Exception:
        return ""
    if r.status_code != 200:
        return ""
    ctype = r.headers.get("content-type", "")
    if "html" in ctype or "text" in ctype or not ctype:
        return _html_to_text(r.text, limit)
    return ""


async def search(query: str, limit: int | None = None) -> dict:
    """Вернёт {'results': [{title,url,snippet,content?}]} или {'error', 'results': []}."""
    limit = limit or config.SEARCH_RESULTS
    if not query.strip():
        return {"error": "empty query", "results": []}
    if not config.YANDEX_SEARCH_KEY or not config.YANDEX_FOLDER_ID:
        return {"error": "yandex search not configured", "results": []}
    body = {
        "query": {"searchType": config.YANDEX_SEARCH_TYPE, "queryText": query},
        "folderId": config.YANDEX_FOLDER_ID,
        "responseFormat": "FORMAT_XML",
    }
    headers = {
        "Authorization": f"Api-Key {config.YANDEX_SEARCH_KEY}",
        "Content-Type": "application/json",
    }
    await _throttle()
    client = http_client.get_client()
    try:
        resp = await client.post(
            config.YANDEX_SEARCH_URL, json=body, headers=headers, timeout=config.SEARCH_TIMEOUT
        )
    except Exception as exc:
        return {"error": f"request failed: {exc}", "results": []}
    if resp.status_code != 200:
        return {"error": f"http {resp.status_code}: {resp.text[:200]}", "results": []}
    try:
        raw = resp.json().get("rawData")
    except Exception as exc:
        return {"error": f"bad json: {exc}", "results": []}
    if not raw:
        return {"error": "no rawData in response", "results": []}
    try:
        xml_bytes = base64.b64decode(raw)
    except Exception as exc:
        return {"error": f"base64 decode: {exc}", "results": []}

    results = _parse(xml_bytes, limit)

    # подгрузить текст верхних страниц (параллельно, с таймаутом)
    if config.FETCH_PAGES > 0 and results:
        fetch_client = http_client.get_client()
        tasks = [
            _fetch_page(fetch_client, r["url"], config.FETCH_MAX_CHARS)
            for r in results[: config.FETCH_PAGES]
        ]
        texts = await asyncio.gather(*tasks, return_exceptions=True)
        for r, t in zip(results, texts):
            if isinstance(t, str) and t:
                r["content"] = t

    return {"results": results}
