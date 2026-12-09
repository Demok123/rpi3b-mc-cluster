# 02 · 任务卡（从上往下做）

**优先级**：`P0` 不做完项目等于没通；`P1` 决定可用性；`P2` 打磨与加固。
时间不够就只做 P0 + P1，**别跳着做 P2 而留下 P0**。

每张卡都有「验证」。**验证不过就不算完成**，把真实输出写进 `HANDOFF.md`。

---

## T1 · P0 · 打通 playit 公网回源（需要用户配合一次）

**目标**：公网能通过 `lr-errors.tun.ply.gg:25565` 访问到 Pi 的 `127.0.0.1:25565`。

**现状证据**（已在真机取到）：
- 域名解析正常 → `147.185.221.218`
- TCP 能连上，但立刻被关闭
- playit 日志：`account_status="email_not_verified"`
- 19:01 之后的公网连接**在 playit 日志里完全没有记录** → 边缘根本没把流量转给 agent

**步骤**：
1. 让用户在浏览器打开 https://playit.gg/account ，完成**邮箱验证**。
2. 在 Pi 上重启 agent 让它重新注册：
   ```bash
   systemctl restart playit && sleep 8
   grep -a 'tunnels loaded' /var/log/playit/playit.log | tail -2
   ```
3. 起一个临时回源服务做验证（PC 侧，见 T2 脚本），再发一个公网请求。

**验证**：
```bash
# Pi 上
tail -5 /var/log/playit/playit.log        # 期望出现 email_verified 或 tunnel_count=1 且无 ConnectionRefused
# PC 上（T2 脚本起好临时服务后）
curl.exe -sS --max-time 15 http://lr-errors.tun.ply.gg:25565/marker.txt
# 期望输出：FORGE-PLACEHOLDER-OK
```

**失败处理**：
- 日志仍 `email_not_verified` → 回 T1 步骤 1，别往下做。
- 日志出现 `ConnectionRefused 127.0.0.1:25565` → 反向隧道没起（T2 脚本的第 2 步）。
- 日志完全没新增 → 隧道没绑到本 agent。让用户在 playit 后台检查该隧道挂的 agent 是不是 `rpi3b-mc`（id `d2fb235d-...`）。
- 连续两次不同原因失败 → 标 `BLOCKED`，写三行结论，停手。

---

## T2 · P0 · 隧道自测脚本（**已经写好了，你只需验证**）

**目标**：确认 `handoff/tools/tunnel-selftest.ps1` 能正确区分「我们这边坏了」和「playit 那边坏了」。

**这个脚本已经存在并验证过**，它做三件事并输出三段结论：
- `LOCAL`：PC `127.0.0.1:25566` 的临时 HTTP 服务能不能自己访问到
- `PI`：经反向隧道，Pi 的 `127.0.0.1:25565` 能不能回源到 PC（**这一段已实测 OK**）
- `PUBLIC`：公网 `lr-errors.tun.ply.gg:25565` 能不能打进来

**步骤**：
```powershell
powershell -ExecutionPolicy Bypass -File "C:\Users\Aa140\Documents\deepseek-harness\default-workspace\rpi3b-mc-server\handoff\tools\tunnel-selftest.ps1"
```

**验证**：
- **现在（隧道修好前）期望**：`LOCAL=OK`、`PI=OK`、`PUBLIC=FAIL`，退出码 1。这证明代码侧没问题。
- **T1 修好后期望**：三条全 `OK`，退出码 0。

**如果 `PI=FAIL`**：先确认 Pi 上没有别的进程占着 25565（`ss -tlnp | grep 25565`），再确认脚本里 `-R 127.0.0.1:25565:127.0.0.1:25566` 没写错。

**不要重写这个脚本**。它里面有两处已踩过的坑（PowerShell 传 Windows 路径给 wsl 会吃掉反斜杠；只能用 `wslpath` 之外的方式转换），重写会重新踩。

---

## T3 · P0 · 准备 Forge 1.12.2 运行环境（PC 侧）

**目标**：`launcher/server/` 下有一套能启动的 Forge 1.12.2 服务端。

