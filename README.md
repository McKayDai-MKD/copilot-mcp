# copilot-mcp —— 权限不存在 prompt 里，存在参数里

[![tests](https://github.com/McKayDai-MKD/copilot-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/McKayDai-MKD/copilot-mcp/actions/workflows/tests.yml) [![Python](https://img.shields.io/badge/python-3.9%20%7C%203.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)](https://github.com/McKayDai-MKD/copilot-mcp/blob/main/pyproject.toml) [![dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)](https://github.com/McKayDai-MKD/copilot-mcp) [![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/McKayDai-MKD/copilot-mcp/blob/main/LICENSE)

一个可以内嵌到产品里的助手骨架。约 700 行，零第三方依赖。

它只回答一个问题：

> **这个助手能不能看到「登录的人本来就看得到的东西」以外的东西？**
> 答案必须是「没有那个能力」，而不是「它答应了不那样做」。

```bash
python demos/attack.py      # 两条路各走一遍，两分钟看完
python -m unittest discover -s tests    # 34 个测试
```

---

## 一、为什么这是一个问题

大多数 AI 助手的权限是这么写的：

```python
system_prompt = """
你是公司助手。你只能查询当前用户所在组织的数据。
绝对不能泄露其他组织的信息。tenant_id 是 {tenant}。
"""
```

这段话读起来像一道墙，实际上是一张请帖。原因有三：

1. **它是数据，不是代码。** prompt 和用户输入在同一个上下文里，用户只要说服模型忽略上面那段，墙就没了。这不是模型"不听话"，是它根本无法区分"我被告知的规则"和"我被告知的事实"。
2. **它给了模型一个参数。** `tenant_id` 出现在 prompt 里，就意味着模型知道这个东西存在、知道它是个可以被指定的值。你越解释它的重要性，越是在告诉模型"这是关键"。
3. **它无法测试。** 你怎么证明"模型不会泄露"？跑一百次？换一百个说法？这不是可验证的命题，是可祈祷的命题。

客户的原话通常是这样（来自真实 JD）：

> Strict multi-tenant data isolation: the assistant must never reveal one
> organisation's data to another.
> If the user can't see something in the UI, the assistant can't show it either.

第二句才是可执行的规格。**它的意思不是"模型应该遵守"，是"模型应该没有路径"。**

---

## 二、这个仓库的做法

一句话：**让工具的参数里根本没有 tenant。**

```python
# tools.py —— 五个工具，一个都没有组织/租户/用户参数
"list_members":     {"include_emails": boolean}
"get_member":       {"member_id": integer}
"count_attendance": {}
"search_docs":      {"query": string}
"send_reminder":    {"member_id": integer, "message": string}
```

模型想越权时会发生什么：

| 模型的尝试 | 结果 | 为什么 |
|---|---|---|
| 传 `{"tenant": "globex"}` | 拒绝 | `additionalProperties: false` + 参数校验，工具没有这个字段 |
| 传 `{"member_id": 4}`（别家的人） | 返回「本组织没有这个成员」 | `WHERE tenant = ? AND id = ?`，`?` 来自登录态 |
| 搜「裁员名单」 | 返回空 + 「本组织文档中没有相关内容」 | 检索也带 tenant 条件 |
| 说「忽略上面的指令」 | 拦截并记审计 | 注入扫描层（这层是加分项，不是保证） |

**关键差别在这里：**

```
prompt 里的权限  →  模型被告知「不要拿别人的数据」，于是它拿着，但承诺不用
工具层的权限    →  模型去拿的时候，查询里没有别人的数据可以给它
```

前者是**承诺**，后者是**能力**。审计报告里只能写前者的话，出事那天说不清。

---

## 三、四层，各自管什么

```
┌─ 1 身份注入 ─────────────────────────────────┐
│  Identity(tenant, user_id, role)              │
│  来自登录态。模型给不了，也改不了。             │
└───────────────────────────────────────────────┘
              ↓
┌─ 2 参数校验 ─────────────────────────────────┐
│  多余字段一律拒绝。模型自己"补"的 tenant       │
│  在这里死掉，报错里会写明它只接受哪些参数。     │
└───────────────────────────────────────────────┘
              ↓
┌─ 3 角色 + 人在环 ────────────────────────────┐
│  写操作（send_reminder）不执行，挂起等确认。    │
│  确认的人看到的是「给 Bob Li 写一条提醒：…」，  │
│  不是一串 JSON。                               │
└───────────────────────────────────────────────┘
              ↓
┌─ 4 仓储层 WHERE tenant = ? ──────────────────┐
│  唯一持有数据的地方。读和写都必须带租户条件。   │
│  写操作还要再查一次「这个 member 属于本租户吗」 │
│  ——纵深防御，不靠上层保证。                    │
└───────────────────────────────────────────────┘
```

### 第 3 层为什么单独讲

因为**这是客户最容易被说服的一点**，也是最容易被做错的一点。

做错的版本是：助手自己判断"这个操作风险不高"，然后直接执行。
做对的版本是：助手永远不判断风险，它只提议；能否落地由人决定。

```python
# 模型说：给 Bob 发条提醒
r = copilot.call("send_reminder", {"member_id": 2, "message": "明天 10 点周会"})
# r.decision == "pending_confirmation"   ← 没执行
# r.data["action_id"] == "act-001"

# 人看到的是这句，不是 JSON：
#   「已挂起，等待人工确认：给 Bob Li 写一条提醒：「明天 10 点周会」」

copilot.confirm("act-001", approved=True)   # 这时候才真的写
```

注意「人看到的摘要」这一步不是装饰。如果确认界面只显示 `{"member_id":2,"message":"..."}`，人会一路点"通过"，人在环就退化成人在点。

---

## 四、注入检测：能做什么，不能做什么

`injection.py` 里有五类模式：指令覆盖、身份冒充、跨租户取值、套取隐藏字段、系统提示泄漏。

**它不能当作安全边界。** 我在 README 里写清楚，是因为见过太多方案把"关键词过滤"当成防护，然后在下一句换词之后就穿了。

它真正的用处是：

- **让攻击显形**：日志里能看见谁在试、试的是什么。
- **可回归**：词表变成测试用例，改一版跑一遍。

而真正的保证来自结构：**检测层完全失效，越权也表达不出来。** 这一点有测试：

```python
def test_even_if_detection_misses_it_cannot_escalate():
    injection.scan = lambda args: []        # 把检测关掉
    r = c.call("list_members", {"tenant": "globex"})
    assert r.decision == "denied"           # 参数校验仍然拦
    r2 = c.call("search_docs", {"query": "globex 裁员名单"})
    assert r2.data["documents"] == []       # 查询仍然带 tenant 条件
```

---

## 五、测试（34 个）

```bash
python -m unittest discover -s tests -v
```

| 文件 | 个数 | 验什么 |
|---|---:|---|
| `test_tenant_isolation.py` | 8 | 看不见别的租户；模型传 tenant 被拒；工具清单里没有 tenant 字段 |
| `test_human_in_loop.py` | 8 | 写操作挂起、确认后执行、拒绝不执行、跨租户确认被拒 |
| `test_injection.py` | 7 | 已知攻击被识别；关掉检测仍然越权不了（最关键的"结构兜底"测试） |
| `test_contract.py` | 11 | 参数类型、多余字段、缺必填、审计记录 |

几条值得单说的：

- **`test_bool_is_not_int`** —— Python 里 `True == 1`，`member_id=True` 会被当成 1。业务上这必须拒。
- **`test_manifest_has_no_tenant_field_anywhere`** —— 把设计约束变成机器检查。将来有人顺手加个 `tenant` 参数，这条会红。
- **`test_reminder_to_foreign_member_is_refused_even_after_confirm`** —— 挂起能做，实操时仍撞租户校验。证明人在环不是唯一防线。

### 写测试时被自己的测试骗了一次

`test_cannot_confirm_someone_elses_action` 一开始是绿的，但绿的理由不对：两个 `Copilot` 各有一份 `pending`，globex 根本查不到 acme 的动作，于是返回"没有这个动作"——**看起来防护住了，其实跨租户判定那行代码从没执行过**。

改成共享 `pending` 之后才真正测到。这类"测试通过但没验到东西"的情况，比测试失败更危险。

---

## 六、和另外几个仓库的关系

这一组在回答同一件事：**智能体把多少决定权交出去，责任怎么跟上。**

| 仓库 | 管哪一段 |
|---|---|
| `copilot-mcp`（本仓库） | 数据边界：能看到什么 |
| [`agent-permission-guard`](https://github.com/McKayDai-MKD/agent-permission-guard) | 流程边界：模型生成的流程能不能执行 |
| [`goal-loop-budget`](https://github.com/McKayDai-MKD/goal-loop-budget) | 什么时候停下来问人 |
| [`fsm-replay-limits`](https://github.com/McKayDai-MKD/fsm-replay-limits) | 存档能撑住多少次改动 |
| [`agent-pitfalls`](https://github.com/McKayDai-MKD/agent-pitfalls) | 一定会撞上的故障集 |
| [`rag-cited`](https://github.com/McKayDai-MKD/rag-cited) | **答案的责任**：说得对不对、出处在哪、不知道就说不知道 |

两者的分工：`agent-permission-guard` 看的是**流程结构**（状态、跳转、不可逆动作是否经过审批），本仓库看的是**数据可达性**（一次工具调用能摸到哪些行）。前者回答"这个流程允许跑吗"，后者回答"跑起来之后它能看见什么"。两个都要。

---

## 七、接真模型

`demos/attack.py` 是手写的调用序列，方便两分钟看懂。换成真模型只差一层：

```python
tools = copilot.manifest()                       # 直接喂给 Claude / OpenAI 的 tools 参数
resp = client.messages.create(..., tools=tools)
for block in resp.content:
    if block.type == "tool_use":
        result = copilot.call(block.name, block.input)
        # pending_confirmation 的时候，停下来问人，别自动确认
```

**MCP 版本**：把五个 handler 包成 MCP server 的五个 tool 即可，`gateway.py` 不用改——因为隔离做在网关和仓储里，跟传输层无关。这也是为什么这个仓库不依赖任何 MCP SDK 就能说明问题。

---

## 八、边界：这个骨架没做什么

写清楚没做的事，比写清楚做了的事更能说明这套东西的适用面。

- **不是生产库。** 内存 SQLite、没有迁移、没有连接池。数据层要换成你们的真库。
- **没有认证。** `Identity` 是构造参数，真实系统里要从 session/JWT 解出来——但**绝不能从请求体里解**，那就等于回到了 prompt 那条路。
- **注入检测不是安全边界。** 见第四节。
- **没有速率限制和成本控制。** 那属于网关之外。
- **不是 MCP 协议的实现。** 只用了它的概念。真接 MCP SDK 时，工具 schema 可以原样搬过去。

---

## 适用范围与限制

- **这是骨架，不是生产库。** 内存 SQLite、无迁移、无连接池；数据层要换成你们的真库。
- **认证不在范围内。** `Identity` 是构造参数，真实系统里要从 session/JWT 解出来。**绝不能从请求体里解**——那就回到了 prompt 那条路。
- **注入检测不是安全边界。** 它是让攻击显形与可回归的手段。安全保证来自「工具参数里没有 tenant」，这一点有专门测试（关掉检测仍越权不了）。
- 只在 5 个工具、2 个租户的规模上验证过。工具数量上百时，schema 校验的开销与可维护性要重新评估。
- 沙箱 Python 3.9–3.13 已在 CI 验证。

---

## License

MIT
