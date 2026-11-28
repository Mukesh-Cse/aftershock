$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime] | Out-Null
[Windows.Storage.Streams.DataWriter, Windows.Storage.Streams, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType = WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null

$genericAsTask = [System.WindowsRuntimeSystemExtensions].GetMethods() |
    Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 } |
    Select-Object -First 1

function Get-WinRtResult($Operation, [Type]$ResultType) {
    $task = $genericAsTask.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
    $task.GetAwaiter().GetResult()
}

$stream = [Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
try {
    $writer = [Windows.Storage.Streams.DataWriter]::new($stream)
    try {
        $writer.WriteBytes([System.IO.File]::ReadAllBytes($env:AFTERSHOCK_OCR_IMAGE))
        $null = Get-WinRtResult ($writer.StoreAsync()) ([UInt32])
        $null = $writer.DetachStream()
        $stream.Seek(0)
    } finally {
        $writer.Dispose()
    }
    $decoder = Get-WinRtResult ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Get-WinRtResult ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    try {
        $engine = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]::TryCreateFromUserProfileLanguages()
        if (!$engine) { throw 'No OCR language is available.' }
        $result = Get-WinRtResult ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $result.Text
    } finally {
        $bitmap.Dispose()
    }
} finally {
    $stream.Dispose()
}
