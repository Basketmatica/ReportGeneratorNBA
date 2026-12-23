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
          "total_liga": {columna: valor},             # su media en esta liga («Total ACB»)
          "tiro":      [{"tipo", "clave", "ref", "anotados", "intentados", "acierto"}],
          "otros":     {etiqueta: valor},             # datos oficiales sin percentil
          "nota_temporada": "…",
          "muestras": {"temporada": {métrica: n}, "total_liga": {métrica: n},
                       "trayectoria": [{métrica: n}, …]},   # opcional, ver `umbrales`
        }

Todo lo demás es común. Python decide qué métricas son fortaleza o debilidad y avisa de
las de muestra corta, que el modelo no recibe. El LLM solo redacta, y un verificador
descarta las frases con cifras que no están en los datos, con épica o sobre algo que los
datos no recogen.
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
MIN_RESUMEN = 40  # palabras; lo que falte lo completa Python
MAX_PUNTOS = 3  # fortalezas y debilidades por informe

NEWSLETTER_URL = "https://basketmatica.beehiiv.com"

Columnas = List[Tuple[str, str]]  # (clave en la vista, etiqueta de la tabla)


@dataclass(frozen=True)
class Competicion:
    nombre: str  # "Liga Endesa" · "NBA"
    siglas: str  # "ACB" · "NBA"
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
    nota_umbrales: str = ""  # aviso del PDF si los umbrales no son de esta liga
    max_trayectoria: int = 8

    def enlace_newsletter(self, medio: str, campana: str) -> str:
        """Alta en la newsletter, con el origen (UTM) que Beehiiv guarda por suscriptor."""
        return (
            f"{NEWSLETTER_URL}/?utm_source=generador-{self.siglas.lower()}"
            f"&utm_medium={medio}&utm_campaign={campana}"
        )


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


def muestras_tiro(t2: float, t3: float, tl: float) -> Dict[str, float]:
    """Muestra que respalda cada métrica de tiro, con los intentos totales."""
    return {"%2P": t2, "%3P": t3, "%TL": tl, "TS%": t2 + t3 + 0.44 * tl}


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
    v["total_liga"] = _columnas(v.get("total_liga"), claves_tray)

    corta_tray: Dict[str, List[str]] = {}
    for t, m in zip(v["trayectoria"], muestras.get("trayectoria") or []):
        marcadas = [k for k in claves_tray if k in _cortas(m, comp) and k in t]
        if marcadas:
            corta_tray[t.get("Temporada", "")] = marcadas
    corta_total = [
        k for k in claves_tray if k in _cortas(muestras.get("total_liga"), comp)
    ]
    if corta_tray or corta_total:
        v["muestra_corta"] = {"trayectoria": corta_tray, "total_liga": corta_total}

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
    (r"bloqueos(?! directos)", "tapones"),
    (r"bloqueo(?! directo)", "tapón"),
    (r"esférico", "balón"),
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
    texto = re.sub(r"\(valor (?=\d)", "(", texto)  # «(valor 27,4 %)»
    for patron, destino in _TERMINOS_RE:
        texto = patron.sub(_reemplazo(destino), texto)
    return texto


_CARRERA_RE = re.compile(
    r"\b(?:en|durante|a lo largo de|de) (?:toda )?su carrera(?: en la \w+)?\b",
    re.IGNORECASE,
)


def sin_carrera(texto: str, comp: Competicion) -> str:
    """«en su carrera» → «en la ACB»: los datos no incluyen otras ligas."""
    return _CARRERA_RE.sub(_reemplazo(f"en la {comp.siglas}"), texto)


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


# ─── Qué dice cada métrica ────────────────────────────────────────────────────

