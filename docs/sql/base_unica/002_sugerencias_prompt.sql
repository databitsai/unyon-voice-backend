-- ══════════════════════════════════════════════════════════════════════════
--  Bandeja de sugerencias de prompt (solo super usuario)
--
--  Cada semana el backend lee el 👍👎 de cada coach (coach_response_feedback),
--  lo resume y propone cambios al prompt de CORE-UNYON. El texto queda aquí para
--  pasárselo a Claude; nada cambia el prompt solo.
--
--  Ejecutar UNA vez en el SQL Editor del Supabase de los usuarios. Es idempotente.
-- ══════════════════════════════════════════════════════════════════════════

create table if not exists public.coach_prompt_suggestions (
  id              bigserial primary key,
  coach_id        text not null,                 -- normas_policiales (Central), soft_skills (Althea)
  kind            text not null default 'weekly' check (kind in ('weekly', 'manual')),
  period_start    timestamptz not null,
  period_end      timestamptz not null,
  feedback_total  integer not null default 0,
  dislikes        integer not null default 0,
  prompt_version  text,                          -- versión del prompt de CORE que se revisó
  content         text not null,                 -- texto para pasárselo a Claude
  created_by      text,                          -- correo si se generó a mano; null si fue la semanal
  created_at      timestamptz not null default now()
);

create index if not exists idx_coach_prompt_suggestions_coach
  on public.coach_prompt_suggestions (coach_id, created_at desc);

-- Una sola sugerencia semanal por coach y día, aunque haya varias instancias del backend.
create unique index if not exists uq_coach_prompt_suggestions_weekly
  on public.coach_prompt_suggestions (coach_id, ((period_end at time zone 'UTC')::date))
  where kind = 'weekly';

-- Solo el backend (llave de servicio) entra; nadie la lee desde el navegador.
alter table public.coach_prompt_suggestions enable row level security;
