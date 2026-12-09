# 01 · 任务卡

顺序不能跳。每完成一张卡，在 `HANDOFF-RESULT.md` 里写 3 行：改了什么 / 验证命令 / 输出摘要。

---

## T1 · P0 · 确认环境（10 分钟）

**目标**：证明你能跑通现有骨架。

**步骤**：
```bash
cd rpi3b-mc-server/experimental
python demo.py
```

**验证（贴进报告）**：
- 输出里 4 个 `PASS`
- `stats` 那一行（`applied / sampled / mismatch / banned`）

**失败处理**：`ModuleNotFoundError` → 你在错误的目录跑的，确认 `pwd` 在 `experimental/`。

---

## T2 · P0 · Java 版玩具模拟，和 Python 版算同一个 hash（1–2 天）

**这是整条路线的门槛。** 如果 Java 和 Python 对同一个输入算不出同一个 hash，
那么"客户端算、服务端验"这件事在 MC 上就不可能成立——先证明它能成立。

**产出**：`experimental/java/ToySim.java` + `ConformanceTest`

**要求**：
1. 完整复刻 `toy_sim.py` 的 `Entity`、`step()`、`canonical()`、`quantize()`
2. 浮点必须一致：`x`/`z` 保留 3 位小数、`hp` 2 位、hash 用 2 位
3. RNG 必须一致：Python 的 `random.Random(seed)` 是 Mersenne Twister，
   Java 的 `java.util.Random` 也是 LCG — **不可能一致**。
   → 所以你要把 RNG 换成**同一套**：建议在两边都用 xorshift64 或 PCG，
   并**同时改掉 Python 侧的 `toy_sim.step()`**（改完必须重跑 `demo.py` 确认还是 4 PASS）
4. 写一个测试：给定固定输入（seed=5、tick=7、同一批实体、同一批玩家），
   Java 和 Python 输出的 hash 必须相同。把两边的 hash 都打印出来。

**验证**：
```
python conformance.py      # 打印 Python 侧 hash
java ToySim                # 打印 Java 侧 hash
```
两者必须完全一致。

**失败处理**：hash 不同 → 先比对**未取 hash 前的原始坐标**（打印 6 位小数），
找出第一个 diff 的实体和 tick，再回到对应字段查。

---

## T3 · P0 · Forge mod 骨架（2–3 天）

**目标**：mod 能连上协调器、收 `assign`、回 `result`。**先不做真实模拟。**

**产出**：`experimental/mod/`（Forge 1.12.2 的 client mod）

**要求**：
1. 用 TCP 连 `coordinator.py`（PoC 阶段不需要加密）
2. 收 `assign` → **原样回显** `entities` → 回 `result`（带 hash）
3. 预期结果：协调器的抽样会判 **mismatch**（因为原样回显 = 实体没动）
   → **这是对的**，说明接线通了，只是还没模拟

**验证**：
- 启动 `coordinator.py`（后台）+ 你的 mod 客户端
- 协调器日志出现 `SAMPLE MISMATCH from <你的名字>`，3 次后 `BLACKLISTED`
- 把这段日志贴进报告

**失败处理**：mod 编译不过 → 先用最简 `ClientTickEvent` 打印一行日志，确认 mod 能加载，
再往回加网络代码。**不要一次写完再调**。

---

## T4 · P1 · 真实僵尸 tick（3–10 天，最难）

**目标**：mod 里让真实僵尸走一步，回传真实坐标，并且**服务端重算能对上**。

**前置调研（先做这个，别急着写）**：
- 客户端拿到的实体是 `EntityZombie`，但 `world` 是 `WorldClient`（`isRemote == true`）
- `EntityLivingBase.onLivingUpdate()` 里 AI 被 `if (!world.isRemote)` 挡住了
- 你的问题：能不能在客户端构造一个 `WorldServer` 副本，把实体放进去跑？

**允许的做法**（按推荐顺序）：
1. 在 mod 里新建一个 `WorldServer`（同 seed、同区块生成器），只加载目标 region 的区块，
   把实体进去 tick —— 这是"影子世界"，不影响渲染
2. 如果 1 走不通：直接调用 `EntityZombie` 的 AI 任务列表（`tasks.onUpdateTasks()`），
   绕过 `isRemote` 判断（用反射或 AccessTransformer）

**验证**：
- 客户端 log 打印僵尸 tick 前后的坐标
- 协调器侧抽样**不再 mismatch**（`mismatch` 停在 0，`applied` 继续涨）
- 连续 100 tick 无 mismatch

**失败处理**：如果两天内跑不出"一个僵尸走一步且服务端认账"，**停手**，写报告说明卡在哪：
- 是拿不到 WorldServer？还是 AI 内部有随机/时间依赖？还是浮点对不上？
- 附上你尝试的两种方案和它们的具体报错

**这条卡住是正常的**——它就是整个项目的技术风险所在。卡住要如实报告，不要硬编一个假结果。

---

## T5 · P2 · 服务端 bridge（2–3 天）

**目标**：真服务端（Forge）里，把 MC 实体 ↔ wire 格式互转，并接上 `coordinator.py` 的抽样。

**要求**：
1. `EntityZombie` → `{id, kind, x, z, hp, ...}`，字段和 `toy_sim.to_wire()` 对齐
2. 回收 `result` 时写回实体
3. 抽样：服务端自己 `step` 一遍再比 hash

**验证**：`mismatch` 为 0，且实体在游戏里**看起来正常**（不抽搐、不穿墙）。

---

## T6 · P2 · 交接验证（1 天）

**目标**：让 owner 断开，验证区域转移后实体行为可接受。

**步骤**：
1. 玩家 A 的 mod 连接，玩家 C 的 mod 连接
2. 关掉 A 的客户端
3. 观察：A 的 region 转给 C，僵尸**停顿一下**后继续（AI 重启是正常的，和原版区块卸载一致）

**验证**：`handoffs` 计数 > 0，且 C 的客户端 log 里没有实体瞬移到地图外。

---

## 报告格式

`HANDOFF-RESULT.md`：

```markdown
## T2 · PASS
- 改了什么：java/ToySim.java 复刻 step/canonical；两边 RNG 统一为 xorshift64
- 验证：`python conformance.py` → hash=a3f1...；`java ToySim` → hash=a3f1...
- 备注：Python 侧 toy_sim.step 的 RNG 我也改了，demo.py 复跑仍 4 PASS

## T4 · BLOCKED
- 现象：构造 WorldServer 时抛 NPE at WorldServer.<init>(...)
- 已试：①用 WorldServer 构造器传 null 的 ISaveHandler ②改用 WorldServerMulti
- 判断：需要正确的 SaveHandler + ChunkProvider，建议大模型给一份最小可用的初始化序列
```

**没跑出命令输出的任务，不要写 PASS。**
