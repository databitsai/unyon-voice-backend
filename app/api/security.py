"""Quién llama: token de Supabase (Authorization: Bearer) verificado contra Supabase Auth.

Roles, con el mismo criterio que el frontend:
  - admin: user_metadata.role 'admin'/'administrador', o user_roles.global_role 'admin'/'super_admin',
    o is_super_admin.
  - auditor: user_metadata.role 'auditor' (los admin también auditan).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from fastapi import Depends, Header, HTTPException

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


async def get_current_user(authorization: Optional[str] = Header(default=None)) -> CurrentUser:
    token = _bearer(authorization)
    if not db.client:
        raise HTTPException(status_code=503, detail="Base de datos no disponible")
    try:
        res = await db.client.auth.get_user(token)
        user = res.user if res else None
    except Exception:  # noqa: BLE001
        user = None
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


async def require_auditor(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if not user.is_auditor:
        raise HTTPException(status_code=403, detail="Solo auditores o administradores")
    return user
