<#
  Prepara Google Cloud y GitHub para desplegar unyon-voice-backend (una sola vez).

  Qué hace:
    1. Activa las APIs necesarias en el proyecto.
    2. Crea la cuenta de servicio con la que corre el backend (voice-backend-sa).
    3. Crea la cuenta de servicio con la que GitHub despliega (voice-github-deployer) y le da permisos.
    4. Te pide cada llave (no se ve en pantalla) y la guarda en Secret Manager.
    5. Guarda en GitHub el secreto GCP_SA_KEY_PROD y las variables GCP_PROJECT_PROD y VC_SMTP_USER.

  Uso (PowerShell, dentro de la carpeta del repo):
    gcloud auth login
    gh auth login
    .\scripts\setup_gcp.ps1 -ProjectId voice-coaches-518122

  Se puede correr otra vez: lo que ya existe lo deja igual (y si escribes una llave nueva,
  agrega una versión nueva del secreto; Enter vacío = no cambiarla).
#>
param(
    [Parameter(Mandatory = $true)][string]$ProjectId,
    [string]$Repo = "databitsai/unyon-voice-backend"
)

$ErrorActionPreference = "Stop"
$RuntimeSa = "voice-backend-sa"
$DeployerSa = "voice-github-deployer"
$RuntimeEmail = "$RuntimeSa@$ProjectId.iam.gserviceaccount.com"
$DeployerEmail = "$DeployerSa@$ProjectId.iam.gserviceaccount.com"

function Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }

# Corre gcloud y se detiene si falla.
function G {
    & gcloud @args
    if ($LASTEXITCODE -ne 0) { throw "Falló: gcloud $($args -join ' ')" }
}

# True si el comando de gcloud funciona (para preguntar "¿ya existe?").
function Test-Gcloud([string[]]$GcloudArgs) {
    $ErrorActionPreference = "Continue"
    & gcloud @GcloudArgs 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}


Step "Proyecto $ProjectId"
G config set project $ProjectId | Out-Null

Step "Activando APIs (Cloud Run, Artifact Registry, Secret Manager, IAM)"
G services enable run.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com iam.googleapis.com

Step "Cuentas de servicio"
foreach ($sa in @(@($RuntimeSa, "Voice backend (runtime)"), @($DeployerSa, "GitHub Actions deploy de unyon-voice-backend"))) {
    if (-not (Test-Gcloud @("iam", "service-accounts", "describe", "$($sa[0])@$ProjectId.iam.gserviceaccount.com"))) {
        G iam service-accounts create $sa[0] --display-name $sa[1]
    } else { Write-Host "  $($sa[0]) ya existe" }
}

Step "Permisos"
foreach ($role in @("roles/secretmanager.secretAccessor")) {
    G projects add-iam-policy-binding $ProjectId --member "serviceAccount:$RuntimeEmail" --role $role --condition=None | Out-Null
}
foreach ($role in @("roles/run.admin", "roles/artifactregistry.admin")) {
    G projects add-iam-policy-binding $ProjectId --member "serviceAccount:$DeployerEmail" --role $role --condition=None | Out-Null
}
# GitHub despliega "como" la cuenta del runtime
G iam service-accounts add-iam-policy-binding $RuntimeEmail --member "serviceAccount:$DeployerEmail" --role "roles/iam.serviceAccountUser" | Out-Null
Write-Host "  listo"

Step "Llaves en Secret Manager (pega cada una y Enter; no se ve en pantalla)"
$secrets = [ordered]@{
    "VC_DATABASE_URL"                = "Conexión a la base de los usuarios (postgresql://...:6543/postgres?sslmode=require)"
    "VC_OPENAI_API_KEY"              = "Llave de OpenAI (sk-...)"
    "VC_REDIS_URL_NORMAS_POLICIALES" = "Redis de Central (redis://default:...@...)"
    "VC_CORE_UNYON_API_KEY"          = "Llave de CORE-UNYON (la deja scripts\registrar_llave_core.ps1; Enter si ya la corriste)"
    "VC_SMTP_PASSWORD"               = "Contraseña de aplicación del correo que manda los resúmenes de Althea"
}
foreach ($name in $secrets.Keys) {
    $exists = Test-Gcloud @("secrets", "describe", $name)
    if (-not $exists) { gcloud secrets create $name --replication-policy automatic | Out-Null }
    $secure = Read-Host "  $name - $($secrets[$name])" -AsSecureString
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
    if ([string]::IsNullOrWhiteSpace($plain)) {
        if (-not $exists) { Write-Warning "  $name quedó sin valor: el deploy fallará hasta que le pongas uno." }
        continue
    }
    $tmp = New-TemporaryFile
    try {
        [IO.File]::WriteAllText($tmp.FullName, $plain.Trim())
        G secrets versions add $name --data-file $tmp.FullName | Out-Null
        Write-Host "  $name guardado"
    } finally {
        Remove-Item $tmp.FullName -Force
        $plain = $null
    }
}

Step "Llave de despliegue para GitHub"
$keyFile = Join-Path $env:TEMP "voice-github-deployer.json"
try {
    G iam service-accounts keys create $keyFile --iam-account $DeployerEmail | Out-Null
    Get-Content $keyFile -Raw | gh secret set GCP_SA_KEY_PROD --repo $Repo
    if ($LASTEXITCODE -ne 0) { throw "No se pudo guardar GCP_SA_KEY_PROD en GitHub (¿corriste gh auth login?)" }
} finally {
    if (Test-Path $keyFile) { Remove-Item $keyFile -Force }
}
gh variable set GCP_PROJECT_PROD --repo $Repo --body $ProjectId
$smtpUser = Read-Host "  Correo que manda los resúmenes de Althea (ej. noreply@databitsai.com)"
if ($smtpUser) { gh variable set VC_SMTP_USER --repo $Repo --body $smtpUser }

Step "Listo. Ahora en GitHub: Actions -> Deploy to Cloud Run -> Run workflow (rama main)."
