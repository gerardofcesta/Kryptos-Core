<#
.SYNOPSIS
    Privacy checks on this Windows computer while Kryptos Core is in use.
.DESCRIPTION
    scripts/privacy_audit.py checks the files of the repository, on every system. This script also looks at the
    open ports, the connections of the running engines and the settings of Windows. It makes 7 checks:
      1. The ports of the engines and of the gateway are open only to this computer (127.0.0.1 or ::1).
      2. The engines, the gateway and the app window have no connection to other computers.
      3. The web page and the gateway name no external address, and the page has a strict content policy (CSP).
      4. .gitignore has the required rules, and the folder holds no logs or saved chats.
      5. The privacy settings in .env have the expected values.
      6. Nothing is left on disk by accident: KVSAVE=0, Cache-Control no-store, swap=0 in .wslconfig, no browser
         profile left behind, encrypted Windows page file. The documents in workspaces/vault are only counted.
      7. The gateway refuses unknown hosts, other websites and requests without its key.
    The exit code is 0 if all the checks pass, otherwise 1.
.PARAMETER Strict
    Check 6 also fails if the Windows page file is not encrypted.
#>

[CmdletBinding()]
param(
    [switch]$Strict
)

$ErrorActionPreference = 'Continue'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$TotalChecks = 7
$allPassed   = $true

function Report-Check([int]$Num, [string]$Title, [bool]$Passed, [string]$Detail) {
    if ($Passed) {
        Write-Host ("[PASS] Check {0}/{1} - {2}" -f $Num, $TotalChecks, $Title) -ForegroundColor Green
    } else {
        Write-Host ("[FAIL] Check {0}/{1} - {2}" -f $Num, $TotalChecks, $Title) -ForegroundColor Red
        $script:allPassed = $false
    }
    if ($Detail) {
        Write-Host ("       {0}" -f $Detail) -ForegroundColor Gray
    }
}

Write-Host "`n=== Kryptos Core privacy audit ($TotalChecks checks) ===" -ForegroundColor Cyan

# ------------------------------------------------------------------------------
# Check 1: open ports
# ------------------------------------------------------------------------------
$targetPorts = @(11434, 11435, 8787, 1234)
$loopbackAddrs = @('127.0.0.1', '::1')
$listenSockets = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in $targetPorts })
$badListeners = @($listenSockets | Where-Object { $_.LocalAddress -notin $loopbackAddrs })

if ($badListeners.Count -eq 0) {
    $activeSummary = if ($listenSockets.Count -gt 0) {
        ($listenSockets | ForEach-Object { "$($_.LocalAddress):$($_.LocalPort)" } | Select-Object -Unique) -join ', '
    } else {
        "none of these ports is open now"
    }
    Report-Check 1 "Ports open only to this computer ($($targetPorts -join ', '))" $true "Open: $activeSummary"
} else {
    $badSummary = ($badListeners | ForEach-Object { "$($_.LocalAddress):$($_.LocalPort) (PID $($_.OwningProcess))" }) -join '; '
    Report-Check 1 "Ports open only to this computer ($($targetPorts -join ', '))" $false "Open to other computers: $badSummary"
}

# ------------------------------------------------------------------------------
# Check 2: connections of the engines, of the gateway and of the app window
# ------------------------------------------------------------------------------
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

# The gateway runs from server.py, as a module of this package or through the installed commands.
function Get-GatewayProcess {
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -match '^(KryptosCore|kryptos-core|kryptos-desktop)\.exe$' -or (
            $_.Name -match '^(pythonw?[\d.]*|pyw?|uv)\.exe$' -and
            $_.CommandLine -match '(?i)offline-chat.*server\.py|workspaces\.local_llm_core\.(cli|desktop)\b|[\\/]scripts[\\/]kryptos-(core|desktop)\b'
        )
    }
}

