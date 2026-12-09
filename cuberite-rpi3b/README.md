# Cuberite RPi3B Extreme Optimized Server

## 概述

专为 **Raspberry Pi 3 Model B** (1GB RAM, Cortex-A53) 编译和优化的 Cuberite Minecraft服务端。

### 为什么选Cuberite？

| 指标 | Paper (Java) | Cuberite (C++) |
|------|-------------|----------------|
| **空闲RAM** | ~200MB | **<30MB** |
| **MC可用RAM** | ~600MB | **~770MB** |
| **启动时间** | ~30秒 | **<3秒** |
| **CPU效率** | JVM开销大 | **原生机器码** |
| **5人TPS** | 勉强15-18 | **稳定20** |
| **MC版本** | 全版本 | 1.8-1.12.2 |

> ⚠️ Cuberite仅支持MC 1.8-1.12.2协议。客户端需使用对应版本的Minecraft Java Edition。

## 项目结构

```
cuberite-rpi3b/
├── docker/
│   └── Dockerfile              # ARM64交叉编译环境
├── config/
│   ├── settings.ini            # 极端优化服务器配置
│   └── world.ini               # 世界生成/实体限制优化
├── plugins/
│   └── RPi3BOptimizer.lua      # TPS监控+内存看门狗+自动备份
├── scripts/
│   ├── cross-compile.sh        # Docker内交叉编译脚本
│   └── build-and-deploy.ps1    # Windows一键构建+部署
├── output/                     # 构建产物 (gitignored)
└── README.md                   # 本文件
```

## 快速开始

### 前提条件

- **Docker Desktop for Windows**（WSL2后端）
- 或任何Linux机器 + `gcc-aarch64-linux-gnu`工具链

### 构建

```powershell
# Windows PowerShell
cd cuberite-rpi3b\scripts
.\build-and-deploy.ps1 -BuildOnly
```

输出: `output/cuberite-rpi3b.tar.gz` (~15-25MB)

### 部署到RPi3B

```powershell
# 确保树莓派已启动且网络可达 (192.168.10.2)
.\build-and-deploy.ps1 -DeployOnly -TargetIP 192.168.10.2
```

脚本会自动：
1. SCP传输二进制+配置+插件到树莓派
2. 解压安装到 `/home/mc/server/`
3. 创建systemd服务或rc.local启动项
4. 设置文件权限

### 手动部署（不用PowerShell脚本）

```bash
# 在RPi3B上执行
cd /tmp
tar -xzf cuberite-rpi3b.tar.gz

mkdir -p /home/mc/server/{bin,config,plugins,worlds}
cp package/bin/Cuberite /home/mc/server/bin/
cp config/settings.ini /home/mc/server/config/
cp config/world.ini /home/mc/server/config/
cp plugins/RPi3BOptimizer.lua /home/mc/server/plugins/

# 启动
cd /home/mc/server
./bin/Cuberite --config config/settings.ini
```

## 内置优化清单

### settings.ini
- `ViewDistance=4` — 最小视距
- `MaxPlayers=8` — 限制玩家数防止OOM
- `StorageEngine=SQLite` — 比LevelDB省内存
- `WebAdmin=false` — 禁用Web管理面板（省20MB RAM）
- `SaveInterval=300` — 5秒保存间隔减少SD卡I/O

### world.ini
- `MaxMobs=30`, `MaxAnimals=15` — 激进实体限制
- `MonsterSpawnRate=0.3` — 降低怪物生成率
- `FluidFlowRate=2` — 限制水流计算
- `AllowFireSpread=false` — 禁用火焰传播
- `MergeXPOrbs=true` — 合并经验球减少实体数

### RPi3BOptimizer.lua插件
- **TPS监控**: 每5秒检测，低于14 TPS自动降低刷怪率
- **内存看门狗**: 超过900MB强制卸载远端区块+GC
- **自动备份**: 每小时tar.gz备份，保留最近5份
- **玩家方块验证**: 限制每秒方块变更数防卡顿

### 编译优化 (cross-compile.sh)
```
-march=armv8-a+crc -mtune=cortex-a53 -O2 -pipe -ftree-vectorize
```
针对Cortex-A53指令集特化，启用CRC32和NEON向量化。

## 客户端连接

### 局域网内（同一网络）
1. 启动 Minecraft Java Edition **1.8 - 1.12.2**
2. 多人游戏 → 直接连接
3. 地址: `192.168.10.2:25565`

### 公网访问（playit.gg隧道）
部署脚本自动安装并配置 [playit.gg](https://playit.gg) 免费TCP隧道：

```bash
# SSH进入树莓派后启动隧道
sudo systemctl start playit

# 查看你的公网地址（会显示类似 tcp://abc123.playit.gg:54321）
journalctl -u playit | grep "playit.gg"
```

玩家用这个公网地址连接，无需端口转发、无需公网IP。

> ⚠️ playit.gg免费层有带宽限制（~1Gbps/月），对MC来说完全够用。如需固定域名，注册免费账号后编辑 `/etc/playit/config.toml` 中的 `custom_domain`。

## 故障排查

| 问题 | 解决方案 |
|------|---------|
| Docker构建失败 | 确保Docker Desktop使用WSL2后端 |
| SSH连不上 | 检查网线、PC IP是否为192.168.10.1 |
| 客户端连不上 | 确认MC版本在1.8-1.12.2范围内 |
| TPS低 | 进一步降低ViewDistance到3，或MaxPlayers到4 |
| 内存不足 | 检查world.ini中实体限制是否生效 |
| playit.gg没地址 | `journalctl -u playit -f` 查看日志，等30秒 |
| playit.gg断了 | `sudo systemctl restart playit`，地址会变 |

## License

Cuberite本身为Apache 2.0许可。本项目配置和插件为MIT许可。