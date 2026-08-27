"""기억 저장소 — '다음에 기억 못함' 문제를 해결하는 핵심이므로 꼼꼼히 검증."""


def test_remember_and_recall_korean(memory):
    memory.remember("연구 주제", "강화학습 기반 로봇 조작을 연구 중", kind="project", importance=5)
    memory.remember("커피 취향", "아이스 아메리카노만 마심", importance=2)

    hits = memory.recall("강화학습")
    assert any("로봇 조작" in f.content for f in hits)

    hits = memory.recall("커피")
    assert any("아메리카노" in f.content for f in hits)


def test_remember_overwrites_same_subject(memory):
    memory.remember("사무실", "3층 301호")
    memory.remember("사무실", "5층 502호로 이전")
    facts = [f for f in memory.all_facts() if f.subject == "사무실"]
    assert len(facts) == 1
    assert "502호" in facts[0].content


def test_pinned_facts_only_high_importance(memory):
    memory.remember("중요 규칙", "보고서는 항상 표로", kind="rule", importance=5)
    memory.remember("잡담", "어제 비 왔음", importance=1)
    pinned = memory.pinned_facts(min_importance=4)
    subjects = {f.subject for f in pinned}
    assert "중요 규칙" in subjects
    assert "잡담" not in subjects


def test_forget(memory):
    memory.remember("임시", "지울 것")
    assert memory.forget("임시") is True
    assert memory.forget("임시") is False


def test_session_history_survives(memory):
    sid = memory.create_session(title="테스트")
    memory.add_message(sid, "user", [{"type": "text", "text": "안녕"}])
    memory.add_message(sid, "assistant", [{"type": "text", "text": "네"}])
    msgs = memory.get_messages(sid)
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["content"][0]["text"] == "안녕"


def test_ensure_session_reuses_existing(memory):
    sid = memory.create_session()
    assert memory.ensure_session(sid) == sid
    assert memory.ensure_session("존재하지않음") != "존재하지않음"


def test_tasks_lifecycle(memory):
    t = memory.add_task("논문 초록 제출", "ICRA", "2026-09-15")
    assert [x.id for x in memory.list_tasks("open")] == [t.id]
    assert memory.update_task(t.id, status="done") is True
    assert memory.list_tasks("open") == []
    assert len(memory.list_tasks("done")) == 1


def test_replace_messages_for_compaction(memory):
    sid = memory.create_session()
    for i in range(5):
        memory.add_message(sid, "user", [{"type": "text", "text": f"m{i}"}])
    keep = [{"role": "user", "content": [{"type": "text", "text": "최근"}]}]
    memory.replace_messages(sid, keep)
    msgs = memory.get_messages(sid)
    assert len(msgs) == 1 and msgs[0]["content"][0]["text"] == "최근"


def test_notifications(memory):
    memory.notify("아침 브리핑", "일정 3건")
    assert len(memory.list_notifications()) == 1
    memory.mark_notifications_read()
    assert memory.list_notifications() == []
