param(
    [Parameter(Mandatory = $true)]
    [string]$GameDir
)

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$pyExe = if (Get-Command py -ErrorAction SilentlyContinue) { "py" } else { "python" }
& $pyExe (Join-Path $scriptDir "src\nax_spousebeauty.py") --game-dir $GameDir --uninstall
exit $LASTEXITCODE
