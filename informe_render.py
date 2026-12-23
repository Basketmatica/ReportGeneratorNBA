"""
informe_render.py — Maquetación del informe: dos páginas A4 con la marca Basketmática.

Este archivo es IDÉNTICO en ReportGeneratorACB y ReportGeneratorNBA.

Página 1, la lectura: cabecera, titular, cifras con percentil, perfil frente a la
liga, resumen y fortalezas / debilidades / qué vigilar. Página 2, el detalle:
tiro, evolución, trayectoria, perfiles parecidos, rol y método. Los gráficos son
HTML y SVG generados aquí: sin dependencias de dibujo.
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from weasyprint import HTML
from weasyprint.text.fonts import FontConfiguration

RECURSOS = Path(__file__).resolve().parent / "recursos"

# Design tokens de basketmatica.com (espejo de src/styles/tokens.css).
BG = "#F4EFE5"
SURFACE = "#FBF8F0"
LINE = "#E2D8C4"
INK = "#221A10"
INK_SOFT = "#6E5E46"
BRAND = "#583C14"
ACCENT = "#1F8A74"  # por encima de la liga
ACCENT_600 = "#176B5A"
SPOT = "#E8772E"
COURT = "#1B140D"
COURT_INK = "#EFE8DA"
NEGATIVO = "#A8442F"  # por debajo de la liga
NEUTRO = "#B3A68C"  # en la media

_ESCALAS = (1.0, 0.94, 0.88, 0.82, 0.76)  # se reduce hasta que quepa en dos páginas


def _e(v: Any) -> str:
    s = str(v if v is not None else "").strip()
    return html.escape("—" if s in ("", "–", "-") else s)


def _num(v: Any) -> Optional[float]:
    """'58,1 %' → 58.1. `None` si no hay número."""
    s = re.sub(r"[^\d,.-]", "", str(v or "")).replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _color(percentil: float) -> str:
    if percentil >= 65:
        return ACCENT
    return NEUTRO if percentil >= 35 else NEGATIVO


def _h2(texto: str, nota: str = "") -> str:
    extra = f"<span>{_e(nota)}</span>" if nota else ""
    return f"<h2>{_e(texto)}{extra}</h2>"


# ─── Página 1 ─────────────────────────────────────────────────────────────────


def _cabecera(vista: Dict[str, Any], comp: Any) -> str:
    j = vista.get("jugador") or {}
    etiqueta = (vista.get("temporada") or {}).get("etiqueta", "")
    edad = re.search(r"\((\d+) años\)", str(j.get("Fecha nacimiento", "")))
    bio = [
        j.get("Posición"),
        j.get("Equipo"),
        f"#{j['Dorsal']}" if j.get("Dorsal") else None,
        j.get("Altura"),
        j.get("Peso"),
        f"{edad.group(1)} años" if edad else None,
        j.get("Nacionalidad") or j.get("País"),
        j.get("Universidad"),
        j.get("Temporadas en la NBA") and f"{j['Temporadas en la NBA']} temporadas NBA",
        f"Licencia {j['Licencia']}" if j.get("Licencia") else None,
        j.get("Draft") and f"Draft {j['Draft']}",
    ]
    foto = vista.get("foto") or ""
    img = (
        f'<td class="foto"><img src="{html.escape(foto)}" alt=""></td>' if foto else ""
    )
    logo = (RECURSOS / "logo.png").as_uri()
    temporada = f" · Temporada {etiqueta}" if etiqueta else ""
    return f"""
    <table class="cabecera"><tr>{img}
      <td class="quien">
        <p class="kicker">Informe de scouting · {_e(comp.nombre)}{html.escape(temporada)}</p>
        <h1>{_e(j.get("Nombre"))}</h1>
        <p class="bio">{" · ".join(_e(x) for x in bio if x)}</p>
      </td>
      <td class="marca"><img src="{logo}" alt="Basketmática"></td>
    </tr></table>"""


def _cifras(vista: Dict[str, Any], comp: Any) -> str:
    promedios = (vista.get("temporada") or {}).get("promedios") or {}
    rangos = (vista.get("frente_a_la_liga") or {}).get("cifras") or {}
    celdas = ""
    for clave, etiqueta, _ in comp.cifras_clave:
        rango = rangos.get(etiqueta)
        pct = ""
        if rango:
            p = _num(rango.get("percentil")) or 0
            color = NEUTRO if clave == "Minutos" else _color(p)
            pct = (
                f'<p class="rango"><span class="punto" style="background:{color}"></span>'
                f"P{int(p)} · {_e(rango.get('nivel'))}</p>"
            )
        celdas += (
            f'<td><p class="valor">{_e(promedios.get(clave))}</p>'
            f'<p class="etiqueta">{_e(etiqueta)}</p>{pct}</td>'
        )
    ranks = (vista.get("temporada") or {}).get("rankings_liga") or {}
    top = []
    for clave, puesto in ranks.items():
        n = re.search(r"\d+", str(puesto))
        if n:
            top.append(f"#{n.group(0)} en {clave.lower()}")
    linea = (
        f'<p class="rankings">Ranking oficial: {_e(" · ".join(top[:6]))}</p>'
        if top
        else ""
    )
    return f'<table class="cifras"><tr>{celdas}</tr></table>{linea}'


def _fila_barra(m: Dict[str, Any], orientativo: bool) -> str:
    p = _num(m.get("percentil")) or 0
    corta = "muestra_corta" in m or orientativo
    if m.get("tipo") == "estilo":
        relleno = f"border:0.09rem solid {INK_SOFT};height:0.4rem;"
    else:
        relleno = f"background:{_color(p)};height:0.58rem;"
    if corta:
        relleno += "opacity:0.35;"
    marca = "*" if "muestra_corta" in m else ""
    return (
        f'<tr><td class="m">{_e(m.get("metrica"))}{marca}</td>'
        f'<td class="v">{_e(m.get("valor"))}</td>'
        f'<td class="b"><div class="pista"><div class="relleno" style="width:{p:.0f}%;{relleno}">'
        f'</div><div class="mitad"></div></div></td>'
        f'<td class="p">{p:.0f}</td></tr>'
    )


def _frente_a_la_liga(vista: Dict[str, Any], comp: Any) -> str:
    liga = vista.get("frente_a_la_liga")
    if not liga:
        return (
            _h2("Frente a la liga")
            + '<p class="nota">Sin datos de liga para este jugador y temporada: las cifras se '
            "muestran sin percentil.</p>"
        )
    areas: Dict[str, List[Dict[str, Any]]] = {}
    for m in liga.get("metricas") or []:
        areas.setdefault(m.get("area", ""), []).append(m)
    orientativo = "aviso" in liga
    columnas = {0: "", 1: ""}
    alturas = [0, 0]
    for area, metricas in areas.items():
        col = 0 if alturas[0] <= alturas[1] else 1
        filas = "".join(_fila_barra(m, orientativo) for m in metricas)
        columnas[col] += f'<h4>{_e(area)}</h4><table class="barras">{filas}</table>'
        alturas[col] += len(metricas) + 1
    cortas = [
        f"{m['metrica']}: {m['muestra_corta']}"
        for m in liga.get("metricas") or []
        if m.get("muestra_corta")
    ]
    notas = [liga.get("aviso"), liga.get("desfase")]
    if cortas:
        notas.append(
            "* Muestra corta, pesa más el azar que el jugador: "
            + " · ".join(cortas)
            + "."
        )
    sin_umbral = [
        m["metrica"] for m in liga.get("metricas") or [] if m.get("sin_umbral")
    ]
    if sin_umbral:
        notas.append(
            f"{' y '.join(sin_umbral)}: sin fiabilidad medida, no cuentan como fortaleza ni "
            "debilidad."
        )
    if comp.nota_umbrales:
        notas.append(comp.nota_umbrales)
    avisos = "".join(f'<p class="nota">{_e(n)}</p>' for n in notas if n)
    leyenda = (
        '<p class="nota leyenda">Percentil en la liga (la raya es la mitad): '
        f'<span class="punto" style="background:{ACCENT}"></span>65 o más '
        f'<span class="punto" style="background:{NEUTRO}"></span>35-64 '
        f'<span class="punto" style="background:{NEGATIVO}"></span>menos de 35 '
        f'<span class="punto hueco"></span>estilo de juego, sin juicio. '
        "En TOV% un percentil alto significa pocas pérdidas.</p>"
    )
    return (
        _h2("Frente a la liga", "calculado por Basketmática")
        + f'<table class="dos"><tr><td>{columnas[0]}</td><td>{columnas[1]}</td></tr></table>'
        + leyenda
        + avisos
    )


def _rol(analisis: Dict[str, Any]) -> str:
    rol = analisis.get("rol")
    return _h2("Rol y sostenibilidad") + f'<p class="rol">{_e(rol)}</p>' if rol else ""


def _lectura(vista: Dict[str, Any], analisis: Dict[str, Any]) -> str:
    bloques = (
        ("Fortalezas", "fortalezas", ACCENT),
        ("Debilidades", "debilidades", NEGATIVO),
        ("Qué vigilar", "que_vigilar", SPOT),
    )
    celdas = ""
    for titulo, clave, color in bloques:
        lis = "".join(f"<li>{_e(p)}</li>" for p in analisis.get(clave) or [])
        lis = lis or "<li>Nada que señalar con muestra suficiente.</li>"
        celdas += f'<td style="border-top:0.22rem solid {color}"><h3>{titulo}</h3><ul>{lis}</ul></td>'
    nota = vista.get("nota_temporada")
    aviso = f'<p class="nota">{_e(nota)}</p>' if nota else ""
    return (
        _h2("Lectura")
        + aviso
        + f'<p class="resumen">{_e(analisis.get("resumen"))}</p>'
        + f'<table class="tres"><tr>{celdas}</tr></table>'
    )


# ─── Página 2 ─────────────────────────────────────────────────────────────────


def _tabla(cabecera: List[str], filas: List[str], clase: str = "datos") -> str:
    th = "".join(f"<th>{_e(c)}</th>" for c in cabecera)
    return f'<table class="{clase}"><thead><tr>{th}</tr></thead><tbody>{"".join(filas)}</tbody></table>'


def _tiro(vista: Dict[str, Any]) -> str:
    tiros = vista.get("tiro") or []
    otros = vista.get("otros") or {}
    if not tiros and not otros:
        return ""
    etiqueta = (vista.get("temporada") or {}).get("etiqueta", "")
    hay_liga = any("mediana_liga" in t for t in tiros)
    cabecera = ["Lanzamiento", "Anotados / intentados por partido", "Acierto"]
    if hay_liga:
        cabecera += ["Percentil", "Mediana de la liga", "% de sus puntos"]
    filas, cortas = [], []
    for t in tiros:
        marca = ""
        if t.get("muestra_corta"):
            marca = "*"
            cortas.append(f"{t.get('tipo')}: {t['muestra_corta']}")
        celdas = [
            f"<td class='izq'>{_e(t.get('tipo'))}</td>",
            f"<td>{_e(t.get('anotados'))} / {_e(t.get('intentados'))}</td>",
            f"<td><b>{_e(t.get('acierto'))}{marca}</b></td>",
        ]
        if hay_liga:
            p = _num(t.get("percentil"))
            punto = (
                f'<span class="punto" style="background:{_color(p)}"></span>{p:.0f}'
                if p is not None
                else "—"
            )
            celdas += [
                f"<td>{punto}</td>",
                f"<td>{_e(t.get('mediana_liga'))}</td>",
                f"<td>{_e(t.get('puntos_pct'))}</td>",
            ]
        filas.append(f"<tr>{''.join(celdas)}</tr>")
    bloque = _h2("Perfil de tiro", etiqueta) + _tabla(cabecera, filas) if filas else ""
    if hay_liga:
        nota = "El percentil de acierto exige 0,5 intentos por partido de su equipo."
        if "aviso" in (vista.get("frente_a_la_liga") or {}):
            nota += " Los percentiles son orientativos: no llega al mínimo de minutos."
        bloque += f'<p class="nota">{nota}</p>'
    if cortas:
        bloque += f'<p class="nota">* Muestra corta. {_e(" · ".join(cortas))}.</p>'
    if otros:
        linea = " · ".join(f"{k}: <b>{_e(v)}</b>" for k, v in otros.items())
        bloque += f'<p class="otros">{linea}</p>'
    return bloque


def _consecutivas(a: str, b: str) -> bool:
    """'20-21' → '23-24' no lo son: en medio jugó en otra liga o no jugó."""
    try:
        return int(b[:2]) == (int(a[:2]) + 1) % 100
    except ValueError:
        return True


def _grafico(
    titulo: str,
    etiquetas: List[str],
    valores: List[float],
    mediana: List[Optional[float]],
) -> str:
    ancho, alto, x0, x1, y0, y1 = 250, 112, 14, 236, 16, 90
    todos = valores + [m for m in mediana if m is not None]
    margen = (max(todos) - min(todos)) * 0.15 or 1
    lo, hi = min(todos) - margen, max(todos) + margen

    def x(i: int) -> float:
        return x0 + (x1 - x0) * i / max(len(valores) - 1, 1)

    def y(v: float) -> float:
        return y1 - (y1 - y0) * (v - lo) / (hi - lo)

    def texto(
        px: float, py: float, s: str, color: str, peso: int = 500, tam: float = 8
    ) -> str:
        return (
            f'<text x="{px:.1f}" y="{py:.1f}" text-anchor="middle" font-family="BM Display" '
            f'font-size="{tam}" font-weight="{peso}" fill="{color}">{html.escape(s)}</text>'
        )

    piezas = [
        f'<line x1="{x0}" y1="{y1 + 6}" x2="{x1}" y2="{y1 + 6}" stroke="{LINE}"/>'
    ]
    puntos_mediana = [(x(i), y(m)) for i, m in enumerate(mediana) if m is not None]
    if len(puntos_mediana) >= 2:
        trazo = " ".join(f"{a:.1f},{b:.1f}" for a, b in puntos_mediana)
        piezas.append(
            f'<polyline points="{trazo}" fill="none" stroke="{INK_SOFT}" stroke-width="1.2" '
            f'stroke-dasharray="5,3"/>'
        )
    for i in range(1, len(valores)):
        if _consecutivas(etiquetas[i - 1], etiquetas[i]):
            piezas.append(
                f'<line x1="{x(i - 1):.1f}" y1="{y(valores[i - 1]):.1f}" x2="{x(i):.1f}" '
                f'y2="{y(valores[i]):.1f}" stroke="{ACCENT}" stroke-width="2"/>'
            )
    etiquetados = {
        0,
        len(valores) - 1,
        valores.index(max(valores)),
        valores.index(min(valores)),
    }
    for i, v in enumerate(valores):
        piezas.append(
            f'<circle cx="{x(i):.1f}" cy="{y(v):.1f}" r="3.2" fill="{ACCENT}" stroke="{BG}" '
            f'stroke-width="1.4"/>'
        )
        if i in etiquetados:
            debajo = v == min(valores) and v != max(valores)
            py = y(v) + (12 if debajo else -7)
            piezas.append(texto(x(i), py, f"{v:.1f}".replace(".", ","), INK, 700))
        piezas.append(texto(x(i), y1 + 17, etiquetas[i], INK_SOFT, tam=7.5))
    leyenda = (
        '<span class="discontinua"></span> mediana de la liga'
        if len(puntos_mediana) >= 2
        else ""
    )
    return (
        f'<h4>{_e(titulo)}</h4><svg viewBox="0 0 {ancho} {alto}" width="100%">{"".join(piezas)}</svg>'
        f'<p class="nota">{leyenda}&#160;</p>'
    )


def _evolucion(vista: Dict[str, Any], comp: Any) -> str:
    cronologica = list(reversed(vista.get("trayectoria") or []))
    medias = vista.get("mediana_ts_liga") or {}
    graficos = []
    clave, titulo = comp.serie_evolucion
    for columna, nombre, con_mediana in (
        ("TS%", "TS% por temporada", True),
        (clave, titulo, False),
    ):
        datos = [
            (str(t.get("Temporada", "")), v)
            for t in cronologica
            if (v := _num(t.get(columna))) is not None
        ]
        if len(datos) >= 2:
            etiquetas, valores = [d[0] for d in datos], [d[1] for d in datos]
            mediana = [_num(medias.get(t)) if con_mediana else None for t in etiquetas]
            graficos.append(_grafico(nombre, etiquetas, valores, mediana))
    if not graficos:
        return ""
    celdas = "".join(f"<td>{g}</td>" for g in graficos)
    return _h2("Evolución") + f'<table class="dos"><tr>{celdas}</tr></table>'


def _trayectoria(vista: Dict[str, Any], comp: Any) -> str:
    temporadas = vista.get("trayectoria") or []
    total_liga = vista.get("total_liga") or {}
    if not temporadas:
        return ""
    cols = [
        (k, et) for k, et in comp.col_trayectoria if any(t.get(k) for t in temporadas)
    ]
    cortas = vista.get("muestra_corta") or {}

    def fila(t: Dict[str, Any], marcadas: List[str], clase: str = "") -> str:
        celdas = "".join(
            f"<td>{_e(t.get(k))}{'*' if k in marcadas else ''}</td>"
            if t.get(k) or k != "Club"
            else "<td></td>"
            for k, _ in cols
        )
        return f'<tr class="{clase}">{celdas}</tr>'

    por_temporada = cortas.get("trayectoria") or {}
    filas = [fila(t, por_temporada.get(t.get("Temporada"), [])) for t in temporadas]
    if len(total_liga) > 1:
        filas.append(fila(total_liga, cortas.get("total_liga") or [], "total"))
    total = vista.get("trayectoria_temporadas_totales")
    nota = "TS% calculada por Basketmática a partir de puntos e intentos oficiales."
    if por_temporada or cortas.get("total_liga"):
        nota += " * Muestra corta (fiabilidad inferior a 0,5)."
    return (
        _h2(
            "Trayectoria",
            f"últimas {len(temporadas)} de {total} temporadas" if total else "",
        )
        + _tabla([et for _, et in cols], filas)
        + f'<p class="nota">{_e(nota)}</p>'
    )


def _similares(vista: Dict[str, Any], comp: Any) -> str:
    lista = vista.get("similares") or []
    if len(lista) < 2:
        return ""
    m = comp.minutos_normalizacion
    filas = []
    for i, s in enumerate(lista):
        parecido = "referencia" if i == 0 else s.get("parecido")
        celdas = [s.get(k) for k in ("temporada", "equipo", "pts", "reb", "ast", "ts")]
        filas.append(
            f'<tr class="{"propio" if i == 0 else ""}"><td class="izq">{_e(s.get("nombre"))}</td>'
            + "".join(f"<td>{_e(c)}</td>" for c in celdas)
            + f"<td><b>{_e(parecido)}</b></td></tr>"
        )
    cabecera = [
        "Jugador", "Temp.", "Equipo", f"PTS/{m}", f"REB/{m}", f"AST/{m}", "TS%", "Parecido",
    ]  # fmt: skip
    return (
        _h2("Perfiles parecidos", "calculados, no elegidos por la IA")
        + _tabla(cabecera, filas)
        + '<p class="nota">Parecido de 0 a 100 entre perfiles de puntos, rebotes, asistencias, '
        "robos, tapones, pérdidas, triples y tiros libres por minuto y TS%. Describe estilo y "
        "producción, no calidad ni defensa.</p>"
    )


def _metodo(vista: Dict[str, Any], comp: Any, analisis: Dict[str, Any]) -> str:
    liga = vista.get("frente_a_la_liga") or {}
    partes = []
    if liga:
        partes.append(
            f"<b>Percentiles:</b> {_e(liga.get('alcance'))}. No se separa por posición."
        )
    partes.append(
        f"<b>Datos:</b> {_e(comp.fuente)}. Las métricas derivadas las calcula Basketmática."
    )
    partes.append(
        f"<b>Texto:</b> redactado con IA ({_e(analisis.get('_modelo'))}) sobre estas cifras; "
        "las frases con números que no están en los datos se descartan."
    )
    return (
        '<div class="metodo">'
        + " ".join(partes)
        + '<p class="clubes">Newsletter gratuita, con análisis de baloncesto y los datos de '
        f'cada estudio: <a href="{html.escape(comp.enlace_newsletter("pdf", "pie"))}">'
        "basketmatica.beehiiv.com</a><br>Informes de equipo y de rival para clubes: "
        '<a href="https://basketmatica.com/servicios/">basketmatica.com/servicios</a></p></div>'
    )


# ─── Documento ────────────────────────────────────────────────────────────────


def _css(escala: float, comp: Any) -> str:
    fuentes = "".join(
        f'@font-face{{font-family:"{familia}";font-weight:{peso};'
        f'src:url("{(RECURSOS / "fuentes" / fichero).as_uri()}");}}'
        for familia, peso, fichero in (
            ("BM Display", 500, "SpaceGrotesk-Medium.ttf"),
            ("BM Display", 700, "SpaceGrotesk-Bold.ttf"),
            ("BM Text", 400, "SourceSerif4-Regular.ttf"),
            ("BM Text", 600, "SourceSerif4-SemiBold.ttf"),
        )
    )
    pie = re.sub(
        r'["\\\n]', " ", f"Basketmática · basketmatica.com · Datos: {comp.fuente}"
    )
    return f"""{fuentes}
