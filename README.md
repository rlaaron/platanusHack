# Puente — Accesibilidad Auditiva y Movilidad con Meta Ray-Ban Gen 2

Este repositorio contiene la arquitectura completa de **Puente**, una plataforma modular de accesibilidad auditiva en tiempo real para personas con discapacidad visual en México y América Latina, desarrollada en el marco de la Hackathon Platanus (reto "Crear Interfaces").

---

## 🎯 Problema y Población Beneficiada

### El Problema
Las personas con ceguera o baja visión se enfrentan constantemente a la **ansiedad espacial** y la pérdida de **agencia** en entornos cotidianos y dinámicos (cruzar calles, navegar pasillos de supermercados, inspeccionar etiquetas de productos). 
*   **Asistencia tradicional intrusiva:** La mayoría de las soluciones de IA actuales asumen un rol paternalista, dictando instrucciones imperativas como *"Detente"* o *"Cruza ahora"*, lo cual incrementa el estrés y anula la autonomía.
*   **El Efecto Nocebo:** Aludir a métricas fisiológicas de pánico (ej. *"Tu frecuencia cardíaca es de 140 bpm"*) de forma directa en momentos de crisis agrava el pánico del usuario en lugar de contenerlo.
*   **Latencias Críticas:** La latencia acumulada (captura -> red -> LLM -> síntesis -> reproducción) genera silencios prolongados e incómodos de 3 a 5 segundos, haciendo que el usuario se sienta desconectado de la app.

### El Objetivo
**Puente** busca devolver la **independencia y la seguridad psicológica** al usuario. Funciona como un **Guía Vidente Virtual (Sighted Guide)** que describe el entorno físico de forma puramente descriptiva, objetiva e instrumental (referencias egocéntricas paso a paso y posición de reloj, ej: *"A tu izquierda a 3 pasos, un bote de basura"*), dejando la toma de decisiones enteramente en manos del usuario.

---

## 🔬 Estado del Arte

La investigación clínica y las discusiones en comunidades de accesibilidad (`r/Blind` en Reddit) muestran que:
1.  **Fundamento Clínico (CBT):** Las intervenciones basadas en Terapia Cognitivo Conductual (CBT) deben reestructurar los pensamientos catastrofistas a través de ejercicios de enraizamiento (*grounding*) sensoriales, sin alarmar médicamente.
2.  **Disrupción de Meta Ray-Ban:** Aunque no fueron diseñadas como dispositivos médicos, su formato discreto (sin estigma social de portar equipos de discapacidad), su POV de cámara al nivel de la frente y su audio de oído libre las convierten en el hardware de accesibilidad más natural y disruptivo del mercado.
3.  **Seguridad y Soporte:** Contar con un canal "siempre activo" que pueda alertar a contactos de emergencia o servicios de triage en segundo plano aporta una red de contención psicológica que reduce drásticamente el aislamiento social.

---

## 🏗️ Estructura del MonoRepo

El repositorio se organiza de forma modular con los siguientes componentes principales:

