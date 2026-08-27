"""기억 툴 — 비서가 스스로 장기 기억을 읽고 씁니다."""

from __future__ import annotations

from typing import Any

from jarvis.tools.base import S, ToolContext, obj_schema, tool


@tool(
    name="remember",
    description=(
        "사용자에 대해 앞으로도 계속 알고 있어야 할 사실을 장기 기억에 저장한다. "
        "선호, 진행 중인 프로젝트, 인간관계, 반복 루틴, 업무 규칙 등. "
        "같은 subject 로 다시 저장하면 덮어쓴다. "
        "일회성 잡담은 저장하지 말고, 다음 대화에서도 알아야 할 것만 저장한다."
    ),
    schema=obj_schema(
        {
            "subject": S("string", "짧은 제목 겸 고유 키. 예: '연구 주제', '지도교수 이메일'"),
            "content": S("string", "기억할 내용을 한두 문장으로"),
            "kind": S(
                "string",
                "분류",
                enum=["fact", "preference", "project", "person", "routine", "rule"],
            ),
            "importance": S("integer", "1~5. 4 이상은 매 대화마다 항상 주입된다", minimum=1, maximum=5),
        },
        ["subject", "content"],
    ),
    group="memory",
)
def remember(
    ctx: ToolContext, subject: str, content: str, kind: str = "fact", importance: int = 3
) -> str:
    f = ctx.memory.remember(subject, content, kind=kind, importance=importance, source="agent")
    return f"기억함: [{f.kind}/중요도{f.importance}] {f.subject}"


@tool(
    name="recall",
    description=(
        "장기 기억에서 관련된 사실을 검색한다. 시스템 프롬프트에 이미 주입된 것 외에 "
        "더 알아야 할 게 있을 때 사용한다."
    ),
    schema=obj_schema(
        {
            "query": S("string", "검색어"),
            "limit": S("integer", "최대 개수 (기본 10)"),
        },
        ["query"],
    ),
    group="memory",
)
def recall(ctx: ToolContext, query: str, limit: int = 10) -> str:
    facts = ctx.memory.recall(query, limit=limit)
    if not facts:
        return f"'{query}' 관련 기억 없음."
    return "\n".join(f.render() for f in facts)


@tool(
    name="forget",
    description="장기 기억에서 항목을 삭제한다. subject 또는 id 로 지정.",
    schema=obj_schema({"subject_or_id": S("string", "삭제할 항목의 subject 또는 id")}, ["subject_or_id"]),
    group="memory",
)
def forget(ctx: ToolContext, subject_or_id: str) -> str:
    return "삭제함." if ctx.memory.forget(subject_or_id) else "해당 항목 없음."


@tool(
    name="list_memory",
    description="저장된 장기 기억 전체를 훑어본다. 정리·점검할 때 사용.",
    schema=obj_schema({"limit": S("integer", "최대 개수 (기본 100)")}),
    group="memory",
)
def list_memory(ctx: ToolContext, limit: int = 100) -> str:
    facts = ctx.memory.all_facts(limit=limit)
    if not facts:
        return "저장된 기억이 없습니다."
    return "\n".join(f"{f.render()}  (id={f.id}, 중요도={f.importance})" for f in facts)
