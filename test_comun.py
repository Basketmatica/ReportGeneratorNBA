"""
Tests del núcleo común, sin red y con datos sintéticos.

Este archivo es IDÉNTICO en ReportGeneratorACB y ReportGeneratorNBA.
"""

from __future__ import annotations

import json
import logging

import httpx
import pytest

import acceso
import llm_client
from informe_comun import (
    Competicion,
    SinEstadisticas,
    datos_para_ia,
    formato_es,
    normalizar_texto_ia,
    preparar_vista,
    verificar,
)
from informe_render import maquetar
from referencia import (
    COLUMNAS,
    Metrica,
    Referencia,
    contexto_liga,
    percentil,
    similares,
)

# ─── Datos sintéticos ─────────────────────────────────────────────────────────


def fila(i: int, **cambios):
    base = {c: 0 for c in COLUMNAS}
    base.update(
        id=str(i), nombre=f"Jugador Sintético {chr(65 + i % 26)}{i}", equipo="EQU",
        temporada="2026-27", pj=10, eq_pj=10, min=150 + 2 * i, pts=50 + 2 * i,
        oreb=8, dreb=20, reb=28 + i % 9, ast=10 + i % 23, stl=5 + i % 4, blk=1 + i % 3,
        tov=8 + i % 7, fgm=20 + i % 11, fga=45 + i % 13, fg3m=6 + i % 5, fg3a=18 + i % 6,
        ftm=8 + i % 4, fta=11 + i % 5, val=60 + i, usg=15 + i % 15, ast_pct=8 + i % 30,
        orb_pct=2 + i % 9, drb_pct=8 + i % 17, trb_pct=6 + i % 12, stl_pct=1 + i % 3,
        blk_pct=i % 4,
    )  # fmt: skip
    base.update(cambios)
    return base


def liga(*extra) -> Referencia:
    return Referencia(
        [fila(i) for i in range(40)] + list(extra),
        {"2026-27": {"jornada": 10, "playoffs": False}},
    )


FIGURA = dict(
    min=300, pts=190, ast=70, fgm=62, fga=110, fg3m=26, fg3a=55, ftm=40, fta=44
)

COMP = Competicion(
    nombre="Liga de Prueba",
    fuente="datos sintéticos",
    minutos_normalizacion=40,
    pj_minimo=10,
    contexto_metricas="",
    col_trayectoria=[("Temporada", "Temp"), ("PJ", "PJ"), ("Puntos", "PTS"), ("TS%", "TS%")],
    cifras_clave=(("Puntos", "PTS", "pts_pg"), ("Asistencias", "AST", "ast_pg")),
    metricas_liga=(
        Metrica("pts_n", "Puntos/40", "Anotación"),
        Metrica("ts", "TS%", "Anotación", pct=True, umbral="TS%"),
        Metrica("usg", "USG%", "Anotación", estilo=True, pct=True),
        Metrica("ast_pct", "AST%", "Creación", pct=True),
        Metrica("drb_pct", "DRB%", "Rebote", pct=True),
    ),
    serie_evolucion=("Puntos", "Puntos por partido"),
    umbrales={"TS%": (500.0, "posesiones de tiro")},
)  # fmt: skip


def vista_sintetica():
    return {
        "ids": {"liga": "99"},
        "jugador": {"Nombre": "Figura Sintética", "Posición": "Base", "Equipo": "Equipo"},
        "alias": ["figura"],
        "foto": "",
        "temporada": {"etiqueta": "2026-27", "promedios": {"Puntos": "19.0", "Asistencias": "7.0"}},
        "trayectoria": [
            {"Temporada": "26-27", "PJ": "10", "Puntos": "19", "TS%": "60.0%"},
            {"Temporada": "25-26", "PJ": "30", "Puntos": "12", "TS%": "55.5%"},
        ],
        "carrera": {"Temporada": "Carrera", "PJ": "40", "Puntos": "13.8", "TS%": "56.4%"},
        "tiro": [
            {"tipo": "Triples", "clave": "%3P", "ref": "fg3_pct", "anotados": "2.6",
             "intentados": "5.5", "acierto": "47.3%"},
        ],
        "otros": {"Faltas recibidas por partido": "3.1"},
    }  # fmt: skip


