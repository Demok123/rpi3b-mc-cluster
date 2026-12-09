# 01 · 环境事实（照抄，不要重新探测）

> 这份文件里的每个值都是 2026-12-08 在真机上验证过的。**以这份为准**，不要去"猜" IP 或口令。

## 1. 硬件与网络

| 项目 | 值 |
|------|-----|
| 树莓派 | Raspberry Pi 3 Model B Rev 1.2（BCM2837，4×A53，954 MB RAM，SD 卡 29 GB） |
| Pi 系统 | Debian 13 (trixie) aarch64 + DietPi 底座，内核 6.18.60+rpt-rpi-v8 |
| Pi 以太网 | ~~`192.168.10.2/24`（网线直连 PC）~~ **2026-12-09 13:45 起网线已拔除，eth0 DOWN** |
| Pi WiFi | `HEREs Wifi`（**2.4G** ch11）→ `100.70.138.90/24`，网关 `100.70.138.1` |
| Pi Tailscale | `100.68.210.10`，域名 `rpi3b-mc.taild1a6e7.ts.net` |
| PC Tailscale | `100.97.139.38`（机器名 `asus`） |
| PC 以太网 | `192.168.10.1/24`（网线只到 PC，Pi 端已拔） |
| PC WiFi | `100.70.138.17/24`（同一路由器；**该 AP 开启了客户端隔离，同 WiFi 设备互相不可见**） |

**当前唯一 PC↔Pi 通道 = Tailscale**（`100.97.139.38` ↔ `100.68.210.10`）。
pi 的 `pi_host` 配置、`handoff/tools/run.sh` 的首选地址都已切到 `100.68.210.10`。
Tailscale 走 UDP 穿透，实测 RTT 约 2 ms（同一网段直连）→ 拔线后约 25 ms（DERP 或 WiFi 直连）。

| 默认路由 | WiFi metric 50 优先；eth0 metric 300（保留内网路由） |

**注意**：Pi 3B 的无线只支持 2.4G，`5G HEREs Wifi` 它连不上。不要把 SSID 改成 5G。

## 2. 凭据

| 用途 | 值 |
|------|-----|
| Pi SSH | `root@192.168.10.2`，**免密**（私钥 `C:\Users\Aa140\.ssh\mcpanel_ed25519`）<br>root 密码仍是 `raspberry`（还没加固，见 T7） |
| 面板登录 | 密码 `CHANGE_ME_PANEL_PASSWORD`（改：Pi 上 `mcpanel set-password 新密码`） |
| 面板 Agent Token | `CHANGE_ME_AGENT_TOKEN`（launcher 推心跳用，也可 `mcpanel show-agent-token` 读） |
| Pi 上的配置 | `/etc/mcpanel/config.json`（权限 600） |
| playit agent_id | `d2fb235d-1c1d-4d96-a0e8-ffaea6d66a6a` |
| playit secret | `/etc/playit/playit.toml`（只有 agent 用，别动） |

## 3. Pi 上跑了什么

| systemd 单元 | 作用 | 关键文件 |
|--------------|------|----------|
| `pi-wifi.service` | 起 wlan0、DHCP、把默认路由设为 WiFi（幂等） | `/usr/local/sbin/pi-wifi-up`，日志 `/var/log/pi-wifi.log` |
| `playit.service` | playit 隧道代理 v2.1.0 | `/opt/playit`，日志 `/var/log/playit/playit.log` |
| `mcpanel.service` | 维护面板（Python 3，只监听 `127.0.0.1:8080`） | `/usr/local/sbin/mcpanel`，配置 `/etc/mcpanel/config.json` |
| `systemd-timesyncd` | NTP 校时 | — |
| `dropbear` | SSH（**没有 openssh-server，所以没有 scp/sftp**） | — |

