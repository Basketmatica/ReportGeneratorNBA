"""Tests de lo propio de la NBA, sin red y con datos sintéticos."""

from __future__ import annotations

import nba_data
from informe_comun import preparar_vista
from report_nba import COMPETICION, construir_vista

_TOTALES = [
    "gamesPlayed", "minutes", "points", "rebounds", "assists", "steals", "blocks",
    "turnovers", "fieldGoalsMade", "fieldGoalsAttempted", "threePointFieldGoalsMade",
    "threePointFieldGoalsAttempted", "freeThrowsMade", "freeThrowsAttempted",
]  # fmt: skip
_EQUIPO = {
    "avgFieldGoalsMade": 40, "avgFieldGoalsAttempted": 90, "avgThreePointFieldGoalsAttempted": 35,
    "avgFreeThrowsAttempted": 22, "avgTurnovers": 14, "avgOffensiveRebounds": 10,
    "avgDefensiveRebounds": 33,
}  # fmt: skip


def _categorias_equipo():
    return [
        {
            "displayName": f"{quien} Offensive",
            "name": "offensive",
            "values": list(_EQUIPO.values()),
        }
        for quien in ("Own", "Opponent")
    ]


EQUIPOS = {
    "categories": [
        {"name": "offensive", "names": list(_EQUIPO)},
        {"name": "offensive"},  # ESPN repite la categoría sin nombres
    ],
    "teams": [{"team": {"id": "7"}, "categories": _categorias_equipo()}],
}
ATLETAS = {
    "categories": [{"name": "general", "names": _TOTALES}],
    "athletes": [
        {
            "athlete": {"id": 1, "displayName": "Ala Sintético", "teamId": "7",
                        "teamShortName": "EQU"},
            "categories": [{"name": "general",
                            "values": [10, 240, 120, 60, 30, 8, 4, 15, 45, 90, 15, 40, 15, 20]}],
        }
    ],
}  # fmt: skip


def test_filas_de_liga_desde_espn():
    equipos = nba_data._equipos_liga(EQUIPOS)
    assert equipos["7"]["avgTurnovers"] == 14 and equipos["7"]["op_avgTurnovers"] == 14
    equipos["7"]["gamesPlayed"] = 10
    (f,) = nba_data._filas_liga(ATLETAS, equipos, "2026-27")
    assert (f["id"], f["pts"], f["eq_pj"], f["val"]) == ("1", 120, 10, None)
    # 24 min de 48: la mitad de las posesiones del equipo en pista.
    assert f["usg"] == 20.02
    assert f["ast_pct"] == 19.35


def test_vista_usa_intentos_oficiales():
    ultima = {
        "Temporada": "2026-27", "Club": "Equipo", "Partidos": "10", "Minutos": "24.0",
        "Puntos": "12.0", "TC_conv": "4.5", "TC_int": "9.0", "T3_conv": "1.5", "T3_int": "4.0",
        "TL_conv": "1.5", "TL_int": "2.0", "Robos": "0.8",
    }  # fmt: skip
    v = construir_vista(
        {
            "Datos personales": {
                "Nombre": "Ala Sintético",
                "ESPN_id": "1",
                "Posición": "F",
            },
            "Estadísticas": {"ultima_temporada": ultima, "carrera_promedio": ultima},
        }
    )
    assert v["ids"]["liga"] == "1"
    assert v["jugador"]["Posición"] == "Alero / ala-pívot"
    assert [t["intentados"] for t in v["tiro"]] == ["5.0", "4.0", "2.0"]
    assert v["temporada"]["promedios"]["Recuperaciones"] == "0.8"
    assert v["trayectoria"][0]["TS%"] == "60.7%"
    assert v["total_liga"]["Temporada"] == "Total NBA"
    # 50 tiros de 2, 40 triples y 20 libres: todo por debajo de su umbral.
    preparada = preparar_vista(v, COMPETICION)
    assert [t["muestra_corta"] for t in preparada["tiro"]] == [
        "50 tiros de 2, fiabilidad 0,44",
        "40 triples, fiabilidad 0,16",
        "20 tiros libres, fiabilidad 0,48",
    ]
    assert preparada["muestra_corta"]["total_liga"] == ["TS%"]


def test_toda_metrica_de_calidad_declara_su_umbral():
    sin_medir = {
        m.etiqueta
        for m in COMPETICION.metricas_liga
        if not m.estilo and m.umbral not in COMPETICION.umbrales
    }
    assert sin_medir == {"Puntos/36", "AST/TO"}
