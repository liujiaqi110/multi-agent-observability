# Run the rc.2 P1 experiment batch sequentially (see run.ps1 for the environment).
param([string]$Only = "")
$sel = @($Only -split "," | Where-Object { $_ })
$jobs = @(
  @("p1_workers.py", "concurrency"), @("p1_workers.py", "inflight1000"), @("p1_workers.py", "scale"),
  @("p1_workers.py", "crash"), @("p1_db.py", "writer_faults"), @("p1_db.py", "pool"),
  @("p1_tenancy.py"), @("p1_api.py"), @("p1_extras.py", "evaluate"), @("p1_extras.py", "span_limit")
)
foreach ($j in $jobs) {
  $label = ($j -join " ")
  if ($sel.Count -and -not ($sel | Where-Object { $label -like "*$_*" })) { continue }
  $t0 = Get-Date
  "=== $label start $($t0.ToString('s'))"
  $rest = @($j | Select-Object -Skip 1)
  & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "run.ps1") $j[0] @rest
  "=== $label done in $([int]((Get-Date) - $t0).TotalSeconds) s"
}
