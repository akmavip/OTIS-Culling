[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Exe,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{64}$')][string]$ExpectedSha256,
    [Parameter(Mandatory)][string]$AlbumSubset,
    [Parameter(Mandatory)][string]$CopyMember,
    [Parameter(Mandatory)][string]$Output,
    [Parameter(Mandatory)][ValidateSet('1', '1.25')][string]$Scale,
    [Parameter(Mandatory)][string]$StageBundle,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{64}$')][string]$StageSha256,
    [Parameter(Mandatory)][string]$Python
)

$ErrorActionPreference = 'Stop'
if (-not [IO.Path]::IsPathRooted($Python)) {
    throw 'Supply the absolute path to the QA Python interpreter.'
}
$interpreter = Get-Item -LiteralPath $Python
if ($interpreter.PSIsContainer -or $interpreter.Name -ne 'python.exe') {
    throw 'The QA Python interpreter must be python.exe.'
}

$collector = Join-Path $PSScriptRoot 'native_v5_collect.py'
$collectorArgs = @(
    '-B', $collector,
    '--exe', $Exe,
    '--expected-sha256', $ExpectedSha256.ToLowerInvariant(),
    '--album-subset', $AlbumSubset,
    "--copy-member=$CopyMember",
    '--output', $Output,
    '--scale', $Scale,
    '--stage-bundle', $StageBundle,
    '--stage-sha256', $StageSha256.ToLowerInvariant()
)
& $interpreter.FullName @collectorArgs
exit $LASTEXITCODE
