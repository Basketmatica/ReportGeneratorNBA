"""
streamlit_app.py — Generador de Reportes NBA · Basketmática

Diseñado para vivir EMBEBIDO en basketmatica.com dentro de un iframe.
El tema base lo define .streamlit/config.toml; aquí va solo lo que config.toml
no puede: tipografías reales de marca, chrome oculto, espaciados y jerarquía
de botones.

Secrets (Streamlit Cloud → Settings → Secrets):
    BALLDONTLIE_API_KEY = "..."        # datos NBA (gratis, app.balldontlie.io)
    GROQ_API_KEY = "..."               # análisis LLM (gratis, console.groq.com)
    # Respaldos gratuitos (ver README):
    # CLOUDFLARE_API_KEY = "..."
    # CLOUDFLARE_BASE_URL = "https://api.cloudflare.com/client/v4/accounts/<ID>/ai/v1"
    # CEREBRAS_API_KEY = "..."
    # Límite ampliado para suscriptores de la newsletter:
    # BEEHIIV_API_KEY = "..."
    # BEEHIIV_PUBLICATION_ID = "..."
    # Recuento anónimo de informes y avisos de límite:
    # GOATCOUNTER_TOKEN = "..."
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import time
import uuid

import streamlit as st

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s │ %(levelname)-7s │ %(name)s │ %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("nba-report")

from acceso import (  # noqa: E402
    LIMITE_ANONIMO,
    LIMITE_SUSCRIPTOR,
    TTL_INFORME_S,
    ComprobacionFallida,
    Credenciales,
    Cuotas,
    contar,
    evento_informe,
    evento_limite,
    ip_cliente,
)
from informe_comun import SinEstadisticas, generar_pdf, nombre_fichero  # noqa: E402
from llm_client import SinCapacidad, cargar_proveedores  # noqa: E402
from nba_data import obtener_datos_jugador  # noqa: E402
from report_nba import COMPETICION, preparar_informe  # noqa: E402

SERVICIOS_URL = "https://basketmatica.com/servicios"

# ─── Design tokens (espejo de :root en global.css) ────────────────────────────
BG = "#F4EFE5"
SURFACE = "#FBF8F0"
LINE = "#E2D8C4"
INK = "#221A10"
INK_SOFT = "#6E5E46"
BRAND = "#583C14"
BRAND_600 = "#6F4F22"
ACCENT = "#1F8A74"
ACCENT_600 = "#176B5A"
SPOT = "#E8772E"

FONT_DISPLAY = "'Space Grotesk', ui-sans-serif, system-ui, sans-serif"
FONT_BODY = "'Source Serif 4', Georgia, 'Times New Roman', serif"
FONT_MONO = "'IBM Plex Mono', ui-monospace, Consolas, monospace"

st.set_page_config(
    page_title="Generador de Reportes NBA · Basketmática",
    page_icon="🏀",
    layout="centered",
    initial_sidebar_state="collapsed",
)

st.markdown(
    f"""
    <style>
      @import url('https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=Source+Serif+4:opsz,wght@8..60,400;8..60,600&display=swap');

      /* ── Chrome de Streamlit fuera: dentro del iframe delata la app ajena ── */
      #MainMenu, footer, header[data-testid="stHeader"],
      [data-testid="stDecoration"], .stAppDeployButton {{ display: none !important; }}

      .block-container {{
        padding-top: 1.2rem !important;
        padding-bottom: 1.2rem !important;
        max-width: 620px;
      }}

      /* ── Los dos dialectos: EDITORIAL (serif) prosa, DATO (sans) UI ── */
      html, body, [data-testid="stAppViewContainer"], p, li {{
        font-family: {FONT_BODY};
      }}
      label, .stButton button, .stDownloadButton button, .stFormSubmitButton button,
      .bm-kicker, .bm-title, .bm-meta, [data-testid="stExpander"] summary {{
        font-family: {FONT_DISPLAY} !important;
      }}
      code, pre, .stJson {{ font-family: {FONT_MONO} !important; }}

      /* ── Cabecera del módulo ── */
      .bm-kicker {{
        color: {ACCENT_600};
        text-transform: uppercase;
        letter-spacing: 2.5px;
        font-size: .72rem;
        font-weight: 700;
        margin: 0 0 .2rem;
      }}
      .bm-title {{
        font-size: 1.35rem;
        font-weight: 700;
        color: {BRAND};
        margin: 0 0 1.1rem;
        padding-bottom: .6rem;
        border-bottom: 2px solid {ACCENT};
      }}

      /* ── Inputs ── */
      .stTextInput input {{
        background: {SURFACE};
        border: 1px solid {LINE};
        border-radius: 10px;
        color: {INK};
      }}
      .stTextInput input:focus {{
        border-color: {ACCENT};
        box-shadow: 0 0 0 2px rgba(31, 138, 116, .20);
      }}
      .stTextInput input::placeholder {{ color: {INK_SOFT}; opacity: .75; }}

      /* ── Botones: teal genera, espresso descarga ── */
      .stButton button, .stDownloadButton button, .stFormSubmitButton button {{
        border: none !important;
        border-radius: 10px;
        font-weight: 700;
        letter-spacing: .3px;
        width: 100%;
        padding: .62rem;
        transition: background .15s ease;
      }}
      .stButton button, .stFormSubmitButton button {{
        background: {ACCENT} !important; color: {SURFACE} !important;
      }}
      .stButton button:hover, .stFormSubmitButton button:hover {{
        background: {ACCENT_600} !important;
      }}
      .stFormSubmitButton button p {{ color: {SURFACE} !important; }}
      .stDownloadButton button p {{ color: {SURFACE} !important; }}
      .stDownloadButton button {{ background: {BRAND} !important; color: {SURFACE} !important; }}
      .stDownloadButton button:hover {{ background: {BRAND_600} !important; }}

      /* ── Alerts: filete de marca ── */
      [data-testid="stAlert"] {{
        background: {SURFACE} !important;
        border: 1px solid {LINE} !important;
        border-left: 3px solid {ACCENT} !important;
        border-radius: 10px;
        color: {INK} !important;
      }}
      [data-testid="stAlert"]:has([data-testid="stAlertContentError"]) {{
        border-left-color: {SPOT} !important;
      }}

      .bm-meta {{ font-size: .82rem; color: {INK_SOFT}; margin: .2rem 0 .8rem; }}

      .bm-nota {{
        border: 1px solid {LINE};
        border-left: 3px solid {LINE};
        border-radius: 10px;
        padding: .6rem .9rem;
        background: {SURFACE};
        font-size: .8rem;
        color: {INK_SOFT};
        margin-top: 1.4rem;
        line-height: 1.55;
      }}

      [data-testid="stExpander"] details {{
        border: 1px solid {LINE};
        border-radius: 10px;
        background: {SURFACE};
      }}

      .stSpinner > div {{ border-top-color: {ACCENT} !important; }}
    </style>
    """,
    unsafe_allow_html=True,
)


# ─── Cachés y utilidades ──────────────────────────────────────────────────────


@st.cache_data(ttl=60 * 60 * 6, show_spinner=False)
def datos_jugador(nombre_normalizado: str):
    return obtener_datos_jugador(nombre_normalizado)


@st.cache_data(ttl=TTL_INFORME_S, max_entries=400, show_spinner=False)
def informe_pdf(vista_json: str, _proveedores: list) -> bytes:
    # Clave = lo que pinta el informe: si cambian las estadísticas, se regenera.
    return generar_pdf(json.loads(vista_json), COMPETICION, _proveedores)


@st.cache_resource
def cuotas() -> Cuotas:
    return Cuotas()


def secretos() -> dict:
    try:
        return {**os.environ, **st.secrets}
    except FileNotFoundError:  # sin secrets.toml, solo variables de entorno
        return dict(os.environ)


def identificar(correo: str, cred: Credenciales | None) -> tuple[str, int]:
    """(identidad, límite diario) de quien pide el informe."""
    sesion = st.session_state.setdefault("sesion", uuid.uuid4().hex)
    ip = ip_cliente(dict(st.context.headers), st.context.ip_address)
    visitante = cuotas().visitante(ip, sesion)
    if correo.strip() and cred:
        try:
            if cuotas().es_suscriptor(correo, visitante, cred):
                return cuotas().identidad_suscriptor(correo), LIMITE_SUSCRIPTOR
            st.info(
                "No encontramos ese correo entre los suscriptores. "
                f"[Suscríbete gratis]({COMPETICION.enlace_newsletter('app', 'no-suscrito')}) "
                "y vuelve a probar en un par de minutos."
            )
        except ValueError as exc:
            st.warning(str(exc))
        except ComprobacionFallida as exc:
            logger.warning("Beehiiv no responde: %s", exc)
            st.warning(
                "Ahora mismo no podemos comprobar la suscripción: se aplica el límite "
                "sin registro."
            )
    return visitante, LIMITE_ANONIMO


def avisar_sin_cupo(limite: int, cred: Credenciales | None) -> None:
    if limite == LIMITE_ANONIMO and cred:
        st.warning(
            f"Has llegado a los {limite} informes nuevos de hoy. Con la newsletter "
            f"(gratis) tienes hasta {LIMITE_SUSCRIPTOR} al día: escribe tu correo arriba."
        )
        st.link_button(
            "Suscribirme a la newsletter",
            COMPETICION.enlace_newsletter("app", "limite"),
        )
    else:
        st.warning(
            f"Has llegado a los {limite} informes nuevos de hoy. Mañana tienes más."
        )


# ─── Rate limit por sesión (anti-ráfaga, no anti-uso) ──────────────────────────
#
# Objetivo: no penalizar a una persona que genera muchos informes a ritmo
# humano (uno, lee, descarga, pasa al siguiente...), pero cortar ráfagas tipo
# script que agotarían el cupo gratuito de los proveedores de LLM en segundos.
# Vive en st.session_state, así que es por sesión de navegador: nunca bloquea
# a otras personas ni al resto de sesiones.
RATE_LIMIT_VENTANA_S = 300  # ventana deslizante: 5 minutos
RATE_LIMIT_MAX_EN_VENTANA = 5  # informes permitidos dentro de esa ventana
RATE_LIMIT_INTERVALO_MIN_S = 5  # separación mínima entre dos generaciones


def _rate_limit_espera() -> float:
    """Segundos que hay que esperar antes de generar otro informe (0 = ya se puede)."""
    ahora = time.monotonic()
    ts = st.session_state.setdefault("informes_ts", [])
    ts[:] = [t for t in ts if ahora - t < RATE_LIMIT_VENTANA_S]

    if ts and ahora - ts[-1] < RATE_LIMIT_INTERVALO_MIN_S:
        return RATE_LIMIT_INTERVALO_MIN_S - (ahora - ts[-1])
    if len(ts) >= RATE_LIMIT_MAX_EN_VENTANA:
        return RATE_LIMIT_VENTANA_S - (ahora - ts[0])
    return 0.0


# ─── UI ───────────────────────────────────────────────────────────────────────

st.markdown(
    '<p class="bm-kicker">Basketmática · Herramienta</p>', unsafe_allow_html=True
)
st.markdown('<p class="bm-title">Genera tu reporte</p>', unsafe_allow_html=True)

cred = Credenciales.de(secretos())

with st.form("form-reporte"):
    nombre = st.text_input(
        "Nombre del jugador",
        placeholder="Ej. LeBron James, Santi Aldama…",
        max_chars=80,
    )
    correo = ""
    if cred:
        with st.expander(
            f"¿Sigues la newsletter? Hasta {LIMITE_SUSCRIPTOR} informes al día"
        ):
            correo = st.text_input(
                "Correo de suscripción", placeholder="tu@correo.com", max_chars=254
            )
            st.caption(
                "Solo se usa para comprobar la suscripción; no se guarda. "
                f"[Suscribirme gratis]({COMPETICION.enlace_newsletter('app', 'formulario')})"
            )
    enviar = st.form_submit_button("Generar informe PDF")

if enviar:
    nombre = (nombre or "").strip()
    if len(nombre) < 2:
        st.error("Escribe un nombre válido (mínimo 2 caracteres).")
        st.stop()

    espera = _rate_limit_espera()
    if espera > 0:
        st.warning(
            f"⏳ Vas un poco rápido: espera unos {int(espera) + 1} s antes de "
            "generar otro informe. Así dejamos cupo del servicio de IA para "
            "el resto de gente que usa la herramienta."
        )
        st.stop()
    st.session_state["informes_ts"].append(time.monotonic())

    bdl = str(secretos().get("BALLDONTLIE_API_KEY", "")).strip()
    if bdl:
        os.environ["BALLDONTLIE_API_KEY"] = bdl

    proveedores = cargar_proveedores(secretos())

    try:
        with st.spinner("Buscando al jugador en balldontlie y ESPN…"):
            vista = preparar_informe(datos_jugador(nombre.lower()))

        jugador = vista.get("jugador", {})
        nombre_jugador = jugador.get("Nombre") or nombre
        temporada = (vista.get("temporada") or {}).get("etiqueta", "")
        st.markdown(
            f'<p class="bm-meta"><strong>{html.escape(nombre_jugador)}</strong> · '
            f"{html.escape(jugador.get('Equipo', '—'))}"
            + (f" · Temporada {html.escape(temporada)}" if temporada else "")
            + "</p>",
            unsafe_allow_html=True,
        )

        vista_json = json.dumps(vista, ensure_ascii=False)
        informe = hashlib.sha256(vista_json.encode()).hexdigest()
        identidad, limite = identificar(correo, cred)
        reserva = cuotas().reservar(identidad, limite, informe)
        suscriptor = limite == LIMITE_SUSCRIPTOR

        if reserva is None:
            contar(evento_limite(COMPETICION.siglas, suscriptor), secretos())
            avisar_sin_cupo(limite, cred)
        else:
            try:
                with st.spinner("Redactando el análisis y montando el PDF… (~10-25 s)"):
                    pdf = informe_pdf(vista_json, proveedores)
            except BaseException:
                if reserva:
                    cuotas().liberar(identidad, informe)
                raise
            cuotas().confirmar(informe)
            if reserva:
                numero = cuotas().gastados(identidad)
                contar(
                    evento_informe(COMPETICION.siglas, suscriptor, numero), secretos()
                )

            st.download_button(
                label="⬇  Descargar informe PDF",
                data=pdf,
                file_name=f"{nombre_fichero(nombre_jugador)}_Report.pdf",
                mime="application/pdf",
                on_click="ignore",
            )
            st.caption(
                f"Te quedan {cuotas().restantes(identidad, limite)} informes nuevos hoy."
            )

            with st.expander("Ver datos del informe (JSON)"):
                st.json({k: v for k, v in vista.items() if k not in ("foto", "alias")})

    except SinEstadisticas as exc:
        datos_jugador.clear(
            nombre.lower()
        )  # que el reintento vuelva a consultar la fuente
        st.error(str(exc))
    except ValueError as exc:
        st.error(str(exc))
    except EnvironmentError as exc:
        st.error(str(exc))
    except SinCapacidad as exc:
        logger.warning("Sin cuota de LLM disponible: %s", exc)
        st.warning(
            "⏳ **Ahora mismo hay más demanda de la que podemos atender.** El "
            "análisis lo redacta un servicio de IA con cupo gratuito y está al "
            "límite. Vuelve a intentarlo en unos minutos; los informes ya generados "
            "se descargan al instante."
        )
    except RuntimeError as exc:
        logger.warning("Error transitorio generando informe: %s", exc)
        st.error(
            "No hemos podido generar el informe en este momento. "
            "Inténtalo de nuevo en unos segundos."
        )
    except Exception:
        logger.exception("Error inesperado generando informe para '%s'", nombre)
        st.error("Error interno al generar el informe. Inténtalo de nuevo más tarde.")

st.markdown(
    '<div class="bm-nota">Las cifras salen de balldontlie y de ESPN; los '
    "percentiles y los perfiles parecidos los calcula Basketmática con las "
    "estadísticas de toda la liga. La IA solo redacta el texto sobre esos datos. "
    f"Informes nuevos al día: {LIMITE_ANONIMO} sin registro, {LIMITE_SUSCRIPTOR} "
    "con la newsletter.<br>¿Informes de equipo o de rival para tu club? "
    f'<a href="{SERVICIOS_URL}" target="_blank">basketmatica.com/servicios</a></div>',
    unsafe_allow_html=True,
)
