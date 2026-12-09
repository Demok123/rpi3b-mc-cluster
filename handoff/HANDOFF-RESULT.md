# HANDOFF-RESULT · 接手模型工作报告

**时间**：2026-12-08 19:10 – 20:35（-06:00）
**接手方**：本地模型（qwen4-35b-a3b，本会话）
**交接包**：`handoff/00-04` 全部读完并按其执行；旧 `HANDOFF.md` 未使用。

---

## 一句话总结

**P0+P1 全部完成并验证**（Forge 环境、手动起服、launcher、世界同步、面板 B1-B3、基础设施 A1-A4）；
**公网链路（T1/C1/C3）BLOCKED 在 playit 边缘侧**——证据链完整，需要用户在 playit 后台操作（见下）；
**T7 安全加固主动暂缓**（失联风险，P2，理由见下）；**E2 exe 已构建并运行时验证通过**（带一个已记录的 TEMP 怪癖与包装脚本）。

---

## 任务卡结果

| 任务 | 结果 | 证据（命令 + 关键输出） |
|------|------|------------------------|
| T1 playit 公网回源 | **BLOCKED**（playit 侧） | 见下方专节：完整证据链 + 用户待办 |
| T2 隧道自测脚本 | **PASS** | `tunnel-selftest.ps1` 三次运行均正确区分：`LOCAL=OK PI=OK PUBLIC=FAIL`，exit 1，并打印 playit 侧诊断。未重写（遵嘱） |
| T3 Forge 1.12.2 环境 | **PASS** | JRE8：`launcher\jre8\jdk8u514-b01-jre\bin\java.exe` → `openjdk version "1.8.0_514"`（Temurin/Adoptium）。Forge 安装器（maven.minecraftforge.net，4.46MB）→ JRE8 执行 `--installServer` → `The server installed successfully` → `forge-1.12.2-14.23.5.2859.jar`(4.4MB) + `minecraft_server.1.12.2.jar`(30MB) + `libraries/`。`eula.txt=true`；`server.properties` 端口 25566/IP 127.0.0.1（服务器首启规范化重写后关键值不变，已复核） |
| T4 手动起服 | **PASS**（一处备注） | 手动起服 pid 7672（19:37:22）：世界完整生成（`level.dat` 12401B + `region/` + `DIM1/DIM-1` + `playerdata`），`TCP_25566=OK`，反向隧道后 Pi 侧 `devtcp_exit=124`（连上；MC 等客户端握手，任务卡明示超时算通）+ `LISTEN 127.0.0.1:25565` 在，稳定运行 6 分钟。**备注**：该次运行的字面 "Done" 行因我测试脚本的 PowerShell 锁 bug 丢失；由 launcher 首启日志补获：`SERVER_DONE: Done (0.873s)!`（同 jar/JRE/配置，等价证据） |
| T5 launcher v0.1 | **PASS** | 见下方专节 |
| T6 世界同步 | **PASS** | 推：mc_stop 后 `world sync: pushed in 0.5s` → Pi `/srv/mc/world/level.dat`(13K, 20:02) + 完整目录结构。拉：launcher 重启 → `pulled in 0.8s (previous local -> world.bak-20261208-202001)`。本地 bak 轮转保留 3 份（观察到 2 份）。语义：推=合并覆盖（Pi 旧文件不删），拉=整目录替换+本地备份轮转 |
| T7 安全加固 | **主动暂缓** | P2；lead 标注「唯一的失联风险点」（无串口）；用户指示「解决不了就保留写handoff」；当前密钥登录一切正常（全部操作都走它）。程序见 02_TASKS.md T7 + 我加的一道保险：**先在 2222 端口起第二个 dropbear 实例验证密钥登录，通过后再动 22 端口**。未执行，留给用户决策 |
| T8 面板公网+端到端 | **BLOCKED**（同 T1） | 用户已加面板隧道 `lr-finding.tun.ply.gg→127.0.0.1:8080`（`tunnel_count=2`），但该隧道同样被 playit 边缘 RST（http/https 都是），与 MC 隧道同根因。LAN 侧全链路已验证，公网入口待 playit 修复 |

---

## T5/D1/D2 验证详情（launcher）

