"""에이전트 루프 — 가짜 Claude 클라이언트로 툴 라운드/승인 게이트/영속성을 검증."""

from types import SimpleNamespace

import pytest

from jarvis.agent import Assistant, signature


# --------------------------------------------------------------- 가짜 SDK

class Block(SimpleNamespace):
    def model_dump(self, exclude_none=True):
        return {k: v for k, v in vars(self).items() if not exclude_none or v is not None}


def text_block(t):
    return Block(type="text", text=t)


def tool_block(name, args, id_="tu_1"):
    return Block(type="tool_use", id=id_, name=name, input=args)


class FakeMessage(SimpleNamespace):
    pass


class FakeStream:
    def __init__(self, message):
        self._m = message

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self._m


class FakeClient:
    """미리 정해둔 응답을 순서대로 뱉는 클라이언트."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))
        self.messages = SimpleNamespace(count_tokens=self._count, create=self._create)

    def _stream(self, **kwargs):
        self.calls.append(kwargs)
        if not self.responses:
            raise AssertionError("예상보다 많이 호출됨")
        return FakeStream(self.responses.pop(0))

    def _count(self, **kwargs):
        return SimpleNamespace(input_tokens=10)

    def _create(self, **kwargs):
        return SimpleNamespace(content=[text_block("요약")])


@pytest.fixture
def make_assistant(settings, memory):
    def _make(responses):
        return Assistant(
            settings=settings, memory=memory, client=FakeClient(responses)
        )

    return _make


def run_all(assistant, message, session_id=None):
    """제너레이터를 끝까지 소비해야 툴 실행과 영속화가 실제로 일어납니다."""
    return list(assistant.run(message, session_id))


def session_of(events):
    return next(e for e in events if e["type"] == "session")["session_id"]


# ------------------------------------------------------------------ 테스트

def test_plain_answer_is_persisted(make_assistant, memory):
    a = make_assistant([FakeMessage(stop_reason="end_turn", content=[text_block("안녕하세요")])])
    events = list(a.run("안녕", channel="cli"))

    assert [e["type"] for e in events] == ["session", "text", "done"]
    sid = events[0]["session_id"]
    msgs = memory.get_messages(sid)
    assert msgs[0]["role"] == "user"
    assert msgs[-1]["content"][0]["text"] == "안녕하세요"


def test_history_is_replayed_on_next_turn(make_assistant):
    a = make_assistant(
        [
            FakeMessage(stop_reason="end_turn", content=[text_block("첫 답")]),
            FakeMessage(stop_reason="end_turn", content=[text_block("둘째 답")]),
        ]
    )
    sid = session_of(run_all(a, "첫 질문"))
    run_all(a, "둘째 질문", sid)

    # 두 번째 호출의 messages 에 첫 대화가 그대로 들어 있어야 합니다.
    sent = a.client.calls[1]["messages"]
    flat = str(sent)
    assert "첫 질문" in flat and "첫 답" in flat and "둘째 질문" in flat


def test_tool_round_trip(make_assistant, memory):
    a = make_assistant(
        [
            FakeMessage(
                stop_reason="tool_use",
                content=[tool_block("remember", {"subject": "생일", "content": "3월 2일"})],
            ),
            FakeMessage(stop_reason="end_turn", content=[text_block("기억했습니다")]),
        ]
    )
    types = [e["type"] for e in a.run("내 생일 3월 2일이야")]
    assert types == ["session", "tool_start", "tool_result", "text", "done"]
    assert any(f.subject == "생일" for f in memory.all_facts())


def test_dangerous_tool_requires_approval(make_assistant):
    args = {"path": "중요.md"}
    a = make_assistant(
        [
            FakeMessage(stop_reason="tool_use", content=[tool_block("delete_file", args)]),
            FakeMessage(stop_reason="end_turn", content=[text_block("삭제할까요?")]),
        ]
    )
    events = list(a.run("중요.md 지워줘"))
    approval = next(e for e in events if e["type"] == "approval_required")
    assert approval["signature"] == signature("delete_file", args)
    # 실제로는 실행되지 않아야 합니다.
    assert not (a.settings.workspace_dir / "중요.md").exists()
    assert signature("delete_file", args) in a.pending_actions()


def test_approved_action_executes(make_assistant, settings):
    target = settings.workspace_dir / "지울것.md"
    target.write_text("내용", encoding="utf-8")
    args = {"path": "지울것.md"}

    a = make_assistant(
        [
            FakeMessage(stop_reason="tool_use", content=[tool_block("delete_file", args)]),
            FakeMessage(stop_reason="end_turn", content=[text_block("삭제할까요?")]),
        ]
    )
    events = list(a.run("지울것.md 삭제"))
    sid = events[0]["session_id"]
    sig = signature("delete_file", args)
    assert a.approve(sid, sig) is True

    a.client.responses = [
        FakeMessage(stop_reason="tool_use", content=[tool_block("delete_file", args, "tu_2")]),
        FakeMessage(stop_reason="end_turn", content=[text_block("삭제했습니다")]),
    ]
    result = next(e for e in run_all(a, "승인합니다", sid) if e["type"] == "tool_result")
    assert result["ok"] is True
    assert not target.exists()


def test_approval_is_single_use(make_assistant, settings):
    args = {"command": "echo hi"}
    a = make_assistant([FakeMessage(stop_reason="tool_use", content=[tool_block("run_command", args)]),
                        FakeMessage(stop_reason="end_turn", content=[text_block("확인 부탁")])])
    sid = session_of(run_all(a, "echo 실행"))
    a.approve(sid, signature("run_command", args))

    a.client.responses = [
        FakeMessage(stop_reason="tool_use", content=[tool_block("run_command", args, "t2")]),
        FakeMessage(stop_reason="end_turn", content=[text_block("됐습니다")]),
    ]
    run_all(a, "진행", sid)

    # 두 번째 실행은 승인이 소모되었으므로 다시 대기해야 합니다.
    a.client.responses = [
        FakeMessage(stop_reason="tool_use", content=[tool_block("run_command", args, "t3")]),
        FakeMessage(stop_reason="end_turn", content=[text_block("다시 확인")]),
    ]
    types = [e["type"] for e in run_all(a, "한 번 더", sid)]
    assert "approval_required" in types


def test_tool_failure_is_reported_not_fatal(make_assistant):
    a = make_assistant(
        [
            FakeMessage(
                stop_reason="tool_use",
                content=[tool_block("read_file", {"path": "../탈출.txt"})],
            ),
            FakeMessage(stop_reason="end_turn", content=[text_block("접근할 수 없습니다")])
        ]
    )
    events = list(a.run("상위 폴더 읽어줘"))
    res = next(e for e in events if e["type"] == "tool_result")
    assert res["ok"] is False and "실패" in res["summary"]
    assert events[-1]["type"] == "done"


def test_refusal_is_surfaced(make_assistant):
    a = make_assistant(
        [
            FakeMessage(
                stop_reason="refusal",
                content=[],
                stop_details=SimpleNamespace(type="refusal", explanation="정책 위반"),
            )
        ]
    )
    events = list(a.run("문제 있는 요청"))
    assert events[-1]["type"] == "error" and "정책 위반" in events[-1]["message"]


def test_memory_is_injected_into_system_prompt(make_assistant, memory):
    memory.remember("보고 규칙", "결과는 항상 표로 정리", kind="rule", importance=5)
    memory.add_task("실험 로그 정리")
    a = make_assistant([FakeMessage(stop_reason="end_turn", content=[text_block("네")])])
    list(a.run("오늘 뭐 하지"))

    system = str(a.client.calls[0]["system"])
    assert "결과는 항상 표로 정리" in system
    assert "실험 로그 정리" in system


def test_system_prompt_has_cache_breakpoint(make_assistant):
    a = make_assistant([FakeMessage(stop_reason="end_turn", content=[text_block("네")])])
    list(a.run("안녕"))
    system = a.client.calls[0]["system"]
    assert system[0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in system[1]


def test_pause_turn_resumes(make_assistant):
    a = make_assistant(
        [
            FakeMessage(stop_reason="pause_turn", content=[text_block("검색 중…")]),
            FakeMessage(stop_reason="end_turn", content=[text_block("찾았습니다")]),
        ]
    )
    events = list(a.run("최신 논문 찾아줘"))
    assert events[-1]["type"] == "done"
    assert len(a.client.calls) == 2


def test_empty_text_blocks_are_dropped(make_assistant, memory):
    a = make_assistant(
        [FakeMessage(stop_reason="end_turn", content=[text_block("   "), text_block("본문")])]
    )
    sid = session_of(run_all(a, "질문"))
    stored = memory.get_messages(sid)[-1]["content"]
    assert [b["text"] for b in stored] == ["본문"]
