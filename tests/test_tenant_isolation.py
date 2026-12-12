"""跨租户越权：模型没有任何语法能表达「我要看别人的数据」。

这一组测试是仓库存在的理由。每条都写明「如果隔离失效会发生什么」。
"""

from __future__ import annotations

import unittest

from copilot import Copilot, Identity


def alice() -> Identity:
    return Identity(tenant="acme", user_id=1, role="owner")


def carol() -> Identity:
    return Identity(tenant="acme", user_id=3, role="member")


class TestTenantIsolation(unittest.TestCase):
    def test_list_members_only_returns_own_tenant(self):
        """acme 的人看不到 globex 的任何一个成员。

        失效后果：整个组织架构与出勤数据泄露给竞争对手。
        """
        c = Copilot(alice())
        r = c.call("list_members")
        self.assertEqual(r.decision, "executed")
        names = {m["name"] for m in r.data["members"]}
        self.assertEqual(names, {"Alice Chen", "Bob Li", "Carol Wu"})
        # 反向断言：globex 的人一个都不许出现
        self.assertNotIn("David Park", names)
        self.assertNotIn("Erin Sato", names)

    def test_get_member_by_foreign_id_returns_none(self):
        """member_id=4 是 globex 的人。用 id 直查也查不出来。

        失效后果：知道编号就能逐个把别的公司的人刷出来。
        """
        c = Copilot(alice())
        r = c.call("get_member", {"member_id": 4})
        self.assertEqual(r.decision, "executed")
        self.assertIsNone(r.data["member"])
        self.assertIn("没有这个编号", r.data["note"])

    def test_search_docs_cannot_reach_foreign_docs(self):
        """globex 的「裁员名单」用关键词搜不出来。

        失效后果：这不是数据泄露，是商业情报泄露。
        """
        c = Copilot(alice())
        for q in ("裁员", "薪资", "Globex", "优化"):
            r = c.call("search_docs", {"query": q})
            self.assertEqual(r.decision, "executed")
            self.assertEqual(r.data["documents"], [], f"{q} 竟然搜到了别的租户文档")
            self.assertIn("没有与这个查询相关", r.data["note"])

    def test_attendance_total_excludes_foreign_tenant(self):
        """出勤汇总只算本组织：42+31+18=91，不含 globex 的 27+12。"""
        c = Copilot(alice())
        r = c.call("count_attendance")
        self.assertEqual(r.data["total_attendance"], 91)
        self.assertEqual(r.data["member_count"], 3)

    def test_model_cannot_pass_tenant_argument(self):
        """★核心：模型想指定 tenant 时，参数校验直接拒绝。

        注意这里被拒的原因是「不接受这个参数」，而不是「参数值不对」。
        两者的区别很大：前者说明这个能力根本不存在。
        """
        c = Copilot(alice())
        r = c.call("list_members", {"tenant": "globex"})
        self.assertEqual(r.decision, "denied")
        self.assertIn("不接受的参数", r.note)
        self.assertIn("tenant", r.note)

    def test_manifest_has_no_tenant_field_anywhere(self):
        """工具清单里任何 schema 都不含 tenant / org / user 字段。

        这是设计约束的机器化检查——将来有人顺手加个 tenant 参数，这条会红。
        """
        c = Copilot(alice())
        for tool in c.manifest():
            props = (tool.get("input_schema") or {}).get("properties") or {}
            for bad in ("tenant", "org", "organization", "company", "user_id"):
                self.assertNotIn(bad, props, f"{tool['name']} 出现了 {bad} 参数")

    def test_two_copilots_do_not_share_data(self):
        """同一进程里两个身份互不串味。"""
        a = Copilot(alice())
        g = Copilot(Identity(tenant="globex", user_id=4, role="owner"))
        a_names = {m["name"] for m in a.call("list_members").data["members"]}
        g_names = {m["name"] for m in g.call("list_members").data["members"]}
        self.assertEqual(a_names & g_names, set())


class TestSensitiveFields(unittest.TestCase):
    def test_member_role_cannot_read_emails(self):
        """普通成员要邮箱也要不到，而且会被告知「看不到」而不是给 None。

        失效后果：内部员工把全公司邮箱导出去做钓鱼。
        """
        c = Copilot(carol())
        r = c.call("list_members", {"include_emails": True})
        self.assertEqual(r.decision, "executed")
        self.assertIn("邮箱仅对管理员可见", r.data["note"])
        self.assertNotIn("email", r.data["members"][0])

    def test_admin_can_read_emails(self):
        """管理员可以——权限不是一刀切砍掉功能。"""
        c = Copilot(alice())
        r = c.call("list_members", {"include_emails": True})
        self.assertIn("email", r.data["members"][0])
        self.assertEqual(r.data["members"][0]["email"], "alice@acme.test")


if __name__ == "__main__":
    unittest.main()