*   **[platanus-ios-working/](file:///Users/aaron/dev/platanusHack/platanus-ios-working/)**: La aplicación nativa de iOS escrita en **Swift / SwiftUI**. Utiliza el SDK de Meta **MWDAT (Wearable Data Access Technology)** para capturar el flujo de video en tiempo real de las gafas Ray-Ban y rutear el audio del micrófono y altavoces mediante perfiles Bluetooth (HFP y A2DP).
*   **[nativeGlassesBridge/](file:///Users/aaron/dev/platanusHack/nativeGlassesBridge/)**: Servidor local de desarrollo (Puente de red) escrito en **Python/FastAPI** que corre en la Mac del desarrollador. Expone la API que consume la app de iOS (`/fusion/describe`, `/agents/platform`, `/transcribe-token`, `/health`) e interactúa con el backend de IA y servicios en la nube.
*   **[glassesWatch/](file:///Users/aaron/dev/platanusHack/glassesWatch/)**: Especificaciones técnicas del sistema y definiciones de prompts. Contiene la subcarpeta `system_prompts/` con las directrices de los agentes de LangGraph.
*   **[meta-rayban-sdk-docs/](file:///Users/aaron/dev/platanusHack/meta-rayban-sdk-docs/)**: Documentación técnica, guías oficiales e integraciones del SDK de Meta Ray-Ban (MWDAT) para iOS y Android.
*   **[breach/](file:///Users/aaron/dev/platanusHack/breach/)**: Contiene roadmaps de producto, análisis de hardware de Gen 2, comparación con Clicky e investigación sobre accesibilidad en LATAM.
*   **[myeyescantalk/](file:///Users/aaron/dev/platanusHack/myeyescantalk/)** & **[eyesstreelighttalk/](file:///Users/aaron/dev/platanusHack/eyesstreelighttalk/)**: Proyectos experimentales y código de la fase 1 (Ollama, Electron, control por voz local en la Mac).
*   **[planned/](file:///Users/aaron/dev/platanusHack/planned/)**: Borradores y notas de planeación inicial del hackathon.

---

## 🤖 Arquitectura del Enjambre de Agentes (LangGraph Swarm)

El backend de Puente ejecuta una arquitectura de enjambre compuesta por **9 agentes especializados** coordinados a través de **LangGraph** para segmentar la carga cognitiva:

```
                            [01 Sighted Guide Orchestrator]
                                           │
         ┌───────────────┬─────────────────┼────────────────┬──────────────┐
         ▼               ▼                 ▼                ▼              ▼
  [02 Mobility]   [03 Clinical]     [04 Memory RAG]  [05 Emergency]  [06 Digital]  [07 Shopper]
                                                                           │
                                                                   ┌───────┴───────┐
                                                                   ▼               ▼
                                                            [08 Aisle Nav]  [09 Inspector]
```

1.  **01 Sighted Guide Orchestrator (Orquestador Central):** El único agente que se comunica con el usuario. Recibe la transcripción de voz (`transcript`) y la descripción del entorno visual, y enruta condicionalmente a los sub-agentes correspondientes en base a la intención detectada.
2.  **02 Spatial Mobility Guide:** Especializado en orientación exterior e interior. Advierte de forma geométrica y en pasos sobre obstáculos, escalones y semáforos, sin ser directivo.
3.  **03 Clinical Grounding Support:** Agente de contención terapéutica. Ante picos de estrés o solicitudes directas, guía al usuario a través de ejercicios de grounding (ej. método 5-4-3-2-1) siguiendo lineamientos de la Terapia Cognitivo Conductual.
4.  **04 RAG Memory Contextualizer:** Memoria de largo plazo del usuario (contactos frecuentes, rutas favoritas, historial de compras) para personalizar las respuestas sin requerir búsquedas masivas.
5.  **05 Emergency Triage Override:** Agente en la sombra para la gestión de crisis (caídas, fuego). Si se activa, anula los demás flujos, emite un aviso, ejecuta vibración en hardware y envía coordenadas GPS a los servicios de rescate o contactos.
6.  **06 Digital Bridge Desktop Assistant:** Permite al usuario interactuar de manera manos libres con la computadora/Mac, traduciendo comandos de voz a clicks y lecturas sintetizadas (reduciendo la fatiga de lectores de pantalla tradicionales).
7.  **07 Shopper Orchestrator:** Sub-orquestador para supermercados. Gestiona la lista de compras y delega tareas a los agentes de escaneo de pasillos y productos.
8.  **08 Aisle Navigator:** Escanea letreros colgantes de categorías en tiendas (ej: *"Lácteos"*, *"Panadería"*) y guía la exploración de pasillos.
9.  **09 Product Inspector:** Micro-visión enfocada en lectura de marcas, contenido neto y, de forma crítica, fechas de caducidad y alérgenos, guiando al usuario para posicionar bien el artículo frente a la cámara.

---

## ⚡ Historial de Complicaciones y Optimización de Latencia

Durante el desarrollo de **Puente**, la latencia fue nuestro mayor obstáculo de experiencia de usuario. Implementamos soluciones clave para optimizar la interacción en tiempo real:

### 🔇 Colisiones de Perfiles de Audio Bluetooth (HFP vs A2DP)
*   **Problema:** Las gafas inteligentes Ray-Ban Meta Gen 2 no pueden reproducir audio en alta calidad (perfil A2DP) y capturar audio del micrófono (perfil HFP) de manera simultánea en iOS. Cambiar el perfil de `AVAudioSession` constantemente causaba retrasos de más de 1 segundo en hardware y errores del sistema (`OSStatus error -50`).
*   **Solución:** Modificamos [AudioRouter.swift](file:///Users/aaron/dev/platanusHack/platanus-ios-working/Puente/Audio/AudioRouter.swift) para conservar el flujo HFP optimizado durante la grabación e interactuar de forma defensiva con las transiciones antes del habla, estabilizando las llamadas al hardware sin desconectar la sesión DAT de la cámara.

### 🎭 Enmascaramiento de Latencia con "Thinking Fillers" en Paralelo
*   **Problema:** Analizar la imagen POV con un modelo de visión de lenguaje (VLM), correr la red de LangGraph y sintetizar la respuesta por voz tomaba entre 2 y 4 segundos, dejando un vacío de silencio desconcertante para el usuario.
*   **Solución:** En [PlatformFlow.swift](file:///Users/aaron/dev/platanusHack/platanus-ios-working/Puente/Core/PlatformFlow.swift), en cuanto el usuario deja de hablar, la app lanza inmediatamente un **"filler" verbal en background** en español mexicano (ej. *"Entendido..."*, *"Dame un segundo..."*). Este filler corre en paralelo a la petición de red a Gemini. Si la respuesta real del servidor llega mientras el filler aún está hablando, la app cancela la tarea del filler, interrumpiendo el audio al instante para dar la respuesta final sin demoras.

### 🧭 Congelamiento de Geocodificación (CLGeocoder Offline)
*   **Problema:** Al intentar obtener la dirección física en la bienvenida del asistente, la llamada a `CLGeocoder` de Apple se colgaba por más de 10 segundos antes de fallar por timeout cuando el iPhone tenía conexión limitada en la red local de la Mac.
*   **Solución:** Creamos una envoltura concurrente en [LocationHelper.swift](file:///Users/aaron/dev/platanusHack/platanus-ios-working/Puente/Core/LocationHelper.swift) utilizando `withTaskGroup` con un **timeout estricto de 1.0 segundo**. Si el geocodificador no responde a tiempo, la llamada se cancela y se pasa directamente al saludo predeterminado, evitando retrasar el arranque.

### 🔄 Bucles de Conexión del Micrófono (AssemblyAI Offline)
*   **Problema:** Si el iPhone no tenía salida externa a internet, el WebSocket de transcripción de voz a texto (`AssemblyAI`) fallaba. Anteriormente, la app de iOS atrapaba la falla de forma silenciosa y volvía a reintentar la conexión en milisegundos de manera infinita, consumiendo CPU, batería y congelando el micrófono.
*   **Solución:** Modificamos [DatGlassesBridge.swift](file:///Users/aaron/dev/platanusHack/platanus-ios-working/Puente/Dat/DatGlassesBridge.swift) para arrojar una excepción explícita si el socket falla. Esta excepción es capturada en [PlatformFlow.swift](file:///Users/aaron/dev/platanusHack/platanus-ios-working/Puente/Core/PlatformFlow.swift), que notifica al usuario por voz *"Lo siento, no tengo conexión a internet"* (limitado a una vez cada 15 segundos) y detiene el bucle forzando un retardo de enfriamiento de 3 segundos.

### 🗣️ Filtrado de Metadatos y Fugas de Inglés
*   **Problema:** Los sub-agentes del enjambre retornaban metadatos técnicos en su respuesta (como `Decision:` y `Rationale:` en inglés). Si el backend enviaba el texto sin filtrar, el motor TTS leía estas notas de depuración en voz alta.
*   **Solución:** Se implementó `extract_payload(output)` en el backend de [main.py](file:///Users/aaron/dev/platanusHack/nativeGlassesBridge/backend/main.py) para filtrar estas estructuras con expresiones regulares y entregarle a la app de iOS únicamente el texto en español contenido en el campo `Payload`. Además, forzamos de forma defensiva la regla de idioma español mexicano (`es-MX`) en las instrucciones centrales de Gemini (`call_llm`).

---

## 🛠️ Tecnologías Utilizadas

*   **iOS App:** Swift, SwiftUI, MWDAT SDK (Meta Wearable Data Access Technology), AVFoundation (AVSpeechSynthesizer, AVAudioEngine), CoreLocation.
*   **Servidor Backend:** Python 3.13, FastAPI, Uvicorn, LangGraph, `google-genai` SDK.
*   **Modelos de Inteligencia Artificial:** Gemini 2.5 Flash (`gemini-2.5-flash`) para análisis VLM y ejecución del enjambre.
*   **Speech-to-Text (STT):** AssemblyAI Streaming WebSocket API.
*   **Text-to-Speech (TTS):** ElevenLabs API (o Google Translate fallback local).

---

## ⚙️ Guía de Inicio Rápido (Setup)

### 1. Requisitos Previos
*   Mac con Xcode 15+ instalado.
*   Python 3.10+ en la Mac.
*   Dispositivo iOS físico (iPhone) y gafas Ray-Ban Meta Gen 2 emparejadas.
*   Cuentas activas en Google AI Studio (Gemini) y AssemblyAI.

### 2. Configurar el Servidor en la Mac
1.  Navega a la carpeta del backend: `cd nativeGlassesBridge/backend`
2.  Crea tu entorno virtual e instala dependencias:
    ```bash
    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    ```
3.  Crea un archivo `.env` en `nativeGlassesBridge/backend/` y configura tus API Keys:
    ```env
    ASSISTANT_NAME="Aaron"
    GEMINI_API_KEY="tu_clave_de_gemini"
    GOOGLE_MAPS_API_KEY="tu_clave_de_google_maps"
    ASSEMBLYAI_API_KEY="tu_clave_de_assemblyai"
    PORT="8000"
    VLM_MODEL="gemini-2.5-flash"
    ```
4.  Levanta el backend: `./run_backend.sh` (o `python3 main.py` con el entorno virtual activo).

### 3. Configurar la App en iOS
1.  Abre el proyecto `platanus-ios-working/Puente` en Xcode.
2.  Asegúrate de que la dirección IP de tu Mac esté configurada correctamente en `AppConfig.swift` de la app de iOS para conectar el iPhone y la Mac en la misma red local/hotspot (ej: `http://172.20.10.7:8000`).
3.  Compila y ejecuta la aplicación en tu iPhone físico.
4.  Colócate las gafas, abre la app de iOS y haz clic en **"Iniciar Conexión"**.
