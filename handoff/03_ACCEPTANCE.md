# 03 · 验收清单（明天由 lead 逐条复跑）

**规则**：任何一条 FAIL，项目就记为未交付。每条都给「怎么跑」和「看到什么算 PASS」。

跑之前先确认：PC 与 Pi 的网线连着，Pi 上电。

---

## A. 基础设施（4 条）

### A1 · Pi 在线且三个服务 active
```powershell
wsl -d Ubuntu-24.04 bash <ROOT>/handoff/tools/run.sh <ROOT>/handoff/tools/health.sh
```
**PASS**：输出含 `pi-wifi=active`、`playit=active`、`mcpanel=active`，且 `temp` < 75 °C、`disk` 使用率 < 80%。

### A2 · Pi 有真实外网（不经 PC 代理）
```bash
ping -c2 -W3 1.1.1.1        # 期望 0% packet loss
curl -sS -o /dev/null -w '%{http_code}' https://deb.debian.org/debian/   # 期望 200
```
**PASS**：两者都成立。**FAIL 迹象**：只有 ping 通但 https 失败 → 检查 NTP/时间。

### A3 · 路由正确（WiFi 优先，内网不掉）
```bash
ip route
```
**PASS**：`default via 100.70.138.1 dev wlan0 metric 50` 且 `default via 192.168.10.1 dev eth0 metric 300` 同时存在，`192.168.10.0/24 dev eth0` 在。

### A4 · 面板只在 loopback 监听
```bash
ss -tlnp | grep 8080
```
**PASS**：只有 `127.0.0.1:8080`。**绝不能**出现 `0.0.0.0:8080`（等于面板裸奔在局域网）。

---

## B. 面板功能（3 条）

### B1 · 登录 + 鉴权
```bash
curl -sS -o /dev/null -w 'login=%{http_code}\n' -X POST -d 'password=CHANGE_ME_PANEL_PASSWORD' http://127.0.0.1:8080/api/login
curl -sS -o /dev/null -w 'anon=%{http_code}\n' http://127.0.0.1:8080/
```
**PASS**：`login=303`、`anon=303`（未登录被踢回登录页）。

### B2 · 状态接口数据真实
```bash
curl -sS -b <cookie> http://127.0.0.1:8080/api/status | python3 -m json.tool | head -30
```
**PASS**：`temp_c` 在 30–75 之间、`mem.total_mb` ≈ 954、`disk.total_gb` ≈ 31、`wifi.ssid` 非空、`services` 三项 `active`。

### B3 · 备份能生成并出现在列表里
```bash
curl -sS -b <cookie> -X POST http://127.0.0.1:8080/api/backup
ls -lh /srv/mc-backups/
```
**PASS**：返回 `{"ok":true,...}` 且目录里出现新的 `world-*.tar.gz`（世界为空时允许返回 `ok:false` + 明确错误，但**必须**是明确报错而不是静默成功）。

### B4 · 远程关机只能"排程"，不能"立即"（高危项，必须验）
```bash
# 1. 先确认部署的是新版（无副作用，只看响应字段）
curl -sS -b <cookie> -X POST -H 'Content-Type: application/json' \
  -d '{"action":"shutdown","confirm":"rpi3b-mc","delay":1800}' \
  http://127.0.0.1:8080/api/power
# 期望：{"ok":true,"action":"shutdown","minutes":30,...}
# 若只回 {"ok":true,"action":"shutdown"} = 旧代码（立即断电），立刻停手并部署新版

# 2. 确认排程可被看到
curl -sS -b <cookie> http://127.0.0.1:8080/api/status | grep -o '"shutdown":[^,]*'

# 3. 立刻取消并确认清空
curl -sS -b <cookie> -X POST http://127.0.0.1:8080/api/power/cancel
ls /run/systemd/shutdown/scheduled 2>&1   # 期望：No such file
```
**PASS**：三步都对，且 `/run/systemd/shutdown/scheduled` 不存在。
**绝对禁止**：在没有智能插座、没有人在现场的情况下，让排程真的执行到关机。

