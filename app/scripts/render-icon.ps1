Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

Add-Type -AssemblyName PresentationCore
Add-Type -AssemblyName WindowsBase

$projectRoot = Split-Path -Parent $PSScriptRoot
$targetPath = Join-Path $projectRoot "build\icon.png"
$bitmap = [Windows.Media.Imaging.RenderTargetBitmap]::new(512, 512, 96, 96, [Windows.Media.PixelFormats]::Pbgra32)
$visual = [Windows.Media.DrawingVisual]::new()
$drawing = $visual.RenderOpen()

try {
    $drawing.PushTransform([Windows.Media.ScaleTransform]::new(2, 2))
    $drawing.DrawRoundedRectangle(
        [Windows.Media.SolidColorBrush]::new([Windows.Media.ColorConverter]::ConvertFromString("#0F766E")),
        $null,
        [Windows.Rect]::new(0, 0, 256, 256),
        58,
        58
    )

    $geometry = [Windows.Media.Geometry]::Parse("M55 93c0-25 20-45 45-45 30 0 47 31 62 56 14 24 26 44 47 44 15 0 27-12 27-27s-12-27-27-27c-18 0-30 15-41 33-20 34-38 81-78 81-27 0-49-22-49-49s22-49 49-49c36 0 54 33 72 63 13 22 26 43 47 43 20 0 37-16 37-37")
    $pen = [Windows.Media.Pen]::new(
        [Windows.Media.SolidColorBrush]::new([Windows.Media.ColorConverter]::ConvertFromString("#FFFFFF")),
        18
    )
    $pen.StartLineCap = [Windows.Media.PenLineCap]::Round
    $pen.EndLineCap = [Windows.Media.PenLineCap]::Round
    $pen.LineJoin = [Windows.Media.PenLineJoin]::Round
    $drawing.DrawGeometry($null, $pen, $geometry)
    $drawing.DrawEllipse(
        [Windows.Media.SolidColorBrush]::new([Windows.Media.ColorConverter]::ConvertFromString("#FBBF24")),
        $null,
        [Windows.Point]::new(55, 93),
        9,
        9
    )
    $drawing.Pop()
}
finally {
    $drawing.Close()
}

$bitmap.Render($visual)
$encoder = [Windows.Media.Imaging.PngBitmapEncoder]::new()
$encoder.Frames.Add([Windows.Media.Imaging.BitmapFrame]::Create($bitmap))
$stream = [IO.File]::Open($targetPath, [IO.FileMode]::Create, [IO.FileAccess]::Write, [IO.FileShare]::None)
try {
    $encoder.Save($stream)
}
finally {
    $stream.Dispose()
}
