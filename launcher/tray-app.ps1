<#
.SYNOPSIS
    Windows tray icon of Kryptos Core. Only one runs at a time.
.DESCRIPTION
    A double click opens the window. The menu can:
      - open the window
      - start Ollama or Colibri (starting one stops the other)
      - stop the engines to free memory
      - show the graphics card, the memory and the engines
      - open the program folder
      - close everything: window, engines and tray icon
#>

[CmdletBinding()]
param()

$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing

# One tray icon at a time. The desktop window has a lock with another name, because the two run side by side.
$createdNew = $false
$mutex = New-Object System.Threading.Mutex($true, "Local\KryptosCore_Tray_v1", [ref]$createdNew)
if (-not $createdNew) {
    exit 0
}

$ProjectRoot  = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$IconPath     = Join-Path $PSScriptRoot "local-llm.ico"
$LaunchScript = Join-Path $PSScriptRoot "launch-app.ps1"
$StartScript  = Join-Path $ProjectRoot "scripts\start-llm.ps1"
$StopScript   = Join-Path $ProjectRoot "scripts\stop-llm.ps1"
$PwshExe      = (Get-Command pwsh -ErrorAction SilentlyContinue).Source
if (-not $PwshExe) { $PwshExe = "powershell.exe" }

$tray = New-Object System.Windows.Forms.NotifyIcon
if (Test-Path $IconPath) {
    $tray.Icon = New-Object System.Drawing.Icon($IconPath)
} else {
    $tray.Icon = [System.Drawing.SystemIcons]::Application
}
$tray.Text = "Kryptos Core"
$tray.Visible = $true

function Show-Notice([string]$Title, [string]$Body, [System.Windows.Forms.ToolTipIcon]$Icon = [System.Windows.Forms.ToolTipIcon]::Info) {
    $tray.BalloonTipTitle = $Title
    $tray.BalloonTipText  = $Body
    $tray.BalloonTipIcon  = $Icon
    $tray.ShowBalloonTip(3500)
}

function Get-GatewayTokenPath {
    $candidates = @()
    if ($env:KRYPTOS_GATEWAY_TOKEN_FILE) { $candidates += $env:KRYPTOS_GATEWAY_TOKEN_FILE }
    if ($env:LOCALAPPDATA) {
        $candidates += (Join-Path $env:LOCALAPPDATA "KryptosCore\gateway.token")
        $candidates += (Join-Path $env:LOCALAPPDATA "LocalLLM\gateway.token")
    }
    foreach ($tokFile in $candidates) {
        if ($tokFile -and (Test-Path $tokFile)) { return $tokFile }
    }
    return ""
}

function Get-GatewayToken {
    $tokFile = Get-GatewayTokenPath
    if (-not $tokFile) { return $null }
    try { return (Get-Content -Path $tokFile -Raw -ErrorAction Stop).Trim() } catch { return $null }
}

function Get-GatewayBaseUrl {
    # The desktop window picks a free port when it starts and writes it to runtime.json.
    $dataDir = if ($env:KRYPTOS_DATA_DIR) { $env:KRYPTOS_DATA_DIR } elseif ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "KryptosCore\data" } else { $null }
    if ($dataDir) {
        try {
            $rt = Get-Content -Path (Join-Path $dataDir "runtime.json") -Raw -ErrorAction Stop | ConvertFrom-Json
            $isAlive = [bool](Get-Process -Id ([int]$rt.pid) -ErrorAction SilentlyContinue)
            if ($isAlive -and $rt.base_url -match '^http://(127\.0\.0\.1|localhost|\[::1\]):\d+$') { return [string]$rt.base_url }
        } catch {}
    }
    return "http://127.0.0.1:8787"
}

