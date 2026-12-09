# RPi3B MC 集群 · 把 Minecraft 的计算赶到别的机器上

一个 1 GB 的树莓派 3B，能不能撑住一个 20 人的 Minecraft 1.12.2 服务器？
直接跑服务端：不能。按我们这套架构：**大概率能，但还没实测**。

> ⚠️ **早期开发（v0.1，最小可玩）**：没有长时间 soak、没有并发压测、没有异常注入。
> 所有"性能数字"都标了【实测】或【估计】，请按标注理解，别当成生产承诺。
> 安全模型见 [docs/RISKS.md](docs/RISKS.md)，**看之前别暴露到公网**。

---

## 中文
*我们下一步是要把运算分散给玩家 这个项目是最小可运行的半成品

### 核心思路：Pi 不参与运算

树莓派 3B 是 4×Cortex-A53 @1.4 GHz + 1 GB 内存。Minecraft 服务端的瓶颈是**单核 tick**（实体 AI、红石、区块生成），
在这块板子上：

- **Paper / Spigot**：社区普遍反馈在 1 GB 的 Pi 3B 上连 1 个玩家都吃力（**我们没亲自 benchmark，这是社区共识，不是我们的测量值**）。
- 我们的做法：**tick 循环跑在玩家/服主的 PC 上**，树莓派只做四件事：
  1. **存档**（世界主副本、备份、版本）
  2. **公网入口**（playit 隧道 + Tailscale）
  3. **运维面板**（Web，HTTPS，可执行控制台命令）
  4. **调度**（给多台 PC 派发区块生成任务）

```
          玩家 ──► lr-errors.tun.ply.gg:25565        （playit，公网，免客户端）
                       │
                       ▼
    ┌──────────────────────────────────────────┐
    │  树莓派 3B（1 GB）—— 只存储 + 转发 + 面板   │
    │  · /srv/mc/world      主存档（84 MB）       │
    │  · /srv/mc-backups    定时备份              │
    │  · mcpanel :8080      运维面板（HTTPS）     │
    │  · playit / tailscale 两条公网入口          │
    └───────────────┬──────────────────────────┘
                    │ 反向 SSH 隧道（PC 主动外连，不碰防火墙）
                    ▼
    ┌──────────────────────────────────────────┐
    │  主机 PC —— 真正的 Forge 1.12.2 服务端      │
    │  · 全部 tick / 实体 / 红石 / 区块生成        │
    │  · launcher.py：起服 + 隧道 + 心跳 + 命令    │
    └──────────────────────────────────────────┘

    额外：任意多台 PC 可以跑 gen_worker.py，并行预生成区块 → 上传 → Pi 验收合并
```

### 关键数字（请严格区分实测与估计）

| 指标 | 数值 | 来源 |
|------|------|------|
| Pi 空载 CPU | **1%** | 【实测】10 秒 `/proc/stat` 采样 |
| Pi 有 1 名玩家在线时 CPU | **3%**（另一次 3.2%） | 【实测】同上。**这只说明 Pi 没在算，不代表 tick 开销** |
| Pi 温度 | 32–35 °C | 【实测】 |
| Pi 内存占用 | 126–134 MB / 954 MB | 【实测】 |
| 面板自身开销 | 0.08% 单核 / 请求；常驻 RSS 28 MB | 【实测】429 请求/3 秒 |
| 单个 region 预生成 | ~15 秒，1024 区块，2.6 MB | 【实测】i9-13980HX + JRE8 |
| 5×5 region（160×160 区块） | ~8 分钟（单 worker） | 【实测】 |
| **20 名玩家** | **未实测** | 【估计】主机是 i9-13980HX / 63 GB；Forge 1.12.2 本身在这个配置上 20 人是常规水平 |

**结论一句话**：Pi 那 3% 是"转发 + 心跳"的成本；真正吃 CPU 的是主机 PC。所以"Pi 能扛 20 人"的准确说法是
**"Pi 不会成为瓶颈；上限取决于你的主机"**。

### 这是什么（功能）

- **反向上线**：主机 PC 主动外连 Pi，**不需要端口转发、不需要 Windows 防火墙规则、不需要公网 IP**
- **两条公网入口**：playit（MC 免客户端）+ Tailscale Funnel（面板 HTTPS，自动证书）
- **运维面板**：环形表/趋势图、服务器启停、**远程控制台**（`op`/`say`/`save-all` 直接执行）、实时日志、世界备份/恢复/上传/清空、模组上传与启停、公网 IP
- **分布式预生成**：任务队列 + 多 worker + **区块结构校验**（不合法直接拒收）+ 已存在区块跳过（不覆盖建筑）
- **电源安全**：关机默认禁用（树莓派没电源键），重启走可取消的 systemd 定时器

