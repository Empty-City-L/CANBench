# Build CAN Bench single-file exe
#   usage: powershell -ExecutionPolicy Bypass -File build.ps1
#   output: dist\CANBench.exe
param(
    [string]$Python = "C:\Users\foam\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

Write-Host "[1/3] check dependencies" -ForegroundColor Cyan
& $Python -c "import PySide6, serial, PyInstaller; print('PySide6', PySide6.__version__); print('pyserial', serial.__version__)"
if ($LASTEXITCODE -ne 0) { throw "missing dependency: pip install PySide6-Essentials pyserial pyinstaller" }

Write-Host "[2/3] clean old artifacts" -ForegroundColor Cyan
foreach ($d in @("build", "dist")) {
    if (Test-Path $d) { Remove-Item $d -Recurse -Force }
}

Write-Host "[3/3] pyinstaller" -ForegroundColor Cyan
& $Python -m PyInstaller CANBench.spec --noconfirm --clean
if ($LASTEXITCODE -ne 0) { throw "pyinstaller failed: $LASTEXITCODE" }

$exe = Join-Path $root "dist\CANBench.exe"
if (Test-Path $exe) {
    $size = (Get-Item $exe).Length / 1MB
    Write-Host ("done: {0}  ({1:N1} MB)" -f $exe, $size) -ForegroundColor Green
} else {
    throw "dist\CANBench.exe not found"
}
