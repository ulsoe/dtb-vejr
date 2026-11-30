<#
Opsætning af morgen-/middagsmail via Microsoft Graph (Microsoft 365).

Kør i en almindelig PowerShell (ikke som administrator):
    powershell -ExecutionPolicy Bypass -File .\tools\opsaet_mail.ps1 -Afsender <din@adresse.dk>
Driller login-vinduet, så tilføj -Enhedskode og log ind med en kode på https://microsoft.com/devicelogin.

Scriptet:
  1. installerer Microsoft Graph- og Exchange Online-modulerne (kun for din bruger), hvis de mangler
  2. beder dig logge ind i browseren (to gange: Graph og Exchange) – kræver administratorrettigheder
  3. opretter appen "DTB Vejr mail" med tilladelsen Mail.Send og giver administratorsamtykke
  4. begrænser appen, så den KUN må sende som afsenderens postkasse
  5. opretter en hemmelighed (gyldig 24 måneder) og lægger den direkte i GitHub-repoets secrets
     sammen med tenant- og app-id. Hemmeligheden vises aldrig på skærmen.

Kan køres igen uden skade: findes appen, genbruges den, og der laves blot en ny hemmelighed.
#>
param(
    [Parameter(Mandatory = $true)][string]$Afsender,
    [string]$Repo = "ulsoe/dtb-vejr",
    [string]$AppNavn = "DTB Vejr mail",
    # Brug en kode på https://microsoft.com/devicelogin i stedet for et browservindue
    [switch]$Enhedskode
)
$ErrorActionPreference = "Stop"

function Trin($tekst) { Write-Host ""; Write-Host "== $tekst" -ForegroundColor Cyan }

Trin "Tjekker GitHub-login"
gh auth status 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Log ind på GitHub først: gh auth login" }

Trin "Installerer PowerShell-moduler (kun første gang)"
foreach ($m in "Microsoft.Graph.Authentication", "Microsoft.Graph.Applications", "ExchangeOnlineManagement") {
    if (-not (Get-Module -ListAvailable -Name $m)) {
        Write-Host "  installerer $m ..."
        Install-Module $m -Scope CurrentUser -Force -AllowClobber
    }
}
Import-Module Microsoft.Graph.Authentication, Microsoft.Graph.Applications

Trin "Log ind på Microsoft – brug en administratorkonto"
$scopes = "Application.ReadWrite.All", "AppRoleAssignment.ReadWrite.All"
if ($Enhedskode) {
    Write-Host "  Åbn https://microsoft.com/devicelogin og indtast koden herunder." -ForegroundColor Yellow
    Connect-MgGraph -Scopes $scopes -UseDeviceCode -NoWelcome
} else {
    # Windows' indbyggede login-vindue (WAM) gemmer sig let bag andre vinduer – brug en almindelig browserfane
    Set-MgGraphOption -DisableLoginByWAM $true
    Write-Host "  Der åbner en browserfane. Driller det, så kør scriptet igen med -Enhedskode." -ForegroundColor Yellow
    Connect-MgGraph -Scopes $scopes -NoWelcome
}
$tenant = (Get-MgContext).TenantId

Trin "Opretter appen '$AppNavn' med Mail.Send"
$graphSp = Get-MgServicePrincipal -Filter "appId eq '00000003-0000-0000-c000-000000000000'"
$mailSend = $graphSp.AppRoles | Where-Object { $_.Value -eq "Mail.Send" -and $_.AllowedMemberTypes -contains "Application" }
$app = Get-MgApplication -Filter "displayName eq '$AppNavn'" | Select-Object -First 1
if (-not $app) {
    $app = New-MgApplication -DisplayName $AppNavn -SignInAudience "AzureADMyOrg" -RequiredResourceAccess @(
        @{ ResourceAppId = $graphSp.AppId; ResourceAccess = @(@{ Id = $mailSend.Id; Type = "Role" }) }
    )
    Write-Host "  app oprettet"
} else { Write-Host "  app findes allerede – genbruges" }
$sp = Get-MgServicePrincipal -Filter "appId eq '$($app.AppId)'"
if (-not $sp) { $sp = New-MgServicePrincipal -AppId $app.AppId }

Trin "Giver administratorsamtykke til Mail.Send"
$har = Get-MgServicePrincipalAppRoleAssignment -ServicePrincipalId $sp.Id | Where-Object { $_.AppRoleId -eq $mailSend.Id }
if (-not $har) {
    New-MgServicePrincipalAppRoleAssignment -ServicePrincipalId $sp.Id -PrincipalId $sp.Id -ResourceId $graphSp.Id -AppRoleId $mailSend.Id | Out-Null
}

Trin "Opretter hemmelighed (24 måneder)"
$pw = Add-MgApplicationPassword -ApplicationId $app.Id -PasswordCredential @{
    DisplayName = "GitHub $Repo"; EndDateTime = (Get-Date).AddMonths(24)
}

Trin "Lægger værdierne i GitHub secrets for $Repo"
gh secret set GRAPH_TENANT_ID -R $Repo --body $tenant
gh secret set GRAPH_CLIENT_ID -R $Repo --body $app.AppId
gh secret set GRAPH_CLIENT_SECRET -R $Repo --body $pw.SecretText
$pw = $null

Trin "Begrænser appen til $Afsender (log ind igen)"
Import-Module ExchangeOnlineManagement
if ($Enhedskode) {
    Write-Host "  Åbn https://microsoft.com/devicelogin igen og indtast den nye kode." -ForegroundColor Yellow
    Connect-ExchangeOnline -ShowBanner:$false -Device
} else {
    Connect-ExchangeOnline -ShowBanner:$false -DisableWAM
}
$politik = Get-ApplicationAccessPolicy -ErrorAction SilentlyContinue | Where-Object { $_.AppId -eq $app.AppId }
if (-not $politik) {
    New-ApplicationAccessPolicy -AppId $app.AppId -PolicyScopeGroupId $Afsender -AccessRight RestrictAccess `
        -Description "DTB Vejr: maa kun sende som $Afsender" | Out-Null
}
$test = Test-ApplicationAccessPolicy -Identity $Afsender -AppId $app.AppId
Write-Host "  adgang til ${Afsender}: $($test.AccessCheckResult)"
Disconnect-ExchangeOnline -Confirm:$false
Disconnect-MgGraph | Out-Null

Write-Host ""
Write-Host "Færdigt. Det kan tage op til 30 minutter, før Microsoft har slået tilladelserne igennem." -ForegroundColor Green
Write-Host "Send derefter en testmail: GitHub -> Actions -> Vejroversigt -> Run workflow -> sæt flueben i 'Testmail'."
