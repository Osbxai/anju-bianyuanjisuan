$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $PSScriptRoot
$python = Join-Path $project ".venv-vision\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = Join-Path $project ".venv\Scripts\python.exe" }
if (-not (Test-Path $python)) {
    throw "Create the Windows source environment first with: uv sync --extra feishu"
}
& $python (Join-Path $project "gateway.py") --port 3010 --mqtt-port 21885 @args
exit $LASTEXITCODE
