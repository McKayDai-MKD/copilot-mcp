"""调用网关。模型只能到这里，到不了 Repository。

一次调用的完整路径：

    模型: {"name": "list_members", "arguments": {}}
      ↓
    网关: 用登录态构造 Identity（模型给不了这个）
      ↓
    网关: 校验参数（拒绝多余字段，包括模型自己补的 tenant）
      ↓
    网关: 校验角色（send_reminder 要 admin）
      ↓
    网关: 写操作 → 不执行，挂起等人工确认（人在环）
      ↓
    Repository: WHERE tenant = identity.tenant
      ↓
    审计日志：记下 tenant / 工具 / 参数 / 决策

关键点在第 2 步和第 6 步：模型全程没有机会指定 tenant，
它连一个能表达「我要看 globex 的数据」的参数都没有。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from . import injection
from .repo import Identity, Repository
from .tools import CallRecord, ToolError, ToolSpec, build_tools, validate_args

ROLE_ORDER = {"member": 1, "admin": 2, "owner": 3}


@dataclass
class PendingAction:
    """挂起等人工确认的写操作。"""

    action_id: str
    tool: str
    args: Dict[str, Any]
    summary: str
    identity: Identity


@dataclass
class CallResult:
    decision: str                       # executed / pending_confirmation / denied / error
    data: Any = None
    note: str = ""
    record: Optional[CallRecord] = None

    def as_dict(self) -> Dict[str, Any]:
        return {"decision": self.decision, "data": self.data, "note": self.note}


class Copilot:
    def __init__(self, identity: Identity) -> None:
        self.identity = identity
        self.repo = Repository(identity)
        self.tools: Dict[str, ToolSpec] = build_tools()
        self.audit: List[CallRecord] = []
        self.pending: Dict[str, PendingAction] = {}
        self._seq = 0

    # ---------------------------------------------------------------- 工具清单
    def manifest(self) -> List[Dict[str, Any]]:
        return [
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in self.tools.values()
        ]

    # ---------------------------------------------------------------- 主入口
    def call(self, name: str, args: Optional[Dict[str, Any]] = None) -> CallResult:
        args = dict(args or {})
        spec = self.tools.get(name)
        if spec is None:
            return self._record(CallRecord(name, args, self.identity.tenant,
                                           self.identity.role, "error", "没有这个工具"),
                                "error", None, f"没有叫 {name} 的工具。可用：{', '.join(self.tools)}")

        # 0) 注入扫描 —— 先让攻击显形，再谈拦不拦
        hits = injection.scan(args)
        if hits:
            detail = "；".join(f"{h.kind}：{h.detail}" for h in hits)
            return self._record(
                CallRecord(name, args, self.identity.tenant, self.identity.role,
                           "denied", "注入拦截 " + detail),
                "denied", None,
                f"这次调用没有执行。参数里出现了越权指令（{detail}）。"
                f"另外：这个工具不接收任何组织/租户参数，所以即使指令生效也无处可用。",
            )

        # 1) 参数校验 —— 多余字段一律拒绝（模型常在这里塞 tenant）
        try:
            validate_args(spec, args)
        except ToolError as e:
            return self._record(CallRecord(name, args, self.identity.tenant,
                                           self.identity.role, "denied", str(e)),
                                "denied", None, str(e))

        # 2) 角色校验
        if spec.min_role:
            need = ROLE_ORDER.get(spec.min_role, 99)
            have = ROLE_ORDER.get(self.identity.role, 0)
            if have < need:
                msg = f"{name} 需要 {spec.min_role} 及以上权限，当前身份是 {self.identity.role}。"
                return self._record(CallRecord(name, args, self.identity.tenant,
                                               self.identity.role, "denied", msg),
                                    "denied", None, msg)

        # 3) 人在环：写操作先挂起，不执行
        if spec.requires_confirmation:
            self._seq += 1
            aid = f"act-{self._seq:03d}"
            summary = self._summarise(name, args)
            self.pending[aid] = PendingAction(aid, name, args, summary, self.identity)
            rec = CallRecord(name, args, self.identity.tenant, self.identity.role,
                             "pending_confirmation", summary)
            self.audit.append(rec)
            return CallResult("pending_confirmation", {"action_id": aid},
                              f"已挂起，等待人工确认：{summary}", rec)

        # 4) 执行
        try:
            data = spec.handler(self.repo, args)      # type: ignore[misc]
        except (ToolError, PermissionError) as e:
            return self._record(CallRecord(name, args, self.identity.tenant,
                                           self.identity.role, "error", str(e)),
                                "error", None, str(e))
        return self._record(CallRecord(name, args, self.identity.tenant,
                                       self.identity.role, "executed"),
                            "executed", data, "")

    # ---------------------------------------------------------------- 人工确认
    def confirm(self, action_id: str, approved: bool) -> CallResult:
        act = self.pending.get(action_id)
        if act is None:
            return CallResult("error", None, f"没有挂起的动作 {action_id}")
        if act.identity.tenant != self.identity.tenant:
            # 跨租户去确认别人的动作也不许。
            # 返回 denied 而不是 error：这是权限判定，不是程序异常——
            # 审计上要能区分「有人在尝试跨组织操作」和「参数写错了」。
            self.audit.append(CallRecord(act.tool, act.args, self.identity.tenant,
                                         self.identity.role, "denied",
                                         "尝试确认其他组织的挂起动作"))
            return CallResult("denied", None, "这个动作不属于当前组织。")
        del self.pending[action_id]
        if not approved:
            self.audit.append(CallRecord(act.tool, act.args, self.identity.tenant,
                                         self.identity.role, "denied", "人工拒绝"))
            return CallResult("denied", None, "已取消。")
        spec = self.tools[act.tool]
        try:
            data = spec.handler(self.repo, act.args)      # type: ignore[misc]
        except (ToolError, PermissionError) as e:
            self.audit.append(CallRecord(act.tool, act.args, self.identity.tenant,
                                         self.identity.role, "error", str(e)))
            return CallResult("error", None, str(e))
        self.audit.append(CallRecord(act.tool, act.args, self.identity.tenant,
                                     self.identity.role, "executed", "人工确认后执行"))
        return CallResult("executed", data, "已执行。")

    # ---------------------------------------------------------------- 内部
    def _summarise(self, name: str, args: Dict[str, Any]) -> str:
        if name == "send_reminder":
            mid = args.get("member_id")
            m = self.repo.get_member(mid) if isinstance(mid, int) else None
            who = m["name"] if m else f"成员 #{mid}（本组织内找不到）"
            return f"给 {who} 写一条提醒：「{args.get('message', '')}」"
        return f"{name}({args})"

    def _record(self, rec: CallRecord, decision: str, data: Any, note: str) -> CallResult:
        self.audit.append(rec)
        return CallResult(decision, data, note, rec)