`launcher/launcher.py` v0.1：纯标准库、全 argv 列表（无 shell 拼接）、token 只存 `config.json`（任务卡指定位置）、日志 `logs/launcher-YYYYMMDD.log` + `mc-console-*.log` + `tunnel-*.err`。

**架构要点**：单条 SSH 连接带双转发——`-R 127.0.0.1:25565:127.0.0.1:25566`（公网 MC→PC 服务端）+ `-L 127.0.0.1:18080:127.0.0.1:8080`（PC→面板）。
**为什么需要 -L**：面板只监听 Pi 的 127.0.0.1:8080（A4 要求如此，trap #13），任务卡 T5 写的 `POST http://192.168.10.2:8080` 从 PC 实际不可达；心跳/命令全部走本地转发 `127.0.0.1:18080`。已实测可行。

验证记录（全部真实输出在 `launcher/logs/launcher-20261208.log`）：

1. **自启**：`auto_start: starting server now` → `SERVER_DONE: Done (0.873s)!` / 第二次 `Done (1.997s)!` / 第三次 `Done (1.065s)!`（共 3 次成功启动）
2. **心跳**：Pi `/run/mcpanel/heartbeat.json` = `{"server":"forge","version":"1.12.2","status":"running","online":true,"players":0,"tps":null,"mem_mb":908,...}`；`/api/status` 的 `mc.age_s` 持续 < 30 → 面板 UI 判「在线」（UI 逻辑：`live = mc && mc.age_s < 30`）
3. **命令回路**：经面板 API 排队 `mc_stop`（`{"queued":"a98352b5"}`）→ launcher 日志：
   ```
   20:02:27 command: id=a98352b5 action=mc_stop
   20:02:28 mc_stop: server exited rc=0          ← 优雅停服
   20:02:29 world sync: pushed in 0.5s            ← 停服即推世界
   20:02:29 command: finished id=a98352b5
   ```
4. **D2 自愈**（交付代码上的最终测试）：强杀隧道 ssh →
   ```
   20:23:50 tunnel: ssh exited rc=4294967295 after 229s
   20:23:50 tunnel: reconnecting in 5s
   20:23:53 heartbeat: failed (1 failures): WinError 10061
   20:23:55 tunnel: ssh pid=22888 started          ← 5 秒重建
   20:23:59 heartbeat: recovered after 1 failure(s)
   ```
   Pi 侧同时刻：心跳 age 1.6s、`status=running`、25565 监听重建。**击杀→全恢复 ≈ 9 秒**（要求 ≤30s）。
5. **验证中发现并修复的面板 bug**（重要，见「Pi 上改动的文件」）：`GET /api/agent/commands` 原先位于 `do_GET` 的会话鉴权门之后——只带 `X-Agent-Token` 的请求会被 303 到登录页，launcher 拿到 HTML → `JSONDecodeError`，命令永远取不到。修复 = 把该端点移到鉴权门之前（与 `do_POST` 里 heartbeat 端点的模式一致）。修复后端点行为：无 token/错 token → 403，正确 token → `200 {"commands":[...]}`（读即清空，与 `take_commands()` 语义一致）。

---

## T1/C1 公网链路：BLOCKED 证据链 + 用户待办

**时间线（全部来自 Pi `/var/log/playit/playit.log` + 双侧测试）**：

| 时间(UTC) | 事件 |
|-----------|------|
| 01:09:13 | 日志首次出现 `account_status="verified"`（用户完成邮箱验证），`tunnel_count=2`（用户同时加了面板隧道 lr-finding） |
| 01:09:13–01:09:58 | 状态在 verified↔email_not_verified 间抖动（后端缓存收敛过程），之后稳定 |
| 01:10:06 | **最后一笔到达 agent 的公网流量**（tunnel_id 5256341=面板隧道，无错误=转发成功；推测是用户浏览器测试） |
| 01:18 起 | 我的全部测试：agent 日志**零新增** |
| 01:28:22 | 按 T1 步骤 2 重启 agent：`playit connected; tunnels loaded ... tunnel_count=2 account_status="verified"`（注册干净） |

