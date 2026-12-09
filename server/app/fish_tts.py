"""Синтез речи через Fish Audio TTS -> готовый Ogg/Opus 48к моно.

Fish отдаёт `format:"opus"` как стандартный Ogg/Opus (OggS + OpusHead,
channels=1, input_sr=48000) — ровно то, что ест oggSpeech моста и аудиоклиент
колонки, поэтому транскод не нужен: отдаём байты как есть (passthrough).

Поток держим открытым и отдаём чанками (StreamingResponse на стороне main),
но статус ответа Fish проверяем ДО первого чанка — чтобы при ошибке Fish
эндпоинт вернул не-200 и мост откатился на штатный голос Яндекса.
"""
from __future__ import annotations

import httpx

from . import config, http_client


class FishError(Exception):
    def __init__(self, status: int, detail: str):
        self.status = status
        self.detail = detail
        super().__init__(f"fish tts {status}: {detail}")


def _build_body(text: str, voice: str | None) -> dict:
    body = {
        "text": text,
        "format": "opus",
        "sample_rate": config.FISH_SAMPLE_RATE,
        "latency": config.FISH_LATENCY,
        "normalize": True,
    }
    if config.FISH_LANGUAGE:
        body["language"] = config.FISH_LANGUAGE
    ref = voice if voice is not None else config.FISH_VOICE
    if ref:
        body["reference_id"] = ref
    return body


async def open_stream(
    text: str, model: str | None = None, voice: str | None = None
) -> httpx.Response:
    """Открывает потоковый ответ Fish TTS. Бросает FishError, если ключа нет
    или Fish вернул не-200 (ответ уже прочитан и закрыт). При успехе возвращает
    открытый httpx.Response — вызывающий ОБЯЗАН пройти aiter_bytes() и aclose()."""
    if not config.FISH_API_KEY:
        raise FishError(503, "FISH_API_KEY not configured")

    client = http_client.get_client()
    headers = {
        "Authorization": "Bearer " + config.FISH_API_KEY,
        "Content-Type": "application/json",
        "model": model or config.FISH_MODEL,
    }
    req = client.build_request(
        "POST",
        config.FISH_TTS_URL,
        json=_build_body(text, voice),
        headers=headers,
        timeout=httpx.Timeout(config.FISH_TIMEOUT),
    )
    resp = await client.send(req, stream=True)
    if resp.status_code != 200:
        try:
            raw = await resp.aread()
            detail = raw.decode("utf-8", "replace")[:300]
        finally:
            await resp.aclose()
        raise FishError(resp.status_code, detail)
    return resp
