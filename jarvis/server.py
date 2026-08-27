"""FastAPI 서버.

컴퓨터 브라우저와 핸드폰 브라우저가 같은 서버에 붙어 같은 기억을 공유합니다.
`/` 로 접속하면 모바일 우선 PWA 채팅 UI 가 뜹니다.

인증: ACCESS_TOKEN 을 설정하면 `?token=...` 로 한 번 접속했을 때 쿠키가 심어지고
이후 요청은 쿠키로 통과합니다. 토큰이 비어 있으면 127.0.0.1 접속만 허용합니다.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from jarvis.agent import Assistant
from jarvis.config import get_settings

WEB_DIR = Path(__file__).parent / "web"
COOKIE = "jarvis_token"
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}


class ChatIn(BaseModel):
    message: str
    session_id: str | None = None


class ApproveIn(BaseModel):
    session_id: str
    signature: str


def create_app(assistant: Assistant | None = None) -> FastAPI:
    settings = get_settings()
    agent = assistant or Assistant(settings=settings)
    app = FastAPI(title="Jarvis", docs_url=None, redoc_url=None)
    app.state.assistant = agent

    # ------------------------------------------------------------------ 인증

    def authorize(request: Request) -> None:
        token = settings.access_token
        if not token:
            # 토큰 미설정 = 로컬 전용 모드
            host = (request.client.host if request.client else "") or ""
            if host not in LOCAL_HOSTS:
                raise HTTPException(
                    403,
                    "외부 접속을 허용하려면 .env 에 ACCESS_TOKEN 을 설정하세요.",
                )
            return
        supplied = (
            request.query_params.get("token")
            or unquote(request.cookies.get(COOKIE, ""))
            or (request.headers.get("authorization", "").removeprefix("Bearer ").strip())
        )
        if supplied != token:
            raise HTTPException(401, "인증 실패")

    # ------------------------------------------------------------------ 화면

    @app.get("/")
    def index(request: Request) -> Response:
        authorize(request)
        resp = FileResponse(WEB_DIR / "index.html")
        supplied = request.query_params.get("token")
        if supplied and supplied == settings.access_token:
            resp.set_cookie(
                COOKIE,
                quote(supplied),  # 쿠키 헤더는 latin-1 만 담을 수 있습니다
                max_age=60 * 60 * 24 * 365,
                httponly=True,
                samesite="lax",
            )
        return resp

    @app.get("/manifest.json")
    def manifest() -> Response:
        return FileResponse(WEB_DIR / "manifest.json", media_type="application/manifest+json")

    @app.get("/sw.js")
    def service_worker() -> Response:
        return FileResponse(WEB_DIR / "sw.js", media_type="application/javascript")

    # -------------------------------------------------------------------- API

    @app.post("/api/chat")
    async def chat(body: ChatIn, request: Request) -> StreamingResponse:
        authorize(request)

        async def gen():
            queue: asyncio.Queue = asyncio.Queue()
            loop = asyncio.get_running_loop()

            def produce() -> None:
                try:
                    for ev in agent.run(body.message, body.session_id, channel="web"):
                        loop.call_soon_threadsafe(queue.put_nowait, ev)
                except Exception as exc:  # 스레드 예외가 조용히 사라지지 않도록
                    loop.call_soon_threadsafe(
                        queue.put_nowait, {"type": "error", "message": str(exc)}
                    )
                finally:
                    loop.call_soon_threadsafe(queue.put_nowait, None)

            # 에이전트는 동기 코드라 스레드에서 돌리고 큐로 이벤트를 넘깁니다.
            loop.run_in_executor(None, produce)
            while True:
                ev = await queue.get()
                if ev is None:
                    break
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/approve")
    def approve(body: ApproveIn, request: Request) -> Any:
        authorize(request)
        ok = agent.approve(body.session_id, body.signature)
        if not ok:
            raise HTTPException(404, "승인 대기 중인 작업이 아닙니다.")
        return {"ok": True}

    @app.get("/api/sessions")
    def sessions(request: Request) -> Any:
        authorize(request)
        return agent.memory.list_sessions()

    @app.get("/api/session/{session_id}")
    def session_detail(session_id: str, request: Request) -> Any:
        authorize(request)
        msgs = agent.memory.get_messages(session_id)
        out = []
        for m in msgs:
            texts = [
                b.get("text", "")
                for b in m["content"]
                if isinstance(b, dict) and b.get("type") == "text"
            ]
            body_text = "\n".join(t for t in texts if t.strip())
            if body_text:
                out.append({"role": m["role"], "text": body_text})
        return out

    @app.get("/api/memory")
    def memory_dump(request: Request) -> Any:
        authorize(request)
        return [
            {
                "id": f.id,
                "kind": f.kind,
                "subject": f.subject,
                "content": f.content,
                "importance": f.importance,
            }
            for f in agent.memory.all_facts()
        ]

    @app.get("/api/tasks")
    def tasks(request: Request, status: str = "open") -> Any:
        authorize(request)
        return [
            {"id": t.id, "title": t.title, "detail": t.detail, "due_at": t.due_at, "status": t.status}
            for t in agent.memory.list_tasks(status=status)
        ]

    @app.get("/api/notifications")
    def notifications(request: Request) -> Any:
        authorize(request)
        return agent.memory.list_notifications(unread_only=True)

    @app.post("/api/notifications/read")
    def read_notifications(request: Request) -> Any:
        authorize(request)
        agent.memory.mark_notifications_read()
        return {"ok": True}

    @app.get("/api/health")
    def health() -> Any:
        return JSONResponse(
            {
                "ok": True,
                "model": settings.model,
                "tools": agent.registry.names(),
                "google": bool(agent.google and agent.google.available),
            }
        )

    return app


app = None  # uvicorn 진입점에서 create_app() 을 호출합니다.