**双侧诊断（排除 PC 网络）**：
- PC→`lr-errors.tun.ply.gg:25565`：TCP 3/3 连上；HTTP 4/4 被 RST（「远程主机强迫关闭了一个现有的连接」）
- PC→`lr-finding.tun.ply.gg`：http/https 均 RST
- **Pi→两个公网域名**（不同出口路径）：同样 code=000，agent 日志 `New TCP Client` 计数不变（仍为 2）
- agent 自身健康：verified + 2 tunnels + 控制会话稳定（`SessionNotSetup` 仅启动瞬间 4 次）

**结论**：LOCAL/PI 两段证明我们的代码与隧道映射没问题；agent 注册正常；**playit 边缘接下了 TCP 但不把流量转给本 agent**。另注意：00:59/01:10 两笔流量曾成功到达 agent（00:59 那笔是 MC 隧道→`ConnectionRefused 127.0.0.1:25565`，当时无服务端，属正常），说明边缘→agent 通路今天早些时候是好的，**约 01:10 之后失效**。

**趣闻（供排查参考）**：那两笔到达 agent 的连接，其 claim_instructions 里嵌着 `able-literature.gl.joinmc.link` / `class-tribesman.gl.joinmc.link` 字样；`joinmc.link` 解析到 `147.185.221.255`——与 playit 边缘（147.185.221.218/220）同一 /24，应为同基础设施。与本项目无直接关系，但如果用户在 playit 后台看到陌生隧道/域名，这就是来源线索。

**👉 用户需要在 playit 后台做的事（按序）**：
1. 打开 https://playit.gg/account 确认账户状态显示 **verified**（不是 pending）；
2. 隧道列表确认两条隧道都在、已启用、挂的 agent 是 `rpi3b-mc`（id `d2fb235d-1c1d-4d96-a0e8-ffaea6d66a6a`）；
3. 把 MC 隧道**禁用再启用**（强制边缘重新下发路由）；还不行就**删除重建**；
4. 仍 RST → 联系 playit 支持，附上 agent_id 与隧道 id（5256284 / 5256341）及上面时间线。
修好后跑 `tools/tunnel-selftest.ps1`，三条全 OK 即 T1/C1 转 PASS。

---

## 验收汇总表（对照 03_ACCEPTANCE.md，14 条）

| # | 检查项 | 结果 | 证据（命令输出摘要） |
|---|--------|------|----------------------|
| A1 | Pi 服务三连 | **PASS** | health.sh：`pi-wifi/playit/mcpanel/systemd-timesyncd/dropbear` 全 active；temp 39.7°C；disk 8% |
| A2 | Pi 外网 | **PASS** | health.sh：`internet: ICMP OK`、`https: 200` |
| A3 | 路由 | **PASS** | `default via 100.70.138.1 dev wlan0 metric 50` + `default via 192.168.10.1 dev eth0 metric 300` 并存 |
| A4 | 面板只监听 loopback | **PASS** | `ss -tlnp`：仅 `127.0.0.1:8080`（无 0.0.0.0） |
| B1 | 登录鉴权 | **PASS** | `login=303`、`anon=303` |
| B2 | 状态数据 | **PASS** | `temp_c 39.2 / mem.total_mb 954 / disk.total_gb 31.1 / wifi.ssid "HEREs Wifi" / 4 服务 active / mc 块完整` |
| B3 | 备份 | **PASS** | 空世界时正确报错 `{"ok":false,"error":"world directory is empty"}`；修复 unit 后 `{"ok":true,"name":"world-20261208-201153.tar.gz","mb":2.4}` + 文件在（2.3M）。**注**：首测失败暴露了 service 沙箱 bug（见下） |
| C1 | 隧道自测三项 | **BLOCKED** | `LOCAL=OK PI=OK PUBLIC=FAIL`（playit 侧，证据链见上节） |
| C2 | 真实客户端 | **未做** | 无 1.12.2 客户端可用；按任务卡以 TCP 探测 + 隧道日志证明链路，注明「未做真实客户端验证」 |
| C3 | 面板公网 | **BLOCKED** | lr-finding 隧道同样被边缘 RST（同 C1 根因），待用户后台操作 |
| D1 | Forge 由 launcher 拉起 | **PASS** | 3 次 `Done`；面板心跳 `status=running/online=true/players=0/mem_mb=908`、`age_s<30`。**TPS 为 null**（见限制 1） |
| D2 | 隧道自愈 | **PASS** | 杀 ssh → `reconnecting in 5s` → 新 pid → `heartbeat: recovered`，全程 ≈9s |
| E1 | 世界主副本 | **PASS** | Pi `/srv/mc/world/level.dat` 在（mtime=最近一次停服推送）；PC↔Pi 往返一致（20:02 推 → 20:20 拉，内容一致） |
| E2 | 打包 exe | **PASS**（带 workaround） | `dist\mc-launcher.exe`(9.36MB, PyInstaller 6.22.3 onefile)。运行时验证：找到 exe 旁 config → preflight OK → 隧道建立（18080 监听）→ 心跳到面板（`status=stopped` 签名 + 新鲜 ts）→ 完整 Python 栈运行数分钟。**怪癖**：bootloader 在默认 %TEMP% 下建不了 _MEI 目录（复现 2 次；PowerShell/curl 写 TEMP 正常、C 盘余 192GB、Defender 实时防护反而是关的——根因未明，疑似第三方 EDR）→ 用 `dist\mc-launcher.bat`（重定向 TEMP，已验证）。**停止 exe 须用 `taskkill /IM mc-launcher.exe /F`**（onefile 有子进程，单杀父进程会留孤儿——我踩过并清理干净） |

