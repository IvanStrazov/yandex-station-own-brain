"""Память агента по клиентам: SQLite + полнотекстовый индекс (FTS5).

Идея — экономия токенов: в запрос кладём не весь архив, а только релевантное.
- scope='profile' — устойчивые черты/привычки/факты о пользователе: подгружаются всегда
  (их мало, занимают немного), чтобы агент знал пользователя.
- scope='note'    — эпизодические факты: достаются ЛЕНИВО по индексу (FTS) под конкретный
  вопрос, а не целиком.
Если FTS5 в сборке SQLite недоступен — откатываемся на простое LIKE-сканирование.
"""
import os
import re
import sqlite3
import threading
import time

from . import config

_lock = threading.Lock()
_conn = None
_has_fts = False

# Поля портрета: (ключ для LLM-JSON, человекочитаемая метка в БД/промпте).
# Портрет хранится как profile-строки, по одной на поле (text — содержимое поля).
PORTRAIT_FIELDS = [
    ("who", "кто"),            # имя, как обращаться, пол/возраст, город
    ("tastes", "вкусы"),       # еда/диета, музыка, кино, что любит/не любит
    ("routine", "распорядок"),  # работа/учёба, привычки, расписание
    ("people", "близкие"),     # семья, друзья, питомцы, имена
    ("interests", "интересы"),  # хобби, темы, увлечения
    ("other", "прочее"),       # прочие устойчивые факты
]
PORTRAIT_LABELS = [lbl for _, lbl in PORTRAIT_FIELDS]

_WORD_RE = re.compile(r"[0-9A-Za-zА-Яа-яЁё]{3,}")
_STOP = {
    "что", "как", "это", "или", "так", "там", "тут", "для", "про", "под", "над", "без",
    "мне", "меня", "мой", "моя", "мои", "тебе", "вас", "нам", "them", "the", "and", "you",
    "какой", "какая", "какие", "когда", "где", "кто", "чем", "уже", "ещё", "еще", "бы",
}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _connect():
    global _conn, _has_fts
    if _conn is not None:
        return _conn
    path = config.MEMORY_DB
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.Error:
        pass
    conn.execute(
        """CREATE TABLE IF NOT EXISTS memories(
            id INTEGER PRIMARY KEY,
            client TEXT NOT NULL,
            scope TEXT NOT NULL DEFAULT 'note',
            text TEXT NOT NULL,
            created_at TEXT,
            updated_at TEXT,
            hits INTEGER DEFAULT 0
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_mem_client ON memories(client, scope)")
    # миграция: поле portrait-категории у profile-строк
    cols = [r[1] for r in conn.execute("PRAGMA table_info(memories)").fetchall()]
    if "field" not in cols:
        conn.execute("ALTER TABLE memories ADD COLUMN field TEXT")
    # сырой журнал реплик — материал для фоновой консолидации портрета
    conn.execute(
        """CREATE TABLE IF NOT EXISTS transcript(
            id INTEGER PRIMARY KEY,
            client TEXT NOT NULL,
            user_text TEXT,
            assistant_text TEXT,
            created_at TEXT
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tr_client ON transcript(client, id)")
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(text, tokenize='unicode61')"
        )
        _has_fts = True
    except sqlite3.OperationalError:
        _has_fts = False
    conn.commit()
    _conn = conn
    return conn


def _tokens(text: str) -> list:
    out, seen = [], set()
    for w in _WORD_RE.findall((text or "").lower()):
        if w in _STOP or w in seen:
            continue
        seen.add(w)
        out.append(w)
    return out


def remember(client: str, text: str, scope: str = "profile") -> dict:
    text = (text or "").strip()
    if not text:
        return {"ok": False, "error": "empty"}
    if len(text) > 400:
        text = text[:400]
    scope = "note" if str(scope).lower() == "note" else "profile"
    with _lock:
        conn = _connect()
        # дедуп: не плодим одинаковые (без учёта регистра)
        row = conn.execute(
            "SELECT id FROM memories WHERE client=? AND lower(text)=lower(?)", (client, text)
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE memories SET updated_at=?, scope=? WHERE id=?", (_now(), scope, row["id"])
            )
            conn.commit()
            return {"ok": True, "saved": text, "dup": True}
        cur = conn.execute(
            "INSERT INTO memories(client, scope, text, created_at, updated_at) VALUES(?,?,?,?,?)",
            (client, scope, text, _now(), _now()),
        )
        if _has_fts:
            try:
                conn.execute(
                    "INSERT INTO memories_fts(rowid, text) VALUES(?, ?)", (cur.lastrowid, text)
                )
            except sqlite3.Error:
                pass
        conn.commit()
        return {"ok": True, "saved": text}


def forget(client: str, query: str) -> dict:
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "empty"}
    with _lock:
        conn = _connect()
        rows = conn.execute(
            "SELECT id FROM memories WHERE client=? AND lower(text) LIKE lower(?)",
            (client, f"%{query}%"),
        ).fetchall()
        ids = [r["id"] for r in rows]
        for i in ids:
            conn.execute("DELETE FROM memories WHERE id=?", (i,))
            if _has_fts:
                try:
                    conn.execute("DELETE FROM memories_fts WHERE rowid=?", (i,))
                except sqlite3.Error:
                    pass
        conn.commit()
        return {"ok": True, "deleted": len(ids)}


