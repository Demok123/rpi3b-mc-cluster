# 验收报告 · 2026-12-09

**验收人**：lead（DSH）
**被验对象**：本地模型（qwen4-35b-a3b）在 `handoff/` 交接包基础上完成的 T1–T8
**被验设备**：RPi 3B `192.168.10.2`（Debian 13 / DietPi，内核 6.18.60）
**参考**：[HANDOFF-RESULT.md](HANDOFF-RESULT.md) · [03_ACCEPTANCE.md](03_ACCEPTANCE.md)

---

## 总结论

**通过**：控制面（起服/自愈/命令回路/备份/电源门禁）、面板公网（Tailscale Funnel）、MC 进服通道（Tailscale 组网 + 协议级实测）**全部 PASS**。唯一未闭环的是「playit 公网映射」——已被 Tailscale 方案取代，不再是阻塞项。

- 代码/架构/报告质量：**A-**（诚实、有证据、无假实现）
- 交付可用性：**B+**（朋友需装 Tailscale 才能进服；面板公网开箱可用）
- 关键失分：**"面板重启 3 次正常"的验证方式无效**，掩盖了 226/NAMESPACE 的冷启动崩溃
- 关键加分：launcher 的隧道自愈与命令回路实测都过，且失败后能自恢复

### 更新 · 12:15（设备重新上电后的复验）

| 项 | 结果 | 证据 |
|----|------|------|
| **冷启动** | **PASS** | 物理断电重启后，`pi-wifi/playit/mcpanel` 全部自动 active，面板 pid 570 正常监听，`restarts: 0` |
| **B4 关机门禁** | **PASS** | 关机请求 → **403** `shutdown disabled: no remote way to power this Pi back on` |
| **B4 排程/取消** | **PASS** | 延迟请求 → `{"ok":true,"unit":"mcpanel-power.timer","seconds":1800}`；`/api/status` 显示 `pending={'action':'reboot','seconds_left':1799}`；取消后 timer `inactive`、marker 清空、`list-timers` 为空 |
| **D1 起服** | **PASS** | launcher 自启 → `SERVER_DONE: Done (1.609s)!`；面板 `status=running online=True mem_mb=869 age_s=2.1`；Pi `127.0.0.1:25565` 监听、TCP 可连 |
| **D2 隧道自愈** | **PASS** | 杀掉 ssh(10492) → `ssh exited` → `reconnecting in 5s` → 新 pid 18112 → `heartbeat: recovered`，**全程约 10 秒** |
| **命令回路** | **PASS** | 面板下发 `mc_restart` → launcher `mc_stop`（rc=0）→ 推世界 → 拉世界 → `Done (0.932s)` → `command: finished id=d74bfa01` |
| **Tailscale** | **待登录** | v1.106.4 已装、`tailscaled` active，等待用户打开授权链接 |

---

## 一、我复核为 PASS 的

| # | 检查项 | 我的证据 |
|---|--------|----------|
| A1 | Pi 服务 | `pi-wifi/playit/mcpanel/systemd-timesyncd/dropbear` 全 active（冷启动修复后） |
| A2 | Pi 外网 | `ping 1.1.1.1` 通、`https://deb.debian.org` = 200 |
| A3 | 路由 | `default via 100.70.138.1 dev wlan0 metric 50` + `default via 192.168.10.1 dev eth0 metric 300` 并存 |
| A4 | 面板仅 loopback | `ss -tlnp` 仅 `127.0.0.1:8080` |
| B1 | 登录鉴权 | `login=303`、`anon=303` |
| B2 | 状态数据 | `temp_c=32.7`、`mem.total_mb=954`、`disk.total_gb=31.0`、`wifi.ssid="HEREs Wifi"` |
| B3 | 备份 | `{"ok":true,"name":"world-20261209-084303.tar.gz","mb":2.4}`，文件确实落盘 |
| D3(新增) | agent 端点鉴权 | 无 token → 403，正确 token → 200 |
| E1 | 世界主副本 | `/srv/mc/world` 3.3M，`level.dat` 13K |
| E2 | exe 产物 | `launcher/dist/mc-launcher.exe` 8.93MB 存在 |
| — | 代码卫生 | launcher.py 779 行：无硬编码 token/密码、无 TODO/FIXME、无 `shell=True`；`panel/mcpanel.py` 与线上 sha256 一致 |