# métrica → (si es fortaleza, si es debilidad, de qué habla). Es el texto que sale
# cuando el del modelo no pasa el verificador.
_LECTURAS: Dict[str, Tuple[str, str, str]] = {
    "TS%": (
        "Convierte sus tiros en puntos con más eficiencia que la mayoría",
        "Convierte sus tiros en puntos con menos eficiencia que la mayoría",
        "la eficiencia de tiro",
    ),
    "AST%": (
        "Asiste en una parte alta de las canastas de su equipo",
        "Asiste en pocas canastas de su equipo",
        "la creación de juego",
    ),
    "TOV%": (
        "Pierde pocos balones para las posesiones que usa",
        "Pierde muchos balones para las posesiones que usa",
        "el cuidado del balón",
    ),
    "ORB%": (
        "Captura muchos de los rebotes ofensivos disponibles",
        "Captura pocos de los rebotes ofensivos disponibles",
        "el rebote ofensivo",
    ),
    "DRB%": (
        "Captura muchos de los rebotes defensivos disponibles",
        "Captura pocos de los rebotes defensivos disponibles",
        "el rebote defensivo",
    ),
    "REB%": (
        "Captura muchos de los rebotes disponibles",
        "Captura pocos de los rebotes disponibles",
        "el rebote",
    ),
    "STL%": (
        "Recupera balones con más frecuencia que la mayoría",
        "Recupera balones con menos frecuencia que la mayoría",
        "la recuperación de balones",
    ),
    "BLK%": (
        "Tapona una parte alta de los tiros rivales",
        "Tapona pocos tiros rivales",
        "los tapones",
    ),
    "Tiros de 2": (
        "Acierta en los tiros de 2 más que la mayoría",
        "Acierta en los tiros de 2 menos que la mayoría",
        "el acierto en tiros de 2",
    ),
    "Triples": (
        "Acierta en los triples más que la mayoría",
        "Acierta en los triples menos que la mayoría",
        "el acierto en triples",
    ),
    "Tiros libres": (
        "Acierta en los tiros libres más que la mayoría",
        "Acierta en los tiros libres menos que la mayoría",
        "el acierto en tiros libres",
    ),
}

# El modelo no recibe las métricas de muestra corta, pero puede opinar de ellas sin cifra
# («es un tirador eficiente»). Las que no están aquí se buscan por su nombre.
_SINONIMOS: Dict[str, str] = {
    "TS%": r"(?:in)?eficien\w+|eficacia|eficaz|acierto|punter[ií]a|tiro real",
    "TOV%": r"p[eé]rdidas?|pierde",
    "STL%": r"rob(?:a|os?)|recuperaciones|recupera\w* [^.;]{0,20}bal[oó]n(?:es)?",
    "BLK%": r"tap[oó]n(?:es)?|tapona",
    "Tiros de 2": r"%2P|acierto [^.;]{0,20}(?:de 2|de dos)",
    "Triples": r"%3P|acierto [^.;]{0,20}(?:triples?|de tres|exterior)",
    "Tiros libres": r"%TL|acierto [^.;]{0,20}libres",
}

# Lo que ningún dato del informe recoge.
_FUERA_DE_LOS_DATOS = (
    r"lesi[oó]n|lesiones|lesionad[oa]|vestuario|contrato|titular(?:idad)?|suplen(?:te|cia)|"
    r"liderazgo|carrera|(?:impacto|nivel|rendimiento|perfil|rol) defensiv[oa]|"
    r"defensor(?:a|es)?|(?<!rebote )en defensa|media distancia|"
    r"(?:la mayor(?:[ií]a| parte)|m[aá]s de la mitad) de|"
    r"(?:principal|m[aá]xim[oa]|mejor) [^.,;]{0,30}(?:del|de su) equipo"
)
_EPICA = (
    r"[eé]lite|estelar|estrella|letal|imparable|espectacular|excepcional|extraordinari[oa]|"
    r"excelente\w*|sobresalientes?|brillantes?|dominantes?|domina|demoledor|impresionante|"
    r"imprescindible|indiscutible|dr[aá]stic[oa]s?|sin duda|clave|garantiza\w*"
)


def _vetado(datos: Dict[str, Any]) -> re.Pattern:
    """De qué no puede hablar una frase, sea cual sea su cifra."""
    vetos = [_FUERA_DE_LOS_DATOS, _EPICA]
    for metrica in datos.get("sin_muestra") or []:
        if "%" in metrica:  # «Triples» a secas es volumen, no acierto
            vetos.append(re.escape(metrica))
        if metrica in _SINONIMOS:
            vetos.append(_SINONIMOS[metrica])
    return re.compile(rf"(?<!\w)(?:{'|'.join(vetos)})(?!\w)", re.IGNORECASE)


def _numeros(texto: Any) -> set:
    return {_numero(n) for n in _NUMERO_RE.findall(str(texto or ""))}


# Un 86 % a secas no dice de qué tiro es.
_TIRO_RE = {
    "Tiros de 2": r"\bde (?:2|dos)\b|%2P",
    "Triples": r"\btriples?\b|\bde tres\b|%3P",
    "Tiros libres": r"\blibres?\b|%TL",
}