def _recall_notes(conn, client: str, query: str, limit: int) -> list:
    toks = _tokens(query)
    if not toks:
        return []
    if _has_fts:
        match = " OR ".join(f'"{t}"*' for t in toks[:8])
        try:
            rows = conn.execute(
                "SELECT m.id AS id, m.text AS text FROM memories_fts f "
                "JOIN memories m ON m.id=f.rowid "
                "WHERE memories_fts MATCH ? AND m.client=? AND m.scope='note' "
                "ORDER BY rank LIMIT ?",
                (match, client, limit),
            ).fetchall()
            return rows
        except sqlite3.Error:
            pass
    # fallback: LIKE по любому токену
    like_clauses = " OR ".join("lower(text) LIKE ?" for _ in toks[:8])
    params = [client] + [f"%{t}%" for t in toks[:8]] + [limit]
    rows = conn.execute(
        f"SELECT id, text FROM memories WHERE client=? AND scope='note' AND ({like_clauses}) "
        "ORDER BY updated_at DESC LIMIT ?",
        params,
    ).fetchall()
    return rows


def recall(client: str, query: str) -> str:
    """Вернуть компактный блок портрета пользователя для подстановки в system-prompt.

    Портрет (profile) — структурированный, по полям, грузится всегда (его мало).
    Эпизодические notes — лениво по индексу под конкретный вопрос.
    """
    if not config.MEMORY_ENABLED or not client:
        return ""
    try:
        with _lock:
            conn = _connect()
            profile = conn.execute(
                "SELECT field, text FROM memories WHERE client=? AND scope='profile' "
                "ORDER BY updated_at DESC LIMIT ?",
                (client, config.MEMORY_PROFILE_LIMIT),
            ).fetchall()
            notes = _recall_notes(conn, client, query, config.MEMORY_NOTE_LIMIT)
            hit_ids = [r["id"] for r in notes if "id" in r.keys()]
            if hit_ids:
                conn.executemany(
                    "UPDATE memories SET hits=hits+1 WHERE id=?", [(i,) for i in hit_ids]
                )
                conn.commit()
    except Exception:
        return ""

    # портрет: группируем по полю, порядок — как в PORTRAIT_FIELDS
    by_field: dict = {}
    for r in profile:
        txt = (r["text"] or "").strip()
        if not txt:
            continue
        fld = (r["field"] if "field" in r.keys() else None) or "прочее"
        by_field.setdefault(fld, []).append(txt)
    lines: list = []
    ordered = PORTRAIT_LABELS + [f for f in by_field if f not in PORTRAIT_LABELS]
    for fld in ordered:
        if by_field.get(fld):
            lines.append(f"{fld}: " + "; ".join(by_field[fld]))
    # эпизодические — отдельными буллетами
    seen = {l.lower() for l in lines}
    for r in notes:
        t = (r["text"] or "").strip()
        if t and ("- " + t).lower() not in seen:
            seen.add(("- " + t).lower())
            lines.append("- " + t)

    if not lines:
        return ""
    out, total = [], 0
    for ln in lines:
        if total + len(ln) > config.MEMORY_MAX_CHARS:
            break
        out.append(ln)
        total += len(ln)
    return "\n".join(out)


