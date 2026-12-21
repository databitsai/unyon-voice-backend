<#
  Da de alta el cliente "voice" en el OCR de Unyon y guarda su llave como VC_OCR_API_KEY
  en el proyecto del backend de voz. Se corre UNA vez, antes de desplegar el OCR del Knowledge.

  Qué hace:
    1. Genera una llave nueva (nadie la ve).
    2. La agrega al secreto UNYON_OCR_API_KEYS como "voice:<llave>" (los demás clientes no cambian).
    3. Crea una revisión nueva de dev-ocr-api para que la tome.
    4. Guarda la misma llave en VC_OCR_API_KEY del proyecto del backend de voz.

  Uso:
    .\scripts\registrar_llave_ocr.ps1
#>
param(
    [string]$VoiceProjectId = "voice-coaches-518122",
    [string]$OcrProjectId = "rag-ibm-gcp",
    [string]$OcrService = "dev-ocr-api",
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
    Step "Agregando la llave de voice a UNYON_OCR_API_KEYS ($OcrProjectId)"
    $current = (G secrets versions access latest --secret UNYON_OCR_API_KEYS --project $OcrProjectId) -join ""
    if (-not $current.Trim()) { throw "UNYON_OCR_API_KEYS llegó vacío; no se cambió nada." }
    $entries = @($current -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith("voice:") })
    $entries += "voice:$token"
    [IO.File]::WriteAllText($tmp.FullName, ($entries -join ","))
    G secrets versions add UNYON_OCR_API_KEYS --data-file $tmp.FullName --project $OcrProjectId | Out-Null

    Step "Nueva revisión de $OcrService para que tome la llave"
    $stamp = Get-Date -Format "yyyyMMddHHmmss"
    G run services update $OcrService --region $Region --project $OcrProjectId `
        --update-env-vars "OCR_KEYS_VERSION=$stamp" | Out-Null

    Step "Guardando VC_OCR_API_KEY en $VoiceProjectId"
    if (-not (Test-Gcloud @("secrets", "describe", "VC_OCR_API_KEY", "--project", $VoiceProjectId))) {
        G secrets create VC_OCR_API_KEY --replication-policy automatic --project $VoiceProjectId | Out-Null
    }
    [IO.File]::WriteAllText($tmp.FullName, $token)
    G secrets versions add VC_OCR_API_KEY --data-file $tmp.FullName --project $VoiceProjectId | Out-Null
} finally {
    Remove-Item $tmp.FullName -Force
    $token = $null; $current = $null; $entries = $null
}
Step "Listo: el Knowledge ya puede leer PDFs escaneados con el OCR."
