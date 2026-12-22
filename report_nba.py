"""
report_nba.py — Datos de balldontlie + ESPN → vista del informe.

Solo contiene lo propio de la NBA: la configuración de la competición, la vista
construida desde nba_data y la referencia de liga. El prompt, el verificador y el
render son comunes (informe_comun.py, informe_render.py y referencia.py,
idénticos en el generador ACB).
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from informe_comun import Competicion, preparar_vista
from nba_data import obtener_liga
from referencia import Metrica

logger = logging.getLogger(__name__)

_METRICAS = (
    Metrica("pts_n", "Puntos/36", "Anotación"),
    Metrica("ts", "TS%", "Anotación", pct=True),
    Metrica("usg", "USG%", "Anotación", estilo=True, pct=True),
    Metrica("par3", "3PAr", "Anotación", estilo=True, pct=True),
    Metrica("ftr", "FTr", "Anotación", estilo=True, pct=True),
    Metrica("ast_pct", "AST%", "Creación", pct=True),
    Metrica("tov_pct", "TOV%", "Creación", invertida=True, pct=True),
    Metrica("ast_to", "AST/TO", "Creación"),
    Metrica("trb_pct", "REB%", "Rebote", pct=True),
    Metrica("stl_pct", "STL%", "Defensa", pct=True),
    Metrica("blk_pct", "BLK%", "Defensa", pct=True),
)

COMPETICION = Competicion(
    nombre="NBA",
    fuente="balldontlie · ESPN",
    minutos_normalizacion=36,
    pj_minimo=15,
    contexto_metricas=(
        "- TS%: % de tiro real · USG%: % de posesiones del equipo que termina el jugador en pista · "
        "3PAr: parte de sus tiros que son triples · FTr: tiros libres intentados por tiro de campo · "
        "AST%: % de las canastas del equipo que asiste · TOV%: pérdidas por cada 100 posesiones "
        "usadas · AST/TO: asistencias por pérdida · REB%: % de rebotes disponibles que captura · "
        "STL%/BLK%: recuperaciones y tapones por posesión o tiro rival.\n"
        '- No hay valoración (PIR) ni rankings en estos datos. Si cambió de equipo a mitad de '
        'temporada, la fila es el total y "Club" lista los equipos.'
    ),
    col_trayectoria=[
        ("Temporada", "Temp"), ("Club", "Club"), ("Partidos", "PJ"), ("Minutos", "MIN"),
        ("Puntos", "PTS"), ("Rebotes", "REB"), ("Asistencias", "AST"),
        ("Pérdidas", "PÉR"), ("TS%", "TS%"),
    ],
    cifras_clave=(
        ("Minutos", "MIN", "min_pg"), ("Puntos", "PTS", "pts_pg"), ("Rebotes", "REB", "reb_pg"),
        ("Asistencias", "AST", "ast_pg"), ("Recuperaciones", "REC", "stl_pg"),
    ),
    metricas_liga=_METRICAS,
    serie_evolucion=("Puntos", "Puntos por partido"),
)  # fmt: skip

_POSICIONES = {
    "G": "Base / escolta", "F": "Alero / ala-pívot", "C": "Pívot",
    "G-F": "Escolta / alero", "F-G": "Alero / escolta",
    "F-C": "Ala-pívot / pívot", "C-F": "Pívot / ala-pívot",
}  # fmt: skip

_PAISES = {
    "Australia": "Australia", "Austria": "Austria", "Bahamas": "Bahamas", "Belgium": "Bélgica",
    "Bosnia and Herzegovina": "Bosnia y Herzegovina", "Brazil": "Brasil", "Cameroon": "Camerún",
    "Canada": "Canadá", "Croatia": "Croacia", "Czech Republic": "Chequia", "DRC": "R. D. del Congo",
    "Dominican Republic": "República Dominicana", "England": "Inglaterra", "Finland": "Finlandia",
    "France": "Francia", "Georgia": "Georgia", "Germany": "Alemania", "Greece": "Grecia",
    "Israel": "Israel", "Italy": "Italia", "Jamaica": "Jamaica", "Japan": "Japón",
    "Latvia": "Letonia", "Lithuania": "Lituania", "Mali": "Malí", "Montenegro": "Montenegro",
    "New Zealand": "Nueva Zelanda", "Nigeria": "Nigeria", "Poland": "Polonia",
    "Portugal": "Portugal", "Puerto Rico": "Puerto Rico", "Senegal": "Senegal",
    "Serbia": "Serbia", "Slovenia": "Eslovenia", "South Sudan": "Sudán del Sur",
    "Spain": "España", "Sweden": "Suecia", "Switzerland": "Suiza", "Turkey": "Turquía",
    "Ukraine": "Ucrania", "United Kingdom": "Reino Unido", "USA": "Estados Unidos",
}  # fmt: skip

# Claves de nba_data → vocabulario común con el generador ACB.
_CLAVES_ES = {"FG%": "%TC", "3P%": "%3P", "FT%": "%TL", "Robos": "Recuperaciones"}


def _f(v: Any) -> Optional[float]:
    """'26.6' | '51.3%' → float. None si no es numérico."""
    try:
        return float(str(v if v is not None else "").replace("%", "").strip())
    except ValueError:
        return None


def _claves_es(stats: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return {_CLAVES_ES.get(k, k): v for k, v in (stats or {}).items()}


def _temporada_corta(t: str) -> str:
    """'2024-25' → '24-25', como la trayectoria de acb.com."""
    return t[2:] if re.match(r"^\d{4}-\d{2}$", t or "") else t


def _ts(stats: Dict[str, Any]) -> Optional[str]:
    """TS% solo si los intentos están en los datos (nunca se estiman)."""
    pts, fga, fta = (
        _f(stats.get("Puntos")),
        _f(stats.get("TC_int")),
        _f(stats.get("TL_int")),
    )
    if pts is None or fta is None or not fga:
        return None
    return f"{100 * pts / (2 * (fga + 0.44 * fta)):.1f}%"


def _linea_tiro(
    tipo: str, clave: str, ref: str, conv: Optional[float], intentos: Optional[float]
):
    if conv is None or intentos is None:
        return None
    return {
        "tipo": tipo,
        "clave": clave,
        "ref": ref,
        "anotados": f"{conv:.1f}",
        "intentados": f"{intentos:.1f}",
        "acierto": f"{100 * conv / intentos:.1f}%" if intentos else None,
    }


def _tiro(stats: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Tiros de 2 = tiros de campo menos triples, con los intentos oficiales."""
    tc, tci = _f(stats.get("TC_conv")), _f(stats.get("TC_int"))
    t3, t3i = _f(stats.get("T3_conv")), _f(stats.get("T3_int"))
    dos = (None, None)
    if None not in (tc, tci, t3, t3i):
        dos = (tc - t3, tci - t3i)
    lineas = (
        _linea_tiro("Tiros de 2", "%2P", "fg2_pct", *dos),
        _linea_tiro("Triples", "%3P", "fg3_pct", t3, t3i),
        _linea_tiro(
            "Tiros libres",
            "%TL",
            "ft_pct",
            _f(stats.get("TL_conv")),
            _f(stats.get("TL_int")),
        ),
    )
    return [linea for linea in lineas if linea]


