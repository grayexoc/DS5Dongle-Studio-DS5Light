param([string]$PackageDirectory)
$ErrorActionPreference = 'Stop'
if ($PackageDirectory) {
    $PackageDirectory = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($PackageDirectory)
}
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force reports | Out-Null
New-Item -ItemType Directory -Force .build-temp | Out-Null
$env:TEMP = (Resolve-Path '.build-temp').Path
$env:TMP = $env:TEMP
$ds5BuildPython = $env:DS5LIGHT_BUILD_PYTHON
if ($ds5BuildPython) {
    if (!(Test-Path -LiteralPath $ds5BuildPython -PathType Leaf)) { throw 'Invalid build Python path' }
} else {
    $ds5BuildPython = '.venv/Scripts/python.exe'
    if (!(Test-Path -LiteralPath $ds5BuildPython)) {
        py -3.12 -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'Python venv setup failed' }
    }
    & $ds5BuildPython -m pip install -r requirements-build.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed' }
}
& $ds5BuildPython -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Build dependency check failed' }
& $ds5BuildPython -m pip list --format=json | Set-Content -Encoding utf8 'reports/build-python-dependencies.json'
if ($LASTEXITCODE -ne 0) { throw 'Failed to record build dependencies' }
$ds5AppVersion = & $ds5BuildPython -B -c "from app_version import APP_VERSION; print(APP_VERSION)"
if ($LASTEXITCODE -ne 0 -or $ds5AppVersion -notmatch '^\d+\.\d+\.\d+$') { throw 'Invalid app version' }
$ds5PackageDirectory = if ($PackageDirectory) { $PackageDirectory } else { Split-Path -Parent $PSScriptRoot }
New-Item -ItemType Directory -Force -Path $ds5PackageDirectory | Out-Null
$ds5PackagePath = Join-Path $ds5PackageDirectory "DS5Light-win-x64-v$ds5AppVersion.zip"
if (Test-Path -LiteralPath $ds5PackagePath) { throw "Package already exists; update app_version.py before building: $ds5PackagePath" }
if ($env:DS5LIGHT_RUN_TESTS -eq '1') {
    & $ds5BuildPython -m unittest discover -p 'test_*.py' -v
    if ($LASTEXITCODE -ne 0) { throw '테스트 실패' }
}
& (Join-Path $PSScriptRoot 'native/build_helpers.ps1') -Force
& (Join-Path $PSScriptRoot 'prepare_assets.ps1')
# Explicit runtime assets avoid shipping unused images, source artwork and
# duplicate SVG provenance/notices (preserved by package_notices.py).
$ds5DataFiles = @(
    'assets/dslight.ico;assets',
    'assets/diagnostic-bg-120.png;assets',
    'assets/diagnostic-bg-160.png;assets',
    'assets/diagnostic-bg-240.png;assets',
    'assets/diagnostic-bg-320.png;assets',
    'assets/ds5-light-logo.svg;assets',
    'assets/dualsense-controls.svg;assets',
    'assets/diagnostic-controller.svg;assets',
    'assets/edge;assets/edge',
    'vendor/ds5audio_original.py;vendor',
    'vendor/LICENSE-Studio.txt;vendor',
    'vendor/tksvg0.16/pkgIndex.tcl;vendor/tksvg0.16',
    'vendor/tksvg0.16/tksvg016t.dll;vendor/tksvg0.16'
)
$ds5BundleArguments = @('--noconfirm','--clean','--onedir','--windowed','--name','DS5Light','--distpath','dist','--icon','assets/dslight.ico','--manifest','DS5Light.manifest','--add-binary','ProcessCapture.exe;.','--exclude-module','matplotlib','--exclude-module','pandas','--exclude-module','torch','--exclude-module','IPython')
foreach ($ds5DataFile in $ds5DataFiles) { $ds5BundleArguments += @('--add-data',$ds5DataFile) }
$ds5BundleArguments += @('--add-binary','StudioExclusiveRender.exe;.')
$versionResource = Join-Path $env:TEMP 'app-version.txt'
$versionTuple = $ds5AppVersion.Replace('.',',') + ',0'
@"
VSVersionInfo(ffi=FixedFileInfo(filevers=($versionTuple), prodvers=($versionTuple),
 mask=63, flags=0, OS=0x40004, fileType=1, subtype=0, date=(0,0)),
 kids=[StringFileInfo([StringTable('040904B0',[
 StringStruct('FileDescription','DS5Light Studio'),StringStruct('FileVersion','$ds5AppVersion'),
 StringStruct('ProductName','DS5Light'),StringStruct('ProductVersion','$ds5AppVersion'),
 StringStruct('OriginalFilename','DS5Light.exe')])]),VarFileInfo([VarStruct('Translation',[1033,1200])])])
