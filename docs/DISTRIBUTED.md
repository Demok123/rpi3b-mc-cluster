# 分布式计算：实现逻辑与客户端配置

**结论先说**：Minecraft 1.12.2 里**运行时的 tick 循环不能分布**（实体 AI、红石、碰撞、掉落物必须在权威服务端做，原版协议不允许客户端代算）。
**可以分布的是「世界生成」**——它是纯函数：给定 seed + 区块坐标，输出永远一样。所以把生成任务拆给空闲的机器，生成完把 region 文件传回来合并。

本仓库已经把这套跑通了（不是设计稿）。

---

## 1. 能分布 / 不能分布

| 工作负载 | 能否分布 | 原因 |
|----------|----------|------|
| 地形 / 结构生成 | ✅ **能** | 确定性函数，同样的 seed 在谁的机器上跑结果都一样 |
| 光照计算 | ✅ 能（含在生成里） | 同上 |
| 实体 AI / 怪物寻路 | ❌ **不能** | 必须是唯一权威，否则不同步、可作弊 |
| 红石 / 方块更新 | ❌ 不能 | 同上 |
| 玩家移动校验 | ❌ 不能 | 同上 |
| 存档持久化 | ✅ 已经是分布式的 | Pi 只负责存（路线 A） |

一句话：**把「一次性重计算」分出去，把「实时权威状态」留在主机**。

---

## 2. 已实现的架构

```
  Pi（存储 + 调度 + 公网入口）
  ├─ /srv/mc/world/            主存档（唯一真相）
  ├─ /srv/mc/gen/jobs.json     任务队列（pending / leased / done / failed）
  ├─ /srv/mc/gen/out/<job>/    各 worker 上传的 region
  └─ mcpanel :8080
        POST /api/gen/lease      worker 领任务（租约 900s，超时自动回收）
        POST /api/gen/upload     worker 上传 r.<x>.<z>.mca
        POST /api/gen/complete   合并进主存档（**跳过已存在的 region**）
        GET  /api/gen/status     队列统计

  Worker PC（任意台，装 launcher 的那台也行）
  ├─ gen_worker.py --loop
  │    1. lease 一个任务（= 一个 region = 32×32 区块）
  │    2. 把 spawn 改成该 region 中心（patch level.dat 里的 SpawnX/SpawnZ）
  │    3. 起 Forge 服务端 → 它在 spawn 周围生成区块 → 优雅 stop
  │    4. 上传 r.<x>.<z>.mca
  │    5. 通知合并
  └─ 结束后 Pi 上的 region 文件就是最终地形
```

### 为什么用「改 spawn」而不是装 mod

1.12.2 没有原版预生成命令，社区方案（Chunk Pregenerator 等）都得给**每台 worker** 装 mod。
而服务端启动时本来就会生成 spawn 周围一大片区块——把 spawn 指到目标 region 中心，等价于"生成这个 region"，**零 mod**，而且用的就是主服同一套 worldgen（同 jar、同 seed）。

### 实测数据（本机，i9-13980HX + JRE8）

| 指标 | 数值 |
|------|------|
| 单 region 产出 | 1024 区块，**2.6 MB** `.mca` |
| 单 region 耗时 | **~15 秒**（启动 10.9s + 生成 8s + 存档退出） |
| 吞吐 | **~68 区块/秒/worker** |
| 5×5 region（160×160 区块） | 25 个任务，**~6 分钟**单机 |
| 并行性 | 线性——N 台 worker ≈ N 倍吞吐 |
| Pi 侧开销 | 只做文件拷贝，<1% CPU |

> 注意：生成开销的大头是**启动服务端**（10.9s），不是地形计算本身。所以任务粒度别拆太小，按 region 走最划算。

---

## 3. 怎么加一台新 worker（客户端配置）

### 前置

- Windows / Linux 均可，能跑 Java 8
- 硬盘 ≥ 2 GB 空闲（存暂时世界副本）
- 能访问 Pi 的 SSH（同一网段或 tailnet）

### 步骤

```powershell
# 1. 复制 launcher 目录（含 jre8/ 和 server/）
#    在新机器上执行，路径自定
#    server/ 里必须有 forge-1.12.2-14.23.5.2859.jar 与 libraries/

# 2. 复制 config.json，改三个字段：
#    "pi_host":   "192.168.10.2"        ← 或 tailnet IP 100.68.210.10
#    "agent_token": "<从 Pi 读>"          ← 在 Pi 上跑 mcpanel show-agent-token
#    "java":      "<本机 jre8 绝对路径>"
#    （可选）"gen_panel_port": 18081     ← 本机隧道端口，别和 launcher 的 18080 撞

# 3. 先同步一次世界（拉到本地，保证 seed 一致）
python launcher.py --sync-only        # 或直接跑一次 launcher 然后 Ctrl+C

# 4. 开始领任务
python gen_worker.py --loop --name <机器名>
```

### 在 Pi 上下任务

```bash
# 生成 region 范围 [rx0,rz0] ~ [rx1,rz1]（1 region = 32×32 区块）
curl -b cookie -X POST -H 'Content-Type: application/json' \
  -d '{"r0":[-2,-2],"r1":[2,2]}' http://127.0.0.1:8080/api/gen/jobs

# 看进度
curl -b cookie http://127.0.0.1:8080/api/gen/status
# {"total":26,"counts":{"done":25,"pending":1}}
```

---

## 4. 安全约束（已经在代码里）

| 约束 | 实现 |
|------|------|
| **不覆盖已有区块** | `gen_complete` 遇到已存在的 `r.x.z.mca` 直接 skip，记入 `skipped` |
| **服务器在跑时不合并** | 心跳 `age_s < 60 && status == running` 时拒绝合并（避免主服内存里的旧区块盖掉新文件） |
| **seed 必须一致** | worker 从主存档复制 `level.dat`，只改 SpawnX/SpawnZ，不动 seed |
| **任务不会永久卡住** | 租约 900s，超时自动回到 pending |
| **文件名校验** | 只接受 `r.<int>.<int>.mca`，路径不可穿越 |

---

## 5. 什么时候值得用

- **值得**：想开 5000+ 区块的大世界、朋友会到处跑、又不想让他们跑图时卡
- **不值得**：就 2-4 个人在出生点附近玩——预生成一次 160×160 区块（6 分钟）就够了，再多是浪费

---

## 6. 目前**没有**做（诚实清单）

1. **多 worker 同时跑没测过**（协议支持并发租约，但只实测过单 worker）。并发时两个 worker 可能领到相邻 region，互不干扰，理论上安全。
2. **进度条 UI**：只在 API 里有 `counts`，面板上还没画。
3. **失败重试策略**：失败的 job 停在 `failed`，需要手动重新建任务。
4. **region 合并的原子性**：当前是逐个 `copy`，中途断电可能出现半合并（但因为是 skip-existing，重跑即可补齐）。