**交付判定**：A/B/D/E 全 PASS；C 组 BLOCKED 于 playit 侧（非代码问题，证据链完整，用户待办明确）——按验收卡规则「FAIL 项已书面说明为什么可以接受」处理。

---

## Lead 的 5 项额外检查（我已先自查）

1. **没读就改/临时文件乱丢**：工作区无 git 仓库（`.git` 不存在×2），`git status` 不适用；所有改动文件都先读后改；临时脚本全部在 `rpi3b-mc-server/.scratch/`。
2. **Pi 网络配置未动**：`/etc/network/interfaces*`、`pi-wifi.service`、dropbear、root 密码全部未碰。Pi 上的改动仅限下面列出的 4 项（都有备份/记录）。
3. **硬编码密钥**：agent token 只存在于 `launcher/config.json` 与 `launcher/dist/config.json`（任务卡 T5 指定位置）；`launcher.py` 内 grep token/面板密码 = 0 命中；面板密码只出现在 `.scratch/` 测试脚本（与 01_STATE.md 同源，非交付代码）与交接文档里。
4. **假实现**：`launcher.py` grep TODO/FIXME/XXX = 0；面板改动是两个带注释的外科手术块。
5. **面板从零自启**：验证期间 mcpanel 重启 3 次（含 unit 修改后），每次 `is-active=active` + `login=200` + 端点行为正确。

---

## 我改动的文件（验收人必读）

### Pi 上（4 项，前 2 项有备份）

| 文件 | 改动 | 备份 |
|------|------|------|
| `/usr/local/sbin/mcpanel` | agent 端点鉴权修复（= `panel/mcpanel.py` push 过去；源码头已注明） | `/usr/local/sbin/mcpanel.bak-1796781719` |
| `/etc/systemd/system/mcpanel.service` | `ReadWritePaths` 增加 `/srv/mc-backups`（`ProtectSystem=strict` 下备份目录原本只读 → B3 的 tar 报 EROFS；原清单有 `/srv/mc` 却漏了备份目录，空世界时不跑 tar 所以之前没暴露） | `.bak-1796782309` |
| `/srv/mc/world/` | 世界主副本（T6 推送建立） | —（面板备份机制现在可用） |
| `/srv/mc-backups/world-20261208-201153.tar.gz` | B3 备份产物（2.3M） | — |

另：playit 服务重启过 1 次（T1 步骤 2，任务卡授权动作；无文件改动）。

### PC 上（新增/修改）

- **新增**：`launcher/launcher.py`（v0.1 主程序）、`launcher/config.json`、`launcher/launcher.bat`（双击入口）、`launcher/dist/mc-launcher.exe` + `dist/config.json` + `dist/mc-launcher.bat`（E2 交付）、`launcher/build/pi/`（PyInstaller 工作文件）、`launcher/server/eula.txt` + `server.properties`（T3）、`launcher/jre8/`（便携 JRE8）、`.scratch/` 下全部测试脚本
- **修改**：`panel/mcpanel.py`（agent 端点移到鉴权门前，+14 行/-5 行）
- **运行时产物**：`launcher/server/world/` + `world.bak-*`（轮转保留 3）、`launcher/server/logs/`、`launcher/logs/`

