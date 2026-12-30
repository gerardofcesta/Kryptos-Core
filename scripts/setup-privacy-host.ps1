<#
.SYNOPSIS
    Keeps text held in memory from being written in clear on the disk by WSL2 or by Windows.
.DESCRIPTION
    1. Sets `swap=0` under `[wsl2]` in %USERPROFILE%\.wslconfig, so that WSL2 has no swap file. If the file exists,
       a dated copy is saved first and every other setting stays as it is; otherwise it is created from
       config\wslconfig.template.
    2. Checks whether Windows encrypts its page file (`fsutil behavior query encryptpagingfile`). If it does not,
       the script turns encryption on only when it runs as administrator with -ApplyPagefileEncryption;
       otherwise it shows the command to run. A restart is needed.
.PARAMETER ApplyWslConfig
    Updates %USERPROFILE%\.wslconfig. This already happens without -CheckOnly.
.PARAMETER ApplyPagefileEncryption
    When run as administrator and without -CheckOnly, runs `fsutil behavior set encryptpagingfile 1`.
.PARAMETER CheckOnly
    Only checks the two settings and changes nothing.
#>

[CmdletBinding()]
param(
    [switch]$ApplyWslConfig,
    [switch]$ApplyPagefileEncryption,
    [switch]$CheckOnly
)

$ErrorActionPreference = 'Stop'
$ProjectRoot   = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$TemplatePath  = Join-Path $ProjectRoot "config\wslconfig.template"
$WslConfigPath = Join-Path $env:USERPROFILE ".wslconfig"
$Utf8NoBom     = New-Object System.Text.UTF8Encoding($false)

