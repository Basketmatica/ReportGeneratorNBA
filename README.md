# Generador de Reportes NBA · Basketmática

Aplicación que genera informes de scouting en PDF de jugadores de la NBA: datos de balldontlie y ESPN, percentiles frente a toda la liga y una lectura redactada por un modelo de lenguaje.

Es la herramienta que alimenta la sección de reportes de [Basketmática](https://basketmatica.com). Tiene un generador hermano para la Liga Endesa (`ReportGeneratorACB`) con el mismo núcleo: mismo informe, mismas reglas y mismo control del texto de la IA.

## El informe

Dos páginas A4.

1. **La lectura:** titular, minutos, puntos, rebotes, asistencias y recuperaciones con su percentil, métricas de anotación, creación, rebote y defensa frente a la liga, resumen, fortalezas, debilidades, qué vigilar y rol.
2. **El detalle:** perfil de tiro, evolución del TS% y de los puntos, trayectoria, cinco perfiles parecidos y método.

## Cómo funciona

1. **Jugador.** El nombre se resuelve contra la base estática de `nba_api` (sin red) y se completa en balldontlie.
2. **Datos.** Perfil (balldontlie y ESPN) y estadísticas de ESPN por temporada, con los intentos de tiro. Las temporadas con traspaso se agrupan en una fila. Sin partidos en la temporada más reciente, se usa la última con partidos.
3. **Referencia de liga.** Dos llamadas a ESPN (jugadores y equipos de la temporada del informe), cacheadas un día. De ahí salen los percentiles y los perfiles parecidos. Si ESPN no responde, el informe sale sin ellos.
4. **Vista del informe.** Todo lo que pinta el PDF se reúne en un único diccionario en formato español. Qué es fortaleza, debilidad, estilo de juego o muestra insuficiente lo decide Python a partir de los percentiles, no el modelo.
5. **Lectura con IA.** El modelo recibe esos datos y devuelve JSON. Después, Python normaliza el texto y descarta toda frase con una cifra que no esté en los datos, así como las fortalezas o debilidades sobre métricas de estilo o de muestra corta. Si lo que queda no sirve, se prueba el siguiente modelo.
6. **PDF.** HTML y SVG propios, con los colores y las tipografías de la marca, convertidos con WeasyPrint.

### Qué significa cada cosa

- **Percentiles:** frente a los jugadores de la misma temporada con al menos 8 minutos por partido de su equipo. No se separan por posición; lo que es propio de un puesto (el rebote en un base, las asistencias en un pívot) no se cuenta como debilidad.
- **Perfiles parecidos:** distancia entre perfiles por minuto de puntos, rebotes, asistencias, robos, tapones, pérdidas, triples y tiros libres, más TS%. Describen estilo y producción, no calidad.
- **Métricas calculadas:** las que van bajo «Frente a la liga», la TS% por temporada y los parecidos las calcula Basketmática; jugador y liga, siempre con la misma fórmula.

## Estructura

```
streamlit_app.py   Interfaz y límite de uso
nba_data.py        Datos de balldontlie y ESPN, y referencia de liga
report_nba.py      Configuración de la competición y vista
informe_comun.py   Vista, prompt y verificador
informe_render.py  Maquetación del PDF
referencia.py      Percentiles y perfiles parecidos
llm_client.py      Cadena de modelos
acceso.py          Cuota diaria y suscriptores
recursos/          Tipografías (licencia OFL) y logo
```

Estos ficheros son **idénticos** en los dos generadores. Tras cambiar uno, cópialo al otro repositorio y comprueba que `diff` no devuelve nada:

```bash
for f in informe_comun.py informe_render.py referencia.py llm_client.py acceso.py test_comun.py; do
  diff $f ../ReportGeneratorACB/$f
done
diff -r recursos ../ReportGeneratorACB/recursos
```

## Modelos

La cadena es solo de planes gratuitos. Cada modelo es un eslabón y tiene su propio cupo; si uno no responde, se pasa al siguiente.

| Proveedor | Secrets | Notas |
|---|---|---|
| Groq | `GROQ_API_KEY`, `GROQ_MODEL` (lista separada por comas) | Principal. Unos 3.500 tokens por informe |
| Cloudflare Workers AI | `CLOUDFLARE_API_KEY`, `CLOUDFLARE_BASE_URL` | 10.000 neuronas gratis al día |
| Cerebras | `CEREBRAS_API_KEY` | Sin plan gratuito permanente: cuando se agota el crédito, se salta |
| OpenRouter | `OPENROUTER_API_KEY` | Opcional; hay que añadirlo a `LLM_PROVIDERS` |

`LLM_PROVIDERS` fija el orden (por defecto `groq,cloudflare,cerebras`). Gemini no se usa: sus términos exigen el plan de pago para dar servicio a usuarios del Espacio Económico Europeo.

## Límite de uso

3 informes nuevos al día sin registro y 10 con un correo suscrito a la newsletter, comprobado en Beehiiv. Volver a descargar un informe ya generado no cuenta. El recuento vive en memoria (se reinicia con la app) y no guarda correos ni direcciones IP, solo un hash. Sin las claves de Beehiiv no se pide correo.

## Probarlo en local

```bash
pip install -r requirements.txt
streamlit run streamlit_app.py
```

En `.streamlit/secrets.toml`:

```toml
BALLDONTLIE_API_KEY = "..."      # app.balldontlie.io
GROQ_API_KEY = "..."             # console.groq.com
# GROQ_MODEL = "qwen/qwen3.8-27b,openai/gpt-oss-120b,openai/gpt-oss-20b"
# CLOUDFLARE_API_KEY = "..."
# CLOUDFLARE_BASE_URL = "https://api.cloudflare.com/client/v4/accounts/<ACCOUNT_ID>/ai/v1"
# CEREBRAS_API_KEY = "..."
# BEEHIIV_API_KEY = "..."
# BEEHIIV_PUBLICATION_ID = "pub_..."
```

## Tests

Sin red:

```bash
uv run --no-project --with pytest --with "httpx>=0.27,<0.30" --with "nba_api>=1.10,<2" --with "weasyprint>=62,<70" \
  pytest test_comun.py test_informe.py
```
