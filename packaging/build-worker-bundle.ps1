# Build the distributable worker bundle.
#
#   powershell -ExecutionPolicy Bypass -File packaging\build-worker-bundle.ps1
#
# Output: dist\mcworker-<version>.zip
param(
    [string]$Version = "1.0.0"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$dist = Join-Path $root "dist"
$stage = Join-Path $env:TEMP ("mcworker-stage-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$zip = Join-Path $dist "mcworker-$Version.zip"

Write-Host "root : $root"
Write-Host "stage: $stage"

New-Item -ItemType Directory -Force -Path $dist | Out-Null
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Force -Path $stage | Out-Null

# --- files that go into the bundle -----------------------------------------
$items = @(
    @{ From = "launcher\gen_worker.py";   To = "gen_worker.py" },
    @{ From = "panel\region_verify.py";   To = "region_verify.py" },
    @{ From = "packaging\README-WORKER.md"; To = "README-WORKER.md" }
)
foreach ($item in $items) {
    $src = Join-Path $root $item.From
    if (-not (Test-Path $src)) { throw "missing file: $src" }
    Copy-Item $src (Join-Path $stage $item.To) -Force
}

# --- config template --------------------------------------------------------
$tokenHint = "<run 'mcpanel show-agent-token' on the Pi>"
$template = [ordered]@{
    pi_host         = "192.168.10.2"
    agent_token     = $tokenHint
    ssh_exe         = "C:\Windows\System32\OpenSSH\ssh.exe"
    ssh_key         = "$env:USERPROFILE\.ssh\mcpanel_ed25519"
    java            = "C:\path\to\jre8\bin\java.exe"
    server_dir      = "C:\path\to\server"
    gen_panel_port  = 18081
    pi_world_dir    = "/srv/mc/world"
    server_version  = "1.12.2"
}
$template | ConvertTo-Json | Set-Content (Join-Path $stage "config.example.json") -Encoding UTF8

# --- a tiny launcher script for convenience --------------------------------
$bat = @"
@echo off
rem Distributed pregeneration worker. Edit config.json first.
cd /d "%~dp0"
python gen_worker.py --loop --name %COMPUTERNAME%
pause
"@
Set-Content (Join-Path $stage "run-worker.bat") -Value $bat -Encoding ASCII

# --- zip --------------------------------------------------------------------
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path (Join-Path $stage "*") -DestinationPath $zip -CompressionLevel Optimal
Remove-Item $stage -Recurse -Force

$size = [math]::Round((Get-Item $zip).Length / 1KB, 1)
Write-Host ""
Write-Host "built: $zip ($size KB)" -ForegroundColor Green
Write-Host ""
Write-Host "contents:"
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::OpenRead($zip).Entries | ForEach-Object {
    "  {0,-24} {1,8} bytes" -f $_.Name, $_.Length
}