面板已实现（不用重写，只做增量）：
- `GET /login`、`POST /api/login`（PBKDF2 + 服务端会话 Cookie + 登录限速）
- `GET /api/status`（温度/内存/磁盘/负载/WiFi/服务状态/备份列表/MC 心跳）
- `POST /api/backup`（打包 `/srv/mc/world` → `/srv/mc-backups/world-*.tar.gz`，保留 7 份）
- `GET /api/logs?unit=<playit|pi-wifi|mcpanel|systemd-timesyncd>`
- `POST /api/power`（`{"action":"reboot|shutdown","confirm":"<hostname>"}`）
- `POST /api/agent/heartbeat`（launcher 推状态，需要 `X-Agent-Token` 头）
- `GET /api/agent/commands`（launcher 拉命令队列，需要同一个头）
- `POST /api/command`（面板下发 `mc_start|mc_stop|mc_restart` 到队列）

## 4. 公网入口

### 4.1 Tailscale（**面板走这条，已可用**）

| 项 | 值 |
|----|-----|
| 节点名 | `rpi3b-mc` |
| Tailscale IP | `100.68.210.10` |
| MagicDNS 名 | `rpi3b-mc.YOUR-TAILNET.ts.net` |
| 公网地址（Funnel） | **https://rpi3b-mc.YOUR-TAILNET.ts.net** |
| 映射 | `443 → http://127.0.0.1:8080`（面板） |
| 密钥过期 | **已禁用**（否则 180 天后设备自动脱离 tailnet，永久失联） |
| 版本 | 1.106.4，`tailscaled` 已 enabled+active，配置随重启保留 |

常用命令（在 Pi 上）：

```bash
tailscale status                 # 看节点状态
tailscale funnel status          # 看公网映射
tailscale funnel --bg 8080       # 重新开启（重启后一般无需手动）
tailscale funnel --https=443 off # 关闭公网暴露（切回仅 tailnet）
tailscale serve 8080             # 只在 tailnet 内可见（不暴露公网）
```

TLS 由 Tailscale 边缘终结并自动续期，**面板密码不会明文过网**。

### 4.2 MC 通过 Tailscale 进服（**现在唯一可用的公网玩法**）

```
朋友的 MC 1.12.2 客户端
   └─► 100.68.210.10:25565          (tailnet)
         └─► socat (mc-tailnet.service)   ← 只绑 tailnet IP，不碰 sshd
               └─► 127.0.0.1:25565        (dropbear 远端转发)
                     └─► PC 127.0.0.1:25566  (Forge 1.12.2)
```

| 项 | 值 |
|----|-----|
| 服务器地址 | `100.68.210.10:25565` |
| 前置条件 | 对方需安装 Tailscale 客户端并加入同一 tailnet（免费版 6 用户，控制台 Invite） |
| 服务单元 | `mc-tailnet.service`（`/usr/bin/socat`，`Restart=always`） |
| 单元文件 | 仓库 `deploy/mc-tailnet.service` |
| 实测 | `python3 /tmp/mcstatus.py 100.68.210.10 25565` → `version 1.12.2 (protocol 340)` / `motd RPi3B Hosted Forge 1.12.2` / `players 0/20` |

**为什么不用 dropbear `-a`**：那样能让反向转发直接绑非 loopback，但要重启 sshd；这台机器没有串口，重启失败就是永久失联。所以用 socat 中转（多一跳，本地延迟可忽略），**零风险**。

**注意**：socat 绑的是固定 IP。如果节点 IP 变了（重新认证/tailnet 重建），改 `deploy/mc-tailnet.service` 里的 `bind=` 并重启单元。

### 4.3 playit（MC 公网隧道，**已恢复可用**）

| 隧道 | 本地目标 | 状态 |
|------|----------|------|
| `lr-errors.tun.ply.gg:25565` | Pi 的 `127.0.0.1:25565` | ✅ **可用**（2026-12-09 12:40 起）。实测 3/3 次协议握手成功：`1.12.2 (protocol 340)` / `players 0/20` |
| `lr-finding.tun.ply.gg` | Pi 的 `127.0.0.1:8080` | ❌ 仍 RST（面板已由 Tailscale Funnel 承担，此条可删） |

