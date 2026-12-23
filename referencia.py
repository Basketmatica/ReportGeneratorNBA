"""
referencia.py — Contexto de liga: percentiles, niveles y jugadores parecidos.

Este archivo es IDÉNTICO en ReportGeneratorACB y ReportGeneratorNBA.

Trabaja con filas de jugador-temporada con totales (ver COLUMNAS). Cada fuente las
construye a su manera (scripts/exportar_referencia.py en la ACB,
nba_data.obtener_liga en la NBA). Jugador y liga se miden siempre con las mismas
fórmulas: un percentil nunca mezcla dos definiciones de una métrica.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Any, Dict, List, Optional, Sequence, Tuple

COLUMNAS = (
    "id",
    "nombre",
    "equipo",
    "temporada",
    "pj",
    "eq_pj",
    "min",
    "pts",
    "oreb",
    "dreb",
    "reb",
    "ast",
    "stl",
    "blk",
    "tov",
    "fgm",
    "fga",
    "fg3m",
    "fg3a",
    "ftm",
    "fta",
    "val",
    "usg",
    "ast_pct",
    "orb_pct",
    "drb_pct",
    "trb_pct",
    "stl_pct",
    "blk_pct",
)

MIN_POR_PARTIDO = 8  # minutos por partido de su equipo para entrar en los percentiles
MIN_SIMILARES = 120  # minutos totales (mismo umbral que basketmatica-core)
MIN_COMPARADOS = 30  # con menos jugadores no hay percentil que valga
# Intentos por partido de su equipo para tener percentil de acierto: un 1 de 1 no lidera nada.
_INTENTOS_POR_PARTIDO = 0.5

# Muestra con la que cada métrica llega a una fiabilidad de 0,5 en la ACB (2016/17 a 2025/26).
# Copiado de outputs/umbrales.json en github.com/Basketmatica/basketmatica-estabilizacion-metrica
UMBRALES_ACB: Dict[str, Tuple[float, str]] = {
    "%3P": (206.1, "triples"),
    "%2P": (64.7, "tiros de 2"),
    "%TL": (21.8, "tiros libres"),
    "eFG%": (158.9, "tiros de campo"),
    "TS%": (162.2, "posesiones de tiro"),
    "TOV%": (81.1, "usos"),
    "FTr": (44.1, "tiros de campo"),
    "3PAr": (4.7, "tiros de campo"),
    "AST%": (27.5, "minutos"),
    "ORB%": (52.9, "minutos"),
    "DRB%": (65.1, "minutos"),
    "STL%": (353.2, "minutos"),
    "BLK%": (56.2, "minutos"),
}

_TIRO = {
    "fg2_pct": ("fg2m", "fg2a", 2),
    "fg3_pct": ("fg3m", "fg3a", 3),
    "ft_pct": ("ftm", "fta", 1),
}

Fila = Dict[str, Any]


@dataclass(frozen=True)
class Metrica:
    clave: str
    etiqueta: str
    area: str
    estilo: bool = False  # describe cómo juega: ni fortaleza ni debilidad
    invertida: bool = False  # menos es mejor
    pct: bool = False
    # Clave en Competicion.umbrales. Sin ella, una métrica de calidad se enseña
    # pero no puede ser fortaleza ni debilidad.
    umbral: Optional[str] = None


@dataclass
class Referencia:
    filas: List[Fila]
    temporadas: Dict[str, Dict[str, Any]]


def cargar_referencia(ruta: Path) -> Optional[Referencia]:
    try:
        datos = json.loads(Path(ruta).read_text(encoding="utf-8"))
        columnas = datos["columnas"]
        return Referencia(
            [dict(zip(columnas, f)) for f in datos["filas"]], datos["temporadas"]
        )
    except (OSError, ValueError, KeyError):
        return None


# ─── Métricas ─────────────────────────────────────────────────────────────────


def _div(a: float, b: float, escala: float = 1.0) -> Optional[float]:
    return escala * a / b if b else None


def _tsa(f: Fila) -> float:
    return f["fga"] + 0.44 * f["fta"]


def valor(f: Fila, clave: str, minutos: int = 40) -> Optional[float]:
    """Valor de una métrica para una fila. `None` si no se puede calcular."""
    if clave.endswith("_pg"):
        total = f.get(clave[:-3])
        return None if total is None else _div(total, f["pj"])
    if clave == "pts_n":
        return _div(f["pts"], f["min"], minutos)
    if clave == "ts":
        return _div(f["pts"], 2 * _tsa(f), 100)
    if clave == "tov_pct":
        return _div(f["tov"], _tsa(f) + f["tov"], 100)
    if clave == "par3":
        return _div(f["fg3a"], f["fga"], 100)
    if clave == "ftr":
        return _div(f["fta"], f["fga"], 100)
    if clave == "ast_to":
        return _div(f["ast"], f["tov"])
    if clave == "fg2_pct":
        return _div(f["fgm"] - f["fg3m"], f["fga"] - f["fg3a"], 100)
    if clave == "fg3_pct":
        return _div(f["fg3m"], f["fg3a"], 100)
    if clave == "ft_pct":
        return _div(f["ftm"], f["fta"], 100)
    return f.get(clave)


def _muestra(f: Fila, clave: str) -> float:
    """Muestra que respalda una métrica, en la unidad de su umbral de fiabilidad."""
    return {
        "ts": _tsa(f),
        "tov_pct": _tsa(f) + f["tov"],
        "par3": f["fga"],
        "ftr": f["fga"],
        "fg2_pct": f["fga"] - f["fg3a"],
        "fg3_pct": f["fg3a"],
        "ft_pct": f["fta"],
    }.get(clave, f["min"])


def texto_muestra(n: float, umbral: Optional[Tuple[float, str]]) -> str:
    """'45 triples, fiabilidad 0.18' si n/(n+M) < 0,5; '' si la muestra basta."""
    if not umbral or not umbral[0]:
        return ""
    fiabilidad = round(n / (n + umbral[0]), 2)  # redondeada: es la que lee el usuario
    return (
        f"{n:.0f} {umbral[1]}, fiabilidad {fiabilidad:.2f}" if fiabilidad < 0.5 else ""
    )


def percentil(valores: Sequence[float], x: float, invertida: bool = False) -> int:
    """Percentil (1-99) con los empates a la mitad. `invertida`: menos es mejor."""
    menores = sum(v < x and not math.isclose(v, x) for v in valores)
    iguales = sum(math.isclose(v, x) for v in valores)
    p = 100 * (menores + 0.5 * iguales) / len(valores)
    return min(99, max(1, round(100 - p if invertida else p)))


def nivel(p: int) -> str:
    if p >= 90:
        return "muy alto"
    if p >= 65:
        return "alto"
    return "medio" if p >= 35 else "bajo"


# ─── Búsqueda y percentiles ───────────────────────────────────────────────────


def _tokens(nombre: str) -> frozenset:
    s = unicodedata.normalize("NFKD", nombre or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return frozenset(re.sub(r"[^a-z]+", " ", s).split())


def buscar(
    ref: Referencia, temporada: str, ident: str, nombre: str = ""
) -> Optional[Fila]:
    de_temporada = [f for f in ref.filas if f["temporada"] == temporada]
    for f in de_temporada:
        if ident and str(f["id"]) == str(ident):
            return f
    tokens = _tokens(nombre)
    iguales = [f for f in de_temporada if tokens and _tokens(f["nombre"]) == tokens]
    return iguales[0] if len(iguales) == 1 else None


def califica(f: Fila) -> bool:
    return f["min"] >= MIN_POR_PARTIDO * f["eq_pj"]


def _comparables(ref: Referencia, temporada: str) -> List[Fila]:
    return [f for f in ref.filas if f["temporada"] == temporada and califica(f)]


def medianas(ref: Referencia, clave: str) -> Dict[str, float]:
    """Mediana de una métrica por temporada entre los jugadores comparables."""
    out = {}
    for temporada in ref.temporadas:
        valores = [
            v
            for f in _comparables(ref, temporada)
            if (v := valor(f, clave)) is not None
        ]
        if len(valores) >= MIN_COMPARADOS:
            out[temporada] = median(valores)
    return out


def _texto(x: float, pct: bool) -> str:
    return f"{x:.1f}%" if pct else f"{x:.1f}"


def contexto_liga(
    ref: Referencia,
    temporada: str,
    ident: str,
    nombre: str,
    metricas: Sequence[Metrica],
    cifras: Sequence[Tuple[str, str]],  # (etiqueta, clave)
    umbrales: Optional[Dict[str, Tuple[float, str]]] = None,
    minutos: int = 40,
) -> Optional[Dict[str, Any]]:
    """
    Posición del jugador en la liga. `None` si no está en la referencia o no hay
    suficientes jugadores comparables. Los textos salen con punto decimal: el
    formato español lo aplica quien pinta.
    """
    fila = buscar(ref, temporada, ident, nombre)
    pool = _comparables(ref, temporada)
    if fila is None or len(pool) < MIN_COMPARADOS:
        return None

    def rango(clave: str, invertida: bool = False, filas: Optional[List[Fila]] = None):
        x = valor(fila, clave, minutos)
        valores = [
            v for f in (filas or pool) if (v := valor(f, clave, minutos)) is not None
        ]
        if x is None or not valores:
            return None
        return x, percentil(valores, x, invertida), median(valores)

    salida: List[Dict[str, Any]] = []
    for m in metricas:
        r = rango(m.clave, m.invertida)
        if r is None:
            continue
        item = {
            "area": m.area,
            "metrica": m.etiqueta,
            "valor": _texto(r[0], m.pct),
            "percentil": r[1],
            "nivel": nivel(r[1]),
            "tipo": "estilo" if m.estilo else "calidad",
        }
        corta = texto_muestra(
            _muestra(fila, m.clave), (umbrales or {}).get(m.umbral or "")
        )
        if corta:
            item["muestra_corta"] = corta
        elif not m.estilo and (m.umbral or "") not in (umbrales or {}):
            item["sin_umbral"] = True  # nadie ha medido cuándo es fiable
        salida.append(item)

    rangos_cifras = {}
    for etiqueta, clave in cifras:
        r = rango(clave)
        if r is not None:
            rangos_cifras[etiqueta] = {
                "percentil": r[1],
                "nivel": nivel(r[1]),
            }

    tiro = {}
    puntos = fila["pts"]
    for clave, (anotados, intentos, vale) in _TIRO.items():

        def intentados(f: Fila, intentos: str = intentos) -> float:
            return f["fga"] - f["fg3a"] if intentos == "fg2a" else f[intentos]

        def con_volumen(f: Fila) -> bool:
            return intentados(f) >= _INTENTOS_POR_PARTIDO * f["eq_pj"]

        conv = fila["fgm"] - fila["fg3m"] if anotados == "fg2m" else fila[anotados]
        rivales = [f for f in pool if con_volumen(f)]
        bloque: Dict[str, Any] = {}
        if puntos:
            bloque["puntos_pct"] = f"{100 * vale * conv / puntos:.0f}%"
        valores = [v for f in rivales if (v := valor(f, clave)) is not None]
        if valores:
            bloque["mediana_liga"] = _texto(median(valores), True)
            x = valor(fila, clave)
            if x is not None and con_volumen(fila):
                bloque["percentil"] = percentil(valores, x)
        tiro[clave] = bloque

    ts = valor(fila, "ts")
    meta = ref.temporadas.get(temporada) or {}
    return {
        "temporada": temporada,
        "comparados": len(pool),
        "jornada": meta.get("jornada"),
        "playoffs": bool(meta.get("playoffs")),
        "partidos": fila["pj"],
        "califica": califica(fila),
        "ts": _texto(ts, True) if ts is not None else None,
        "cifras": rangos_cifras,
        "metricas": salida,
        "tiro": tiro,
    }


# ─── Jugadores parecidos ──────────────────────────────────────────────────────
# Misma distancia que basketmatica-core (metrics/similarity.py): perfil por minuto
# y TS% estandarizados sobre todas las temporadas; distancia = RMS de z.

_PERFIL = ("pts", "reb", "ast", "stl", "blk", "tov", "fg3a", "fta")


def _perfil(f: Fila) -> List[float]:
    return [36 * f[k] / f["min"] for k in _PERFIL] + [valor(f, "ts") or 0.0]


def similares(
    ref: Referencia,
    temporada: str,
    ident: str,
    nombre: str = "",
    n: int = 5,
    minutos: int = 40,
) -> List[Dict[str, Any]]:
    """
    La fila de referencia seguida de los `n` jugador-temporada más parecidos (una
    por jugador). Vacío si el jugador no llega a MIN_SIMILARES minutos.
    """
    objetivo = buscar(ref, temporada, ident, nombre)
    candidatos = [f for f in ref.filas if f["min"] >= MIN_SIMILARES]
    if objetivo is None or objetivo["min"] < MIN_SIMILARES or len(candidatos) <= n:
        return []

    perfiles = [_perfil(f) for f in candidatos]
    medias = [sum(c) / len(c) for c in zip(*perfiles)]
    desviaciones = [
        math.sqrt(sum((x - m) ** 2 for x in c) / len(c)) or 1.0
        for c, m in zip(zip(*perfiles), medias)
    ]
    z_objetivo = [
        (x - m) / d for x, m, d in zip(_perfil(objetivo), medias, desviaciones)
    ]

    distancias = []
    for f, perfil in zip(candidatos, perfiles):
        if str(f["id"]) == str(objetivo["id"]):
            continue
        z = [(x - m) / d for x, m, d in zip(perfil, medias, desviaciones)]
        rms = math.sqrt(sum((a - b) ** 2 for a, b in zip(z, z_objetivo)) / len(z))
        distancias.append((rms, f))
    distancias.sort(key=lambda par: par[0])

    def fila_salida(f: Fila, parecido: str) -> Dict[str, Any]:
        ts = valor(f, "ts")
        return {
            "nombre": f["nombre"],
            "temporada": f["temporada"],
            "equipo": f["equipo"],
            "pts": _texto(minutos * f["pts"] / f["min"], False),
            "reb": _texto(minutos * f["reb"] / f["min"], False),
            "ast": _texto(minutos * f["ast"] / f["min"], False),
            "ts": _texto(ts, True) if ts is not None else "",
            "parecido": parecido,
        }

    salida = [fila_salida(objetivo, "")]
    vistos = set()
    for rms, f in distancias:
        if str(f["id"]) in vistos:
            continue
        vistos.add(str(f["id"]))
        salida.append(fila_salida(f, f"{100 / (1 + rms):.0f}"))
        if len(salida) > n:
            break
    return salida
