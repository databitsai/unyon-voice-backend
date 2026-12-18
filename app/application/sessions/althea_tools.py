"""
Herramientas de Althea (modo guided). OpenAI Realtime las llama cuando el prompt lo indica.
Portado de SOFTSKILS/althea_tools.py. El front ya entiende sus eventos
(session.state_change y function.executed).
"""

import json
from datetime import datetime
from typing import Dict, Any, Optional

from app.infrastructure.email.althea_email import send_session_summary_email


# Definición de Tools para OpenAI Realtime API
ALTHEA_TOOLS = [
    {
        "type": "function",
        "name": "guardar_sesion_json",
        "description": "Guarda el reporte completo de la sesión en base de datos. Llamar SOLO en ESTADO 9, después del mensaje visible al usuario.",
        "parameters": {
            "type": "object",
            "properties": {
                "sesion_data": {
                    "type": "object",
                    "description": "JSON completo de la sesión según estructura ESTADO 9",
                    "properties": {
                        "usuario": {
                            "type": "object",
                            "properties": {
                                "nombre": {"type": "string"},
                                "correo": {"type": "string"},
                                "empresa": {"type": "string"},
                                "rol": {"type": "string"},
                                "anos_experiencia": {"type": "number"},
                                "cultura_score": {"type": "number"},
                                "tipo_cultura": {"type": "string"}
                            }
                        },
                        "sesion": {
                            "type": "object",
                            "properties": {
                                "competencia": {"type": "string"},
                                "subtema": {"type": "string"},
                                "diagnostico": {
                                    "type": "object",
                                    "properties": {
                                        "origen": {"type": "string"},
                                        "puntajes": {"type": "array", "items": {"type": "number"}},
                                        "promedio": {"type": "number"},
                                        "nivel": {"type": "string"},
                                        "fecha_original": {"type": "string"}
                                    }
                                }
                            }
                        },
                        "resultados": {
                            "type": "object",
                            "properties": {
                                "repaso_conceptos": {"type": "string"},
                                "reflexiones": {"type": "string"},
                                "feedback_contextual": {"type": "string"},
                                "fortalezas": {"type": "array", "items": {"type": "string"}},
                                "areas_mejora": {"type": "array", "items": {"type": "string"}},
                                "porcentaje_examen": {"type": "number"},
                                "tarea_transferencia": {"type": "string"},
                                "referencias_texto": {"type": "array", "items": {"type": "string"}},
                                "correo_enviado": {"type": "boolean"},
                                "motivo_sin_envio": {"type": "string"},
                                "estado": {"type": "string"}
                            }
                        },
                        "consentimiento": {"type": "boolean"},
                        "fuente_origen": {"type": "string"},
                        "timestamp": {"type": "string"}
                    }
                }
            },
            "required": ["sesion_data"]
        }
    },
    {
        "type": "function",
        "name": "enviar_correo_resumen",
        "description": "Envía resumen de sesión por correo al usuario. Llamar SOLO si se cumplen TODAS las condiciones de CORREO-001, DESPUÉS de guardar_sesion_json.",
        "parameters": {
            "type": "object",
            "properties": {
                "correo": {
                    "type": "string",
                    "description": "Correo electrónico del usuario"
                },
                "nombre": {
                    "type": "string",
                    "description": "Nombre completo del usuario (como se lo dijo durante la sesión)"
                },
                "resumen_sesion": {
                    "type": "object",
                    "description": "Objeto completo con usuario, sesion y resultados",
                    "properties": {
                        "usuario": {
                            "type": "object",
                            "description": "Datos del participante recopilados en ESTADO 2",
                            "properties": {
                                "nombre": {"type": "string", "description": "Nombre completo del usuario"},
                                "correo": {"type": "string", "description": "Email del usuario"},
                                "empresa": {"type": "string", "description": "Industria o empresa del usuario"},
                                "rol": {"type": "string", "description": "Rol o puesto del usuario"},
                                "tipo_cultura": {"type": "string", "description": "Tipo de cultura organizacional"}
                            }
                        },
                        "sesion": {
                            "type": "object",
                            "description": "Datos de la sesión de coaching",
                            "properties": {
                                "competencia": {"type": "string"},
                                "subtema": {"type": "string"},
                                "nivel_diagnostico": {"type": "string", "description": "Nivel identificado: Básico, Intermedio, Avanzado"},
                                "puntaje_diagnostico_pct": {"type": "string", "description": "Porcentaje de progreso ej: 75%"},
                                "que_aprendiste": {"type": "string", "description": "Resumen de lo aprendido hoy"}
                            }
                        },
                        "resultados": {
                            "type": "object",
                            "description": "Resultados y feedback de la sesión",
                            "properties": {
                                "fortalezas": {"type": "array", "items": {"type": "string"}},
                                "areas_mejora": {"type": "array", "items": {"type": "string"}},
                                "repaso_conceptos": {"type": "string", "description": "Key concepts revisados"},
                                "feedback_contextual": {"type": "string", "description": "Refuerzos y feedback del roleplay"},
                                "referencias_texto": {"type": "array", "items": {"type": "string"}, "description": "Recursos y referencias recomendadas"}
                            }
                        }
                    },
                    "required": ["usuario", "sesion", "resultados"]
                }
            },
            "required": ["correo", "nombre", "resumen_sesion"]
        }
    },
    {
        "type": "function",
        "name": "reportar_estado",
        "description": "Reporta el estado actual de la sesión al sistema. OBLIGATORIO: Llamar SIEMPRE al iniciar cada nuevo estado (1-9) para que el usuario vea su progreso.",
        "parameters": {
            "type": "object",
            "properties": {
                "estado": {
                    "type": "integer",
                    "description": "Número del estado actual (1-9)",
                    "enum": [1, 2, 3, 4, 5, 6, 7, 8, 9]
                },
                "nombre_estado": {
                    "type": "string",
                    "description": "Nombre descriptivo del estado",
                    "enum": [
                        "Bienvenida y Enfoque",
                        "Perfilamiento",
                        "Repaso de Conceptos Clave",
                        "Diagnóstico Situacional",
                        "Juego de Roles Interactivo",
                        "Feedback Formativo",
                        "Síntesis y Tarea",
                        "Evaluación Final",
                        "Reporte Final"
                    ]
                },
                "competencia": {
                    "type": "string",
                    "description": "Competencia elegida (si ya se conoce)"
                },
                "subtema": {
                    "type": "string",
                    "description": "Subtema elegido (si ya se conoce)"
                }
            },
            "required": ["estado", "nombre_estado"]
        }
    }
]


