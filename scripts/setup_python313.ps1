# 从 Windows 自定义 python313.exe 或标准 py -3.13 创建独立环境。
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$envDir = Join-Path $root ".venv313"
$bin = Join-Path $envDir "Scripts"
$python = Join-Path $bin "python.exe"
if (-not (Test-Path -LiteralPath $envDir)) {
    if (Get-Command python313.exe -ErrorAction SilentlyContinue) {
        $base = (Get-Command python313.exe).Source
    } else {
        $base = py -3.13 -c "import sys; print(sys.executable)"
    }
    & $base -c "import sys; assert sys.version_info[:2]==(3,13)"
    if ($LASTEXITCODE) { throw "Python 3.13 required" }
    & $base -m venv --without-pip $envDir
    if ($LASTEXITCODE) { throw "venv creation failed" }
    $homeDir = Split-Path $base
    if (-not (Test-Path -LiteralPath (Join-Path $homeDir "python.exe"))) {
        Copy-Item -LiteralPath $base -Destination $python -Force
        Copy-Item -LiteralPath (Join-Path $homeDir "pythonw.exe") -Destination $bin -Force
        Copy-Item -Path (Join-Path $homeDir "*.dll") -Destination $bin -Force
        $hook = Join-Path $envDir "Lib\site-packages\localretouch_python313.pth"
        Set-Content -LiteralPath $hook -Encoding ascii -Value "import sys, os; sys._base_executable = sys._base_executable if os.path.isfile(sys._base_executable) else sys.executable"
    }
    & $python -m ensurepip --default-pip
    if ($LASTEXITCODE) { throw "ensurepip failed" }
}
& $python -c "import sys; assert sys.version_info[:2]==(3,13) and sys.prefix != sys.base_prefix; print(sys.executable)"
if ($LASTEXITCODE) { throw "Expected a working .venv313" }
& $python -m pip install -r (Join-Path $root "requirements.txt") pyinstaller
if ($LASTEXITCODE) { throw "dependency installation failed" }
& $python -m pip check
if ($LASTEXITCODE) { throw "inconsistent dependencies" }
