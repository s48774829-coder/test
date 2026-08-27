"""할 일 관리 툴."""

from __future__ import annotations

from jarvis.tools.base import S, ToolContext, obj_schema, tool


@tool(
    name="add_task",
    description=(
        "할 일을 추가한다. 사용자가 부탁한 후속 조치, 메일에서 발견한 마감, "
        "본인이 다음에 처리하겠다고 약속한 일을 여기에 남긴다. "
        "열린 할 일은 매 대화마다 자동으로 주입되므로 잊어버리지 않는다."
    ),
    schema=obj_schema(
        {
            "title": S("string", "한 줄 요약"),
            "detail": S("string", "필요한 배경/맥락"),
            "due_at": S("string", "기한. ISO8601 (예: 2026-09-15 또는 2026-09-15T18:00)"),
        },
        ["title"],
    ),
    group="tasks",
)
def add_task(ctx: ToolContext, title: str, detail: str = "", due_at: str = "") -> str:
    t = ctx.memory.add_task(title, detail, due_at, source="agent")
    return f"할 일 추가됨 (id={t.id}): {t.title}"


@tool(
    name="list_tasks",
    description="할 일 목록을 조회한다.",
    schema=obj_schema({"status": S("string", "open|done|dropped|all", enum=["open", "done", "dropped", "all"])}),
    group="tasks",
)
def list_tasks(ctx: ToolContext, status: str = "open") -> str:
    tasks = ctx.memory.list_tasks(status=status)
    if not tasks:
        return "해당하는 할 일이 없습니다."
    return "\n".join(t.render() for t in tasks)


@tool(
    name="update_task",
    description="할 일의 상태나 내용을 바꾼다. 완료 처리는 status='done'.",
    schema=obj_schema(
        {
            "task_id": S("string", "할 일 id"),
            "status": S("string", "open|done|dropped", enum=["open", "done", "dropped"]),
            "title": S("string", "새 제목"),
            "detail": S("string", "새 상세"),
            "due_at": S("string", "새 기한"),
        },
        ["task_id"],
    ),
    group="tasks",
)
def update_task(
    ctx: ToolContext,
    task_id: str,
    status: str | None = None,
    title: str | None = None,
    detail: str | None = None,
    due_at: str | None = None,
) -> str:
    ok = ctx.memory.update_task(task_id, status=status, title=title, detail=detail, due_at=due_at)
    return "갱신됨." if ok else "해당 할 일을 찾을 수 없습니다."