function Test-IsAdministrator {
    try {
        $identity  = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($identity)
        return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch {
        return $false
    }
}

function Parse-Wsl2Settings([string]$FilePath) {
    $result = @{
        Exists         = $false
        HasWsl2Section = $false
        Swap           = $null
    }
    if (-not (Test-Path $FilePath)) { return $result }

    $result.Exists = $true
    $inWsl2 = $false
    foreach ($rawLine in (Get-Content -Path $FilePath -Encoding UTF8)) {
        $line = $rawLine.Trim()
        if (-not $line -or $line.StartsWith('#') -or $line.StartsWith(';')) { continue }
        if ($line -match '^\[([^\]]+)\]$') {
            $inWsl2 = ($Matches[1].Trim().ToLowerInvariant() -eq 'wsl2')
            if ($inWsl2) { $result.HasWsl2Section = $true }
            continue
        }
        if ($inWsl2 -and $line -match '^swap\s*=\s*(.+)$') { $result.Swap = $Matches[1].Trim() }
    }
    return $result
}

function Merge-WslConfigContent([string[]]$ExistingLines) {
    $out = New-Object System.Collections.Generic.List[string]
    $inWsl2 = $false
    $foundWsl2Section = $false
    $seenSwap = $false

    foreach ($rawLine in $ExistingLines) {
        $trimmed = $rawLine.Trim()
        if ($trimmed -match '^\[([^\]]+)\]$') {
            $secName = $Matches[1].Trim().ToLowerInvariant()
            if ($inWsl2 -and $secName -ne 'wsl2') {
                if (-not $seenSwap) { $out.Add("swap=0"); $seenSwap = $true }
                $inWsl2 = $false
            }
            if ($secName -eq 'wsl2') {
                $inWsl2 = $true
                $foundWsl2Section = $true
            }
            $out.Add($rawLine)
            continue
        }

        if ($inWsl2 -and $trimmed -match '^swap\s*=') {
            $seenSwap = $true
            $out.Add("swap=0")
            continue
        }

        $out.Add($rawLine)
    }

    if ($inWsl2) {
        if (-not $seenSwap) { $out.Add("swap=0") }
    } elseif (-not $foundWsl2Section) {
        if ($out.Count -gt 0 -and $out[$out.Count - 1].Trim() -ne '') {
            $out.Add("")
        }
        $out.Add("# Kryptos Core: no swap file, so that WSL2 does not write memory to the disk")
        $out.Add("[wsl2]")
        $out.Add("swap=0")
    }

    return ($out -join "`r`n") + "`r`n"
}

function Get-EncryptPagingFileState {
    try {
        $raw = & fsutil behavior query encryptpagingfile 2>&1 | Out-String
        if ($raw -match '(?i)EncryptPagingFile\s*=\s*(\d+)') {
            return [pscustomobject]@{
                Available = $true
                Value     = [int]$Matches[1]
                Raw       = $raw.Trim()
            }
        }
        return [pscustomobject]@{
            Available = $false
            Value     = -1
            Raw       = $raw.Trim()
        }
    } catch {
        return [pscustomobject]@{
            Available = $false
            Value     = -1
            Raw       = $_.Exception.Message
        }
    }
}

Write-Host "`n=== Kryptos Core: privacy settings of this computer ===" -ForegroundColor Cyan

# ------------------------------------------------------------------------------
# 1. WSL2 settings (%USERPROFILE%\.wslconfig)
# ------------------------------------------------------------------------------
$wslCompliant = $false
$shouldApplyWsl = (-not $CheckOnly) -or $ApplyWslConfig
if ($CheckOnly) { $shouldApplyWsl = $false }

$wslState = Parse-Wsl2Settings -FilePath $WslConfigPath
$alreadyHardened = $wslState.Exists -and $wslState.HasWsl2Section -and ($wslState.Swap -eq '0')

if ($CheckOnly) {
    if ($alreadyHardened) {
        Write-Host "[OK]   $WslConfigPath already has swap=0" -ForegroundColor Green
        $wslCompliant = $true
    } elseif (-not $wslState.Exists) {
        Write-Host "[WARN] $WslConfigPath does not exist: run scripts\setup-privacy-host.ps1 to create it" -ForegroundColor Yellow
    } else {
        Write-Host "[WARN] $WslConfigPath does not have swap=0 under [wsl2]" -ForegroundColor Yellow
    }
} elseif ($shouldApplyWsl) {
    if (-not (Test-Path $TemplatePath)) {
        Write-Host "[ERR]  Template not found: $TemplatePath" -ForegroundColor Red
        exit 1
    }

    if (-not $wslState.Exists) {
        $templateContent = Get-Content -Path $TemplatePath -Raw -Encoding UTF8
        [System.IO.File]::WriteAllText($WslConfigPath, $templateContent, $Utf8NoBom)
        Write-Host "[OK]   Created $WslConfigPath from config\wslconfig.template (swap=0)." -ForegroundColor Green
        Write-Host "       If WSL2 or Docker Desktop is running, run 'wsl --shutdown' to apply it." -ForegroundColor Gray
    } elseif ($alreadyHardened) {
        Write-Host "[OK]   $WslConfigPath already has swap=0. Nothing to change." -ForegroundColor Green
    } else {
        $stamp = Get-Date -Format "yyyyMMdd_HHmmss"
        $backupPath = "$WslConfigPath.bak.$stamp"
        Copy-Item -Path $WslConfigPath -Destination $backupPath -Force
        Write-Host "[INFO] Copy of the existing file saved in: $backupPath" -ForegroundColor Cyan

        $existingLines = @(Get-Content -Path $WslConfigPath -Encoding UTF8)
        $mergedContent = Merge-WslConfigContent -ExistingLines $existingLines
        [System.IO.File]::WriteAllText($WslConfigPath, $mergedContent, $Utf8NoBom)
        Write-Host "[OK]   Set swap=0 under [wsl2] in $WslConfigPath. The other settings are unchanged." -ForegroundColor Green
        Write-Host "       Run 'wsl --shutdown' (or restart Docker Desktop) to apply it." -ForegroundColor Gray
    }

    $verifyState = Parse-Wsl2Settings -FilePath $WslConfigPath
    $wslCompliant = $verifyState.Exists -and $verifyState.HasWsl2Section -and ($verifyState.Swap -eq '0')
    if (-not $wslCompliant) {
        Write-Host "[ERR]  swap=0 was not found in $WslConfigPath after writing it." -ForegroundColor Red
        exit 1
    }
}

# ------------------------------------------------------------------------------
# 2. Encryption of the Windows page file (EncryptPagingFile)
# ------------------------------------------------------------------------------
$pf = Get-EncryptPagingFileState
$isAdmin = Test-IsAdministrator

if ($pf.Available -and $pf.Value -eq 1) {
    Write-Host "[OK]   Windows encrypts its page file (EncryptPagingFile = 1)." -ForegroundColor Green
} elseif ($pf.Available -and $pf.Value -eq 0) {
    if ($isAdmin -and $ApplyPagefileEncryption -and (-not $CheckOnly)) {
        Write-Host "[INFO] Turning on the encryption of the Windows page file..." -ForegroundColor Cyan
        $setOut = & fsutil behavior set encryptpagingfile 1 2>&1 | Out-String
        if ($LASTEXITCODE -eq 0) {
            Write-Host "[OK]   EncryptPagingFile set to 1. Restart Windows to apply it." -ForegroundColor Green
            if ($setOut.Trim()) {
                Write-Host ("       {0}" -f $setOut.Trim()) -ForegroundColor Gray
            }
        } else {
            Write-Host "[ERR]  fsutil behavior set encryptpagingfile 1 failed: $($setOut.Trim())" -ForegroundColor Red
            exit 1
        }
    } elseif ($isAdmin -and (-not $CheckOnly)) {
        Write-Host "[WARN] Windows does not encrypt its page file (EncryptPagingFile = 0)." -ForegroundColor Yellow
        Write-Host "       Run this script again with -ApplyPagefileEncryption, or run:" -ForegroundColor Gray
        Write-Host "       fsutil behavior set encryptpagingfile 1" -ForegroundColor White
        Write-Host "       Then restart Windows." -ForegroundColor Gray
    } else {
        Write-Host ""
        Write-Host "[WARN] Windows does not encrypt its page file (EncryptPagingFile = 0)." -ForegroundColor Yellow
        Write-Host "       To encrypt the memory that Windows writes to pagefile.sys, run this command, confirm the" -ForegroundColor Gray
        Write-Host "       administrator request and restart Windows:" -ForegroundColor Gray
        Write-Host "Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile -Command `"fsutil behavior set encryptpagingfile 1; Read-Host Press Enter`"'" -ForegroundColor White
        Write-Host ""
    }
} else {
    Write-Host "[WARN] fsutil behavior query encryptpagingfile gave no answer: $($pf.Raw)" -ForegroundColor Yellow
}

if ($CheckOnly -and (-not $wslCompliant)) {
    exit 1
}

exit 0
