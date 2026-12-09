# ============================================================
# Cuberite RPi3B - Build & Deploy Script (Windows PowerShell)
# 
# PREREQUISITES:
#   - Docker Desktop for Windows (with WSL2 backend)
#   - OR: WSL2 with Ubuntu installed
#
# USAGE:
#   .\build-and-deploy.ps1 [-BuildOnly] [-DeployOnly] [-TargetIP <ip>]
#
# OUTPUT:
#   output/cuberite-rpi3b.tar.gz  ← ARM64 binary + configs + plugins
# ============================================================

param(
    [switch]$BuildOnly,
    [switch]$DeployOnly,
    [string]$TargetIP = "192.168.10.2",
    [string]$TargetUser = "mc",
    [string]$DockerImage = "cuberite-rpi3b-builder:latest"
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectDir = Split-Path -Parent $ScriptDir
$OutputDir = Join-Path $ProjectDir "output"
$DockerDir = Join-Path $ProjectDir "docker"

Write-Host @"
╔══════════════════════════════════════════════╗
║  Cuberite RPi3B - Build & Deploy            ║
║  Target: Cortex-A53 / aarch64-linux-gnu     ║
╚══════════════════════════════════════════════╝
"@ -ForegroundColor Cyan

# Ensure output directory exists
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null

if (-not $DeployOnly) {
    Write-Host "`n[STEP 1] Building Docker image..." -ForegroundColor Yellow
    
    # Build the cross-compilation Docker image
    docker build -t $DockerImage -f (Join-Path $DockerDir "Dockerfile") $DockerDir
    
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] Docker build failed" -ForegroundColor Red
        exit 1
    }
    
    Write-Host "`n[STEP 2] Running cross-compilation..." -ForegroundColor Yellow
    Write-Host "  This will take 10-30 minutes. Go get coffee ☕" -ForegroundColor Gray
    
    # Run the container, mount output directory
    docker run --rm `
        -v "${OutputDir}:/build/output" `
        -v "${ProjectDir}:/build/project" `
        $DockerImage
    
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] Cross-compilation failed" -ForegroundColor Red
        exit 1
    }
    
    # Verify output
    $TarFile = Join-Path $OutputDir "cuberite-rpi3b.tar.gz"
    if (-not (Test-Path $TarFile)) {
        Write-Host "[ERROR] Expected output not found: $TarFile" -ForegroundColor Red
        exit 1
    }
    
    $Size = [math]::Round((Get-Item $TarFile).Length / 1MB, 1)
    Write-Host "`n[OK] Build complete! Package size: ${Size}MB" -ForegroundColor Green
}

if (-not $BuildOnly) {
    Write-Host "`n[STEP 3] Deploying to RPi3B at ${TargetIP}..." -ForegroundColor Yellow
    
    $TarFile = Join-Path $OutputDir "cuberite-rpi3b.tar.gz"
    
    # Test connectivity
    Write-Host "  Testing SSH connection..." -ForegroundColor Gray
    $PingResult = Test-Connection -ComputerName $TargetIP -Count 1 -Quiet -ErrorAction SilentlyContinue
    if (-not $PingResult) {
        Write-Host "[WARN] Cannot ping ${TargetIP}. Make sure:" -ForegroundColor Yellow
        Write-Host "  1. RPi3B is powered on"
        Write-Host "  2. Ethernet cable connected"
        Write-Host "  3. PC has static IP 192.168.10.1/24"
        Write-Host ""
        $Continue = Read-Host "Continue anyway? (y/N)"
        if ($Continue -ne 'y') { exit 0 }
    }
    
    # Transfer package
    Write-Host "  Transferring package via SCP..." -ForegroundColor Gray
    scp $TarFile "${TargetUser}@${TargetIP}:/tmp/cuberite-rpi3b.tar.gz"
    
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] SCP transfer failed" -ForegroundColor Red
        exit 1
    }
    
    # Transfer configs and plugins
    Write-Host "  Transferring configs and plugins..." -ForegroundColor Gray
    
    $ConfigFiles = @(
        @{Src = Join-Path $ProjectDir "config\settings.ini"; Dst = "/tmp/settings.ini"},
        @{Src = Join-Path $ProjectDir "config\world.ini"; Dst = "/tmp/world.ini"},
        @{Src = Join-Path $ProjectDir "config\playit.toml"; Dst = "/tmp/playit.toml"}
    )
    
    foreach ($f in $ConfigFiles) {
        scp $f.Src "${TargetUser}@${TargetIP}:$($f.Dst)"
    }
    
    $PluginFile = Join-Path $ProjectDir "plugins\RPi3BOptimizer.lua"
    scp $PluginFile "${TargetUser}@${TargetIP}:/tmp/RPi3BOptimizer.lua"
    
    # Transfer playit installer
    Write-Host "  Transferring playit.gg installer..." -ForegroundColor Gray
    $PlayitScript = Join-Path $ProjectDir "scripts\install-playit.sh"
    scp $PlayitScript "${TargetUser}@${TargetIP}:/tmp/install-playit.sh"
    
    # Remote installation script
    Write-Host "  Installing on RPi3B..." -ForegroundColor Gray
    
    $InstallScript = @'
