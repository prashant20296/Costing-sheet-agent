<#
Creates the Azure side of the "Make AI draft" button (run once, by Prashant, signed in with `az login`).

  Resource group, storage account (queue "drafts", private containers "library" and "ledger"),
  Function app (Flex Consumption, Python 3.12) with a system-assigned managed identity, Application Insights.
  Roles: the Function may use the storage, Document Intelligence and the Foundry model; you may upload the
  price library, sync the ledger and put messages on the queue (Power Automate uses your sign-in).
  No keys are created or copied: everything signs in with Entra ID.

Reads AZURE_DI_ENDPOINT, AZURE_FOUNDRY_ENDPOINT, AZURE_FOUNDRY_DEPLOYMENT and the caps from .env, and appends
COSTING_RG, COSTING_FUNCTION_APP, COSTING_LEDGER_ACCOUNT to .env (git-ignored).

usage (from the repo folder):  .\deploy\setup_azure.ps1 -DriveId "<BOOKING Documents drive id>"
#>
param(
    [Parameter(Mandatory = $true)][string]$DriveId,
    [string]$ResourceGroup = "rg-costing-agent",
    [string]$Location = "uaenorth",
    [string]$Suffix = ("{0:D4}" -f (Get-Random -Maximum 10000))
)
$ErrorActionPreference = "Stop"

function Invoke-Az {
    # az with a clear stop on failure (az does not throw by itself)
    $out = & az @args
    if ($LASTEXITCODE -ne 0) { throw "az $($args -join ' ') failed" }
    return $out
}

function Read-DotEnv {
    $vals = @{}
    if (Test-Path .env) {
        foreach ($line in Get-Content .env) {
            if ($line -match '^\s*([A-Z_]+)\s*=\s*(.*?)\s*$') { $vals[$Matches[1]] = $Matches[2].Trim('"', "'") }
        }
    }
    return $vals
}

$envv = Read-DotEnv
foreach ($k in "AZURE_DI_ENDPOINT", "AZURE_FOUNDRY_ENDPOINT", "AZURE_FOUNDRY_DEPLOYMENT") {
    if (-not $envv[$k]) { throw "$k is missing in .env" }
}
if ($envv["COSTING_FUNCTION_APP"]) { throw "already set up ($($envv['COSTING_FUNCTION_APP']) in .env): use deploy_function.ps1" }

$me = Invoke-Az ad signed-in-user show --query id -o tsv
$sub = Invoke-Az account show --query id -o tsv
Write-Host "Subscription $sub, signed in as $(Invoke-Az account show --query user.name -o tsv)"

# Flex Consumption is not offered in every region: stop early with the list rather than half-building
$flex = Invoke-Az functionapp list-flexconsumption-locations --query "[].name" -o tsv
if ($flex -notcontains $Location) {
    throw "Flex Consumption is not available in $Location. Available: $($flex -join ', '). Rerun with -Location <one of them> (decided 23 Dec: no region restriction)."
}

