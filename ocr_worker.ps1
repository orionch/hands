# ocr_worker.ps1 — Windows PowerShell 5.1 only. pwsh 7 cannot load WinRT.
# Argument: parent PID. One PNG absolute path per stdin line. One UTF-8 JSON line on stdout.
# Exits when the parent dies or stdin ends. A runspace kills the process so this works even during a blocking ReadLine.
param([int]$ParentPid = 0)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$utf8 = New-Object System.Text.UTF8Encoding $false
[Console]::InputEncoding = $utf8
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8

function Write-Out([string]$Line) {
    [Console]::Out.WriteLine($Line)
    [Console]::Out.Flush()
}

function Write-Err([string]$Code) {
    $safe = [regex]::Replace([string]$Code, "[^A-Za-z0-9_.:-]", "")
    if ([string]::IsNullOrEmpty($safe)) { $safe = "ocr_fail" }
    if ($safe.Length -gt 80) { $safe = $safe.Substring(0, 80) }
    Write-Out ('{"ok":false,"error":"' + $safe + '"}')
}

function Escape-Json([string]$Text, [int]$MaxLen) {
    if ([string]::IsNullOrEmpty($Text)) { return "" }
    if ($Text.Length -gt $MaxLen) { $Text = $Text.Substring(0, $MaxLen) }
    $sb = New-Object System.Text.StringBuilder ($Text.Length + 8)
    foreach ($ch in $Text.ToCharArray()) {
        $c = [int]$ch
        if ($c -eq 34) { [void]$sb.Append('\"') }
        elseif ($c -eq 92) { [void]$sb.Append('\\') }
        elseif ($c -lt 32) { [void]$sb.Append(' ') }
        else { [void]$sb.Append($ch) }
    }
    return $sb.ToString()
}

function Convert-Rect($Rect, [double]$Back) {
    $l = [int][Math]::Round([double]$Rect.X * $Back)
    $t = [int][Math]::Round([double]$Rect.Y * $Back)
    $w = [int][Math]::Round([double]$Rect.Width * $Back)
    $h = [int][Math]::Round([double]$Rect.Height * $Back)
    if ($l -lt 0) { $l = 0 }
    if ($t -lt 0) { $t = 0 }
    if ($w -lt 1) { $w = 1 }
    if ($h -lt 1) { $h = 1 }
    return @($l, $t, $w, $h)
}

function Get-UnionRect($Rects) {
    $minL = $null
    $minT = 0
    $maxR = 0
    $maxB = 0
    foreach ($r in $Rects) {
        $l = [int]$r.L
        $t = [int]$r.T
        $rgt = $l + [int]$r.W
        $bot = $t + [int]$r.H
        if ($null -eq $minL) {
            $minL = $l
            $minT = $t
            $maxR = $rgt
            $maxB = $bot
            continue
        }
        if ($l -lt $minL) { $minL = $l }
        if ($t -lt $minT) { $minT = $t }
        if ($rgt -gt $maxR) { $maxR = $rgt }
        if ($bot -gt $maxB) { $maxB = $bot }
    }
    $w = [int]($maxR - $minL)
    $h = [int]($maxB - $minT)
    if ($w -lt 1) { $w = 1 }
    if ($h -lt 1) { $h = 1 }
    return @([int]$minL, [int]$minT, $w, $h)
}

if ($ParentPid -le 0) {
    Write-Err "bad_parent"
    exit 1
}
try {
    $parent = [System.Diagnostics.Process]::GetProcessById($ParentPid)
    if ($parent.HasExited) { exit 0 }
} catch {
    exit 0
}

$script:parentWatch = [powershell]::Create()
$null = $script:parentWatch.AddScript({
    param($parentId, $selfId)
    while ($true) {
        Start-Sleep -Milliseconds 400
        $alive = $true
        try {
            $proc = [System.Diagnostics.Process]::GetProcessById([int]$parentId)
            if ($proc.HasExited) { $alive = $false }
        } catch {
            $alive = $false
        }
        if (-not $alive) {
            try { [Environment]::Exit(0) } catch { }
            Stop-Process -Id ([int]$selfId) -Force
            return
        }
    }
}).AddArgument($ParentPid).AddArgument($PID)
$script:parentWatchAsync = $script:parentWatch.BeginInvoke()

Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -AssemblyName System.Drawing
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrResult, Windows.Media.Ocr, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]

$script:asTaskGeneric = $null
foreach ($m in [System.WindowsRuntimeSystemExtensions].GetMethods()) {
    if ($m.Name -ne "AsTask" -or -not $m.IsGenericMethod) { continue }
    $ps = $m.GetParameters()
    if ($ps.Count -eq 1 -and $ps[0].ParameterType.Name -eq 'IAsyncOperation`1') {
        $script:asTaskGeneric = $m
        break
    }
}
if (-not $script:asTaskGeneric) {
    Write-Err "no_astask"
    exit 1
}

function Await-WinRT($Operation, [Type]$ResultType) {
    $method = $script:asTaskGeneric.MakeGenericMethod($ResultType)
    $task = $method.Invoke($null, @($Operation))
    if (-not $task.Wait(20000)) { throw "await_timeout" }
    if ($task.IsCanceled) { throw "await_cancel" }
    if ($task.IsFaulted) { throw "await_fault" }
    return $task.Result
}

$script:maxDim = 2600
try {
    $script:maxDim = [int][Windows.Media.Ocr.OcrEngine]::MaxImageDimension
} catch { }
if ($script:maxDim -lt 40) { $script:maxDim = 2600 }

