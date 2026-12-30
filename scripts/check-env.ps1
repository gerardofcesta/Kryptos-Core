<#
.SYNOPSIS
    Shows what Kryptos Core finds on this computer. It changes nothing.
.DESCRIPTION
    Graphics card, free memory, disk space, installed commands (with uv and Colibri), local services
    listed in config/endpoints.json and models on disk.
#>

[CmdletBinding()]
param()

$ErrorActionPreference = 'SilentlyContinue'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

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
                return [PSCustomObject]@{
                    Path    = $cand
                    Version = ($verOut | Select-Object -First 1).ToString().Trim()
                }
            }
        } catch {}
    }
    return $null
}

function Write-Section([string]$Title) {
    Write-Host ""
    Write-Host "=== $Title ===" -ForegroundColor Cyan
}

function Test-HttpEndpoint([string]$Url, [int]$TimeoutSec = 2) {
    try {
        $resp = Invoke-WebRequest -Uri $Url -Method Get -TimeoutSec $TimeoutSec -UseBasicParsing
        return ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 400)
    } catch {
        return $false
    }
}

Initialize-ToolPath
$realPython = Resolve-RealPython
if ($realPython) {
    $pyDir = [System.IO.Path]::GetDirectoryName($realPython.Path)
    if ($env:Path -notlike "$pyDir*") {
        $env:Path = "$pyDir;$env:Path"
    }
}

# The memory threshold can be changed in .env.
$minFreeRam = 14.0
$envFile = Join-Path $ProjectRoot ".env"
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        if ($_ -match '^\s*HEAVY_MOE_MIN_FREE_RAM_GB\s*=\s*(.+)$') {
            $parsed = 0.0
            if ([double]::TryParse($Matches[1].Trim(), [System.Globalization.NumberStyles]::Any, [System.Globalization.CultureInfo]::InvariantCulture, [ref]$parsed)) {
                $minFreeRam = $parsed
            }
        }
    }
}

Write-Section "Graphics card"
if (Get-Command nvidia-smi) {
    $gpu = nvidia-smi --query-gpu=name,memory.used,memory.free,memory.total,temperature.gpu,power.draw,driver_version --format=csv,noheader
    Write-Host "  $gpu" -ForegroundColor Green
} else {
    Write-Host "  nvidia-smi not found" -ForegroundColor Yellow
}

Write-Section "Memory and disks"
$os = Get-CimInstance Win32_OperatingSystem
$ramTotal = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1)
$ramFree  = [math]::Round($os.FreePhysicalMemory / 1MB, 1)
Write-Host ("  Memory: {0} GB free of {1} GB" -f $ramFree, $ramTotal)
if ($ramFree -ge $minFreeRam) {
    Write-Host ("  [OK]       Enough free memory for Colibri: {0} GB (recommended: at least {1} GB)" -f $ramFree, $minFreeRam) -ForegroundColor Green
} elseif ($ramFree -ge 10.0) {
    Write-Host ("  [WARNING]  Little free memory for Colibri: {0} GB (recommended: at least {1} GB). Close large programs before -Mode heavy." -f $ramFree, $minFreeRam) -ForegroundColor Yellow
} else {
    Write-Host ("  [CRITICAL] Too little free memory for Colibri: {0} GB, less than 10 GB. Windows would move it to disk." -f $ramFree) -ForegroundColor Red
}

# Single letters only: PowerShell 7 also has a "Temp" drive. An empty disc reader has no free space to show.
foreach ($d in (Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Name.Length -eq 1 -and $null -ne $_.Free })) {
    $freeGb  = [math]::Round($d.Free / 1GB, 1)
    $totalGb = [math]::Round(($d.Used + $d.Free) / 1GB, 1)
    Write-Host ("  Drive {0}:\ -> {1} GB free of {2} GB" -f $d.Name, $freeGb, $totalGb)
}

Write-Section "Commands"
$tools = @('ollama', 'lms', 'llama-server', 'python', 'uv', 'nvcc', 'hf', 'git', 'wsl')
foreach ($t in $tools) {
    if ($t -eq 'python') {
        if ($realPython) {
            Write-Host ("  [OK]   {0,-14} -> {1} ({2})" -f $t, $realPython.Path, $realPython.Version) -ForegroundColor Green
        } else {
            Write-Host ("  [----] {0,-14} -> no working Python 3" -f $t) -ForegroundColor Yellow
        }
        continue
    }
    $cmd = Get-Command $t
    if ($cmd) {
        Write-Host ("  [OK]   {0,-14} -> {1}" -f $t, $cmd.Source) -ForegroundColor Green
    } else {
        Write-Host ("  [----] {0,-14} -> not installed" -f $t) -ForegroundColor DarkGray
    }
}