@page {{
  size: A4; margin: 10mm 12mm 13mm; background: {BG};
  @bottom-left {{ content: "{pie}"; font: 500 7pt "BM Display"; color: {INK_SOFT}; }}
  @bottom-right {{ content: counter(page) " / " counter(pages); font: 500 7pt "BM Display"; color: {INK_SOFT}; }}
}}
html {{ font-size: {9.4 * escala:.2f}pt; }}
body {{ margin: 0; font-family: "BM Text", serif; line-height: 1.4; color: {INK}; }}
p {{ margin: 0; }}
table {{ width: 100%; border-collapse: collapse; }}
td, th {{ padding: 0; vertical-align: top; }}
h1, h2, h3, h4, th, .kicker, .bio, .valor, .etiqueta, .rango, .rankings, .otros,
.barras td, .datos td, .nota, .clubes {{ font-family: "BM Display", sans-serif; font-weight: 500; }}
h1 {{ margin: 0.1rem 0; font-size: 2.35rem; line-height: 1.05; color: {BRAND}; font-weight: 700; }}
h2 {{ margin: 1.05rem 0 0.5rem; padding-bottom: 0.22rem; border-bottom: 0.16rem solid {ACCENT};
     font-size: 1.12rem; font-weight: 700; color: {BRAND}; }}