### 仓库结构

```
panel/         mcpanel.py（单文件面板，stdlib）+ region_verify.py（Anvil 校验器）
launcher/      launcher.py（主机端守护）+ gen_worker.py（分布式生成 worker）
packaging/     build-worker-bundle.ps1（打 worker 部署包）+ README-WORKER.md
deploy/        systemd 单元（mcpanel / mc-tailnet）
docs/          ARCHITECTURE · DISTRIBUTED · RISKS · RESOURCE_BUDGET
handoff/       实操交接包：run.sh / push.sh / health.sh / mcstatus.py / tunnel-selftest.ps1
```

### 快速开始

```bash
# Pi 侧（Debian 13 / DietPi，已装 python3 + tailscale + playit）
sudo install -m 700 panel/mcpanel.py        /usr/local/sbin/mcpanel
sudo install -m 644 panel/region_verify.py  /usr/local/sbin/region_verify.py
sudo install -m 644 deploy/mcpanel.service  /etc/systemd/system/mcpanel.service
sudo mcpanel init                      # 打印管理密码与 agent token
sudo systemctl enable --now mcpanel

# 主机 PC 侧
python gen_worker.py --once --name pc1 # 或 launcher.py 起服
```

完整步骤见 [handoff/00_START_HERE.md](handoff/00_START_HERE.md)。

### 安全（必读）

这不是一个只读面板：**它能执行服务器控制台命令**，等于远程管理权限。默认假设「密码会泄露」，请至少做到：

1. 面板只走 HTTPS（Tailscale Funnel 或反代），**不要**用 playit 的明文 TCP 隧道暴露 8080
2. 不要在公网暴露 22 端口；SSH 只走 tailnet 或跳板
3. 收紧 tailnet ACL（默认全通 = 任何同网设备都能连你的 Pi）
4. 备份要**离开这张 SD 卡**（现在主存档和备份在同一张卡上，卡坏 = 全丢）

完整清单：[docs/RISKS.md](docs/RISKS.md)

---

## English

### The idea: the Pi never ticks

A Raspberry Pi 3B is 4×Cortex-A53 @1.4 GHz with 1 GB of RAM. A Minecraft server is bound by its
**single-threaded tick** (entity AI, redstone, chunk generation). On this board Paper/Spigot is
widely reported to struggle with even one player — *we did not benchmark that ourselves, it is
community consensus, not our measurement.*

So we do the opposite of "optimising a server for a small board": **the tick loop runs on the
host's PC**, and the Pi keeps only four jobs:

1. **Storage** — the authoritative world, its backups and its version
2. **Public entry** — a playit tunnel for Minecraft, a Tailscale Funnel for the panel
3. **Operations** — an HTTPS panel that can start/stop the server and run console commands
4. **Scheduling** — a job queue that hands chunk-generation work to any number of PCs

**Reverse onboarding** is the trick that makes it work anywhere: the host PC dials *out* to the Pi
over SSH and requests a remote forward. No port forwarding, no public IP, no Windows firewall rule.

### Numbers (measured vs estimated — please keep them apart)

| metric | value | source |
|---|---|---|
| Pi idle CPU | **1%** | measured, 10 s `/proc/stat` window |
| Pi CPU with one player online | **3%** | measured. It only relays — this is **not** the tick cost |
| Pi RAM used | 126–134 MB / 954 MB | measured |
| Panel cost | 0.08% of one core per request; 28 MB RSS | measured, 429 req / 3 s |
| one region pregenerated | ~15 s, 1024 chunks, 2.6 MB | measured on i9-13980HX + JRE8 |
| **20 concurrent players** | **not measured** | *estimate*: the host is an i9-13980HX / 63 GB, where 20 players is routine for Forge 1.12.2 |

**The honest one-liner**: the Pi's 3% is relaying and heartbeats; the ticking happens on the host.
"20 players" really means *the Pi is not the bottleneck — your host is*.

### Features

- Reverse SSH onboarding (no port forward, no public IP, no firewall edits)
- Two public entries: playit (players need no client) + Tailscale Funnel (panel over HTTPS)
- Panel: ring gauges, 3-minute trend, server start/stop, **remote console**, live log, world
  backup/restore/upload/reset, mod upload/toggle, public IP
- Distributed pregeneration: job queue, multiple workers, **structural verification** of every
  uploaded region, existing regions are never overwritten
- Power safety: poweroff disabled by default (a Pi has no power button), reboot via a cancellable
  systemd timer

### Status

**v0.1 — early development, minimal playable.** No soak tests, no concurrency benchmarks, no
fault injection. Treat every performance number with the label it carries.

### License

MIT — see [LICENSE](LICENSE).
