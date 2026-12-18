"""
Email Service para Althea Soft Skills Coach
Envío de correos usando SMTP (Gmail/Google Workspace)
"""

import asyncio
import html as html_lib
import os
import smtplib
import ssl
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import Dict, Any
from datetime import datetime


from app.config.settings import settings

# Configuración SMTP (Secret Manager: VC_SMTP_PASSWORD). Sin valores por defecto para secretos.
SMTP_HOST = settings.VC_SMTP_HOST
SMTP_PORT = settings.VC_SMTP_PORT
SMTP_USER = settings.VC_SMTP_USER
SMTP_PASSWORD = settings.VC_SMTP_PASSWORD
SMTP_FROM_NAME = settings.VC_SMTP_FROM_NAME


def _format_list_to_html(items) -> str:
    """Convierte lista o string a formato legible para HTML (texto escapado)"""
    if isinstance(items, list):
        return "<br>".join([f"• {_esc(item)}" for item in items]) if items else "No registrado"
    return _esc(items) if items else "No registrado"


def _esc(value) -> str:
    return html_lib.escape(str(value)) if value is not None else ""


def _build_html_email(nombre: str, resumen: Dict[str, Any], session_id: str = None) -> str:
    """Construye el HTML del correo con el resumen de sesión usando template"""
    
    # Extraer datos del usuario
    usuario = resumen.get("usuario", {})
    sesion = resumen.get("sesion", {})
    resultados = resumen.get("resultados", {})
    
    # Datos del participante
    nombre_usuario = _esc(usuario.get("nombre", nombre) or nombre)
    correo_usuario = _esc(usuario.get("correo", "No especificado"))
    empresa = _esc(usuario.get("empresa", "No especificada"))
    rol = _esc(usuario.get("rol", "No especificado"))
    tipo_cultura = _esc(usuario.get("tipo_cultura", "No especificada"))
    
    # Datos de la sesión
    competencia = _esc(sesion.get("competencia", resumen.get("competencia", "No especificada")))
    subtema = _esc(sesion.get("subtema", resumen.get("subtema", "No especificado")))
    nivel_diagnostico = _esc(sesion.get("nivel_diagnostico", "No evaluado"))
    puntaje_diagnostico_pct = _esc(sesion.get("puntaje_diagnostico_pct", resumen.get("porcentaje_examen", "0%")))
    que_aprendiste = _esc(sesion.get("que_aprendiste", ""))
    
    # Resultados
    fortalezas = _format_list_to_html(resultados.get("fortalezas", resumen.get("fortalezas", [])))
    areas_mejora = _format_list_to_html(resultados.get("areas_mejora", resumen.get("areas_mejora", [])))
    repaso_conceptos = _esc(resultados.get("repaso_conceptos", resumen.get("repaso_conceptos", "No registrado")))
    feedback_contextual = _esc(resultados.get("feedback_contextual", resumen.get("feedback_contextual", "No registrado")))
    referencias_texto = _format_list_to_html(resultados.get("referencias_texto", resumen.get("referencias_texto", [])))
    
    # Metadata
    fecha = datetime.now().strftime("%d/%m/%Y %H:%M")
    sid = session_id or "N/A"
    
    # Intentar cargar template externo, si falla usar inline
    template_path = os.path.join(os.path.dirname(__file__), "althea_summary.html")
    
    try:
        with open(template_path, "r", encoding="utf-8") as f:
            html_template = f.read()
        
        html = html_template.format(
            nombre=nombre_usuario,
            correo=correo_usuario,
            empresa=empresa,
            rol=rol,
            tipo_cultura=tipo_cultura,
            competencia=competencia,
            subtema=subtema,
            nivel_diagnostico=nivel_diagnostico,
            puntaje_diagnostico_pct=puntaje_diagnostico_pct,
            que_aprendiste=que_aprendiste,
            fortalezas=fortalezas,
            areas_mejora=areas_mejora,
            repaso_conceptos=repaso_conceptos,
            feedback_contextual=feedback_contextual,
            referencias_texto=referencias_texto,
            fecha=fecha,
            session_id=sid
        )
    except Exception as e:
        print(f"[EmailService] Error cargando template, usando fallback: {e}")
        # Fallback inline template
        html = f"""
<!DOCTYPE html>
<html lang="es">
<head><meta charset="UTF-8"><title>Resumen - Coach Althea</title></head>
<body style="font-family: Arial, sans-serif; padding: 20px; max-width: 600px; margin: auto;">
<h1 style="color: #667eea;">📋 RESUMEN DE SESIÓN – COACH ALTHEA</h1>

<h3>👤 DATOS DEL PARTICIPANTE</h3>
<p>Nombre: {nombre_usuario}<br>
Correo: {correo_usuario}<br>
Industria o Empresa: {empresa}<br>
Rol: {rol}<br>
Cultura: {tipo_cultura}</p>

<h3>🧠 HABILIDAD TRABAJADA</h3>
<p>Habilidad: {competencia}<br>
SubTema: {subtema}<br>
Nivel actual: {nivel_diagnostico}<br>
Progreso: {puntaje_diagnostico_pct}<br>
Que aprendiste hoy: {que_aprendiste}</p>

<h3>💪 FORTALEZAS</h3>
<p>{fortalezas}</p>

<h3>📉 ÁREAS DE MEJORA</h3>
<p>{areas_mejora}</p>

<h3>🧩 KEY CONCEPT REVIEW</h3>
<p>{repaso_conceptos}</p>

<h3>💪 REFUERZOS</h3>
<p>{feedback_contextual}</p>

<h3>🔗 RECURSOS CLAVE</h3>
<p>{referencias_texto}</p>

<p>📅 Fecha: {fecha}<br>Session ID: {sid}</p>
<p><small>Enviado automáticamente por Coach Althea</small></p>
</body>
</html>
"""
    return html