**关键事实**：
- PC 上现装的是 **Java 21**（Oracle），**Forge 1.12.2 跑不了 Java 21**，必须用 **Java 8**。
- 没有管理员权限，所以**不要用安装包**，用便携版 JRE8 解压即用。

**步骤**：

1. 建目录：
   ```
   rpi3b-mc-server/launcher/jre8/
   rpi3b-mc-server/launcher/server/
   ```

2. 下载便携 JRE8（Windows x64，约 40 MB）并解压到 `launcher/jre8/`：
   ```powershell
   $u = "https://api.adoptium.net/v3/binary/latest/8/ga/windows/x64/jre/hotspot/normal/eclipse?project=jdk"
   curl.exe -L -o "$env:TEMP\jre8.zip" $u
   Expand-Archive "$env:TEMP\jre8.zip" -DestinationPath "rpi3b-mc-server\launcher\jre8" -Force
   ```
   解压后应存在 `launcher/jre8/*/bin/java.exe`（目录名形如 `jdk8u4xx-bxx-jre`）。

3. 验证 JRE8：
   ```powershell
   Get-ChildItem rpi3b-mc-server\launcher\jre8 -Recurse -Filter java.exe | Select-Object -First 1 -ExpandProperty FullName
   & <上面那个路径> -version
   # 期望：java version "1.8.0_4xx"
   ```

4. 下载 Forge 安装器：
   ```powershell
   curl.exe -L -o rpi3b-mc-server\launcher\server\forge-installer.jar "https://maven.minecraftforge.net/net/minecraftforge/forge/1.12.2-14.23.5.2859/forge-1.12.2-14.23.5.2859-installer.jar"
   ```

5. 安装服务端（用 JRE8 的 java，工作目录 `launcher/server`）：
   ```powershell
   & <jre8\bin\java.exe> -jar forge-installer.jar --installServer
   ```

6. 写 `launcher/server/eula.txt`：内容 `eula=true`。

7. 写 `launcher/server/server.properties`（**端口必须是 25566**）：
   ```properties
   server-port=25566
   server-ip=127.0.0.1
   online-mode=true
   max-players=20
   view-distance=8
   simulation-distance=6
   level-name=world
   difficulty=2
   enable-command-block=true
   motd=RPi3B Hosted Forge 1.12.2
   ```

**验证**：`launcher/server` 下存在 `forge-1.12.2-14.23.5.2859.jar`（或 `libraries/` + `forge-...-universal.jar`），且 `EULA`/`server.properties` 就位。

**失败处理**：安装器报 `Unsupported class file major version` → 你用的不是 JRE8，回到步骤 3 确认真实路径。

---

## T4 · P0 · 手动起服，确认能连

**目标**：不写 launcher，先把服务端起起来，证明 Forge 本身没问题。

**步骤**：
```powershell
cd rpi3b-mc-server\launcher\server
& <jre8\bin\java.exe> -Xms512M -Xmx2048M -jar forge-1.12.2-14.23.5.2859.jar nogui
```

**验证**：
1. 控制台出现 `Done (xx.xxxs)! For help, type "help"`。
2. 另一个终端：
   ```powershell
   (New-Object System.Net.Sockets.TcpClient).Connect('127.0.0.1',25566); "TCP OK"
   ```
3. 起反向隧道后，从 Pi：
   ```bash
   timeout 3 bash -c 'cat < /dev/tcp/127.0.0.1/25565' ; echo "exit=$?"
   ```
   **期望**：不是 `Connection refused`（MC 会发握手/CB 状态，读到数据或超时都算通）。

**失败处理**：`Failed to bind to port` → 25566 又被占了，换 25567 并同步改 `01_STATE.md` 与隧道映射。

**收尾**：`stop` 关服，确认世界目录 `server/world/` 生成。

---

## T5 · P1 · launcher v0.1（PC 侧，Python）

**目标**：一个能双击的 `launcher.py`（后续再打包 exe），做四件事：
1. 启动/停止 Forge（用 T3 确定的 JRE8 绝对路径）
2. 维持反向 SSH 隧道（断了自动重连，退避 5→10→20→40s）
3. 每 5s 向面板推心跳：`{"server":"forge","version":"1.12.2","tps":<若有>,"players":<若有>,"mem_mb":<进程内存>}`
   ```
   POST http://192.168.10.2:8080/api/agent/heartbeat
   Header: X-Agent-Token: CHANGE_ME_AGENT_TOKEN
   ```
