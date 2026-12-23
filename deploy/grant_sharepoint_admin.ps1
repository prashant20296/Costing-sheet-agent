<#
For the Global Admin (once): lets the costing Function's managed identity read and write ONE SharePoint site.

  1. Gives the identity the Microsoft Graph application permission Sites.Selected (no site yet).
  2. Grants it "write" on the BOOKING site only. Every other site stays closed to it.
The tool's code writes only inside <inquiry folder>/AI Draft/ and never changes or deletes customer files.

Needs the Microsoft.Graph PowerShell module:  Install-Module Microsoft.Graph -Scope CurrentUser
usage:  .\grant_sharepoint_admin.ps1 -FunctionAppName func-costing-agent-1234 -SiteId "<BOOKING site id>"
#>
param(
    [Parameter(Mandatory = $true)][string]$FunctionAppName,
    [Parameter(Mandatory = $true)][string]$SiteId
)
$ErrorActionPreference = "Stop"
Connect-MgGraph -Scopes "Application.Read.All", "AppRoleAssignment.ReadWrite.All", "Sites.FullControl.All" -NoWelcome

$mi = Get-MgServicePrincipal -Filter "displayName eq '$FunctionAppName'"
if (-not $mi -or @($mi).Count -ne 1) { throw "managed identity '$FunctionAppName' not found (or not unique)" }
$graphSp = Get-MgServicePrincipal -Filter "appId eq '00000003-0000-0000-c000-000000000000'"
$role = $graphSp.AppRoles | Where-Object { $_.Value -eq "Sites.Selected" }

$has = Get-MgServicePrincipalAppRoleAssignment -ServicePrincipalId $mi.Id | Where-Object { $_.AppRoleId -eq $role.Id }
if (-not $has) {
    New-MgServicePrincipalAppRoleAssignment -ServicePrincipalId $mi.Id -PrincipalId $mi.Id -ResourceId $graphSp.Id `
        -AppRoleId $role.Id | Out-Null
    Write-Host "Sites.Selected given to $FunctionAppName"
}

$site = Invoke-MgGraphRequest -Method GET -Uri "https://graph.microsoft.com/v1.0/sites/$SiteId"
Write-Host "Site: $($site.displayName)  $($site.webUrl)"
$body = @{ roles = @("write"); grantedToIdentities = @(@{ application = @{ id = $mi.AppId; displayName = $FunctionAppName } }) } |
    ConvertTo-Json -Depth 5
Invoke-MgGraphRequest -Method POST -Uri "https://graph.microsoft.com/v1.0/sites/$SiteId/permissions" -Body $body `
    -ContentType "application/json" | Out-Null
Write-Host "Write access on '$($site.displayName)' granted to $FunctionAppName. No other site is affected."
