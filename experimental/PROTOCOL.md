# 分布式 tick 协议（PoC v0.1）

传输：**TCP + 换行分隔 JSON**（一行一条消息）。生产实现应换二进制（Netty/FlatBuffers），
但字段语义不变，`coordinator.py` / `worker.py` 就是可执行的规范。

## 消息

### C → S `hello`
```json
{"t": "hello", "name": "A"}
```
`name` 是 worker 标识，协调器用它做黑名单与区域所有权。

### S → C `welcome`
```json
{"t": "welcome", "id": "A"}
```

### S → C `assign`
一次派发 = **一个 region × 一个 tick**。
```json
{
  "t": "assign",
  "tick": 1234,
  "region": [0, 1],
  "entities": [{"id": 22, "kind": "zombie", "x": 5.478, "z": 32.96,
                "hp": 20.0, "wander": 12, "vx": 0.31, "vz": -0.95}],
  "players": [[0.0, 0.0], [16.0, 16.0]],
  "seed": 1234,
  "handoff": false
}
```

**约束**：
- `entities` 必须是该 region 的**完整可继续模拟的状态**（漏一个字段，客户端和校验器就会分叉）
- `players` 必须是**全部在线玩家**（只发 owner 的位置会让寻路目标不一致）
- `seed` 用于该 tick 的 RNG 派生（PoC 里直接等于 tick）
- `handoff=true` 表示这个 region 刚换主人，客户端应丢弃自己的旧副本

### C → S `result`
```json
{
  "t": "result",
  "tick": 1234,
  "region": [0, 1],
  "entities": [ ... 同上结构 ... ],
  "hash": "sha256(canonical state)"
}
```

**约束**：
- `tick` 必须等于收到的 `assign.tick`，协调器**丢弃过期结果**
- 只能包含 `assign` 里给过它的实体（新增实体 = 违规）

## 协调器的处理顺序（每个 tick）

```
1. 规划所有权：对每个被玩家视距覆盖的 region，选最近的玩家
2. 快照玩家列表（本 tick 所有校验都用这一份）
3. 每个 owned region 只派发一次（同一 tick 重复派发会让第二次结果必然失配）
4. 收结果，超时 120ms
5. 校验：tick 匹配 → 实体存在 → 硬约束（速度上限、血量范围、世界边界）
6. 抽样（每 4 个 tick）：用同一份输入自己重算，量化到协议精度后比对 hash
7. 不一致 → suspicious+1；累计 3 次 → 拉黑 + 收回它的所有 region
8. 没交作业的 region → 协调器自己算（reclaim）
```

## 为什么必须先量化再比对

协议用 3 位小数传坐标。协调器内部是全精度浮点，**两边各自 step 一次会产生 ~3e-4 的差**，
再按 2 位小数取 hash 就会随机落在舍入边界两侧 → 诚实 worker 被判作弊。

规则：**谁进入模拟，谁就先量化**。协调器在 spawn、应用结果、自己补算、抽样比对前，
全部调用 `toy_sim.quantize()`。

## 已知未定义（生产前必须补）

| 项 | 现状 | 需要 |
|---|---|---|
| 实体跨 region 迁移 | 玩具模拟用反弹把实体关在 region 内 | 真实 MC 必须定义迁移协议（含 AI 状态） |
| 玩家移动 | 外部注入的静态坐标 | 玩家位置来自真实连接，每 tick 变化 |
| 区块数据 | 无 | 真实实现要下发方块数据，或让客户端本地生成 |
| 加密/认证 | 无 | worker 身份 + 消息签名 |
| 断线重连 | 无 | 重连后重新领租/全量同步 |
| 时钟 | 协调器单方推进 | 需要 tick 号对齐与漂移处理 |
