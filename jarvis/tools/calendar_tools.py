"""구글 캘린더 툴 — 일정 조회/생성/수정/삭제 + 빈 시간 찾기."""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

from jarvis.tools.base import S, ToolContext, obj_schema, tool


def _svc(ctx: ToolContext) -> Any:
    if ctx.google is None:
        raise RuntimeError("Google 연동이 꺼져 있습니다.")
    return ctx.google.calendar()


def _tz(ctx: ToolContext) -> ZoneInfo:
    return ZoneInfo(ctx.settings.timezone)


def _iso(value: str, tz: ZoneInfo, end_of_day: bool = False) -> str:
    """'2026-09-15' 또는 '2026-09-15T14:00' 같은 입력을 RFC3339 로 정규화."""
    value = (value or "").strip()
    if not value:
        base = dt.datetime.now(tz)
        return base.isoformat()
    if len(value) == 10:
        d = dt.date.fromisoformat(value)
        t = dt.time(23, 59, 59) if end_of_day else dt.time(0, 0, 0)
        return dt.datetime.combine(d, t, tzinfo=tz).isoformat()
    d2 = dt.datetime.fromisoformat(value)
    if d2.tzinfo is None:
        d2 = d2.replace(tzinfo=tz)
    return d2.isoformat()


def _fmt_event(e: dict[str, Any]) -> str:
    start = e.get("start", {})
    end = e.get("end", {})
    s = start.get("dateTime") or start.get("date", "")
    t = end.get("dateTime") or end.get("date", "")
    loc = f" @ {e['location']}" if e.get("location") else ""
    attendees = e.get("attendees") or []
    who = f" / 참석 {len(attendees)}명" if attendees else ""
    return f"- [{e.get('id','')}] {s} ~ {t}  {e.get('summary','(제목 없음)')}{loc}{who}"


@tool(
    name="list_events",
    description=(
        "구글 캘린더에서 일정을 조회한다. 오늘 일정, 이번 주 일정, 특정 기간 일정 확인에 사용. "
        "time_min/time_max 를 비우면 지금부터 7일간을 본다."
    ),
    schema=obj_schema(
        {
            "time_min": S("string", "시작 (YYYY-MM-DD 또는 YYYY-MM-DDTHH:MM)"),
            "time_max": S("string", "끝 (YYYY-MM-DD 또는 YYYY-MM-DDTHH:MM)"),
            "query": S("string", "제목/내용 검색어"),
            "calendar_id": S("string", "캘린더 ID (기본 primary)"),
            "max_results": S("integer", "최대 개수 (기본 30)"),
        }
    ),
    group="calendar",
)
def list_events(
    ctx: ToolContext,
    time_min: str = "",
    time_max: str = "",
    query: str = "",
    calendar_id: str = "primary",
    max_results: int = 30,
) -> str:
    svc = _svc(ctx)
    tz = _tz(ctx)
    now = dt.datetime.now(tz)
    tmin = _iso(time_min, tz) if time_min else now.isoformat()
    tmax = _iso(time_max, tz, end_of_day=True) if time_max else (now + dt.timedelta(days=7)).isoformat()
    params: dict[str, Any] = {
        "calendarId": calendar_id,
        "timeMin": tmin,
        "timeMax": tmax,
        "singleEvents": True,
        "orderBy": "startTime",
        "maxResults": max(1, min(int(max_results), 100)),
        "timeZone": str(tz),
    }
    if query:
        params["q"] = query
    events = svc.events().list(**params).execute().get("items", [])
    if not events:
        return f"{tmin[:16]} ~ {tmax[:16]} 사이에 일정이 없습니다."
    return f"{tmin[:16]} ~ {tmax[:16]} 일정 {len(events)}건\n" + "\n".join(_fmt_event(e) for e in events)


@tool(
    name="create_event",
    description=(
        "구글 캘린더에 일정을 만든다. 종일 일정은 start/end 를 YYYY-MM-DD 로만 준다. "
        "참석자를 넣으면 초대 메일이 나가므로 승인이 필요하다."
    ),
    schema=obj_schema(
        {
            "summary": S("string", "일정 제목"),
            "start": S("string", "시작. YYYY-MM-DDTHH:MM 또는 YYYY-MM-DD(종일)"),
            "end": S("string", "종료. 비우면 시작+1시간"),
            "description": S("string", "설명"),
            "location": S("string", "장소"),
            "attendees": S("array", "참석자 이메일 목록", items={"type": "string"}),
            "reminders_minutes": S("array", "미리 알림(분)", items={"type": "integer"}),
            "calendar_id": S("string", "캘린더 ID (기본 primary)"),
        },
        ["summary", "start"],
    ),
    confirm=True,
    group="calendar",
)
def create_event(
    ctx: ToolContext,
    summary: str,
    start: str,
    end: str = "",
    description: str = "",
    location: str = "",
    attendees: list[str] | None = None,
    reminders_minutes: list[int] | None = None,
    calendar_id: str = "primary",
) -> str:
    svc = _svc(ctx)
    tz = _tz(ctx)
    all_day = len(start.strip()) == 10 and (not end or len(end.strip()) == 10)
    if all_day:
        s_date = dt.date.fromisoformat(start.strip())
        e_date = dt.date.fromisoformat(end.strip()) if end else s_date + dt.timedelta(days=1)
        body: dict[str, Any] = {
            "summary": summary,
            "start": {"date": s_date.isoformat()},
            "end": {"date": e_date.isoformat()},
        }
    else:
        s_iso = _iso(start, tz)
        if end:
            e_iso = _iso(end, tz)
        else:
            e_iso = (dt.datetime.fromisoformat(s_iso) + dt.timedelta(hours=1)).isoformat()
        body = {
            "summary": summary,
            "start": {"dateTime": s_iso, "timeZone": str(tz)},
            "end": {"dateTime": e_iso, "timeZone": str(tz)},
        }
    if description:
        body["description"] = description
    if location:
        body["location"] = location
    if attendees:
        body["attendees"] = [{"email": a} for a in attendees]
    if reminders_minutes:
        body["reminders"] = {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": m} for m in reminders_minutes],
        }
    ev = (
        svc.events()
        .insert(
            calendarId=calendar_id,
            body=body,
            sendUpdates="all" if attendees else "none",
        )
        .execute()
    )
    return f"일정 생성됨: {ev.get('summary')} ({ev.get('htmlLink','')})"