def _build_text_email(nombre: str, resumen: Dict[str, Any], session_id: str = None) -> str:
    """Construye versión texto plano del correo"""
    
    # Extraer datos del usuario
    usuario = resumen.get("usuario", {})
    sesion = resumen.get("sesion", {})
    resultados = resumen.get("resultados", {})
    
    # Datos del participante
    nombre_usuario = usuario.get("nombre", nombre) or nombre
    correo_usuario = usuario.get("correo", "No especificado")
    empresa = usuario.get("empresa", "No especificada")
    rol = usuario.get("rol", "No especificado")
    tipo_cultura = usuario.get("tipo_cultura", "No especificada")
    
    # Datos de la sesión
    competencia = sesion.get("competencia", resumen.get("competencia", "No especificada"))
    subtema = sesion.get("subtema", resumen.get("subtema", "No especificado"))
    nivel_diagnostico = sesion.get("nivel_diagnostico", "No evaluado")
    puntaje_diagnostico_pct = sesion.get("puntaje_diagnostico_pct", resumen.get("porcentaje_examen", "0%"))
    que_aprendiste = sesion.get("que_aprendiste", "")
    
    # Resultados - formato texto
    def format_list(items):
        if isinstance(items, list):
            return "\n".join([f"  • {item}" for item in items]) if items else "  • No registrado"
        return f"  {items}" if items else "  • No registrado"
    
    fortalezas = format_list(resultados.get("fortalezas", resumen.get("fortalezas", [])))
    areas_mejora = format_list(resultados.get("areas_mejora", resumen.get("areas_mejora", [])))
    repaso_conceptos = resultados.get("repaso_conceptos", resumen.get("repaso_conceptos", "No registrado"))
    feedback_contextual = resultados.get("feedback_contextual", resumen.get("feedback_contextual", "No registrado"))
    referencias_texto = format_list(resultados.get("referencias_texto", resumen.get("referencias_texto", [])))
    
    fecha = datetime.now().strftime("%d/%m/%Y %H:%M")
    sid = session_id or "N/A"
    
    text = f"""
📋 RESUMEN DE SESIÓN – COACH ALTHEA
===================================

👤 DATOS DEL PARTICIPANTE
-------------------------
Nombre: {nombre_usuario}
Correo: {correo_usuario}
Industria o Empresa: {empresa}
Rol: {rol}
Cultura: {tipo_cultura}

🧠 HABILIDAD TRABAJADA
----------------------
Habilidad: {competencia}
SubTema: {subtema}
Nivel actual: {nivel_diagnostico}
Progreso: {puntaje_diagnostico_pct}
Que aprendiste hoy: {que_aprendiste}

💪 FORTALEZAS
-------------
{fortalezas}

📉 ÁREAS DE MEJORA
------------------
{areas_mejora}

🧩 KEY CONCEPT REVIEW
---------------------
{repaso_conceptos}

💪 REFUERZOS
------------
{feedback_contextual}

🔗 RECURSOS CLAVE
-----------------
{referencias_texto}

📅 Fecha: {fecha}
Session ID: {sid}

---
Enviado automáticamente por Coach Althea
Aviso de Privacidad: https://sites.google.com/view/althea-politica-privacidad
"""
    return text


