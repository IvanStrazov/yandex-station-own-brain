"""Фоновая консолидация портрета пользователя.

НЕ вызывается на горячем пути голосового запроса. Запускается отдельно
(systemd-таймер → `python -m app.portrait_update`): разбирает накопленные в
`transcript` реплики по каждому клиенту, одним LLM-вызовом обновляет
структурированный портрет (поля PORTRAIT_FIELDS) и сохраняет его в память.

Горячий путь только пишет реплики (memory.log_turn) — дёшево и без LLM.
"""
import asyncio
import json
import re
import sys
import time

import httpx

from . import config, memory

_DEPTHS = ("full", "light", "off")

_SENSITIVE = (
    "здоровье и болезни, деньги и долги, личные отношения и интим, политику и религию, конфликты и ссоры, "
    "чужие тайны и всё, что человек явно не хотел бы, чтобы о нём помнили"
)


def _depth(value: str, default: str) -> str:
    return value if value in _DEPTHS else default


def _owner_rules(depth: str) -> str:
    who = f"Хозяин колонки — {config.PORTRAIT_OWNER_NAME}. " if config.PORTRAIT_OWNER_NAME else ""
    if depth == "off":
        return who + "О хозяине не храни ничего, кроме того, как к нему обращаться. "
    if depth == "light":
        return who + (
            "О хозяине храни только поверхностное: как к нему обращаться и имя; вкусы — еда, музыка, кино, что любит и не любит; "
            f"хобби и интересы. Не храни работу, распорядок, семейные подробности, а также {_SENSITIVE}. "
        )
    return who + (
        "О хозяине храни только устойчивое: как к нему обращаться и имя, пол/возраст если сказал, город; вкусы, еду и диету, музыку/кино, "
        "что любит и не любит; работу/учёбу, привычки и распорядок; семью, друзей, питомцев и их имена; хобби и интересы. "
    )


def _guests_rules(depth: str) -> str:
    if depth == "off":
        return "О других людях (гости, друзья, родные) не храни ничего; в поле people оставь только питомцев хозяина. "
    if depth == "light":
        return (
            "О других людях (гости, друзья, родные) — в поле people — храни только поверхностное: имя, кто он хозяину (друг, брат) "
            "и что любит — еда, музыка, кино, увлечения. Больше ничего: ни работы, ни распорядка, ни подробностей жизни, "
            f"ни {_SENSITIVE}. Если в текущем портрете о ком-то из них хранится больше — сократи до этого. "
        )
    return "О других людях (гости, друзья, родные) — в поле people — храни имена, кто они хозяину и устойчивые факты о них. "


def _system_prompt() -> str:
    owner = _depth(config.PORTRAIT_OWNER_DEPTH, "full")
    guests = _depth(config.PORTRAIT_GUESTS_DEPTH, "light")
    return (
        "Ты ведёшь компактный портрет хозяина умной колонки и его близких, чтобы ассистент знал их между разговорами. "
        "Голоса колонка не различает: по смыслу реплик пойми, говорит ли хозяин или гость, и о ком факт. "
        "На вход — текущий портрет (по полям) и новые реплики (с ответами колонки для контекста). "
        "Обнови портрет: добавь новые УСТОЙЧИВЫЕ факты, поправь изменившиеся, убери устаревшие и противоречивые. "
        + _owner_rules(owner)
        + _guests_rules(guests)
        + "Никогда не включай разовое и сиюминутное (погода, конкретный вопрос дня), а также секреты: пароли, ключи, "
        "номера карт/документов, адрес, телефон, почту. "
        "Учитывай явные просьбы «запомни …» и «забудь …». Пиши коротко, по-русски, от третьего лица, без кавычек и markdown. "
        "Если про поле ничего не известно — верни пустую строку. "
        "Верни СТРОГО один JSON-объект с ключами: "
        + ", ".join(k for k, _ in memory.PORTRAIT_FIELDS)
        + ". Значения — строки. Ничего, кроме JSON."
    )

_KEY_BY_LABEL = {lbl: key for key, lbl in memory.PORTRAIT_FIELDS}
_LABEL_BY_KEY = {key: lbl for key, lbl in memory.PORTRAIT_FIELDS}


