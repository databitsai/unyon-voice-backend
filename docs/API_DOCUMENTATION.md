# 📡 Documentación API WebSocket - Voice Backend

## Información para Integración Frontend

### URL de Conexión

```
# Local
ws://localhost:8000/ws

# GCP Cloud Run (ejemplo)
wss://voice-backend-xxxxx.run.app/ws
```

> **Nota**: En producción (GCP) usar `wss://` (WebSocket Secure)

---

## 🔄 Secuencia de Conexión

```
┌─────────────┐                          ┌─────────────┐
│   Frontend  │                          │   Backend   │
└──────┬──────┘                          └──────┬──────┘
       │                                        │
       │  1. WebSocket Connect                  │
       │ ────────────────────────────────────►  │
       │                                        │
       │  2. session.created {session_id}       │
       │ ◄────────────────────────────────────  │
       │                                        │
       │  3. session.start                      │
       │ ────────────────────────────────────►  │
       │                                        │
       │  4. session.ready                      │
       │ ◄────────────────────────────────────  │
       │                                        │
       │  5. audio.append {audio: base64}       │
       │ ────────────────────────────────────►  │ (repetir mientras
       │                                        │  el usuario habla)
       │                                        │
       │  6. user.speech.started                │
       │ ◄────────────────────────────────────  │
       │                                        │
       │  7. user.speech.stopped                │
       │ ◄────────────────────────────────────  │
       │                                        │
       │  8. user.transcript {transcript}       │
       │ ◄────────────────────────────────────  │
       │                                        │
       │  9. response.started                   │
       │ ◄────────────────────────────────────  │
       │                                        │
       │  10. audio.delta {delta: base64}       │
       │ ◄────────────────────────────────────  │ (múltiples chunks)
       │                                        │
       │  11. assistant.transcript.done         │
       │ ◄────────────────────────────────────  │
       │                                        │
       │  12. response.done                     │
       │ ◄────────────────────────────────────  │
       │                                        │
```

---

## 📤 Mensajes del Cliente → Servidor

### 1. Iniciar sesión con OpenAI
```json
{
  "type": "session.start"
}
```
> Enviar después de conectar para iniciar la conexión con OpenAI

### 2. Enviar audio del micrófono
```json
{
  "type": "audio.append",
  "audio": "<base64_pcm16_24khz>"
}
```
> Enviar continuamente mientras se captura audio del micrófono

### 3. Cancelar respuesta (interrupción manual)
```json
{
  "type": "response.cancel"
}
```
> Opcional: usar si quieres cancelar la respuesta manualmente

### 4. Cerrar sesión
```json
{
  "type": "session.close"
}
```

### 5. Configurar sesión (opcional)
```json
{
  "type": "session.configure",
  "config": {
    "instructions": "Eres un asistente personalizado...",
    "voice": "alloy",
    "turn_detection": {
      "type": "server_vad",
      "threshold": 0.5,
      "silence_duration_ms": 500
    }
  }
}
```

---

## 📥 Mensajes del Servidor → Cliente

### Conexión y Sesión

| Tipo | Descripción | Payload |
|------|-------------|---------|
| `session.created` | Sesión WebSocket creada | `{session_id: string}` |
| `session.ready` | Listo para recibir audio | `{state: "ready"}` |
| `session.idle` | Conexión OpenAI pausada por inactividad | `{message: string}` |
| `session.closed` | Sesión cerrada | `{session_id: string}` |

### Detección de Voz (VAD)

| Tipo | Descripción | Acción recomendada |
|------|-------------|-------------------|
| `user.speech.started` | Usuario comenzó a hablar | **⚡ DETENER reproducción de audio** |
| `user.speech.stopped` | Usuario dejó de hablar | Mostrar "Procesando..." |

### Transcripciones

| Tipo | Descripción | Payload |
|------|-------------|---------|
| `user.transcript` | Transcripción del usuario | `{transcript: string}` |
| `user.transcript.ignored` | Transcripción descartada por filtro | `{reason: "blocked_phrase", transcript: string}` |
| `assistant.transcript.delta` | Transcripción parcial del asistente | `{delta: string}` |
| `assistant.transcript.done` | Transcripción completa del asistente | `{transcript: string}` |

### Respuesta de Audio

| Tipo | Descripción | Payload |
|------|-------------|---------|
| `response.started` | Asistente comenzó a responder | `{response_id: string}` |
| `audio.delta` | Chunk de audio del asistente | `{delta: "<base64>"}` |
| `audio.done` | Audio de respuesta completo | `{}` |
| `response.done` | Respuesta completa | `{state: "ready"}` |
| `response.interrupted` | Respuesta interrumpida | `{reason: "user_speech_detected"}` |

### Errores

