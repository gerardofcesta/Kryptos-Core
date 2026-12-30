<#
.SYNOPSIS
    Measures the speed of a local model on Ollama or Colibri v2.1.0.
.DESCRIPTION
    Sends one question, or three with -FullSuite, and measures the time to the first word (TTFT), the speed of
    reading and writing in tokens per second, and the highest use of graphics memory (nvidia-smi) and memory.
    At the end it prints the averages as a row of a Markdown table.
.PARAMETER Mode
    Engine to measure: 'fast' (Ollama, port 11434) or 'heavy' (Colibri, port 11435). Default: 'fast'.
.PARAMETER Model
    Model name. Default: 'local-general' for Ollama; for Colibri the active model, otherwise 'heavy-moe'.
.PARAMETER NumCtx
    Context length for Ollama. With Colibri it is only printed: the engine sets it when it starts. Default: 16384.
.PARAMETER FullSuite
    Sends three questions: a technical explanation, a logic problem and a security analysis.
.PARAMETER EnableThinking
    Lets the model reason before it answers. Off by default, so that models are compared on the same terms.
#>

[CmdletBinding()]
param(
    [ValidateSet('fast', 'heavy')]
    [string]$Mode = 'fast',
    [string]$Model = '',
    [int]$NumCtx = 16384,
    [switch]$FullSuite,
    [switch]$EnableThinking
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$EnvFile = Join-Path $ProjectRoot ".env"

if (Test-Path $EnvFile) {
    Get-Content $EnvFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith('#') -and $line.Contains('=')) {
            $k, $v = $line -split '=', 2
            [Environment]::SetEnvironmentVariable($k.Trim(), $v.Trim(), 'Process')
        }
    }
}

$ollamaHost = if ($env:OLLAMA_HOST) { $env:OLLAMA_HOST } else { "127.0.0.1:11434" }
$ollamaUrl  = if ($ollamaHost -match '^https?://') { $ollamaHost } else { "http://$ollamaHost" }
$heavyHost  = if ($env:HEAVY_MOE_HOST) { $env:HEAVY_MOE_HOST } else { "127.0.0.1" }
$heavyPort  = if ($env:HEAVY_MOE_PORT) { $env:HEAVY_MOE_PORT } else { "11435" }
$heavyUrl   = "http://${heavyHost}:${heavyPort}"

if ([string]::IsNullOrWhiteSpace($Model)) {
    if ($Mode -eq 'fast') {
        $Model = 'local-general'
    } else {
        $Model = if ($env:HEAVY_MOE_MODEL_ID) { $env:HEAVY_MOE_MODEL_ID } else { 'heavy-moe' }
        $activeFile = Join-Path $ProjectRoot "models\heavy-moe\ACTIVE_MODEL.json"
        if (Test-Path $activeFile) {
            try {
                $am = Get-Content $activeFile -Raw | ConvertFrom-Json
                if ($am.modelId) { $Model = [string]$am.modelId }
            } catch {}
        }
        try {
            $mResp = Invoke-RestMethod -Uri "$heavyUrl/v1/models" -TimeoutSec 3
            if ($mResp.data -and $mResp.data.Count -gt 0 -and $mResp.data[0].id) {
                $Model = [string]$mResp.data[0].id
            }
        } catch {}
    }
}

# The engine must already be running.
$checkUrl = if ($Mode -eq 'fast') { "$ollamaUrl/api/version" } else { "$heavyUrl/health" }
try {
    $r = Invoke-WebRequest -Uri $checkUrl -TimeoutSec 3 -UseBasicParsing
    if ($r.StatusCode -lt 200 -or $r.StatusCode -ge 300) { throw "HTTP $($r.StatusCode)" }
} catch {
    Write-Host "[ERROR] The engine for -Mode $Mode does not answer on $checkUrl." -ForegroundColor Red
    Write-Host "Start it first with: .\scripts\start-llm.ps1 -Mode $Mode" -ForegroundColor Yellow
    exit 1
}

Add-Type -AssemblyName System.Net.Http
$script:HttpClient = [System.Net.Http.HttpClient]::new()
$script:HttpClient.Timeout = [TimeSpan]::FromMinutes(15)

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

