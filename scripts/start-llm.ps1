<#
.SYNOPSIS
    Starts one local engine and, on request, the Kryptos Core gateway.
.DESCRIPTION
    Reads the settings in `.env` and starts Ollama (port 11434) or Colibri v2.1.0 (port 11435). The two never run
    together: starting one stops the other. Before Colibri starts, the free memory is checked, so that Windows
    does not have to move it to disk. With -WithUI it also starts the gateway at http://127.0.0.1:8787.
.PARAMETER Mode
    'fast' (Ollama), 'heavy' (Colibri) or 'ui-only' (only the gateway, no engine). Default: 'fast'.
.PARAMETER WithUI
    Also starts the gateway and its web page (workspaces/offline-chat/server.py).
.PARAMETER OpenBrowser
    Opens the web page in the browser (needs -WithUI).
.PARAMETER RamLimitGB
    Memory limit in GB for Colibri. Default: HEAVY_MOE_RAM_GB in .env, otherwise 12.
.PARAMETER Ctx
    Context length, in tokens. Default for Colibri: HEAVY_MOE_CTX in .env, otherwise 16384.
.PARAMETER Force
    Starts Colibri even with less than 10 GB of free memory.
.PARAMETER Restart
    Stops the chosen engine first, so that it starts again with the new -RamLimitGB and -Ctx.
#>