| Tipo | Descripción | Payload |
|------|-------------|---------|
| `error` | Error general | `{error: {message: string}}` |

---

## 🎤 Formato de Audio

### Entrada (micrófono → servidor)
- **Formato**: PCM 16-bit signed, little-endian
- **Sample rate**: 24000 Hz
- **Canales**: 1 (mono)
- **Codificación**: Base64

### Salida (servidor → altavoz)
- **Formato**: PCM 16-bit signed, little-endian
- **Sample rate**: 24000 Hz
- **Canales**: 1 (mono)
- **Codificación**: Base64

---

## 💻 Código de Ejemplo (JavaScript)

### Captura de Audio del Micrófono
```javascript
// Crear contexto de audio a 24kHz
const audioContext = new AudioContext({ sampleRate: 24000 });

// Obtener acceso al micrófono
const stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, sampleRate: 24000 }
});

// Crear procesador
const source = audioContext.createMediaStreamSource(stream);
const processor = audioContext.createScriptProcessor(4096, 1, 1);

processor.onaudioprocess = (e) => {
    const input = e.inputBuffer.getChannelData(0);
    
    // Convertir Float32 a PCM16
    const pcm16 = new Int16Array(input.length);
    for (let i = 0; i < input.length; i++) {
        pcm16[i] = Math.max(-32768, Math.min(32767, input[i] * 32768));
    }
    
    // Convertir a Base64
    const base64 = btoa(String.fromCharCode(...new Uint8Array(pcm16.buffer)));
    
    // Enviar al servidor
    ws.send(JSON.stringify({ type: 'audio.append', audio: base64 }));
};

source.connect(processor);
processor.connect(audioContext.destination);
```

### Reproducción de Audio Recibido
```javascript
let audioQueue = [];
let isPlaying = false;
let currentSource = null;

function playAudio(base64) {
    // Decodificar Base64 a PCM16
    const binary = atob(base64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) {
        bytes[i] = binary.charCodeAt(i);
    }
    
    // Convertir PCM16 a Float32
    const pcm16 = new Int16Array(bytes.buffer);
    const float32 = new Float32Array(pcm16.length);
    for (let i = 0; i < pcm16.length; i++) {
        float32[i] = pcm16[i] / 32768;
    }
    
    audioQueue.push(float32);
    if (!isPlaying) playNext();
}

function playNext() {
    if (audioQueue.length === 0) {
        isPlaying = false;
        currentSource = null;
        return;
    }
    
    isPlaying = true;
    const data = audioQueue.shift();
    
    const buffer = audioContext.createBuffer(1, data.length, 24000);
    buffer.getChannelData(0).set(data);
    
    const source = audioContext.createBufferSource();
    source.buffer = buffer;
    source.connect(audioContext.destination);
    source.onended = playNext;
    source.start();
    
    currentSource = source;
}

// ⚡ IMPORTANTE: Detener audio cuando el usuario habla
function stopAudioPlayback() {
    audioQueue = [];
    isPlaying = false;
    if (currentSource) {
        try { currentSource.stop(); } catch(e) {}
        currentSource = null;
    }
}
```

### Manejo de Eventos WebSocket
```javascript
ws.onmessage = (event) => {
    const data = JSON.parse(event.data);
    
    switch(data.type) {
        case 'session.ready':
            // Habilitar botón de micrófono
            break;
            
        case 'user.speech.started':
            // ⚡ CRÍTICO: Detener audio del asistente
            stopAudioPlayback();
            break;
            
        case 'user.transcript':
            // Mostrar lo que dijo el usuario
            console.log('Usuario:', data.transcript);
            break;
            
        case 'audio.delta':
            // Reproducir chunk de audio
            playAudio(data.delta);
            break;
            
        case 'assistant.transcript.done':
            // Mostrar respuesta del asistente
            console.log('Asistente:', data.transcript);
            break;
            
        case 'response.interrupted':
            // Respuesta fue interrumpida
            stopAudioPlayback();
            break;
            
        case 'error':
            console.error('Error:', data.error);
            break;
    }
};
```

---

## 🚀 Despliegue

Se despliega solo con GitHub Actions (ver `README.md` y `.github/workflows/deploy.yml`).

---

## ⚠️ Consideraciones Importantes

1. **Interrupción**: Cuando llegue `user.speech.started`, **SIEMPRE** detener la reproducción de audio inmediatamente.

2. **HTTPS/WSS**: En producción usar `wss://` (WebSocket Secure).

3. **Permisos**: El navegador requiere permiso de micrófono (HTTPS obligatorio en producción).

4. **Sample Rate**: Siempre usar 24000 Hz para compatibilidad con OpenAI.

5. **Buffer Size**: 4096 samples es un buen balance entre latencia y eficiencia.