@tool(
    name="update_event",
    description="기존 일정을 수정한다. 바꿀 필드만 준다.",
    schema=obj_schema(
        {
            "event_id": S("string", "일정 ID"),
            "summary": S("string", "새 제목"),
            "start": S("string", "새 시작"),
            "end": S("string", "새 종료"),
            "description": S("string", "새 설명"),
            "location": S("string", "새 장소"),
            "calendar_id": S("string", "캘린더 ID (기본 primary)"),
        },
        ["event_id"],
    ),
    confirm=True,
    group="calendar",
)
def update_event(
    ctx: ToolContext,
    event_id: str,
    summary: str = "",
    start: str = "",
    end: str = "",
    description: str = "",
    location: str = "",
    calendar_id: str = "primary",
) -> str:
    svc = _svc(ctx)
    tz = _tz(ctx)
    patch: dict[str, Any] = {}
    if summary:
        patch["summary"] = summary
    if description:
        patch["description"] = description
    if location:
        patch["location"] = location
    if start:
        patch["start"] = (
            {"date": start} if len(start) == 10 else {"dateTime": _iso(start, tz), "timeZone": str(tz)}
        )
    if end:
        patch["end"] = (
            {"date": end} if len(end) == 10 else {"dateTime": _iso(end, tz), "timeZone": str(tz)}
        )
    if not patch:
        return "바꿀 내용이 없습니다."
    ev = svc.events().patch(calendarId=calendar_id, eventId=event_id, body=patch).execute()
    return f"일정 수정됨: {ev.get('summary')} ({ev.get('htmlLink','')})"


@tool(
    name="delete_event",
    description="일정을 삭제한다. 되돌릴 수 없으므로 승인이 필요하다.",
    schema=obj_schema(
        {"event_id": S("string", "일정 ID"), "calendar_id": S("string", "캘린더 ID (기본 primary)")},
        ["event_id"],
    ),
    confirm=True,
    group="calendar",
)
def delete_event(ctx: ToolContext, event_id: str, calendar_id: str = "primary") -> str:
    _svc(ctx).events().delete(calendarId=calendar_id, eventId=event_id).execute()
    return f"일정 삭제됨 ({event_id})"


@tool(
    name="find_free_slots",
    description=(
        "지정한 기간에서 비어 있는 시간대를 찾는다. 회의 시간을 잡거나 "
        "연구 집중 시간을 확보할 때 사용."
    ),
    schema=obj_schema(
        {
            "time_min": S("string", "탐색 시작 (YYYY-MM-DD 또는 ...THH:MM)"),
            "time_max": S("string", "탐색 끝"),
            "duration_minutes": S("integer", "필요한 길이(분). 기본 60"),
            "workday_start": S("integer", "하루 중 탐색 시작 시각(시). 기본 9"),
            "workday_end": S("integer", "하루 중 탐색 종료 시각(시). 기본 19"),
        },
        ["time_min", "time_max"],
    ),
    group="calendar",
)
def find_free_slots(
    ctx: ToolContext,
    time_min: str,
    time_max: str,
    duration_minutes: int = 60,
    workday_start: int = 9,
    workday_end: int = 19,
) -> str:
    svc = _svc(ctx)
    tz = _tz(ctx)
    tmin, tmax = _iso(time_min, tz), _iso(time_max, tz, end_of_day=True)
    busy = (
        svc.freebusy()
        .query(body={"timeMin": tmin, "timeMax": tmax, "items": [{"id": "primary"}], "timeZone": str(tz)})
        .execute()
    )
    periods = busy["calendars"]["primary"].get("busy", [])
    blocks = [
        (dt.datetime.fromisoformat(p["start"]).astimezone(tz), dt.datetime.fromisoformat(p["end"]).astimezone(tz))
        for p in periods
    ]
    need = dt.timedelta(minutes=max(15, duration_minutes))
    start_dt = dt.datetime.fromisoformat(tmin).astimezone(tz)
    end_dt = dt.datetime.fromisoformat(tmax).astimezone(tz)

    free: list[str] = []
    day = start_dt.date()
    while day <= end_dt.date() and len(free) < 40:
        win_s = dt.datetime.combine(day, dt.time(workday_start), tzinfo=tz)
        win_e = dt.datetime.combine(day, dt.time(workday_end), tzinfo=tz)
        cursor = max(win_s, start_dt)
        todays = sorted([b for b in blocks if b[0].date() <= day <= b[1].date()])
        for bs, be in todays:
            bs, be = max(bs, win_s), min(be, win_e)
            if be <= cursor:
                continue
            if bs - cursor >= need:
                free.append(f"- {cursor:%Y-%m-%d %H:%M} ~ {bs:%H:%M}")
            cursor = max(cursor, be)
        if win_e - cursor >= need:
            free.append(f"- {cursor:%Y-%m-%d %H:%M} ~ {min(win_e, end_dt):%H:%M}")
        day += dt.timedelta(days=1)

    if not free:
        return f"{duration_minutes}분 이상 비는 시간을 찾지 못했습니다."
    return f"{duration_minutes}분 이상 비는 시간대:\n" + "\n".join(free)