# --- транскрипт реплик (горячий путь: только дешёвая запись) ---

def log_turn(client: str, user_text: str, assistant_text: str) -> None:
    """Записать реплику диалога как материал для фоновой консолидации портрета.
    Дёшево и не блокирующе: один insert, никаких LLM-вызовов, не ломает ответ."""
    if not (config.MEMORY_ENABLED and config.PORTRAIT_ENABLED) or not client:
        return
    user_text = (user_text or "").strip()
    assistant_text = (assistant_text or "").strip()
    if not user_text:
        return
    try:
        with _lock:
            conn = _connect()
            conn.execute(
                "INSERT INTO transcript(client, user_text, assistant_text, created_at) "
                "VALUES(?,?,?,?)",
                (client, user_text[:1000], assistant_text[:1000], _now()),
            )
            # держим не больше последних N реплик на клиента
            conn.execute(
                "DELETE FROM transcript WHERE client=? AND id NOT IN "
                "(SELECT id FROM transcript WHERE client=? ORDER BY id DESC LIMIT ?)",
                (client, client, config.PORTRAIT_TRANSCRIPT_CAP),
            )
            conn.commit()
    except Exception:
        pass


# --- фоновая консолидация портрета (вызывается из app.portrait_update) ---

def clients_with_transcript() -> list:
    try:
        with _lock:
            conn = _connect()
            rows = conn.execute("SELECT DISTINCT client FROM transcript").fetchall()
        return [r[0] for r in rows]
    except Exception:
        return []


def take_transcript(client: str) -> list:
    """Все накопленные реплики клиента (старые→новые)."""
    with _lock:
        conn = _connect()
        rows = conn.execute(
            "SELECT id, user_text, assistant_text, created_at FROM transcript "
            "WHERE client=? ORDER BY id",
            (client,),
        ).fetchall()
    return [dict(r) for r in rows]


def current_portrait(client: str) -> dict:
    """Текущий портрет по полям: {метка: текст}."""
    with _lock:
        conn = _connect()
        rows = conn.execute(
            "SELECT field, text FROM memories WHERE client=? AND scope='profile'", (client,)
        ).fetchall()
    out: dict = {}
    for r in rows:
        fld = (r["field"] if "field" in r.keys() else None) or "прочее"
        txt = (r["text"] or "").strip()
        if txt:
            out.setdefault(fld, []).append(txt)
    return {f: "; ".join(v) for f, v in out.items()}


def save_portrait(client: str, fields: dict, consumed_ids: list) -> None:
    """Перезаписать портрет клиента (одна строка на поле) и удалить разобранные реплики.
    Атомарно: старый профиль заменяется новым, consumed_ids — транскрипт, что пошёл в работу."""
    with _lock:
        conn = _connect()
        old = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM memories WHERE client=? AND scope='profile'", (client,)
            ).fetchall()
        ]
        for i in old:
            conn.execute("DELETE FROM memories WHERE id=?", (i,))
            if _has_fts:
                try:
                    conn.execute("DELETE FROM memories_fts WHERE rowid=?", (i,))
                except sqlite3.Error:
                    pass
        for fld, text in fields.items():
            text = (text or "").strip()
            if not text:
                continue
            cur = conn.execute(
                "INSERT INTO memories(client, scope, field, text, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (client, "profile", fld, text[:400], _now(), _now()),
            )
            if _has_fts:
                try:
                    conn.execute(
                        "INSERT INTO memories_fts(rowid, text) VALUES(?, ?)", (cur.lastrowid, text)
                    )
                except sqlite3.Error:
                    pass
        if consumed_ids:
            conn.executemany(
                "DELETE FROM transcript WHERE id=?", [(i,) for i in consumed_ids]
            )
        conn.commit()
