"""
informe_comun.py — Núcleo común de los generadores de informes de Basketmática.

Este archivo es IDÉNTICO en ReportGeneratorACB y ReportGeneratorNBA. Tras
editarlo en uno, cópialo al otro y comprueba:

    diff ../ReportGeneratorACB/informe_comun.py ../ReportGeneratorNBA/informe_comun.py

Cada generador aporta solo lo propio de su fuente:

  * un `Competicion` (textos, columnas, métricas de liga y umbrales);
  * `construir_vista(player_data)`: los datos de su fuente con este esquema

        {
          "ids":       {"liga": id del jugador en la referencia de liga},
          "jugador":   {"Nombre", "Posición", "Equipo", "Dorsal", …perfil},
          "alias":     ["nombre legal", …],
          "foto":      "https://…",
          "temporada": {"etiqueta", "promedios", "rankings_liga"},
          "trayectoria": [{columna: valor}, …],       # más reciente primero
          "carrera":   {columna: valor},              # fila «Carrera» de la trayectoria
          "tiro":      [{"tipo", "clave", "ref", "anotados", "intentados", "acierto"}],
          "otros":     {etiqueta: valor},             # datos oficiales sin percentil
          "nota_temporada": "…",
          "muestras": {"temporada": {métrica: n}, "carrera": {métrica: n},
                       "trayectoria": [{métrica: n}, …]},   # opcional, ver `umbrales`
        }

Todo lo demás es común. El LLM recibe los datos que pinta el PDF y un verificador
descarta cualquier frase con una cifra que no esté entre ellos.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from informe_render import render_pdf
from llm_client import ProviderConfig, generar_json
from referencia import (
    MIN_POR_PARTIDO,
    Metrica,
    Referencia,
    contexto_liga,
    medianas,
    similares,
)

logger = logging.getLogger(__name__)

# El razonamiento cuenta como salida. Los free tier descuentan este tope del cupo
# por minuto antes de generar, así que no conviene pedir de más.
MAX_TOKENS_ANALISIS = 4000

Columnas = List[Tuple[str, str]]  # (clave en la vista, etiqueta de la tabla)


@dataclass(frozen=True)
class Competicion:
    nombre: str  # "Liga Endesa" · "NBA"
    fuente: str  # pie del PDF
    minutos_normalizacion: int  # 40 (FIBA) · 36 (NBA)
    pj_minimo: int  # por debajo, la temporada no cuenta para tendencias
    contexto_metricas: str  # viñetas del prompt propias de la fuente
    col_trayectoria: Columnas
    cifras_clave: Tuple[
        Tuple[str, str, str], ...
    ]  # (en promedios, etiqueta, en referencia)
    metricas_liga: Tuple[Metrica, ...]
    serie_evolucion: Tuple[str, str]  # (columna de la trayectoria, título del gráfico)
    # métrica → (muestra con fiabilidad 0,5, unidad). Sin umbrales no se marca nada.
    umbrales: Optional[Dict[str, Tuple[float, str]]] = None
    max_trayectoria: int = 8


# ─── Formato español ──────────────────────────────────────────────────────────

_VACIOS = (None, "", "–", "-", "—")
_DECIMAL_PUNTO = re.compile(r"(?<=\d)\.(?=\d)")
_PORCENTAJE = re.compile(r"(?<=\d)\s*%")


def formato_es(texto: str) -> str:
    """'47.3%' → '47,3 %'. Coma decimal y porcentaje con espacio, como acb.com."""
    return _PORCENTAJE.sub(" %", _DECIMAL_PUNTO.sub(",", texto))


def _mapear_textos(
    obj: Any, fn: Callable[[str], str], excluir: Tuple[str, ...] = ()
) -> Any:
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, list):
        return [_mapear_textos(x, fn, excluir) for x in obj]
    if isinstance(obj, dict):
        return {
            k: v
            if (k in excluir or str(k).startswith("_"))
            else _mapear_textos(v, fn, excluir)
            for k, v in obj.items()
        }
    return obj


def _sin_vacios(obj: Any) -> Any:
    if isinstance(obj, dict):
        limpio = {k: _sin_vacios(v) for k, v in obj.items()}
        return {
            k: v for k, v in limpio.items() if v not in _VACIOS and v != {} and v != []
        }
    if isinstance(obj, list):
        return [
            x for x in (_sin_vacios(v) for v in obj) if x not in _VACIOS and x != {}
        ]
    if isinstance(obj, (int, float)):
        return str(obj)
    return obj


def _columnas(stats: Optional[Dict[str, Any]], claves: List[str]) -> Dict[str, Any]:
    stats = stats or {}
    return {k: stats[k] for k in claves if stats.get(k) not in _VACIOS}


def temporada_corta(etiqueta: str) -> str:
    """'2026-27' → '26-27', como la trayectoria."""
    return etiqueta[2:] if re.match(r"^\d{4}-\d{2}$", etiqueta or "") else etiqueta


# ─── Muestra corta ────────────────────────────────────────────────────────────


def _cortas(muestras: Optional[Dict[str, float]], comp: Competicion) -> Dict[str, str]:
    """Métricas con fiabilidad n/(n+M) inferior a 0,5: {'%3P': '82 triples, fiabilidad 0,28'}."""
    out = {}
    for metrica, n in (muestras or {}).items():
        m, unidad = (comp.umbrales or {}).get(metrica, (0, ""))
        fiabilidad = (
            round(n / (n + m), 2) if m else 1
        )  # redondeada: es la que lee el usuario
        if fiabilidad < 0.5:
            out[metrica] = f"{n:.0f} {unidad}, fiabilidad {fiabilidad:.2f}".replace(
                ".", ","
            )
    return out


# ─── Vista del informe ────────────────────────────────────────────────────────


class SinEstadisticas(ValueError):
    """La fuente no ha dado ninguna estadística del jugador: no hay informe que hacer."""


def _alcance(liga: Dict[str, Any], comp: Competicion, etiqueta: str) -> str:
    texto = (
        f"{liga['comparados']} jugadores de la {comp.nombre} {etiqueta} con al menos "
        f"{MIN_POR_PARTIDO} minutos por partido de su equipo"
    )
    if liga.get("jornada"):
        fases = "liga regular y playoffs" if liga.get("playoffs") else "liga regular"
        texto += f" · {fases}, hasta la jornada {liga['jornada']}"
    return texto


def preparar_vista(
    vista: Dict[str, Any], comp: Competicion, ref: Optional[Referencia] = None
) -> Dict[str, Any]:
    """Recorta la vista a lo que pinta el PDF, le añade la liga y la pasa a formato español."""
    v = json.loads(json.dumps(vista, ensure_ascii=False))
    ident = str((v.pop("ids", None) or {}).get("liga") or "")
    muestras = v.pop("muestras", None) or {}
    nombre = (v.get("jugador") or {}).get("Nombre") or ""
    temporada = v.get("temporada") or {}
    if not v.get("trayectoria") and not _columnas(
        temporada.get("promedios"), [k for k, _, _ in comp.cifras_clave]
    ):
        raise SinEstadisticas(
            f"No hay estadísticas disponibles de {nombre or 'este jugador'} ahora mismo. "
            "Vuelve a intentarlo en unos minutos."
        )
    etiqueta = temporada.get("etiqueta", "")

    liga = None
    if ref:
        cifras = [(et, clave_ref) for _, et, clave_ref in comp.cifras_clave]
        liga = contexto_liga(
            ref, etiqueta, ident, nombre, comp.metricas_liga, cifras,
            comp.umbrales, comp.minutos_normalizacion,
        )  # fmt: skip

    promedios = temporada.get("promedios") or {}
    temporada["promedios"] = _columnas(promedios, [k for k, _, _ in comp.cifras_clave])
    temporada.pop("ratios", None)

    claves_tray = [k for k, _ in comp.col_trayectoria]
    trayectoria = v.get("trayectoria") or []
    total = len(trayectoria)
    v["trayectoria"] = [
        _columnas(t, claves_tray) for t in trayectoria[: comp.max_trayectoria]
    ]
    if total > comp.max_trayectoria:
        v["trayectoria_temporadas_totales"] = str(total)
    v["carrera"] = _columnas(v.get("carrera"), claves_tray)

    corta_tray: Dict[str, List[str]] = {}
    for t, m in zip(v["trayectoria"], muestras.get("trayectoria") or []):
        marcadas = [k for k in claves_tray if k in _cortas(m, comp) and k in t]
        if marcadas:
            corta_tray[t.get("Temporada", "")] = marcadas
    corta_carrera = [
        k for k in claves_tray if k in _cortas(muestras.get("carrera"), comp)
    ]
    if corta_tray or corta_carrera:
        v["muestra_corta"] = {"trayectoria": corta_tray, "carrera": corta_carrera}

    cortas_temporada = _cortas(muestras.get("temporada"), comp)
    tiro_liga = (liga or {}).get("tiro") or {}
    for fila in v.get("tiro") or []:
        fila.update(tiro_liga.get(fila.pop("ref", ""), {}))
        clave = fila.pop("clave", "")
        if clave in cortas_temporada:
            fila["muestra_corta"] = cortas_temporada[clave]

    if liga:
        # La TS% de la temporada de referencia sale de los totales, no de promedios
        # redondeados, siempre que la referencia esté al día.
        actual = v["trayectoria"][0] if v["trayectoria"] else {}
        pj = str(actual.get("PJ", actual.get("Partidos", "")))
        if liga["ts"] and actual.get("Temporada") == temporada_corta(etiqueta):
            if pj == str(liga["partidos"]):
                actual["TS%"] = liga["ts"]
        bloque = {
            "alcance": _alcance(liga, comp, etiqueta),
            "cifras": liga["cifras"],
            "metricas": liga["metricas"],
        }
        partidos_ficha = str(promedios.get("Partidos", ""))
        if partidos_ficha.isdigit() and int(partidos_ficha) != int(liga["partidos"]):
            bloque["desfase"] = (
                f"El perfil de liga recoge {liga['partidos']} partidos del jugador; "
                f"la ficha oficial, {partidos_ficha}."
            )
        if not liga["califica"]:
            bloque["aviso"] = (
                "No llega al mínimo de minutos para compararse: los percentiles son orientativos."
            )
        v["frente_a_la_liga"] = bloque

        temporadas = {t.get("Temporada") for t in v["trayectoria"]}
        v["mediana_ts_liga"] = {
            temporada_corta(t): f"{x:.1f}%"
            for t, x in sorted(medianas(ref, "ts").items())
            if temporada_corta(t) in temporadas
        }
        v["similares"] = similares(
            ref, etiqueta, ident, nombre, minutos=comp.minutos_normalizacion
        )

    return _mapear_textos(_sin_vacios(v), formato_es, excluir=("foto",))


# ─── Texto de la IA: normalización determinista ───────────────────────────────

# Latinoamericanismos frecuentes en los modelos → baloncesto en España.
_TERMINOS: List[Tuple[str, str]] = [
    (r"desde la banca", "desde el banquillo"),
    (r"de la banca", "del banquillo"),
    (r"a la banca", "al banquillo"),
    (r"la banca", "el banquillo"),
    (r"banca", "banquillo"),
    (r"guardia armador", "base"),
    (r"guardia tirador", "escolta"),
    (r"base armador", "base"),
    (r"guardias", "exteriores"),
    (r"guardia", "exterior"),
    (r"canchas", "pistas"),
    (r"cancha", "pista"),
    (r"las clavadas", "los mates"),
    (r"la clavada", "el mate"),
    (r"una clavada", "un mate"),
    (r"clavadas", "mates"),
    (r"clavada", "mate"),
    (r"por juego", "por partido"),
    (r"un centro", "un pívot"),
    (r"centro con", "pívot con"),
    # Nombres de campos del JSON que algún modelo copia tal cual.
    (r"muestra_corta", "muestra corta"),
    (r"sin_juicio", "sin juicio"),
]
_TERMINOS_RE = [(re.compile(rf"\b{p}\b", re.IGNORECASE), r) for p, r in _TERMINOS]


def _reemplazo(destino: str) -> Callable[[re.Match], str]:
    def fn(m: re.Match) -> str:
        return destino[0].upper() + destino[1:] if m.group(0)[0].isupper() else destino

    return fn


# Guiones y espacios Unicode que meten algunos modelos (la fuente no siempre los tiene).
_UNICODE = str.maketrans(
    {
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u00a0": " ",
        "\u2009": " ",
        "\u202f": " ",
    }
)


def normalizar_texto_ia(texto: str) -> str:
    texto = formato_es(texto.translate(_UNICODE))
    for patron, destino in _TERMINOS_RE:
        texto = patron.sub(_reemplazo(destino), texto)
    return texto


# ─── Verificador: ninguna cifra que no esté en los datos ──────────────────────

_NUMERO_RE = re.compile(r"\d+(?:[.,]\d+)?")
_TEMPORADA_RE = re.compile(
    r"(?<!\d)(?<!\d[,.])(?:19|20)?(\d{2})[-/](\d{2})(?!\d|[,.]\d)"
)
_FRASE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚÑ¿¡])")


def _numero(s: str) -> float:
    return float(s.replace(",", "."))


def _temporada(m: re.Match) -> str:
    """'23-24' si el par de números es una temporada; '' si es otra cosa (p. ej. 10-12)."""
    a, b = m.group(1), m.group(2)
    return f"{a}-{b}" if int(b) == (int(a) + 1) % 100 else ""


def cifras_permitidas(datos: Dict[str, Any], comp: Competicion) -> Tuple[set, set]:
    """(números, temporadas) que aparecen en los datos que recibe el modelo."""
    crudo = json.dumps(datos, ensure_ascii=False)
    temporadas = {t for m in _TEMPORADA_RE.finditer(crudo) if (t := _temporada(m))}
    sin_temporadas = _TEMPORADA_RE.sub(
        lambda m: "" if _temporada(m) else m.group(0), crudo
    )
    numeros = {_numero(n) for n in _NUMERO_RE.findall(sin_temporadas)}
    # Contar («tres», «top 5») y las constantes de las propias métricas.
    numeros |= {1.0, 2.0, 3.0, 4.0, 5.0, 100.0, float(comp.minutos_normalizacion)}
    numeros |= {float(comp.pj_minimo), float(MIN_POR_PARTIDO)}
    return numeros, temporadas


def _verificable(texto: str, numeros: set, temporadas: set) -> bool:
    for m in _TEMPORADA_RE.finditer(texto):
        if (t := _temporada(m)) and t not in temporadas:
            return False
    resto = _TEMPORADA_RE.sub(lambda m: "" if _temporada(m) else m.group(0), texto)
    return all(_numero(n) in numeros for n in _NUMERO_RE.findall(resto))


_TIRO_RE = {
    "Tiros de 2": r"tiros? de (?:2|dos)\b|%2P",
    "Triples": r"\btriples?\b(?!-)|%3P",
    "Tiros libres": r"tiros? libres?|%TL",
}


def _sin_juicio(datos: Dict[str, Any]) -> Optional[re.Pattern]:
    """Lo que no puede salir como fortaleza ni debilidad: estilo y muestra corta."""
    liga = datos.get("frente_a_la_liga") or {}
    patrones = [
        rf"(?<![\w/]){re.escape(m['metrica'])}(?![\w/])"
        for grupo in ("estilo", "sin_juicio", "propio_de_su_posicion")
        for m in liga.get(grupo) or []
    ]
    patrones += [
        _TIRO_RE[t["tipo"]] for t in datos.get("tiro") or [] if "muestra_corta" in t
    ]
    return re.compile("|".join(patrones), re.IGNORECASE) if patrones else None


# «bajo uso», «su uso del balón es alto»… en una misma cláusula.
def _uso_re(adjetivos: str) -> str:
    return (
        rf"\b(?:{adjetivos}) (?:volumen de )?uso\b|"
        rf"\b(?:uso|USG%)(?![^.,;(]*\bno\b)[^.,;(]{{0,30}}\b(?:{adjetivos})\b"
    )


# De esto no hay datos: cualquier mención es invención.
_FUERA_DE_LOS_DATOS = r"\b(?:lesi[oó]n|lesiones|lesionad[oa]|vestuario|contrato|titularidad|titular|suplente|suplencia)\b"

# Nivel de uso frente a la liga → formas de describirlo que lo contradicen.
_USO_ALTO = _uso_re("alto|gran|elevado|mucho")
_USO_BAJO = _uso_re("bajo|poco|escaso|limitado|reducido")
_USO_CONTRARIO = {
    "muy alto": [_USO_BAJO],
    "alto": [_USO_BAJO],
    "medio": [_uso_re("bajo|escaso"), _uso_re("alto|elevado")],
    "bajo": [_USO_ALTO],
}


def _contradicciones(datos: Dict[str, Any]) -> re.Pattern:
    """
    Errores de lectura que se pueden detectar sin entender la frase: llamar bajo a
    un uso alto (o al revés) y atribuir percentil a una métrica sin juicio.
    """
    liga = datos.get("frente_a_la_liga") or {}
    patrones = [_FUERA_DE_LOS_DATOS]
    patrones += [
        rf"(?<![\w/]){re.escape(m['metrica'])}[^.;)]{{0,25}}\bpercentil\b"
        for m in liga.get("sin_juicio") or []
    ]
    for m in liga.get("estilo") or []:
        if m.get("metrica") == "USG%":
            patrones += _USO_CONTRARIO.get(m.get("nivel", ""), [])
    return re.compile("|".join(patrones), re.IGNORECASE)


def verificar(
    analisis: Dict[str, Any], datos: Dict[str, Any], comp: Competicion
) -> Dict[str, Any]:
    """
    Quita las frases y puntos con cifras que no están en los datos, y las
    fortalezas o debilidades sobre métricas que no admiten juicio. `ValueError` si
    lo que queda no sirve (el cliente LLM pasa entonces al siguiente modelo).
    """
    numeros, temporadas = cifras_permitidas(datos, comp)
    contradiccion = _contradicciones(datos)
    descartes = 0

    def valida(texto: str) -> bool:
        if contradiccion.search(texto):
            return False
        return _verificable(texto, numeros, temporadas)

    def frases(texto: Any) -> str:
        nonlocal descartes
        partes = _FRASE_RE.split(str(texto or "").strip())
        buenas = [f for f in partes if valida(f)]
        descartes += len(partes) - len(buenas)
        return " ".join(buenas)

    def puntos(lista: Any) -> List[str]:
        nonlocal descartes
        textos = (
            [str(p).strip() for p in lista if str(p).strip()]
            if isinstance(lista, list)
            else []
        )
        buenos = [p for p in textos if valida(p)]
        descartes += len(textos) - len(buenos)
        return buenos

    limpio = {k: v for k, v in analisis.items() if str(k).startswith("_")}
    titular = str(analisis.get("titular") or "").strip()
    limpio["titular"] = titular if valida(titular) else ""
    limpio["resumen"] = frases(analisis.get("resumen"))
    limpio["rol"] = frases(analisis.get("rol"))
    prohibido = _sin_juicio(datos)
    for bloque in ("fortalezas", "debilidades", "que_vigilar"):
        lista = puntos(analisis.get(bloque))
        if prohibido and bloque != "que_vigilar":
            admitidos = [p for p in lista if not prohibido.search(p)]
            descartes += len(lista) - len(admitidos)
            lista = admitidos
        limpio[bloque] = lista[:3]

    if descartes:
        logger.warning("Verificador: %d frases o puntos descartados", descartes)
    if len(limpio["resumen"].split()) < 40:
        raise ValueError("resumen vacío o sin cifras verificables")
    liga = datos.get("frente_a_la_liga") or {}
    hay_materia = liga.get("puntos_fuertes") or liga.get("puntos_debiles")
    if hay_materia and not limpio["fortalezas"] and not limpio["debilidades"]:
        raise ValueError("sin fortalezas ni debilidades verificables")
    return limpio


# ─── Prompt ───────────────────────────────────────────────────────────────────

_TEXTO = {"type": "string"}
_LISTA = {"type": "array", "items": {"type": "string"}}
_CAMPOS = {
    "titular": _TEXTO,
    "resumen": _TEXTO,
    "fortalezas": _LISTA,
    "debilidades": _LISTA,
    "que_vigilar": _LISTA,
    "rol": _TEXTO,
}
ESQUEMA_INFORME = {
    "type": "object",
    "additionalProperties": False,
    "required": list(_CAMPOS),
    "properties": _CAMPOS,
}


def construir_sistema(comp: Competicion) -> str:
    """Instrucciones fijas por competición: van delante para aprovechar la caché de prompt."""
    m = comp.minutos_normalizacion
    return f"""Eres un analista profesional de baloncesto especializado en estadística avanzada y scouting de la {comp.nombre}. Escribes en español de España para Basketmática: registro sobrio y técnico, sin épica. Respondes SIEMPRE con un único objeto JSON válido, sin Markdown.