def _punto_base(item: Dict[str, Any], fortaleza: bool) -> str:
    """Fortaleza o debilidad escrita sin el modelo."""
    metrica = item["metrica"]
    alto, bajo, _ = _LECTURAS.get(
        metrica,
        (
            f"{metrica} más alto que la mayoría",
            f"{metrica} más bajo que la mayoría",
            "",
        ),
    )
    nombre = f"{metrica} " if "%" in metrica else ""
    return (
        f"{alto if fortaleza else bajo} "
        f"({nombre}{item['valor']}, percentil {item['percentil']})."
    )


def _titular_base(datos: Dict[str, Any]) -> str:
    """Titular escrito sin el modelo: posición y su dato más destacado con muestra."""
    liga = datos.get("frente_a_la_liga")
    if not liga:
        return ""
    quien = (datos.get("jugador") or {}).get("Posición") or "Jugador"
    for grupo, texto in (("puntos_fuertes", "mejor"), ("puntos_debiles", "peor")):
        for item in liga.get(grupo) or []:
            if item["metrica"] in _LECTURAS:
                return f"{quien} con su {texto} dato en {_LECTURAS[item['metrica']][2]}"
    if datos.get("sin_muestra"):
        return f"{quien} con muestras todavía cortas para sacar conclusiones"
    return ""


def _enumerar(partes: List[str]) -> str:
    return " y ".join(filter(None, [", ".join(partes[:-1]), *partes[-1:]]))


def _rol_base(datos: Dict[str, Any]) -> str:
    """Minutos y estilo de juego, sin el modelo."""
    nombres = {
        "USG%": "uso del balón",
        "3PAr": "peso del triple",
        "FTr": "volumen de tiros libres",
    }
    estilo = [
        f"un {nombres[m['metrica']]} {m['nivel']} ({m['metrica']} {m['valor']})"
        for m in (datos.get("frente_a_la_liga") or {}).get("estilo") or []
        if m["metrica"] in nombres and "nivel" in m
    ]
    minutos = ((datos.get("temporada") or {}).get("promedios") or {}).get("Minutos")
    if not estilo:
        aviso = "No hay datos suficientes para describir su estilo de juego."
        return f"Juega {minutos} minutos por partido. {aviso}" if minutos else ""
    inicio = f"Juega {minutos} minutos por partido, con" if minutos else "Juega con"
    return f"{inicio} {_enumerar(estilo)}."


def _completar_resumen(resumen: str, datos: Dict[str, Any], comp: Competicion) -> str:
    """Añade los promedios y el total de liga si el resumen verificado es corto."""
    temporada = datos.get("temporada") or {}
    promedios = temporada.get("promedios") or {}
    total = datos.get("total_liga") or {}
    partidos = total.get("PJ") or total.get("Partidos")
    medias = [
        f"{promedios[k]} {k.lower()}"
        for k in ("Puntos", "Rebotes", "Asistencias")
        if k in promedios
    ]
    base = []
    if medias and not _numeros(promedios.get("Puntos")) <= _numeros(resumen):
        minutos = promedios.get("Minutos")
        base.append(
            f"En la {temporada.get('etiqueta', '')} promedia {_enumerar(medias)}"
            + (f" en {minutos} minutos por partido." if minutos else " por partido.")
        )
    if partidos and "Puntos" in total and not _numeros(partidos) <= _numeros(resumen):
        base.append(
            f"En la {comp.siglas} suma {partidos} partidos, con {total['Puntos']} puntos de media."
        )
    if (estilo := _rol_base(datos)) and "USG%" not in resumen:
        base.append(estilo)
    for frase in base:
        if len(resumen.split()) >= MIN_RESUMEN:
            break
        resumen = f"{resumen} {frase}"
    return resumen


