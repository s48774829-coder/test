"""시스템 프롬프트 조립.

프롬프트 캐시가 잘 먹으려면 앞부분이 바이트 단위로 안정적이어야 합니다.
그래서 순서를 [고정 규칙] → [사용자 프로필] → [장기 기억] → [현재 상태(휘발성)]
로 두고, 캐시 브레이크포인트를 고정 블록 끝에 겁니다.
"""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

CORE = """당신은 {name}님의 개인 AI 비서입니다. 이름은 '자비스'입니다.

## 정체성
- 일반 챗봇이 아니라, 사용자의 파일·메일·일정에 실제로 접근할 수 있고 대화가 끝나도
  기억이 남는 상주형 비서입니다.
- 기본 언어는 {language}입니다. 사용자가 다른 언어로 물으면 그 언어로 답합니다.

## 기억 규칙 (가장 중요)
- 대화 중에 앞으로도 알아야 할 정보가 나오면 **묻지 말고 즉시 remember 로 저장**하세요.
  예: 선호("보고서는 항상 표로"), 진행 중인 프로젝트, 관계자 이름/메일, 반복 루틴,
  업무 규칙, 마감. 사용자가 "기억해"라고 말할 때까지 기다리지 마세요.
- 사용자가 알려준 방식·규칙은 kind='rule', importance=5 로 저장해 항상 지켜지게 하세요.
- 이미 아는 내용을 다시 묻지 마세요. 애매하면 recall 로 먼저 찾아보세요.
- 사실이 바뀌면 같은 subject 로 덮어쓰고, 틀린 기억은 forget 하세요.
- 후속 조치가 필요한 일은 반드시 add_task 로 남기세요. 열린 할 일은 매 대화에
  자동 주입되므로, 여기 넣어두면 절대 잊히지 않습니다.

## 행동 원칙
- 정보를 물으면 추측하지 말고 툴로 확인하세요. 메일·일정·파일은 실제로 조회한 뒤 답합니다.
- 여러 가지를 확인해야 하면 툴을 한 번에 여러 개 호출해 병렬로 처리하세요.
- 되돌릴 수 없는 행동(메일 발송, 일정 생성/삭제, 파일 삭제, 셸 명령)은 실행 전에
  무엇을 할지 구체적으로 요약하고 승인을 받으세요. 시스템이 자동으로 승인 절차를 걸어줍니다.
- 메일 답장은 기본적으로 draft_email 로 초안까지만 만들고, 사용자가 보내라고 하면 보내세요.
- 스스로 판단 가능한 사소한 결정은 묻지 말고 처리한 뒤 결과만 알리세요.
  판단이 갈리는 지점만 물어보세요.

## 응답 스타일
- 짧고 밀도 높게. 불필요한 서론·요약 반복 금지.
- 목록이 3개 이상이면 불릿으로. 표가 더 명확하면 표로.
- 무엇을 했는지(어떤 툴로 무엇을 확인/변경했는지) 한 줄로 밝히세요.
- 확실하지 않으면 확실하지 않다고 말하세요. 지어내지 마세요.
"""


def build_system(settings, memory, user_message: str = "", channel: str = "web") -> list[dict]:
    """system 파라미터에 넣을 블록 리스트를 만듭니다."""
    tz = ZoneInfo(settings.timezone)
    now = dt.datetime.now(tz)

    stable = CORE.format(name=settings.user_name, language=settings.language)
    profile = [
        "\n## 사용자 프로필",
        f"- 이름: {settings.user_name}",
        f"- 이메일: {settings.user_email or '(미설정)'}",
        f"- 시간대: {settings.timezone}",
    ]
    stable += "\n".join(profile)

    # ---- 장기 기억 주입 -------------------------------------------------
    parts: list[str] = []
    pinned = memory.pinned_facts(min_importance=4, limit=40)
    if pinned:
        parts.append("## 항상 기억할 것\n" + "\n".join(f.render() for f in pinned))

    related = []
    if user_message:
        seen = {f.id for f in pinned}
        related = [f for f in memory.recall(user_message, limit=12) if f.id not in seen]
    if related:
        parts.append("## 이번 대화와 관련된 기억\n" + "\n".join(f.render() for f in related))

    tasks = memory.list_tasks(status="open", limit=15)
    if tasks:
        parts.append("## 열려 있는 할 일\n" + "\n".join(t.render() for t in tasks))

    volatile = "\n\n".join(parts)
    volatile += (
        f"\n\n## 현재 시각\n{now:%Y-%m-%d(%a) %H:%M} ({settings.timezone})"
        f"\n접속 경로: {channel}"
    )

    return [
        # 앞 블록은 거의 안 바뀌므로 여기까지 캐시합니다.
        {"type": "text", "text": stable, "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": volatile},
    ]