async def execute_tool(
    tool_name: str, 
    arguments: Dict[str, Any],
    db_instance=None,
    user_id: Optional[str] = None,
    session_id: Optional[str] = None
) -> Dict[str, Any]:
    """
    Ejecuta una tool de Althea y retorna el resultado.
    
    Args:
        tool_name: Nombre de la función a ejecutar
        arguments: Argumentos de la función
        db_instance: Instancia de Database para persistencia
        user_id: ID del usuario (UUID de Supabase)
        session_id: ID de la sesión de voz
        
    Returns:
        Dict con el resultado de la ejecución
    """
    
    if tool_name == "guardar_sesion_json":
        return await _handle_guardar_sesion(
            arguments.get("sesion_data", {}),
            db_instance,
            user_id,
            session_id
        )
    
    elif tool_name == "enviar_correo_resumen":
        return await _handle_enviar_correo(
            arguments.get("correo", ""),
            arguments.get("nombre", ""),
            arguments.get("resumen_sesion", {}),
            session_id
        )
    
    elif tool_name == "reportar_estado":
        return _handle_reportar_estado(
            arguments.get("estado", 1),
            arguments.get("nombre_estado", ""),
            arguments.get("competencia"),
            arguments.get("subtema")
        )
    
    else:
        return {
            "success": False,
            "error": f"Función desconocida: {tool_name}"
        }