---

## C. 公网链路（3 条）

### C1 · MC 隧道回源
```powershell
powershell -ExecutionPolicy Bypass -File <ROOT>\handoff\tools\tunnel-selftest.ps1
```
**PASS**：`LOCAL=OK`、`PI=OK`、`PUBLIC=OK`。
**关键反例**：如果 `PI=OK` 但 `PUBLIC=FAIL`，问题在 playit 侧（邮箱验证/隧道绑定 agent），不在我们的代码。

### C2 · 真实 MC 客户端可进
用 1.12.2 客户端连 `lr-errors.tun.ply.gg`（默认端口 25565）。
**PASS**：能进服、能看到地形、能动。
**没有客户端时**：用 `T4` 的 TCP 探测 + 反向隧道日志证明链路通，并在报告里注明「未做真实客户端验证」。

### C3 · 面板公网可访问
浏览器打开 playit 给的面板域名。
**PASS**：能出登录页、能登录、数据正常刷新。
**FAIL 迹象**：能打开但登录后 401 → Cookie 的 `SameSite`/域名问题，检查是否经 HTTPS 隧道。

---

## D. 服务端与 launcher（2 条）

### D1 · Forge 1.12.2 由 launcher 拉起
```powershell
# launcher 窗口里
# 1) 启动 → 控制台出现 Done (xx.xxxs)!
# 2) 面板「游戏服」显示在线，玩家数/TPS 有值
```
**PASS**：三点齐全。**特别注意**：launcher 必须用 `launcher/jre8/.../java.exe`，用系统 Java 21 会崩。

### D2 · 反向隧道自愈
在 PC 上强杀 ssh 进程。
**PASS**：30 秒内 launcher 自动重建隧道，面板恢复「在线」；日志里有退避重连记录。

---

## E. 世界与交付物（2 条）

### E1 · 世界主副本在 Pi
```bash
ls -lh /srv/mc/world/level.dat
```
**PASS**：存在且 mtime 是最近一次停服时间之后。
**PASS（内容一致性）**：PC 侧在游戏里改一个方块 → 停服 → Pi 上 `level.dat` 更新。

### E2 · 可打包 launcher
```powershell
# 能产出单文件
dist\mc-launcher.exe   # 存在，双击能起，能连面板
```
**PASS**：exe 存在且**在没装 Python 的环境语义下**能运行（用 `--onefile` 打包）。
若未打包但 `launcher.py` 可直接运行且 D1/D2 PASS，本条记 `PARTIAL`，不算 FAIL。

---

## 汇总表（复制到 HANDOFF-RESULT.md 里填）

| # | 检查项 | 结果 | 证据（命令输出摘要） |
|---|--------|------|----------------------|
| A1 | Pi 服务三连 | | |
| A2 | Pi 外网 | | |
| A3 | 路由 | | |
| A4 | 面板只监听 loopback | | |
| B1 | 登录鉴权 | | |
| B2 | 状态数据 | | |
| B3 | 备份 | | |
| C1 | 隧道自测三项 | | |
| C2 | 真实客户端 | | |
| C3 | 面板公网 | | |
| D1 | Forge 由 launcher 拉起 | | |
| D2 | 隧道自愈 | | |
| E1 | 世界主副本 | | |
| E2 | 打包 exe | | |

**交付判定**：A/B/C/D/E 全部 PASS，或 FAIL 项已书面说明「为什么可以接受」。

---

## 我明天验收时会额外做的事（提前告诉你，别踩）

1. 先 `git status` 看有没有**没读就改**的文件、有没有把临时脚本扔到工作区根目录。
2. 检查 **Pi 的网络配置有没有被动过**（`/etc/network/interfaces*`、`pi-wifi.service`）——动了且没说明，直接打回。
3. 检查 **有没有硬编码密钥**进代码/仓库。
4. 全文搜 `TODO`、`FIXME`、`pass  #` 之类的假实现。
5. 重启一次 `mcpanel`，确认面板**从零开始也能起来**（不是靠手动起的进程）。
