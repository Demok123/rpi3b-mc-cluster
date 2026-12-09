# 恢复流程（Pi 断电后，你回来后照这个来）

## 你只需要做一件事

**给树莓派断电再上电**（拔掉电源，等 3 秒，插回去）。等 40 秒。

然后跟我说一句「开机了」，剩下的我全部做完。

> 为什么必须物理上电：树莓派 3B 没有电源键、不支持 WoL、没有 RTC 唤醒。软件层面关掉的机器，只能靠人。
> **这也是为什么我把面板的「关机」功能默认禁用了**（详见事故记录）。

## 我接下来会自动做的（你不用管）

1. 确认 SSH / 三个服务起来
2. 用 `push.sh` 部署新版面板（**必须看到 `PUSH OK` + sha256**，否则中止）
3. 确认 `allow_shutdown=false` 生效：`POST /api/power {"action":"shutdown"}` 必须返回 **403**
4. 测「重启排程 → 取消」链路（用 `systemd-run` 定时器，30 分钟档，30 秒内取消，**绝不真的重启**）
5. 装 Tailscale + 开启 Funnel，让面板拿到一个公网 HTTPS 地址
6. 跑 launcher 的 D1/D2（起服 + 杀隧道自愈）
7. 出 `ACCEPTANCE-REPORT.md`

## 安全提醒（在你回来之前）

Pi 上现在跑的面板是**上一版**（关机走 `/usr/sbin/shutdown`，没有禁用开关）。
**不要先去点面板上的「关机」**。重启也一样别点，等我把新版部署上去。

## 如果你想让「远程关机」真正可用

买一个 **WiFi 智能插座**（¥30 级别即可，米家/Tuya 都行），接到树莓派电源上。然后：
1. 插座 App 负责**上电**
2. 面板负责**安全关机**（2 分钟倒计时 + 可取消）
3. 我在 `/etc/mcpanel/config.json` 里把 `allow_shutdown` 改成 `true`

这样才是完整的远程开关机闭环。在此之前，「关机」按钮会一直是禁用状态——这是故意的。

---

## 附：完整手动恢复命令（万一我不在）

```powershell
# 0. 前提：Pi 已上电，能 ping 通 192.168.10.2
ping -n 2 192.168.10.2

# 1. 体检
wsl -d Ubuntu-24.04 bash /mnt/c/Users/Aa140/Documents/deepseek-harness/default-workspace/rpi3b-mc-server/handoff/tools/run.sh /mnt/c/Users/Aa140/Documents/deepseek-harness/default-workspace/rpi3b-mc-server/handoff/tools/health.sh

# 2. 部署新版面板（注意：路径用正斜杠）
wsl -d Ubuntu-24.04 bash /mnt/c/Users/Aa140/Documents/deepseek-harness/default-workspace/rpi3b-mc-server/handoff/tools/push.sh "C:/Users/Aa140/Documents/deepseek-harness/default-workspace/rpi3b-mc-server/panel/mcpanel.py" /usr/local/sbin/mcpanel
# 必须看到 PUSH OK 并带 sha256；没看到就停下

# 3. 重启面板并确认
#    （把下面这段存成 .sh，用 tools/run.sh 执行）
#    python3 -m py_compile /usr/local/sbin/mcpanel && systemctl restart mcpanel && sleep 2 && systemctl is-active mcpanel
```
