# Run one rc.2 P1 experiment script against the isolated PostgreSQL test instance (mao-pg-test).
# The password is read from the file named by $env:MAO_PGTEST_PW_FILE and only placed in the child environment.
#   $env:MAO_PGTEST_PW_FILE = "<path to pgtest_pw>"
#   powershell -File experiments/rc2/async/p1/run.ps1 p1_workers.py concurrency
param([Parameter(Mandatory = $true)][string]$Script, [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest)
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..\..\..")
$pw = (Get-Content $env:MAO_PGTEST_PW_FILE -Raw).Trim()
$env:MAO_TEST_PG_URL = "postgresql+psycopg://mao:$pw@127.0.0.1:55432/mao_test"
$env:MAO_TEST_PG_CONTAINER = "mao-pg-test"
$env:PYTHONPATH = "src"
Set-Location $root
$py = Join-Path $root "..\multi-agent-observability\.venv\Scripts\python.exe"
$name = ((@([IO.Path]::GetFileNameWithoutExtension($Script)) + $Rest) -join "_")
& $py (Join-Path $PSScriptRoot $Script) @Rest *> (Join-Path $PSScriptRoot "run_$name.log")
"exit=$LASTEXITCODE"
Get-Content (Join-Path $PSScriptRoot "run_$name.log") -Tail 6