$llmProcRegex = '^(ollama|llama-server|lms|lm studio)'
$llmPids = New-Object 'System.Collections.Generic.HashSet[int]'

Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match $llmProcRegex } | ForEach-Object {
    [void]$llmPids.Add([int]$_.Id)
}
Get-GatewayProcess | ForEach-Object { [void]$llmPids.Add([int]$_.ProcessId) }
Get-ColibriProcess | ForEach-Object { [void]$llmPids.Add([int]$_.ProcessId) }
Get-CimInstance Win32_Process -Filter "Name = 'msedge.exe' OR Name = 'chrome.exe'" -ErrorAction SilentlyContinue | Where-Object {
    $_.CommandLine -match "(KryptosCore|LocalLLM)-AppProfile" -or
    $_.CommandLine -like "*launcher*.app-profile*"
} | ForEach-Object {
    [void]$llmPids.Add([int]$_.ProcessId)
}

$established = @()
if ($llmPids.Count -gt 0) {
    $established = @(Get-NetTCPConnection -State Established -ErrorAction SilentlyContinue | Where-Object { $llmPids.Contains([int]$_.OwningProcess) })
}

$allowedRemote = @('127.0.0.1', '::1', '::ffff:127.0.0.1')
$badOutbound = @($established | Where-Object { $_.RemoteAddress -notin $allowedRemote })

if ($badOutbound.Count -eq 0) {
    Report-Check 2 "No connections to other computers from the engines, the gateway and the app window" $true "Processes checked: $($llmPids.Count) | External connections: 0"
} else {
    $outList = ($badOutbound | ForEach-Object {
        $pName = (Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue).ProcessName
        "$pName($($_.OwningProcess)) -> $($_.RemoteAddress):$($_.RemotePort)"
    }) -join '; '
    Report-Check 2 "No connections to other computers from the engines, the gateway and the app window" $false "External connections: $outList"
}

# ------------------------------------------------------------------------------
# Check 3: external addresses and content policy in the files
# ------------------------------------------------------------------------------
$uiDistDir    = Join-Path $ProjectRoot "workspaces\offline-chat\web\dist"
$uiDistIndex  = Join-Path $uiDistDir "index.html"
$uiServerPath = Join-Path $ProjectRoot "workspaces\offline-chat\server.py"
$coreDir      = Join-Path $ProjectRoot "workspaces\local_llm_core"
$check3Ok = $true
$check3Notes = New-Object System.Collections.Generic.List[string]
$serverRaw = ""
$allowedXmlNamespaces = @(
    'http://www.w3.org/1998/Math/MathML',
    'http://www.w3.org/1999/xhtml',
    'http://www.w3.org/1999/xlink',
    'http://www.w3.org/2000/svg',
    'http://www.w3.org/XML/1998/namespace'
)

if (-not (Test-Path $uiServerPath) -or -not (Test-Path $uiDistIndex)) {
    $check3Ok = $false
    $check3Notes.Add("workspaces/offline-chat/web/dist/index.html or server.py is missing")
} else {
    $scanFiles = New-Object System.Collections.Generic.List[string]
    $scanFiles.Add($uiServerPath)
    if (Test-Path $uiDistDir) {
        Get-ChildItem -Path $uiDistDir -Recurse -File -Include *.html,*.js,*.mjs,*.css,*.json | ForEach-Object { $scanFiles.Add($_.FullName) }
    }
    if (Test-Path $coreDir) {
        Get-ChildItem -Path $coreDir -Recurse -File -Filter *.py | Where-Object { $_.FullName -notlike "*\tests\*" } | ForEach-Object { $scanFiles.Add($_.FullName) }
    }

    foreach ($filePath in $scanFiles) {
        $content = Get-Content -Path $filePath -Raw -Encoding UTF8
        $urlMatches = [regex]::Matches($content, 'https?://([^\s"''`<>)]+)')
        foreach ($m in $urlMatches) {
            $fullUrl = $m.Value
            if ($fullUrl -in $allowedXmlNamespaces) { continue }
            $hostAndPath = $m.Groups[1].Value
            $hostPart = $hostAndPath.Split('/')[0].Split('?')[0].Split('#')[0].Split(':')[0]
            # A host filled in at run time, such as {HOST} or ${host}, is not an external address.
            if ($hostPart -match '^[\{\$]') { continue }
            if ($hostPart -notin @('127.0.0.1', 'localhost', '[::1]')) {
                $check3Ok = $false
                $check3Notes.Add("External address in $([System.IO.Path]::GetFileName($filePath)): $fullUrl")
            }
        }
    }

    $serverRaw = Get-Content -Path $uiServerPath -Raw -Encoding UTF8
    $secPyPath = Join-Path $coreDir "security.py"
    $secPyRaw = if (Test-Path $secPyPath) { Get-Content -Path $secPyPath -Raw -Encoding UTF8 } else { "" }
    if ($secPyRaw -notmatch 'STRICT_CSP_HEADER') {
        $check3Ok = $false
        $check3Notes.Add("The Content-Security-Policy header is missing")
    }
    if ($secPyRaw -match "STRICT_CSP_HEADER\s*=\s*\(([^)]*)\)" -and $Matches[1] -match "'unsafe-inline'") {
        $check3Ok = $false
        $check3Notes.Add("STRICT_CSP_HEADER contains 'unsafe-inline'")
    }
    if ($serverRaw -match '0\.0\.0\.0' -or $secPyRaw -match '0\.0\.0\.0') {
        $check3Ok = $false
        $check3Notes.Add("The server names the address 0.0.0.0")
    }
}

