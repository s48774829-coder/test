"""Gmail 툴 — 검색/읽기/초안/발송/라벨.

발송(send_email)만 승인이 필요합니다. 초안 작성은 언제든 자유롭게 할 수 있어서
"비서가 알아서 초안까지 써 두고 사용자는 보내기만 누르는" 흐름이 기본입니다.
"""

from __future__ import annotations

import base64
from email.message import EmailMessage
from typing import Any

from jarvis.tools.base import S, ToolContext, obj_schema, tool


def _svc(ctx: ToolContext) -> Any:
    if ctx.google is None:
        raise RuntimeError("Google 연동이 꺼져 있습니다.")
    return ctx.google.gmail()


def _header(payload: dict[str, Any], name: str) -> str:
    for h in payload.get("headers", []):
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


def _body_text(payload: dict[str, Any]) -> str:
    """MIME 트리를 훑어 text/plain 을 우선 추출하고, 없으면 html 을 대충 벗겨냅니다."""
    stack, html = [payload], ""
    while stack:
        part = stack.pop()
        mime = part.get("mimeType", "")
        data = part.get("body", {}).get("data")
        if data:
            try:
                text = base64.urlsafe_b64decode(data).decode("utf-8", errors="replace")
            except Exception:
                text = ""
            if mime == "text/plain":
                return text
            if mime == "text/html" and not html:
                html = text
        stack.extend(part.get("parts", []) or [])
    if html:
        import re

        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        return re.sub(r"\s+", " ", text).strip()
    return ""


@tool(
    name="search_email",
    description=(
        "Gmail 을 검색해 메일 목록을 가져온다. Gmail 검색 문법을 그대로 쓴다. "
        "예: 'is:unread newer_than:2d', 'from:교수님주소 has:attachment', "
        "'subject:심사 after:2026/08/01'"
    ),
    schema=obj_schema(
        {
            "query": S("string", "Gmail 검색 쿼리"),
            "max_results": S("integer", "최대 개수 (기본 15, 최대 50)"),
        },
        ["query"],
    ),
    group="gmail",
)
def search_email(ctx: ToolContext, query: str, max_results: int = 15) -> str:
    svc = _svc(ctx)
    n = max(1, min(int(max_results), 50))
    res = svc.users().messages().list(userId="me", q=query, maxResults=n).execute()
    ids = [m["id"] for m in res.get("messages", [])]
    if not ids:
        return f"검색 결과 없음: {query}"
    lines = []
    for mid in ids:
        m = (
            svc.users()
            .messages()
            .get(userId="me", id=mid, format="metadata",
                 metadataHeaders=["From", "Subject", "Date"])
            .execute()
        )
        p = m.get("payload", {})
        unread = "●" if "UNREAD" in m.get("labelIds", []) else " "
        lines.append(
            f"{unread} [{mid}] {_header(p,'Date')[:31]} | {_header(p,'From')[:45]}\n"
            f"    제목: {_header(p,'Subject')}\n"
            f"    요약: {m.get('snippet','')[:180]}"
        )
    return f"총 {len(lines)}건\n\n" + "\n".join(lines)


@tool(
    name="read_email",
    description="메일 ID 로 본문 전체를 읽는다. search_email 결과의 [id] 를 넣는다.",
    schema=obj_schema(
        {
            "message_id": S("string", "메일 ID"),
            "max_chars": S("integer", "본문 최대 문자 수 (기본 20000)"),
        },
        ["message_id"],
    ),
    group="gmail",
)
def read_email(ctx: ToolContext, message_id: str, max_chars: int = 20000) -> str:
    svc = _svc(ctx)
    m = svc.users().messages().get(userId="me", id=message_id, format="full").execute()
    p = m.get("payload", {})
    body = _body_text(p)
    if len(body) > max_chars:
        body = body[:max_chars] + f"\n\n... (총 {len(body)}자 중 일부)"
    attachments = [
        part.get("filename")
        for part in (p.get("parts") or [])
        if part.get("filename")
    ]
    head = (
        f"From: {_header(p,'From')}\nTo: {_header(p,'To')}\nCc: {_header(p,'Cc')}\n"
        f"Date: {_header(p,'Date')}\nSubject: {_header(p,'Subject')}\n"
        f"ThreadId: {m.get('threadId','')}\n"
    )
    if attachments:
        head += f"첨부: {', '.join(a for a in attachments if a)}\n"
    return head + "\n" + body