4. 轮询 `GET /api/agent/commands`（同 header），执行 `mc_start|mc_stop|mc_restart`，执行后清空。

**约束**：
- 只用 Python 标准库（`subprocess`、`threading`、`urllib.request`、`json`、`tkinter` 可选）。
- 所有子进程用 argv 列表，**不要拼 shell 字符串**。
- 日志写 `launcher/logs/launcher-YYYYMMDD.log`。
- 不许把 Token 写死在多个地方，只读 `/etc/mcpanel/config.json` 不行（那是 Pi 的），本地存 `launcher/config.json`。

**验证**：
1. `python launcher.py` 启动后：Forge 起来、隧道建立、面板 `/` 上「游戏服」变成「在线」且玩家/TPS 有值。
2. 面板点「重启」→ launcher 日志出现 `command=mc_restart`，服务端确实重启。
3. 拔掉隧道（`taskkill` 掉 ssh 进程）→ 30s 内 launcher 自动重建，面板恢复「在线」。

---

## T6 · P1 · 世界存档放 Pi + 同步

**目标**：世界存档主副本在 Pi `/srv/mc/world`，PC 只是运行副本。

**方案（简单可靠，别搞花活）**：
- 启动前：PC 从 Pi **拉**世界（`ssh ... "tar -czf - -C /srv/mc world"` → 本地解压）
- 停止后：PC 向 Pi **推**世界（`tar -czf - world | ssh ... "tar -xzf - -C /srv/mc"`）
- 传输走 `192.168.10.2`（网线直连，约 10 MB/s）

**验证**：
1. PC 上建一个新方块/新玩家 → 停服 → Pi `/srv/mc/world` 里 `level.dat` 的 mtime 更新。
2. `POST /api/backup`（面板按钮）→ `/srv/mc-backups/` 出现新 tar.gz，面板列表能看到。

**注意**：`tar` 通过 ssh 传输时不要用 `scp`（Pi 没有）。用 `tar -czf - | ssh ... 'tar -xzf - -C dir'`。

---

## T7 · P2 · Pi 安全加固

**目标**：把「root 密码 raspberry + 无防火墙」这个洞补上。

**步骤（顺序不能反，先保证密钥能登再禁用密码）**：
1. 确认密钥登录可用（`tools/run.sh` 能跑通 = 可用）。
2. 写 `/etc/ssh/` 对应配置：dropbear 用 `/etc/default/dropbear` 加 `-s`（禁密码）**或** `DROPBEAR_EXTRA_ARGS="-s"`；改完 `systemctl restart dropbear` 前**先用另一条已连上的会话确认新配置不锁死**。
3. 改 root 密码为强随机（`chpasswd`）。
4. 装 `nftables` 只放行 22 + 面板（面板本来只听 loopback，不用开）。

**验证**：新开一个 SSH（带密钥）能进；`ssh -o PreferredAuthentications=password` 被拒。
**失败处理**：如果密钥登录有任何异常，**立即回滚**，先不加固。

---

## T8 · P2 · 面板走公网 + 端到端验收

**目标**：面板可从公网访问，且全链路跑通。

**步骤**：
1. 让用户在 playit 后台加隧道：**类型优先 HTTPS/Web**（TCP 是明文，登录密码会裸奔），本地 `127.0.0.1:8080`。
2. 拿到域名后，浏览器打开，用密码 `CHANGE_ME_PANEL_PASSWORD` 登录，确认能看数据。
3. 跑 `03_ACCEPTANCE.md` 全部 12 条。

---

## 收尾：写 HANDOFF

在 `rpi3b-mc-server/handoff/HANDOFF-RESULT.md` 写：
- 每条任务：`PASS / FAIL / BLOCKED` + 一句证据（命令 + 关键输出）
- 你新加的文件清单
- 未完成项与卡点（三行：现象 / 已试 / 判断）
- 你改过的 Pi 上的文件（要让验收人知道你动了什么）
