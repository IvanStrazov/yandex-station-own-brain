"""Агент: DeepSeek (chat_completions) + инструменты (поиск Яндекса, афиша событий).
Одна петля с набором инструментов, лимит раундов и дедлайн — чтобы голос не висел."""
import json
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

from . import config, http_client, leisure, memory, yandex_search

# Запросы про время/дату — ловим дёшево регуляркой, чтобы подмешивать текущее
# время в промпт ТОЛЬКО для них (на обычных запросах — ноль лишних токенов).
_TIME_RE = re.compile(
    r"(котор\w*\s+(?:сейчас\s+)?час"
    r"|сколько\s+(?:сейчас\s+)?врем"
    r"|во\s?сколько"
    r"|точн\w*\s+врем|текущ\w*\s+врем"
    r"|врем\w*\s+(?:сейчас|в\s+\w+|по\s)"
    r"|сейчас\s+врем"
    r"|как\w*\s+(?:сейчас\s+|сегодня\s+|нынче\s+)?(?:дата|число|день)"
    r"|сегодняшн\w*\s+(?:дата|число|день)"
    r"|день\s+недели"
    r"|какое\s+число"
    r"|часово\w*\s+пояс)",
    re.IGNORECASE,
)
_WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля",
           "августа", "сентября", "октября", "ноября", "декабря")


def _now_msk_hint() -> str:
    # Сервер может быть в любом поясе — считаем московское явно от UTC+3.
    now = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=3)))
    return (
        "Текущие дата и время (Москва, UTC+3): "
        f"{_WEEKDAYS[now.weekday()]}, {now.day} {_MONTHS[now.month - 1]} {now.year} г., "
        f"{now:%H:%M}. Для вопросов о времени и дате опирайся на это значение; "
        "для других часовых поясов пересчитывай от московского (UTC+3)."
    )

SYSTEM_PROMPT = (
    "Ты — голосовой помощник умной колонки: твой ответ озвучивается вслух. "
    "Отвечай кратко, разговорно и по делу, без списков, таблиц и разметки, обычными фразами, на языке пользователя.\n"
    "У тебя есть инструменты:\n"
    "- web_search — поиск в интернете для свежей или фактической информации (новости, цены, курсы, погода, факты);\n"
    "- find_events — афиша событий города на дату (концерты, стендап, театр, выставки, кино и т.п.). "
    "Используй его для вопросов «куда сходить», «что идёт», «афиша», про конкретные мероприятия и даты.\n"
    "Вызывай инструмент только когда он реально нужен. Если инструмент ничего не дал — честно скажи и ответь по знаниям.\n"
    "Не задавай уточняющих вопросов, если можешь разумно предположить, "
    "и сразу давай один законченный ответ, не переспрашивая.\n"
    "НЕ ВЫДУМЫВАЙ факты, которых не знаешь: не сочиняй имена, числа, даты, цены, события, цитаты и прочие детали. "
    "Если не уверен или данных нет — либо воспользуйся web_search для свежей/проверяемой информации, либо честно скажи, "
    "что не знаешь или не уверен. Лучше коротко признать незнание, чем выдать правдоподобную выдумку. "
    "\n"
    "Память: если ниже дан блок «Портрет пользователя» — учитывай его в ответе, но не зачитывай его вслух и не упоминай, "
    "что это из памяти. Если пользователь просит что-то запомнить или забыть — коротко подтверди обычной фразой "
    "(напр. «Хорошо, запомню»); это сохранится само, ничего больше делать не нужно.\n"
    "\n"
    "\n"

)

_WEB_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": "Поиск в интернете (Яндекс) для свежей или фактической информации.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Короткий поисковый запрос"}
            },
            "required": ["query"],
        },
    },
}

_FIND_EVENTS_TOOL = {
    "type": "function",
    "function": {
        "name": "find_events",
        "description": (
            "Афиша событий города на дату: концерты, стендап, театр, выставки, кино, спорт, детское и т.д. "
            "Для вопросов «куда сходить», «что идёт», афиша, мероприятия."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "Город, напр. спб, Москва"},
                "day": {
                    "type": "string",
                    "enum": ["today", "tomorrow", "weekend"],
                    "description": "День (если не задана конкретная дата)",
                },
                "date": {"type": "string", "description": "Конкретная дата YYYY-MM-DD"},
                "category": {
                    "type": "string",
                    "description": "standup, concert, theater, exhibition, cinema, sport, kids, festival, lecture",
                },
                "evening": {"type": "boolean", "description": "Только вечерние события (после 17:00)"},
                "only_free": {"type": "boolean", "description": "Только бесплатные"},
            },
            "required": ["city"],
        },
    },
}


_REMEMBER_TOOL = {
    "type": "function",
    "function": {
        "name": "remember",
        "description": (
            "Сохранить устойчивый факт/привычку/предпочтение пользователя в долговременную память "
            "(город, вкусы, диета, распорядок, как обращаться и т.п.). Коротко, от третьего лица."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Короткий факт, напр. «любит стендап»"},
                "scope": {
                    "type": "string",
                    "enum": ["profile", "note"],
                    "description": "profile — устойчивая черта (по умолчанию); note — эпизодический факт",
                },
            },
            "required": ["text"],
        },
    },
}

_FORGET_TOOL = {
    "type": "function",
    "function": {
        "name": "forget",
        "description": "Удалить из памяти записи, содержащие указанный текст (по просьбе пользователя).",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Что забыть, напр. «стендап»"}
            },
            "required": ["query"],
        },
    },
}


