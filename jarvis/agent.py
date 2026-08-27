"""에이전트 루프.

Claude 를 호출하고, 툴을 실행하고, 결과를 다시 넣고, 끝날 때까지 반복합니다.
SDK 의 tool_runner 대신 수동 루프를 쓰는 이유:
  - 매 턴마다 기억을 주입하고 대화를 DB 에 영속화해야 하고
  - 위험한 툴에 사용자 승인 게이트를 걸어야 하고
  - 웹/CLI 양쪽에 같은 이벤트 스트림을 흘려야 하기 때문입니다.

호출부는 `for event in assistant.run(...)` 로 이벤트를 받아 씁니다.
"""

from __future__ import annotations

import hashlib
import json
import traceback
from typing import Any, Iterator

import anthropic

from jarvis.config import Settings, get_settings
from jarvis.google_auth import GoogleClient
from jarvis.memory import MemoryStore
from jarvis.prompts import build_system
from jarvis.tools import WEB_SEARCH_TOOL, ToolContext, build_registry

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TURNS = 24          # 한 요청에서 허용할 최대 툴 라운드
MAX_PAUSE_RESTARTS = 5  # 서버측 툴(web_search) 이 pause_turn 으로 끊길 때 재개 횟수

AWAITING_MSG = (
    "[승인 대기] 아직 실행되지 않았습니다.\n"
    "승인 코드: {sig}\n"
    "사용자에게 무엇을 할 것인지(대상/내용/영향)를 구체적으로 요약해 보여주고 승인 여부를 "
    "물어보세요. 사용자가 승인하면 시스템이 알려주며, 그때 같은 툴을 같은 인자로 다시 "
    "호출하면 실제로 실행됩니다."
)