def preparada():
    return preparar_vista(vista_sintetica(), COMP, liga(fila(99, **FIGURA)))


# ─── Referencia ───────────────────────────────────────────────────────────────


def test_percentil_reparte_empates_e_invierte():
    assert percentil([1, 2, 2, 3], 2) == 50
    assert percentil([1, 2, 3, 4], 4) == 88
    assert percentil([1, 2, 3, 4], 4, invertida=True) == 12


def test_sin_volumen_no_hay_percentil_de_acierto():
    triplista = fila(99, **{**FIGURA, "fg3a": 2, "fg3m": 2})
    bloque = contexto_liga(liga(triplista), "2026-27", "99", "", COMP.metricas_liga, [])
    assert "percentil" not in bloque["tiro"]["fg3_pct"]
    assert "mediana_liga" in bloque["tiro"]["fg3_pct"]


def test_jugador_ausente_no_inventa_contexto():
    assert (
        contexto_liga(liga(), "2026-27", "no-existe", "Nadie", COMP.metricas_liga, [])
        is None
    )


def test_similares_una_fila_por_jugador_y_sin_el_propio():
    repetido = fila(3, temporada="2025-26")
    lista = similares(liga(fila(99, **FIGURA), repetido), "2026-27", "99")
    nombres = [s["nombre"] for s in lista]
    assert len(lista) == 6 and len(set(nombres)) == 6
    assert similares(liga(fila(98, min=60)), "2026-27", "98") == []


# ─── Vista, datos para la IA y verificador ────────────────────────────────────


def test_formato_espanol_y_terminos():
    assert formato_es("47.3%") == "47,3 %"
    assert normalizar_texto_ia("Sale de la banca.") == "Sale del banquillo."


def test_vista_sin_estadisticas():
    vacia = {"jugador": {"Nombre": "X"}, "temporada": {}, "trayectoria": []}
    with pytest.raises(SinEstadisticas):
        preparar_vista(vacia, COMP)


def test_vista_con_liga_usa_ts_de_totales():
    v = preparada()
    assert v["frente_a_la_liga"]["cifras"]["PTS"]["nivel"] == "élite"
    assert v["trayectoria"][0]["TS%"] != "60,0 %"
    assert v["similares"]


def test_la_ia_no_recibe_juicios_sobre_muestra_corta():
    datos = datos_para_ia(preparada())
    grupos = datos["frente_a_la_liga"]
    (ts,) = grupos["sin_juicio"]
    assert ts["metrica"] == "TS%" and "percentil" not in ts
    assert [m["metrica"] for m in grupos["estilo"]] == ["USG%"]
    assert "similares" not in datos and "foto" not in datos


RESUMEN = " ".join(
    ["Genera juego con balón y anota con regularidad en este arranque."] * 5
)


def analisis(**cambios):
    base = {
        "titular": "Base generador en su mejor momento",
        "resumen": RESUMEN,
        "fortalezas": ["Puntos/40 de élite."],
        "debilidades": [],
        "que_vigilar": ["Comparar con la 25-26."],
        "rol": "Manda con balón.",
    }
    base.update(cambios)
    return base


def test_verificador_descarta_cifras_inventadas():
    limpio = verificar(
        analisis(resumen=RESUMEN + " Promedia 19 puntos. Mejora un 37 %."),
        datos_para_ia(preparada()),
        COMP,
    )
    assert "19 puntos" in limpio["resumen"] and "37" not in limpio["resumen"]
    assert limpio["que_vigilar"] == ["Comparar con la 25-26."]


