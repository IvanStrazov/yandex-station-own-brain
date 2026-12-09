# Сервер-«мозг»

OpenAI-совместимый сервис: принимает запросы от моста, отвечает вашим LLM
(с веб-поиском, памятью, афишей) и синтезирует ответ вашим голосом (`/tts`).

## Эндпоинты

- `POST /v1/chat/completions` — ответ агента (совместимо с OpenAI; `stream` поддержан).
- `POST /tts` — текст → поток Ogg/Opus 48 кГц моно вашим голосом (зовёт мост).
- `GET  /healthz`, `GET /v1/models` — служебные.

Авторизация — `Authorization: Bearer <ключ>`, где ключ задан в `CLIENT_KEYS`.

## Установка (локально / на VPS)

```bash
cd server
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env     # впишите ключи и настройки
uvicorn app.main:app --host 0.0.0.0 --port 8080
```

Проверка:

```bash
curl -s localhost:8080/healthz
curl -s localhost:8080/v1/chat/completions \
  -H "Authorization: Bearer <CLIENT_KEY>" -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"привет"}]}'
# синтез голоса:
curl -s localhost:8080/tts -H "Authorization: Bearer <CLIENT_KEY>" \
  -H "Content-Type: application/json" -d '{"text":"проверка"}' --output test.ogg
```

## Настройки (`.env`)

Все параметры и значения по умолчанию — в [.env.example](.env.example). Главное:

- **LLM**: `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` — любой
  OpenAI-совместимый эндпоинт (имена исторические).
- **Голос**: `FISH_API_KEY`, `FISH_MODEL` (бесплатный `s2.1-pro-free` или платный
  `s3-pro`), `FISH_VOICE` (reference_id из библиотеки Fish; пусто = дефолт).
- **Поиск** (опц.): `YANDEX_SEARCH_KEY` + `YANDEX_FOLDER_ID`.
- **Город по умолчанию** (опц.): `DEFAULT_CITY` — если запрос без города.
- **Тайминги**: `OVERALL_DEADLINE` держите ≤ ~13с (прошивка колонки ждёт ~15с).

## Модули

| Файл | Назначение |
|------|-----------|
| `app/main.py` | FastAPI: эндпоинты chat/tts/health |
| `app/agent.py` | агент: петля LLM + инструменты + системный промпт |
| `app/fish_tts.py` | синтез голоса через Fish (passthrough Ogg/Opus) |
| `app/yandex_search.py` | веб-поиск (Yandex Search API) + фетч страниц |
| `app/leisure.py` | инструмент `find_events` (внешняя афиша, опц.) |
| `app/memory.py` | память по клиенту: SQLite + FTS5, профиль/заметки |
| `app/portrait_update.py` | ФОНОВОЕ ведение портрета (по таймеру, не на горячем пути) |
| `app/usage.py` | учёт расхода (`usage.jsonl`) |
| `app/http_client.py` | общий httpx-клиент (keep-alive) |
| `app/config.py` | конфиг из `.env` |

## Прод (24/7): systemd + HTTPS

Шаблоны в [systemd/](systemd/) и [nginx.conf.example](nginx.conf.example).
Общая схема (под пользователя `alice`, каталог `/opt/alice/...`):

```bash
# сервис
sudo cp systemd/alice-llm.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now alice-llm
# фоновый портрет (опционально)
sudo cp systemd/alice-portrait.* /etc/systemd/system/
sudo systemctl enable --now alice-portrait.timer
```

HTTPS: nginx проксирует `127.0.0.1:8080`, сертификат — Let's Encrypt (certbot).
Бесплатный домен без регистрации — `sslip.io` (напр. `<ip-с-дефисами>.sslip.io`).
Для SSE не забудьте `proxy_buffering off;`.

Мост затем наводится на `https://<домен>/v1` (см. `../bridge/runtime.env.example`).

## Память и портрет

- На горячем пути ответа память только **читается** (релевантное под вопрос) и
  пишется дешёвый лог реплики — без LLM, чтобы не замедлять голос.
- Портрет пользователя консолидируется **фоново** (`python -m app.portrait_update`
  по таймеру): разбирает накопленные реплики одним вызовом LLM и обновляет профиль.
- Глубина памяти настраивается отдельно для хозяина и гостей
  (`PORTRAIT_OWNER_DEPTH`, `PORTRAIT_GUESTS_DEPTH`: `full` | `light` | `off`).
  По умолчанию про хозяина — подробно, про гостей — только поверхностно: имя, кто он
  хозяину и что любит (еда, музыка, кино, увлечения). Работа, здоровье, деньги,
  отношения и прочие личные подробности гостей не сохраняются. Секреты (пароли,
  ключи, номера карт/документов, адрес, телефон, почта) не сохраняются ни для кого.
  Отсев делает LLM по инструкции, а не жёсткий фильтр.
- Инструменты `remember`/`forget` на горячем пути выключены по умолчанию
  (`MEMORY_INLINE_WRITE=0`).