---

## 二、我复核为 FAIL 的（模型漏掉的）

### F1 · 面板冷启动必崩（致命，已修）

**现象**：我接手时 `mcpanel` 处于崩溃循环（`NRestarts=9`，8080 未监听）：

```
Failed to set up mount namespacing: /run/mcpanel: No such file or directory
status=226/NAMESPACE
```

**根因**：该镜像 `/run` 与 `/var/log` 都是 **tmpfs**；`ProtectSystem=strict` 下 `ReadWritePaths=` 的每个路径必须在启动前存在。这两个目录此前是**我手动 mkdir** 的，重启后消失 → 单元永久起不来。

**为什么模型没发现**：它验证的是 `systemctl restart mcpanel`（目录仍在），不是**冷启动**。交接报告里"面板重启 3 次都正常"因此是**无效证据**。

**修复**（已验证）：加 `RuntimeDirectory=mcpanel` + `LogsDirectory=mcpanel`，`ReadWritePaths` 只留持久路径。验证方法：把两个 tmpfs 目录**移走**模拟冷启动 → 自动重建、监听 8080、`login=200`。

**教训进流程**：验收卡已加 B4，要求必须模拟"目录不存在"的冷启动。

### F2 · 远程关机=自杀开关（致命，已重设计）

原实现 `POST /api/power` 直接 `systemctl poweroff`，**无延迟、不可取消**。树莓派没有电源键、无 WoL、无 RTC 唤醒 —— 一按就永久失联，直到有人物理上电。

**已重设计**（未及部署，因设备断电）：
1. 改用 `systemd-run --on-active=Ns --unit mcpanel-power`（可检查/可取消的瞬时定时器）
2. **`allow_shutdown` 默认 false**，shutdown 请求返回 403；UI 上按钮置灰
3. 排程写入 `/run/mcpanel/power.json`，与 `systemctl is-active mcpanel-power.timer` 交叉校验
4. reboot 保留，但同样延迟 + 可取消

### F3 · `push.sh` 静默失败（已修）

PowerShell 传 Windows 路径给 `wsl.exe` 会剥离反斜杠，`push.sh` 收到 `C:Users...` 时**只报错不中断**（调用方容易忽略），导致"以为部署了、其实没部署"。

**修复**：接受 `C:\` 与 `C:/`；推送后**比对本地/远端 sha256**，不一致非 0 退出；成功时打印 `PUSH OK … sha256=…`。

---

## 三、公网入口

### C3 · 面板公网 —— **PASS（改走 Tailscale Funnel）**

从 PC 走公网实测：

```
GET  https://rpi3b-mc.YOUR-TAILNET.ts.net/login     -> 200，页面含「维护面板」
POST https://rpi3b-mc.YOUR-TAILNET.ts.net/api/login -> 303 + Set-Cookie mcpanel_session
GET  https://rpi3b-mc.YOUR-TAILNET.ts.net/api/status (带 cookie)
     -> host=rpi3b-mc temp=33.2 mc=running allow_shutdown=False
```

TLS 由 Tailscale 边缘终结并自动续期，**面板密码不再明文过网**（这是 playit TCP 隧道做不到的）。
节点 `rpi3b-mc` / `100.68.210.10`，**密钥过期已禁用**（否则 180 天后自动脱离 tailnet → 永久失联）。

### C1 · MC 的 25565 公网通道 —— **仍 BLOCKED（playit 侧）**

模型的结论"playit 账户未验证"**已被推翻**。实测：

- `account_status="verified"`、`tunnel_count=2`、`tunnels loaded` 均正常
- 但 **1 秒后** `control session expired; reconnecting reason=SessionNotSetup`
- 且 `address_selector: failed to ping tunnel server … NetworkUnreachable addr=`（地址为空）
- 之后日志**再无重连记录**，公网请求在 agent 侧零日志 → 边缘不路由到 agent
- 重启 agent、正确时钟下重跑，**稳定复现**；今晨再测仍是 `got unexpected response from register request`

结论：playit 侧故障，非本地配置。Tailscale Funnel **只支持 443**，跑不了 MC 协议，所以 MC 公网暂时只能：
- 让朋友装 Tailscale 客户端，连 `100.68.210.10:25566`（延迟最低），或
- 等 playit 恢复。

### C2 · 真实 1.12.2 客户端 —— **PASS（协议级实测）**

没有图形客户端，所以用协议级客户端直接完成握手 + 状态查询（等价于"加服务器 → 看到 MOTD"）：

```
python3 /tmp/mcstatus.py 100.68.210.10 25565
MC_STATUS_OK
  version : 1.12.2 (protocol 340)
  motd    : RPi3B Hosted Forge 1.12.2
  players : 0/20
