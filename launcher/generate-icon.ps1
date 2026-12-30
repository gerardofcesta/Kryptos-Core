<#
.SYNOPSIS
    Draws `launcher\local-llm.ico` in six sizes, from 256 to 16 pixels, with System.Drawing of .NET.
#>

[CmdletBinding()]
param(
    [string]$OutPath = ""
)

# Not as a default value: Windows PowerShell 5.1 does not know $PSScriptRoot there.
if (-not $OutPath) { $OutPath = Join-Path $PSScriptRoot "local-llm.ico" }

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

function New-RoundedSquare([float]$X, [float]$Y, [float]$Side, [float]$Radius) {
    $path = New-Object System.Drawing.Drawing2D.GraphicsPath
    $d = $Radius * 2
    $path.AddArc($X, $Y, $d, $d, 180, 90)
    $path.AddArc($X + $Side - $d, $Y, $d, $d, 270, 90)
    $path.AddArc($X + $Side - $d, $Y + $Side - $d, $d, $d, 0, 90)
    $path.AddArc($X, $Y + $Side - $d, $d, $d, 90, 90)
    $path.CloseFigure()
    return $path
}

function New-IconPngBytes([int]$Size) {
    $bmp = New-Object System.Drawing.Bitmap($Size, $Size, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    try {
        $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
        $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
        $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
        $g.Clear([System.Drawing.Color]::Transparent)

        # Same drawing as workspaces/offline-chat/web/src/components/Mark.tsx, on a grid of 64.
        $g.ScaleTransform([float]($Size / 64.0), [float]($Size / 64.0))
        $square = New-RoundedSquare -X 0 -Y 0 -Side 64 -Radius 16
        $g.FillPath((New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 15, 23, 42))), $square)

        $pen = New-Object System.Drawing.Pen([System.Drawing.Color]::White, 6)
        $pen.LineJoin = [System.Drawing.Drawing2D.LineJoin]::Miter
        [System.Drawing.PointF[]]$line = @(
            (New-Object System.Drawing.PointF(0, 22)), (New-Object System.Drawing.PointF(24, 22)),
            (New-Object System.Drawing.PointF(40, 42)), (New-Object System.Drawing.PointF(46, 42))
        )
        $g.DrawLines($pen, $line)

        $end = New-RoundedSquare -X 42 -Y 35 -Side 14 -Radius 3
        $g.FillPath((New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 242, 181, 68))), $end)

        $ms = New-Object System.IO.MemoryStream
        try {
            $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
            [byte[]]$pngBytes = $ms.ToArray()
            return ,$pngBytes
        } finally {
            $ms.Dispose()
        }
    } finally {
        $g.Dispose()
        $bmp.Dispose()
    }
}

$sizes = @(256, 64, 48, 32, 24, 16)
$images = @()
foreach ($s in $sizes) {
    [byte[]]$png = New-IconPngBytes -Size $s
    if ($png.Length -lt 64) {
        throw "PNG generation failed for size ${s}px (got $($png.Length) bytes)."
    }
    $images += [PSCustomObject]@{ Size = $s; Bytes = $png }
}

$outDir = Split-Path $OutPath -Parent
if ($outDir -and -not (Test-Path $outDir)) {
    New-Item -ItemType Directory -Path $outDir -Force | Out-Null
}

$fs = [System.IO.File]::Open($OutPath, [System.IO.FileMode]::Create)
$bw = New-Object System.IO.BinaryWriter($fs)
try {
    # ICO Header (6 bytes)
    $bw.Write([uint16]0)                # Reserved
    $bw.Write([uint16]1)                # Type = 1 (ICO)
    $bw.Write([uint16]$images.Count)    # Count

    $offset = 6 + (16 * $images.Count)
    foreach ($img in $images) {
        [byte[]]$data = $img.Bytes
        $dim = if ($img.Size -ge 256) { [byte]0 } else { [byte]$img.Size }
        $bw.Write($dim)                 # Width
        $bw.Write($dim)                 # Height
        $bw.Write([byte]0)              # Color count
        $bw.Write([byte]0)              # Reserved
        $bw.Write([uint16]1)            # Planes
        $bw.Write([uint16]32)           # BitCount
        $bw.Write([uint32]$data.Length)
        $bw.Write([uint32]$offset)
        $offset += $data.Length
    }
    foreach ($img in $images) {
        [byte[]]$data = $img.Bytes
        $bw.Write($data, 0, $data.Length)
    }
} finally {
    $bw.Dispose()
    $fs.Dispose()
}

# Validate ICO via .NET System.Drawing.Icon
$testIcon = New-Object System.Drawing.Icon($OutPath)
$testIcon.Dispose()

Write-Host "[OK] Icon saved: $OutPath ($((Get-Item $OutPath).Length) bytes; $($sizes -join ', ') px)" -ForegroundColor Green
