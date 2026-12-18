<#
  Da de alta la llave de la app voice_coach en CORE-UNYON (producción) y la guarda
  también como VC_CORE_UNYON_API_KEY en el proyecto del backend de voz.

  Qué hace:
    1. Genera una llave nueva (nadie la ve).
    2. La agrega al secreto CORE_UNYON_API_KEYS de CORE-UNYON como "voice_coach:<llave>".
    3. Crea una revisión nueva de unyon-core-backend para que la tome.
    4. Guarda la misma llave en VC_CORE_UNYON_API_KEY del proyecto del backend de voz.

  Uso:
    gcloud auth login
    .\scripts\registrar_llave_core.ps1 -VoiceProjectId voice-coaches-518122
#>
param(
    [Parameter(Mandatory = $true)][string]$VoiceProjectId,
    [string]$CoreProjectId = "unyon-core",
    [string]$CoreService = "unyon-core-backend",
    [string]$Region = "us-central1"
)

$ErrorActionPreference = "Stop"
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

$bytes = New-Object byte[] 32
[Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
$token = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')

$tmp = New-TemporaryFile
try {
    Step "Agregando la llave de voice_coach a CORE_UNYON_API_KEYS ($CoreProjectId)"
    $current = (G secrets versions access latest --secret CORE_UNYON_API_KEYS --project $CoreProjectId) -join ""
    $entries = @($current -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith("voice_coach:") })
    $entries += "voice_coach:$token"
    [IO.File]::WriteAllText($tmp.FullName, ($entries -join ","))
    G secrets versions add CORE_UNYON_API_KEYS --data-file $tmp.FullName --project $CoreProjectId | Out-Null

    Step "Nueva revisión de $CoreService para que tome la llave"
    G run services update $CoreService --region $Region --project $CoreProjectId `
        --update-secrets "CORE_UNYON_API_KEYS=CORE_UNYON_API_KEYS:latest" | Out-Null

    Step "Guardando VC_CORE_UNYON_API_KEY en $VoiceProjectId"
    if (-not (Test-Gcloud @("secrets", "describe", "VC_CORE_UNYON_API_KEY", "--project", $VoiceProjectId))) {
        G secrets create VC_CORE_UNYON_API_KEY --replication-policy automatic --project $VoiceProjectId | Out-Null
    }
    [IO.File]::WriteAllText($tmp.FullName, $token)
    G secrets versions add VC_CORE_UNYON_API_KEY --data-file $tmp.FullName --project $VoiceProjectId | Out-Null
} finally {
    Remove-Item $tmp.FullName -Force
    $token = $null; $current = $null
}
Step "Listo: voice_coach ya puede leer sus prompts de CORE-UNYON."