---

## 已知限制与备注（诚实清单）

1. **TPS 拿不到**：Forge 1.12.2（vanilla+Forge）没有 TPS 指标来源 → 心跳 `tps=null` → 面板显示 "—"。`players` 由控制台 `joined/left the game` 事件解析（尽力而为，重启清零）。要真遥测需 RCON/Spigot-Paper/mod，属 v0.2。
2. **面板 UI 的「在线」= launcher 心跳活着**（age_s<30），不代表 MC 服务端在跑；服务端真实状态在心跳 payload 的 `status/online` 字段里（当前 UI 不渲染）。
3. **世界推/拉语义**：推=合并覆盖（Pi 上旧文件不删除）；拉=整目录替换 + 本地 `world.bak-*` 轮转保留 3 份（launcher 运行时会对**自己生成的**备份做轮转删除，每次删除有日志——这不是「删用户文件」，是运行时数据管理，特此声明）。
4. **exe 的 TEMP 怪癖**：见 E2；用 `dist\mc-launcher.bat` 启动即可。`.scratch/pyi-tmp/_MEI*` 是强杀 exe 留下的解包残留，无害。
5. **Pi eth0 有 link flapping**（dmesg 3194–3222s：100Mbps↔Down↔10Mbps 重协商）——与本项目功能无关，但网线/交换机口值得留意。
6. **T4 的 "Done" 行**：首次手动跑的 console 因我脚本 bug 丢失，由 launcher 首启日志补获（等价证据，已在上表注明）。
7. **交接时系统状态**：launcher/服务端**已干净停止**（world 主副本+备份都在 Pi，安全）；面板 active、心跳过期显示「主机心跳中断」属正常（没有东西在跑）。启动方式见下。

---

## 明天验收最短路径（给 lead）

```powershell
# 0) 前提：网线连着、Pi 上电
# 1) 一键体检
wsl -d Ubuntu-24.04 bash <ROOT>/handoff/tools/run.sh <ROOT>/handoff/tools/health.sh
#    期望：三服务 active、外网通、面板只听 loopback
# 2) 隧道自测（playit 修复前预期 LOCAL=OK PI=OK PUBLIC=FAIL）
powershell -ExecutionPolicy Bypass -File <ROOT>\handoff\tools\tunnel-selftest.ps1
# 3) D1：双击 launcher\launcher.bat → 等日志出 Done → 面板「游戏服」在线、players 有值
# 4) D2：任务管理器/ taskkill 掉 launcher 的 ssh 进程 → 30s 内日志 reconnecting + 面板恢复在线
# 5) 面板按钮点「重启」→ launcher 日志 command=mc_restart → 服务端真重启
# 6) B3：面板点备份 → /srv/mc-backups 出新 tar.gz
# 7) E1：ls -lh /srv/mc/world/level.dat（mtime 在最近一次停服之后）
```

**启动/停止速查**：
- 启动：双击 `launcher\launcher.bat`（或 `python launcher\launcher.py`）→ 自动起服+隧道+心跳
- 停止：控制台 Ctrl+C（优雅：发 `stop` → 等退出 → 推世界 → 拆隧道）
- exe：双击 `launcher\dist\mc-launcher.bat`；停止用 `taskkill /IM mc-launcher.exe /F`

---

## 用户待办（阻塞项）

1. **【必须】playit 后台**：按 T1 专节的 4 步操作（账户状态 → 隧道绑定 → 开关隧道/重建 → 支持工单）。这是 C1/C3/T8 的唯一阻塞。
2. **【可选】真实 1.12.2 客户端**连 `lr-errors.tun.ply.gg` 做 C2 终验（playit 修好后）。
3. **【决策】T7 安全加固**：照 02_TASKS.md T7 步骤自行执行（建议加我那道 :2222 双实例保险），或在后续会话里授权我执行。当前「root 密码 raspberry + 无防火墙」的暴露面：Pi 在 CGNAT WiFi 后（100.70.138.90），公网直接打入可能性低，但局域网内是实洞。