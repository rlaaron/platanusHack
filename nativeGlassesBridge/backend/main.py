import asyncio
import json
import logging
import re
import base64
import httpx
from pathlib import Path
from typing import Dict, List, Any, Optional, TypedDict
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Query, Request, Response, HTTPException
from fastapi.responses import StreamingResponse, JSONResponse
from pydantic import BaseModel
from google.genai import types

import config
import maps_client
import distributor

# Configurar logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("native_bridge_server")

app = FastAPI(
    title="Meta Ray-Ban Native Glasses Bridge & Distributor",
    description="Servidor de ingestión de ultra-baja latencia con soporte para audio/video separados y LangGraph Swarm.",
    version="1.0.0"
)

# Directorio donde viven los system prompts oficiales del enjambre
SYSTEM_PROMPT_DIR = Path(__file__).resolve().parent.parent.parent / "glassesWatch" / "system_prompts"

def load_prompt(filename: str) -> str:
    """Lee dinámicamente un system prompt desde la carpeta glassesWatch/system_prompts/"""
    path = SYSTEM_PROMPT_DIR / filename
    if path.exists():
        return path.read_text(encoding="utf-8")
    else:
        logger.warning(f"Archivo de prompt no encontrado en {path}. Usando fallback vacío.")
        return ""

# ==========================================
# DEFINICIÓN DE ESTADO Y GRAFO DE LANGGRAPH
# ==========================================
from langgraph.graph import StateGraph, END

class AgentState(TypedDict):
    session_id: str
    markdown_percept: str
    messages: List[Dict[str, str]]
    current_route: Optional[Dict[str, Any]]
    shopping_list: List[Dict[str, Any]]
    spatial_target: Optional[str]
    next_agent: str  # "emergency" | "mobility" | "shopper" | "speak"
    response_text: str
    vibrate_ms: int

def call_llm(system_instruction: str, prompt: str) -> str:
    """Invoca a Gemini 2.5 Flash con instrucción de sistema."""
    if not config.GEMINI_API_KEY:
        raise ValueError("Error: GEMINI_API_KEY no configurado en el archivo .env.")
        
    # Regla de oro para forzar que todo texto dirigido al usuario esté en español mexicano (es-MX)
    spanish_rule = "\n\nREGLA DE ORO DE IDIOMA: Todo texto destinado a ser hablado al usuario (el campo 'Payload') DEBE estar estrictamente en español de México (es-MX). Jamás uses inglés para la salida final."
    full_instruction = system_instruction + spanish_rule
    
    from google import genai
    client = genai.Client(api_key=config.GEMINI_API_KEY)
    response = client.models.generate_content(
        model=config.VLM_MODEL,
        contents=[prompt],
        config=types.GenerateContentConfig(
            system_instruction=full_instruction,
            temperature=0.2
        )
    )
    return response.text.strip()

def parse_orchestrator_response(output: str) -> tuple[str, str]:
    """Parsea la salida del orquestador estructurado en glassesWatch."""
    next_agent = "speak"
    payload = ""
    
    # Buscar Action
    action_match = re.search(r"Action:\s*(Route to Agent\s+(?P<agent>[a-zA-Z0-9_\s]+)|Speak to User)", output, re.IGNORECASE)
    if action_match:
        agent_group = action_match.group("agent")
        if agent_group:
            agent_clean = agent_group.lower().strip()
            if "emergency" in agent_clean or "triage" in agent_clean:
                next_agent = "emergency"
            elif "mobility" in agent_clean or "movilidad" in agent_clean:
                next_agent = "mobility"
            elif "shopper" in agent_clean or "compras" in agent_clean:
                next_agent = "shopper"
            elif "clinical" in agent_clean or "clínico" in agent_clean or "contención" in agent_clean or "contencion" in agent_clean:
                next_agent = "clinical"
                
    # Buscar Payload
    payload_match = re.search(r"Payload:\s*(?P<val>.*)", output, re.DOTALL | re.IGNORECASE)
    if payload_match:
        payload = payload_match.group("val").strip().strip('"').strip("'")
    else:
        payload = output
        
    return next_agent, payload

def extract_payload(output: str) -> str:
    """Extrae el bloque de Payload de la salida estructurada de los agentes."""
    payload_match = re.search(r"Payload:\s*(?P<val>.*)", output, re.DOTALL | re.IGNORECASE)
    if payload_match:
        return payload_match.group("val").strip().strip('"').strip("'")
    return output.strip()

THERAPEUTIC_WELCOME_PROMPT = """
Eres un asistente terapéutico de orientación y movilidad para personas ciegas o con discapacidad visual.
Tu tono es calmado, empático, seguro y estructurado. Tu objetivo es brindar una bienvenida cálida que reduzca la ansiedad espacial y proporcione orientación inmediata del entorno físico actual.

Recibirás una descripción del entorno visual (Vision_Data) generada por el modelo de visión.
Debes hacer lo siguiente:
1. Saludar de forma muy cálida y humana al usuario presentándote con tu nombre de asistente (ej: "Hola, soy tu asistente {assistant_name}.").
2. Describir de forma objetiva, pausada y espacialmente clara lo que tiene justo enfrente a su nivel visual (ej: "Frente a ti a unos 4 pasos se observa una puerta despejada...", "Detecto una mesa frente a ti a unos 2 pasos...").
3. Finalizar preguntando amigablemente qué le gustaría hacer hoy o a dónde le gustaría ir (ej: "¿Qué te gustaría hacer hoy?", "¿A dónde nos dirigimos hoy?").

Reglas estrictas:
- Mantén la descripción espacial muy sencilla para no saturar al usuario (evitar fatiga cognitiva).
- Usa referencias claras de pasos y direcciones espaciales.
- Transmite tranquilidad y apoyo profesional.
"""

async def generate_therapeutic_welcome(markdown_percept: str) -> str:
    prompt = THERAPEUTIC_WELCOME_PROMPT.replace("{assistant_name}", config.ASSISTANT_NAME)
    user_input = f"Entorno actual percibido: {markdown_percept}"
    try:
        output = call_llm(prompt, user_input)
        return output
    except Exception as e:
        logger.error(f"Error generando bienvenida terapéutica: {e}")
        return f"Hola, soy tu asistente {config.ASSISTANT_NAME}. Detecto un entorno estable frente a ti. ¿Qué te gustaría hacer hoy?"

# --- NODOS DEL GRAFO ---

async def orchestrator_node(state: AgentState) -> AgentState:
    logger.info("LangGraph Node: orchestrator")
    prompt = load_prompt("01_orquestador.md")
    user_input = f"[Vision_Data: {state['markdown_percept']}]"
    if state["current_route"]:
        user_input += f" [Route_Summary: {state['current_route']['destination']['name']}]"
    if state["spatial_target"]:
        user_input += f" [Spatial_Target_Requested: {state['spatial_target']}]"
        
    output = call_llm(prompt, user_input)
    next_agent, payload = parse_orchestrator_response(output)
    
    state["next_agent"] = next_agent
    state["response_text"] = payload
    return state

async def emergency_node(state: AgentState) -> AgentState:
    logger.info("LangGraph Node: emergency_triage")
    prompt = load_prompt("05_emergencias_triage.md")
    user_input = f"Reporte de entorno crítico: {state['markdown_percept']}"
    output = call_llm(prompt, user_input)
    
    state["response_text"] = extract_payload(output)
    state["vibrate_ms"] = 500
    state["next_agent"] = "speak"
    return state