h2 span {{ margin-left: 0.6rem; font-size: 0.8rem; font-weight: 500; color: {INK_SOFT}; }}
h3 {{ margin: 0 0 0.3rem; font-size: 0.86rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.08rem; }}
h4 {{ margin: 0.25rem 0 0.15rem; font-size: 0.8rem; font-weight: 700; text-transform: uppercase;
     letter-spacing: 0.08rem; color: {ACCENT_600}; }}
.cabecera td {{ vertical-align: middle; }}
.cabecera .foto {{ width: 6.2rem; }}
.cabecera .foto img {{ width: 5.4rem; height: 6.4rem; object-fit: cover; object-position: top center; }}
.cabecera .marca {{ width: 6.8rem; text-align: right; vertical-align: top; }}
.cabecera .marca img {{ width: 6.6rem; }}
.kicker {{ font-size: 0.76rem; letter-spacing: 0.16rem; text-transform: uppercase; color: {ACCENT_600}; }}
.bio {{ font-size: 0.9rem; color: {INK_SOFT}; }}
.titular {{ margin-top: 0.7rem; padding: 0.55rem 0.8rem; background: {COURT}; color: {COURT_INK};
           border-radius: 0.3rem; font-size: 1.18rem; font-weight: 600; line-height: 1.3; }}