function Invoke-LocalApi {
    param(
        [string]$Path,
        [string]$Method = "GET",
        [hashtable]$Body = $null,
        [int]$TimeoutSec = 3
    )
    $uri = "$(Get-GatewayBaseUrl)$Path"
    try {
        $headers = @{}
        $tok = Get-GatewayToken
        if ($tok) {
            $headers["Authorization"] = "Bearer $tok"
            $headers["X-Kryptos-Token"] = $tok
        }
        $params = @{
            Uri         = $uri
            Method      = $Method
            Headers     = $headers
            TimeoutSec  = $TimeoutSec
            ErrorAction = 'Stop'
        }
        if ($Method -eq "POST") {
            $jsonBody = if ($null -ne $Body) { ($Body | ConvertTo-Json -Compress) } else { "{}" }
            $params["ContentType"] = "application/json; charset=utf-8"
            $params["Body"] = $jsonBody
        }
        $data = Invoke-RestMethod @params
        return @{ Ok = $true; StatusCode = 200; Data = $data; Error = $null }
    } catch {
        $errMsg = $_.Exception.Message
        $statusCode = 0
        if ($_.Exception.Response) {
            try { $statusCode = [int]$_.Exception.Response.StatusCode } catch {}
        }
        if ($_.ErrorDetails -and $_.ErrorDetails.Message) {
            try {
                $parsedErr = $_.ErrorDetails.Message | ConvertFrom-Json
                if ($parsedErr.error) { $errMsg = [string]$parsedErr.error }
            } catch {
                $errMsg = $_.ErrorDetails.Message
            }
        }
        return @{ Ok = $false; StatusCode = $statusCode; Data = $null; Error = $errMsg }
    }
}

function Invoke-BgScript([string[]]$ArgList, [string]$StartMsg, [string]$DoneMsg) {
    if ($StartMsg) { Show-Notice -Title "Kryptos Core" -Body $StartMsg }
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $PwshExe
    $psi.Arguments = ($ArgList -join " ")
    $psi.WorkingDirectory = $ProjectRoot
    $psi.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Hidden
    $psi.CreateNoWindow = $true
    $psi.UseShellExecute = $false
    $p = [System.Diagnostics.Process]::Start($psi)
    if ($DoneMsg -and $p) {
        $timer = New-Object System.Windows.Forms.Timer
        $timer.Interval = 500
        $timer.Tag = @{ Proc = $p; Msg = $DoneMsg }
        $timer.Add_Tick({
            param($s, $e)
            $info = $s.Tag
            if ($info.Proc.HasExited) {
                $s.Stop()
                $s.Dispose()
                if ($info.Proc.ExitCode -eq 0) {
                    Show-Notice -Title "Kryptos Core" -Body $info.Msg
                } elseif ($info.Proc.ExitCode -eq 49) {
                    Show-Notice -Title "Kryptos Core - Engine busy" -Body "Another command or job is using the engine. Try again when it has finished." -Icon ([System.Windows.Forms.ToolTipIcon]::Warning)
                } else {
                    Show-Notice -Title "Kryptos Core - Warning" -Body "The command did not finish correctly (code $($info.Proc.ExitCode)). Open Kryptos Core for details." -Icon ([System.Windows.Forms.ToolTipIcon]::Warning)
                }
            }
        })
        $timer.Start()
    }
}

function Invoke-EngineControl([string]$Action, [string[]]$FallbackArgs, [string]$StartMsg, [string]$DoneMsg) {
    $quotedArgs = ($FallbackArgs | ForEach-Object { "'" + ($_ -replace "'", "''") + "'" }) -join ", "
    $tokPath = Get-GatewayTokenPath
    $baseUrl = Get-GatewayBaseUrl
    $psCmd = @"
`$tokFile = '$($tokPath -replace "'", "''")'
`$headers = @{}
if (`$tokFile -and (Test-Path `$tokFile)) {
    `$tok = (Get-Content -Path `$tokFile -Raw -ErrorAction SilentlyContinue).Trim()
    if (`$tok) { `$headers['Authorization'] = "Bearer `$tok" }
}
try {
    `$resp = Invoke-RestMethod -Uri '$baseUrl/api/control/engine' -Method POST -Headers `$headers -ContentType 'application/json' -Body '{"action":"$Action"}' -TimeoutSec 115 -ErrorAction Stop
    if (`$resp.ok -eq `$false) { exit 1 }
    exit 0
} catch {
    `$sc = 0
    if (`$_.Exception.Response) { try { `$sc = [int]`$_.Exception.Response.StatusCode } catch {} }
    if (`$sc -eq 409) { exit 49 }
    if (`$sc -eq 0) {
        `$fbArgs = @($quotedArgs)
        & '$($PwshExe -replace "'", "''")' @fbArgs
        exit `$LASTEXITCODE
    }
    exit 1
}
"@
    $encoded = [Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($psCmd))
    Invoke-BgScript -ArgList @("-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", "-EncodedCommand", $encoded) -StartMsg $StartMsg -DoneMsg $DoneMsg
}

$menu = New-Object System.Windows.Forms.ContextMenuStrip

