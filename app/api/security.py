"""Quién llama: token de Supabase (Authorization: Bearer) verificado contra Supabase Auth.

Roles, con el mismo criterio que el frontend:
  - admin: user_metadata.role 'admin'/'administrador', o user_roles.global_role 'admin'/'super_admin',
    o is_super_admin.
  - auditor: user_metadata.role 'auditor' (los admin también auditan).
  - super usuario: user_roles.global_role 'super_admin', is_super_admin, o su correo en
    VC_SUPER_USER_EMAILS. Es el único que ve la bandeja de sugerencias de prompt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from fastapi import Depends, Header, HTTPException, WebSocket

from app.config.settings import settings
from app.infrastructure.database.supabase_db import db

ADMIN_METADATA_ROLES = {"admin", "administrador"}
ADMIN_GLOBAL_ROLES = {"admin", "super_admin"}


@dataclass
class CurrentUser:
    id: str
    email: str
    metadata_role: str = ""
    global_role: str = ""
    is_super_admin: bool = False
    coaches: list = field(default_factory=list)

    @property
    def is_admin(self) -> bool:
        return (
            self.metadata_role in ADMIN_METADATA_ROLES
            or self.global_role in ADMIN_GLOBAL_ROLES
            or self.is_super_admin
        )

    @property
    def is_super_user(self) -> bool:
        listed = {e.strip().lower() for e in settings.VC_SUPER_USER_EMAILS.split(",") if e.strip()}
        return self.global_role == "super_admin" or self.is_super_admin or self.email.lower() in listed

    @property
    def is_auditor(self) -> bool:
        return self.is_admin or self.metadata_role == "auditor"


def _bearer(authorization: Optional[str]) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Falta el token de sesión")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Falta el token de sesión")
    return token


async def _global_role(user_id: str) -> str:
    try:
        res = await db.client.table("user_roles").select("global_role").eq("user_id", user_id).limit(1).execute()
        return (res.data[0].get("global_role") or "") if res.data else ""
    except Exception:  # noqa: BLE001  (la tabla puede no existir)
        return ""


async def verify_token(token: str):
    """Usuario de Supabase dueño del token, o None si es inválido o venció."""
    if not token or not db.client:
        return None
    try:
        res = await db.client.auth.get_user(token)
        return res.user if res else None
    except Exception:  # noqa: BLE001
        return None


async def get_session_user_id(authorization: Optional[str] = Header(default=None)) -> str:
    """Solo la identidad (sin consultar roles), para rutas donde cada quien ve lo suyo."""
    token = _bearer(authorization)
    if not db.client:
        raise HTTPException(status_code=503, detail="Base de datos no disponible")
    user = await verify_token(token)
    if not user:
        raise HTTPException(status_code=401, detail="Sesión inválida o vencida")
    return str(user.id)


# Los navegadores no pueden mandar Authorization en un WebSocket. El token viaja como
# subprotocolo: new WebSocket(url, ["unyon-auth", <token>]), así no queda en la URL ni en los logs.
WS_AUTH_PROTOCOL = "unyon-auth"


def websocket_token(websocket: WebSocket) -> str:
    offered = list(websocket.scope.get("subprotocols") or [])
    if len(offered) == 2 and offered[0] == WS_AUTH_PROTOCOL:
        return offered[1]
    return ""


async def get_current_user(authorization: Optional[str] = Header(default=None)) -> CurrentUser:
    token = _bearer(authorization)
    if not db.client:
        raise HTTPException(status_code=503, detail="Base de datos no disponible")
    user = await verify_token(token)
    if not user or not user.email:
        raise HTTPException(status_code=401, detail="Sesión inválida o vencida")
    meta = user.user_metadata or {}
    return CurrentUser(
        id=user.id,
        email=user.email,
        metadata_role=str(meta.get("role") or "").lower(),
        global_role=(await _global_role(user.id)).lower(),
        is_super_admin=bool(getattr(user, "is_super_admin", False)),
        coaches=list(meta.get("coaches") or []),
    )


async def require_admin(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Solo administradores")
    return user


async def require_super_user(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if not user.is_super_user:
        raise HTTPException(status_code=403, detail="Solo el super usuario")
    return user


async def require_auditor(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if not user.is_auditor:
        raise HTTPException(status_code=403, detail="Solo auditores o administradores")
    return user
