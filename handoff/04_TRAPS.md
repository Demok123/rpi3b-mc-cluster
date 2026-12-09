# 04 · 踩坑清单（我已经替你踩过，别再踩一遍）

## 平台/环境类

1. **这台 PC 的 25565 端口绑不上**
   `bind` 报 `WinError 10013`，但 `netstat` 看不到占用者、`netsh interface ipv4 show excludedportrange` 也没列（HNS/Docker 的隐式保留）。
   → **PC 侧服务端一律用 25566**。别浪费时间排查，我已经查过了。

2. **Pi 上没有 `scp` / `sftp`**
   Pi 只装了 dropbear，没有 openssh-client，`scp`、`scp -O` 都会失败（报 `bash: scp: command not found` 或 `sftp-server: No such file`）。
   → 传文件用 `handoff/tools/push.sh`（走 `ssh 'cat > dest'`），或 `tar -czf - | ssh 'tar -xzf -'`。

3. **Windows 上的 Rust 编译链是坏的**
   `cl.exe` 报 `D8050 未能将命令行放入调试记录中`。任何 `cargo build/test` 在 Windows 上都会挂在链接阶段。
   → 一律用 WSL：`wsl -d Ubuntu-24.04 bash -lc '...'`。里面 rustc/cargo 已装好（`/root/.cargo`）。

4. **WSL 里 `apt-get update` 会报 nvidia 相关的 dpkg 错误**
   那是 WSL 自带的坏包，**不影响** `libsqlite3-dev` 装上。若 `cargo` 链接报 `unable to find library -lsqlite3`，执行：
   ```bash
   ln -sf /usr/lib/x86_64-linux-gnu/libsqlite3.so.0 /usr/lib/x86_64-linux-gnu/libsqlite3.so
   ```

5. **PowerShell 里 `wsl ... | tail` 的坑**
   `wsl -d Ubuntu-24.04 bash x.sh | tail -20` 里的 `tail` 是 **Windows 的 tail**（不存在），会报 `CommandNotFoundException`，而且会误导你以为命令失败了。
   → 让脚本自己写文件，然后读文件；或者 `wsl ... bash -lc 'cmd | tail'` 把管道放进引号内。

6. **DSH 的破坏性操作守卫**
   `rm -f`、`rm -rf`、`export PATH=...` 会被拦（报 `Destructive Guard`）。
   → 删文件用 `mv x x.bak-$(date +%s)`；改环境变量用 `env VAR=... cmd`。

## Pi 专属坑

7. **Pi 3B 只支持 2.4GHz WiFi**
   `5G HEREs Wifi` 它扫不到。不要试图切 5G，也不要改 `/etc/network/interfaces.d/wlan0.conf`。

8. **Pi 的系统时钟靠 `fake-hwclock`**
   没有 RTC，断网重启后时间是错的，表现为 `https` 报「certificate is not yet valid」。
   → 先看 `date`；错就先 `date -s '<正确时间>'`，等 NTP 恢复。`timedatectl` 会因为没 dbus 报错，**这是正常的**，用 `date` / `journalctl -u systemd-timesyncd`。

9. **WiFi 起来后默认路由不会自动加**
   `dhclient` 拿到 IP 但不加默认路由，必须由 `/usr/local/sbin/pi-wifi-up` 显式 `ip route replace default via <gw> dev wlan0 metric 50`。
   这个脚本是幂等的，可以随时手动跑一次。

10. **不要远程重启 Pi**
    没有串口、没有物理接触。重启后若网络没起来就彻底失联（要拔插电源或接 USB-TTL）。
    任何需要重启才能生效的改动（dropbear 配置、内核参数）**先想清楚回滚路径**。

11. **playit 日志不在 journald 里**
    隧道相关事件只写 `/var/log/playit/playit.log`，`journalctl -u playit` 只有服务启停。
    → 排查隧道问题一律看那个文件，`grep -a tunnel_state` / `grep -a New TCP Client`。

12. **playit 要求邮箱验证**
    日志里 `account_status="email_not_verified"` 时，隧道虽然会注册，但公网流量可能不放行。这是当前 P0 卡点的头号嫌疑。

## 面板专属坑

13. **面板只监听 `127.0.0.1:8080`**
    从 PC 的浏览器直接开 `http://192.168.10.2:8080` 是**打不开的**，这是设计如此（防止局域网裸奔）。
    → 只能在 Pi 本机 `curl` 测，或走隧道。

13b. **推送必须验证落地（血的教训，2026-12-09）**
    PowerShell 把 Windows 路径传给 `wsl.exe` 时会**吃掉反斜杠**，`push.sh` 收到 `C:Users...` 直接失败；如果没检查退出码，你会以为已部署，实际跑的还是旧代码。
    → 只用**正斜杠**传路径；每次 push 必须看到 `PUSH OK ... sha256=...`；脚本内部已加本地/远端 sha256 比对，不一致非 0 退出。

13c. **破坏性端点：先验证代码版本，再动手**
    `POST /api/power` 旧实现是**立即 `systemctl poweroff`**（无延迟），新实现返回里带 `minutes` 字段并有 2 分钟取消窗口。
    → 测试前先用一次无害请求确认响应里有 `minutes`；**没有就是旧代码，立刻停手**。
    → 树莓派没有电源键、不支持 WoL，关掉只能物理上电。远端设备上**永远不要测"真关机"的最终效果**，只测"排程 + 取消"。

14. **改面板必须走「源码 → push → 重启」三步**
    改 `panel/mcpanel.py` → `push.sh` 推到 `/usr/local/sbin/mcpanel` → `systemctl restart mcpanel`。
    直接改 Pi 上的那份会被下次 push 覆盖。

## Java / Forge 坑

15. **Forge 1.12.2 必须 Java 8**
    PC 上装的 Java 21（Oracle，在 PATH 里）会让 Forge 1.12.2 直接崩。launcher 里必须写死 `launcher/jre8/.../java.exe` 的绝对路径，不要用 `java`。

16. **`curl` 在这台 PC 上的别名不可靠**
    `Get-Command curl` 可能指向空壳。用 `curl.exe`（Windows 10+ 自带）。

---

## 当你卡住时

按这个顺序自检，不要瞎改：

1. `tools/health.sh` 三连是不是 active？
2. 最近改的那个服务的 `journalctl -u <unit> -n 30` 说了什么？
3. 端口在不在：`ss -tlnp`（Pi）/ `netstat -ano | findstr :25566`（PC）。
4. 隧道问题看 `/var/log/playit/playit.log`，不是 journald。
5. 连续两次失败 → 停手，写「现象 / 已试 / 判断」三行，标 `BLOCKED`。