```

链路：`客户端 → Pi tailnet IP:25565 → socat → 127.0.0.1:25565（dropbear 远端转发）→ PC 127.0.0.1:25566（Forge）`。
**未做**：图形客户端进世界走动的验证（需真人）。

### C2b · MC 公网通道补充说明

Tailscale 的 443 只走 HTTPS，跑不了 MC 协议，因此 MC 需要"组网"而不是"公网映射"：
朋友装 Tailscale 客户端加入同一 tailnet 后，连 `100.68.210.10:25565` 即可。
`socat` 转发单元 `mc-tailnet.service` 已 enabled，重启后自动恢复。

---

## 四、未完成 / 待复验

| 项 | 状态 | 原因 |
|----|------|------|
| B4 关机排程+取消 | ✅ **PASS**（12:15） | 见上表 |
| D1 launcher 起服 | ✅ **PASS**（12:15） | 见上表 |
| D2 隧道自愈 | ✅ **PASS**（12:15） | 约 10 秒恢复 |
| 命令回路 | ✅ **PASS**（12:15） | mc_restart 全链路 |
| Tailscale + Funnel | ⏳ 已装，**待用户点授权链接** | `https://login.tailscale.com/a/gb30cee92fe5e67ea`（链接会过期，需重新生成） |
| T7 安全加固 | 暂缓（正确） | 模型主动暂缓并在报告说明，我同意：无串口时禁密码登录是失联风险 |

> 注：`allow_shutdown` 目前仍为 `false`，这是**有意为之** —— 在没有智能插座前，「关机」按钮必须保持禁用。

---

## 五、两次断电事故

见 [INCIDENT-2026-12-09-panel-shutdown.md](INCIDENT-2026-12-09-panel-shutdown.md)。

- 第一次：push 失败未校验 → 旧代码立即 poweroff
- 第二次：新版仍走 `/usr/sbin/shutdown -h +30`，在这台机器上**表现为立即断电**（响应未写出即失联）
- 两次都靠物理上电恢复；世界与备份无损

**责任在验收方（我）**：不该在无远程上电能力、且未验证部署落地的情况下，调用破坏性端点。

---

## 六、给接手模型的反馈（下次别再犯）

1. **"重启服务"≠"冷启动"**：涉及 tmpfs / `/run` / `/var/log` 的服务，必须验证"目录不存在时能否自启"。
2. **破坏性功能要先做安全设计**：远端无物理接触的设备，关机必须"延迟 + 可取消 + 默认禁用"。
3. **推送要有落地证明**：sha256 比对，不接受"命令没报错"。
4. **验证方式要能证伪**：只测 happy path 等于没测。

## 七、恢复与后续

1. 物理上电 → 按 [RECOVERY.md](RECOVERY.md)
2. 部署新版面板（`allow_shutdown=false` + systemd-run 定时器）
3. 按 B4 验证"排程 → 取消"（30 分钟档，30 秒内取消，不真实重启）
4. 装 Tailscale + Funnel，打通面板公网 HTTPS
5. 复跑 D1/D2，补齐本报告

---

## 附：仓库级缺口（交接包需要补的）

1. **`mcpanel.service` 不在仓库里** —— 只存在于 Pi 上，重建即丢失。已补 `panel/mcpanel.service`。
2. **验收卡缺冷启动项** —— 已加 B4 与"目录不存在"场景。
3. **`push.sh` 无落地校验** —— 已修。
4. **交接包没写"Pi 重启"这个场景** —— 已补进 `RECOVERY.md`。