.cifras {{ margin-top: 0.6rem; table-layout: fixed; border-collapse: separate; border-spacing: 0.35rem 0; }}
.cifras td {{ padding: 0.4rem 0.2rem; text-align: center; background: {SURFACE}; border: 0.07rem solid {LINE}; border-radius: 0.3rem; }}
.valor {{ font-size: 1.85rem; font-weight: 700; line-height: 1.1; }}
.etiqueta {{ font-size: 0.74rem; letter-spacing: 0.1rem; color: {INK_SOFT}; }}
.rango {{ font-size: 0.76rem; }}
.rankings {{ margin-top: 0.3rem; font-size: 0.8rem; color: {ACCENT_600}; }}
.punto {{ display: inline-block; width: 0.52rem; height: 0.52rem; margin-right: 0.22rem; border-radius: 0.3rem; }}
.punto.hueco {{ width: 0.4rem; height: 0.4rem; border: 0.07rem solid {INK_SOFT}; }}
.dos {{ table-layout: fixed; }}
.dos > tbody > tr > td:first-child {{ padding-right: 0.9rem; }}
.dos > tbody > tr > td:last-child {{ padding-left: 0.9rem; }}
.barras td {{ padding: 0.19rem 0; font-size: 0.86rem; vertical-align: middle; white-space: nowrap; }}
.barras .m {{ width: 29%; }}
.barras .v {{ width: 19%; text-align: right; padding-right: 0.5rem; font-weight: 700; }}
.barras .p {{ width: 9%; text-align: right; color: {INK_SOFT}; }}
.pista {{ position: relative; height: 0.58rem; background: {LINE}; border-radius: 0.14rem; }}
.relleno {{ position: absolute; top: 0; left: 0; border-radius: 0 0.14rem 0.14rem 0; box-sizing: border-box; }}
.mitad {{ position: absolute; left: 50%; top: -0.1rem; width: 0.08rem; height: 0.78rem; background: {INK}; opacity: 0.55; }}
.nota {{ margin-top: 0.3rem; font-size: 0.71rem; line-height: 1.45; color: {INK_SOFT}; }}
.leyenda .punto {{ margin-left: 0.4rem; }}
.resumen {{ font-size: 1.1rem; line-height: 1.52; }}
.tres {{ margin-top: 0.6rem; table-layout: fixed; border-collapse: separate; border-spacing: 0.35rem 0; }}
.tres td {{ padding: 0.45rem 0.55rem; background: {SURFACE}; border-radius: 0.2rem; }}
.tres ul {{ margin: 0; padding-left: 0.95rem; font-size: 0.99rem; line-height: 1.4; }}
.tres li {{ margin-bottom: 0.2rem; }}
.segunda {{ break-before: page; }}
.segunda h2:first-of-type {{ margin-top: 0.6rem; }}
.datos th {{ padding: 0.28rem 0.2rem; background: {COURT}; color: {COURT_INK}; font-size: 0.7rem;
            font-weight: 700; letter-spacing: 0.04rem; text-align: center; vertical-align: middle; }}
