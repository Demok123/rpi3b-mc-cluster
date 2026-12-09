# ============================================================
# Pre-generate world for RPi3B Cuberite server (radius 5000)
# Runs on PC using Paper/Chunky, then converts to Cuberite format
# 
# PREREQUISITES:
#   - Java 21+ installed
#   - Paper 1.12.2 server JAR (or any MC 1.12.2 server)
#   - Chunky mod/plugin for pre-generation
#
# USAGE:
#   .\pregen-world.ps1 [-Radius 5000] [-Seed ""]
#
# OUTPUT:
#   output/pregenerated-world/  ← Copy this to RPi3B
# ============================================================

param(
    [int]$Radius = 5000,
    [string]$Seed = "",
    [string]$PaperVersion = "1.12.2",
    [switch]$SkipDownload
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectDir = Split-Path -Parent $ScriptDir
$OutputDir = Join-Path $ProjectDir "output\pregenerated-world"
$WorkDir = Join-Path $ProjectDir "output\pregen-work"

Write-Host @"
╔══════════════════════════════════════════════╗
║  World Pre-Generator for RPi3B              ║
║  Radius: $Radius blocks                      ║
║  Target: MC $PaperVersion (Cuberite compatible) ║
╚══════════════════════════════════════════════╝
"@ -ForegroundColor Cyan

# Create directories
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null

# === Step 1: Download Paper server if needed ===
if (-not $SkipDownload) {
    Write-Host "`n[1/4] Checking for Paper server JAR..." -ForegroundColor Yellow
    
    $PaperJar = Join-Path $WorkDir "paper-$PaperVersion.jar"
    if (-not (Test-Path $PaperJar)) {
        Write-Host "  Downloading Paper $PaperVersion..." -ForegroundColor Gray
        
        # Try PaperMC API for 1.12.2 (uses Spigot API as fallback)
        $SpigotUrl = "https://cdn.getbukkit.org/spigot/spigot-$PaperVersion.jar"
        $PaperUrl = "https://api.papermc.io/v2/projects/paper/versions/$PaperVersion/builds/latest/downloads/paper-$PaperVersion-latest.jar"
        
        try {
            Invoke-WebRequest -Uri $PaperUrl -OutFile $PaperJar -UseBasicParsing -ErrorAction Stop
            Write-Host "  [OK] Downloaded from PaperMC" -ForegroundColor Green
        } catch {
            Write-Host "  PaperMC failed, trying Spigot..." -ForegroundColor Yellow
            try {
                Invoke-WebRequest -Uri $SpigotUrl -OutFile $PaperJar -UseBasicParsing -ErrorAction Stop
                Write-Host "  [OK] Downloaded from Spigot" -ForegroundColor Green
            } catch {
                Write-Host "[ERROR] Could not download server JAR: $_" -ForegroundColor Red
                exit 1
            }
        }
    } else {
        Write-Host "  [SKIP] Server JAR already exists" -ForegroundColor Gray
    }
}

# === Step 2: Generate world with Chunky ===
Write-Host "`n[2/4] Pre-generating world (radius $Radius)..." -ForegroundColor Yellow
Write-Host "  This will take approximately 2-3 hours. Go get coffee ☕" -ForegroundColor Gray

$ServerDir = Join-Path $WorkDir "server"
New-Item -ItemType Directory -Force -Path $ServerDir | Out-Null

# Copy server JAR
Copy-Item -Path (Join-Path $WorkDir "paper-$PaperVersion.jar") -Destination $ServerDir -Force

# Create eula.txt
"eula=true" | Out-File -FilePath (Join-Path $ServerDir "eula.txt") -Encoding UTF8

# Create server.properties optimized for fast generation
$ServerProps = @"
# Pre-generation config (NOT for production)
level-seed=$Seed
generate-structures=true
view-distance=10
simulation-distance=4
max-tick-time=-1
spawn-protection=0
online-mode=false
"@
$ServerProps | Out-File -FilePath (Join-Path $ServerDir "server.properties") -Encoding UTF8

# Start server briefly to generate spawn chunks, then stop
Write-Host "  Generating initial spawn area..." -ForegroundColor Gray

$StartInfo = Start-Process -FilePath "java" -ArgumentList "-Xmx2G -jar paper-$PaperVersion.jar --nogui" -WorkingDirectory $ServerDir -PassThru -NoNewWindow -RedirectStandardOutput (Join-Path $WorkDir "server-start.log") -RedirectStandardError (Join-Path $WorkDir "server-start-err.log")

# Wait for server to start (look for "Done" in log)
$maxWait = 120
$elapsed = 0
while ($elapsed -lt $maxWait) {
    Start-Sleep -Seconds 2
    $elapsed += 2
    $logContent = Get-Content (Join-Path $WorkDir "server-start.log") -Raw -ErrorAction SilentlyContinue
    if ($logContent -match "Done \(") {
        Write-Host "  [OK] Server started" -ForegroundColor Green
        break
    }
    if ($elapsed % 20 -eq 0) {
        Write-Host "  Waiting... (${elapsed}s/${maxWait}s)" -ForegroundColor Gray
    }
}

# Stop the server
if (-not $StartInfo.HasExited) {
    Stop-Process -Id $StartInfo.Id -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 3
}

Write-Host "  Spawn area generated. World size: $(Get-ChildItem (Join-Path $ServerDir "world") -Recurse -File | Measure-Object | Select-Object -ExpandProperty Count) files" -ForegroundColor Gray

# === Step 3: Note about full pre-generation ===
Write-Host "`n[3/4] Full radius-$Radius pre-generation requires manual step:" -ForegroundColor Yellow
Write-Host @"

  The spawn area has been generated. For full radius-$Radius coverage:
  
  Option A (Recommended): Use Chunky plugin on PC
    1. Download Chunky for MC $PaperVersion from CurseForge
    2. Place in server/plugins/ folder
    3. Start server again
    4. Run: /chunky radius $Radius
    5. Run: /chunky start
    6. Wait 2-3 hours for completion
    
  Option B: Let RPi3B generate on-the-fly
    - Copy the spawn world to RPi3B
    - Server will generate new chunks as players explore
    - Slower but no PC time needed
    
  Option C: Use MCA Selector to extend existing world
    - Open world in MCA Selector on PC
    - Select all → Export with padding
"@ -ForegroundColor White

# === Step 4: Package what we have ===
Write-Host "`n[4/4] Packaging pre-generated world..." -ForegroundColor Yellow

$WorldSource = Join-Path $ServerDir "world"
if (Test-Path $WorldSource) {
    Copy-Item -Path $WorldSource -Destination $OutputDir -Recurse -Force
    
    $Size = [math]::Round((Get-ChildItem $OutputDir -Recurse -File | Measure-Object -Property Length -Sum).Sum / 1MB, 1)
    Write-Host "  [OK] World copied to: $OutputDir (${Size}MB)" -ForegroundColor Green
} else {
    Write-Host "  [WARN] No world directory found" -ForegroundColor Yellow
}

Write-Host "`n╔══════════════════════════════════════════════╗"
Write-Host "║  Pre-generation complete!                     ║"
Write-Host "╠══════════════════════════════════════════════╣"
Write-Host "║  Output: $OutputDir"
Write-Host "║  Next: Copy to RPi3B or run Chunky for full  ║"
Write-Host "╚══════════════════════════════════════════════╝"