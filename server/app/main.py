"""OpenAI-совместимый сервис: /v1/chat/completions -> DeepSeek + поиск Яндекса.
Мультиклиент: авторизация по ключу (Authorization: Bearer <key>)."""
import json
import time
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from . import config, agent, fish_tts, memory, usage

app = FastAPI(title="local-llm-server")
MODEL_ID = "local-llm"


def _auth(request: Request) -> str:
    header = request.headers.get("authorization", "")
    key = header[7:].strip() if header.lower().startswith("bearer ") else header.strip()
    name = config.CLIENT_KEYS.get(key)
    if not name:
        raise HTTPException(status_code=401, detail="invalid api key")
    return name


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "model": MODEL_ID, "clients": len(config.CLIENT_KEYS)}


@app.get("/v1/models")
async def models(request: Request):
    _auth(request)
    return {"object": "list", "data": [{"id": MODEL_ID, "object": "model", "owned_by": "local"}]}


@app.post("/tts")
async def tts(request: Request):
    """Текст -> Ogg/Opus 48к моно голосом Fish (passthrough, стрим).

    Мост зовёт этот эндпоинт вместо TtsGenerate->Яндекс для llm-ответов.
    При любой ошибке Fish возвращаем не-200, чтобы мост откатился на голос Алисы."""
    _auth(request)
    if not config.FISH_ENABLED:
        raise HTTPException(status_code=503, detail="fish tts disabled")
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="invalid json")
    text = (body.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="empty text")
    model = body.get("model") or None
    voice = body.get("voice")  # None -> дефолт из конфига; "" -> явно без reference_id

    try:
        resp = await fish_tts.open_stream(text, model=model, voice=voice)
    except fish_tts.FishError as e:
        # 502: мост поймёт, что синтез не удался, и сыграет штатным голосом
        return JSONResponse(status_code=502, content={"error": "fish_tts", "status": e.status, "detail": e.detail})

    async def body_gen():
        try:
            async for chunk in resp.aiter_bytes():
                if chunk:
                    yield chunk
        finally:
            await resp.aclose()

    return StreamingResponse(body_gen(), media_type="audio/ogg")


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    client = _auth(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="invalid json")

    messages = body.get("messages") or []
    stream = bool(body.get("stream"))
    # берём только диалоговые роли; свои инструменты клиента игнорируем — агент свой
    convo = [
        {"role": m.get("role"), "content": m.get("content") or ""}
        for m in messages
        if m.get("role") in ("system", "user", "assistant") and m.get("content")
    ]

    t0 = time.monotonic()
    answer, meta = await agent.run_agent(convo, client=client)
    dt = time.monotonic() - t0
    usage.log(client, meta, dt)
    # записываем реплику как материал для ФОНОВОЙ консолидации портрета
    # (сам портрет во время запроса не трогаем — это дешёвый insert, не LLM)
    last_user = next(
        (m.get("content") for m in reversed(convo) if m.get("role") == "user"), ""
    )
    memory.log_turn(client, last_user, answer)

    cid = "chatcmpl-" + uuid.uuid4().hex[:24]
    created = int(time.time())
    usage_obj = meta.get("usage") or {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
    }

    if stream:
        def sse(obj) -> str:
            return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"

        async def gen():
            base = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": MODEL_ID}
            yield sse({**base, "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]})
            step = 24
            for i in range(0, len(answer), step):
                yield sse({**base, "choices": [{"index": 0, "delta": {"content": answer[i : i + step]}, "finish_reason": None}]})
            yield sse({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
            yield "data: [DONE]\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    resp = {
        "id": cid,
        "object": "chat.completion",
        "created": created,
        "model": MODEL_ID,
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}
        ],
        "usage": usage_obj,
    }
    return JSONResponse(resp)