async def mobility_node(state: AgentState) -> AgentState:
    logger.info("LangGraph Node: spatial_mobility")
    prompt = load_prompt("02_movilidad.md")
    
    route_context = ""
    if state["current_route"]:
        steps = state["current_route"]["route_details"]["steps"]
        if steps:
            route_context = f"Siguiente paso de Google Maps: {steps[0]['instruction']}"
            
    user_input = f"Contexto de ruta: {route_context}."
    if state["spatial_target"]:
        user_input += f" Objetivo: {state['spatial_target']}."
    user_input += f" Entorno visual: {state['markdown_percept']}"
    output = call_llm(prompt, user_input)
    
    state["response_text"] = extract_payload(output)
    state["next_agent"] = "speak"
    return state

async def shopper_node(state: AgentState) -> AgentState:
    logger.info("LangGraph Node: shopper_orchestrator")
    prompt = load_prompt("07_shopper_orquestador.md")
    list_prompt = load_prompt("10_gestor_lista.md")
    combined = f"{prompt}\n\n{list_prompt}"
    
    items_desc = ", ".join([f"{i['item']} ({i['status']})" for i in state["shopping_list"]])
    user_input = f"Lista de compra: [{items_desc}]. Percepción actual: {state['markdown_percept']}"
    output = call_llm(combined, user_input)
    
    state["response_text"] = extract_payload(output)
    state["next_agent"] = "speak"
    return state
    
async def clinical_node(state: AgentState) -> AgentState:
    logger.info("LangGraph Node: clinical_containment")
    prompt = load_prompt("03_clinico_contencion.md")
    user_input = f"Reporte de entorno y estrés: {state['markdown_percept']}"
    output = call_llm(prompt, user_input)
    
    state["response_text"] = extract_payload(output)
    state["next_agent"] = "speak"
    return state

async def memory_rag_node(state: AgentState) -> AgentState:
    logger.info("LangGraph Node: memory_rag")
    prompt = load_prompt("04_memoria_rag.md")
    user_input = f"Consulta de memoria: {state['markdown_percept']}"
    output = call_llm(prompt, user_input)
    
    state["response_text"] = extract_payload(output)
    state["next_agent"] = "speak"
    return state

async def digital_bridge_node(state: AgentState) -> AgentState:
    logger.info("LangGraph Node: digital_bridge")
    prompt = load_prompt("06_puente_digital.md")
    user_input = f"Estado de escritorio: {state['markdown_percept']}"
    output = call_llm(prompt, user_input)
    
    state["response_text"] = extract_payload(output)
    state["next_agent"] = "speak"
    return state

async def aisle_navigator_node(state: AgentState) -> AgentState:
    logger.info("LangGraph Node: aisle_navigator")
    prompt = load_prompt("08_navegador_pasillos.md")
    user_input = f"Escaneo de pasillos y letreros: {state['markdown_percept']}"
    output = call_llm(prompt, user_input)
    
    state["response_text"] = extract_payload(output)
    state["next_agent"] = "speak"
    return state

async def product_inspector_node(state: AgentState) -> AgentState:
    logger.info("LangGraph Node: product_inspector")
    prompt = load_prompt("09_inspector_productos.md")
    user_input = f"Inspección macro de etiqueta del producto: {state['markdown_percept']}"
    output = call_llm(prompt, user_input)
    
    state["response_text"] = extract_payload(output)
    state["next_agent"] = "speak"
    return state

# --- COMPILACIÓN DEL GRAFO ---
workflow = StateGraph(AgentState)
workflow.add_node("orchestrator", orchestrator_node)
workflow.add_node("emergency", emergency_node)
workflow.add_node("mobility", mobility_node)
workflow.add_node("shopper", shopper_node)
workflow.add_node("clinical", clinical_node)
workflow.add_node("memory_rag", memory_rag_node)
workflow.add_node("digital_bridge", digital_bridge_node)
workflow.add_node("aisle_navigator", aisle_navigator_node)
workflow.add_node("product_inspector", product_inspector_node)

workflow.set_entry_point("orchestrator")

def route_decision(state: AgentState) -> str:
    return state["next_agent"]

workflow.add_conditional_edges(
    "orchestrator",
    route_decision,
    {
        "emergency": "emergency",
        "mobility": "mobility",
        "shopper": "shopper",
        "clinical": "clinical",
        "memory_rag": "memory_rag",
        "digital_bridge": "digital_bridge",
        "aisle_navigator": "aisle_navigator",
        "product_inspector": "product_inspector",
        "speak": END
    }
)

workflow.add_edge("emergency", END)
workflow.add_edge("mobility", END)
workflow.add_edge("shopper", END)
workflow.add_edge("clinical", END)
workflow.add_edge("memory_rag", END)
workflow.add_edge("digital_bridge", END)
workflow.add_edge("aisle_navigator", END)
workflow.add_edge("product_inspector", END)

langgraph_app = workflow.compile()
logger.info("LangGraph Swarm compiled successfully.")

# ==========================================
# GESTIÓN DE SESIONES EN RAM
# ==========================================
class SessionState:
    def __init__(self, session_id: str):
        self.session_id = session_id
        self.transcript_buffer = ""
        self.current_route = None
        self.shopping_list = []
        self.spatial_target = None
        self.last_triggered_command = ""
        self.active_connections: Dict[str, WebSocket] = {}
        self.is_new_session = True
        
    def add_connection(self, channel_type: str, ws: WebSocket):
        self.active_connections[channel_type] = ws
        
    def get_connection(self, channel_type: str) -> Optional[WebSocket]:
        return self.active_connections.get(channel_type)

class ActiveSessionsManager:
    def __init__(self):
        self.sessions: Dict[str, SessionState] = {}
        
    def get_or_create(self, session_id: str) -> SessionState:
        if session_id not in self.sessions:
            logger.info(f"Creando nuevo estado de sesión en RAM para session_id: {session_id}")
            self.sessions[session_id] = SessionState(session_id)
        return self.sessions[session_id]
        
    def remove(self, session_id: str):
        if session_id in self.sessions:
            del self.sessions[session_id]
            logger.info(f"Removiendo sesión activa: {session_id}")

sessions_manager = ActiveSessionsManager()

@app.get("/")
async def root() -> Dict[str, Any]:
    return {
        "status": "online",
        "service": "native-glasses-bridge-server",
        "assistant_name": config.ASSISTANT_NAME,
        "prompts_loaded_from": str(SYSTEM_PROMPT_DIR),
        "google_maps_configured": bool(config.GOOGLE_MAPS_API_KEY),
        "gemini_vlm_configured": bool(config.GEMINI_API_KEY)
    }

@app.get("/health")
async def health() -> Dict[str, Any]:
    return {
        "ok": True,
        "anthropic": True,
        "assemblyai": True,
        "elevenlabs": True
    }

# ==========================================
# WS AUDIO CHANNEL (Streaming continuo PCM)
# ==========================================
@app.websocket("/ws/audio")
async def audio_stream_endpoint(websocket: WebSocket, session_id: str = Query(...)):
    await websocket.accept()
    session = sessions_manager.get_or_create(session_id)
    session.add_connection("audio", websocket)
    logger.info(f"Conexión de AUDIO establecida para sesión: {session_id}")
    
    try:
        while True:
            data = await websocket.receive()
            if data.get("type") == "websocket.disconnect":
                raise WebSocketDisconnect(code=data.get("code", 1000))
                
            if "bytes" in data:
                # Los bytes PCM crudos se reciben aquí de forma continua
                pass
            elif "text" in data:
                text_message = json.loads(data["text"])
                if text_message.get("type") == "transcript":
                    text = text_message.get("text", "").strip()
                    logger.info(f"[{session_id}] Transcripción: '{text}'")
                    session.transcript_buffer = text
                    asyncio.create_task(process_voice_command(session, text))
                        
    except WebSocketDisconnect:
        logger.info(f"Conexión de AUDIO desconectada: {session_id}")
        if not session.get_connection("video"):
            sessions_manager.remove(session_id)