"@ | Set-Content -LiteralPath $versionResource -Encoding ascii
$ds5BundleArguments += @('--version-file',$versionResource)
$ds5BundleArguments += 'app.py'
& $ds5BuildPython -m PyInstaller @ds5BundleArguments
if ($LASTEXITCODE -ne 0) { throw '빌드 실패' }
# Windows 10/11 uses the operating system UCRT; omit locally collected OS DLLs.
$ds5Internal = (Resolve-Path 'dist/DS5Light/_internal').Path
$sourceId = 'unknown'
if (Get-Command git -ErrorAction SilentlyContinue) {
    $headId = git rev-parse --short=10 HEAD 2>$null
    if ($LASTEXITCODE -eq 0 -and $headId -match '^[0-9a-f]+$') {
        $sourceId = $headId
        $changes = git status --porcelain --untracked-files=normal
        if ($LASTEXITCODE -ne 0 -or $changes) { $sourceId += '-dirty' }
    }
}
Set-Content -LiteralPath (Join-Path $ds5Internal 'build-id.txt') -Value $sourceId -Encoding ascii
Get-ChildItem -LiteralPath $ds5Internal -File | Where-Object { $_.Name -eq 'ucrtbase.dll' -or $_.Name -like 'api-ms-win-*.dll' } | ForEach-Object {
    if ($_.DirectoryName -ne $ds5Internal) { throw 'Unexpected DLL location' }
    Remove-Item -LiteralPath $_.FullName
}
$ds5LicenseOutput = 'dist/DS5Light/LICENSES'
New-Item -ItemType Directory -Force -Path $ds5LicenseOutput | Out-Null
Copy-Item LICENSE.txt,LICENSE_EN.txt,DISTRIBUTION_POLICY_KO.md,SOURCES.md -Destination $ds5LicenseOutput
& $ds5BuildPython package_notices.py --target "$ds5LicenseOutput/THIRD_PARTY" --inventory reports/binary_inventory.json
if ($LASTEXITCODE -ne 0) { throw '라이선스 고지 준비 실패' }
# Ship one bilingual start guide and keep the three editable Studio profiles accessible.
Copy-Item -LiteralPath 'PACKAGE_README.md' -Destination 'dist/DS5Light/README.md'
Copy-Item -LiteralPath 'default_config.json' -Destination 'dist/DS5Light'
$ds5PresetOutput = Join-Path $PSScriptRoot 'dist/DS5Light/Studio Presets'
New-Item -ItemType Directory -Force -Path $ds5PresetOutput | Out-Null
foreach ($ds5PresetName in @('DS_Native.json','Audio_Haptic_01.json','Audio_Haptic_02.json')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "Studio Presets/$ds5PresetName") -Destination $ds5PresetOutput
}
$ds5RetiredRecommendations = Join-Path $PSScriptRoot 'dist/DS5Light/recommend-slots.json'
if (Test-Path -LiteralPath $ds5RetiredRecommendations) { Remove-Item -LiteralPath $ds5RetiredRecommendations }
$ds5RetiredSlots = Join-Path $PSScriptRoot 'dist/DS5Light/ds5dongle-slots.json'
if (Test-Path -LiteralPath $ds5RetiredSlots) { Remove-Item -LiteralPath $ds5RetiredSlots }
# No preset preferences are shipped. Preferences are created by the running app.
$ds5OldPreferences = Join-Path $PSScriptRoot 'dist/DS5Light/preferences.json'
if (Test-Path -LiteralPath $ds5OldPreferences) { Remove-Item -LiteralPath $ds5OldPreferences }
# Never ship the retired experimental guide, including from a reused dist tree.
$ds5RetiredGuide = Join-Path $PSScriptRoot 'dist/DS5Light/EXPERIMENTAL_KO.md'
if (Test-Path -LiteralPath $ds5RetiredGuide) { Remove-Item -LiteralPath $ds5RetiredGuide }
Compress-Archive -Path 'dist/DS5Light' -DestinationPath $ds5PackagePath
$hash=(Get-FileHash -Algorithm SHA256 -LiteralPath $ds5PackagePath).Hash.ToLowerInvariant()
"$hash  $(Split-Path -Leaf $ds5PackagePath)" | Set-Content -LiteralPath "$ds5PackagePath.sha256" -Encoding ascii
Write-Output "Package: $ds5PackagePath"
