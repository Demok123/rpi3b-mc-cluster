# DietPi Deployment Package for RPi3B MC Server

## 📦 文件清单

本目录包含DietPi自动部署所需的所有文件：

```
dietpi-deployment/
├── dietpi.txt                 # DietPi配置文件（首次启动读取）
├── setup-mc-server.sh         # 首次启动脚本（安装Cuberite等）
└── README.md                  # 本说明文档
```

## 🚀 使用步骤

### 前提条件
- Raspberry Pi 3 Model B
- TF卡（16GB+，Class 10推荐）
- PC with SD card reader
- DietPi镜像已下载

### 步骤1：刷入DietPi镜像

1. **下载DietPi镜像**
   ```bash
   # RPi3B专用版本（ARMv8, Bullseye）
   wget https://dietpi.com/downloads/images/DietPi_RPi-ARMv8-Bullseye.img.xz
   ```

2. **解压镜像**
   ```bash
   # Windows (使用7-Zip)
   7z x DietPi_RPi-ARMv8-Bullseye.img.xz
   
   # Linux/Mac
   unxz DietPi_RPi-ARMv8-Bullseye.img.xz
   ```

3. **写入TF卡**
   - 使用Raspberry Pi Imager或balenaEtcher
   - 选择解压后的 `.img` 文件
   - 写入TF卡

### 步骤2：配置dietpi.txt

1. **挂载TF卡的boot分区**
   - Windows: 插入TF卡后自动识别为可移动磁盘
   - Linux: `mount /dev/sdX1 /mnt`

2. **复制配置文件**
   ```bash
   # 将 dietpi.txt 复制到TF卡根目录
   cp dietpi-deployment/dietpi.txt /path/to/tf-card/
   ```

3. **编辑配置（可选）**
   - 修改主机名、密码等
   - 调整网络配置（如果需要）

### 步骤3：准备首次启动脚本

1. **创建mc-server目录**
   ```bash
   mkdir -p /path/to/tf-card/mc-server
   ```

2. **复制Cuberite配置文件**
   ```bash
   # 从项目目录复制
   cp -r cuberite-rpi3b/config/* /path/to/tf-card/mc-server/config/
   cp -r cuberite-rpi3b/plugins/* /path/to/tf-card/mc-server/plugins/
   ```

3. **复制setup脚本**
   ```bash
   cp dietpi-deployment/setup-mc-server.sh /path/to/tf-card/
   chmod +x /path/to/tf-card/setup-mc-server.sh
   ```

### 步骤4：首次启动

1. **插入TF卡到RPi3B**
2. **连接网线**（PC IP设为192.168.10.1/24）
3. **上电启动**
4. **等待2-3分钟**让自动配置完成

### 步骤5：验证部署

1. **SSH连接**
   ```bash
   ssh root@192.168.10.2
   # 密码: raspberry（在dietpi.txt中配置）
   ```

2. **检查Cuberite状态**
   ```bash
   systemctl status cuberite
   journalctl -u cuberite -f
   ```

3. **测试MC客户端连接**
   - 服务器地址: `192.168.10.2:25565`
   - MC版本: 1.12.2

## 🔧 故障排查

### 问题1：无法SSH连接
```bash
# 检查网络配置
ip addr show eth0
ping 192.168.10.1

# 重启网络服务
systemctl restart networking
```

### 问题2：Cuberite未启动
```bash
# 查看日志
journalctl -u cuberite -n 50

# 手动启动测试
sudo -u mc /opt/cuberite/Cuberite
```

### 问题3：playit.gg无法连接
```bash
# 重新运行配置向导
sudo /usr/local/bin/playit

# 查看状态
systemctl status playit
```

## 📊 性能优化建议

### 已应用的优化（在setup脚本中）
- ✅ ZRAM压缩swap（50% RAM，lz4压缩）
- ✅ I/O调度器优化（mq-deadline）
- ✅ Sysctl内核参数调优
- ✅ GPU内存减少到16MB（headless服务器）

### 额外优化建议
```bash
# 禁用不必要的服务
systemctl disable bluetooth avahi-daemon cups

# 定期清理日志
echo '0 3 * * * journalctl --vacuum-time=7d' | crontab -

# 监控资源使用
watch -n 5 'free -h && df -h / && uptime'
```

## 🎯 预期性能

| 指标 | 数值 | 说明 |
|------|------|------|
| **空闲RAM** | ~300-350 MB | DietPi基础占用 |
| **Cuberite可用** | ~500 MB | 支持3-6玩家 |
| **TPS稳定性** | 19-20 TPS | 流畅游戏 |
| **启动时间** | 8-12秒 | 快速响应 |
| **并发玩家** | 3-6人 | 取决于建造复杂度 |

## 📝 注意事项

1. **首次登录后立即修改密码**
   ```bash
   passwd root
   passwd mc
   ```

2. **定期备份世界数据**
   ```bash
   # 创建备份脚本
   tar czf /home/mc/backup-$(date +%Y%m%d).tar.gz /opt/cuberite/world/
   ```

3. **监控温度**
   ```bash
   vcgencmd measure_temp
   # 如果超过70°C，考虑添加散热片或风扇
   ```

4. **更新系统**
   ```bash
   apt update && apt upgrade
   dietpi-update  # DietPi专用更新命令
   ```

## 🔗 相关资源

- **DietPi官网**: https://dietpi.com/
- **DietPi论坛**: https://dietpi.com/forum/
- **Cuberite文档**: https://cuberite.org/Documentation
- **playit.gg帮助**: https://playit.gg/help/

---

**部署包版本**: v1.0  
**最后更新**: 2026-12-08  
**适用硬件**: Raspberry Pi 3 Model B (1GB RAM)