async def send_session_summary_email(
    correo: str,
    nombre: str,
    resumen_sesion: Dict[str, Any],
    session_id: str = None
) -> Dict[str, Any]:
    """
    Envía el resumen de sesión por correo al usuario.
    
    Args:
        correo: Email del destinatario
        nombre: Nombre del usuario
        resumen_sesion: Objeto con los resultados de la sesión
        session_id: ID de la sesión (opcional)
        
    Returns:
        Dict con success (bool) y message (str)
    """
    if not correo or not correo.strip():
        return {"success": False, "message": "Correo no proporcionado"}
    
    if not SMTP_USER or not SMTP_PASSWORD:
        return {"success": False, "message": "Credenciales SMTP no configuradas"}
    
    try:
        # Extraer competencia del nuevo formato o legacy
        sesion = resumen_sesion.get("sesion", {})
        competencia = sesion.get("competencia", resumen_sesion.get("competencia", "Sesión"))
        
        # Crear mensaje
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"Tu Resumen de Coaching - {str(competencia).splitlines()[0][:120] if competencia else 'Sesión'}"
        msg["From"] = f"{SMTP_FROM_NAME} <{SMTP_USER}>"
        msg["To"] = correo
        
        # Agregar versiones texto y HTML
        text_content = _build_text_email(nombre, resumen_sesion, session_id)
        html_content = _build_html_email(nombre, resumen_sesion, session_id)
        
        msg.attach(MIMEText(text_content, "plain", "utf-8"))
        msg.attach(MIMEText(html_content, "html", "utf-8"))
        
        # Enviar
        context = ssl.create_default_context()
        
        def _send() -> None:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(SMTP_USER, SMTP_PASSWORD)
                server.sendmail(SMTP_USER, correo, msg.as_string())

        # smtplib es bloqueante: se manda en un hilo para no frenar las sesiones de voz.
        await asyncio.to_thread(_send)
        
        print(f"[EmailService] Correo enviado exitosamente a {correo}")
        return {"success": True, "message": "Correo enviado exitosamente"}
        
    except smtplib.SMTPAuthenticationError as e:
        print(f"[EmailService] Error de autenticación SMTP: {e}")
        return {"success": False, "message": "Error de autenticación con el servidor de correo"}
    except smtplib.SMTPException as e:
        print(f"[EmailService] Error SMTP: {e}")
        return {"success": False, "message": f"Error enviando correo: {str(e)}"}
    except Exception as e:
        print(f"[EmailService] Error inesperado: {e}")
        return {"success": False, "message": f"Error inesperado: {str(e)}"}