$check3Msg = if ($check3Ok) { "No external address in web/dist and local_llm_core; CSP without 'unsafe-inline'" } else { $check3Notes -join ' | ' }
Report-Check 3 "No external addresses in the web page and the gateway, strict CSP" $check3Ok $check3Msg

# ------------------------------------------------------------------------------
# Check 4: .gitignore rules, logs and saved chats
# ------------------------------------------------------------------------------
$gitignorePath = Join-Path $ProjectRoot ".gitignore"
$requiredIgnore = @('.env', '*.gguf', 'engines/', 'models/heavy-moe/', '.coli_usage', '.coli_kv', 'workspaces/vault/', 'workspaces/runs/')
$check4Ok = $true
$check4Notes = New-Object System.Collections.Generic.List[string]

if (-not (Test-Path $gitignorePath)) {
    $check4Ok = $false
    $check4Notes.Add(".gitignore is missing")
} else {
    $giLines = @(Get-Content $gitignorePath | ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith('#') })
    $missingRules = @()
    foreach ($rule in $requiredIgnore) {
        $normRule = $rule.TrimEnd('/')
        $matched = $giLines | Where-Object { $_ -eq $rule -or $_.TrimEnd('/') -eq $normRule -or $_ -eq "*$rule" }
        if (-not $matched) {
            $missingRules += $rule
        }
    }
    if ($missingRules.Count -gt 0) {
        $check4Ok = $false
        $check4Notes.Add("Rules missing in .gitignore: $($missingRules -join ', ')")
    }
}