**给朋友的最简说法**：MC 1.12.2 → 添加服务器 → `lr-errors.tun.ply.gg`，**不需要装任何东西**。

**历史故障**（2026-12-09 01:10–12:40，约 11 小时）：agent 注册正常（`tunnel_count=2`、`account_status=verified`）但控制会话建立 1 秒即过期（`got unexpected response from register request`），边缘不路由。**自行恢复**，未做任何本地改动。这证明 playit 免费层存在服务端侧不可用窗口——所以 Tailscale 作为第二入口必须保留。

**验证命令**（任何时候都能跑）：
```bash
python3 /tmp/mcstatus.py lr-errors.tun.ply.gg 25565
# 期望：MC_STATUS_OK / version 1.12.2 / players 0/20
```



## 5. 已定方案（不要改，改了要重写一堆东西）

### 路线 A：Pi 只存，PC 算

```
公网玩家 ──► lr-errors.tun.ply.gg:25565
                │ (playit 边缘)
                ▼
        Pi 127.0.0.1:25565   ← dropbear 的远端转发端口
                ▲
                │ 反向 SSH 隧道（PC 主动外连，-R）
                │
        PC 127.0.0.1:25566   ← Forge 1.12.2 真实服务端
```

**为什么要反向隧道**：PC 上 `192.168.10.1:25565` / `100.70.138.17:25565` 的**入站**会被 Windows 防火墙拦，而当前会话语境没有管理员权限、不能加防火墙规则。让 PC **主动外连** Pi 就完全绕开这个问题。

**为什么用 25566 而不是 25565**：这台 PC 上 `25565` 被系统/HNS 隐式占用了（`netstat` 看不到、`bind` 报 10013、`netsh show excludedportrange` 也没列），**普通用户绑不上**。所以 PC 侧服务端固定用 `25566`，由反向隧道映射成 Pi 的 `25565`。

**已实测通过**：PC `127.0.0.1:25566` 起 HTTP → 反向隧道 → Pi `curl 127.0.0.1:25565` 能拿到内容。**反向隧道这一段是通的。**

### 命令模板（已验证）

```powershell
# 反向隧道（PC 上跑，常驻）
ssh -i C:\Users\Aa140\.ssh\mcpanel_ed25519 -N ^
    -o ExitOnForwardFailure=yes -o ServerAliveInterval=20 ^
    -R 127.0.0.1:25565:127.0.0.1:25566 root@192.168.10.2
```

### 版本与形态

- MC **Java 1.12.2**（用户指定），服务端用 **Forge**（用户要求 mod 支持）
- 客户端 mod 由玩家自行安装，launcher 不负责
- launcher 最终要能**打包成单文件 exe**（`PyInstaller --onefile`）
- 世界存档放 Pi `/srv/mc/world`，launcher 启停时同步

## 6. 目录约定

| 路径 | 用途 |
|------|------|
| `/srv/mc/world` | 世界存档（面板备份就打这里） |
| `/srv/mc-backups` | 备份 tar.gz |
| `/usr/local/sbin/mcpanel` | 面板程序（唯一副本，改它要 `push.sh`） |
| `rpi3b-mc-server/panel/mcpanel.py` | 面板源码（**改这里，再 push，再 `systemctl restart mcpanel`**） |
| `rpi3b-mc-server/launcher/` | 待建：PC 侧 launcher |
| `rpi3b-mc-server/handoff/tools/` | 你能用的脚本 |
| `rpi3b-mc-server/.scratch/` | 临时文件放这 |

## 7. 提交前自检（每次改完都做）

```powershell
# 1. 面板语法
wsl -d Ubuntu-24.04 bash .../tools/push.sh "C:\...\panel\mcpanel.py" /usr/local/sbin/mcpanel
# 2. 重启 + 看状态
（用 run.sh 执行：python3 -m py_compile /usr/local/sbin/mcpanel && systemctl restart mcpanel && sleep 2 && systemctl is-active mcpanel）
# 3. 三项必须是 active
```