$sa = "stcosting$Suffix"
$app = "func-costing-agent-$Suffix"
Write-Host "Creating $ResourceGroup / $sa / $app in $Location ..."
Invoke-Az group create -n $ResourceGroup -l $Location -o none
Invoke-Az storage account create -n $sa -g $ResourceGroup -l $Location --sku Standard_LRS --kind StorageV2 `
    --min-tls-version TLS1_2 --allow-blob-public-access false -o none
$saId = Invoke-Az storage account show -n $sa -g $ResourceGroup --query id -o tsv

# you need data roles before you can create queues/containers with --auth-mode login
Invoke-Az role assignment create --assignee-object-id $me --assignee-principal-type User --role "Storage Blob Data Contributor" --scope $saId -o none
Invoke-Az role assignment create --assignee-object-id $me --assignee-principal-type User --role "Storage Queue Data Contributor" --scope $saId -o none
Write-Host "Waiting 60 s for the new roles to take effect ..."
Start-Sleep -Seconds 60
Invoke-Az storage queue create -n drafts --account-name $sa --auth-mode login -o none
foreach ($c in "library", "ledger") { Invoke-Az storage container create -n $c --account-name $sa --auth-mode login -o none }

Invoke-Az functionapp create -g $ResourceGroup -n $app --storage-account $sa --flexconsumption-location $Location `
    --runtime python --runtime-version 3.12 --instance-memory 2048 --assign-identity "[system]" `
    --deployment-storage-auth-type SystemAssignedIdentity -o none
$mi = Invoke-Az functionapp identity show -g $ResourceGroup -n $app --query principalId -o tsv
try { Invoke-Az functionapp scale config set -g $ResourceGroup -n $app --maximum-instance-count 1 -o none }
catch { Write-Host "  (max instance count not changed: the ledger lease keeps paid runs one at a time anyway)" }

# Function identity: storage (host + queue + library + ledger) and the two AI resources
foreach ($r in "Storage Blob Data Owner", "Storage Queue Data Contributor") {
    Invoke-Az role assignment create --assignee-object-id $mi --assignee-principal-type ServicePrincipal --role $r --scope $saId -o none
}
function Find-AiResource([string]$endpoint) {
    $hostName = ([uri]$endpoint).Host.Split(".")[0]
    $id = Invoke-Az cognitiveservices account list --query "[?name=='$hostName' || contains(properties.endpoint, '$hostName')].id | [0]" -o tsv
    if (-not $id) { throw "no AI resource found for $endpoint in this subscription" }
    return $id
}
$diId = Find-AiResource $envv["AZURE_DI_ENDPOINT"]
$fdId = Find-AiResource $envv["AZURE_FOUNDRY_ENDPOINT"]
Invoke-Az role assignment create --assignee-object-id $mi --assignee-principal-type ServicePrincipal --role "Cognitive Services User" --scope $diId -o none
foreach ($r in "Cognitive Services User", "Cognitive Services OpenAI User") {
    Invoke-Az role assignment create --assignee-object-id $mi --assignee-principal-type ServicePrincipal --role $r --scope $fdId -o none
}

# host storage by identity, not by key
Invoke-Az functionapp config appsettings delete -g $ResourceGroup -n $app --setting-names AzureWebJobsStorage -o none
$settings = @(
    "AzureWebJobsStorage__accountName=$sa",
    "AZURE_USE_IDENTITY=1",
    "OPENBLAS_NUM_THREADS=1",
    "COSTING_LEDGER_ACCOUNT=$sa",
    "SP_DRIVE_ID=$DriveId",
    "AZURE_DI_ENDPOINT=$($envv['AZURE_DI_ENDPOINT'])",
    "AZURE_FOUNDRY_ENDPOINT=$($envv['AZURE_FOUNDRY_ENDPOINT'])",
    "AZURE_FOUNDRY_DEPLOYMENT=$($envv['AZURE_FOUNDRY_DEPLOYMENT'])",
    "AZURE_DI_MONTHLY_CAP_USD=$(if ($envv['AZURE_DI_MONTHLY_CAP_USD']) { $envv['AZURE_DI_MONTHLY_CAP_USD'] } else { '25' })",
    "AZURE_FOUNDRY_MONTHLY_CAP_USD=$(if ($envv['AZURE_FOUNDRY_MONTHLY_CAP_USD']) { $envv['AZURE_FOUNDRY_MONTHLY_CAP_USD'] } else { '25' })"
)
Invoke-Az functionapp config appsettings set -g $ResourceGroup -n $app --settings @settings -o none

Add-Content .env "`nCOSTING_RG=$ResourceGroup`nCOSTING_FUNCTION_APP=$app`nCOSTING_LEDGER_ACCOUNT=$sa"
Write-Host ""
Write-Host "Done. Function app: $app   storage: $sa"
Write-Host "Function identity (give this name to the Global Admin): $app"
Write-Host "Next: .\deploy\upload_library.ps1, then .\deploy\deploy_function.ps1"