async def _handle_guardar_sesion(
    sesion_data: Dict[str, Any],
    db_instance,
    user_id: Optional[str],
    session_id: Optional[str]
) -> Dict[str, Any]:
    """
    Guarda la sesión completa en la base de datos.
    """
    try:
        # Añadir metadata adicional
        sesion_data["_meta"] = {
            "user_id": user_id,
            "session_id": session_id,
            "saved_at": datetime.utcnow().isoformat()
        }
        
        # Asegurar timestamp
        if not sesion_data.get("timestamp"):
            sesion_data["timestamp"] = datetime.utcnow().isoformat()
        
        # Asegurar fuente_origen
        if not sesion_data.get("fuente_origen"):
            sesion_data["fuente_origen"] = "Althea Skills Coach"
        
        # Guardar en BD si hay conexión
        if db_instance and db_instance.is_connected():
            await db_instance.save_althea_session(
                user_id=user_id,
                session_id=session_id,
                sesion_data=sesion_data
            )
            print(f"[AltheaTools] Sesión guardada en BD para user_id={user_id}")
        else:
            # Log local si no hay BD
            print(f"[AltheaTools] Sesión guardada (sin BD): {json.dumps(sesion_data, ensure_ascii=False, indent=2)[:500]}...")
        
        return {
            "success": True,
            "message": "Sesión guardada correctamente",
            "session_id": session_id
        }
        
    except Exception as e:
        print(f"[AltheaTools] Error guardando sesión: {e}")
        return {
            "success": False,
            "error": str(e)
        }


async def _handle_enviar_correo(
    correo: str,
    nombre: str,
    resumen_sesion: Dict[str, Any],
    session_id: Optional[str] = None
) -> Dict[str, Any]:
    """
    Envía el resumen de sesión por correo.
    """
    try:
        if not correo or not correo.strip():
            return {
                "success": False,
                "error": "Correo no proporcionado"
            }
        
        if not nombre:
            nombre = "Usuario"
        
        # Enviar correo
        result = await send_session_summary_email(
            correo=correo.strip(),
            nombre=nombre,
            resumen_sesion=resumen_sesion,
            session_id=session_id
        )
        
        if result["success"]:
            print(f"[AltheaTools] Correo enviado a {correo}")
        else:
            print(f"[AltheaTools] Error enviando correo: {result['message']}")
        
        return result
        
    except Exception as e:
        print(f"[AltheaTools] Error en envío de correo: {e}")
        return {
            "success": False,
            "error": str(e)
        }


def _handle_reportar_estado(
    estado: int,
    nombre_estado: str,
    competencia: Optional[str] = None,
    subtema: Optional[str] = None
) -> Dict[str, Any]:
    """
    Procesa el reporte de estado de la sesión.
    Esta función es síncrona porque solo devuelve datos.
    El evento real al cliente se envía desde voice_session.py
    """
    # Mapeo de estados con información adicional
    ESTADOS_INFO = {
        1: {"nombre": "Bienvenida y Enfoque", "progreso": 11, "descripcion": "Selección de competencia"},
        2: {"nombre": "Perfilamiento", "progreso": 22, "descripcion": "Completando perfil"},
        3: {"nombre": "Repaso de Conceptos Clave", "progreso": 33, "descripcion": "Conceptos teóricos"},
        4: {"nombre": "Diagnóstico Situacional", "progreso": 44, "descripcion": "Evaluación inicial"},
        5: {"nombre": "Juego de Roles Interactivo", "progreso": 55, "descripcion": "Práctica guiada"},
        6: {"nombre": "Feedback Formativo", "progreso": 66, "descripcion": "Retroalimentación"},
        7: {"nombre": "Síntesis y Tarea", "progreso": 77, "descripcion": "Resumen y acción"},
        8: {"nombre": "Evaluación Final", "progreso": 88, "descripcion": "Medición de avance"},
        9: {"nombre": "Reporte Final", "progreso": 100, "descripcion": "Cierre de sesión"},
    }
    
    info = ESTADOS_INFO.get(estado, {"nombre": nombre_estado, "progreso": 0, "descripcion": ""})
    
    result = {
        "success": True,
        "estado": estado,
        "nombre_estado": info["nombre"],
        "progreso": info["progreso"],
        "descripcion": info["descripcion"],
        "total_estados": 9
    }
    
    if competencia:
        result["competencia"] = competencia
    if subtema:
        result["subtema"] = subtema
    
    print(f"[AltheaTools] 📊 Estado {estado}/9: {info['nombre']} ({info['progreso']}%)")
    
    return result


def tools_for(names) -> list:
    """Definiciones (formato Realtime) de las herramientas que usa el coach."""
    wanted = set(names or ())
    return [t for t in ALTHEA_TOOLS if t["name"] in wanted]


def to_chat_tools(realtime_tools: list) -> list:
    """Mismas herramientas en el formato de Chat Completions (para /ws/chat)."""
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("parameters", {"type": "object", "properties": {}}),
            },
        }
        for t in realtime_tools
    ]
