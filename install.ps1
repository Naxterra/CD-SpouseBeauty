param(
    [Parameter(Mandatory = $true)]
    [string]$GameDir,
    [int]$Upscale = 2,
    [int]$Workers = 6
)

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
python (Join-Path $scriptDir "src\nax_spousebeauty.py") --game-dir $GameDir --install --upscale $Upscale --workers $Workers
exit $LASTEXITCODE