def _build_user_prompt(portrait: dict, turns: list) -> str:
    # текущий портрет (ключи-поля для модели)
    cur = {k: portrait.get(lbl, "") for k, lbl in [(key, lbl) for key, lbl in memory.PORTRAIT_FIELDS]}
    parts = ["Текущий портрет (JSON):", json.dumps(cur, ensure_ascii=False)]
    parts.append("\nНовые реплики (старые → новые):")
    for t in turns:
        u = (t.get("user_text") or "").strip()
        a = (t.get("assistant_text") or "").strip()
        if u:
            parts.append(f"- пользователь: {u}")
        if a:
            parts.append(f"  колонка: {a}")
    parts.append("\nВерни обновлённый портрет одним JSON-объектом.")
    return "\n".join(parts)


def _parse_json(text: str) -> dict:
    text = (text or "").strip()
    if not text:
        return {}
    # снять ```json ... ``` если модель обернула
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        text = m.group(0)
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


async def _consolidate(portrait: dict, turns: list) -> dict | None:
    body = {
        "model": config.PORTRAIT_MODEL,
        "messages": [
            {"role": "system", "content": _system_prompt()},
            {"role": "user", "content": _build_user_prompt(portrait, turns)},
        ],
        "max_tokens": config.PORTRAIT_MAX_TOKENS,
    }
    if config.REASONING_EFFORT:
        body["reasoning_effort"] = config.REASONING_EFFORT
    headers = {
        "Authorization": f"Bearer {config.LLM_API_KEY}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=config.PORTRAIT_TIMEOUT) as cl:
        resp = await cl.post(
            f"{config.LLM_BASE_URL}/chat/completions", json=body, headers=headers
        )
    resp.raise_for_status()
    data = resp.json()
    content = data["choices"][0]["message"].get("content") or ""
    obj = _parse_json(content)
    if not obj:
        return None
    # ключи модели → метки БД; всё в пределах потолка
    fields: dict = {}
    for key, lbl in memory.PORTRAIT_FIELDS:
        val = obj.get(key)
        if isinstance(val, (list, tuple)):
            val = "; ".join(str(x) for x in val if x)
        val = (str(val).strip() if val is not None else "")
        if val:
            fields[lbl] = val
    # общий потолок на весь портрет
    total = 0
    capped: dict = {}
    for lbl in memory.PORTRAIT_LABELS:
        if lbl in fields:
            v = fields[lbl]
            if total + len(v) > config.PORTRAIT_MAX_CHARS:
                v = v[: max(0, config.PORTRAIT_MAX_CHARS - total)]
            if v:
                capped[lbl] = v
                total += len(v)
    return capped


async def run_once() -> dict:
    """Один проход по всем клиентам с накопленными репликами. Возвращает сводку."""
    summary = {"clients": 0, "updated": 0, "skipped": 0, "errors": 0}
    if not (config.MEMORY_ENABLED and config.PORTRAIT_ENABLED):
        print("portrait_update: disabled")
        return summary
    if not config.LLM_API_KEY:
        print("portrait_update: no LLM_API_KEY")
        return summary
    clients = memory.clients_with_transcript()
    for client in clients:
        summary["clients"] += 1
        turns = memory.take_transcript(client)
        if len(turns) < config.PORTRAIT_MIN_TURNS:
            summary["skipped"] += 1
            continue
        consumed_ids = [t["id"] for t in turns]
        portrait = memory.current_portrait(client)
        try:
            fields = await _consolidate(portrait, turns)
        except Exception as exc:  # сеть/лимит — не теряем транскрипт, повторим в след. раз
            summary["errors"] += 1
            print(f"portrait_update: client={client!r} error: {exc}")
            continue
        if fields is None:
            # модель не вернула валидный JSON — транскрипт съедаем (иначе зациклимся),
            # но портрет не трогаем
            memory.save_portrait(client, portrait_as_is(portrait), consumed_ids)
            summary["skipped"] += 1
            print(f"portrait_update: client={client!r} no valid json, kept portrait")
            continue
        memory.save_portrait(client, fields, consumed_ids)
        summary["updated"] += 1
        print(f"portrait_update: client={client!r} updated, turns={len(turns)}, fields={list(fields)}")
    return summary


def portrait_as_is(portrait: dict) -> dict:
    """Портрет без изменений (метка→текст) — для случая невалидного ответа модели."""
    return {lbl: portrait[lbl] for lbl in portrait}


if __name__ == "__main__":
    t0 = time.monotonic()
    res = asyncio.run(run_once())
    dt = time.monotonic() - t0
    print(f"portrait_update: done in {dt:.1f}s {res}")
    sys.exit(0)