@tool(
    name="draft_email",
    description=(
        "메일 초안을 Gmail 임시보관함에 만든다. 발송은 하지 않는다. "
        "사용자가 검토 후 직접 보내거나, send_email 로 보낼 수 있다. "
        "reply_to_message_id 를 주면 해당 메일의 스레드에 답장 초안으로 붙는다."
    ),
    schema=obj_schema(
        {
            "to": S("string", "받는 사람. 쉼표로 여러 명"),
            "subject": S("string", "제목"),
            "body": S("string", "본문 (평문)"),
            "cc": S("string", "참조"),
            "reply_to_message_id": S("string", "답장할 원본 메일 ID"),
        },
        ["to", "subject", "body"],
    ),
    group="gmail",
)
def draft_email(
    ctx: ToolContext,
    to: str,
    subject: str,
    body: str,
    cc: str = "",
    reply_to_message_id: str = "",
) -> str:
    svc = _svc(ctx)
    raw, thread_id = _build_message(svc, to, subject, body, cc, reply_to_message_id)
    payload: dict[str, Any] = {"message": {"raw": raw}}
    if thread_id:
        payload["message"]["threadId"] = thread_id
    d = svc.users().drafts().create(userId="me", body=payload).execute()
    return f"초안 저장됨 (draftId={d['id']}). Gmail 임시보관함에서 확인/수정 후 보내세요."


@tool(
    name="send_email",
    description=(
        "메일을 실제로 발송한다. 되돌릴 수 없으므로 사용자 승인이 필요하다. "
        "확신이 없으면 draft_email 을 먼저 쓴다."
    ),
    schema=obj_schema(
        {
            "to": S("string", "받는 사람. 쉼표로 여러 명"),
            "subject": S("string", "제목"),
            "body": S("string", "본문 (평문)"),
            "cc": S("string", "참조"),
            "reply_to_message_id": S("string", "답장할 원본 메일 ID"),
        },
        ["to", "subject", "body"],
    ),
    confirm=True,
    group="gmail",
)
def send_email(
    ctx: ToolContext,
    to: str,
    subject: str,
    body: str,
    cc: str = "",
    reply_to_message_id: str = "",
) -> str:
    svc = _svc(ctx)
    raw, thread_id = _build_message(svc, to, subject, body, cc, reply_to_message_id)
    payload: dict[str, Any] = {"raw": raw}
    if thread_id:
        payload["threadId"] = thread_id
    sent = svc.users().messages().send(userId="me", body=payload).execute()
    return f"발송 완료 (id={sent['id']}) → {to} / 제목: {subject}"


@tool(
    name="modify_email_labels",
    description=(
        "메일에 라벨을 붙이거나 뗀다. 읽음 처리는 remove=['UNREAD'], "
        "보관은 remove=['INBOX'], 별표는 add=['STARRED']."
    ),
    schema=obj_schema(
        {
            "message_id": S("string", "메일 ID"),
            "add": S("array", "추가할 라벨", items={"type": "string"}),
            "remove": S("array", "제거할 라벨", items={"type": "string"}),
        },
        ["message_id"],
    ),
    group="gmail",
)
def modify_email_labels(
    ctx: ToolContext, message_id: str, add: list[str] | None = None, remove: list[str] | None = None
) -> str:
    svc = _svc(ctx)
    svc.users().messages().modify(
        userId="me",
        id=message_id,
        body={"addLabelIds": add or [], "removeLabelIds": remove or []},
    ).execute()
    return f"라벨 갱신됨 (+{add or []} / -{remove or []})"


def _build_message(
    svc: Any, to: str, subject: str, body: str, cc: str, reply_to_message_id: str
) -> tuple[str, str]:
    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject
    if cc:
        msg["Cc"] = cc
    thread_id = ""
    if reply_to_message_id:
        orig = (
            svc.users()
            .messages()
            .get(userId="me", id=reply_to_message_id, format="metadata",
                 metadataHeaders=["Message-ID", "References", "Subject"])
            .execute()
        )
        thread_id = orig.get("threadId", "")
        mid = _header(orig.get("payload", {}), "Message-ID")
        refs = _header(orig.get("payload", {}), "References")
        if mid:
            msg["In-Reply-To"] = mid
            msg["References"] = (refs + " " + mid).strip()
    msg.set_content(body)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    return raw, thread_id
