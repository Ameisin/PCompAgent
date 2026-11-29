import os

import requests
import streamlit as st
from dotenv import load_dotenv

# Carga front/.env sin depender de desde dónde se ejecute Streamlit.
load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))

BASE = os.getenv("API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
API_KEY = os.getenv("API_KEY", "")
TIMEOUT_S = 330  # algo más que ASK_TIMEOUT_SECONDS del servicio
TIMEOUT_HEALTH_S = 90  # el free tier de Render duerme el servicio y despertarlo tarda cerca de un minuto

MENSAJES_ERROR = {
    401: "La API key no es correcta.",
    429: "Has hecho demasiadas peticiones. Espera un minuto.",
    503: "La API no tiene API_KEY configurada.",
    504: "El turno tardó demasiado y se cortó.",
}


def llamar(metodo: str, ruta: str, **kwargs) -> dict:
    """Llama a la API con la clave en query y traduce los errores a mensajes."""
    try:
        r = requests.request(
            metodo, BASE + ruta, params={"api_key": API_KEY}, timeout=TIMEOUT_S, **kwargs
        )
    except requests.RequestException as e:
        raise RuntimeError(f"No puedo conectar con la API en {BASE}.") from e
    if r.status_code >= 400:
        raise RuntimeError(MENSAJES_ERROR.get(r.status_code, f"Error {r.status_code} de la API."))
    return r.json()


def estado_api() -> dict | None:
    """Devuelve el JSON de /health, o None si la API no responde."""
    try:
        r = requests.get(BASE + "/health", timeout=TIMEOUT_HEALTH_S)
    except requests.RequestException:
        return None
    return r.json() if r.status_code == 200 else None


def enviar_pregunta(pregunta: str) -> None:
    try:
        out = llamar("POST", "/ask", json={
            "pregunta": pregunta,
            "thread_id": st.session_state.thread_id,
            "auto_aprobar": False,  # así el plan se pausa y aprobamos desde el front
        })
    except RuntimeError as e:
        st.session_state.error = str(e)
        return
    st.session_state.thread_id = out["thread_id"]
    st.session_state.pendiente = out["pendiente_hitl"]
    st.session_state.ultima_respuesta = out["respuesta"]


def decidir(aprobado: bool) -> None:
    try:
        out = llamar("POST", "/approve", json={
            "thread_id": st.session_state.thread_id,
            "aprobado": aprobado,
        })
    except RuntimeError as e:
        st.session_state.error = str(e)
        return
    st.session_state.pendiente = out["pendiente_hitl"]
    st.session_state.ultima_respuesta = out["respuesta"]


def historial() -> list[dict]:
    """Mensajes del hilo guardados en Postgres (GET /threads/{id}/messages)."""
    if not st.session_state.thread_id:
        return []
    try:
        return llamar("GET", f"/threads/{st.session_state.thread_id}/messages")
    except RuntimeError as e:
        st.session_state.error = str(e)
        return []


# Estado de la sesión del navegador
st.session_state.setdefault("thread_id", None)
st.session_state.setdefault("pendiente", False)
st.session_state.setdefault("ultima_respuesta", None)
st.session_state.setdefault("error", None)

with st.sidebar:
    st.header("Conexión")
    with st.spinner("Conectando con la API (si estaba dormida tarda hasta un minuto)..."):
        salud = estado_api()
    if salud:
        st.success("API disponible")
        st.caption(f"Almacenamiento: {salud.get('storage', 'desconocido')}")
    else:
        st.error("API no disponible")
    st.caption(BASE)

    st.markdown("**Thread ID**")
    st.code(st.session_state.thread_id or "sin conversación")

    if st.button("🆕 Nueva conversación"):
        st.session_state.thread_id = None
        st.session_state.pendiente = False
        st.session_state.ultima_respuesta = None
        st.session_state.error = None

st.title("Asesor de PC")

pregunta = st.chat_input("Escribe tu pregunta")
if pregunta:
    enviar_pregunta(pregunta)

# El historial sale de Postgres a través de la API, no de la memoria del navegador.
mensajes = historial()
for m in mensajes:
    with st.chat_message(m["role"]):
        st.write(m["content"])

# Una respuesta que la API no guarda (por ejemplo, el aviso de max_turns) se enseña igual.
ultima = st.session_state.ultima_respuesta
if ultima and (not mensajes or mensajes[-1]["content"] != ultima):
    with st.chat_message("assistant"):
        st.write(ultima)

err = st.session_state.pop("error", None)
if err:
    st.error(err)

if st.session_state.pendiente:
    st.info("Hay un plan pendiente de aprobación.")
    col1, col2 = st.columns(2)
    col1.button("✅ Aprobar", on_click=decidir, args=(True,), use_container_width=True)
    col2.button("❌ Rechazar", on_click=decidir, args=(False,), use_container_width=True)