El usuario te da un JSON con datos REALES de un jugador. Son las cifras que pinta el informe; tú escribes la lectura de scouting.

CÓMO LEER LOS DATOS
- "temporada" es la de referencia del informe (ver "etiqueta") y "promedios" son por partido.
- "frente_a_la_liga" ya clasifica al jugador frente al resto de la liga (percentil de 1 a 99): "puntos_fuertes", "puntos_debiles", "en_la_media", "estilo" (cómo juega: ni bueno ni malo), "propio_de_su_posicion" (bajo frente a la liga, pero esperable en su puesto) y "sin_juicio" (muestra insuficiente). Puntos/{m}: puntos por {m} minutos.
- "tiro": reparto del lanzamiento, con percentil y mediana de la liga en el acierto y "puntos_pct", el porcentaje de sus puntos que llega por esa vía.
- "trayectoria" es la serie temporada a temporada (más reciente primero) y "carrera" su resumen.
{comp.contexto_metricas}

ESQUEMA (todos los campos, ninguno más)
{{
  "titular": "una frase de máximo 16 palabras, sin el nombre, que diga qué tipo de jugador es y en qué momento está",
  "resumen": "90-120 palabras: qué hace, con qué eficiencia y hacia dónde va frente a su trayectoria",
  "fortalezas": ["hasta 3 frases de máximo 22 palabras: qué hace bien en la pista y, entre paréntesis, la cifra que lo prueba"],
  "debilidades": ["hasta 3 frases con el mismo formato"],
  "que_vigilar": ["2 o 3 frases sobre tendencias, muestras cortas o cambios de rol, diciendo por qué pueden cambiar la lectura"],
  "rol": "40-60 palabras sobre el rol que describen los datos y si parece sostenible"
}}

