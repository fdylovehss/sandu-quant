param([switch]$Daily,[switch]$Server,[switch]$Test)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUTF8='1'
$env:PYTHONIOENCODING='utf-8'
$py=$null
$runtime=Join-Path $HOME '.cache\codex-runtimes\codex-primary-runtime\selected-framework'
$candidates=@((Join-Path $PSScriptRoot '.venv\Scripts\python.exe'))
if(Test-Path -LiteralPath $runtime) {
    $candidates+=(Join-Path (Get-Content -LiteralPath $runtime -TotalCount 1) 'dependencies\python\python.exe')
}
$system=Get-Command python.exe -ErrorAction SilentlyContinue
if($system -and $system.Source -notmatch '\\Microsoft\\WindowsApps\\'){$candidates+=$system.Source}
foreach($item in $candidates) {
    if(Test-Path -LiteralPath $item) {
        & $item -c "import sys; assert sys.version_info>=(3,10); import numpy,pandas"
        if($LASTEXITCODE -eq 0){$py=$item;break}
    }
}
if(!$py){throw 'Python 3.10+, NumPy and pandas are required. See README.md.'}
if ($Daily) { & $py main.py --run daily }
elseif ($Test) { & $py -m unittest discover -s tests -v }
elseif ($Server) { & $py main.py --no-browser }
else { & $py main.py }
exit $LASTEXITCODE