$script:engine = $null
# Prefer an explicit language from HANDS_OCR_LANG (e.g. "en-US", "ko"), else the user's profile languages.
if ($env:HANDS_OCR_LANG) {
    try {
        $lang = New-Object Windows.Globalization.Language $env:HANDS_OCR_LANG
        $script:engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
    } catch {
        $script:engine = $null
    }
}
if (-not $script:engine) {
    try {
        $script:engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    } catch {
        $script:engine = $null
    }
}
if (-not $script:engine) {
    Write-Err "no_engine"
    exit 1
}

# If the long side exceeds MaxImageDimension, downscale, and map coordinates back to original PNG pixels via Back.
function Prepare-Image([string]$Src) {
    $img = [System.Drawing.Image]::FromFile($Src)
    $bmp = $null
    $g = $null
    $tmp = $null
    try {
        $pw = [int]$img.Width
        $ph = [int]$img.Height
        if ($pw -lt 1 -or $ph -lt 1) { throw "bad_image" }
        $long = [Math]::Max($pw, $ph)
        if ($long -le $script:maxDim) {
            return @{ Path = $Src; Back = [double]1.0; Temp = $null }
        }
        $mul = [double]$script:maxDim / [double]$long
        $tw = [Math]::Max(1, [int][Math]::Floor($pw * $mul))
        $th = [Math]::Max(1, [int][Math]::Floor($ph * $mul))
        $bmp = New-Object System.Drawing.Bitmap $tw, $th
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
        $g.DrawImage($img, 0, 0, $tw, $th)
        $tmp = Join-Path $env:TEMP ("handsocr_" + [guid]::NewGuid().ToString("N") + ".png")
        $bmp.Save($tmp, [System.Drawing.Imaging.ImageFormat]::Png)
        return @{ Path = $tmp; Back = ([double]$pw / [double]$tw); Temp = $tmp }
    } catch {
        if ($tmp -and (Test-Path -LiteralPath $tmp)) {
            Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
        }
        throw
    } finally {
        if ($g) { $g.Dispose() }
        if ($bmp) { $bmp.Dispose() }
        $img.Dispose()
    }
}

function Invoke-OcrFile([string]$Path) {
    $prep = Prepare-Image $Path
    $stream = $null
    $bitmap = $null
    try {
        $file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($prep.Path)) ([Windows.Storage.StorageFile])
        $stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        try {
            $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync(
                    [Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8,
                    [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied
                )) ([Windows.Graphics.Imaging.SoftwareBitmap])
        } catch {
            $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        }
        $fmtName = [string]$bitmap.BitmapPixelFormat
        if ($fmtName -ne "Bgra8" -and $fmtName -ne "Gray8") {
            $converted = [Windows.Graphics.Imaging.SoftwareBitmap]::Convert(
                $bitmap, [Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8)
            $bitmap.Dispose()
            $bitmap = $converted
        }
        $result = Await-WinRT ($script:engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $back = [double]$prep.Back
        $lineJson = New-Object System.Collections.Generic.List[string]
        $lineCount = 0
        foreach ($line in $result.Lines) {
            if ($lineCount -ge 250) { break }
            $wordJson = New-Object System.Collections.Generic.List[string]
            $rects = New-Object System.Collections.Generic.List[object]
            $wordCount = 0
            $fallback = New-Object System.Text.StringBuilder
            foreach ($word in $line.Words) {
                if ($wordCount -ge 80) { break }
                $wt = Escape-Json ([string]$word.Text) 200
                if ([string]::IsNullOrEmpty($wt)) { continue }
                $wr = Convert-Rect $word.BoundingRect $back
                [void]$wordJson.Add(('{"text":"' + $wt + '","rect":[' + $wr[0] + ',' + $wr[1] + ',' + $wr[2] + ',' + $wr[3] + ']}'))
                [void]$rects.Add(@{ L = $wr[0]; T = $wr[1]; W = $wr[2]; H = $wr[3] })
                if ($fallback.Length -gt 0) { [void]$fallback.Append(' ') }
                [void]$fallback.Append([string]$word.Text)
                $wordCount++
            }
            if ($rects.Count -eq 0) { continue }
            $ur = Get-UnionRect $rects
            $rawText = [string]$line.Text
            if ([string]::IsNullOrWhiteSpace($rawText)) { $rawText = $fallback.ToString() }
            $lt = Escape-Json $rawText 400
            if ([string]::IsNullOrEmpty($lt)) { continue }
            $wj = [string]::Join(",", $wordJson.ToArray())
            [void]$lineJson.Add(('{"text":"' + $lt + '","rect":[' + $ur[0] + ',' + $ur[1] + ',' + $ur[2] + ',' + $ur[3] + '],"words":[' + $wj + ']}'))
            $lineCount++
        }
        Write-Out ('{"ok":true,"lines":[' + [string]::Join(",", $lineJson.ToArray()) + ']}')
    } finally {
        if ($bitmap) { try { $bitmap.Dispose() } catch { } }
        if ($stream) { try { $stream.Dispose() } catch { } }
        if ($prep.Temp) {
            try { Remove-Item -LiteralPath $prep.Temp -Force -ErrorAction SilentlyContinue } catch { }
        }
    }
}

while ($true) {
    try {
        if ($parent.HasExited) { break }
    } catch {
        break
    }
    $raw = [Console]::In.ReadLine()
    if ($null -eq $raw) { break }
    $path = $raw.Trim().Trim([char]34)
    if ($path.Length -eq 0) { continue }
    if ($path.Length -gt 1024 -or -not (Test-Path -LiteralPath $path -PathType Leaf)) {
        Write-Err "bad_path"
        continue
    }
    try {
        Invoke-OcrFile $path
    } catch {
        Write-Err "ocr_fail"
    }
}
exit 0