# Logs and saved chats, outside the folders that Git ignores on purpose.
$forbiddenFiles = New-Object System.Collections.Generic.List[string]
Get-ChildItem -Path $ProjectRoot -Recurse -File -Force -ErrorAction SilentlyContinue | Where-Object {
    $rel = $_.FullName.Substring($ProjectRoot.Length).TrimStart('\')
    (-not ($rel -like '.git\*')) -and
    (-not ($rel -like 'engines\*')) -and
    (-not ($rel -like 'launcher\.app-profile\*')) -and
    (-not ($rel -like 'workspaces\vault\*'))
} | ForEach-Object {
    $rel = $_.FullName.Substring($ProjectRoot.Length).TrimStart('\')
    if ($_.Extension -eq '.log' -or
        $rel -like 'logs\*' -or
        $_.Name -match '^(chat[-_]?history|conversations?)\.(json|md|txt|db|sqlite)$') {
        $forbiddenFiles.Add($rel)
    }
}

if ($forbiddenFiles.Count -gt 0) {
    $check4Ok = $false
    $check4Notes.Add("Logs or saved chats found: $($forbiddenFiles -join ', ')")
}

$check4Msg = if ($check4Ok) { "All $($requiredIgnore.Count) .gitignore rules are present; no logs or saved chats" } else { $check4Notes -join ' | ' }
Report-Check 4 ".gitignore rules, no logs or saved chats" $check4Ok $check4Msg

# ------------------------------------------------------------------------------
# Check 5: privacy settings in .env
# ------------------------------------------------------------------------------
$envPath = Join-Path $ProjectRoot ".env"
$check5Ok = $true
$check5Notes = New-Object System.Collections.Generic.List[string]
$envMap = @{}

if (-not (Test-Path $envPath)) {
    $check5Ok = $false
    $check5Notes.Add(".env is missing")
} else {
    Get-Content $envPath | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith('#') -and $line.Contains('=')) {
            $k, $v = $line -split '=', 2
            $envMap[$k.Trim()] = $v.Trim()
        }
    }
    $expectedEnv = [ordered]@{
        'DO_NOT_TRACK'            = '1'
        'OLLAMA_NOHISTORY'        = '1'
        'OLLAMA_NO_CLOUD'         = '1'
        'OFFLINE_MODE'            = 'true'
        'HF_HUB_DISABLE_TELEMETRY'= '1'
        'SCARF_NO_ANALYTICS'      = 'true'
        'ANONYMIZED_TELEMETRY'    = 'false'
        'KVSAVE'                  = '0'
    }
    foreach ($k in $expectedEnv.Keys) {
        if (-not $envMap.ContainsKey($k) -or $envMap[$k] -ne $expectedEnv[$k]) {
            $check5Ok = $false
            $actual = if ($envMap.ContainsKey($k)) { $envMap[$k] } else { '<missing>' }
            $check5Notes.Add("$k=$actual (expected $($expectedEnv[$k]))")
        }
    }
}

$check5Msg = if ($check5Ok) { "All the privacy settings have the expected value" } else { $check5Notes -join ' | ' }
Report-Check 5 "Privacy settings in .env" $check5Ok $check5Msg

# ------------------------------------------------------------------------------
# Check 6: what is left on disk
# ------------------------------------------------------------------------------
$check6Ok = $true
$check6Parts = New-Object System.Collections.Generic.List[string]
$adminNotice = $null

# (a) KVSAVE=0 in .env
if ($envMap.ContainsKey('KVSAVE') -and $envMap['KVSAVE'] -eq '0') {
    $check6Parts.Add("KVSAVE=0")
} else {
    $check6Ok = $false
    $actualKv = if ($envMap.ContainsKey('KVSAVE')) { $envMap['KVSAVE'] } else { '<missing>' }
    $check6Parts.Add("KVSAVE=$actualKv [FAIL: expected 0]")
}

# (b) Cache-Control no-store in local_llm_core/security.py
$hasNoStore = ($secPyRaw -match '(?i)cache-control') -and ($secPyRaw -match '(?i)\bno-store\b')
if ($hasNoStore) {
    $check6Parts.Add("Cache-Control:no-store=OK")
} else {
    $check6Ok = $false
    $check6Parts.Add("Cache-Control:no-store=MISSING [FAIL]")
}

# (c) %USERPROFILE%\.wslconfig contains swap=0 under [wsl2]
$wslConfigPath = Join-Path $env:USERPROFILE ".wslconfig"
$wslSwapZero = $false
$wslMemoryVal = $null
if (Test-Path $wslConfigPath) {
    $inWsl2 = $false
    foreach ($rawLine in (Get-Content -Path $wslConfigPath -Encoding UTF8 -ErrorAction SilentlyContinue)) {
        $ln = $rawLine.Trim()
        if (-not $ln -or $ln.StartsWith('#') -or $ln.StartsWith(';')) { continue }
        if ($ln -match '^\[([^\]]+)\]$') {
            $inWsl2 = ($Matches[1].Trim().ToLowerInvariant() -eq 'wsl2')
            continue
        }
        if ($inWsl2 -and $ln -match '^(?i)swap\s*=\s*0$') { $wslSwapZero = $true }
        if ($inWsl2 -and $ln -match '^(?i)memory\s*=\s*(.+)$') { $wslMemoryVal = $Matches[1].Trim() }
    }
}
if ($wslSwapZero) {
    $memNote = if ($wslMemoryVal) { ", memory=$wslMemoryVal" } else { "" }
    $check6Parts.Add(".wslconfig(swap=0$memNote)=OK")
} else {
    $check6Ok = $false
    $check6Parts.Add(".wslconfig(swap=0)=MISSING [FAIL: run scripts\setup-privacy-host.ps1]")
}

