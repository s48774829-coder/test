"""웹 서버 — SSE 스트림, 인증, 승인 엔드포인트."""

import json

import pytest
from fastapi.testclient import TestClient

from jarvis.agent import Assistant
from tests.test_agent import FakeClient, FakeMessage, text_block, tool_block


@pytest.fixture
def client(settings, memory, monkeypatch):
    from jarvis import config, server

    monkeypatch.setattr(config, "get_settings", lambda: settings)
    monkeypatch.setattr(server, "get_settings", lambda: settings)

    assistant = Assistant(
        settings=settings,
        memory=memory,
        client=FakeClient([FakeMessage(stop_reason="end_turn", content=[text_block("답변입니다")])]),
    )
    app = server.create_app(assistant)
    c = TestClient(app, client=("127.0.0.1", 5000))
    c.assistant = assistant
    return c


def sse_events(response) -> list[dict]:
    out = []
    for chunk in response.text.split("\n\n"):
        line = next((l for l in chunk.split("\n") if l.startswith("data: ")), None)
        if line:
            out.append(json.loads(line[6:]))
    return out


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert "remember" in body["tools"]


def test_index_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "자비스" in r.text


def test_chat_streams_sse(client):
    r = client.post("/api/chat", json={"message": "안녕", "session_id": None})
    assert r.status_code == 200
    events = sse_events(r)
    kinds = [e["type"] for e in events]
    assert kinds == ["session", "text", "done"]
    assert events[1]["text"] == "답변입니다"


def test_chat_continues_session(client):
    first = sse_events(client.post("/api/chat", json={"message": "첫 질문"}))
    sid = first[0]["session_id"]

    client.assistant.client.responses = [
        FakeMessage(stop_reason="end_turn", content=[text_block("둘째 답")])
    ]
    second = sse_events(client.post("/api/chat", json={"message": "둘째", "session_id": sid}))
    assert second[0]["session_id"] == sid

    history = client.get(f"/api/session/{sid}").json()
    assert [m["text"] for m in history] == ["첫 질문", "답변입니다", "둘째", "둘째 답"]


def test_approval_flow_over_http(client, settings):
    (settings.workspace_dir / "임시.md").write_text("내용", encoding="utf-8")
    args = {"path": "임시.md"}
    client.assistant.client.responses = [
        FakeMessage(stop_reason="tool_use", content=[tool_block("delete_file", args)]),
        FakeMessage(stop_reason="end_turn", content=[text_block("삭제할까요?")]),
    ]
    events = sse_events(client.post("/api/chat", json={"message": "임시.md 삭제"}))
    sid = events[0]["session_id"]
    approval = next(e for e in events if e["type"] == "approval_required")
    assert (settings.workspace_dir / "임시.md").exists()  # 아직 실행 안 됨

    r = client.post("/api/approve", json={"session_id": sid, "signature": approval["signature"]})
    assert r.status_code == 200

    client.assistant.client.responses = [
        FakeMessage(stop_reason="tool_use", content=[tool_block("delete_file", args, "t2")]),
        FakeMessage(stop_reason="end_turn", content=[text_block("삭제했습니다")]),
    ]
    sse_events(client.post("/api/chat", json={"message": "승인합니다", "session_id": sid}))
    assert not (settings.workspace_dir / "임시.md").exists()


def test_approve_unknown_signature_rejected(client):
    r = client.post("/api/approve", json={"session_id": "x", "signature": "deadbeef"})
    assert r.status_code == 404


def test_memory_and_task_endpoints(client, memory):
    memory.remember("연구실", "302호", importance=5)
    memory.add_task("초록 제출", due_at="2026-09-15")
    assert any(f["subject"] == "연구실" for f in client.get("/api/memory").json())
    assert client.get("/api/tasks").json()[0]["title"] == "초록 제출"


def test_remote_access_blocked_without_token(settings, memory, monkeypatch):
    """ACCESS_TOKEN 이 없으면 로컬 외 접속은 막혀야 합니다."""
    from jarvis import server

    settings.access_token = ""
    monkeypatch.setattr(server, "get_settings", lambda: settings)
    assistant = Assistant(settings=settings, memory=memory, client=FakeClient([]))
    app = server.create_app(assistant)
    with TestClient(app, client=("203.0.113.9", 5000)) as c:
        assert c.get("/").status_code == 403


def test_token_auth(settings, memory, monkeypatch):
    from jarvis import server

    settings.access_token = "비밀토큰"
    monkeypatch.setattr(server, "get_settings", lambda: settings)
    assistant = Assistant(settings=settings, memory=memory, client=FakeClient([]))
    with TestClient(server.create_app(assistant), client=("127.0.0.1", 5000)) as c:
        assert c.get("/").status_code == 401
        r = c.get("/?token=비밀토큰")
        assert r.status_code == 200
        # 쿠키가 심어져 이후 요청은 토큰 없이 통과
        assert c.get("/api/tasks").status_code == 200