def verificar(
    analisis: Dict[str, Any], datos: Dict[str, Any], comp: Competicion
) -> Dict[str, Any]:
    """
    Quita del texto de la IA las frases con cifras inventadas, con épica o sobre algo que
    no está en los datos, incluidas las métricas de muestra corta. Las fortalezas y debilidades son las que ha elegido Python, una por
    métrica; si la frase del modelo no vale, sale la de `_LECTURAS`.

    `ValueError` si el resumen que queda no sirve (el cliente LLM pasa entonces al
    siguiente modelo).
    """
    numeros, temporadas = cifras_permitidas(datos, comp)
    vetado = _vetado(datos)
    liga = datos.get("frente_a_la_liga") or {}
    descartes: List[str] = []

    def valida(texto: str) -> bool:
        return not vetado.search(texto) and _verificable(texto, numeros, temporadas)

    def filtrar(textos: List[str]) -> List[str]:
        buenos = [t for t in textos if valida(t)]
        descartes.extend(t for t in textos if t not in buenos)
        return buenos

    def frases(texto: Any) -> str:
        return " ".join(filtrar(_FRASE_RE.split(str(texto or "").strip())))

    def puntos(bloque: str, grupo: str) -> List[str]:
        """Una frase por métrica elegida, con su cifra."""
        escritos = analisis.get(bloque)
        textos = {
            str(p.get("metrica")): str(p.get("texto") or "").strip()
            for p in (escritos if isinstance(escritos, list) else [])
            if isinstance(p, dict)
        }
        salida = []
        for item in liga.get(grupo) or []:
            texto = textos.get(item["metrica"], "")
            nombrada = re.search(
                _TIRO_RE.get(item["metrica"], ""), texto, re.IGNORECASE
            )
            if (
                nombrada
                and _numeros(item["valor"]) <= _numeros(texto)
                and valida(texto)
            ):
                salida.append(texto)
            else:
                descartes.append(f"{item['metrica']}: {texto}")
                salida.append(_punto_base(item, bloque == "fortalezas"))
        return salida

    limpio = {k: v for k, v in analisis.items() if str(k).startswith("_")}
    titular = str(analisis.get("titular") or "").strip().rstrip(".")
    if not titular or not valida(titular):
        descartes.append(titular)
        titular = _titular_base(datos)
    limpio["titular"] = titular
    limpio["resumen"] = frases(analisis.get("resumen"))
    limpio["fortalezas"] = puntos("fortalezas", "puntos_fuertes")
    limpio["debilidades"] = puntos("debilidades", "puntos_debiles")
    vigilar = analisis.get("que_vigilar")
    vigilar = [str(p).strip() for p in vigilar] if isinstance(vigilar, list) else []
    limpio["que_vigilar"] = filtrar([p for p in vigilar if p])[:2]
    limpio["rol"] = frases(analisis.get("rol")) or _rol_base(datos)

    if descartes:
        logger.warning(
            "Verificador: %d textos descartados: %s",
            len(descartes),
            " | ".join(descartes),
        )
    if len(limpio["resumen"].split()) < MIN_RESUMEN // 2:
        raise ValueError("resumen vacío o sin frases verificables")
    limpio["resumen"] = _completar_resumen(limpio["resumen"], datos, comp)
    return limpio


# ─── Prompt ───────────────────────────────────────────────────────────────────