# (d) Documents saved on purpose in workspaces/vault/: only counted
$vaultDir = Join-Path $ProjectRoot "workspaces\vault"
$vaultFiles = @()
if (Test-Path $vaultDir) {
    $vaultFiles = @(Get-ChildItem -Path $vaultDir -Recurse -File -Force -ErrorAction SilentlyContinue | Where-Object { $_.Name -ne '.gitkeep' })
}
if ($vaultFiles.Count -eq 0) {
    $check6Parts.Add("vault=0 files")
} else {
    $check6Parts.Add("vault=$($vaultFiles.Count) saved files")
}

# (e) No browser profile of the app window (temporary folder or launcher/.app-profile) while the window is closed
$appBrowserRunning = @(Get-CimInstance Win32_Process -Filter "Name = 'msedge.exe' OR Name = 'chrome.exe'" -ErrorAction SilentlyContinue |
    Where-Object {
        $_.CommandLine -match "(KryptosCore|LocalLLM)-AppProfile" -or
        $_.CommandLine -like "*launcher*.app-profile*"
    }).Count -gt 0
$legacyAppProfileDir = Join-Path $ProjectRoot "launcher\.app-profile"
$tempAppProfileDirs = @(Get-ChildItem -Path ([System.IO.Path]::GetTempPath()) -Directory -Filter "*-AppProfile-*" -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^(KryptosCore|LocalLLM)-AppProfile-' })
if ($appBrowserRunning) {
    $check6Parts.Add("app-profile=window open")
} else {
    $residualFiles = @()
    if (Test-Path $legacyAppProfileDir) {
        $residualFiles += @(Get-ChildItem -Path $legacyAppProfileDir -Recurse -File -Force -ErrorAction SilentlyContinue)
    }
    foreach ($tpDir in $tempAppProfileDirs) {
        $residualFiles += @(Get-ChildItem -Path $tpDir.FullName -Recurse -File -Force -ErrorAction SilentlyContinue)
    }
    $residualDirsCount = $(if (Test-Path $legacyAppProfileDir) { 1 } else { 0 }) + $tempAppProfileDirs.Count
    if ($residualFiles.Count -eq 0 -and $residualDirsCount -eq 0) {
        $check6Parts.Add("app-profile=none")
    } else {
        $check6Ok = $false
        $check6Parts.Add("app-profile=$residualDirsCount folders with $($residualFiles.Count) files left behind [FAIL: run scripts\stop-llm.ps1]")
    }
}

# (f) Windows Pagefile Encryption status (fsutil behavior query encryptpagingfile)
$pfVal = -1
try {
    $pfRaw = & fsutil behavior query encryptpagingfile 2>&1 | Out-String
    if ($pfRaw -match '(?i)EncryptPagingFile\s*=\s*(\d+)') {
        $pfVal = [int]$Matches[1]
    }
} catch {
    $pfVal = -1
}

if ($pfVal -eq 1) {
    $check6Parts.Add("EncryptPagingFile=1 (OK)")
} elseif ($pfVal -eq 0) {
    if ($Strict) {
        $check6Ok = $false
        $check6Parts.Add("EncryptPagingFile=0 [FAIL -Strict: run fsutil behavior set encryptpagingfile 1 as administrator, then restart]")
    } else {
        $check6Parts.Add("EncryptPagingFile=0 [WARN: run fsutil behavior set encryptpagingfile 1 as administrator, then restart]")
        $adminNotice = "The Windows page file is not encrypted: scripts\setup-privacy-host.ps1 shows the command to run as administrator."
    }
} else {
    if ($Strict) {
        $check6Ok = $false
        $check6Parts.Add("EncryptPagingFile=unknown [FAIL -Strict]")
    } else {
        $check6Parts.Add("EncryptPagingFile=unknown [WARN]")
    }
}

Report-Check 6 "Nothing left on disk by accident" $check6Ok ($check6Parts -join ' | ')
if ($adminNotice) {
    Write-Host ("       {0}" -f $adminNotice) -ForegroundColor Yellow
}

# ------------------------------------------------------------------------------
# Check 7: what the gateway refuses, and who can read its key
# ------------------------------------------------------------------------------
$check7Ok = $true
$check7Notes = New-Object System.Collections.Generic.List[string]
$schemasPath = Join-Path $ProjectRoot "workspaces\local_llm_core\path_policy.py"
$schemasRaw = if (Test-Path $schemasPath) { Get-Content -Path $schemasPath -Raw -Encoding UTF8 } else { "" }

if (-not ($secPyRaw -match 'is_allowed_host' -and $secPyRaw -match 'is_allowed_origin_and_fetch_site' -and $secPyRaw -match '415' -and $secPyRaw -notmatch '/api/auth/session-token' -and $secPyRaw -match 'is_authorized_token')) {
    $check7Ok = $false
    $check7Notes.Add("Host, CSRF, 415 or key checks are missing in security.py")
}
if (-not ($schemasRaw -match 'validate_target_path' -and $schemasRaw -match 'KRYPTOS_ALLOWED_ROOTS')) {
    $check7Ok = $false
    $check7Notes.Add("Policy validate_target_path / KRYPTOS_ALLOWED_ROOTS missing in path_policy.py")
}

$gwTokenFile = if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "KryptosCore\gateway.token" } else { $null }
if ($gwTokenFile -and (Test-Path $gwTokenFile)) {
    $aclOut = (& icacls $gwTokenFile 2>&1 | Out-String)
    if ($aclOut -match '(?i)(Everyone|BUILTIN\\Users|Authenticated Users)') {
        $check7Ok = $false
        $check7Notes.Add("Other users can read gateway.token")
    } else {
        $check7Notes.Add("gateway.token ACL=OK")
    }
} else {
    $check7Notes.Add("gateway.token not present (the gateway has not run yet)")
}

