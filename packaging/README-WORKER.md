# 分布式预生成 Worker · 部署包

这是给你**其它电脑**用的最小部署包。目标：让多台机器一起生成世界，Pi 只负责派活、验收、合并。

## 里面有什么

| 文件 | 作用 |
|------|------|
| `gen_worker.py` | worker 主程序（领任务 → 生成 → 上传 → 通知合并） |
| `region_verify.py` | 区块校验器（Pi 侧用的，放这里供你本地自检） |
| `config.example.json` | 需要你填的配置模板 |
| `README-WORKER.md` | 本文件 |

## 前置条件

1. **Java 8**（不是 21）——打包一份便携 JRE8，或指向已有路径
2. **Forge 1.12.2 服务端**：`forge-1.12.2-14.23.5.2859.jar` + `minecraft_server.1.12.2.jar` + `libraries/`
3. 能 SSH 到 Pi（同一网段或 tailnet），并有对应私钥
4. 硬盘 ≥ 2 GB 空闲

## 配置 `config.json`

```json
{
  "pi_host": "192.168.10.2",
  "agent_token": "<在 Pi 上执行 mcpanel show-agent-token 获取>",
  "ssh_exe": "C:\\Windows\\System32\\OpenSSH\\ssh.exe",
  "ssh_key": "C:\\Users\\<你>\\.ssh\\mcpanel_ed25519",
  "java": "C:\\path\\to\\jre8\\bin\\java.exe",
  "server_dir": "C:\\path\\to\\server",
  "gen_panel_port": 18081,
  "pi_world_dir": "/srv/mc/world"
}
```

`gen_panel_port` 是 worker 自己开的本地转发端口（面板只监听 Pi 的 loopback），**每台 worker 用不同端口**，避免和 launcher 的 18080 冲突。

## 目录结构

```
<worker目录>/
├─ gen_worker.py
├─ config.json
├─ jre8/                    ← Java 8
├─ server/                  ← Forge 服务端
│   ├─ forge-1.12.2-14.23.5.2859.jar
│   ├─ minecraft_server.1.12.2.jar
│   ├─ libraries/
│   └─ world/level.dat      ← 由 launcher 同步过来（保证 seed 一致）
└─ genwork/                 ← worker 自动创建，生成时用
```

**关键**：`server/world/level.dat` 必须是从 Pi 同步下来的那份（launcher 启动时会拉），否则生成的地形和主世界 seed 不一致。

## 运行

```powershell
# 领一个任务就退出（适合手动跑）
python gen_worker.py --once --name pc2

# 常驻，没任务时每 15 秒问一次
python gen_worker.py --loop --name pc2 --idle-sleep 15
```

成功后日志形如：

```
[12:37:00] panel tunnel up on http://127.0.0.1:18081
[12:37:00] job -2_-2 -> region (-2, -2)
[12:37:11] server ready in 10.7s
[12:37:20] generated r.-2.-2.mca (3.9 MB), uploading ...
[12:37:21] complete: {'ok': True, 'merged': ['r.-2.-2.mca'], 'skipped': [], 'rejected': []}
```

## 在 Pi 上派活

面板 → 「分布式预生成」：

1. 打开 **允许 worker 领取任务**
2. 建议同时打开 **上传必须通过区块校验**（不通过就不合并）
3. 填 region 范围（1 region = 32×32 区块）→ 创建任务

或者用 API：

```bash
curl -b cookie -X POST -H 'Content-Type: application/json' \
  -d '{"r0":[-2,-2],"r1":[2,2]}' http://127.0.0.1:8080/api/gen/jobs
```

## 已知限制

- 同一台机器不要同时开两个 worker（会抢同一个 region 的租约，虽然不会冲突但浪费）
- 生成时 CPU 会跑满一个核，约 15 秒/region
- 合并要求主服务端已停止（面板会拒绝，并提示先点「停止」）
- 已存在的 region 不会被覆盖（面板返回 `skipped`）
