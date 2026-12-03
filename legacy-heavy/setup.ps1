$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
py -3.12 -c "import ci; ci.prepare_contract()"
if ($LASTEXITCODE -ne 0) { throw "Pinned dependency setup failed" }
if (!(Test-Path .venv)) {
    py -3.12 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Virtual environment setup failed" }
}
& .venv\Scripts\python.exe -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }
& .venv\Scripts\python.exe -c "import ctranslate2; print('CUDA devices:', ctranslate2.get_cuda_device_count()); assert ctranslate2.get_cuda_device_count() > 0"
if ($LASTEXITCODE -ne 0) { throw "CUDA runtime unavailable" }