function Get-CurrentMetricsSnapshot([string]$TargetMode) {
    $vramMiB = 0.0
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        try {
            $raw = (nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | Select-Object -First 1).Trim()
            [void][double]::TryParse($raw, [System.Globalization.NumberStyles]::Any, [System.Globalization.CultureInfo]::InvariantCulture, [ref]$vramMiB)
        } catch {}
    }

    $ramBytes = 0L
    if ($TargetMode -eq 'fast') {
        Get-Process -Name "ollama*" -ErrorAction SilentlyContinue | ForEach-Object { $ramBytes += $_.WorkingSet64 }
    } else {
        Get-ColibriProcess | ForEach-Object { $ramBytes += [int64]$_.WorkingSetSize }
    }

    return [PSCustomObject]@{
        VramMiB  = $vramMiB
        RamBytes = $ramBytes
    }
}

function Start-ResourceSampler([string]$TargetMode) {
    $base = Get-CurrentMetricsSnapshot -TargetMode $TargetMode
    $state = [hashtable]::Synchronized(@{
        Stop         = $false
        PeakVramMiB  = [double]$base.VramMiB
        PeakRamBytes = [int64]$base.RamBytes
    })

    # Looked up once: the engine is already running, and listing every process would disturb the measure.
    $colibriIds = @()
    if ($TargetMode -ne 'fast') { $colibriIds = @(Get-ColibriProcess | ForEach-Object { [int]$_.ProcessId }) }

    $ps = [PowerShell]::Create()
    $null = $ps.AddScript({
        param($SyncState, $ModeArg, $ColibriIds)
        $hasNvidia = [bool](Get-Command nvidia-smi -ErrorAction SilentlyContinue)
        while (-not $SyncState.Stop) {
            if ($hasNvidia) {
                try {
                    $raw = (nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | Select-Object -First 1).Trim()
                    $val = 0.0
                    if ([double]::TryParse($raw, [System.Globalization.NumberStyles]::Any, [System.Globalization.CultureInfo]::InvariantCulture, [ref]$val)) {
                        if ($val -gt $SyncState.PeakVramMiB) { $SyncState.PeakVramMiB = $val }
                    }
                } catch {}
            }
            $ram = 0L
            try {
                if ($ModeArg -eq 'fast') {
                    Get-Process -Name "ollama*" -ErrorAction SilentlyContinue | ForEach-Object { $ram += $_.WorkingSet64 }
                } elseif ($ColibriIds.Count -gt 0) {
                    Get-Process -Id $ColibriIds -ErrorAction SilentlyContinue | ForEach-Object { $ram += $_.WorkingSet64 }
                }
                if ($ram -gt $SyncState.PeakRamBytes) { $SyncState.PeakRamBytes = $ram }
            } catch {}
            Start-Sleep -Milliseconds 400
        }
    }).AddArgument($state).AddArgument($TargetMode).AddArgument($colibriIds)

    $handle = $ps.BeginInvoke()
    return [PSCustomObject]@{
        PowerShell = $ps
        Handle     = $handle
        State      = $state
    }
}

function Stop-ResourceSampler($Sampler, [string]$TargetMode) {
    $Sampler.State.Stop = $true
    try { $Sampler.PowerShell.EndInvoke($Sampler.Handle) } catch {}
    try { $Sampler.PowerShell.Dispose() } catch {}

    $final = Get-CurrentMetricsSnapshot -TargetMode $TargetMode
    if ($final.VramMiB -gt $Sampler.State.PeakVramMiB) { $Sampler.State.PeakVramMiB = $final.VramMiB }
    if ($final.RamBytes -gt $Sampler.State.PeakRamBytes) { $Sampler.State.PeakRamBytes = $final.RamBytes }

    return [PSCustomObject]@{
        PeakVramGiB = [math]::Round($Sampler.State.PeakVramMiB / 1024.0, 2)
        PeakVramMiB = [math]::Round($Sampler.State.PeakVramMiB, 0)
        PeakRamGiB  = [math]::Round($Sampler.State.PeakRamBytes / 1GB, 2)
    }
}

