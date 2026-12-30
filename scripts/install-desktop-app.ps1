<#
.SYNOPSIS
    Adds Kryptos Core to the desktop and to the Start menu, or removes it.
.DESCRIPTION
    Creates two shortcuts that start the app without a console window:
      - <Desktop>\Kryptos Core.lnk
      - <StartMenu>\Programs\Kryptos Core.lnk
    If `launcher\local-llm.ico` is missing, it is drawn first.
.PARAMETER Uninstall
    Removes the two shortcuts.
.PARAMETER ForceIcon
    Draws `launcher\local-llm.ico` again even if it exists.
#>

[CmdletBinding()]
param(
    [switch]$Uninstall,
    [switch]$ForceIcon
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$LauncherDir = Join-Path $ProjectRoot "launcher"
$IconScript  = Join-Path $LauncherDir "generate-icon.ps1"
$IconPath    = Join-Path $LauncherDir "local-llm.ico"
$VbsPath     = Join-Path $LauncherDir "launch-app.vbs"

$DesktopDir   = [Environment]::GetFolderPath('Desktop')
$StartMenuDir = [Environment]::GetFolderPath('Programs')

$DesktopLnk   = Join-Path $DesktopDir "Kryptos Core.lnk"
$StartMenuLnk = Join-Path $StartMenuDir "Kryptos Core.lnk"
$wsh = New-Object -ComObject WScript.Shell

# Shortcuts of older versions have another name: only those that open this folder are removed.
foreach ($oldLnk in @((Join-Path $DesktopDir "Local LLM.lnk"), (Join-Path $StartMenuDir "Local LLM.lnk"))) {
    if ((Test-Path $oldLnk) -and $wsh.CreateShortcut($oldLnk).Arguments -eq "`"$VbsPath`"") {
        Remove-Item -Path $oldLnk -Force
    }
}

if ($Uninstall) {
    foreach ($lnk in @($DesktopLnk, $StartMenuLnk)) {
        if (Test-Path $lnk) {
            Remove-Item -Path $lnk -Force
            Write-Host "[OK] Removed: $lnk" -ForegroundColor Yellow
        }
    }
    Write-Host "[OK] The Kryptos Core shortcuts are removed." -ForegroundColor Green
    exit 0
}

if (-not (Test-Path $VbsPath)) {
    Write-Error "Launcher not found: $VbsPath"
    exit 1
}

if ($ForceIcon -or -not (Test-Path $IconPath)) {
    & $IconScript -OutPath $IconPath
}

$wscriptExe = Join-Path $env:WINDIR "System32\wscript.exe"

foreach ($lnkPath in @($DesktopLnk, $StartMenuLnk)) {
    $sc = $wsh.CreateShortcut($lnkPath)
    $sc.TargetPath       = $wscriptExe
    $sc.Arguments        = "`"$VbsPath`""
    $sc.WorkingDirectory = $ProjectRoot
    $sc.IconLocation     = "$IconPath,0"
    $sc.Description      = "Kryptos Core - AI models on your own computer"
    $sc.WindowStyle      = 7
    $sc.Save()
    Write-Host "[OK] Shortcut created: $lnkPath" -ForegroundColor Green
}

Write-Host "`nOpen 'Kryptos Core' from the desktop or from the Start menu." -ForegroundColor Cyan
