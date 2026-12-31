"""Configuración del backend de voz (mismo patrón que SIGMA).

Todas las variables llevan el prefijo VC_ (Voice Coach). En local se leen de `.env`;
en Cloud Run, las llaves vienen de Secret Manager y el resto de env_vars del deploy.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_ENV: str = "development"
    APP_VERSION: str = "dev"

    # Correos (CSV) de super usuario, además de user_roles.global_role = super_admin.
    VC_SUPER_USER_EMAILS: str = ""

    # Orígenes permitidos (CSV). "*" = cualquiera (solo para desarrollo).
    VC_CORS_ORIGINS: str = "*"

    # Base única (el Supabase de los usuarios), por URL + llave de servicio como SIGMA.
    # Secret Manager: VC_SUPABASE_KEY (service_role / secret key). Sin contraseña de Postgres.
    VC_SUPABASE_URL: str = ""
    VC_SUPABASE_KEY: str = ""

    # OpenAI. Secret Manager: VC_OPENAI_API_KEY
    VC_OPENAI_API_KEY: str = ""
    VC_OPENAI_REALTIME_MODEL: str = "gpt-realtime-2.1"
    # minimal | low | medium | high. "low" es lo recomendado por OpenAI para voz; más alto = más lento.
    VC_OPENAI_REALTIME_EFFORT: str = "low"
    # far_field (laptop o celular en la mesa) | near_field (audífonos) | "" (apagado)
    VC_OPENAI_NOISE_REDUCTION: str = "far_field"
    VC_OPENAI_TRANSCRIPTION_MODEL: str = "gpt-transcribe"
    VC_OPENAI_CHAT_MODEL: str = "gpt-5.6-sol"
    VC_OPENAI_IDLE_TIMEOUT_SECONDS: int = 600

    # Frases extra (CSV) que se descartan como transcripción "alucinada".
    VC_BLOCKED_TRANSCRIPTS: str = ""

    # Redis (RAG) por coach. Secret Manager: VC_REDIS_URL_<SYSTEM_KEY>
    VC_REDIS_URL: str = ""
    VC_REDIS_URL_NORMAS_POLICIALES: str = ""
    VC_REDIS_URL_SOPORTE_TECNICO: str = ""
    VC_REDIS_URL_COACH_COMERCIAL: str = ""
    VC_REDIS_URL_SOFT_SKILLS: str = ""

    # OCR de Unyon para PDFs escaneados del Knowledge. Secret Manager: VC_OCR_API_KEY
    VC_OCR_URL: str = ""
    VC_OCR_API_KEY: str = ""

    # CORE-UNYON: única fuente de prompts. Secret Manager: VC_CORE_UNYON_API_KEY
    VC_CORE_UNYON_API_URL: str = ""
    VC_CORE_UNYON_API_KEY: str = ""
    VC_CORE_UNYON_APP_KEY: str = "voice_coach"
    VC_CORE_UNYON_SERVICE_KEY: str = "coach"
    VC_CORE_UNYON_PROMPTS_TTL_SECONDS: int = 60

    # Correo de resumen de Althea. Secret Manager: VC_SMTP_PASSWORD
    VC_SMTP_HOST: str = "smtp.gmail.com"
    VC_SMTP_PORT: int = 587
    VC_SMTP_USER: str = ""
    VC_SMTP_PASSWORD: str = ""
    VC_SMTP_FROM_NAME: str = "Althea Soft Skills Coach"

    def redis_url_for(self, system_key: str | None) -> str:
        """URL de Redis del coach (VC_REDIS_URL_<SYSTEM_KEY>) o la general (VC_REDIS_URL)."""
        if system_key:
            url = getattr(self, f"VC_REDIS_URL_{system_key.upper()}", "")
            if url:
                return url
        return self.VC_REDIS_URL

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.VC_CORS_ORIGINS.split(",") if o.strip()] or ["*"]


settings = Settings()
