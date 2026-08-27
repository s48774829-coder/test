"""툴 레이어 — 특히 파일 샌드박스가 새지 않는지."""

import pytest

from jarvis.tools import build_registry
from jarvis.tools.base import ToolContext
from jarvis.tools.files import list_files, read_file, search_files, write_file


@pytest.fixture
def ctx(settings, memory):
    return ToolContext(settings=settings, memory=memory, session_id="s1")


def test_registry_has_expected_tools_and_stable_order(settings):
    reg = build_registry(google_enabled=True)
    names = reg.names()
    for expected in ("remember", "recall", "add_task", "read_file", "search_email", "list_events"):
        assert expected in names
    # 프롬프트 캐시가 깨지지 않으려면 스펙 순서가 항상 같아야 합니다.
    assert [s["name"] for s in reg.specs()] == sorted(names)


def test_google_tools_absent_when_disabled():
    reg = build_registry(google_enabled=False)
    assert "search_email" not in reg.names()
    assert "remember" in reg.names()


def test_write_then_read(ctx):
    write_file(ctx, "notes/idea.md", "# 아이디어\n강화학습 실험 계획")
    assert "강화학습" in read_file(ctx, "notes/idea.md")
    assert "notes" in list_files(ctx, ".")


def test_append_mode(ctx):
    write_file(ctx, "log.txt", "첫 줄\n")
    write_file(ctx, "log.txt", "둘째 줄\n", append=True)
    assert read_file(ctx, "log.txt") == "첫 줄\n둘째 줄\n"


def test_search_files(ctx):
    write_file(ctx, "a.md", "마감은 9월 15일")
    write_file(ctx, "b.md", "관계 없는 내용")
    out = search_files(ctx, "마감")
    assert "a.md" in out and "b.md" not in out


@pytest.mark.parametrize("bad", ["../secret.txt", "../../etc/passwd", "sub/../../out.txt"])
def test_path_traversal_blocked(ctx, bad):
    with pytest.raises(ValueError):
        write_file(ctx, bad, "탈출 시도")


def test_absolute_path_outside_workspace_blocked(ctx):
    with pytest.raises(ValueError):
        read_file(ctx, "/etc/passwd")


def test_dangerous_tools_are_marked_confirm():
    reg = build_registry(google_enabled=True)
    for name in ("delete_file", "run_command", "send_email", "create_event", "delete_event"):
        assert reg.get(name).confirm is True, f"{name} 은 승인이 필요해야 합니다"
    for name in ("read_file", "search_email", "list_events", "draft_email"):
        assert reg.get(name).confirm is False, f"{name} 은 승인 없이 실행되어야 합니다"


def test_memory_tools_write_through_to_store(ctx, memory):
    from jarvis.tools.memory_tools import recall, remember

    remember(ctx, "지도교수", "김철수 교수님, kim@univ.ac.kr", kind="person", importance=5)
    assert "김철수" in recall(ctx, "지도교수")
    assert any(f.subject == "지도교수" for f in memory.pinned_facts())
