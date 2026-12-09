# 00 · 从这里开始（给接手的小模型）

你接手的是一个**已经在真机上跑了一半**的项目：树莓派 3B 上已经部署好 WiFi 外网、playit 隧道代理、维护面板；PC 侧的游戏服务端（Forge 1.12.2）和 launcher 还没做。

**不要从零设计。** 所有架构决策已经定了（见 `01_STATE.md` 的「已定方案」），你的工作是按 `02_TASKS.md` 从上往下做，每做完一条就跑它写的验证命令。

---

## 30 秒读懂现状

| 东西 | 状态 | 在哪 |
|------|------|------|
| 树莓派 3B | ✅ 在线，WiFi 有外网，SSH 免密可用 | `root@192.168.10.2` |
| playit 隧道代理 | ✅ 已装已绑定账号，隧道 `lr-errors.tun.ply.gg` 已建 | Pi 的 `/opt/playit`，systemd `playit` |
| 维护面板 | ✅ 已部署可用，只在 Pi 本机 8080 监听 | `mcpanel.py` + systemd `mcpanel` |
| 面板公网访问 | ✅ **https://rpi3b-mc.YOUR-TAILNET.ts.net**（Tailscale Funnel，自动 HTTPS） | Tailscale 1.106.4 |
| 公网访问 MC | ❌ playit 侧故障（agent 控制会话建不起来） | 见 T1 |
| Forge 1.12.2 服务端 | ✅ PC 侧，launcher 拉起，`Done (0.9s)` | T3/T4 |
| PC 侧 launcher | ✅ 起服 / 反向隧道自愈 / 心跳 / 命令回路 | T5 |
| 世界存储/同步/备份 | ✅ Pi `/srv/mc/world` + `/srv/mc-backups` | T6 |

---

## 铁律（违反会被打回）

1. **先读再改**：动任何文件前先 `read` 它。没读过就改 = 不合格。
2. **一次一件事**：一条任务一个改动，不顺手重构、不改名、不升级依赖。
3. **改完立刻验证**：跑任务卡里写的验证命令，把**真实输出**贴进 `HANDOFF.md`。没有输出 = 没做完。
4. **不许说「应该可以」**：要么有命令输出证明，要么写「未完成，卡在 X」。
5. **同一问题连续失败两次 → 停手**，写下「现象 / 已试 / 判断」三行，标 `BLOCKED`。
6. **不碰 Pi 的网络配置**：不要改 `/etc/network/interfaces*`、不要动 `pi-wifi.service`、**不要重启 Pi**（远端无串口，重启失败就彻底失联）。
7. **不删文件**：要替换就 `mv 旧文件 旧文件.bak-时间戳`。
8. **产物放项目目录**：临时脚本放 `rpi3b-mc-server/.scratch/`，不要扔工作区根目录。

---

## 你手上有什么工具

**跑命令到 Pi**（唯一推荐方式，已用免密密钥，不需要密码）：

```powershell
wsl -d Ubuntu-24.04 bash /mnt/c/Users/Aa140/Documents/deepseek-harness/default-workspace/rpi3b-mc-server/handoff/tools/run.sh /mnt/c/Users/Aa140/AppData/Local/Temp/pi/probe.sh
```

先在 Windows 上把要执行的脚本写成 LF 换行文件（`[IO.File]::WriteAllText(path, text -replace "`r`n","`n")`），再交给 `run.sh`。

**传文件到 Pi**（Pi 上**没有 scp/sftp**，别试 `scp`）：

```powershell
wsl -d Ubuntu-24.04 bash .../handoff/tools/push.sh "C:\local\file" /usr/local/sbin/dest
```

**一键体检**：

```powershell
wsl -d Ubuntu-24.04 bash .../handoff/tools/run.sh .../handoff/tools/health.sh
```

---

## 第一件事（5 分钟）

1. 跑 `tools/health.sh`，确认输出里 `pi-wifi / playit / mcpanel` 三个都是 `active`。
2. 打开 `02_TASKS.md`，从 **T1** 开始。
3. 每完成一条，在 `HANDOFF.md`（你自己新建，或追加在 `02_TASKS.md` 末尾）写 3 行：改了什么 / 验证命令 / 输出摘要。

## 完成的标准

`03_ACCEPTANCE.md` 里 12 条全部 PASS。你写完，明天由我（lead）按那份清单逐条复跑验收。**清单没 PASS 就不要宣布完成。**