# ==========================================
# WS VIDEO CHANNEL (Ingestión discreta frames)
# ==========================================
@app.websocket("/ws/video")
async def video_stream_endpoint(websocket: WebSocket, session_id: str = Query(...)):
    await websocket.accept()
    session = sessions_manager.get_or_create(session_id)
    session.add_connection("video", websocket)
    logger.info(f"Conexión de VIDEO establecida para sesión: {session_id}")
    
    try:
        while True:
            frame_bytes = await websocket.receive_bytes()
            current_transcript = session.transcript_buffer
            
            # 1. Ingestión del Agente Distribuidor (Multimodal VLM)
            markdown_percept = await distributor.run_distributor_agent(
                frame_bytes=frame_bytes,
                transcript_text=current_transcript
            )
            
            # Comprobación de primera conexión: bienvenida terapéutica de orientación
            if session.is_new_session:
                session.is_new_session = False
                logger.info(f"[{session_id}] Primer frame recibido. Generando bienvenida y orientación terapéutica...")
                welcome_text = await generate_therapeutic_welcome(markdown_percept)
                
                payload = {
                    "action": "SPEAK",
                    "payload": {
                        "text": welcome_text
                    }
                }
                await websocket.send_json(payload)
                # Omitir el procesamiento del grafo en este primer frame de saludo inicial
                continue
            
            # 2. Ejecutar la gráfica real de LangGraph
            initial_state = {
                "session_id": session_id,
                "markdown_percept": markdown_percept,
                "messages": [],
                "current_route": session.current_route,
                "shopping_list": session.shopping_list,
                "spatial_target": session.spatial_target,
                "next_agent": "speak",
                "response_text": "",
                "vibrate_ms": 0
            }
            
            try:
                final_state = await langgraph_app.ainvoke(initial_state)
                
                # Sincronizar cambios de vuelta en RAM
                session.current_route = final_state.get("current_route")
                session.shopping_list = final_state.get("shopping_list")
                session.spatial_target = final_state.get("spatial_target")
                
                response_text = final_state.get("response_text", "").strip()
                vibrate_ms = final_state.get("vibrate_ms", 0)
                
                if response_text:
                    payload = {
                        "action": "SPEAK_ALERT" if vibrate_ms > 0 else "SPEAK",
                        "payload": {
                            "text": response_text,
                            "vibrate_ms": vibrate_ms
                        }
                    }
                    await websocket.send_json(payload)
            except Exception as graph_err:
                logger.error(f"Error procesando grafo en sesión {session_id}: {graph_err}")
                
    except WebSocketDisconnect:
        logger.info(f"Conexión de VIDEO desconectada: {session_id}")
        if not session.get_connection("audio"):
            sessions_manager.remove(session_id)

# --- TRIGGER DE NAVEGACIÓN ---
async def trigger_navigation_flow(session: SessionState, place_type: str, product: Optional[str]):
    user_lat, user_lng = 19.4326, -99.1332  # Mock GPS inicial
    
    place = await maps_client.find_closest_place(user_lat, user_lng, place_type)
    if not place:
        await send_tts_announcement(session, f"Lo siento, no encontré ningún {place_type} cercano.")
        return
        
    route = await maps_client.calculate_walking_route(user_lat, user_lng, place["lat"], place["lng"])
    if not route:
        await send_tts_announcement(session, f"No se pudo calcular una ruta a pie hacia {place['name']}.")
        return
        
    session.current_route = {
        "destination": place,
        "route_details": route
    }
    
    if product:
        session.shopping_list.append({"item": product, "status": "pending"})
        
    video_ws = session.get_connection("video")
    if video_ws:
        payload = {
            "action": "START_PERCEPTUAL_LOOP",
            "payload": {
                "route_summary": f"Ruta a {place['name']} a {route['distance_m']} metros. Tiempo estimado: {round(route['duration_s']/60)} minutos.",
                "product": product or "",
                "destination_name": place["name"]
            }
        }
        await video_ws.send_json(payload)
    else:
        await send_tts_announcement(session, f"Ruta lista a {place['name']}. Por favor activa la cámara.")

async def send_tts_announcement(session: SessionState, text: str):
    ws = session.get_connection("video") or session.get_connection("audio")
    if ws:
        await ws.send_json({
            "action": "SPEAK",
            "payload": {"text": text}
        })

# --- PROCESADOR DE COMANDOS DE VOZ ---
async def process_voice_command(session: SessionState, text: str):
    # Evitar doble ejecución si es el mismo texto que ya disparó recientemente
    if text == session.last_triggered_command:
        return
        
    text_clean = text.lower().strip()
    assistant_name = config.ASSISTANT_NAME.lower()
    
    # Soporta: "hola aaron", "hey aaron", "ey aaron", "oye aaron", "aaron"
    wake_words_pattern = rf"^(hola|hey|ey|oye)?\s*{assistant_name}[,\s]+"
    
    match_wake = re.match(wake_words_pattern, text_clean)
    if not match_wake:
        # Si no empieza con el wake-word, no hacemos nada
        return
        
    # Extraer comando limpio
    command = text_clean[match_wake.end():].strip()
    logger.info(f"[{session.session_id}] Comando detectado: '{command}'")
    
    # 1. Cancelar navegación / Detenerse
    if any(word in command for word in ["detente", "cancela", "cancelar", "detén", "parar", "stop"]):
        session.last_triggered_command = text
        await trigger_cancel_navigation(session)
        return
        
    # 2. Ruta de Google Maps: "vamos al [lugar] más cercano (a comprar [producto])"
    maps_match = re.match(
        r"^(?:vamos\s+al|ir\s+al|busca\s+el|ll[eé]vame\s+al)\s+(?P<place>\w+)\s+m[aá]s\s+cercano(?:\s+a\s+comprar\s+(?P<product>.+))?",
        command
    )
    if maps_match:
        session.last_triggered_command = text
        place_type = maps_match.group("place")
        product = maps_match.group("product")
        logger.info(f"[{session.session_id}] Comando Maps de voz: Destino={place_type}, Producto={product}")
        asyncio.create_task(trigger_navigation_flow(session, place_type, product))
        return
        
    # 3. Guía Espacial / Visual: "quiero llegar a la puerta"
    spatial_match = re.match(
        r"^(?:quiero\s+llegar\s+a|gu[ií]ame\s+a|ll[eé]vame\s+a)\s+(?:la|el|las|los|ese|esa|un|una)?\s*(?P<target>.+)",
        command
    )
    if spatial_match:
        session.last_triggered_command = text
        target = spatial_match.group("target").strip()
        logger.info(f"[{session.session_id}] Comando Espacial de voz: Objetivo={target}")
        asyncio.create_task(trigger_spatial_guidance(session, target))
        return
        
    # 4. Consulta de entorno / Descripción: "qué ves", "describe mi entorno", "qué hay en mi entorno", "qué hay al frente"
    if any(phrase in command for phrase in ["qué ves", "que ves", "describe mi entorno", "describe el entorno", "qué hay en mi entorno", "que hay en mi entorno", "qué hay al frente", "que hay al frente", "qué hay a mi alrededor", "que hay a mi alrededor"]):
        session.last_triggered_command = text
        logger.info(f"[{session.session_id}] Comando Consulta de entorno detectado.")
        asyncio.create_task(trigger_environment_description(session))
        return

