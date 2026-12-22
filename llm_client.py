"""
llm_client.py — Capa de LLM intercambiable para los generadores de Basketmática.

Este archivo es IDÉNTICO en ReportGeneratorACB y ReportGeneratorNBA.

Todos los proveedores exponen una API compatible con OpenAI (chat/completions),
así que un único cliente sirve para todos. La cadena se configura por
secrets/env y cada modelo es un eslabón: en los free tier el cupo es por modelo,
así que encadenar varios del mismo proveedor suma capacidad.

    LLM_PROVIDERS = "groq,cloudflare,cerebras"      # orden de intento
    GROQ_API_KEY = "..."
    GROQ_MODEL = "openai/gpt-oss-120b,qwen/qwen3.8-27b"   # lista opcional
    CLOUDFLARE_API_KEY = "..."
    CLOUDFLARE_BASE_URL = "https://api.cloudflare.com/client/v4/accounts/<ID>/ai/v1"
    CEREBRAS_API_KEY = "..."

El cliente pide SIEMPRE una respuesta JSON; el HTML lo monta Python.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

import httpx

logger = logging.getLogger(__name__)

ORDEN_POR_DEFECTO = "groq,cloudflare,cerebras"

PRESETS: Dict[str, Dict[str, str]] = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        # Qwen redacta mejor pero es «preview»: detrás van dos modelos estables.
        "model": "qwen/qwen3.8-27b,openai/gpt-oss-120b,openai/gpt-oss-20b",
        "key_name": "GROQ_API_KEY",
    },
    "cloudflare": {
        "base_url": "",  # lleva el ID de la cuenta: CLOUDFLARE_BASE_URL
        "model": "@cf/openai/gpt-oss-120b",
        "key_name": "CLOUDFLARE_API_KEY",
    },
    "cerebras": {
        "base_url": "https://api.cerebras.ai/v1",
        "model": "gpt-oss-120b",
        "key_name": "CEREBRAS_API_KEY",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "google/gemma-4-31b-it:free",
        "key_name": "OPENROUTER_API_KEY",
    },
}

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)
_PIENSA_RE = re.compile(r"<think>.*?</think>", re.S)

# Esperas cortas ante 429: los límites por minuto se liberan en segundos; si el
# proveedor pide esperar más (p. ej. cupo diario agotado), pasamos al siguiente.
MAX_REINTENTOS_429 = 2
ESPERA_MAX_429_S = 12.0
_SIN_CUPO = (402, 413, 429)


def _espera_429(r: httpx.Response, reintento: int) -> Optional[float]:
    try:
        espera = float(r.headers.get("retry-after", ""))
    except ValueError:
        espera = 2.0 * (reintento + 1)
    return espera + 0.5 if espera <= ESPERA_MAX_429_S else None


class SinCapacidad(RuntimeError):
    """Todos los proveedores han agotado su cuota (429/413) o no tienen saldo (402)."""


@dataclass
class ProviderConfig:
    name: str
    base_url: str
    model: str
    api_key: str


def cargar_proveedores(secrets: Dict[str, Any]) -> List[ProviderConfig]:
    """
    Construye la cadena desde secrets/env (`st.secrets` u `os.environ`), en el
    orden de LLM_PROVIDERS, con un eslabón por modelo de `<PROVEEDOR>_MODEL`.
    Se saltan los proveedores sin clave o sin URL.
    """
    orden = str(secrets.get("LLM_PROVIDERS", ORDEN_POR_DEFECTO))
    provs: List[ProviderConfig] = []
    for nombre in [p.strip().lower() for p in orden.split(",") if p.strip()]:
        preset = PRESETS.get(nombre)
        if not preset:
            logger.warning("Proveedor desconocido en LLM_PROVIDERS: %s", nombre)
            continue
        api_key = str(secrets.get(preset["key_name"], "")).strip()
        if not api_key:
            continue
        prefijo = nombre.upper()
        base_url = (
            str(secrets.get(f"{prefijo}_BASE_URL", preset["base_url"]))
            .strip()
            .rstrip("/")
        )
        if not base_url:
            logger.warning("%s: falta %s_BASE_URL", nombre, prefijo)
            continue
        modelos = str(secrets.get(f"{prefijo}_MODEL", preset["model"]))
        provs.extend(
            ProviderConfig(nombre, base_url, m.strip(), api_key)
            for m in modelos.split(",")
            if m.strip()
        )
    return provs


def _extraer_json(texto: str) -> Dict[str, Any]:
    """Parsea JSON tolerando razonamiento, fences de Markdown y texto alrededor."""
    texto = _PIENSA_RE.sub("", texto or "")
    texto = _FENCE_RE.sub("", texto.strip()).strip()
    try:
        datos = json.loads(texto)
    except json.JSONDecodeError:
        # Último recurso: primer bloque {...} balanceado.
        m = re.search(r"\{.*\}", texto, re.S)
        if not m:
            raise
        datos = json.loads(m.group(0))
    if not isinstance(datos, dict):
        raise ValueError("la respuesta no es un objeto JSON")
    return datos


def _extras(modelo: str) -> Dict[str, Any]:
    """Parámetros de razonamiento: menos razonamiento = más informes por cupo."""
    if "gpt-oss" in modelo:
        return {"reasoning_effort": "low"}
    if "qwen" in modelo:
        return {"reasoning_effort": "none"}
    return {}


def _variantes(
    prov: ProviderConfig,
    mensajes: List[Dict[str, str]],
    max_tokens: int,
    temperature: float,
    esquema: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """De la petición más estricta a la más simple: ante un 400 se prueba la siguiente."""
    tope = (
        "max_completion_tokens" if prov.name in ("groq", "cerebras") else "max_tokens"
    )
    base = {
        "model": prov.model,
        "temperature": temperature,
        tope: max_tokens,
        "messages": mensajes,
    }
    extras = _extras(prov.model)
    variantes = []
    if esquema:
        formato = {
            "type": "json_schema",
            "json_schema": {"name": "informe", "strict": True, "schema": esquema},
        }
        variantes.append({**base, **extras, "response_format": formato})
    variantes.append({**base, **extras, "response_format": {"type": "json_object"}})
    variantes.append(base)
    return variantes


def _uso(data: Dict[str, Any]) -> Dict[str, int]:
    uso = data.get("usage") or {}
    detalle = uso.get("prompt_tokens_details") or {}
    return {
        "entrada": uso.get("prompt_tokens") or 0,
        "cache": detalle.get("cached_tokens") or 0,
        "salida": uso.get("completion_tokens") or 0,
    }


def generar_json(
    prompt: str,
    proveedores: List[ProviderConfig],
    system: Optional[str] = None,
    max_tokens: int = 3000,
    temperature: float = 0.35,
    esquema: Optional[Dict[str, Any]] = None,
    validar: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Pide una respuesta JSON al primer modelo disponible; si falla (cupo, red,
    JSON inválido o `validar` la rechaza con ValueError), pasa al siguiente.

    Raises
    ------
    EnvironmentError  Ningún proveedor configurado.
    SinCapacidad      Todos sin cupo.
    RuntimeError      Todos fallaron.
    """
    if not proveedores:
        raise EnvironmentError(
            "Ningún proveedor de LLM configurado. Añade en Secrets al menos "
            "una clave: GROQ_API_KEY (gratis, console.groq.com)."
        )

    mensajes = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt}
    ]
    errores: List[str] = []
    sin_cuota: List[bool] = []
    for prov in proveedores:
        etiqueta = f"{prov.name}/{prov.model}"
        headers = {
            "Authorization": f"Bearer {prov.api_key}",
            "Content-Type": "application/json",
        }
        if prov.name == "openrouter":
            headers["HTTP-Referer"] = "https://basketmatica.com"
            headers["X-Title"] = "Basketmatica Report Generator"

        variantes = _variantes(prov, mensajes, max_tokens, temperature, esquema)
        variante = 0
        reintentos_429 = 0
        while True:
            try:
                r = httpx.post(
                    f"{prov.base_url}/chat/completions",
                    headers=headers,
                    json=variantes[variante],
                    timeout=httpx.Timeout(90.0, connect=10.0),
                )
            except httpx.HTTPError as exc:
                errores.append(f"{etiqueta}: red ({exc.__class__.__name__})")
                sin_cuota.append(False)
                break  # siguiente modelo
            if r.status_code == 200:
                try:
                    data = r.json()
                    contenido = data["choices"][0]["message"]["content"]
                    resultado = _extraer_json(contenido)
                    resultado["_modelo"] = etiqueta
                    resultado["_uso"] = _uso(data)
                    if validar:
                        resultado = validar(resultado)
                    logger.info(
                        "✓ Análisis generado con %s · tokens %s", etiqueta, _uso(data)
                    )
                    return resultado
                except (KeyError, IndexError, TypeError, ValueError) as exc:
                    errores.append(f"{etiqueta}: respuesta descartada ({exc})")
                    logger.warning("%s", errores[-1])
                    sin_cuota.append(False)
                    break
            if r.status_code == 400 and variante + 1 < len(variantes):
                variante += 1
                continue
            if r.status_code == 429:
                espera = _espera_429(r, reintentos_429)
                if espera is not None and reintentos_429 < MAX_REINTENTOS_429:
                    reintentos_429 += 1
                    logger.warning(
                        "%s: rate limit (429), reintento %d en %.1f s",
                        etiqueta, reintentos_429, espera,
                    )  # fmt: skip
                    time.sleep(espera)
                    continue
                errores.append(f"{etiqueta}: rate limit (429)")
            elif r.status_code == 413:
                errores.append(
                    f"{etiqueta}: petición mayor que el cupo por minuto (413)"
                )
            elif r.status_code == 402:
                # Cerebras: sin crédito (la prueba gratuita caduca a los 30 días).
                errores.append(f"{etiqueta}: sin saldo (402)")
            elif r.status_code in (401, 403):
                errores.append(f"{etiqueta}: clave inválida (HTTP {r.status_code})")
            else:
                errores.append(f"{etiqueta}: HTTP {r.status_code}")
            logger.warning("%s", errores[-1])
            sin_cuota.append(r.status_code in _SIN_CUPO)
            break  # siguiente modelo

    detalle = "Todos los proveedores de LLM fallaron: " + " · ".join(errores)
    if sin_cuota and all(sin_cuota):
        raise SinCapacidad(detalle)
    raise RuntimeError(detalle)