$coliCmd = Join-Path $ProjectRoot "engines\colibri\coli.cmd"
$coliDir = Join-Path $ProjectRoot "engines\colibri"
if (Test-Path $coliCmd) {
    $coliVer = "installed"
    $verPy = Join-Path $coliDir "version.py"
    if (Test-Path $verPy) {
        $verMatch = Select-String -Path $verPy -Pattern '__version__\s*=\s*["'']([^"'']+)["'']' | Select-Object -First 1
        if ($verMatch) { $coliVer = "v$($verMatch.Matches[0].Groups[1].Value)" }
    }
    $cudaDll = Test-Path (Join-Path $coliDir "coli_cuda.dll")
    $cudaTag = if ($cudaDll) { "CUDA+Vulkan" } else { "Vulkan/CPU" }
    Write-Host ("  [OK]   {0,-14} -> {1} ({2}, {3})" -f "colibri", $coliCmd, $coliVer, $cudaTag) -ForegroundColor Green
} else {
    Write-Host ("  [----] {0,-14} -> not installed in engines\colibri\" -f "colibri") -ForegroundColor DarkGray
}

Write-Section "Local services"
$endpointsFile = Join-Path $ProjectRoot "config\endpoints.json"
if (Test-Path $endpointsFile) {
    $cfg = Get-Content $endpointsFile -Raw | ConvertFrom-Json
    foreach ($prop in $cfg.endpoints.PSObject.Properties) {
        $name = $prop.Name
        $ep = $prop.Value
        $healthUrl = "$($ep.baseUrl)$($ep.healthPath)"
        $online = Test-HttpEndpoint -Url $healthUrl
        if ($online) {
            Write-Host ("  [ONLINE]  {0,-16} ({1})" -f $name, $ep.baseUrl) -ForegroundColor Green
        } else {
            Write-Host ("  [OFFLINE] {0,-16} ({1})" -f $name, $ep.baseUrl) -ForegroundColor Yellow
        }
    }
} else {
    Write-Host "  config/endpoints.json not found." -ForegroundColor Red
}

Write-Section "Models on disk"
if (Test-Path "$env:USERPROFILE\.ollama\models\manifests") {
    $olCount = (Get-ChildItem "$env:USERPROFILE\.ollama\models\manifests" -Recurse -File | Measure-Object).Count
    Write-Host "  Ollama models           : $olCount"
} else {
    Write-Host "  Ollama models           : 0"
}
if (Test-Path "$env:USERPROFILE\.lmstudio\models") {
    $lmFiles = Get-ChildItem "$env:USERPROFILE\.lmstudio\models" -Recurse -File | Where-Object { $_.Extension -in '.gguf','.safetensors','.bin' }
    Write-Host ("  LM Studio model files   : {0}" -f ($lmFiles | Measure-Object).Count)
} else {
    Write-Host "  LM Studio model files   : 0"
}

$heavyDir = Join-Path $ProjectRoot "models\heavy-moe"
$activeModelFile = Join-Path $heavyDir "ACTIVE_MODEL.json"
if (Test-Path $heavyDir) {
    $ggufFiles = @(Get-ChildItem $heavyDir -Recurse -File -Filter "*.gguf" -ErrorAction SilentlyContinue)
    $ggufBytes = ($ggufFiles | Measure-Object -Property Length -Sum).Sum
    $ggufGb = if ($ggufBytes) { [math]::Round($ggufBytes / 1GB, 2) } else { 0 }
    $colibriDirs = @(Get-ChildItem $heavyDir -Recurse -Directory -Filter "*.colibri" -ErrorAction SilentlyContinue)
    Write-Host ("  Colibri                 : {0} .gguf files ({1} GiB) | .colibri folders: {2}" -f $ggufFiles.Count, $ggufGb, $colibriDirs.Count)
    if (Test-Path $activeModelFile) {
        try {
            $am = Get-Content $activeModelFile -Raw | ConvertFrom-Json
            Write-Host ("  ACTIVE_MODEL.json       : id={0}, backend={1}, dir={2}" -f $am.modelId, $am.backend, $am.colibriDir) -ForegroundColor Green
        } catch {
            Write-Host "  ACTIVE_MODEL.json       : present, but not valid JSON" -ForegroundColor Yellow
        }
    } else {
        Write-Host "  ACTIVE_MODEL.json       : missing" -ForegroundColor DarkGray
    }
} else {
    Write-Host "  Colibri                 : no models\heavy-moe folder" -ForegroundColor DarkGray
}

Write-Host ""