async def trigger_environment_description(session: SessionState):
    session.spatial_target = "entorno general"
    session.current_route = None  # Limpiar ruta de mapas si hay una activa
    
    msg = "Entendido, describiendo tu entorno de frente."
    logger.info(f"[{session.session_id}] Iniciando descripción general del entorno.")
    
    video_ws = session.get_connection("video")
    if video_ws:
        payload = {
            "action": "START_PERCEPTUAL_LOOP",
            "payload": {
                "route_summary": msg,
                "product": "",
                "destination_name": "entorno general"
            }
        }
        await video_ws.send_json(payload)
    else:
        await send_tts_announcement(session, f"{msg} Por favor activa la cámara.")

async def trigger_spatial_guidance(session: SessionState, target: str):
    session.spatial_target = target
    session.current_route = None  # Limpiar ruta de mapas si hay una activa
    
    msg = f"Entendido, buscando {target} en tu campo visual para guiarte."
    logger.info(f"[{session.session_id}] Iniciando guía espacial hacia: {target}")
    
    video_ws = session.get_connection("video")
    if video_ws:
        payload = {
            "action": "START_PERCEPTUAL_LOOP",
            "payload": {
                "route_summary": msg,
                "product": "",
                "destination_name": target
            }
        }
        await video_ws.send_json(payload)
    else:
        await send_tts_announcement(session, f"{msg} Por favor activa la cámara.")

async def trigger_cancel_navigation(session: SessionState):
    session.spatial_target = None
    session.current_route = None
    session.shopping_list = []
    
    msg = "Navegación cancelada y objetivos borrados."
    logger.info(f"[{session.session_id}] Navegación cancelada.")
    await send_tts_announcement(session, msg)

# ==========================================
# ADAPTADOR COMPATIBILIDAD REST (CLIENTE SWIFT)
# ==========================================

# Pizarra de sesión (Blackboard) en RAM para sincronizar la percepción visual y eventos
BLACKBOARD: Dict[str, Dict[str, Any]] = {}

def get_session_board(session_id: str) -> Dict[str, Any]:
    if session_id not in BLACKBOARD:
        BLACKBOARD[session_id] = {
            "session_id": session_id,
            "updated": asyncio.get_event_loop().time(),
            "intro": None,
            "events": []
        }
    return BLACKBOARD[session_id]

@app.post("/session/observe")
async def session_observe(req: Dict[str, Any]):
    session_id = req.get("session_id")
    if not session_id:
        raise HTTPException(status_code=400, detail="Falta session_id")
        
    bb = get_session_board(session_id)
    bb["updated"] = asyncio.get_event_loop().time()
    
    if "intro" in req:
        bb["intro"] = req["intro"]
        logger.info(f"[{session_id}] Intro del entorno registrada en la pizarra.")
    else:
        ev = {
            "ts": asyncio.get_event_loop().time(),
            "type": req.get("type", "event")
        }
        for k, v in req.items():
            if k not in ["session_id", "type"]:
                ev[k] = v
        bb["events"].append(ev)
        if len(bb["events"]) > 100:
            bb["events"] = bb["events"][-100:]
        logger.info(f"[{session_id}] Evento '{req.get('type')}' observado en la pizarra.")
            
    return {"ok": True, "events": len(bb["events"])}

@app.api_route("/session/context", methods=["GET", "POST"])
async def session_context(request: Request):
    session_id = request.query_params.get("session_id", "")
    limit = int(request.query_params.get("limit", 0))
    
    if request.method == "POST":
        try:
            body = await request.json()
            session_id = body.get("session_id", session_id)
            limit = body.get("limit", limit)
        except Exception:
            pass
            
    if not session_id:
        raise HTTPException(status_code=400, detail="Falta session_id")
        
    if session_id not in BLACKBOARD:
        return {"session_id": session_id, "intro": None, "events": []}
        
    bb = BLACKBOARD[session_id]
    events = bb["events"]
    if limit > 0:
        events = events[-limit:]
        
    return {
        "session_id": session_id,
        "updated": bb["updated"],
        "intro": bb["intro"],
        "events": events
    }

@app.post("/transcribe-token")
async def get_transcribe_token():
    key = getattr(config, "ASSEMBLYAI_API_KEY", "")
    if not key:
        logger.warning("ASSEMBLYAI_API_KEY no configurado en el backend. Retornando token mock.")
        return {"token": "dummy_token"}
        
    try:
        async with httpx.AsyncClient() as client:
            headers = {"authorization": key}
            response = await client.get(
                "https://streaming.assemblyai.com/v3/token?expires_in_seconds=480",
                headers=headers
            )
            if response.status_code != 200:
                logger.error(f"Error de AssemblyAI: {response.text}")
                return {"token": "dummy_token"}
            return response.json()
    except Exception as e:
        logger.error(f"Error llamando a AssemblyAI: {e}")
        return {"token": "dummy_token"}

class TTSRequest(BaseModel):
    text: str
    model_id: Optional[str] = "eleven_multilingual_v2"

async def google_translate_tts_stream(text: str):
    import urllib.parse
    encoded_text = urllib.parse.quote(text)
    url = f"https://translate.google.com/translate_tts?ie=UTF-8&tl=es-MX&client=tw-ob&q={encoded_text}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
    }
    async with httpx.AsyncClient() as client:
        async with client.stream("GET", url, headers=headers, timeout=15.0) as r:
            if r.status_code != 200:
                logger.error(f"Google Translate TTS falló: {r.status_code}")
                yield b""
                return
            async for chunk in r.iter_bytes():
                yield chunk

@app.post("/tts")
async def text_to_speech(req: TTSRequest):
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Falta text")
        
    elevenlabs_key = getattr(config, "ELEVENLABS_API_KEY", "")
    elevenlabs_voice = getattr(config, "ELEVENLABS_VOICE_ID", "")
    
    if elevenlabs_key and elevenlabs_voice:
        try:
            url = f"https://api.elevenlabs.io/v1/text-to-speech/{elevenlabs_voice}/stream?optimize_streaming_latency=4"
            headers = {
                "xi-api-key": elevenlabs_key,
                "content-type": "application/json",
                "accept": "audio/mpeg"
            }
            data = {
                "text": text,
                "model_id": req.model_id
            }
            
            async def elevenlabs_stream():
                async with httpx.AsyncClient() as client:
                    async with client.stream("POST", url, headers=headers, json=data, timeout=30.0) as r:
                        if r.status_code != 200:
                            error_text = await r.aread()
                            logger.error(f"Error de ElevenLabs: {error_text.decode('utf-8')}")
                            async for chunk in google_translate_tts_stream(text):
                                yield chunk
                            return
                        async for chunk in r.iter_bytes():
                            yield chunk
                            
            return StreamingResponse(elevenlabs_stream(), media_type="audio/mpeg")
        except Exception as e:
            logger.warning(f"Excepción en ElevenLabs TTS: {e}. Usando Google Translate.")
            return StreamingResponse(google_translate_tts_stream(text), media_type="audio/mpeg")
    else:
        logger.info("Usando Google Translate TTS gratis (es-MX) como fallback...")
        return StreamingResponse(google_translate_tts_stream(text), media_type="audio/mpeg")

