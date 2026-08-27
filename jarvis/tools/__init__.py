"""툴 레지스트리 조립."""

from __future__ import annotations

from jarvis.tools import calendar_tools, files, gmail_tools, memory_tools, task_tools
from jarvis.tools.base import Registry, Tool, ToolContext, collect

# Claude 서버측에서 직접 실행되는 웹 검색 툴. 우리가 구현할 함수가 없습니다.
WEB_SEARCH_TOOL = {
    "type": "web_search_20260209",
    "name": "web_search",
    "max_uses": 8,
}


def build_registry(google_enabled: bool = True) -> Registry:
    reg = Registry()
    for mod in (memory_tools, task_tools, files):
        collect(mod, reg)
    if google_enabled:
        for mod in (gmail_tools, calendar_tools):
            collect(mod, reg)
    return reg


__all__ = ["Registry", "Tool", "ToolContext", "build_registry", "WEB_SEARCH_TOOL"]
