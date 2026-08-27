"""명령줄 인터페이스.

    jarvis serve            웹 서버 + 스케줄러 실행 (폰/컴퓨터 브라우저에서 접속)
    jarvis chat             터미널에서 바로 대화
    jarvis ask "..."        한 번만 물어보고 끝
    jarvis auth-google      구글 계정 연동 (최초 1회)
    jarvis run-job <name>   스케줄 작업 즉시 실행
    jarvis memory           저장된 장기 기억 보기
    jarvis tasks            할 일 보기
    jarvis doctor           설정 점검
"""

from __future__ import annotations

import argparse
import logging
import sys

from jarvis.config import get_settings


def _assistant():
    from jarvis.agent import Assistant

    return Assistant()


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from jarvis.scheduler import JarvisScheduler
    from jarvis.server import create_app

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    assistant = _assistant()
    app = create_app(assistant)

    scheduler = None
    if settings.scheduler_enabled and not args.no_scheduler:
        scheduler = JarvisScheduler(assistant)
        scheduler.start()

    host = args.host or settings.host
    port = args.port or settings.port
    url = f"http://{host}:{port}/"
    if settings.access_token:
        url += f"?token={settings.access_token}"
    print(f"\n  자비스 실행 중 → {url}")
    if host == "127.0.0.1":
        print("  같은 와이파이의 핸드폰에서 열려면 HOST=0.0.0.0 과 ACCESS_TOKEN 을 설정하세요.\n")
    else:
        print("  핸드폰 브라우저에서 위 주소로 접속한 뒤 '홈 화면에 추가' 하면 앱처럼 쓸 수 있습니다.\n")

    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        if scheduler:
            scheduler.shutdown()
    return 0


def cmd_chat(args: argparse.Namespace) -> int:
    assistant = _assistant()
    session_id = args.session
    print("자비스와 대화합니다. 종료: Ctrl-C 또는 'exit'\n")
    while True:
        try:
            line = input("나 > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not line:
            continue
        if line in ("exit", "quit", "종료"):
            return 0
        for ev in assistant.run(line, session_id, channel="cli"):
            t = ev["type"]
            if t == "session":
                session_id = ev["session_id"]
            elif t == "thinking":
                print(f"   … {ev['text'][:200]}")
            elif t == "tool_start":
                print(f"   [{ev['name']}] 실행 중…")
            elif t == "tool_result":
                mark = "OK" if ev["ok"] else "실패"
                print(f"   [{ev['name']}] {mark}: {ev['summary'][:150]}")
            elif t == "approval_required":
                print(f"\n   *** 승인 필요: {ev['name']} {ev['input']}")
                ans = input("   실행할까요? [y/N] ").strip().lower()
                if ans == "y":
                    assistant.approve(session_id, ev["signature"])
                    print("   승인됨. 이어서 진행합니다.")
            elif t == "text":
                print(f"\n자비스 > {ev['text']}\n")
            elif t == "error":
                print(f"\n[오류] {ev['message']}\n")
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    assistant = _assistant()
    print(assistant.ask(" ".join(args.message), args.session, channel="cli"))
    return 0


def cmd_auth_google(_: argparse.Namespace) -> int:
    from jarvis.google_auth import GoogleClient, GoogleNotConfigured

    s = get_settings()
    gc = GoogleClient(s.google_client_secret_file, s.google_token_file)
    try:
        gc.authorize_interactive()
    except GoogleNotConfigured as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1
    print(f"구글 연동 완료. 토큰 저장 위치: {s.google_token_file}")
    return 0


def cmd_run_job(args: argparse.Namespace) -> int:
    from jarvis.scheduler import JarvisScheduler

    sched = JarvisScheduler(_assistant())
    print(sched.run_now(args.name))
    return 0


def cmd_memory(_: argparse.Namespace) -> int:
    from jarvis.memory import MemoryStore

    m = MemoryStore(get_settings().db_path)
    facts = m.all_facts()
    if not facts:
        print("저장된 기억이 없습니다.")
        return 0
    for f in facts:
        print(f"[{f.importance}] {f.kind:10s} {f.subject}: {f.content}")
    return 0


def cmd_tasks(args: argparse.Namespace) -> int:
    from jarvis.memory import MemoryStore

    m = MemoryStore(get_settings().db_path)
    tasks = m.list_tasks(status=args.status)
    if not tasks:
        print("해당하는 할 일이 없습니다.")
        return 0
    for t in tasks:
        print(f"{t.status:7s} {t.render()}")
    return 0


def cmd_doctor(_: argparse.Namespace) -> int:
    import os

    s = get_settings()
    ok = True
    print("설정 점검\n")
    print(f"  데이터 폴더   : {s.data_dir}")
    print(f"  작업 폴더     : {s.workspace_dir}")
    print(f"  모델          : {s.model} (effort={s.effort})")

    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        print("  Claude 인증   : OK (환경변수)")
    else:
        print("  Claude 인증   : 없음 — ANTHROPIC_API_KEY 를 설정하거나 `ant auth login` 을 실행하세요")
        ok = False

    if not s.google_enabled:
        print("  구글 연동     : 꺼짐 (GOOGLE_ENABLED=false)")
    elif s.google_token_file.exists():
        print("  구글 연동     : OK")
    else:
        print("  구글 연동     : 미설정 — `jarvis auth-google` 을 실행하세요")
        ok = False

    if s.access_token:
        print("  외부 접속     : ACCESS_TOKEN 설정됨")
    else:
        print("  외부 접속     : 로컬 전용 (핸드폰에서 쓰려면 ACCESS_TOKEN 을 설정하세요)")

    from jarvis.memory import MemoryStore

    m = MemoryStore(s.db_path)
    print(f"  기억          : 사실 {len(m.all_facts())}건, 열린 할 일 {len(m.list_tasks())}건")
    print(f"  전문 검색     : {'FTS5' if m.fts else 'LIKE 폴백'}")
    print("\n" + ("모두 정상입니다." if ok else "위의 미설정 항목을 먼저 처리하세요."))
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jarvis", description="Claude 기반 개인 AI 비서")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("serve", help="웹 서버 + 스케줄러 실행")
    sp.add_argument("--host")
    sp.add_argument("--port", type=int)
    sp.add_argument("--no-scheduler", action="store_true", help="자동 작업 없이 실행")
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("chat", help="터미널에서 대화")
    sp.add_argument("--session", help="이어갈 세션 ID")
    sp.set_defaults(func=cmd_chat)

    sp = sub.add_parser("ask", help="한 번 물어보고 끝")
    sp.add_argument("message", nargs="+")
    sp.add_argument("--session")
    sp.set_defaults(func=cmd_ask)

    sp = sub.add_parser("auth-google", help="구글 계정 연동")
    sp.set_defaults(func=cmd_auth_google)

    sp = sub.add_parser("run-job", help="스케줄 작업 즉시 실행")
    sp.add_argument("name", choices=["morning_brief", "inbox_triage", "deadline_check"])
    sp.set_defaults(func=cmd_run_job)

    sp = sub.add_parser("memory", help="장기 기억 보기")
    sp.set_defaults(func=cmd_memory)

    sp = sub.add_parser("tasks", help="할 일 보기")
    sp.add_argument("--status", default="open", choices=["open", "done", "dropped", "all"])
    sp.set_defaults(func=cmd_tasks)

    sp = sub.add_parser("doctor", help="설정 점검")
    sp.set_defaults(func=cmd_doctor)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