REGLAS DE RIGOR (obligatorias, prevalecen sobre todo lo demás)
1. Cita solo cifras que aparezcan literalmente en el JSON. No calcules diferencias, medias, sumas ni redondeos: se descartará cualquier frase con una cifra que no esté.
2. "fortalezas" sale SOLO de "puntos_fuertes" (o de un acierto de "tiro" con percentil 65 o más) y "debilidades" SOLO de "puntos_debiles" (o de un percentil de tiro por debajo de 35). Si no hay material, devuelve la lista vacía. Lo de "en_la_media" no es ni una cosa ni la otra.
3. Lo de "estilo" sirve para describir en "resumen" y "rol", nunca como fortaleza o debilidad. Si dices que un volumen o un uso es alto o bajo, tiene que coincidir con su "nivel": no te fíes de tu idea de qué cifra es alta.
4. En TOV% el percentil ya está invertido: percentil alto significa que pierde pocos balones.
5. Muestra corta: lo de "sin_juicio", y todo valor con "muestra_corta", dice más del azar que del jugador. No lo califiques; si lo citas, di en la misma frase con cuántos intentos, usos o minutos cuenta. Va bien en "que_vigilar". Si existe "aviso", dilo y no califiques nada.
6. Temporadas con menos de {comp.pj_minimo} partidos no son significativas: fuera de las tendencias.
7. Tendencia según los números reales. Un pico anterior seguido de valores menores es meseta o descenso, no mejora.
8. Si existe "nota_temporada", el jugador no ha jugado en la temporada más reciente: no especules con la causa.
9. Prohibido hablar de lesiones, contratos, vestuario, titularidad o suplencia, hacer predicciones numéricas y atribuir rasgos que no salen de un número (bloqueo directo, liderazgo, físico, tiro tras bote…). De defensa solo puedes citar robos y tapones, como lo que son.
10. Coherencia con la posición: un base con AST% alto es un generador con balón.

