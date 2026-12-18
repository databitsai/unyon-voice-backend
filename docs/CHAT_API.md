# Chat API — Documentación para Frontend

Servicio de chat de texto en tiempo real vía WebSocket.  
Usa el mismo coach (prompt + RAG) que el servicio de voz, sin necesidad de micrófono ni audio.

---

## URLs

| Ambiente | WebSocket Chat |
|---|---|
| **Local** | `ws://localhost:8000/ws/chat` |
| **GCP DEV** | `wss://dev-voice-agent-history-213512909774.us-central1.run.app/ws/chat` |
| **GCP PROD** | `wss://voice-agent-history-213512909774.us-central1.run.app/ws/chat` |

---

## Conexión

```
ws[s]://<host>/ws/chat?system_key=<coach>&user_id=<uuid>
```

### Query params

| Parámetro | Requerido | Descripción |
|---|---|---|
| `system_key` | **Sí** | Identificador del coach en BD (`normas_policiales`, `soporte_tecnico`, `coach_comercial`, etc.) |
| `user_id` | No | UUID del usuario (`auth.users`). Si se incluye: guarda historial en BD y carga contexto de conversaciones anteriores. |

### Ejemplo

```js
const ws = new WebSocket(
  'wss://dev-voice-agent-history-213512909774.us-central1.run.app/ws/chat' +
  '?system_key=normas_policiales&user_id=8218d5bd-5c41-4980-960f-9e530c571489'
);
```

---

## Protocolo de mensajes

### Cliente → Servidor

#### Enviar mensaje de usuario
```json
{
  "type": "chat.message",
  "content": "¿Qué dice el protocolo de uso de fuerza?"
}
```

#### Cerrar sesión
```json
{
  "type": "session.close"
}
```

---

### Servidor → Cliente

Los mensajes llegan en este orden por cada turno de conversación:

#### 1. Al conectar — sesión creada
```json
{
  "type": "session.created",
  "session_id": "cfead226-625d-45e9-b027-a80db9cc59dd",
  "user_id": "8218d5bd-5c41-4980-960f-9e530c571489",
  "conversation_id": 42
}
```
> `conversation_id` es `null` si no se pasó `user_id` o no hay BD.

---

#### 2. El asistente empieza a responder
```json
{
  "type": "chat.start"
}
```
> Señal para mostrar indicador de "escribiendo..." y deshabilitar el input.

---

#### 3. Fragmento de texto (streaming)
```json
{
  "type": "chat.delta",
  "delta": "El protocolo de uso"
}
```
> Llega múltiples veces. Concatenar los `delta` para construir la respuesta en tiempo real.

---

#### 4. Respuesta completa
```json
{
  "type": "chat.done",
  "content": "El protocolo de uso de fuerza establece que..."
}
```
> La respuesta ya está guardada en BD. Habilitar el input nuevamente.

---

#### 5. RAG inyectado (opcional, informativo)
```json
{
  "type": "rag.context.injected",
  "query": "¿Qué dice el protocolo de uso de fuerza?",
  "context_length": 2840
}
```
> Se emite cuando se encontró contexto relevante en Redis. No requiere acción del frontend.

---

#### 6. Error
```json
{
  "type": "error",
  "error": "descripción del error"
}
```

---

## Flujo completo

```
Frontend                          Backend
   |                                 |
   |── WebSocket connect ──────────▶ |
   |◀─ session.created ─────────────|
   |                                 |
   |── chat.message ───────────────▶ |  (usuario escribe)
   |◀─ chat.start ──────────────────|  → mostrar "escribiendo..."
   |◀─ chat.delta ──────────────────|  → renderizar fragmento
   |◀─ chat.delta ──────────────────|
   |◀─ chat.delta ──────────────────|  (N veces)
   |◀─ chat.done ───────────────────|  → respuesta completa lista
   |                                 |
   |── chat.message ───────────────▶ |  (siguiente mensaje)
   |         ...                     |
```

---

## Implementación de referencia (JavaScript)

```js
class ChatClient {
  constructor(host, systemKey, userId = null) {
    const params = new URLSearchParams({ system_key: systemKey });
    if (userId) params.set('user_id', userId);
    this.ws = new WebSocket(`${host}/ws/chat?${params}`);
    this.buffer = '';
    this._bind();
  }

  _bind() {
    this.ws.onmessage = ({ data }) => {
      const msg = JSON.parse(data);
      switch (msg.type) {
        case 'session.created':
          console.log('Sesión lista. Conv ID:', msg.conversation_id);
          break;
        case 'chat.start':
          this.buffer = '';
          this.onTyping?.();            // mostrar indicador
          break;
        case 'chat.delta':
          this.buffer += msg.delta;
          this.onDelta?.(msg.delta, this.buffer);  // renderizar en tiempo real
          break;
        case 'chat.done':
          this.onMessage?.(msg.content);           // respuesta final
          break;
        case 'error':
          this.onError?.(msg.error);
          break;
      }
    };
  }

  send(text) {
    this.ws.send(JSON.stringify({ type: 'chat.message', content: text }));
  }

  close() {
    this.ws.send(JSON.stringify({ type: 'session.close' }));
    this.ws.close();
  }
}

// Uso
const chat = new ChatClient(
  'wss://dev-voice-agent-history-213512909774.us-central1.run.app',
  'normas_policiales',
  '8218d5bd-5c41-4980-960f-9e530c571489'
);

chat.onTyping  = ()         => showTypingIndicator();
chat.onDelta   = (d, full)  => renderStreamingText(full);
chat.onMessage = (content)  => finalizeMessage(content);
chat.onError   = (err)      => showError(err);

chat.send('¿Cuáles son los protocolos de detención?');
```

---

## Coaches disponibles

| `system_key` | Nombre |
|---|---|
| `normas_policiales` | Coach Althea — Normatividad Policial SSP Guadalupe |
| `soporte_tecnico` | Soporte Técnico |
| `coach_comercial` | Coach Comercial |
| `soft_skills` | Soft Skills |

---

## Notas importantes

- **Historial persistente**: si pasas `user_id`, cada mensaje se guarda en la tabla `conversations` / `messages` de Supabase y el coach recibe automáticamente el contexto de conversaciones anteriores.
- **Una respuesta a la vez**: el backend rechaza nuevos mensajes mientras está respondiendo. Esperar `chat.done` antes de enviar otro `chat.message`.
- **Modelo LLM**: `gpt-5.6-sol` (configurable vía `OPENAI_CHAT_MODEL` en GCP).
- **RAG activo**: el backend busca automáticamente en Redis documentos relevantes para cada mensaje antes de responder.
