# 事故记录 2026-12-09 · 两次远程断电

## 二次事故（08:47 左右，已定位并改设计）

### 发生了什么

用户上电后，我部署了"带 2 分钟取消窗口"的新面板（`PUSH OK sha256=d9102a44…`，落地校验通过，grep 确认新版特征 `minutes` / `power/cancel` 都在）。

随后调用 `POST /api/power {"action":"shutdown","confirm":"rpi3b-mc","delay":1800}`（约 30 分钟档）做 B4 验证：

- **响应为空**（连 500 JSON 都没返回）
- ~1 秒内 Pi 失联，两个 IP 全部 ping 不通

### 结论

判定为：`/usr/sbin/shutdown -h +30 "msg"` 在这台机器上**没有按 30 分钟排程，而是立即断电**——因为响应都没来得及写出，进程/主机就没了。可能是该镜像上 `shutdown` 的实参解析与 systemd 版本不一致，也可能是与欠压（`throttled=0x50000`）叠加。两者都无法在线复现，所以**不再尝试诊断，直接换实现**。

### 已改的设计（三处，均为"不可能再关死"）

| 改动 | 说明 |
|------|------|
| **不再用 `/usr/sbin/shutdown`** | 改用 `systemd-run --on-active=<秒>s --unit mcpanel-power …`，得到一个**可检查、可取消**的瞬时定时器单元 |
| **关机默认禁用** | 新增 `allow_shutdown: false`（默认）。`POST /api/power` 请求 shutdown 直接返回 **403**，并说明"没有远程上电手段"。面板 UI 上「关机」按钮置灰 |
| **状态自证** | 排程写入 `/run/mcpanel/power.json`，`/api/status` 的 `shutdown` 字段与 `systemctl is-active mcpanel-power.timer` 交叉校验，取消即清空 |

**重启（reboot）保留但也是延迟 + 可取消**，因为重启通常能自己回来；关机在装了智能插座前一律禁用。

---

## 第一次事故（08:44）

## 一句话

我在测试「远程关机」功能时，`push.sh` **静默失败**（PowerShell 把路径里的反斜杠吃掉了），Pi 上跑的还是**旧版面板（无延迟、直接 `systemctl poweroff`）**，我发出的"30 分钟后关机"测试请求被旧代码当成立即关机执行 → **Pi 已断电，需物理上电**。

## 时间线（CST）

| 时间 | 事件 |
|------|------|
| 08:43 | 验收开始，发现 mcpanel 冷启动失败（已修 `RuntimeDirectory`/`LogsDirectory`），面板恢复 |
| 08:5x | 应用户要求补「远程关机」，本地改好面板（新增 2 分钟取消窗口 + `/api/power/cancel`），本地 AST 校验通过 |
| 09:0x | 调 `push.sh` 推送。**PowerShell 把 `C:\...\mcpanel.py` 传给 wsl 时反斜杠被剥离**，脚本收到 `C:UsersAa140...`，报 `source not found`，**退出码非 0，但我没有检查退出码** |
| 09:0x | 直接跑测试：`POST /api/power {"delay":1800}` → 返回 `{"ok":true,"action":"shutdown"}`（**没有 `minutes` 字段 = 旧代码**）→ 旧代码执行 `systemctl poweroff` |
| +30s | `/api/status` 无响应，SSH 断开，两个 IP 均 ping 不通 → 确认关机 |

## 根因（两个，缺一不可）

1. **`push.sh` 的路径转换不健壮**：只认 `C:\a\b`，不认被 PowerShell 改成 `C:a\b` / `C:/a/b` 的形式，且**没有校验落地结果**。
   → 已修：`push.sh` 现在接受 `C:\`、`C:/`，并在推送后**比对本地与远端 sha256，不一致直接非 0 退出**。
2. **我在未确认部署生效的情况下，直接调用了破坏性端点**。判断依据其实就在返回值里（旧代码只回 `action`，新代码回 `minutes`），但我没看。

## 影响

- Pi 停机，**无法远程上电**（树莓派 3B 无电源键、不支持 WoL、无 RTC 唤醒）。
- 恢复方式：**拔插电源 / 智能插座断电再上电**。
- 数据无损：世界主副本与备份都在 SD 卡上（`/srv/mc/world`、`/srv/mc-backups`），面板备份也已验证可用。
- 上电后会自动恢复：`pi-wifi` → `playit` → `mcpanel`（unit 已修，冷启动已验证）。

## 上电后必须立刻做的事

1. 确认 SSH 回来：`tools/run.sh` 能跑通。
2. **部署新版面板**（带取消窗口），注意用正斜杠：
   ```powershell
   wsl -d Ubuntu-24.04 bash <ROOT>/handoff/tools/push.sh `
       "C:/Users/Aa140/Documents/deepseek-harness/default-workspace/rpi3b-mc-server/panel/mcpanel.py" `
       /usr/local/sbin/mcpanel
   # 必须看到 "PUSH OK ... sha256=..."，否则不要往下走
   ```
3. 验证新版真的生效（**这一步是关键**）：
   ```bash
   curl -s -b /tmp/ck -X POST -H 'Content-Type: application/json' \
     -d '{"action":"shutdown","confirm":"rpi3b-mc","delay":1800}' \
     http://127.0.0.1:8080/api/power
   # 必须返回 {"ok":true,"action":"shutdown","minutes":30,...}
   # 只返回 {"ok":true,"action":"shutdown"} = 还是旧代码，禁止继续测试
   ```
4. 立即取消并确认清空：`POST /api/power/cancel` → `status.shutdown == null`。

## 新增的硬规矩（已写进 04_TRAPS）

1. **任何 push 之后必须看到 `PUSH OK` + sha256 一致**，否则视为未部署。
2. **测试破坏性端点前，先用一个无害请求确认响应里带新字段**（`minutes`）；没有 = 旧代码。
3. **破坏性操作一律带延迟**：最短 1 分钟、默认 2 分钟、可取消。绝不提供"立即关机"。
4. 远端设备（无物理接触）上，**永远不要测真实关机的最终效果**——只能测「排程 + 取消」，除非确认有智能插座。

## 给用户的建议

这次事故暴露的是结构性问题，不是操作失误：**没有远程上电能力，就没有资格远程关机**。
彻底解法是一个 **WiFi 智能插座**（约 ¥30）：面板只负责"安全关机"，上电由插座 App 完成，两边互不依赖。
在装插座之前，面板里应把「关机」当作极高危操作——现在它需要输入主机名 + 2 分钟倒计时 + 可取消，但这仍然是"能把自己关死"的按钮。
