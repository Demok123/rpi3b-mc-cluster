# requires -Version 5.1
<#
  End-to-end tunnel self-test.

  Chain under test:
      public  <host>:<RemotePort>
        -> playit edge
        -> Pi 127.0.0.1:<RemotePort>        (dropbear remote forward)
        -> reverse SSH tunnel (opened by this script)
        -> PC 127.0.0.1:<LocalPort>         (temporary HTTP server)

  Prints LOCAL / PI / PUBLIC and exits non-zero if any stage fails.
  Only the two processes this script starts are ever stopped.
#>
param(
    [string]$TunnelHost = "lr-errors.tun.ply.gg",
    [int]$RemotePort = 25565,
    [int]$LocalPort = 25566,
    [int]$SettleSeconds = 6
)

$ErrorActionPreference = "Continue"

function ConvertTo-WslPath([string]$path) {
    $full = [IO.Path]::GetFullPath($path)
    $drive = $full.Substring(0, 1).ToLower()
    $rest = $full.Substring(2).Replace('\', '/')
    return "/mnt/$drive$rest"
}

$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)   # -> rpi3b-mc-server
$runSh = Join-Path $PSScriptRoot "run.sh"
$key = Join-Path $env:USERPROFILE ".ssh\mcpanel_ed25519"
$tmp = Join-Path $env:TEMP "mc-tunnel-selftest"
$marker = "FORGE-PLACEHOLDER-OK"

New-Item -ItemType Directory -Force -Path $tmp | Out-Null
[IO.File]::WriteAllText((Join-Path $tmp "marker.txt"), $marker, [Text.UTF8Encoding]::new($false))

$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) { Write-Host "python not found" -ForegroundColor Red; exit 2 }
if (-not (Test-Path $key)) { Write-Host "ssh key not found: $key" -ForegroundColor Red; exit 2 }

$http = $null
$tun = $null
try {
    $http = Start-Process -FilePath $python `
        -ArgumentList @("-m", "http.server", "$LocalPort", "--bind", "127.0.0.1", "--directory", $tmp) `
        -WindowStyle Hidden -PassThru
    Start-Sleep -Seconds 2

    $tun = Start-Process -FilePath "$env:WINDIR\System32\OpenSSH\ssh.exe" `
        -ArgumentList @(
            "-i", $key, "-N",
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=NUL",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=20",
            "-R", "127.0.0.1:$RemotePort`:127.0.0.1:$LocalPort",
            "root@192.168.10.2"
        ) -WindowStyle Hidden -PassThru
    Start-Sleep -Seconds $SettleSeconds

    if ($tun.HasExited) {
        Write-Host "reverse tunnel died immediately (exit $($tun.ExitCode))" -ForegroundColor Red
    }

    # --- 1. LOCAL ---
    $localOk = $false
    try {
        $r = Invoke-WebRequest "http://127.0.0.1:$LocalPort/marker.txt" -TimeoutSec 6 -UseBasicParsing
        $localOk = ($r.Content.Trim() -eq $marker)
    } catch { }
    Write-Host ("LOCAL={0}" -f ($(if ($localOk) { "OK" } else { "FAIL" }))) -ForegroundColor $(if ($localOk) { "Green" } else { "Red" })

    # --- 2. PI (loopback on the Pi, through the reverse tunnel) ---
    $piScript = Join-Path $tmp "pi-curl.sh"
    $body = "curl -sS -m 8 http://127.0.0.1:$RemotePort/marker.txt`n"
    [IO.File]::WriteAllText($piScript, $body, [Text.UTF8Encoding]::new($false))
    $wslScript = ConvertTo-WslPath $piScript
    $wslRun = ConvertTo-WslPath $runSh
    $piOk = $false
    if ($wslScript -and $wslRun) {
        $out = & wsl -d Ubuntu-24.04 bash "$wslRun" "$wslScript" 2>&1
        $piOk = ($out -join "`n") -match [regex]::Escape($marker)
    }
    Write-Host ("PI={0}" -f ($(if ($piOk) { "OK" } else { "FAIL" }))) -ForegroundColor $(if ($piOk) { "Green" } else { "Red" })

    # --- 3. PUBLIC ---
    $pubOk = $false
    try {
        $r = Invoke-WebRequest "http://${TunnelHost}:$RemotePort/marker.txt" -TimeoutSec 20 -UseBasicParsing
        $pubOk = ($r.Content.Trim() -eq $marker)
    } catch { }
    Write-Host ("PUBLIC={0}" -f ($(if ($pubOk) { "OK" } else { "FAIL" }))) -ForegroundColor $(if ($pubOk) { "Green" } else { "Red" })

    if ($piOk -and -not $pubOk) {
        Write-Host ""
        Write-Host "PI works but PUBLIC does not -> the fault is on the playit side:" -ForegroundColor Yellow
        Write-Host "  * is the account email verified?  (playit log: account_status=...)"
        Write-Host "  * is the tunnel bound to agent d2fb235d-1c1d-4d96-a0e8-ffaea6d66a6a ?"
        Write-Host "  * check: tail -5 /var/log/playit/playit.log"
    }

    if ($localOk -and $piOk -and $pubOk) { exit 0 } else { exit 1 }
}
finally {
    if ($tun -and -not $tun.HasExited) { Stop-Process -Id $tun.Id -Force -ErrorAction SilentlyContinue }
    if ($http -and -not $http.HasExited) { Stop-Process -Id $http.Id -Force -ErrorAction SilentlyContinue }
}
