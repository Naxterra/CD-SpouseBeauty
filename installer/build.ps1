$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$OutDir = Join-Path $RepoRoot "build"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$OutExe = Join-Path $OutDir "Nax-SpouseBeauty.exe"

$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
if (-not (Test-Path $vswhere)) {
    throw "vswhere.exe not found. Install Visual Studio Build Tools."
}
$vsPath = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vsPath) {
    throw "Visual Studio C++ x64 build tools not found."
}
$vcvars = Join-Path $vsPath "VC\Auxiliary\Build\vcvars64.bat"
$srcFile = Join-Path $ScriptDir "main.cpp"

$cmd = "`"$vcvars`" >nul && cl.exe /nologo /O2 /MT /std:c++20 /EHsc /W3 /DUNICODE /D_UNICODE `"$srcFile`" /Fe:`"$OutExe`" /Fo:`"$OutDir\main.obj`" /link /SUBSYSTEM:WINDOWS /OPT:REF /OPT:ICF"
cmd /c $cmd
if ($LASTEXITCODE -ne 0) {
    throw "MSVC build failed with exit code $LASTEXITCODE"
}

$fi = Get-Item $OutExe
Write-Host ("Built {0} ({1:N0} bytes)" -f $fi.FullName, $fi.Length)
