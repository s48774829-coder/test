"""파일 툴 — workspace 디렉터리 안으로 제한된 샌드박스 파일 접근.

비서가 사용자 컴퓨터 전체를 헤집지 않도록, 설정된 workspace_dir 밖으로는
절대 나가지 못하게 경로를 검사합니다. 연구 자료 폴더 등을 쓰고 싶으면
workspace 안에 심볼릭 링크를 걸거나 WORKSPACE_DIR 을 그쪽으로 지정하세요.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from jarvis.tools.base import S, ToolContext, obj_schema, tool

MAX_READ = 200_000  # 문자


def _resolve(ctx: ToolContext, rel: str) -> Path:
    root = Path(ctx.settings.workspace_dir).resolve()
    target = (root / rel).resolve() if not Path(rel).is_absolute() else Path(rel).resolve()
    if root != target and root not in target.parents:
        raise ValueError(f"작업 폴더 밖의 경로는 접근할 수 없습니다: {rel}")
    return target


@tool(
    name="list_files",
    description="작업 폴더 안의 파일/디렉터리 목록을 본다. path 는 작업 폴더 기준 상대경로.",
    schema=obj_schema(
        {
            "path": S("string", "상대경로. 기본은 작업 폴더 최상단"),
            "recursive": S("boolean", "하위 폴더까지 재귀적으로 나열할지"),
        }
    ),
    group="files",
)
def list_files(ctx: ToolContext, path: str = ".", recursive: bool = False) -> str:
    base = _resolve(ctx, path)
    if not base.exists():
        return f"경로가 없습니다: {path}"
    if base.is_file():
        return f"{path} (파일, {base.stat().st_size} bytes)"
    it = base.rglob("*") if recursive else base.iterdir()
    root = Path(ctx.settings.workspace_dir).resolve()
    lines = []
    for p in sorted(it):
        if any(part.startswith(".") for part in p.parts):
            continue
        rel = p.relative_to(root)
        lines.append(f"{'DIR ' if p.is_dir() else '    '}{rel}" + ("" if p.is_dir() else f"  ({p.stat().st_size}B)"))
        if len(lines) >= 500:
            lines.append("... (생략)")
            break
    return "\n".join(lines) or "(비어 있음)"


@tool(
    name="read_file",
    description="작업 폴더 안의 텍스트 파일을 읽는다.",
    schema=obj_schema(
        {
            "path": S("string", "상대경로"),
            "max_chars": S("integer", f"최대 읽을 문자 수 (기본 {MAX_READ})"),
        },
        ["path"],
    ),
    group="files",
)
def read_file(ctx: ToolContext, path: str, max_chars: int = MAX_READ) -> str:
    p = _resolve(ctx, path)
    if not p.is_file():
        return f"파일이 없습니다: {path}"
    data = p.read_text(encoding="utf-8", errors="replace")
    limit = min(max_chars, MAX_READ)
    if len(data) > limit:
        return data[:limit] + f"\n\n... (총 {len(data)}자 중 {limit}자만 표시)"
    return data


@tool(
    name="write_file",
    description=(
        "작업 폴더 안에 텍스트 파일을 쓴다. 기존 파일이 있으면 덮어쓴다. "
        "메모, 정리 문서, 초안, 스크립트를 남길 때 사용."
    ),
    schema=obj_schema(
        {
            "path": S("string", "상대경로"),
            "content": S("string", "파일 전체 내용"),
            "append": S("boolean", "true 면 덮어쓰지 않고 뒤에 이어붙인다"),
        },
        ["path", "content"],
    ),
    group="files",
)
def write_file(ctx: ToolContext, path: str, content: str, append: bool = False) -> str:
    p = _resolve(ctx, path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if append and p.exists():
        with p.open("a", encoding="utf-8") as f:
            f.write(content)
    else:
        p.write_text(content, encoding="utf-8")
    return f"{'이어씀' if append else '저장함'}: {path} ({p.stat().st_size} bytes)"


@tool(
    name="search_files",
    description="작업 폴더 안에서 문자열을 검색한다 (파일 내용 grep).",
    schema=obj_schema(
        {
            "query": S("string", "찾을 문자열"),
            "path": S("string", "검색 시작 경로 (기본 최상단)"),
            "glob": S("string", "파일 패턴. 예: *.md"),
        },
        ["query"],
    ),
    group="files",
)
def search_files(ctx: ToolContext, query: str, path: str = ".", glob: str = "*") -> str:
    base = _resolve(ctx, path)
    root = Path(ctx.settings.workspace_dir).resolve()
    hits = []
    for p in base.rglob(glob):
        if not p.is_file() or any(part.startswith(".") for part in p.parts):
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if query in line:
                hits.append(f"{p.relative_to(root)}:{i}: {line.strip()[:200]}")
                if len(hits) >= 100:
                    return "\n".join(hits) + "\n... (100건에서 중단)"
    return "\n".join(hits) or f"'{query}' 를 찾지 못했습니다."


@tool(
    name="delete_file",
    description="작업 폴더 안의 파일이나 폴더를 삭제한다. 되돌릴 수 없으므로 승인이 필요하다.",
    schema=obj_schema({"path": S("string", "상대경로")}, ["path"]),
    confirm=True,
    group="files",
)
def delete_file(ctx: ToolContext, path: str) -> str:
    p = _resolve(ctx, path)
    if not p.exists():
        return f"경로가 없습니다: {path}"
    if p.is_dir():
        shutil.rmtree(p)
        return f"폴더 삭제함: {path}"
    p.unlink()
    return f"파일 삭제함: {path}"


@tool(
    name="run_command",
    description=(
        "작업 폴더에서 셸 명령을 실행한다. 데이터 처리 스크립트 실행, 변환, 집계 등에 사용. "
        "되돌릴 수 없는 작업일 수 있으므로 승인이 필요하다."
    ),
    schema=obj_schema(
        {
            "command": S("string", "실행할 명령"),
            "timeout": S("integer", "제한시간(초), 기본 120"),
        },
        ["command"],
    ),
    confirm=True,
    group="files",
)
def run_command(ctx: ToolContext, command: str, timeout: int = 120) -> str:
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=str(Path(ctx.settings.workspace_dir).resolve()),
            capture_output=True,
            text=True,
            timeout=min(timeout, 600),
        )
    except subprocess.TimeoutExpired:
        return f"시간 초과({timeout}s)로 중단됨."
    out = (proc.stdout or "")[:20000]
    err = (proc.stderr or "")[:5000]
    return f"exit={proc.returncode}\n--- stdout ---\n{out}\n--- stderr ---\n{err}"
