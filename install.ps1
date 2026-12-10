param(
    [Parameter(Mandatory = $true)]
    [string]$GameDir,
    [int]$Workers = 6
)

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$pyExe = if (Get-Command py -ErrorAction SilentlyContinue) { "py" } else { "python" }
& $pyExe (Join-Path $scriptDir "src\nax_spousebeauty.py") --game-dir $GameDir --install --workers $Workers
exit $LASTEXITCODE
