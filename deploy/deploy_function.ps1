<#
Publishes the Function code: function_app/ + src/costing_agent, built remotely (Linux) from requirements.txt.
Run after setup_azure.ps1 and after any code change that should go live. Needs: az login.
#>
$ErrorActionPreference = "Stop"
$envText = Get-Content .env -Raw
$rg = [regex]::Match($envText, '(?m)^\s*COSTING_RG\s*=\s*(\S+)').Groups[1].Value
$app = [regex]::Match($envText, '(?m)^\s*COSTING_FUNCTION_APP\s*=\s*(\S+)').Groups[1].Value
if (-not $app) { throw "COSTING_FUNCTION_APP missing in .env: run setup_azure.ps1 first" }

$build = Join-Path $PWD "deploy\build"
if (Test-Path $build) { Remove-Item -Recurse -Force $build }
New-Item -ItemType Directory -Force $build | Out-Null
Copy-Item function_app\* $build -Recurse
Copy-Item src\costing_agent (Join-Path $build "costing_agent") -Recurse
Get-ChildItem $build -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
$zip = Join-Path $PWD "deploy\function.zip"
if (Test-Path $zip) { Remove-Item $zip }
# not Compress-Archive: Windows PowerShell 5.1 writes '\' into zip paths, which Linux hosts do not unpack
python -c "import shutil, sys; shutil.make_archive(sys.argv[1], 'zip', sys.argv[2])" (Join-Path $PWD "deploy\function") $build
if ($LASTEXITCODE -ne 0) { throw "zip failed" }

az functionapp deployment source config-zip -g $rg -n $app --src $zip --build-remote true -o none
if ($LASTEXITCODE -ne 0) { throw "deployment failed" }
Write-Host "Deployed to $app. Test: put a message on the 'drafts' queue (see the runbook) and watch Log stream."