function Invoke-FastPrompt([string]$PromptName, [string]$PromptText) {
    $payload = @{
        model    = $Model
        messages = @(@{ role = "user"; content = $PromptText })
        stream   = $true
        think    = [bool]$EnableThinking
        options  = @{
            num_ctx     = $NumCtx
            temperature = 0.2
        }
    } | ConvertTo-Json -Depth 6 -Compress

    $content = [System.Net.Http.StringContent]::new($payload, [System.Text.Encoding]::UTF8, "application/json")
    $request = [System.Net.Http.HttpRequestMessage]::new([System.Net.Http.HttpMethod]::Post, "$ollamaUrl/api/chat")
    $request.Content = $content

    $sampler = Start-ResourceSampler -TargetMode 'fast'
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $response = $null; $stream = $null; $reader = $null

    $ttftSec = $null
    $promptTokens = 0
    $evalTokens = 0
    $promptNs = 0.0
    $evalNs = 0.0
    $sb = [System.Text.StringBuilder]::new()

    try {
        $response = $script:HttpClient.SendAsync($request, [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead).GetAwaiter().GetResult()
        if (-not $response.IsSuccessStatusCode) {
            $err = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
            throw "Ollama HTTP $([int]$response.StatusCode): $err"
        }
        $stream = $response.Content.ReadAsStreamAsync().GetAwaiter().GetResult()
        $reader = [System.IO.StreamReader]::new($stream, [System.Text.Encoding]::UTF8)

        while (-not $reader.EndOfStream) {
            $line = $reader.ReadLine()
            if ([string]::IsNullOrWhiteSpace($line)) { continue }
            $obj = $line | ConvertFrom-Json
            if ($obj.message) {
                $c = $obj.message.content
                $t = $obj.message.thinking
                if (($null -eq $ttftSec) -and ((-not [string]::IsNullOrEmpty($c)) -or (-not [string]::IsNullOrEmpty($t)))) {
                    $ttftSec = $sw.Elapsed.TotalSeconds
                }
                if (-not [string]::IsNullOrEmpty($c)) { $null = $sb.Append($c) }
            }
            if ($obj.done -eq $true) {
                if ($null -ne $obj.prompt_eval_count) { $promptTokens = [int]$obj.prompt_eval_count }
                if ($null -ne $obj.eval_count) { $evalTokens = [int]$obj.eval_count }
                if ($null -ne $obj.prompt_eval_duration) { $promptNs = [double]$obj.prompt_eval_duration }
                if ($null -ne $obj.eval_duration) { $evalNs = [double]$obj.eval_duration }
            }
        }
        $sw.Stop()
    } finally {
        if ($reader) { $reader.Dispose() }
        if ($stream) { $stream.Dispose() }
        if ($response) { $response.Dispose() }
        if ($request) { $request.Dispose() }
        if ($content) { $content.Dispose() }
        $peak = Stop-ResourceSampler -Sampler $sampler -TargetMode 'fast'
    }

    $totalSec = $sw.Elapsed.TotalSeconds
    $ttftVal = if ($null -ne $ttftSec) { $ttftSec } else { $totalSec }
    $prefillTps = if ($promptNs -gt 0) { [math]::Round($promptTokens / ($promptNs / 1e9), 1) } else { 0.0 }
    $decodeTps  = if ($evalNs -gt 0) { [math]::Round($evalTokens / ($evalNs / 1e9), 1) } else { 0.0 }

    return [PSCustomObject]@{
        PromptName  = $PromptName
        TTFT        = [math]::Round($ttftVal, 2)
        TotalSec    = [math]::Round($totalSec, 2)
        PrefillTps  = $prefillTps
        DecodeTps   = $decodeTps
        PromptTok   = $promptTokens
        OutputTok   = $evalTokens
        PeakVramGiB = $peak.PeakVramGiB
        PeakRamGiB  = $peak.PeakRamGiB
        Preview     = $sb.ToString()
    }
}

function Invoke-HeavyPrompt([string]$PromptName, [string]$PromptText) {
    $payloadObj = [ordered]@{
        model           = $Model
        messages        = @(@{ role = "user"; content = $PromptText })
        stream          = $true
        stream_options  = @{ include_usage = $true }
        temperature     = 0.2
        max_tokens      = 640
        enable_thinking = [bool]$EnableThinking
    }
    if ($EnableThinking) {
        $payloadObj["reasoning_effort"] = "low"
    } else {
        $payloadObj["reasoning_effort"] = "none"
    }
    $payload = $payloadObj | ConvertTo-Json -Depth 6 -Compress

    $content = [System.Net.Http.StringContent]::new($payload, [System.Text.Encoding]::UTF8, "application/json")
    $request = [System.Net.Http.HttpRequestMessage]::new([System.Net.Http.HttpMethod]::Post, "$heavyUrl/v1/chat/completions")
    $request.Content = $content

    $sampler = Start-ResourceSampler -TargetMode 'heavy'
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $response = $null; $stream = $null; $reader = $null

    $ttftSec = $null
    $promptTokens = 0
    $completionTokens = 0
    $deltaChunks = 0
    $finishReason = ""
    $sbContent = [System.Text.StringBuilder]::new()
    $sbReason  = [System.Text.StringBuilder]::new()

    try {
        $response = $script:HttpClient.SendAsync($request, [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead).GetAwaiter().GetResult()
        if (-not $response.IsSuccessStatusCode) {
            $err = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
            throw "Colibri HTTP $([int]$response.StatusCode): $err"
        }
        $stream = $response.Content.ReadAsStreamAsync().GetAwaiter().GetResult()
        $reader = [System.IO.StreamReader]::new($stream, [System.Text.Encoding]::UTF8)

        while (-not $reader.EndOfStream) {
            $line = $reader.ReadLine()
            if ($null -eq $line -or -not $line.StartsWith("data:")) { continue }
            $dataPart = $line.Substring(5).Trim()
            if (-not $dataPart) { continue }
            if ($dataPart -eq "[DONE]") { break }

            $chunk = $null
            try { $chunk = $dataPart | ConvertFrom-Json } catch { continue }

            if ($chunk.usage) {
                if ($null -ne $chunk.usage.prompt_tokens) { $promptTokens = [int]$chunk.usage.prompt_tokens }
                if ($null -ne $chunk.usage.completion_tokens) { $completionTokens = [int]$chunk.usage.completion_tokens }
            }
            if ($chunk.choices -and $chunk.choices.Count -gt 0) {
                if ($chunk.choices[0].finish_reason) {
                    $finishReason = [string]$chunk.choices[0].finish_reason
                }
                $delta = $chunk.choices[0].delta
                if ($delta) {
                    $r = $delta.reasoning_content
                    $c = $delta.content
                    if (($null -eq $ttftSec) -and ((-not [string]::IsNullOrEmpty($r)) -or (-not [string]::IsNullOrEmpty($c)))) {
                        $ttftSec = $sw.Elapsed.TotalSeconds
                    }
                    if (-not [string]::IsNullOrEmpty($r)) { $null = $sbReason.Append($r); $deltaChunks++ }
                    if (-not [string]::IsNullOrEmpty($c)) { $null = $sbContent.Append($c); $deltaChunks++ }
                }
            }
        }
        $sw.Stop()
    } finally {
        if ($reader) { $reader.Dispose() }
        if ($stream) { $stream.Dispose() }
        if ($response) { $response.Dispose() }
        if ($request) { $request.Dispose() }
        if ($content) { $content.Dispose() }
        $peak = Stop-ResourceSampler -Sampler $sampler -TargetMode 'heavy'
    }

    if ($completionTokens -le 0 -and $deltaChunks -gt 0) {
        $completionTokens = $deltaChunks
    }
    if ($finishReason -and $finishReason -notin @("stop", "length")) {
        Write-Warning "Unexpected finish reason for '$PromptName': $finishReason"
    }

    $totalSec = $sw.Elapsed.TotalSeconds
    $ttftVal = if ($null -ne $ttftSec) { $ttftSec } else { $totalSec }
    $prefillTps = if ($promptTokens -gt 0 -and $ttftVal -gt 0) { [math]::Round($promptTokens / $ttftVal, 1) } else { 0.0 }
    $decodeSec  = [math]::Max(0.001, $totalSec - $ttftVal)
    $decodeTps  = if ($completionTokens -gt 1) {
        [math]::Round(($completionTokens - 1) / $decodeSec, 1)
    } elseif ($completionTokens -gt 0) {
        [math]::Round($completionTokens / $decodeSec, 1)
    } else { 0.0 }

    $previewText = if ($sbContent.Length -gt 0) { $sbContent.ToString() } else { "[Think] " + $sbReason.ToString() }

    return [PSCustomObject]@{
        PromptName  = $PromptName
        TTFT        = [math]::Round($ttftVal, 2)
        TotalSec    = [math]::Round($totalSec, 2)
        PrefillTps  = $prefillTps
        DecodeTps   = $decodeTps
        PromptTok   = $promptTokens
        OutputTok   = $completionTokens
        PeakVramGiB = $peak.PeakVramGiB
        PeakRamGiB  = $peak.PeakRamGiB
        Preview     = $previewText
    }
}

$prompts = @(
    @{
        Name = "1. Technical explanation"
        Text = "Explain in a technical and structured way (about 180 words) how Flash Attention works in language models and why Mixture of Experts (MoE) models lower the computing cost per token."
    }
)

if ($FullSuite) {
    $prompts += @(
        @{
            Name = "2. Logic problem with constraints"
            Text = "Solve this logic problem step by step and check every constraint. Four local servers (Alpha, Beta, Gamma, Delta) each host a different service (Ollama, Colibri, Proxy, Monitor) on different ports (11434, 11435, 8787, 9090). Constraints: 1) Alpha does not host Proxy and does not use port 11435. 2) The service on port 8787 is hosted by Gamma. 3) Colibri runs on an odd port greater than 11434 and is hosted by Delta. 4) Ollama uses an even port other than 9090 and is not on Beta. 5) Proxy uses port 8787. Match each server with its service and port, and check every constraint."
        },
        @{
            Name = "3. Security analysis"
            Text = "As a security engineer who defends a system, analyse the main risks of data theft and prompt injection in a local OpenAI-compatible HTTP server opened by mistake on 0.0.0.0 instead of 127.0.0.1. List 5 concrete technical countermeasures (CSP, loopback binding, Host header validation, log redaction, network isolation)."
        }
    )
}

Write-Host "`nMeasuring '$Model' [-Mode $Mode] (Ctx=$NumCtx, FullSuite=$($FullSuite.IsPresent))..." -ForegroundColor Cyan
$results = New-Object System.Collections.Generic.List[object]

try {
    foreach ($p in $prompts) {
        Write-Host "`n--- $($p.Name) ---" -ForegroundColor Yellow
        $res = if ($Mode -eq 'fast') {
            Invoke-FastPrompt -PromptName $p.Name -PromptText $p.Text
        } else {
            Invoke-HeavyPrompt -PromptName $p.Name -PromptText $p.Text
        }
        $results.Add($res)

        Write-Host ("  TTFT          : {0} s (Total: {1} s)" -f $res.TTFT, $res.TotalSec)
        Write-Host ("  Prefill Speed : {0} tok/s ({1} prompt tokens)" -f $res.PrefillTps, $res.PromptTok)
        Write-Host ("  Decode Speed  : {0} tok/s ({1} output tokens)" -f $res.DecodeTps, $res.OutputTok)
        Write-Host ("  Peak VRAM     : {0} GiB" -f $res.PeakVramGiB)
        Write-Host ("  Peak RAM      : {0} GiB" -f $res.PeakRamGiB)
        $snipLen = [math]::Min(360, $res.Preview.Length)
        Write-Host ("  Answer begins : {0}" -f ($res.Preview.Substring(0, $snipLen) -replace '\r?\n', ' ')) -ForegroundColor DarkGray
    }
} finally {
    $script:HttpClient.Dispose()
}

$avgPrefill = [math]::Round(($results | Measure-Object -Property PrefillTps -Average).Average, 1)
$avgDecode  = [math]::Round(($results | Measure-Object -Property DecodeTps -Average).Average, 1)
$avgTtft    = [math]::Round(($results | Measure-Object -Property TTFT -Average).Average, 2)
$maxVram    = [math]::Round(($results | Measure-Object -Property PeakVramGiB -Maximum).Maximum, 2)
$maxRam     = [math]::Round(($results | Measure-Object -Property PeakRamGiB -Maximum).Maximum, 2)
$today      = Get-Date -Format "yyyy-MM-dd"
$runtimeStr = if ($Mode -eq 'fast') { "Ollama" } else { "Colibri v2.1.0" }
$tierStr    = if ($Mode -eq 'fast') { "fast" } else { "heavy" }

if ($FullSuite) {
    Write-Host "`n=== Summary of the three questions ===" -ForegroundColor Green
    Write-Host "Model          : $Model ($tierStr)"
    Write-Host "Average TTFT   : $avgTtft s"
    Write-Host "Average prefill: $avgPrefill tok/s"
    Write-Host "Average decode : $avgDecode tok/s"
    Write-Host "Peak VRAM      : $maxVram GiB"
    Write-Host "Peak RAM       : $maxRam GiB"
}

Write-Host "`n=== Markdown table row ===" -ForegroundColor Cyan
Write-Host "| Date | Model | Engine | Context | Prefill tok/s | Decode tok/s | Peak VRAM GiB | Peak RAM GiB | Mode | Notes |"
Write-Host "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"
Write-Host "| $today | ``$Model`` | $runtimeStr | $NumCtx | $avgPrefill | **$avgDecode** | $maxVram | $maxRam | $tierStr | average TTFT ${avgTtft}s, $($results.Count) questions |"
Write-Host ""
