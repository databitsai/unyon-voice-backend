# unyon-voice-backend

Un solo backend para los coaches de voz de UnyOn (FastAPI + OpenAI Realtime). Reemplaza al
backend del coach policial (`voice-agent-history`) y al de Althea (SOFTSKILS).

| Coach | system_key | Modo | Qué hace |
|---|---|---|---|
| Central | `normas_policiales` | `rag` | Responde libre; en cada pregunta busca en su Redis y le inyecta el conocimiento |
| Althea | `soft_skills` | `guided` | Sigue 9 pasos; reporta el paso, guarda el reporte final y manda el resumen por correo |
| Kaizen / Axion | `soporte_tecnico` / `coach_comercial` | — | Deshabilitados por ahora |

- **Prompts**: solo en CORE-UNYON (app `voice_coach`, servicio `coach`, prompt = `system_key`).
  Se cambian en el panel de CORE-UNYON; el backend los refresca cada 60 s (o `POST /prompts/reload`).
- **Base de datos**: una sola, el Supabase de los usuarios (tablas en `docs/sql/base_unica/`).
- **Comportamiento de cada coach** (voz, VAD, RAG, modo): `app/core/coaches.py`.
- **Protocolo** con el front: igual que antes (`/ws` voz, `/ws/chat` texto). Ver `docs/API_DOCUMENTATION.md`
  y `docs/CHAT_API.md`.

## Estructura (igual que SIGMA)

```
app/config          settings (variables VC_*)
app/core            coaches (comportamiento de cada uno)
app/api/routes      health, historial, coaches, rag, WebSockets
app/application     armado del coach + sesiones de voz y chat + herramientas de Althea
app/infrastructure  BD (Supabase por URL + llave), RAG (Redis), prompts (CORE-UNYON), correo
```

## Correr local

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
copy .env.example .env   # y llena las llaves
.venv\Scripts\uvicorn app.main:app --reload --port 8000
.venv\Scripts\pytest -q
```

## Despliegue (GitHub Actions → Cloud Run)

Cada push a `main` despliega a producción (`.github/workflows/deploy.yml`). Queda **siempre encendido**:
1 instancia mínima, CPU sin pausa, arranque rápido, sesión pegada a la instancia y 1 hora de timeout.

### Configuración inicial (una sola vez, en este orden)

**Paso 1. Prompts en CORE-UNYON.** En Supabase, proyecto de CORE-UNYON producción → *SQL Editor* →
*New query* → pega todo `docs/sql/core_unyon/001_voice_coach_prompts.sql` → *Run*. Debe salir una tabla de 6 filas.

**Paso 2. Tablas en la base única.** En Supabase, proyecto donde están los usuarios → *SQL Editor* →
*New query* → pega todo `docs/sql/base_unica/001_tablas_coaches_voz.sql` → *Run*. Debe listar 3 tablas.

**Paso 3. Iniciar sesión** (PowerShell, dentro de esta carpeta):

```powershell
gcloud auth login
gh auth login
```

**Paso 4. Llave de CORE-UNYON** (la crea, la registra en CORE-UNYON y la guarda para el backend):

```powershell
.\scripts\registrar_llave_core.ps1 -VoiceProjectId voice-coaches-518122
```

**Paso 5. Google Cloud + GitHub.** Te va pidiendo cada llave (no se ve al pegarla):

```powershell
.\scripts\setup_gcp.ps1 -ProjectId voice-coaches-518122
```

| Te pide | De dónde sale |
|---|---|
| `VC_SUPABASE_KEY` | Supabase de los usuarios → *Project Settings* → *API Keys* → llave **service_role** (o una *secret key* `sb_secret_...`) |
| `VC_OPENAI_API_KEY` | La llave de OpenAI que usa hoy el coach |
| `VC_REDIS_URL_NORMAS_POLICIALES` | El Redis de Central que usa hoy el coach |
| `VC_CORE_UNYON_API_KEY` | Solo Enter (ya la guardó el paso 4) |
| `VC_SMTP_PASSWORD` | Contraseña de aplicación del correo que manda los resúmenes de Althea (una nueva) |

**Paso 6. Desplegar.** GitHub → *Actions* → *Deploy to Cloud Run* → *Run workflow* → rama `main`.
Al terminar, el paso *Smoke test* muestra la URL del servicio.

### Secretos y variables

| Dónde | Nombre | Qué es |
|---|---|---|
| Secret Manager | `VC_SUPABASE_KEY`, `VC_OPENAI_API_KEY`, `VC_REDIS_URL_NORMAS_POLICIALES`, `VC_CORE_UNYON_API_KEY`, `VC_SMTP_PASSWORD`, `VC_OCR_API_KEY` (la deja `scripts\registrar_llave_ocr.ps1`) | Llaves del backend |
| GitHub secret | `GCP_SA_KEY_PROD` | Llave de la cuenta `voice-github-deployer` |
| GitHub variable | `GCP_PROJECT_PROD`, `VC_SMTP_USER` | Proyecto de GCP y correo remitente |

Nunca pongas llaves en el código ni en `.env.example`.