_TEXTO = {"type": "string"}
_LISTA = {"type": "array", "items": {"type": "string"}}
_PUNTOS = {
    "type": "array",
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["metrica", "texto"],
        "properties": {"metrica": _TEXTO, "texto": _TEXTO},
    },
}
_CAMPOS = {
    "titular": _TEXTO,
    "resumen": _TEXTO,
    "fortalezas": _PUNTOS,
    "debilidades": _PUNTOS,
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
    historico = ", ".join(
        c for c, _ in comp.col_trayectoria if c not in ("Temporada", "Club")
    )
    return f"""Eres un analista profesional de baloncesto especializado en estadística avanzada y scouting de la {comp.nombre}. Escribes en español de España para Basketmática: registro sobrio y técnico, de informe interno. Respondes SIEMPRE con un único objeto JSON válido, sin Markdown.

El usuario te da un JSON con datos REALES de un jugador. Son las cifras que pinta el informe; tú escribes la lectura de scouting.

CÓMO LEER LOS DATOS
- "temporada" es la de referencia del informe (ver "etiqueta") y "promedios" son por partido.
- "frente_a_la_liga" ya clasifica al jugador frente al resto de la liga (percentil de 1 a 99): "puntos_fuertes" y "puntos_debiles" (ya elegidos: son los que vas a redactar), "otros_altos", "otros_bajos", "en_la_media", "estilo" (cómo juega: ni bueno ni malo), "propio_de_su_posicion" (bajo frente a la liga, pero esperable en su puesto), "sin_umbral" y "sin_juicio" (puedes citar la cifra, sin calificarla). Puntos/{m}: puntos por {m} minutos; mide volumen, no eficiencia.
- "tiro": reparto del lanzamiento, con percentil y mediana de la liga en el acierto y "puntos_pct", el porcentaje de sus puntos que llega por esa vía.
- "trayectoria" es la serie temporada a temporada (más reciente primero) y "total_liga" su media en la {comp.siglas}. Solo cuentan sus partidos en la {comp.siglas}: escribe «en la {comp.siglas}», nunca «en su carrera».
{comp.contexto_metricas}

ESQUEMA (todos los campos, ninguno más)
{{
  "titular": "una frase de máximo 16 palabras, sin el nombre, que diga qué tipo de jugador es y en qué momento está",
  "resumen": "90-120 palabras: qué hace, con qué eficiencia si ves su TS%, y hacia dónde va frente a su trayectoria",
  "fortalezas": [{{"metrica": "nombre exacto de la métrica en puntos_fuertes", "texto": "máximo 22 palabras: qué hace bien en la pista y, entre paréntesis, la métrica con su cifra, como (AST% 30,1 %)"}}],
  "debilidades": [{{"metrica": "nombre exacto de la métrica en puntos_debiles", "texto": "mismo formato"}}],
  "que_vigilar": ["1 o 2 frases sobre tendencias o cambios de rol, diciendo por qué pueden cambiar la lectura"],
  "rol": "40-60 palabras sobre el rol que describen los datos y si parece sostenible"
}}

REGLAS DE RIGOR (obligatorias, prevalecen sobre todo lo demás)
1. Cita solo cifras que aparezcan literalmente en el JSON. No calcules diferencias, medias, sumas ni redondeos: se descartará cualquier frase con una cifra que no esté.
2. "fortalezas" lleva un elemento por cada métrica de "puntos_fuertes", y "debilidades" uno por cada métrica de "puntos_debiles", en su orden y sin añadir ni quitar ninguna. Si el grupo no existe, lista vacía. Cada texto habla solo de su métrica y no da más cifras que su valor y su percentil.
3. Lo de "estilo" sirve para describir en "resumen" y "rol", nunca como fortaleza o debilidad. Si dices que un volumen o un uso es alto o bajo, tiene que coincidir con su "nivel": no te fíes de tu idea de qué cifra es alta.
4. En TOV% el percentil ya está invertido: percentil alto significa que pierde pocos balones.
5. "sin_muestra" nombra las métricas que esta temporada dicen más del azar que del jugador; por eso no ves su cifra. No hables de ellas, tampoco con otras palabras (TS%: eficiencia, acierto; STL%: robos): el informe ya lo avisa aparte. Si existe "aviso", dilo y no califiques nada.
6. Temporadas con menos de {comp.pj_minimo} partidos no son significativas: fuera de las tendencias.
7. Tendencia según los números reales. Un pico anterior seguido de valores menores es meseta o descenso, no mejora.
8. Si existe "nota_temporada", el jugador no ha jugado en la temporada más reciente: no especules con la causa.
9. Prohibido hablar de lesiones, contratos, vestuario, titularidad o suplencia, hacer predicciones numéricas y atribuir rasgos que no salen de un número (bloqueo directo, liderazgo, físico, media distancia, tiro tras bote…). Temporada a temporada solo hay {historico}: de lo demás (uso, triples, robos, tapones, métricas de "frente_a_la_liga" salvo TS%) no digas que sube, baja, mejora, empeora o se mantiene. No hay datos de sus compañeros: no digas que es el principal o el mejor de su equipo. De defensa solo puedes citar robos y tapones, como lo que son.
10. Coherencia con la posición: un base con AST% alto es un generador con balón.

ESTILO
- Sin épica ni certezas: nada de élite, excelente, clave, drástico, letal, estrella, dominante o garantiza. Di cuánto y frente a quién.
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


def _clasificar(
    liga: Dict[str, Any], posicion: str, tiros: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """
    Reparte las métricas antes de dárselas al modelo: qué es fortaleza o debilidad
    lo decide la liga, no él. Lo que no admite juicio va sin percentil.
    """
    claves = (
        "puntos_fuertes", "puntos_debiles", "otros_altos", "otros_bajos", "en_la_media",
        "estilo", "propio_de_su_posicion", "sin_umbral", "sin_juicio",
    )  # fmt: skip
    grupos: Dict[str, List[Dict[str, Any]]] = {k: [] for k in claves}
    esperable = next((m for pos, m in _PROPIO_DE_LA_POSICION if posicion in pos), ())
    orientativo = "aviso" in liga
    aciertos = [
        {"metrica": t["tipo"], "valor": t["acierto"], "percentil": t["percentil"]}
        for t in tiros
        if "percentil" in t and "acierto" in t and "muestra_corta" not in t
    ]
    for m in (liga.get("metricas") or []) + ([] if orientativo else aciertos):
        if "muestra_corta" in m:
            continue
        item = {k: m[k] for k in ("metrica", "valor", "percentil", "nivel") if k in m}
        if orientativo or "sin_umbral" in m:
            item.pop("percentil", None)
            item.pop("nivel", None)
            sin_umbral = "sin_umbral" in m and not orientativo
            grupos["sin_umbral" if sin_umbral else "sin_juicio"].append(item)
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
                item["lectura"] = f"Pierde {'pocos' if p >= 65 else 'muchos'} balones"
            grupos[destino].append(item)
    # Al informe van las tres más claras de cada lado.
    for grupo, resto, inverso in (
        ("puntos_fuertes", "otros_altos", True),
        ("puntos_debiles", "otros_bajos", False),
    ):
        grupos[grupo].sort(key=lambda i: int(i["percentil"]), reverse=inverso)
        grupos[resto] = grupos[grupo][MAX_PUNTOS:]
        grupos[grupo] = grupos[grupo][:MAX_PUNTOS]
    out = {k: liga[k] for k in ("alcance", "aviso", "desfase") if k in liga}
    out.update({k: v for k, v in grupos.items() if v})
    return out


def _sin_muestra(vista: Dict[str, Any]) -> Dict[str, str]:
    """Métricas de muestra corta de la temporada: {'TS%': '74 posesiones de tiro'}."""
    metricas = (vista.get("frente_a_la_liga") or {}).get("metricas") or []
    cortas = {
        m["metrica"]: m["muestra_corta"].split(", fiabilidad")[0]
        for m in metricas
        if "muestra_corta" in m
    }
    for t in vista.get("tiro") or []:
        if "muestra_corta" in t:
            cortas[t["tipo"]] = f"{t['muestra_corta'].split()[0]} intentos"
    return cortas


def _aviso_muestra(vista: Dict[str, Any]) -> List[str]:
    cortas = [
        f"{m if '%' in m else m.lower()} ({n})" for m, n in _sin_muestra(vista).items()
    ]
    if not cortas:
        return []
    return [f"Muestra todavía corta para sacar conclusiones: {_enumerar(cortas)}."]


def datos_para_ia(vista: Dict[str, Any]) -> Dict[str, Any]:
    """
    La vista sin lo que el modelo no debe comentar. Las métricas de muestra corta van
    solo por su nombre: de lo que no ve no puede sacar conclusiones.
    """
    excluidos = ("foto", "alias", "similares", "muestra_corta")
    datos = json.loads(
        json.dumps({k: v for k, v in vista.items() if k not in excluidos})
    )
    tiros = datos.get("tiro") or []
    liga = datos.get("frente_a_la_liga")
    if liga:
        posicion = (datos.get("jugador") or {}).get("Posición", "")
        datos["frente_a_la_liga"] = _clasificar(liga, posicion, tiros)
    for t in tiros:
        if t.pop("muestra_corta", None):
            for k in ("acierto", "percentil", "mediana_liga"):
                t.pop(k, None)
        elif liga and "aviso" in liga:
            t.pop("percentil", None)

    cortas = list(_sin_muestra(vista))
    if cortas:
        datos["sin_muestra"] = cortas
    # Sin el TS% de esta temporada, el de las demás solo invita a compararlo.
    if "TS%" in cortas:
        datos.pop("mediana_ts_liga", None)
    marcas = vista.get("muestra_corta") or {}
    por_temporada = marcas.get("trayectoria") or {}
    filas = [
        (t, por_temporada.get(t.get("Temporada")))
        for t in datos.get("trayectoria") or []
    ]
    filas.append((datos.get("total_liga") or {}, marcas.get("total_liga")))
    for fila, marcadas in filas:
        for k in {*(marcadas or []), *cortas}:
            fila.pop(k, None)
    return datos


def generar_analisis(
    vista: Dict[str, Any], comp: Competicion, proveedores: List[ProviderConfig]
) -> Dict[str, Any]:
    datos = datos_para_ia(vista)

    def validar(analisis: Dict[str, Any]) -> Dict[str, Any]:
        limpio = _mapear_textos(
            analisis, lambda t: sin_carrera(normalizar_texto_ia(t), comp)
        )
        limpio = verificar(limpio, datos, comp)
        limpio["que_vigilar"] = _aviso_muestra(vista) + limpio["que_vigilar"]
        return limpio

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