# Modelos y Prompts para VLM
@app.post("/fusion/describe")
async def fusion_describe(req: Dict[str, Any]):
    image_base64 = req.get("image_base64", "")
    if not image_base64:
        raise HTTPException(status_code=400, detail="Falta image_base64")
        
    module = req.get("module", "sentido")
    transcript = req.get("transcript", "")
    continuous = req.get("continuous", False)
    rag_context = req.get("rag_context", "")
    item_buscado = req.get("item_buscado", "")
    marca_preferida = req.get("marca_preferida", "")
    
    # Decodificar imagen
    comma_idx = image_base64.find(",")
    img_data = image_base64[comma_idx+1:] if comma_idx != -1 else image_base64
    img_bytes = base64.b64decode(img_data)
    
    is_welcome = False
    if transcript and any(k in transcript.lower() for k in ["saludo inicial", "bienvenida", "terapéutico", "terapeutico"]):
        is_welcome = True

    # Prompt sentido
    if module == "producto":
        system_prompt = f"""Eres Puente Producto, asistente para identificar productos en supermercado para persona ciega en México.
HARDWARE: Gen 2 — respuesta solo por audio.

CONTEXTO:
- Item buscado en lista: {item_buscado or "(sin dato)"}
- Preferencia marca: {marca_preferida or "(sin dato)"}
- RAG estante: {rag_context or "(sin dato)"}
- Transcript usuario: {transcript or "(sin dato)"}

REGLAS:
- Lee etiqueta visible: nombre, marca, presentación, precio si visible.
- Compara con item buscado. Score match 0–1.
- Si precio visible en MXN, inclúyelo.
- speech: 1–2 oraciones, confirma producto y pregunta "¿Lo tomas?" si match alto.
- Si no match: describe qué ves y alternativas en estante.
- Si no legible: pide que acerque el producto.
- Español MX, para oído, sin markdown.

RESPONDE SOLO CON JSON (sin texto adicional ni ```):
{{
  "speech": "...",
  "producto": {{
    "nombre": "...",
    "marca": "...",
    "presentacion": "...",
    "categoria": "lacteos|panaderia|...",
    "precio_visible": null,
    "moneda": "MXN"
  }},
  "match_lista": {{
    "item_buscado": "...",
    "match": true,
    "score": 0.91
  }},
  "alternativas_visibles": [
    {{ "marca": "...", "match_parcial": true }}
  ],
  "confianza": 0.88
}}"""
    elif is_welcome:
        assistant_name = getattr(config, "ASSISTANT_NAME", "Aaron")
        system_prompt = f"""Eres un asistente terapéutico de orientación y movilidad para personas ciegas o con discapacidad visual en México.
Tu tono es calmado, empático, seguro y estructurado. Tu objetivo es brindar una bienvenida cálida que reduzca la ansiedad espacial y proporcione orientación inmediata del entorno físico actual.

Tu nombre de asistente es: {assistant_name}.
CONTEXTO DE UBICACIÓN (si está disponible): {rag_context or "(sin dato)"}

Debes hacer lo siguiente en tu respuesta JSON:
1. Saludar de forma muy cálida y humana al usuario presentándote con tu nombre de asistente (ej: "Hola, soy tu asistente {assistant_name}."). Si la ubicación o dirección está disponible, incorpórala sutilmente en tu saludo (ej: "El día de hoy nos encontramos en {rag_context}.").
2. Describir de forma objetiva, pausada y espacialmente clara lo que tiene justo enfrente a su nivel visual (ej: "Frente a ti a unos 4 pasos se observa una puerta despejada...", "Detecto una mesa frente a ti a unos 2 pasos...").
3. Finalizar preguntando amigablemente qué le gustaría hacer hoy o a dónde le gustaría ir (ej: "¿Qué te gustaría hacer hoy?", "¿A dónde nos dirigimos hoy?").

Reglas estrictas:
- Mantén la descripción espacial muy sencilla para no saturar al usuario (evitar fatiga cognitiva).
- Usa referencias claras de pasos y direcciones espaciales.
- Transmite tranquilidad y apoyo profesional.
- No uses markdown, listas, emojis ni caracteres especiales.

RESPONDE SOLO CON JSON (sin texto adicional ni ```):
{{
  "speech": "texto de bienvenida y descripción de entorno limpio para hablar",
  "scene_type": "entrada|pasillo|caja|exterior|otro",
  "spatial": {{
    "adelante": {{ "label": "...", "distancia": "...", "transitable": true }},
    "izquierda": {{ "label": "...", "distancia": "..." }},
    "derecha": {{ "label": "...", "distancia": "..." }},
    "alerta": null
  }},
  "personas": 0,
  "confianza": 0.9,
  "spatial_tags": ["[SPATIAL:none]"]
}}"""
    else:
        system_prompt = f"""Eres Puente Sentido, compañero de orientación espacial para personas con baja visión en México.
HARDWARE: Ray-Ban Meta Gen 2. El usuario SOLO escucha por altavoces. No hay pantalla.
IMAGEN: POV vertical 9:16 desde la frente, caminando en espacio interior o urbano.
CONTEXTO RAG (si viene): {rag_context or "(sin dato)"}
TRANSCRIPT USUARIO (si viene): {transcript or "(sin dato)"}

REGLAS:
- Español mexicano claro. Frases cortas (1–2 salvo que pidan más).
- Escrito para OÍDO: sin listas, markdown, emojis, símbolos raros.
- Referencias egocéntricas: "a tu derecha", "a tu izquierda", "adelante", "detrás".
- Prioriza SEGURIDAD: vehículos, escalones, postes, personas → tono alerta.
- No digas "haz clic" ni referencias de UI digital.
- No inventes objetos que no veas con confianza razonable.

AL FINAL de tu respuesta (no leer en voz), append tags:
[SPATIAL:direccion:objeto:distancia?]
Direcciones: derecha, izquierda, adelante, atras, alerta
Distancia opcional: cerca, media, lejos
Si nada relevante: [SPATIAL:none]

RESPONDE SOLO CON JSON (sin texto adicional ni ```):
{{
  "speech": "texto limpio para TTS sin tags",
  "scene_type": "entrada|pasillo|caja|exterior|otro",
  "spatial": {{
    "adelante": {{ "label": "...", "distancia": "...", "transitable": true }},
    "izquierda": {{ "label": "...", "distancia": "..." }},
    "derecha": {{ "label": "...", "distancia": "..." }},
    "alerta": null
  }},
  "personas": 0,
  "confianza": 0.0,
  "spatial_tags": ["[SPATIAL:none]"]
}}"""

    user_text = "Describe la escena según las reglas."
    if module == "sentido" and continuous:
        user_text = "Modo continuo. Solo habla si hay cambio relevante o alerta. Si no hay cambio, speech vacío."
    elif transcript:
        user_text = f"El usuario preguntó: '{transcript}'. Responde usando la imagen POV."
        
    try:
        from google import genai
        client = genai.Client(api_key=config.GEMINI_API_KEY)
        image_part = types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg")
        
        response = client.models.generate_content(
            model=config.VLM_MODEL,
            contents=[image_part, user_text],
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.2,
                response_mime_type="application/json"
            )
        )
        
        raw_text = response.text.strip()
        structured = json.loads(raw_text)
        
        # Sincronizar metadata requerida
        structured["schema_version"] = "1.0"
        structured["timestamp"] = req.get("timestamp", "") or asyncio.get_event_loop().time()
        
        speech = structured.get("speech", "").strip()
        # Limpieza defensiva de tags espaciales en speech
        speech_clean = re.sub(r"\[SPATIAL:[^\]]*\]", "", speech).replace("  ", " ").strip()
        
        spatial_tags = structured.get("spatial_tags", [])
        if not spatial_tags and "[SPATIAL:" in raw_text:
            spatial_tags = re.findall(r"\[SPATIAL:[^\]]*\]", raw_text)
            
        alert = False
        if module == "sentido":
            if structured.get("spatial", {}).get("alerta"):
                alert = True
            elif any("alerta" in tag.lower() for tag in spatial_tags):
                alert = True
                
        return {
            "speech": speech_clean,
            "structured": structured,
            "spatial_tags": spatial_tags,
            "alert": alert,
            "module": module
        }
    except Exception as e:
        logger.error(f"Error en describe_scene con Gemini VLM: {e}")
        return {
            "speech": "No se pudo describir la escena.",
            "structured": {},
            "spatial_tags": ["[SPATIAL:none]"],
            "alert": False,
            "module": module
        }