#!/bin/bash
set -e

echo "[Deploy] Extracting Cuberite..."
cd /tmp
tar -xzf cuberite-rpi3b.tar.gz

# Create server directory
SERVER_DIR="/home/mc/server"
mkdir -p "$SERVER_DIR"/{bin,config,plugins,worlds,backups,logs}

# Copy binary
cp package/bin/Cuberite "$SERVER_DIR/bin/"
chmod +x "$SERVER_DIR/bin/Cuberite"

# Copy configs
cp /tmp/settings.ini "$SERVER_DIR/config/"
cp /tmp/world.ini "$SERVER_DIR/config/"

# Copy plugins
mkdir -p "$SERVER_DIR/plugins"
cp /tmp/RPi3BOptimizer.lua "$SERVER_DIR/plugins/"

# Create startup script
cat > "$SERVER_DIR/start.sh" << 'STARTUP'
#!/bin/bash
cd /home/mc/server
exec ./bin/Cuberite \
    --config /home/mc/server/config/settings.ini \
    --worlds /home/mc/server/worlds \
    --plugins /home/mc/server/plugins \
    2>&1 | tee -a logs/server_$(date +%Y%m%d).log
STARTUP
chmod +x "$SERVER_DIR/start.sh"

# Create systemd service (if systemd available) or init.d script
if command -v systemctl &>/dev/null; then
    cat > /etc/systemd/system/cuberite.service << SERVICE
[Unit]
Description=Cuberite MC Server (RPi3B Optimized)
After=network.target

[Service]
Type=simple
User=mc
WorkingDirectory=/home/mc/server
ExecStart=/home/mc/server/start.sh
Restart=on-failure
RestartSec=5
MemoryMax=500M
Nice=10

[Install]
WantedBy=multi-user.target
SERVICE
    
    systemctl daemon-reload
    systemctl enable cuberite.service
    echo "[Deploy] systemd service installed and enabled"
else
    # Fallback: add to rc.local for BusyBox init
    if ! grep -q "cuberite" /etc/rc.local 2>/dev/null; then
        sed -i '/^exit 0/i /home/mc/server/start.sh &' /etc/rc.local 2>/dev/null || \
        echo "/home/mc/server/start.sh &" >> /etc/rc.local
    fi
    echo "[Deploy] Added to rc.local (BusyBox init)"
fi

# Set ownership
chown -R mc:mc "$SERVER_DIR"

# Copy playit config
cp /tmp/playit.toml "$SERVER_DIR/" 2>/dev/null || true

# Install playit.gg tunnel agent
echo "[Deploy] Installing playit.gg..."
bash /tmp/install-playit.sh

# Cleanup temp files
rm -f /tmp/cuberite-rpi3b.tar.gz /tmp/settings.ini /tmp/world.ini /tmp/RPi3BOptimizer.lua /tmp/playit.toml /tmp/install-playit.sh

echo ""
echo "╔══════════════════════════════════════════════╗"
echo "║     DEPLOYMENT COMPLETE! 🎉                  ║"
echo "╠══════════════════════════════════════════════╣"
echo "║  Server dir: /home/mc/server                 ║"
echo "║  Start MC:   sudo systemctl start cuberite   ║"
echo "║  Start tunnel: sudo systemctl start playit   ║"
echo "║                                              ║"
echo "║  LAN play:    <rpi3b-ip>:25565               ║"
echo "║  Public play: check playit logs for address  ║"
echo "║    journalctl -u playit | grep playit.gg     ║"
echo "║                                              ║"
echo "║  MC Version:  1.8 - 1.12.2                  ║"
echo "╚══════════════════════════════════════════════╝"
'@
    
    # Write install script to temp file and transfer
    $InstallScriptPath = Join-Path $OutputDir "install-remote.sh"
    $InstallScript | Out-File -FilePath $InstallScriptPath -Encoding UTF8 -NoNewline
    scp $InstallScriptPath "${TargetUser}@${TargetIP}:/tmp/install-cuberite.sh"
    
    # Execute remote installation
    ssh "${TargetUser}@${TargetIP}" "sudo bash /tmp/install-cuberite.sh && rm /tmp/install-cuberite.sh"
    
    Write-Host "`n[OK] Deployment complete!" -ForegroundColor Green
    Write-Host "  Connect: ssh ${TargetUser}@${TargetIP}" -ForegroundColor Cyan
    Write-Host "  MC Client: <rpi3b-ip>:25565 (MC 1.8-1.12.2)" -ForegroundColor Cyan
}

Write-Host "`nDone." -ForegroundColor Green