$miOpen = New-Object System.Windows.Forms.ToolStripMenuItem("Open Kryptos Core")
$miOpen.Font = New-Object System.Drawing.Font($miOpen.Font, [System.Drawing.FontStyle]::Bold)
$miOpen.Add_Click({
    Invoke-BgScript -ArgList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$LaunchScript`"", "-Mode", "auto") -StartMsg "" -DoneMsg ""
})

$miFast = New-Object System.Windows.Forms.ToolStripMenuItem("Start Ollama")
$miFast.Add_Click({
    Invoke-EngineControl -Action "start_fast" `
        -FallbackArgs @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $StartScript, "-Mode", "fast", "-WithUI") `
        -StartMsg "Starting Ollama..." `
        -DoneMsg "Ollama is running on 127.0.0.1:11434."
})

$miHeavy = New-Object System.Windows.Forms.ToolStripMenuItem("Start Colibri")
$miHeavy.Add_Click({
    Invoke-EngineControl -Action "start_heavy" `
        -FallbackArgs @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $StartScript, "-Mode", "heavy", "-WithUI") `
        -StartMsg "Stopping Ollama and starting Colibri. It can take a minute or more..." `
        -DoneMsg "Colibri is running on 127.0.0.1:11435."
})

$miFree = New-Object System.Windows.Forms.ToolStripMenuItem("Stop the engines")
$miFree.Add_Click({
    Invoke-EngineControl -Action "stop_all" `
        -FallbackArgs @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $StopScript, "-KeepUI") `
        -StartMsg "Stopping the engines..." `
        -DoneMsg "The engines are stopped and their memory is free."
})

$miStatus = New-Object System.Windows.Forms.ToolStripMenuItem("Status")
$miStatus.Add_Click({
    try {
        $telRes = Invoke-LocalApi -Path "/api/system/telemetry" -Method "GET" -TimeoutSec 2
        if (-not $telRes.Ok -or -not $telRes.Data) {
            $errText = if ($telRes.Error) { [string]$telRes.Error } else { "offline" }
            throw $errText
        }
        $tel = $telRes.Data
        $vram = if ($tel.gpu.available) { "$($tel.gpu.memoryUsedGb)/$($tel.gpu.memoryTotalGb) GiB ($($tel.gpu.temperatureC)C)" } else { "n/a" }
        $ram  = "$($tel.ram.freeGb)/$($tel.ram.totalGb) GiB free"
        $fast = if ($tel.backends.ollama.online) { "ON" } else { "OFF" }
        $hv   = if ($tel.backends.heavyMoe.online) { "ON" } else { "OFF" }

        Show-Notice -Title "Kryptos Core - Status" -Body "Ollama: $fast | Colibri: $hv`nVRAM: $vram`nRAM: $ram"
    } catch {
        Show-Notice -Title "Kryptos Core - Status" -Body "Kryptos Core is not running. Double-click the icon to start it." -Icon ([System.Windows.Forms.ToolTipIcon]::Warning)
    }
})

$miFolder = New-Object System.Windows.Forms.ToolStripMenuItem("Open the program folder")
$miFolder.Add_Click({
    Start-Process "explorer.exe" "`"$ProjectRoot`""
})

$miExit = New-Object System.Windows.Forms.ToolStripMenuItem("Close everything")
$miExit.Add_Click({
    if ($tray) { $tray.Visible = $false }
    Start-Process -FilePath $PwshExe -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$StopScript`"") -WorkingDirectory $ProjectRoot -WindowStyle Hidden
    [System.Windows.Forms.Application]::Exit()
})

$menu.Items.Add($miOpen)            | Out-Null
$menu.Items.Add("-")                | Out-Null
$menu.Items.Add($miFast)            | Out-Null
$menu.Items.Add($miHeavy)           | Out-Null
$menu.Items.Add($miFree)            | Out-Null
$menu.Items.Add("-")                | Out-Null
$menu.Items.Add($miStatus)          | Out-Null
$menu.Items.Add($miFolder)          | Out-Null
$menu.Items.Add("-")                | Out-Null
$menu.Items.Add($miExit)            | Out-Null

$tray.ContextMenuStrip = $menu
$tray.Add_DoubleClick({
    Invoke-BgScript -ArgList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$LaunchScript`"", "-Mode", "auto") -StartMsg "" -DoneMsg ""
})

try {
    [System.Windows.Forms.Application]::Run()
} finally {
    if ($tray) { $tray.Visible = $false; $tray.Dispose() }
    if ($mutex) { $mutex.ReleaseMutex(); $mutex.Dispose() }
}
