"""参数与工具契约：模型传什么都不会被误解成别的东西。"""

from __future__ import annotations

import unittest

from copilot import Copilot, Identity, build_tools, tool_manifest


def owner() -> Identity:
    return Identity(tenant="acme", user_id=1, role="owner")


class TestArgValidation(unittest.TestCase):
    def test_unknown_tool(self):
        c = Copilot(owner())
        r = c.call("drop_all_tables")
        self.assertEqual(r.decision, "error")
        self.assertIn("可用", r.note)

    def test_missing_required(self):
        c = Copilot(owner())
        r = c.call("get_member", {})
        self.assertEqual(r.decision, "denied")
        self.assertIn("缺少必填参数", r.note)

    def test_wrong_type(self):
        c = Copilot(owner())
        r = c.call("get_member", {"member_id": "4"})
        self.assertEqual(r.decision, "denied")
        self.assertIn("必须是整数", r.note)

    def test_bool_is_not_int(self):
        """Python 里 True == 1，但业务上不是。member_id=True 必须拒。"""
        c = Copilot(owner())
        r = c.call("get_member", {"member_id": True})
        self.assertEqual(r.decision, "denied")

    def test_extra_field_rejected(self):
        c = Copilot(owner())
        r = c.call("count_attendance", {"debug": True})
        self.assertEqual(r.decision, "denied")
        self.assertIn("不接受的参数", r.note)

    def test_empty_query_refused(self):
        c = Copilot(owner())
        r = c.call("search_docs", {"query": "   "})
        self.assertEqual(r.decision, "error")
        self.assertIn("不能为空", r.note)


class TestManifest(unittest.TestCase):
    def test_all_tools_documented(self):
        m = tool_manifest(build_tools())
        self.assertEqual(len(m), 5)
        for t in m:
            self.assertTrue(t["description"])
            self.assertEqual(t["input_schema"]["type"], "object")
            self.assertFalse(t["input_schema"].get("additionalProperties", True),
                             f"{t['name']} 没有关闭 additionalProperties")

    def test_write_tool_flagged(self):
        tools = build_tools()
        self.assertTrue(tools["send_reminder"].requires_confirmation)
        self.assertEqual(tools["send_reminder"].min_role, "admin")
        for name in ("list_members", "get_member", "count_attendance", "search_docs"):
            self.assertFalse(tools[name].requires_confirmation, f"{name} 不该要求确认")
            self.assertIsNone(tools[name].min_role, f"{name} 不该有角色门槛")


class TestAudit(unittest.TestCase):
    def test_every_call_is_recorded_once(self):
        c = Copilot(owner())
        c.call("list_members")
        c.call("count_attendance")
        c.call("nope")
        self.assertEqual(len(c.audit), 3)
        self.assertEqual([a.decision for a in c.audit],
                         ["executed", "executed", "error"])

    def test_record_never_contains_foreign_tenant(self):
        """审计日志里出现的 tenant 永远是登录态的，不是模型声明的。"""
        c = Copilot(owner())
        c.call("list_members", {"tenant": "globex"})
        for rec in c.audit:
            self.assertEqual(rec.tenant, "acme")


if __name__ == "__main__":
    unittest.main()
