param(
    [Parameter(Mandatory = $true)]
    [string]$GameDir
)

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
python (Join-Path $scriptDir "src\nax_spousebeauty.py") --game-dir $GameDir --uninstall
exit $LASTEXITCODE
