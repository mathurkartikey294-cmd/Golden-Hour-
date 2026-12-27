param(
    [string]$DbPath = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
if (-not $DbPath) {
    $DbPath = Join-Path $RepoRoot "golden_hour.db"
}

foreach ($suffix in @("", "-wal", "-shm", "-journal")) {
    $target = "$DbPath$suffix"
    if (Test-Path $target) {
        Remove-Item $target -Force
        Write-Output "Removed $target"
    }
}

Write-Output "Demo SQLite state cleared. Seed files in data/ were untouched."