def test_verificador_quita_fortalezas_de_estilo_o_muestra_corta():
    limpio = verificar(
        analisis(
            fortalezas=[
                "TS% muy alto.",
                "USG% alto.",
                "Triples fiables.",
                "AST% de élite.",
            ]
        ),
        datos_para_ia(preparada()),
        COMP,
    )
    assert "AST% de élite." in limpio["fortalezas"]
    assert not {"TS% muy alto.", "USG% alto."} & set(limpio["fortalezas"])


@pytest.mark.parametrize(
    "frase",
    [
        "Su bajo uso de posesiones condiciona el ataque.",
        "El uso del balón es limitado en este equipo.",
        "Firma un TS% irregular (percentil bajo).",
        "Puede deberse a un cambio en el vestuario.",
        "Actúa como base titular del equipo.",
    ],
)
def test_verificador_quita_lecturas_contrarias_a_los_datos(frase):
    datos = datos_para_ia(preparada())
    datos["frente_a_la_liga"]["estilo"][0]["nivel"] = "alto"
    limpio = verificar(analisis(resumen=f"{RESUMEN} {frase}"), datos, COMP)
    assert frase not in limpio["resumen"] and limpio["resumen"]


def test_verificador_rechaza_resumen_vacio():
    with pytest.raises(ValueError):
        verificar(analisis(resumen="Corto."), datos_para_ia(preparada()), COMP)


def test_dos_paginas_aunque_el_texto_sea_largo():
    largo = analisis(
        resumen=RESUMEN * 3,
        fortalezas=[
            "Punto largo que ocupa varias líneas del recuadro de fortalezas. " * 3
        ]
        * 3,
        rol=RESUMEN * 2,
    )
    assert len(maquetar(preparada(), largo, COMP).pages) == 2


# ─── Cadena de modelos ────────────────────────────────────────────────────────

PROVS = [
    llm_client.ProviderConfig("groq", "https://uno", "openai/gpt-oss-120b", "k"),
    llm_client.ProviderConfig("cerebras", "https://dos", "gpt-oss-120b", "k"),
]


def respuesta(status: int, contenido: str = '{"ok": 1}', **headers) -> httpx.Response:
    cuerpo = {"choices": [{"message": {"content": contenido}}]}
    return httpx.Response(status, json=cuerpo, headers=headers)


def falsa_api(monkeypatch, *respuestas):
    pendientes, peticiones = list(respuestas), []

    def post(url, headers, json, timeout):
        peticiones.append((url, json))
        return pendientes.pop(0)

    monkeypatch.setattr(llm_client.httpx, "post", post)
    return peticiones


def test_lista_de_modelos_y_proveedores_incompletos():
    provs = llm_client.cargar_proveedores(
        {"GROQ_API_KEY": "k", "GROQ_MODEL": "a, b", "CLOUDFLARE_API_KEY": "k"}
    )
    assert [(p.name, p.model) for p in provs] == [("groq", "a"), ("groq", "b")]


def test_cupo_agotado_pasa_al_siguiente(monkeypatch):
    falsa_api(monkeypatch, respuesta(429, **{"retry-after": "900"}), respuesta(200))
    assert llm_client.generar_json("x", PROVS)["_modelo"] == "cerebras/gpt-oss-120b"


@pytest.mark.parametrize("status", [402, 413])
def test_todos_sin_capacidad(monkeypatch, status):
    falsa_api(monkeypatch, respuesta(status), respuesta(status))
    with pytest.raises(llm_client.SinCapacidad):
        llm_client.generar_json("x", PROVS)


def test_400_simplifica_la_peticion(monkeypatch):
    peticiones = falsa_api(monkeypatch, respuesta(400), respuesta(400), respuesta(200))
    llm_client.generar_json("x", PROVS[:1], esquema={"type": "object"})
    formatos = [p[1].get("response_format", {}).get("type") for p in peticiones]
    assert formatos == ["json_schema", "json_object", None]
    assert "reasoning_effort" not in peticiones[-1][1]


