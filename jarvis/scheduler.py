"""스케줄러 — 비서가 시키지 않아도 알아서 움직이는 부분.

사용자가 말을 걸 때만 동작하는 챗봇과 다른 지점입니다.
정해진 시각에 에이전트를 깨워서 브리핑을 만들고, 메일함을 훑고,
마감이 임박한 할 일을 알립니다. 결과는 알림함에 쌓이고, 웹 UI 에서 보입니다.

APScheduler 를 쓰므로 cron 표현식을 그대로 설정할 수 있습니다.
"""

from __future__ import annotations

import datetime as dt
import logging
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from jarvis.agent import Assistant

log = logging.getLogger("jarvis.scheduler")

MORNING_PROMPT = """오늘 아침 브리핑을 만들어라. 다음을 실제로 조회해서 작성한다.

1. list_events 로 오늘 하루 일정을 확인한다.
2. search_email 로 'is:unread newer_than:1d' 를 조회해 답장이 필요해 보이는 메일을 고른다.
3. list_tasks 로 열린 할 일 중 오늘/내일 마감인 것을 고른다.

그리고 다음 형식으로 정리한다.
- 오늘 일정 (시간순, 준비가 필요한 것은 표시)
- 오늘 처리해야 할 메일 (보낸사람 / 요지 / 권장 조치)
- 마감 임박한 할 일
- 오늘의 한 줄 제안

조회 결과가 비어 있으면 비어 있다고 정확히 쓴다. 지어내지 않는다."""

TRIAGE_PROMPT = """메일함을 정리하라.

1. search_email 로 'is:unread in:inbox newer_than:1d' 를 조회한다.
2. 각 메일을 (a) 즉시 답장 필요 (b) 읽고 넘어가면 되는 정보성 (c) 무시 가능 으로 분류한다.
3. (a) 에 해당하는 메일은 add_task 로 할 일을 만들고, 답장 초안이 명확한 경우
   draft_email 로 초안까지 만들어 둔다. 발송은 절대 하지 않는다.
4. 판단에 필요한 사용자 맥락(관계, 진행 중 프로젝트)은 recall 로 확인한다.

마지막에 분류 결과를 짧은 표로 요약하라. 새로 만든 할 일과 초안을 명시하라."""

DEADLINE_PROMPT = """열린 할 일 중 마감이 오늘부터 3일 이내인 것을 list_tasks 로 확인하고,
아직 손도 안 댄 것이 있으면 무엇을 먼저 해야 하는지 우선순위를 매겨 알려라.
마감 임박한 것이 없으면 '없음' 한 줄만 답하라."""


class JarvisScheduler:
    def __init__(self, assistant: Assistant):
        self.assistant = assistant
        self.settings = assistant.settings
        tz = ZoneInfo(self.settings.timezone)
        self.scheduler = BackgroundScheduler(timezone=tz)

    def _run_job(self, name: str, prompt: str, notify_title: str) -> None:
        log.info("스케줄 작업 시작: %s", name)
        try:
            # 매번 새 세션으로 돌려 자동 작업이 사용자 대화 맥락을 오염시키지 않게 합니다.
            sid = self.assistant.memory.create_session(title=f"[자동] {name}", channel="scheduler")
            text = self.assistant.ask(prompt, session_id=sid, channel="scheduler")
        except Exception as exc:
            log.exception("스케줄 작업 실패: %s", name)
            self.assistant.memory.notify(f"{notify_title} 실패", f"{type(exc).__name__}: {exc}")
            return
        if text and text.strip() and text.strip() != "없음":
            now = dt.datetime.now(ZoneInfo(self.settings.timezone))
            self.assistant.memory.notify(f"{notify_title} ({now:%m/%d %H:%M})", text)
        log.info("스케줄 작업 완료: %s", name)

    def start(self) -> None:
        s = self.settings
        jobs = [
            ("morning_brief", s.morning_brief_cron, MORNING_PROMPT, "아침 브리핑"),
            ("inbox_triage", s.inbox_triage_cron, TRIAGE_PROMPT, "메일함 정리"),
            ("deadline_check", "0 20 * * *", DEADLINE_PROMPT, "마감 점검"),
        ]
        for name, cron, prompt, title in jobs:
            if not cron:
                continue
            try:
                trigger = CronTrigger.from_crontab(cron, timezone=ZoneInfo(s.timezone))
            except ValueError:
                log.error("잘못된 cron 표현식 (%s): %s", name, cron)
                continue
            self.scheduler.add_job(
                self._run_job,
                trigger,
                args=[name, prompt, title],
                id=name,
                replace_existing=True,
                misfire_grace_time=3600,
                coalesce=True,
            )
            log.info("등록됨: %s (%s)", name, cron)
        self.scheduler.start()

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    def run_now(self, name: str) -> str:
        """수동 실행 (테스트/즉시 브리핑용)."""
        prompts = {
            "morning_brief": (MORNING_PROMPT, "아침 브리핑"),
            "inbox_triage": (TRIAGE_PROMPT, "메일함 정리"),
            "deadline_check": (DEADLINE_PROMPT, "마감 점검"),
        }
        if name not in prompts:
            return f"알 수 없는 작업: {name} (가능: {', '.join(prompts)})"
        prompt, title = prompts[name]
        sid = self.assistant.memory.create_session(title=f"[수동] {name}", channel="scheduler")
        text = self.assistant.ask(prompt, session_id=sid, channel="scheduler")
        self.assistant.memory.notify(title, text)
        return text