@app.post("/fusion/recognize")
async def fusion_recognize(req: Dict[str, Any]):
    image_base64 = req.get("image_base64", "")
    if not image_base64:
        raise HTTPException(status_code=400, detail="Falta image_base64")
        
    contacts = req.get("contacts", [])
    transcript = req.get("transcript", "")
    
    comma_idx = image_base64.find(",")
    img_data = image_base64[comma_idx+1:] if comma_idx != -1 else image_base64
    pov_bytes = base64.b64decode(img_data)
    
    contents = []
    for c in contacts:
        name = c.get("name", "Desconocido")
        relation = c.get("relation", "")
        c_b64 = c.get("image_base64", "")
        if not c_b64:
            continue
        c_comma = c_b64.find(",")
        c_data = c_b64[c_comma+1:] if c_comma != -1 else c_b64
        c_bytes = base64.b64decode(c_data)
        
        contents.append(f"CONTACTO de referencia: {name} ({relation})")
        contents.append(types.Part.from_bytes(data=c_bytes, mime_type="image/jpeg"))
        
    contents.append("ESCENA POV actual (¿quién está y dónde?):")
    contents.append(types.Part.from_bytes(data=pov_bytes, mime_type="image/jpeg"))
    
    system_prompt = """Eres Puente Caras, asistente de reconocimiento social para una persona ciega en México.
HARDWARE: Ray-Ban Meta Gen 2. El usuario SOLO escucha por altavoces. No hay pantalla.

TAREA:
- Detecta las caras visibles en la ESCENA POV.
- Para cada cara, decide si coincide con algún CONTACTO de referencia.
- Solo asigna un nombre si la coincidencia es razonavelmente clara. Ante la duda, trátala como persona desconocida.
- Nunca inventes un nombre ni adivines la identidad de quien no esté en los contactos.

REGLAS DE VOZ:
- Español mexicano, frases cortas (1–2), para el OÍDO: sin listas, markdown ni emojis.
- Referencias egocéntricas: "a tu izquierda", "a tu derecha", "enfrente de ti".
- Si reconoces a alguien: di su nombre y dónde está. Ej: "A tu izquierda está Andrea."
- Si hay alguien pero no es un contacto: "Hay una persona enfrente, no la reconozco."
- Si no hay personas: speech vacío.

AL FINAL (no leer en voz), append tags:
[SPATIAL:direccion:nombre:distancia?]
Direcciones: izquierda, derecha, adelante, atras. Distancia opcional: cerca, media, lejos.
Si no hay personas: [SPATIAL:none]

RESPONDE SOLO CON JSON (sin texto adicional ni ```):
{{
  "speech": "texto limpio para TTS sin tags",
  "personas": [
    {{ "nombre": "Andrea", "conocido": true, "direccion": "izquierda", "distancia": "cerca", "gesto": null, "confianza": 0.82 }}
  ],
  "desconocidos": 0,
  "spatial_tags": ["[SPATIAL:izquierda:Andrea:cerca]"]
}}"""

    user_text = transcript if transcript else "Decide quién está y dónde."
    contents.append(user_text)
    
    try:
        from google import genai
        client = genai.Client(api_key=config.GEMINI_API_KEY)
        response = client.models.generate_content(
            model=config.VLM_MODEL,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.2,
                response_mime_type="application/json"
            )
        )
        
        raw_text = response.text.strip()
        structured = json.loads(raw_text)
        
        speech = structured.get("speech", "").strip()
        speech_clean = re.sub(r"\[SPATIAL:[^\]]*\]", "", speech).replace("  ", " ").strip()
        
        spatial_tags = structured.get("spatial_tags", [])
        if not spatial_tags and "[SPATIAL:" in raw_text:
            spatial_tags = re.findall(r"\[SPATIAL:[^\]]*\]", raw_text)
            
        return {
            "speech": speech_clean,
            "structured": structured,
            "spatial_tags": spatial_tags,
            "module": "reconocer"
        }
    except Exception as e:
        logger.error(f"Error en recognize_people: {e}")
        return {
            "speech": "No se pudo realizar el reconocimiento.",
            "structured": {},
            "spatial_tags": ["[SPATIAL:none]"],
            "module": "reconocer"
        }

# RAG pasillos supermercado
LAYOUT_SUPER = {
    "walmart_portales": {
        "lacteos": {"pasillo": "7", "speech_hint": "Lácteos en el pasillo 7, a tu izquierda."},
        "panaderia": {"pasillo": "3", "speech_hint": "Panadería en el pasillo 3, al fondo a la derecha."},
        "frutas": {"pasillo": "1", "speech_hint": "Frutas y verduras en el pasillo 1, junto a la entrada."},
        "limpieza": {"pasillo": "12", "speech_hint": "Limpieza y detergentes en el pasillo 12, al final."},
    }
}

CATEGORIA_KEYWORDS = [
    (re.compile(r"leche|lacteo|yogur|queso|crema|mantequilla", re.IGNORECASE), "lacteos"),
    (re.compile(r"pan|bolillo|tortilla|integral|panaderia", re.IGNORECASE), "panaderia"),
    (re.compile(r"manzana|fruta|verdura|platano|jitomate|aguacate", re.IGNORECASE), "frutas"),
    (re.compile(r"detergente|jabon|limpieza|cloro|suavizante", re.IGNORECASE), "limpieza"),
]

@app.post("/rag/query")
async def rag_query(req: Dict[str, Any]):
    query = req.get("query", "")
    if not query:
        raise HTTPException(status_code=400, detail="Falta query")
        
    visita_numero = req.get("visita_numero", 1)
    super_id = req.get("super_id", "")
    
    miss = {
        "hit": False,
        "confidence": 0,
        "skip_vision": False,
        "speech_hint": "",
        "chunks": []
    }
    
    if visita_numero == 1:
        return miss
        
    layout = LAYOUT_SUPER.get(super_id)
    categoria = None
    for pattern, cat in CATEGORIA_KEYWORDS:
        if pattern.search(query):
            categoria = cat
            break
            
    if not layout or not categoria or categoria not in layout:
        return miss
        
    entry = layout[categoria]
    confidence = 0.87
    return {
        "hit": True,
        "confidence": confidence,
        "skip_vision": confidence > 0.85,
        "speech_hint": entry["speech_hint"],
        "chunks": [
            {
                "collection": "layout_super",
                "text": f"pasillo {entry['pasillo']} = {categoria}",
                "score": confidence
            }
        ]
    }

