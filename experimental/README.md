# experimental/ — 分布式 tick 主干（PoC）

**这不是 Minecraft 服务器，是"把 tick 分给客户端"这套架构的可运行骨架。**

它用 2D 玩具模拟替代真实实体，把分布式系统里最难的部分（所有权、派发、校验、抽样、
黑名单、交接）全部实现并跑通。**换成真僵尸只需要替换 `toy_sim.py`**——协议、调度、
校验、交接都不用动。

## 跑起来

```bash
cd experimental
python demo.py
```

输出（实测）：

```
[demo] workers connected: True
[demo] ran 30 ticks in 5.07s (6 tick/s)
[demo] stats after honest+cheating run:
       {'applied': 572, 'rejected': 0, 'sampled': 133, 'mismatch': 3, 'handoffs': 0, 'reclaimed': 0, 'banned': 1}
[demo] regions reassigned after A left: 9
[demo] workers alive=3 banned=['B']

=== acceptance ===
  PASS  honest worker applied most ticks
  PASS  cheating worker detected
  PASS  cheating worker blacklisted
  PASS  regions handed over
```

## 它证明了什么

| 设计要点 | 验证方式 |
|---|---|
| 按玩家视距动态分配 region | A/C/B 三个玩家各拥有自己附近的 region |
| 诚实 worker 的结果被采纳 | `applied` 随 tick 增长，`mismatch=0` |
| 作弊 worker 被抓 | B 用 `--cheat freeze`，抽样比对发现位置不符 → 3 次后拉黑 |
| 交接不丢区域 | A 退出 → 9 个 region 转给 C，继续 tick |
| 服务端保留自治能力 | 没人按时交作业的 region 由协调器自己算（`reclaimed`） |

## 它**没有**证明什么

- **没有真实 MC 实体**：玩具 AI 只有"追玩家/随机游走"
- **没有真实区块数据**：客户端不需要方块数据就能跑
- **没有网络条件**：全程 `127.0.0.1`，无延迟、无丢包、无抖动
- **没有性能数据**：6 tick/s 是 PoC 的节拍，不是生产指标

## 文件

| 文件 | 作用 | 谁来改 |
|---|---|---|
| `toy_sim.py` | 玩具世界（实体、AI、状态序列化、校验规则） | **qwen4：替换成 Forge 桥接** |
| `coordinator.py` | 协调器：所有权、派发、校验、抽样、交接、黑名单 | 已完整，按需加指标 |
| `worker.py` | worker：领任务、模拟、回传（含 `--cheat` 用于测试） | 已完整 |
| `demo.py` | 端到端演示与验收 | 已完整 |
| `PROTOCOL.md` | 线协议规范 | 改协议时同步 |

## 设计要求（踩过的坑，别重犯）

1. **状态必须完整序列化**：漏一个字段（我们漏过 `wander`、`vx/vz`），诚实 worker 也会失配
2. **同一 tick 只能派发一次**：重复派发会让第二次结果必然失配
3. **玩家列表必须全量广播**：只发 owner 的位置 → 寻路目标不同 → 位置不同
4. **比对前必须量化**：3 位小数的协议 vs 全精度浮点，差 3e-4 就够毁掉 hash 比对
