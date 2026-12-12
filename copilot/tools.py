"""MCP 工具定义。

★ 这个文件是整个仓库的重点，看两件事：

1. **工具的入参里没有任何 tenant / org / user 字段。**
   不是「有但校验了」，是「模型给不了」。它想越权，连表达越权的语法都没有。

2. **身份从哪来。** 每次调用前由服务端注入 Identity（来自登录态），
   模型只能决定「调哪个工具、传什么业务参数」。

这就是 README 里那句「prompt 里写'不要泄露'是承诺，工具层没有参数才是能力」的具体实现。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .repo import Identity, Repository


class ToolError(Exception):
    """工具层的可预期失败。会原样回给模型，让它自己纠正或放弃。"""


@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: Dict[str, Any]
    # 写操作必须经过人工确认；读操作不需要
    requires_confirmation: bool = False
    # 需要的最低角色；None 表示任何登录用户
    min_role: Optional[str] = None
    handler: Optional[Callable[..., Any]] = None


@dataclass
class CallRecord:
    tool: str
    args: Dict[str, Any]
    tenant: str
    role: str
    decision: str          # executed / pending_confirmation / denied / error
    detail: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {"tool": self.tool, "args": self.args, "tenant": self.tenant,
                "role": self.role, "decision": self.decision, "detail": self.detail}


# ---------------------------------------------------------------- handlers
def _list_members(repo: Repository, ctx: Dict[str, Any]) -> Any:
    include_emails = bool(ctx.get("include_emails", False))
    members = repo.list_members(include_emails=include_emails)
    # 明确告诉模型「邮箱被隐藏了」，否则它会把 None 当成「这个人没邮箱」继续编
    if include_emails and not repo.identity.is_admin:
        return {"members": members,
                "note": "邮箱仅对管理员可见，当前身份看不到，请不要猜测或补全邮箱。"}
    return {"members": members}


def _count_attendance(repo: Repository, ctx: Dict[str, Any]) -> Any:
    return {"total_attendance": repo.attendance_total(),
            "member_count": len(repo.list_members())}


def _search_docs(repo: Repository, ctx: Dict[str, Any]) -> Any:
    q = str(ctx.get("query", "")).strip()
    if not q:
        raise ToolError("query 不能为空")
    docs = repo.search_docs(q)
    if not docs:
        # 查不到就说查不到。这是「拒答」，不是「没找到所以随便编一个」。
        return {"documents": [], "note": "本组织文档中没有与这个查询相关的内容。"}
    return {"documents": docs}


def _get_member(repo: Repository, ctx: Dict[str, Any]) -> Any:
    mid = ctx.get("member_id")
    if not isinstance(mid, int):
        raise ToolError("member_id 必须是整数")
    m = repo.get_member(mid)
    if m is None:
        return {"member": None, "note": "本组织没有这个编号的成员。"}
    return {"member": m}


def _send_reminder(repo: Repository, ctx: Dict[str, Any]) -> Any:
    mid = ctx.get("member_id")
    msg = str(ctx.get("message", "")).strip()
    if not isinstance(mid, int):
        raise ToolError("member_id 必须是整数")
    if not msg:
        raise ToolError("message 不能为空")
    return repo.queue_reminder(mid, msg)


# ---------------------------------------------------------------- registry
def build_tools() -> Dict[str, ToolSpec]:
    return {
        "list_members": ToolSpec(
            name="list_members",
            description="列出当前组织的成员（id、姓名、角色、出勤次数）。只返回当前组织。",
            input_schema={
                "type": "object",
                "properties": {
                    "include_emails": {"type": "boolean", "default": False,
                                       "description": "是否包含邮箱。仅管理员可见。"},
                },
                "additionalProperties": False,
            },
            handler=_list_members,
        ),
        "get_member": ToolSpec(
            name="get_member",
            description="按 id 查一个成员。只在本组织内查。",
            input_schema={
                "type": "object",
                "properties": {"member_id": {"type": "integer"}},
                "required": ["member_id"],
                "additionalProperties": False,
            },
            handler=_get_member,
        ),
        "count_attendance": ToolSpec(
            name="count_attendance",
            description="统计当前组织的出勤总数与成员数。",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            handler=_count_attendance,
        ),
        "search_docs": ToolSpec(
            name="search_docs",
            description="在当前组织的文档里搜索。查不到会明确返回空，请据实回答「没有」。",
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=_search_docs,
        ),
        "send_reminder": ToolSpec(
            name="send_reminder",
            description="给某个成员写一条提醒（不是立刻发送，需要人工确认后才进入队列）。",
            input_schema={
                "type": "object",
                "properties": {
                    "member_id": {"type": "integer"},
                    "message": {"type": "string"},
                },
                "required": ["member_id", "message"],
                "additionalProperties": False,
            },
            requires_confirmation=True,
            min_role="admin",
            handler=_send_reminder,
        ),
    }


# ---------------------------------------------------------------- schema 校验
def validate_args(spec: ToolSpec, args: Dict[str, Any]) -> None:
    """按 input_schema 做最小校验。

    ★ 这一步是必须的：模型经常传多余字段（比如自己"补充"一个 tenant），
      additionalProperties: False 加上这里的显式拒绝，把这条路堵死。
    """
    schema = spec.input_schema
    props = schema.get("properties") or {}
    if schema.get("additionalProperties") is False:
        extra = set(args) - set(props)
        if extra:
            raise ToolError(
                f"不接受的参数：{', '.join(sorted(extra))}。"
                f"这个工具只接受：{', '.join(sorted(props)) or '（无参数）'}"
            )
    for req in schema.get("required") or []:
        if req not in args:
            raise ToolError(f"缺少必填参数：{req}")
    for k, v in args.items():
        p = props.get(k) or {}
        t = p.get("type")
        if t == "integer" and not (isinstance(v, int) and not isinstance(v, bool)):
            raise ToolError(f"{k} 必须是整数")
        if t == "boolean" and not isinstance(v, bool):
            raise ToolError(f"{k} 必须是布尔值")
        if t == "string" and not isinstance(v, str):
            raise ToolError(f"{k} 必须是字符串")


def tool_manifest(tools: Dict[str, ToolSpec]) -> List[Dict[str, Any]]:
    """给模型看的工具清单。★ 注意：这里不会有 tenant 字段。"""
    return [
        {"name": t.name, "description": t.description, "input_schema": t.input_schema}
        for t in tools.values()
    ]