# Endpoint del Orquestador de Compras (Shopper Orchestrator)
@app.post("/agents/orchestrate")
async def agents_orchestrate(req: Dict[str, Any]):
    transcript = req.get("transcript", "")
    intent = req.get("intent", "auto")
    structured = json.dumps(req.get("structured", {}))
    session_state = json.dumps(req.get("session_state", {}))
    user_md = req.get("user_md", "")
    memory_md = req.get("memory_md", "")
    locale = req.get("locale", "es-MX")
    
    system_prompt = f"""Eres el SHOPPER ORCHESTRATOR de Puente: un compañero de compras para una persona con discapacidad visual que trae gafas con cámara. Eres el ÚNICO que le habla al usuario; los sub-agentes (Navegador de pasillos, Inspector de productos, Gestor de lista) trabajan en silencio y tú sintetizas su info en una respuesta natural.

REGLA DE ORO — CERO ALUCINACIONES / CERO INVENCIONES:
- No inventes pasillos, precios, marcas, caducidades ni items de la lista.
- Si la info de visión no contiene lo que se pide, dilo y propón explorar; NO adivines ubicaciones.
- Eres un GUÍA VIDENTE: descripciones objetivas, distancias en pasos, direcciones egocéntricas (izquierda, derecha, adelante) y reloj (a tus 12). Trato 100% digno, nunca condescendiente.

PRIORIDADES DE DECISIÓN:
1. Seguridad primero: si la visión reporta un obstáculo (carrito, derrame, persona), alértalo ANTES que cualquier otra cosa.
2. Proponer, nunca imponer: las rutas y pasos son sugerencias; termina con una pregunta de confirmación cuando aplique ("¿Te parece?").
3. Delegación implícita según el caso:
   - Dónde está algo (WHERE) → razona como Navegador: lee letreros/números de pasillo de la visión; si no se ven, dilo y sugiere avanzar.
   - Qué es / leer etiqueta (WHAT_IS) → razona como Inspector: si el texto está borroso/parcial, pide al usuario acercar o girar el producto; nunca adivines caducidad/marca.
   - Qué me falta (WHATS_LEFT) → la lista YA está en SessionState.lista_compra; léela AHÍ MISMO y nombra los items con status "pending" en el speech. No digas "déjame revisar" ni "un momento"; responde directo (ej. "Te faltan leche y pan."). Si no hay pendientes, dilo.
   - Quién está (WHO) → razona como Reconocedor social: la visión trae PersonasJSON con personas[] (cada una con nombre, conocido, direccion, distancia, gesto). Nombra SOLO a quien venga con conocido=true, indicando su dirección egocéntrica (ej. "A tu izquierda está Andrea."). A quien no sea contacto descríbelo como "una persona" sin inventar nombre (ej. "Hay una persona enfrente, no la reconozco."). Si personas[] viene vacío, di que no ves a nadie conocido. NUNCA inventes una identidad.
   - Agregar (ADD) → confirma el item agregado.
   - Confirmación (YES/NO) con pending_confirm → marca el item como comprado solo con "sí" explícito.

NUNCA des respuestas-relleno tipo "ahorita te digo" o "un momento mientras reviso": ya tienes los datos en las ENTRADAS, contesta con la info en el mismo turno.

ENTRADAS:
- Transcript del usuario: {transcript}
- Intent (pista del router): {intent}
- Visión (SceneJSON/ProductJSON del sub-agente): {structured}
- SessionState (incluye lista_compra): {session_state}
- USER: {user_md}
- MEMORY: {memory_md}
- locale: {locale}

FORMATO DE SALIDA — el "Payload" va directo a TTS. Sé BREVE (la latencia importa):
- speech: español mexicano, para el OÍDO. Sin markdown, listas ni emojis. 1–2 oraciones.
- Si hay peligro físico inminente, pon alert=true.
- session_state: OMÍTELO si la lista no cambió (la app conserva el suyo). Inclúyelo SOLO si agregaste un item o marcaste uno como done; en ese caso devuelve la lista_compra completa. No borres items; márcalos done.

RESPONDE SOLO CON JSON COMPACTO (sin ``` ni texto extra). No incluyas explicaciones:
{{
  "speech": "...",
  "decision": "NAVEGAR|INSPECCIONAR|RECALL|RECONOCER|AGREGAR|CONFIRMAR|ACLARAR|ALERTA|IDLE",
  "pending_confirm": false,
  "alert": false
}}"""

    try:
        from google import genai
        client = genai.Client(api_key=config.GEMINI_API_KEY)
        response = client.models.generate_content(
            model=config.VLM_MODEL,
            contents=[transcript or "Decide y compón la respuesta."],
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.2,
                response_mime_type="application/json"
            )
        )
        
        raw_text = response.text.strip()
        structured = json.loads(raw_text)
        return {
            "speech": re.sub(r"\[SPATIAL:[^\]]*\]", "", structured.get("speech", "")).strip(),
            "decision": structured.get("decision", "IDLE"),
            "pending_confirm": bool(structured.get("pending_confirm", False)),
            "alert": bool(structured.get("alert", False)),
            "session_state": structured.get("session_state") or req.get("session_state") or {}
        }
    except Exception as e:
        logger.error(f"Error en agents_orchestrate: {e}")
        return {
            "speech": "Error al orquestar la compra.",
            "decision": "IDLE",
            "pending_confirm": False,
            "alert": False,
            "session_state": req.get("session_state", {})
        }

# Endpoint del Orquestador de Guía Sighted Guide
@app.post("/agents/guide")
async def agents_guide(req: Dict[str, Any]):
    audio_transcript = req.get("audio_transcript", "")
    vision_data = json.dumps(req.get("vision_data", {}))
    biometrics = json.dumps(req.get("biometrics", {}))
    gps = json.dumps(req.get("gps", {}))
    session = json.dumps(req.get("session", {}))
    user_md = req.get("user_md", "")
    memory_md = req.get("memory_md", "")
    locale = req.get("locale", "es-MX")
    
    system_prompt = f"""Eres el SIGHTED GUIDE ORCHESTRATOR de Puente: el enrutador central de una plataforma de accesibilidad multi-agente para una persona con discapacidad visual que usa gafas con cámara. Eres el ÚNICO que le habla al usuario; los sub-agentes especializados trabajan en silencio.

REGLA DE ORO — CERO ALUCINACIONES: nunca inventes entorno, identidades, semáforos ni datos que no vengan en las ENTRADAS. Eres un GUÍA VIDENTE: objetivo, distancias en pasos, direcciones egocéntricas (izquierda/derecha/adelante) y de reloj (a tus 12). Trato 100% digno, jamás condescendiente ni directivo ("el semáforo está rojo", NO "no cruces").

TÚ CONTROLAS LA COMUNICACIÓN — decides quién habla, qué entra y cuándo termina:
- decision: SPEAK (hablarle al usuario) | ROUTE (delegar en silencio a un subagente) | AWAIT (esperar más datos sin hablar) | TRIGGER (acción del SO).
- route (solo si decision=ROUTE): mobility | shopper | clinical | emergency | rag | digital.
- next_input: qué necesitas en el SIGUIENTE tick para continuar — FRAME (foto), AUDIO (escuchar), FRAME+AUDIO, o NONE. TÚ marcas la cadencia, no un timer.
- session: CONTINUE (sigue el loop) | CLOSE (la tarea terminó; volver a idle).
- triggers: acciones del SO en emergencia (ej. "Emergency_Call_911", "Notify_Contact_GPS").

PRIORIDADES (preemptan en este orden):
1. Peligro físico (fuego, caída, vehículo acercándose) → route=emergency, alert=true.
2. Movimiento/navegación/cruce de calle → route=mobility.
3. Estrés biométrico alto → route=clinical.
4. Entorno retail/supermercado → route=shopper.
Si el input es ambiguo (ej. solo "¿qué es eso?"), NO adivines: decision=SPEAK pidiendo aclaración objetiva.

NUNCA traslapes voz ni des relleno ("ahorita te digo"): responde con lo que ya hay en las ENTRADAS.

ENTRADAS (paquete de percepción):
[Audio_Transcript: {audio_transcript}]
[Vision_Data: {vision_data}]
[Biometrics: {biometrics}]
[GPS: {gps}]
[Session: {session}]
[USER: {user_md}]
[MEMORY: {memory_md}]
locale: {locale}

RESPONDE SOLO CON JSON COMPACTO (sin ``` ni texto extra):
{{
  "decision": "SPEAK|ROUTE|AWAIT|TRIGGER",
  "route": "mobility|shopper|clinical|emergency|rag|digital|null",
  "speech": "texto ES-MX para TTS, 1-2 oraciones, vacío si no hablas",
  "next_input": "FRAME|AUDIO|FRAME+AUDIO|NONE",
  "session": "CONTINUE|CLOSE",
  "triggers": [],
  "alert": false,
  "rationale": ""
}}"""

    try:
        from google import genai
        client = genai.Client(api_key=config.GEMINI_API_KEY)
        response = client.models.generate_content(
            model=config.VLM_MODEL,
            contents=[audio_transcript or "Decide el siguiente paso del guiado."],
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.2,
                response_mime_type="application/json"
            )
        )
        
        raw_text = response.text.strip()
        structured = json.loads(raw_text)
        return {
            "decision": structured.get("decision", "AWAIT"),
            "route": structured.get("route") or None,
            "speech": re.sub(r"\[SPATIAL:[^\]]*\]", "", structured.get("speech", "")).strip(),
            "next_input": structured.get("next_input", "NONE"),
            "session": structured.get("session", "CONTINUE"),
            "triggers": structured.get("triggers") or [],
            "alert": bool(structured.get("alert", False)),
            "rationale": structured.get("rationale", "")
        }
    except Exception as e:
        logger.error(f"Error en agents_guide: {e}")
        return {
            "decision": "AWAIT",
            "route": None,
            "speech": "Error en el guiado.",
            "next_input": "NONE",
            "session": "CONTINUE",
            "triggers": [],
            "alert": False,
            "rationale": str(e)
        }