def construir_vista(player_data: Dict[str, Any]) -> Dict[str, Any]:
    bio = player_data.get("Datos personales", {})
    est = player_data.get("Estadísticas", {})
    ult = est.get("ultima_temporada") or {}
    carrera = est.get("carrera_promedio") or {}

    misc = est.get("avanzadas_ultima") or {}
    if misc.get("Temporada") != ult.get("Temporada"):
        misc = {}

    temporadas = ([ult] if ult else []) + list(est.get("temporadas_anteriores") or [])
    trayectoria = [
        {
            **_claves_es(s),
            "Temporada": _temporada_corta(s.get("Temporada", "")),
            "TS%": _ts(s),
        }
        for s in temporadas
    ]

    return {
        "ids": {"liga": bio.get("ESPN_id", "")},
        "jugador": {
            "Nombre": bio.get("Nombre"),
            "Posición": _POSICIONES.get(
                str(bio.get("Posición", "")).upper(), bio.get("Posición")
            ),
            "Equipo": bio.get("Equipo"),
            "Dorsal": bio.get("Dorsal"),
            "Fecha nacimiento": bio.get("Fecha nacimiento"),
            "Altura": _metros(bio.get("Altura", "")),
            "Peso": _kilos(bio.get("Peso", "")),
            "País": _PAISES.get(bio.get("País"), bio.get("País")),
            "Universidad": bio.get("Universidad"),
            "Draft": bio.get("Draft"),
            "Temporadas en la NBA": bio.get("Temporadas_NBA"),
        },
        "alias": [],
        "foto": bio.get("Foto"),
        "temporada": {
            "etiqueta": ult.get("Temporada", ""),
            "promedios": _claves_es(ult),
        },
        "trayectoria": trayectoria,
        "carrera": (
            {
                **_claves_es(carrera),
                "Temporada": "Carrera",
                "Club": None,
                "TS%": _ts(carrera),
            }
            if carrera
            else {}
        ),
        "tiro": _tiro(ult),
        "otros": {
            "Pérdidas por partido": ult.get("Pérdidas"),
            "Dobles-dobles": misc.get("Dobles_dobles"),
            "Triples-dobles": misc.get("Triples_dobles"),
        },
        "nota_temporada": est.get("_nota_temporada"),
    }


def _metros(altura: str) -> str:
    m = re.search(r"\((\d+) cm\)", altura or "")
    return f"{int(m.group(1)) / 100:.2f} m" if m else altura


def _kilos(peso: str) -> str:
    m = re.search(r"\((\d+) kg\)", peso or "")
    return f"{m.group(1)} kg" if m else peso


def preparar_informe(player_data: Dict[str, Any]) -> Dict[str, Any]:
    """Lo que pintará el PDF (y lo que recibirá el LLM)."""
    vista = construir_vista(player_data)
    liga = obtener_liga(vista["temporada"]["etiqueta"])
    return preparar_vista(vista, COMPETICION, liga)