.datos td {{ padding: 0.2rem; border-bottom: 0.07rem solid {LINE}; font-size: 0.82rem; text-align: center; }}
.datos td.izq {{ text-align: left; }}
.datos tr.total td {{ border-top: 0.12rem solid {BRAND}; font-weight: 700; }}
.datos tr.propio td {{ background: {SURFACE}; font-weight: 700; }}
.otros {{ margin-top: 0.4rem; font-size: 0.82rem; }}
.discontinua {{ display: inline-block; width: 1.2rem; margin-right: 0.2rem; border-top: 0.1rem dashed {INK_SOFT}; vertical-align: middle; }}
.rol {{ font-size: 1.05rem; line-height: 1.5; }}
.metodo {{ margin-top: 0.9rem; padding-top: 0.45rem; border-top: 0.07rem solid {ACCENT};
          font-size: 0.72rem; line-height: 1.5; color: {INK_SOFT}; }}
.clubes {{ margin-top: 0.25rem; font-weight: 700; color: {BRAND}; }}
.clubes a {{ color: {ACCENT_600}; }}
"""


def render_html(
    vista: Dict[str, Any], analisis: Dict[str, Any], comp: Any, escala: float = 1.0
) -> str:
    nombre = (vista.get("jugador") or {}).get("Nombre")
    etiqueta = (vista.get("temporada") or {}).get("etiqueta", "")
    titular = analisis.get("titular")
    primera = (
        _cabecera(vista, comp)
        + (f'<p class="titular">{_e(titular)}</p>' if titular else "")
        + _cifras(vista, comp)
        + _frente_a_la_liga(vista, comp)
        + _lectura(vista, analisis)
        + _rol(analisis)
    )
    segunda = (
        f'<p class="kicker">{_e(nombre)} · {_e(comp.nombre)} {_e(etiqueta)}</p>'
        + _tiro(vista)
        + _evolucion(vista, comp)
        + _trayectoria(vista, comp)
        + _similares(vista, comp)
        + _metodo(vista, comp, analisis)
    )
    return (
        f'<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">'
        f"<title>{_e(nombre)} · Informe de scouting · Basketmática</title>"
        f"<style>{_css(escala, comp)}</style></head><body>{primera}"
        f'<div class="segunda">{segunda}</div></body></html>'
    )


def maquetar(vista: Dict[str, Any], analisis: Dict[str, Any], comp: Any):
    """Documento de WeasyPrint, reduciendo el tamaño hasta que quepa en dos páginas."""
    for escala in _ESCALAS:
        fuentes = FontConfiguration()
        documento = HTML(string=render_html(vista, analisis, comp, escala)).render(
            font_config=fuentes
        )
        if len(documento.pages) <= 2:
            break
    return documento


def render_pdf(vista: Dict[str, Any], analisis: Dict[str, Any], comp: Any) -> bytes:
    return maquetar(vista, analisis, comp).write_pdf()