def test_respuesta_rechazada_prueba_otro_modelo(monkeypatch):
    falsa_api(
        monkeypatch,
        respuesta(200, '<think>…</think>```json\n{"ok": 0}\n```'),
        respuesta(200, '{"ok": 1}'),
    )

    def validar(a):
        if not a["ok"]:
            raise ValueError("vacío")
        return a

    assert llm_client.generar_json("x", PROVS, validar=validar)["ok"] == 1


# ─── Límite de uso ────────────────────────────────────────────────────────────

CRED = acceso.Credenciales("clave", "pub_1")


def test_limite_diario_y_reinicio():
    hoy = ["2026-12-22"]
    c = acceso.Cuotas(hoy=lambda: hoy[0])
    assert [c.reservar("yo", 3, x) for x in "abcd"] == [True, True, True, None]
    assert c.reservar("yo", 3, "a") is False and c.restantes("yo", 3) == 0
    c.liberar("yo", "c")
    assert c.reservar("yo", 3, "d") is True
    hoy[0] = "2026-12-23"
    assert c.restantes("yo", 3) == 3


def test_informe_ya_generado_no_gasta_cuota():
    c = acceso.Cuotas()
    c.confirmar("z")
    assert c.reservar("otro", 0, "z") is False


def test_identidad_por_ip_publica_o_sesion():
    c = acceso.Cuotas()
    assert c.visitante("8.8.8.8", "s1") == c.visitante("8.8.8.8", "s2")
    assert c.visitante("10.0.0.1", "s1") != c.visitante("10.0.0.1", "s2")
    assert c.visitante(None, "s1") != c.visitante(None, "s2")
    assert (
        acceso.ip_cliente({"x-forwarded-for": "1.2.3.4, 10.0.0.1"}, "10.0.0.2")
        == "1.2.3.4"
    )


def test_suscripcion_se_cachea_y_no_admite_tanteo():
    llamadas = []
    c = acceso.Cuotas(consultar=lambda correo, cred: llamadas.append(correo) or True)
    assert c.es_suscriptor(" Yo@Ejemplo.com ", "v", CRED)
    assert c.es_suscriptor("yo@ejemplo.com", "v", CRED) and llamadas == [
        "yo@ejemplo.com"
    ]
    with pytest.raises(ValueError):
        c.es_suscriptor("sin-arroba", "v", CRED)
    for i in range(acceso.MAX_CORREOS_POR_DIA - 1):
        c.es_suscriptor(f"{i}@ejemplo.com", "v", CRED)
    with pytest.raises(ValueError):
        c.es_suscriptor("otro@ejemplo.com", "v", CRED)


def test_el_correo_nunca_llega_a_los_logs(monkeypatch, caplog):
    def get(url, **kwargs):
        raise httpx.ConnectError(f"fallo en {url}")

    monkeypatch.setattr(acceso.httpx, "get", get)
    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(acceso.ComprobacionFallida) as error,
    ):
        acceso.consultar_beehiiv("yo@ejemplo.com", CRED)
    assert "ejemplo" not in str(error.value) + caplog.text
    assert logging.getLogger("httpx").level >= logging.WARNING


def test_estado_de_la_suscripcion(monkeypatch):
    def get(estado):
        return lambda url, **kw: httpx.Response(
            200, content=json.dumps({"data": {"status": estado}})
        )

    monkeypatch.setattr(acceso.httpx, "get", get("active"))
    assert acceso.consultar_beehiiv("a@b.com", CRED)
    monkeypatch.setattr(acceso.httpx, "get", get("inactive"))
    assert not acceso.consultar_beehiiv("a@b.com", CRED)
    monkeypatch.setattr(acceso.httpx, "get", lambda url, **kw: httpx.Response(404))
    assert not acceso.consultar_beehiiv("a@b.com", CRED)
