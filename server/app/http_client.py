"""Общий httpx-клиент с пулом и keep-alive.

Зачем: сервис на каждый голосовой запрос ходит к одним и тем же внешним
хостам (DeepSeek, Yandex Search). Раньше на каждый вызов создавался свежий
AsyncClient → новый DNS-lookup + TLS-хэндшейк каждый раз. Общий клиент держит
соединения открытыми (keep-alive), поэтому повторные запросы не платят за
повторные DNS/TLS. Таймаут задаётся per-request при каждом вызове.
"""
import httpx

_client: httpx.AsyncClient | None = None

# UA для фетча страниц выдачи (для API-хостов неважно, но пусть будет общий).
USER_AGENT = "Mozilla/5.0 (compatible; station-llm/1.0)"


def get_client() -> httpx.AsyncClient:
    """Ленивый синглтон. Создаётся внутри работающего event loop (при первом вызове)."""
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            # дефолтный таймаут-страховка; реальный передаём per-request
            timeout=httpx.Timeout(15.0),
            # держим соединения тёплыми между запросами (колонка шлёт их пачками
            # и с паузами); 120 с достаточно, чтобы бурст запросов переиспользовал коннект
            limits=httpx.Limits(
                max_keepalive_connections=20,
                max_connections=50,
                keepalive_expiry=120.0,
            ),
            headers={"User-Agent": USER_AGENT},
        )
    return _client


async def aclose() -> None:
    """Закрыть пул (для graceful shutdown, если понадобится)."""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None
