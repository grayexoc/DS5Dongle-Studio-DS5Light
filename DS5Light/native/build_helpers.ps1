param([switch]$Force)
$ErrorActionPreference = 'Stop'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
foreach ($name in 'ProcessCapture', 'StudioExclusiveRender') {
    $source = Get-Item -LiteralPath (Join-Path $PSScriptRoot "$name.cs")
    $output = Join-Path (Split-Path -Parent $PSScriptRoot) "$name.exe"
    if (!$Force -and (Test-Path -LiteralPath $output) -and
        (Get-Item -LiteralPath $output).LastWriteTimeUtc -ge $source.LastWriteTimeUtc) { continue }
    & $compiler /nologo /optimize+ /platform:x64 /target:exe "/out:$output" $source.FullName
    if ($LASTEXITCODE -ne 0) { throw "$name build failed" }
}