$gwListening = @($listenSockets | Where-Object { $_.LocalPort -eq 8787 }).Count -gt 0
if ($gwListening) {
    try {
        $noTokStatus = 0
        try {
            Invoke-WebRequest -Uri "http://127.0.0.1:8787/api/system/telemetry" -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop | Out-Null
            $noTokStatus = 200
        } catch {
            if ($_.Exception.Response) { $noTokStatus = [int]$_.Exception.Response.StatusCode }
        }
        if ($noTokStatus -ne 401) {
            $check7Ok = $false
            $check7Notes.Add("request without key=$noTokStatus (expected 401)")
        } else {
            $check7Notes.Add("request without key=401")
        }

        $badHostStatus = 0
        try {
            $req = [System.Net.HttpWebRequest]::Create("http://127.0.0.1:8787/api/system/telemetry")
            $req.Host = "other-host.example"
            $req.Timeout = 2000
            $resp = $req.GetResponse()
            $badHostStatus = [int]$resp.StatusCode
            $resp.Close()
        } catch [System.Net.WebException] {
            if ($_.Exception.Response) { $badHostStatus = [int]$_.Exception.Response.StatusCode }
        }
        if ($badHostStatus -ne 403) {
            $check7Ok = $false
            $check7Notes.Add("request with another host=$badHostStatus (expected 403)")
        } else {
            $check7Notes.Add("request with another host=403")
        }
    } catch {
        $check7Notes.Add("live requests not completed: $($_.Exception.Message)")
    }
} else {
    $check7Notes.Add("the gateway is not running: only its files were checked")
}

Report-Check 7 "The gateway refuses unknown hosts, other websites and requests without its key" $check7Ok ($check7Notes -join ' | ')

Write-Host ""
if ($allPassed) {
    Write-Host "RESULT: all $TotalChecks checks passed." -ForegroundColor Green
    exit 0
} else {
    Write-Host "RESULT: one or more checks failed." -ForegroundColor Red
    exit 1
}
