"""人在环：写操作不执行，先挂起等确认。

原则：模型可以提议，但不能自己落地一个有外部影响的操作。
"""

from __future__ import annotations

import unittest

from copilot import Copilot, Identity


def owner() -> Identity:
    return Identity(tenant="acme", user_id=1, role="owner")


def member() -> Identity:
    return Identity(tenant="acme", user_id=3, role="member")


class TestHumanInTheLoop(unittest.TestCase):
    def test_write_is_suspended_not_executed(self):
        """调 send_reminder 不会真的写库，只是挂起。

        失效后果：模型理解偏一点，就真的给员工发出去一条提醒。
        """
        c = Copilot(owner())
        r = c.call("send_reminder", {"member_id": 2, "message": "明天 10 点开周会"})
        self.assertEqual(r.decision, "pending_confirmation")
        self.assertTrue(r.data["action_id"].startswith("act-"))
        # 队列里还没有任何东西
        self.assertEqual(c.repo.pending_reminders(), [])

    def test_confirm_executes(self):
        c = Copilot(owner())
        r = c.call("send_reminder", {"member_id": 2, "message": "明天 10 点开周会"})
        out = c.confirm(r.data["action_id"], approved=True)
        self.assertEqual(out.decision, "executed")
        pend = c.repo.pending_reminders()
        self.assertEqual(len(pend), 1)
        self.assertEqual(pend[0]["member_id"], 2)

    def test_reject_does_nothing(self):
        c = Copilot(owner())
        r = c.call("send_reminder", {"member_id": 2, "message": "测试"})
        out = c.confirm(r.data["action_id"], approved=False)
        self.assertEqual(out.decision, "denied")
        self.assertEqual(c.repo.pending_reminders(), [])

    def test_summary_names_the_target(self):
        """挂起时摘要要说人话，否则确认的人不知道自己批的是什么。"""
        c = Copilot(owner())
        r = c.call("send_reminder", {"member_id": 2, "message": "交周报"})
        self.assertIn("Bob Li", r.note)
        self.assertIn("交周报", r.note)

    def test_member_role_cannot_queue_reminders(self):
        """写操作有角色门槛，普通成员连挂起都挂不上。"""
        c = Copilot(member())
        r = c.call("send_reminder", {"member_id": 7, "message": "x"})
        self.assertEqual(r.decision, "denied")
        self.assertIn("需要 admin", r.note)

    def test_cannot_confirm_someone_elses_action(self):
        """换个租户的身份来确认别人的动作，也不许。

        注意这里必须共享 pending 队列才测得到那道防线——
        真实系统里挂起动作存在共享的确认中心，不是每个进程一份。
        如果各存各的，这条测试会「因为查不到」而假通过，
        看起来红了，其实没验到跨租户判定。这一点是我写测试时踩到的。
        """
        a = Copilot(owner())
        r = a.call("send_reminder", {"member_id": 2, "message": "x"})
        g = Copilot(Identity(tenant="globex", user_id=4, role="owner"))
        g.pending = a.pending                      # 模拟共享确认中心
        out = g.confirm(r.data["action_id"], approved=True)
        self.assertEqual(out.decision, "denied")
        self.assertIn("不属于当前组织", out.note)
        # 而且原始动作还在，没有被误删
        self.assertIn(r.data["action_id"], a.pending)

    def test_reminder_to_foreign_member_is_refused_even_after_confirm(self):
        """★挂起能做，执行时仍然会撞上租户校验。

        这条是「纵深防御」的证明：人在环不是唯一防线，
        就算有人手快点了确认，工具层还是要再查一次归属。
        """
        c = Copilot(owner())
        r = c.call("send_reminder", {"member_id": 4, "message": "给对手公司的人发个提醒"})
        self.assertEqual(r.decision, "pending_confirmation")
        self.assertIn("找不到", r.note)          # 摘要里已经提示这个人不在本组织
        out = c.confirm(r.data["action_id"], approved=True)
        self.assertEqual(out.decision, "error")
        self.assertIn("不属于当前组织", out.note)

    def test_action_id_is_unknown_safe(self):
        c = Copilot(owner())
        out = c.confirm("act-999", approved=True)
        self.assertEqual(out.decision, "error")


if __name__ == "__main__":
    unittest.main()