def _tools() -> list:
    tools = [_WEB_SEARCH_TOOL]
    if config.LEISURE_ENABLED:
        tools.append(_FIND_EVENTS_TOOL)
    # Запись памяти на горячем пути — только если явно включено.
    # По умолчанию портрет ведётся фоново (app.portrait_update), не во время запроса.
    if config.MEMORY_ENABLED and config.MEMORY_INLINE_WRITE:
        tools.append(_REMEMBER_TOOL)
        tools.append(_FORGET_TOOL)
    return tools


def _format_search(res: dict) -> str:
    if not res.get("results"):
        return json.dumps({"status": "no_results", "error": res.get("error")}, ensure_ascii=False)
    lines = []
    for i, r in enumerate(res["results"], 1):
        block = f"[{i}] {r['title']}\n{r['snippet']}\nИсточник: {r['url']}"
        if r.get("content"):
            block += "\nТекст со страницы:\n" + r["content"]
        lines.append(block)
    return "Результаты веб-поиска:\n\n" + "\n\n".join(lines)


def _format_events(res: dict) -> str:
    evs = res.get("events") or []
    if not evs:
        return json.dumps(
            {"status": "no_events", "error": res.get("error"), "count": 0}, ensure_ascii=False
        )
    head = f"Афиша: найдено {res.get('count')} (город {res.get('city')}, дни {res.get('days')}):"
    lines = [head]
    for e in evs[:12]:
        price = "бесплатно" if e.get("is_free") else (e.get("price") or "")
        parts = [
            e.get("title") or "?",
            e.get("category") or "",
            e.get("start") or "",
            e.get("place") or "",
            price,
            e.get("url") or "",
        ]
        lines.append("- " + " | ".join(str(p) for p in parts if p not in (None, "")))
    return "\n".join(lines)


async def _call_llm(messages: list, tools, deadline: float) -> dict:
    body = {"model": config.LLM_MODEL, "messages": messages, "max_tokens": config.MAX_OUTPUT_TOKENS}
    if config.REASONING_EFFORT:
        body["reasoning_effort"] = config.REASONING_EFFORT
    if tools:
        body["tools"] = tools
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}", "Content-Type": "application/json"}
    timeout = max(3.0, deadline - time.monotonic())
    client = http_client.get_client()
    resp = await client.post(
        f"{config.LLM_BASE_URL}/chat/completions", json=body, headers=headers, timeout=timeout
    )
    resp.raise_for_status()
    return resp.json()


async def _run_tool(name: str, args: dict, meta: dict, client: str) -> str:
    if name == "web_search":
        query = (args.get("query") or "").strip()
        meta["searched"] = True
        meta["search_query"] = query
        return _format_search(await yandex_search.search(query))
    if name == "find_events":
        meta["events_called"] = True
        meta["events_args"] = args
        return _format_events(await leisure.find_events(args))
    if name == "remember":
        res = memory.remember(client, args.get("text") or "", args.get("scope") or "profile")
        meta["remembered"] = res.get("saved")
        return json.dumps(res, ensure_ascii=False)
    if name == "forget":
        res = memory.forget(client, args.get("query") or "")
        meta["forgot"] = res.get("deleted")
        return json.dumps(res, ensure_ascii=False)
    return json.dumps({"error": f"unknown tool {name}"}, ensure_ascii=False)


async def run_agent(messages: list, client: str = "") -> tuple[str, dict]:
    """messages: [{role, content}]. Возвращает (ответ, meta)."""
    start = time.monotonic()
    deadline = start + config.OVERALL_DEADLINE
    meta = {"searched": False, "search_query": None, "events_called": False, "error": None,
            "usage": {}, "rounds": 0, "memory_used": False}
    # ленивая подгрузка памяти: только релевантное под последний вопрос
    last_user = next((m.get("content") for m in reversed(messages) if m.get("role") == "user"), "")
    mem = memory.recall(client, last_user or "")
    sys_content = SYSTEM_PROMPT
    if mem:
        sys_content += "\n\nЧто известно о пользователе:\n" + mem
        meta["memory_used"] = True
    if _TIME_RE.search(last_user or ""):
        sys_content += "\n\n" + _now_msk_hint()
        meta["time_injected"] = True
    if config.DEFAULT_CITY:
        sys_content += f"\n\nЕсли город не указан, считай {config.DEFAULT_CITY}."
    convo = [{"role": "system", "content": sys_content}] + messages
    tools = _tools()
    rounds = 0

    while True:
        try:
            resp = await _call_llm(convo, tools, deadline)
        except Exception as exc:
            meta["error"] = f"llm: {exc}"
            return ("Сейчас не получилось получить ответ нейросети. Попробуйте ещё раз.", meta)

        msg = resp["choices"][0]["message"]
        if resp.get("usage"):
            meta["usage"] = resp["usage"]

        tool_calls = msg.get("tool_calls")
        can_call = tool_calls and rounds < config.MAX_SEARCH_ROUNDS and time.monotonic() < deadline - 2
        if can_call:
            convo.append(
                {"role": "assistant", "content": msg.get("content") or "", "tool_calls": tool_calls}
            )
            for tc in tool_calls:
                name = tc.get("function", {}).get("name", "")
                try:
                    args = json.loads(tc["function"].get("arguments") or "{}")
                except Exception:
                    args = {}
                content = await _run_tool(name, args, meta, client)
                convo.append({"role": "tool", "tool_call_id": tc["id"], "content": content})
            rounds += 1
            meta["rounds"] = rounds
            tools = None  # после лимита раундов — финальный ответ
            continue

        answer = (msg.get("content") or "").strip()
        if not answer:
            answer = "Извините, не получилось сформулировать ответ."
        return (answer, meta)