[CmdletBinding()]
param(
    [ValidateSet('fast', 'heavy', 'ui-only')]
    [string]$Mode = 'fast',
    [switch]$WithUI,
    [switch]$OpenBrowser,
    [int]$RamLimitGB = 0,
    [int]$Ctx = 0,
    [switch]$Force,
    [switch]$Restart
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$EnvFile = Join-Path $ProjectRoot ".env"

function Initialize-ToolPath {
    $candidates = New-Object System.Collections.Generic.List[string]
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if ($userPath) {
        foreach ($p in ($userPath -split ';')) {
            $trimmed = $p.Trim()
            if ($trimmed) { $candidates.Add($trimmed) }
        }
    }

    $wingetLinks = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links"
    if (Test-Path $wingetLinks) { $candidates.Add($wingetLinks) }

    $wingetPkgs = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
    if (Test-Path $wingetPkgs) {
        Get-ChildItem -Path $wingetPkgs -Directory -Filter "astral-sh.uv*" -ErrorAction SilentlyContinue | ForEach-Object {
            $candidates.Add($_.FullName)
        }
    }

    $current = @($env:Path -split ';' | Where-Object { $_ } | ForEach-Object { $_.TrimEnd('\') })
    foreach ($dir in $candidates) {
        $norm = $dir.TrimEnd('\')
        if ((Test-Path $dir) -and ($current -notcontains $norm)) {
            $env:Path = "$env:Path;$dir"
            $current += $norm
        }
    }
}

function Resolve-RealPython {
    $candidates = New-Object System.Collections.Generic.List[string]
    $venvPy = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    if (Test-Path $venvPy) { $candidates.Add($venvPy) }
    $localPy = Join-Path $env:LOCALAPPDATA "Python\bin\python.exe"
    if (Test-Path $localPy) { $candidates.Add($localPy) }

    Get-Command python -All -ErrorAction SilentlyContinue | ForEach-Object {
        if ($_.Source) { $candidates.Add($_.Source) }
    }

    $winAppsPy = Join-Path $env:LOCALAPPDATA "Microsoft\WindowsApps\python.exe"
    if (Test-Path $winAppsPy) { $candidates.Add($winAppsPy) }

    foreach ($cand in ($candidates | Select-Object -Unique)) {
        try {
            $verOut = & $cand --version 2>&1
            if ($LASTEXITCODE -eq 0 -and ($verOut -match 'Python\s+3\.')) {
                return $cand
            }
        } catch {}
    }
    return $null
}

function Import-DotEnv([string]$Path) {
    if (-not (Test-Path $Path)) { return }
    Get-Content $Path | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith('#') -and $line.Contains('=')) {
            $k, $v = $line -split '=', 2
            $key = $k.Trim()
            $val = $v.Trim()
            if (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'"))) {
                if ($val.Length -ge 2) { $val = $val.Substring(1, $val.Length - 2) }
            }
            if ([string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable($key, 'Process'))) {
                [Environment]::SetEnvironmentVariable($key, $val, 'Process')
            }
        }
    }
    Write-Host "[OK] Settings read from .env (variables already set are kept)" -ForegroundColor Green
}

function Test-HttpOk([string]$Url, [int]$TimeoutSec = 2) {
    try {
        $r = Invoke-WebRequest -Uri $Url -TimeoutSec $TimeoutSec -UseBasicParsing
        return ($r.StatusCode -ge 200 -and $r.StatusCode -lt 300)
    } catch {
        return $false
    }
}

# The heavy engine is recognised by its folder, never by the name of a program, which other programs can share.
# Its server runs through cmd.exe and Python: they count when they run a file of that folder, with all they started.
function Get-ColibriProcess {
    $folder = (Join-Path $ProjectRoot "engines\colibri") + "\"
    $launch = '(?i)' + [regex]::Escape($folder) + '(coli(\.cmd|\.py)?|openai_server\.py)("|\s|$)'
    $all = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
    $found = @{}
    foreach ($p in $all) {
        $inFolder = $p.ExecutablePath -and $p.ExecutablePath.StartsWith($folder, [System.StringComparison]::OrdinalIgnoreCase)
        $isLauncher = $p.Name -match '^(cmd|pythonw?[\d.]*|pyw?)\.exe$' -and $p.CommandLine -match $launch
        if ($inFolder -or $isLauncher) { $found[[int]$p.ProcessId] = $p }
    }
    do {
        $added = 0
        foreach ($p in $all) {
            $parent = $found[[int]$p.ParentProcessId]
            # A process older than its parent only has the number of a parent that is gone.
            if ($parent -and -not $found.ContainsKey([int]$p.ProcessId) -and $p.CreationDate -ge $parent.CreationDate) {
                $found[[int]$p.ProcessId] = $p
                $added++
            }
        }
    } while ($added -gt 0)
    return $found.Values
}

function Stop-ColibriEngine {
    $running = @(Get-ColibriProcess)
    if ($running.Count -gt 0) {
        $running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Write-Host "[STOP] Colibri stopped to free memory." -ForegroundColor Yellow
        Start-Sleep -Seconds 1
    }
}

function Stop-OllamaEngine([string]$TargetOllamaUrl) {
    $running = Get-Process -Name "ollama", "ollama app" -ErrorAction SilentlyContinue
    if ($running -or (Test-HttpOk -Url "$TargetOllamaUrl/api/version" -TimeoutSec 1)) {
        Write-Host "[STOP] Unloading the Ollama models and stopping Ollama to free the graphics card..." -ForegroundColor Yellow
        if (Get-Command ollama -ErrorAction SilentlyContinue) {
            $psOut = ollama ps 2>$null
            if ($psOut) {
                $psOut | Select-Object -Skip 1 | ForEach-Object {
                    $mName = ($_ -split '\s+')[0]
                    if ($mName) {
                        Write-Host "  Unloading: $mName"
                        ollama stop $mName 2>$null | Out-Null
                    }
                }
            }
        }
        Get-Process -Name "ollama", "ollama app" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
        for ($w = 0; $w -lt 10; $w++) {
            if (-not (Get-Process -Name "ollama", "ollama app" -ErrorAction SilentlyContinue)) { break }
            Start-Sleep -Milliseconds 300
        }
    }
}

Initialize-ToolPath
$RealPython = Resolve-RealPython
if ($RealPython) {
    $pyDir = [System.IO.Path]::GetDirectoryName($RealPython)
    if ($env:Path -notlike "$pyDir*") {
        $env:Path = "$pyDir;$env:Path"
    }
}
Import-DotEnv -Path $EnvFile

$ollamaHost = if ($env:OLLAMA_HOST) { $env:OLLAMA_HOST } else { "127.0.0.1:11434" }
$ollamaUrl  = if ($ollamaHost -match '^https?://') { $ollamaHost } else { "http://$ollamaHost" }

$heavyHost = if ($env:HEAVY_MOE_HOST) { $env:HEAVY_MOE_HOST } else { "127.0.0.1" }
if ($heavyHost -notin @('127.0.0.1', 'localhost', '::1')) {
    Write-Warning "HEAVY_MOE_HOST ('$heavyHost') is not an address of this computer: using 127.0.0.1."
    $heavyHost = "127.0.0.1"
}
$heavyPort = if ($env:HEAVY_MOE_PORT -as [int]) { [int]$env:HEAVY_MOE_PORT } else { 11435 }
$heavyUrl  = "http://${heavyHost}:${heavyPort}"

if ($Mode -eq 'fast') {
    Stop-ColibriEngine

    if ($Restart) {
        Write-Host "[RESTART] Stopping Ollama to start it with the new settings..." -ForegroundColor Yellow
        Stop-OllamaEngine -TargetOllamaUrl $ollamaUrl
    }

    if ($Ctx -gt 0) {
        [Environment]::SetEnvironmentVariable("OLLAMA_CONTEXT_LENGTH", "$Ctx", "Process")
    }

    if (-not (Test-HttpOk -Url "$ollamaUrl/api/version")) {
        if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
            Write-Error "The 'ollama' command was not found in PATH."
            exit 1
        }
        Write-Host "Starting Ollama on $ollamaUrl ..." -ForegroundColor Cyan
        Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden
        $ready = $false
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep -Milliseconds 500
            if (Test-HttpOk -Url "$ollamaUrl/api/version") { $ready = $true; break }
        }
        if (-not $ready) {
            Write-Error "Ollama did not answer on $ollamaUrl within 15 seconds."
            exit 1
        }
    }

    $ver = (Invoke-RestMethod "$ollamaUrl/api/version").version
    Write-Host "[ONLINE] Ollama v$ver is running on $ollamaUrl" -ForegroundColor Green
}
elseif ($Mode -eq 'heavy') {
    Stop-OllamaEngine -TargetOllamaUrl $ollamaUrl

    # Checked after Ollama has released its memory.
    $minFreeRam = if ($env:HEAVY_MOE_MIN_FREE_RAM_GB -as [double]) { [double]$env:HEAVY_MOE_MIN_FREE_RAM_GB } else { 14.0 }
    $os = Get-CimInstance Win32_OperatingSystem
    $freeRamGb = [math]::Round($os.FreePhysicalMemory / 1MB, 2)
    $totalRamGb = [math]::Round($os.TotalVisibleMemorySize / 1MB, 2)

    if ($freeRamGb -lt $minFreeRam) {
        Write-Host "`n[MEMORY] Free memory: $freeRamGb GB of $totalRamGb GB (recommended: at least $minFreeRam GB)" -ForegroundColor Yellow
        Write-Host "The 5 programs that use the most memory:" -ForegroundColor Yellow
        Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 5 | ForEach-Object {
            $wsGb = [math]::Round($_.WorkingSet64 / 1GB, 2)
            Write-Host ("  - {0,-24} PID {1,-7} {2,6} GiB" -f $_.ProcessName, $_.Id, $wsGb) -ForegroundColor Gray
        }
        if ($freeRamGb -lt 10.0 -and -not $Force) {
            Write-Host "`n[ERROR] Too little free memory ($freeRamGb GB, less than 10 GB): Windows would move it to disk and slow down." -ForegroundColor Red
            Write-Host "Close some programs, or use -Force to start anyway." -ForegroundColor Red
            exit 1
        } else {
            Write-Warning "Free memory ($freeRamGb GB) is below $minFreeRam GB: the computer may slow down while the model answers."
        }
    } else {
        Write-Host "[OK] Free memory: $freeRamGb GB (recommended: at least $minFreeRam GB)" -ForegroundColor Green
    }

    $coliCmd = Join-Path $ProjectRoot "engines\colibri\coli.cmd"
    if (-not (Test-Path $coliCmd)) {
        Write-Host "[ERROR] Colibri not found: $coliCmd" -ForegroundColor Red
        Write-Host "Put Colibri v2.1.0 in 'engines\colibri\' before using -Mode heavy." -ForegroundColor Yellow
        exit 1
    }

    if (-not $RealPython) {
        Write-Host "[ERROR] No working Python 3 was found." -ForegroundColor Red
        exit 1
    }

    $heavyModelsRoot = Join-Path $ProjectRoot "models\heavy-moe"
    $activeModelFile = Join-Path $heavyModelsRoot "ACTIVE_MODEL.json"
    $activeModel = $null
    $colibriDir = $null
    $modelId = if ($env:HEAVY_MOE_MODEL_ID) { $env:HEAVY_MOE_MODEL_ID } else { "heavy-moe" }
    $backend = "auto"

    if (Test-Path $activeModelFile) {
        try {
            $activeModel = Get-Content $activeModelFile -Raw | ConvertFrom-Json
            if ($activeModel.modelId) { $modelId = [string]$activeModel.modelId }
            if ($activeModel.backend) { $backend = [string]$activeModel.backend }
            if ($activeModel.colibriDir) {
                $rawDir = [string]$activeModel.colibriDir
                if ([System.IO.Path]::IsPathRooted($rawDir)) {
                    $colibriDir = $rawDir
                } elseif (Test-Path (Join-Path $ProjectRoot $rawDir)) {
                    $colibriDir = (Resolve-Path (Join-Path $ProjectRoot $rawDir)).Path
                } elseif (Test-Path (Join-Path $heavyModelsRoot $rawDir)) {
                    $colibriDir = (Resolve-Path (Join-Path $heavyModelsRoot $rawDir)).Path
                } else {
                    $colibriDir = Join-Path $ProjectRoot $rawDir
                }
            }
            if ($activeModel.env) {
                foreach ($prop in $activeModel.env.PSObject.Properties) {
                    if ([string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable($prop.Name, 'Process'))) {
                        [Environment]::SetEnvironmentVariable($prop.Name, [string]$prop.Value, 'Process')
                    }
                }
            }
        } catch {
            Write-Warning "Cannot read $activeModelFile : $_"
        }
    }

    if (-not $colibriDir -or -not (Test-Path $colibriDir)) {
        if (Test-Path $heavyModelsRoot) {
            $fallbackDir = Get-ChildItem -Path $heavyModelsRoot -Filter "*.colibri" -Directory -ErrorAction SilentlyContinue | Select-Object -First 1
            if (-not $fallbackDir) {
                $fallbackFile = Get-ChildItem -Path $heavyModelsRoot -Filter "*.colibri" -File -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
                if ($fallbackFile) { $colibriDir = $fallbackFile.DirectoryName }
            } else {
                $colibriDir = $fallbackDir.FullName
            }
        }
    }

    if (-not $colibriDir -or -not (Test-Path $colibriDir)) {
        Write-Host "[ERROR] No model for Colibri found in '$heavyModelsRoot'." -ForegroundColor Red
        Write-Host "It needs 'models\heavy-moe\ACTIVE_MODEL.json' or a '*.colibri' folder made with 'coli import --mode link'." -ForegroundColor Yellow
        exit 1
    }

    if (-not $env:KVSAVE) { [Environment]::SetEnvironmentVariable("KVSAVE", "0", "Process") }
    [Environment]::SetEnvironmentVariable("COLI_MODEL", $colibriDir, "Process")

    $ram = if ($RamLimitGB -gt 0) { $RamLimitGB } elseif ($env:HEAVY_MOE_RAM_GB -as [int]) { [int]$env:HEAVY_MOE_RAM_GB } else { 12 }
    $ctxVal = if ($Ctx -gt 0) { $Ctx } elseif ($env:HEAVY_MOE_CTX -as [int]) { [int]$env:HEAVY_MOE_CTX } else { 16384 }
    [Environment]::SetEnvironmentVariable("RAM_GB", "$ram", "Process")

    if ($Restart) {
        Write-Host "[RESTART] Stopping Colibri to apply ram=${ram}GB, ctx=$ctxVal..." -ForegroundColor Yellow
        Stop-ColibriEngine
    }

    if (-not (Test-HttpOk -Url "$heavyUrl/health" -TimeoutSec 2)) {
        Write-Host "Starting Colibri on $heavyUrl (model='$modelId', backend=$backend, ram=${ram}GB, ctx=$ctxVal)..." -ForegroundColor Cyan
        $serveArgs = @(
            "serve",
            "--model", "`"$colibriDir`"",
            "--host", $heavyHost,
            "--port", "$heavyPort",
            "--ram", "$ram",
            "--ctx", "$ctxVal",
            "--model-id", "`"$modelId`""
        )
        $proc = Start-Process -FilePath $coliCmd -ArgumentList $serveArgs -WorkingDirectory (Split-Path $coliCmd -Parent) -WindowStyle Hidden -PassThru

        $ready = $false
        for ($i = 0; $i -lt 90; $i++) {
            Start-Sleep -Seconds 1
            if (Test-HttpOk -Url "$heavyUrl/health" -TimeoutSec 2) {
                $ready = $true
                break
            }
            if ($proc.HasExited) {
                Write-Host "[ERROR] Colibri stopped before it was ready (exit code $($proc.ExitCode))." -ForegroundColor Red
                exit 1
            }
        }
        if (-not $ready) {
            Write-Error "Colibri did not answer on $heavyUrl/health within 90 seconds."
            exit 1
        }
    }

    Write-Host "[ONLINE] Colibri is running on $heavyUrl (model=$modelId, ram=${ram}GB, ctx=$ctxVal)" -ForegroundColor Green
}
elseif ($Mode -eq 'ui-only') {
    Write-Host "[UI-ONLY] Starting only the gateway, without an engine." -ForegroundColor Cyan
    $WithUI = $true
}

if ($WithUI) {
    $uiHost = if ($env:OFFLINE_CHAT_HOST) { $env:OFFLINE_CHAT_HOST } else { "127.0.0.1" }
    $uiPort = if ($env:OFFLINE_CHAT_PORT) { $env:OFFLINE_CHAT_PORT } else { "8787" }
    $uiUrl  = "http://${uiHost}:${uiPort}"
    $serverPy = Join-Path $ProjectRoot "workspaces\offline-chat\server.py"

    $uiUp = Test-HttpOk -Url "$uiUrl/" -TimeoutSec 1
    if (-not $uiUp) {
        if (-not $RealPython) {
            Write-Error "No working Python 3 was found to start $serverPy."
            exit 1
        }
        Write-Host "Starting the gateway on $uiUrl ..." -ForegroundColor Cyan
        Start-Process -FilePath $RealPython -ArgumentList "`"$serverPy`"" -WorkingDirectory $ProjectRoot -WindowStyle Hidden | Out-Null
        for ($i = 0; $i -lt 10; $i++) {
            Start-Sleep -Milliseconds 500
            if (Test-HttpOk -Url "$uiUrl/" -TimeoutSec 1) { break }
        }
    }
    Write-Host "[ONLINE] Kryptos Core is running on $uiUrl" -ForegroundColor Green
    if ($OpenBrowser) {
        $env:PYTHONPATH = $ProjectRoot
        & $RealPython -m workspaces.local_llm_core.cli open --base-url $uiUrl
    }
}
