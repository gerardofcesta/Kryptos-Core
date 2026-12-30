<#
.SYNOPSIS
    Unloads the models and stops the local services: Ollama, Colibri, the gateway, the tray icon and the app window.
    It also deletes the temporary browser profile of the app window.
.PARAMETER KeepUI
    Stops only the engines and leaves the gateway, the tray icon and the window running.
#>

[CmdletBinding()]
param(
    [switch]$KeepUI
)

$ErrorActionPreference = 'SilentlyContinue'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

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

$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($userPath) {
    foreach ($p in ($userPath -split ';')) {
        $dir = $p.Trim()
        if ($dir -and (Test-Path $dir) -and ($env:Path -notlike "*$dir*")) {
            $env:Path = "$env:Path;$dir"
        }
    }
}

Write-Host "Unloading the Ollama models..." -ForegroundColor Cyan
$ollamaRunning = Get-Process -Name "ollama" -ErrorAction SilentlyContinue
if ($ollamaRunning -and (Get-Command ollama -ErrorAction SilentlyContinue)) {
    $psOut = ollama ps 2>$null
    if ($psOut) {
        $psOut | Select-Object -Skip 1 | ForEach-Object {
            $name = ($_ -split '\s+')[0]
            if ($name) {
                Write-Host "  Unloading: $name"
                ollama stop $name 2>$null | Out-Null
            }
        }
    }
}

Write-Host "Stopping Ollama..." -ForegroundColor Cyan
Get-Process -Name "ollama", "ollama app" -ErrorAction SilentlyContinue | Stop-Process -Force

Write-Host "Stopping Colibri..." -ForegroundColor Cyan
Get-ColibriProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

# The gateway runs from server.py, as a module of this package or through the installed commands.
function Get-GatewayProcess {
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -match '^(KryptosCore|kryptos-core|kryptos-desktop)\.exe$' -or (
            $_.Name -match '^(pythonw?[\d.]*|pyw?|uv)\.exe$' -and
            $_.CommandLine -match '(?i)offline-chat.*server\.py|workspaces\.local_llm_core\.(cli|desktop)\b|[\\/]scripts[\\/]kryptos-(core|desktop)\b'
        )
    }
}

if (-not $KeepUI) {
    Write-Host "Stopping the gateway, the tray icon and the app window..." -ForegroundColor Cyan
    Get-CimInstance Win32_Process -Filter "Name LIKE 'pwsh%' OR Name LIKE 'powershell%'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -match '-File\s+"?[^"]*launcher\\tray-app\.ps1' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

    $appBrowsers = @(Get-CimInstance Win32_Process -Filter "Name = 'msedge.exe' OR Name = 'chrome.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            $_.CommandLine -match "(KryptosCore|LocalLLM)-AppProfile" -or
            $_.CommandLine -like "*launcher*.app-profile*"
        })
    foreach ($bp in $appBrowsers) {
        Stop-Process -Id $bp.ProcessId -Force -ErrorAction SilentlyContinue
    }
    if ($appBrowsers.Count -gt 0) {
        Start-Sleep -Milliseconds 600
    }

    Get-GatewayProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

    # Browser profiles of the app window: they are temporary. Older versions used the LocalLLM name and launcher\.app-profile.
    $cleanedProfiles = 0
    $legacyProfileDir = Join-Path $ProjectRoot "launcher\.app-profile"
    if (Test-Path $legacyProfileDir) {
        Remove-Item -Path $legacyProfileDir -Recurse -Force -ErrorAction SilentlyContinue
        if (-not (Test-Path $legacyProfileDir)) { $cleanedProfiles++ }
    }
    $tempProfileDirs = @(Get-ChildItem -Path ([System.IO.Path]::GetTempPath()) -Directory -Filter "*-AppProfile-*" -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^(KryptosCore|LocalLLM)-AppProfile-' })
    foreach ($tp in $tempProfileDirs) {
        for ($attempt = 0; $attempt -lt 3; $attempt++) {
            Remove-Item -Path $tp.FullName -Recurse -Force -ErrorAction SilentlyContinue
            if (-not (Test-Path $tp.FullName)) { break }
            Start-Sleep -Milliseconds 250
        }
        if (-not (Test-Path $tp.FullName)) { $cleanedProfiles++ }
    }
    if ($cleanedProfiles -gt 0) {
        Write-Host "  Browser profiles deleted: $cleanedProfiles." -ForegroundColor Gray
    }

    Write-Host "[OK] All local services are stopped." -ForegroundColor Green
} else {
    Write-Host "[OK] The engines are stopped. The gateway is still running." -ForegroundColor Green
}
