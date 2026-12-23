<#
Packs the price library (parsed past jobs) and puts it in the private "library" container; first time also
seeds the shared spending ledger with this laptop's ledgers. Run after each batch re-parse (weekly).
Needs: az login, the venv active. Customer data goes only to UEM's own storage account.
#>
$ErrorActionPreference = "Stop"
$sa = (Select-String -Path .env -Pattern '^\s*COSTING_LEDGER_ACCOUNT\s*=\s*(\S+)').Matches[0].Groups[1].Value
if (-not $sa) { throw "COSTING_LEDGER_ACCOUNT missing in .env: run setup_azure.ps1 first" }
python scripts/pack_library.py outputs/library.zip
if ($LASTEXITCODE -ne 0) { throw "packing failed" }
az storage blob upload --account-name $sa --container-name library --name library.zip --file outputs/library.zip `
    --auth-mode login --overwrite -o none
if ($LASTEXITCODE -ne 0) { throw "upload failed" }
# merges the laptop ledgers into the cloud ledger (never removes a booking)
costing-agent ledger
Write-Host "Library uploaded to $sa/library/library.zip"
