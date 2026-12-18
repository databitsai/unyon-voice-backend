-- ══════════════════════════════════════════════════════════════════════════
--  Base única (el Supabase donde están los usuarios) · tablas del backend de voz
--
--  - conversations / messages : historial de cada sesión (voz y chat), por coach
--  - althea_sessions          : reporte final de cada sesión de Althea (paso 9)
--
--  Ejecutar UNA vez en el SQL Editor de ese Supabase (producción). Es idempotente:
--  si las tablas ya existen (base anterior del coach), solo agrega lo que falta.
--  Los prompts ya NO viven aquí: están en CORE-UNYON (app voice_coach).
-- ══════════════════════════════════════════════════════════════════════════

-- 1. Conversaciones ----------------------------------------------------------
create table if not exists public.conversations (
  id          serial primary key,
  user_id     text not null,                 -- auth.users.id
  session_id  varchar(255) unique,           -- id de la sesión WebSocket
  title       varchar(255),
  coach_key   text,                          -- normas_policiales (Central), soft_skills (Althea)…
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now()
);
alter table public.conversations add column if not exists coach_key text;

-- Si la tabla venía de la base anterior (columna coach_id → tabla coach), copia el coach.
do $backfill$
begin
  if to_regclass('public.coach') is not null and exists (
       select 1 from information_schema.columns
        where table_schema = 'public' and table_name = 'conversations' and column_name = 'coach_id') then
    execute 'update public.conversations c set coach_key = co.system_key
               from public.coach co
              where c.coach_key is null and c.coach_id = co.id';
  end if;
end $backfill$;

create index if not exists idx_conversations_user_coach
  on public.conversations (user_id, coach_key, updated_at desc);

-- 2. Mensajes ----------------------------------------------------------------
create table if not exists public.messages (
  id                serial primary key,
  conversation_id   integer not null references public.conversations (id) on delete cascade,
  role              varchar(20) not null,     -- 'user' | 'assistant'
  content           text not null,
  audio_duration_ms integer,
  created_at        timestamptz not null default now()
);
create index if not exists idx_messages_conversation_id on public.messages (conversation_id, created_at);

-- updated_at automático
create or replace function public.vc_touch_updated_at() returns trigger
language plpgsql as $fn$
begin
  new.updated_at = now();
  return new;
end $fn$;

drop trigger if exists trg_conversations_updated_at on public.conversations;
create trigger trg_conversations_updated_at before update on public.conversations
  for each row execute function public.vc_touch_updated_at();

-- 3. Sesiones de Althea ------------------------------------------------------
create table if not exists public.althea_sessions (
  id                   bigserial primary key,
  user_id              uuid references auth.users (id) on delete set null,
  session_id           varchar(255),
  competencia          varchar(255),
  subtema              varchar(255),
  diagnostico_nivel    varchar(50),            -- Bajo / Medio / Alto
  diagnostico_promedio numeric(3, 2),          -- 1.00 – 5.00
  estado               varchar(100),           -- Finalizado / Finalizado-Parcial / …
  porcentaje_examen    integer default 0,
  correo_enviado       boolean default false,
  consentimiento       boolean default false,
  sesion_data          jsonb not null,         -- JSON completo del paso 9
  created_at           timestamptz not null default now(),
  updated_at           timestamptz not null default now()
);
create index if not exists idx_althea_sessions_user on public.althea_sessions (user_id, created_at desc);
create index if not exists idx_althea_sessions_competencia on public.althea_sessions (competencia, subtema);

drop trigger if exists trg_althea_sessions_updated_at on public.althea_sessions;
create trigger trg_althea_sessions_updated_at before update on public.althea_sessions
  for each row execute function public.vc_touch_updated_at();

-- 4. Seguridad ---------------------------------------------------------------
-- Solo el backend (conexión directa a Postgres) lee y escribe estas tablas.
-- Con RLS encendido y sin políticas, nadie puede leerlas desde el navegador.
alter table public.conversations   enable row level security;
alter table public.messages        enable row level security;
alter table public.althea_sessions enable row level security;

-- Verificación: debe listar las 3 tablas.
select table_name from information_schema.tables
 where table_schema = 'public' and table_name in ('conversations', 'messages', 'althea_sessions')
 order by 1;