ESTILO
- Frases de baloncesto, no listas de métricas: «Genera mucho para sus compañeros (AST% …)», no «AST% … percentil …».
- «percentil 80», nunca «el 80 percentil».
- Decimales con coma y porcentajes con espacio: "11,2", "57,8 %".
- Posiciones: base, escolta, alero, ala-pívot, pívot; "exterior" e "interior" para agrupar. Nunca "guardia", "armador", "delantero" ni "centro".
- Vocabulario: banquillo (no banca), pista (no cancha), mate (no clavada), tapón, recuperación, pérdida, triple, partido (no juego).
- %TL es el acierto en tiros libres; FTr es tiros libres intentados por tiro de campo."""


# Se compara con toda la liga: lo propio de una posición no cuenta como debilidad.
_PROPIO_DE_LA_POSICION = (
    (("Base", "Escolta", "Base / escolta"), ("ORB%", "DRB%", "REB%", "BLK%")),
    (("Pívot", "Pívot / ala-pívot", "Ala-pívot / pívot"), ("AST%", "STL%")),
)


def _clasificar(liga: Dict[str, Any], posicion: str) -> Dict[str, Any]:
    """
    Reparte las métricas antes de dárselas al modelo: qué puede llamar fortaleza o
    debilidad lo decide la liga, no él. Lo que no admite juicio va sin percentil.
    """
    claves = (
        "puntos_fuertes", "puntos_debiles", "en_la_media", "estilo", "propio_de_su_posicion",
        "sin_juicio",
    )  # fmt: skip
    grupos: Dict[str, List[Dict[str, Any]]] = {k: [] for k in claves}
    esperable = next((m for pos, m in _PROPIO_DE_LA_POSICION if posicion in pos), ())
    orientativo = "aviso" in liga
    for m in liga.get("metricas") or []:
        item = {
            k: m[k]
            for k in ("metrica", "valor", "percentil", "nivel", "muestra_corta")
            if k in m
        }
        if orientativo or "muestra_corta" in m:
            item.pop("percentil", None)
            item.pop("nivel", None)
            grupos["sin_juicio"].append(item)
        elif m.get("tipo") == "estilo":
            grupos["estilo"].append(item)
        else:
            p = int(m["percentil"])
            destino = (
                "puntos_fuertes"
                if p >= 65
                else "puntos_debiles"
                if p < 35
                else "en_la_media"
            )
            if destino == "puntos_debiles" and m["metrica"] in esperable:
                destino = "propio_de_su_posicion"
            # El grupo ya es el juicio. «nivel bajo» en TOV% se leería justo al revés.
            item.pop("nivel", None)
            if m["metrica"] == "TOV%" and destino != "en_la_media":
                item["lectura"] = f"pierde {'pocos' if p >= 65 else 'muchos'} balones"
            grupos[destino].append(item)
    out = {k: liga[k] for k in ("alcance", "aviso", "desfase") if k in liga}
    out.update({k: v for k, v in grupos.items() if v})
    return out


def datos_para_ia(vista: Dict[str, Any]) -> Dict[str, Any]:
    excluidos = ("foto", "alias", "similares")
    datos = json.loads(
        json.dumps({k: v for k, v in vista.items() if k not in excluidos})
    )
    liga = datos.get("frente_a_la_liga")
    if liga:
        posicion = (datos.get("jugador") or {}).get("Posición", "")
        datos["frente_a_la_liga"] = _clasificar(liga, posicion)
        for t in datos.get("tiro") or []:
            if "aviso" in liga or "muestra_corta" in t:
                t.pop("percentil", None)
    return datos


def generar_analisis(
    vista: Dict[str, Any], comp: Competicion, proveedores: List[ProviderConfig]
) -> Dict[str, Any]:
    datos = datos_para_ia(vista)

    def validar(analisis: Dict[str, Any]) -> Dict[str, Any]:
        return verificar(_mapear_textos(analisis, normalizar_texto_ia), datos, comp)

    return generar_json(
        "DATOS:\n" + json.dumps(datos, ensure_ascii=False),
        proveedores,
        system=construir_sistema(comp),
        max_tokens=MAX_TOKENS_ANALISIS,
        esquema=ESQUEMA_INFORME,
        validar=validar,
    )


# ─── Pipeline ─────────────────────────────────────────────────────────────────


def nombre_fichero(nombre: str) -> str:
    s = unicodedata.normalize("NFKD", nombre or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^A-Za-z0-9-]+", "_", s).strip("_") or "Jugador"


def generar_pdf(
    vista: Dict[str, Any], comp: Competicion, proveedores: List[ProviderConfig]
) -> bytes:
    """`vista` es la salida de `preparar_vista`."""
    analisis = generar_analisis(vista, comp, proveedores)
    pdf = render_pdf(vista, analisis, comp)
    logger.info("✓ PDF generado (%d KB).", len(pdf) // 1024)
    return pdf
