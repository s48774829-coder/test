"""툴 레지스트리.

각 툴은 Claude 에게 넘길 JSON 스키마와 실제 파이썬 구현을 함께 들고 있습니다.
`confirm=True` 인 툴(메일 발송, 파일 삭제 등)은 사용자가 승인하기 전까지
실행되지 않고 "승인 필요" 결과를 돌려줍니다. 승인은 Agent 가 처리합니다.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    fn: Callable[..., Any]
    confirm: bool = False
    group: str = "general"

    def spec(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }

    def run(self, ctx: "ToolContext", args: dict[str, Any]) -> Any:
        params = inspect.signature(self.fn).parameters
        if "ctx" in params:
            return self.fn(ctx=ctx, **args)
        return self.fn(**args)


@dataclass
class ToolContext:
    """툴이 필요로 하는 런타임 자원 묶음."""

    settings: Any
    memory: Any
    session_id: str = ""
    google: Any = None
    extra: dict[str, Any] = field(default_factory=dict)


class Registry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def add(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def specs(self) -> list[dict[str, Any]]:
        # 순서를 고정해야 프롬프트 캐시 프리픽스가 깨지지 않습니다.
        return [self._tools[n].spec() for n in sorted(self._tools)]

    def __len__(self) -> int:
        return len(self._tools)

    def __iter__(self):
        return iter(self._tools.values())


def tool(
    name: str,
    description: str,
    schema: dict[str, Any],
    *,
    confirm: bool = False,
    group: str = "general",
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        fn.__tool__ = Tool(  # type: ignore[attr-defined]
            name=name,
            description=description,
            input_schema=schema,
            fn=fn,
            confirm=confirm,
            group=group,
        )
        return fn

    return deco


def collect(module: Any, registry: Registry) -> None:
    """모듈 안에서 @tool 로 표시된 함수를 모두 등록합니다."""
    for obj in vars(module).values():
        t = getattr(obj, "__tool__", None)
        if isinstance(t, Tool):
            registry.add(t)


def obj_schema(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": props,
        "required": required or [],
        "additionalProperties": False,
    }


def S(type_: str, desc: str, **kw: Any) -> dict[str, Any]:
    d = {"type": type_, "description": desc}
    d.update(kw)
    return d