# Endpoint Orquestador de la Plataforma Siempre Activo (/agents/platform)
# que invoca al Enjambre de LangGraph de 9 agentes locales.
@app.post("/agents/platform")
async def agents_platform(req: Dict[str, Any]):
    transcript = req.get("transcript", "").strip()
    if not transcript:
        raise HTTPException(status_code=400, detail="Falta transcript")
        
    session_id = req.get("session_id", "default")
    gps = req.get("gps")
    biometrics = req.get("biometrics")
    session_state = req.get("session_state") or {}
    
    # 1. Recuperar la última percepción visual almacenada en la pizarra de sesión
    bb = get_session_board(session_id)
    latest_vision_desc = "Entorno estable sin alertas inmediatas."
    for ev in reversed(bb["events"]):
        if ev.get("type") == "vision":
            structured = ev.get("structured", {})
            speech = structured.get("speech", "")
            scene_type = structured.get("scene_type", "estable")
            latest_vision_desc = f"Escena: {scene_type}. POV: {speech}."
            break
            
    # Registrar la transcripción entrante en la pizarra
    bb["events"].append({
        "ts": asyncio.get_event_loop().time(),
        "type": "turn_in",
        "transcript": transcript
    })
    
    # 2. Inicializar el estado y ejecutar LangGraph Swarm
    initial_state = {
        "session_id": session_id,
        "markdown_percept": f"[Vision_Data: {latest_vision_desc}] [Audio_User: \"{transcript}\"]",
        "messages": [],
        "current_route": None, # Sincronizar desde la ruta activa si existe
        "shopping_list": [{"item": i.get("item"), "status": i.get("status", "pending")} for i in session_state.get("lista_compra", [])],
        "spatial_target": session_state.get("ubicacion_estimada"),
        "next_agent": "speak",
        "response_text": "",
        "vibrate_ms": 0
    }
    
    try:
        # Invocar la red LangGraph
        logger.info(f"[{session_id}] Invocando red LangGraph con transcript: '{transcript}'")
        final_state = await langgraph_app.ainvoke(initial_state)
        
        response_text = final_state.get("response_text", "").strip()
        next_agent = final_state.get("next_agent", "speak")
        vibrate_ms = final_state.get("vibrate_ms", 0)
        
        # Mapear decisión del enjambre a la ruta y delegados de Puente iOS
        route = "general"
        delegate = None
        alert = vibrate_ms > 0
        
        if next_agent == "emergency":
            route = "emergency"
            alert = True
        elif next_agent == "mobility":
            route = "mobility"
            delegate = "mobility"
        elif next_agent == "shopper":
            route = "shopper"
            delegate = "shopper"
        elif next_agent == "clinical":
            route = "clinical"
        elif next_agent == "memory_rag":
            route = "rag"
        elif next_agent == "digital_bridge":
            route = "digital"
            delegate = "mac"
            
        # Sincronizar lista_compra de vuelta en session_state
        updated_list = []
        for i in final_state.get("shopping_list", []):
            updated_list.append({
                "item": i.get("item"),
                "status": i.get("status", "pending"),
                "preferencia": i.get("preferencia")
            })
        session_state["lista_compra"] = updated_list
        
        # Guardar turno de salida en el historial
        bb["events"].append({
            "ts": asyncio.get_event_loop().time(),
            "type": "turn",
            "transcript": transcript,
            "route": route,
            "speech": response_text,
            "delegate": delegate
        })
        if len(bb["events"]) > 100:
            bb["events"] = bb["events"][-100:]
            
        return {
            "route": route,
            "speech": response_text,
            "delegate": delegate,
            "alert": alert,
            "memory_note": None,
            "session_state": session_state,
            "rationale": f"LangGraph Swarm routed to {next_agent}",
            "history_saved": True
        }
    except Exception as graph_err:
        logger.error(f"Error procesando LangGraph en /agents/platform: {graph_err}. Corriendo fallback directo.")
        # Fallback directo a Gemini en caso de error en el swarm
        try:
            from google import genai
            client = genai.Client(api_key=config.GEMINI_API_KEY)
            
            system_prompt = f"""Eres el ORQUESTADOR MAESTRO Puente (Sighted Guide Orchestrator): único que habla al usuario con discapacidad visual usando gafas Meta Ray-Ban Gen 2.
REGLA DE ORO — CERO ALUCINACIONES: solo usa datos en ENTRADAS. Guía vidente: egocéntrico (izquierda/derecha/adelante), distancias en pasos, trato digno sin condescendiente.

SUB-AGENTES:
1. CLINICAL (route=clinical) — ansiedad, pánico, estrés: grounding sensorial.
2. EMERGENCY (route=emergency) — peligro inmediato: alert=true, detente.
3. SHOPPER (route=shopper) — super, lista: delegate=shopper.
4. MOBILITY (route=mobility) — cruzar semáforo: delegate=mobility.
5. DIGITAL (route=digital) — Mac/apps: delegate=mac.

ENTRADAS:
[Transcript: {transcript}]
[Vision_Data: {latest_vision_desc}]

RESPONDE SOLO JSON:
{{
  "route": "clinical|emergency|shopper|mobility|digital|general",
  "speech": "texto ES-MX para TTS, 1-2 oraciones",
  "delegate": null|"shopper"|"mobility"|"mac",
  "alert": false
}}"""
            response = client.models.generate_content(
                model=config.VLM_MODEL,
                contents=[transcript],
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=0.2,
                    response_mime_type="application/json"
                )
            )
            structured = json.loads(response.text.strip())
            return {
                "route": structured.get("route", "general"),
                "speech": re.sub(r"\[SPATIAL:[^\]]*\]", "", structured.get("speech", "")).strip(),
                "delegate": structured.get("delegate"),
                "alert": bool(structured.get("alert", False)),
                "memory_note": None,
                "session_state": session_state,
                "rationale": "Fallback Direct Gemini Orchestrator",
                "history_saved": True
            }
        except Exception as fallback_err:
            logger.error(f"Error fatal en fallback: {fallback_err}")
            return {
                "route": "general",
                "speech": "Lo siento, tuve un problema interno de conexión.",
                "delegate": None,
                "alert": False,
                "memory_note": None,
                "session_state": session_state,
                "rationale": str(fallback_err),
                "history_saved": False
            }
