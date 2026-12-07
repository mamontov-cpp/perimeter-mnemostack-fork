param(
    [int]$counter = 0
)

$sourceDirectory = "D:\Projects\Perimeter\Perimeter\Source"
$mnemostackDirectory = "E:\Projects\mnemostack"
$sourceDumpData = Join-Path $sourceDirectory "dump_data.json"
$sourceDumpHeader = Join-Path $sourceDirectory "dump_header.json"
$targetDumpData = Join-Path $mnemostackDirectory "dump_data.json"
$targetDumpHeader = Join-Path $mnemostackDirectory "dump_header.json"

$LASTEXITCODE = 0
while ($LASTEXITCODE -ne 1) {
    Write-Host "Current counter: $counter"

    Remove-Item $sourceDumpData -ErrorAction SilentlyContinue
    Remove-Item $sourceDumpHeader -ErrorAction SilentlyContinue

    Set-Location $sourceDirectory
    python astdump.py $counter
    $astdumpExitCode = $LASTEXITCODE
    if ($astdumpExitCode -eq 1 -or -not (Test-Path $sourceDumpData)) {
        exit 1
    }

    python astdump.py $counter --header

    Set-Location $mnemostackDirectory
    Copy-Item $sourceDumpData $targetDumpData -Force
    if (Test-Path $sourceDumpData) {
        Copy-Item $sourceDumpHeader $targetDumpHeader -Force -ErrorAction SilentlyContinue
    }

    & .\run_index_dump_data.ps1
    if (Test-Path $targetDumpHeader) {
        & .\run_index_dump_header.ps1
    }

    $counter++
}