def signature(name: str, args: dict[str, Any]) -> str:
    """승인 대상을 식별하는 해시. 같은 툴 + 같은 인자면 같은 서명."""
    blob = name + " " + json.dumps(args, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


class Assistant:
    def __init__(
        self,
        settings: Settings | None = None,
        memory: MemoryStore | None = None,
        client: anthropic.Anthropic | None = None,
    ):
        self.settings = settings or get_settings()
        self.memory = memory or MemoryStore(self.settings.db_path)
        self.client = client or anthropic.Anthropic()
        self.google: GoogleClient | None = None
        if self.settings.google_enabled:
            self.google = GoogleClient(
                self.settings.google_client_secret_file, self.settings.google_token_file
            )
        self.registry = build_registry(google_enabled=self.settings.google_enabled)
        # 세션별로 승인된 액션 서명 집합. 프로세스가 죽으면 같이 사라집니다(의도된 동작).
        self._approved: dict[str, set[str]] = {}
        self._use_fallback = self.settings.enable_server_fallback
        self._pending: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------- 승인 관리

    def approve(self, session_id: str, sig: str) -> bool:
        if sig not in self._pending:
            return False
        self._approved.setdefault(session_id, set()).add(sig)
        return True

    def pending_actions(self) -> dict[str, dict[str, Any]]:
        return dict(self._pending)

    def _is_approved(self, session_id: str, sig: str) -> bool:
        return sig in self._approved.get(session_id, set())

    # ------------------------------------------------------------ 툴 실행

    def _tool_specs(self) -> list[dict[str, Any]]:
        return [*self.registry.specs(), WEB_SEARCH_TOOL]

    def _context(self, session_id: str) -> ToolContext:
        return ToolContext(
            settings=self.settings, memory=self.memory, session_id=session_id, google=self.google
        )

    def _execute(self, session_id: str, name: str, args: dict[str, Any]) -> tuple[str, bool, str]:
        """(결과문자열, 성공여부, 상태) 를 돌려줍니다. 상태는 ok|error|awaiting."""
        tool = self.registry.get(name)
        if tool is None:
            return f"알 수 없는 툴: {name}", False, "error"

        sig = signature(name, args)
        if tool.confirm and not self._is_approved(session_id, sig):
            self._pending[sig] = {"tool": name, "args": args, "session_id": session_id}
            return AWAITING_MSG.format(sig=sig), True, "awaiting"

        try:
            result = tool.run(self._context(session_id), args)
            text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
            self.memory.log_tool(name, args, True, text[:500], session_id)
            self._approved.get(session_id, set()).discard(sig)  # 승인은 1회용
            self._pending.pop(sig, None)
            return text, True, "ok"
        except Exception as exc:  # 툴 실패는 대화를 끊지 않고 모델에게 알려줍니다.
            msg = f"{type(exc).__name__}: {exc}"
            self.memory.log_tool(name, args, False, msg[:500], session_id)
            return f"툴 실행 실패 - {msg}", False, "error"

    # --------------------------------------------------------------- API 호출

    def _stream_kwargs(self, system: list[dict], messages: list[dict]) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self.settings.model,
            "max_tokens": self.settings.max_tokens,
            "system": system,
            "messages": messages,
            "tools": self._tool_specs(),
            "thinking": {"type": "adaptive", "display": "summarized"},
            "output_config": {"effort": self.settings.effort},
        }
        if self._use_fallback:
            # 안전 분류기가 거절하면 서버가 알아서 다른 모델로 재시도합니다.
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        return kwargs

    def _call(self, system: list[dict], messages: list[dict]) -> Any:
        """스트리밍으로 한 턴 호출하고 최종 메시지를 돌려줍니다."""
        kwargs = self._stream_kwargs(system, messages)
        try:
            with self.client.beta.messages.stream(**kwargs) as stream:
                return stream.get_final_message()
        except anthropic.BadRequestError as exc:
            # 이 계정/리전에서 폴백 베타를 못 쓰는 경우 한 번만 끄고 재시도합니다.
            if self._use_fallback and "beta" in str(exc).lower():
                self._use_fallback = False
                with self.client.beta.messages.stream(
                    **self._stream_kwargs(system, messages)
                ) as stream:
                    return stream.get_final_message()
            raise

    # ------------------------------------------------------------------ 실행

    def run(
        self, user_message: str, session_id: str | None = None, channel: str = "web"
    ) -> Iterator[dict[str, Any]]:
        """사용자 메시지 한 건을 처리하며 이벤트를 흘려보냅니다."""
        sid = self.memory.ensure_session(session_id, channel=channel)
        yield {"type": "session", "session_id": sid}

        history = self.memory.get_messages(sid)
        summary = self.memory.get_summary(sid)
        messages: list[dict[str, Any]] = list(history)
        if summary and not history:
            messages.append(
                {
                    "role": "user",
                    "content": [{"type": "text", "text": f"[이전 대화 요약]\n{summary}"}],
                }
            )
            messages.append(
                {"role": "assistant", "content": [{"type": "text", "text": "네, 이어서 진행하겠습니다."}]}
            )

        user_block = [{"type": "text", "text": user_message}]
        messages.append({"role": "user", "content": user_block})
        self.memory.add_message(sid, "user", user_block)
        if not summary and not history:
            self.memory.set_title(sid, user_message.strip()[:60])

        system = build_system(self.settings, self.memory, user_message, channel)

        final_text = ""
        pauses = 0
        try:
            for _turn in range(MAX_TURNS):
                response = self._call(system, messages)

                if response.stop_reason == "refusal":
                    detail = getattr(response, "stop_details", None)
                    reason = getattr(detail, "explanation", "") or "안전상의 이유"
                    yield {"type": "error", "message": f"요청이 거절되었습니다 ({reason})."}
                    return

                assistant_content = _serialize(response.content)
                messages.append({"role": "assistant", "content": assistant_content})
                self.memory.add_message(sid, "assistant", assistant_content)

                for block in response.content:
                    if block.type == "thinking" and getattr(block, "thinking", ""):
                        yield {"type": "thinking", "text": block.thinking}
                    elif block.type == "text" and block.text.strip():
                        final_text = block.text
                        yield {"type": "text", "text": block.text}

                if response.stop_reason == "pause_turn":
                    pauses += 1
                    if pauses > MAX_PAUSE_RESTARTS:
                        yield {"type": "error", "message": "서버측 툴이 계속 중단되어 멈춥니다."}
                        return
                    continue  # 잘린 턴을 그대로 이어붙여 재개

                tool_uses = [b for b in response.content if b.type == "tool_use"]
                if not tool_uses:
                    break

                results = []
                for tu in tool_uses:
                    args = dict(tu.input or {})
                    yield {"type": "tool_start", "name": tu.name, "input": args}
                    text, ok, status = self._execute(sid, tu.name, args)
                    if status == "awaiting":
                        yield {
                            "type": "approval_required",
                            "name": tu.name,
                            "input": args,
                            "signature": signature(tu.name, args),
                        }
                    else:
                        yield {
                            "type": "tool_result",
                            "name": tu.name,
                            "ok": ok,
                            "summary": text[:600],
                        }
                    block: dict[str, Any] = {
                        "type": "tool_result",
                        "tool_use_id": tu.id,
                        "content": text[:100_000] or "(빈 결과)",
                    }
                    if not ok:
                        block["is_error"] = True
                    results.append(block)

                messages.append({"role": "user", "content": results})
                self.memory.add_message(sid, "user", results)
            else:
                yield {"type": "error", "message": f"툴 호출이 {MAX_TURNS}회를 넘어 중단했습니다."}

            self._maybe_compact(sid, system, messages)
            yield {"type": "done", "text": final_text, "session_id": sid}

        except anthropic.RateLimitError:
            yield {"type": "error", "message": "요청이 몰렸습니다(429). 잠시 후 다시 시도하세요."}
        except anthropic.APIConnectionError:
            yield {"type": "error", "message": "Claude API 에 연결하지 못했습니다. 네트워크를 확인하세요."}
        except anthropic.APIStatusError as exc:
            yield {"type": "error", "message": f"API 오류 {exc.status_code}: {exc}"}
        except Exception as exc:
            traceback.print_exc()
            yield {"type": "error", "message": f"내부 오류: {type(exc).__name__}: {exc}"}

    def ask(self, user_message: str, session_id: str | None = None, channel: str = "cli") -> str:
        """스트리밍이 필요 없을 때 쓰는 단순 호출 (스케줄러 등)."""
        out: list[str] = []
        for ev in self.run(user_message, session_id, channel=channel):
            if ev["type"] == "text":
                out.append(ev["text"])
            elif ev["type"] == "error":
                out.append(f"[오류] {ev['message']}")
        return "\n".join(out).strip()

    # ------------------------------------------------------------- 대화 압축

    def _maybe_compact(self, session_id: str, system: list[dict], messages: list[dict]) -> None:
        """히스토리가 길어지면 앞부분을 요약해 갈아끼웁니다."""
        try:
            counted = self.client.messages.count_tokens(
                model=self.settings.model,
                system=system,
                messages=messages,
                tools=self._tool_specs(),
            )
            total = counted.input_tokens
        except Exception:
            return
        if total < self.settings.compact_threshold_tokens or len(messages) < 8:
            return

        keep_n = 6
        # tool_result 로 시작하면 짝이 되는 tool_use 가 잘려나가므로 경계를 앞으로 민다.
        while keep_n < len(messages) and _starts_with_tool_result(messages[-keep_n]):
            keep_n += 1
        keep = messages[-keep_n:]
        older = messages[: len(messages) - keep_n]
        if not older:
            return
        try:
            resp = self.client.messages.create(
                model=self.settings.model,
                max_tokens=4000,
                output_config={"effort": "low"},
                system=(
                    "다음은 사용자와 비서의 대화 기록이다. 앞으로의 대화에 필요한 정보만 남겨 "
                    "요약하라. 결정 사항, 사용자 선호, 진행 중인 작업, 미해결 질문, 언급된 "
                    "파일/메일/일정 식별자를 반드시 보존하라. 불릿으로 간결하게."
                ),
                messages=[
                    {
                        "role": "user",
                        "content": json.dumps(_plain(older), ensure_ascii=False)[:400_000],
                    }
                ],
            )
            text = "".join(b.text for b in resp.content if b.type == "text")
        except Exception:
            return
        if not text:
            return
        prev = self.memory.get_summary(session_id)
        self.memory.set_summary(session_id, (prev + "\n" + text).strip()[:20000])
        self.memory.replace_messages(session_id, keep)


def _serialize(content: Any) -> list[dict[str, Any]]:
    out = []
    for b in content:
        d = b.model_dump(exclude_none=True) if hasattr(b, "model_dump") else dict(b)
        if d.get("type") == "text" and not d.get("text", "").strip():
            continue  # 빈 텍스트 블록은 재전송 시 400 을 유발합니다.
        out.append(d)
    return out


def _starts_with_tool_result(msg: dict[str, Any]) -> bool:
    content = msg.get("content")
    return (
        isinstance(content, list)
        and bool(content)
        and isinstance(content[0], dict)
        and content[0].get("type") == "tool_result"
    )


def _plain(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """요약용으로 텍스트만 추린 가벼운 표현."""
    out = []
    for m in messages:
        chunks = []
        for b in m.get("content", []):
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text":
                chunks.append(b.get("text", ""))
            elif b.get("type") == "tool_use":
                payload = json.dumps(b.get("input", {}), ensure_ascii=False)[:500]
                chunks.append(f"[툴 호출 {b.get('name')}] {payload}")
            elif b.get("type") == "tool_result":
                chunks.append(f"[툴 결과] {str(b.get('content'))[:800]}")
        if chunks:
            out.append({"role": m.get("role"), "text": "\n".join(chunks)})
    return out
