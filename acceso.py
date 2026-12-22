"""
acceso.py — Límite diario de informes, ampliado para suscriptores de la newsletter.

Este archivo es IDÉNTICO en ReportGeneratorACB y ReportGeneratorNBA.

Sin registro: LIMITE_ANONIMO informes nuevos al día. Con un correo suscrito a la
newsletter: LIMITE_SUSCRIPTOR. Volver a descargar un informe ya pedido no cuenta.

Es un límite blando: se cuenta en memoria (se reinicia con la app) y por IP, o
por sesión si el alojamiento no la da. No se guarda ningún correo ni IP: solo un
hash con sal aleatoria, y la suscripción se consulta a Beehiiv con

    BEEHIIV_API_KEY = "..."
    BEEHIIV_PUBLICATION_ID = "..."

Sin esas dos claves no se pide correo y rige el límite sin registro.
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Optional, Set, Tuple
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger(__name__)
# httpx registra la URL de cada petición y la de Beehiiv lleva el correo.
for _nombre in ("httpx", "httpcore"):
    logging.getLogger(_nombre).setLevel(logging.WARNING)

LIMITE_ANONIMO = 3
LIMITE_SUSCRIPTOR = 10
MAX_CORREOS_POR_DIA = 5  # correos distintos que puede probar un visitante
_TTL_ALTA_S = 3600
_TTL_BAJA_S = 120  # quien acaba de suscribirse no debe esperar una hora
TTL_INFORME_S = 7 * 24 * 3600  # lo que dura un PDF en la caché de la app
_ZONA = ZoneInfo("Europe/Madrid")
_CORREO_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ComprobacionFallida(RuntimeError):
    """No se ha podido preguntar a Beehiiv."""


@dataclass
class Credenciales:
    api_key: str
    publicacion: str

    @classmethod
    def de(cls, secrets: Dict[str, Any]) -> Optional["Credenciales"]:
        key = str(secrets.get("BEEHIIV_API_KEY", "")).strip()
        pub = str(secrets.get("BEEHIIV_PUBLICATION_ID", "")).strip()
        return cls(key, pub) if key and pub else None


def ip_cliente(cabeceras: Dict[str, str], ip_conexion: Optional[str]) -> Optional[str]:
    """Primera IP de X-Forwarded-For (detrás de un proxy) o la de la conexión."""
    for nombre, valor in cabeceras.items():
        if nombre.lower() == "x-forwarded-for" and valor.strip():
            return valor.split(",")[0].strip()
    return ip_conexion


def consultar_beehiiv(correo: str, cred: Credenciales) -> bool:
    url = (
        f"https://api.beehiiv.com/v2/publications/{quote(cred.publicacion, safe='')}"
        f"/subscriptions/by_email/{quote(correo, safe='')}"
    )
    try:
        r = httpx.get(
            url, headers={"Authorization": f"Bearer {cred.api_key}"}, timeout=8.0
        )
        if r.status_code == 404:
            return False
        if r.status_code == 200:
            return (r.json().get("data") or {}).get("status") == "active"
    except (httpx.HTTPError, ValueError) as exc:
        # Solo el tipo: el mensaje de la excepción puede incluir la URL con el correo.
        raise ComprobacionFallida(exc.__class__.__name__) from None
    raise ComprobacionFallida(f"HTTP {r.status_code}")


@dataclass
class _Dia:
    fecha: str = ""
    usados: Dict[str, Set[str]] = field(default_factory=dict)  # identidad → informes
    correos: Dict[str, Set[str]] = field(
        default_factory=dict
    )  # visitante → correos probados


class Cuotas:
    """Una instancia por proceso, compartida entre sesiones."""

    def __init__(
        self,
        consultar: Callable[[str, Credenciales], bool] = consultar_beehiiv,
        hoy: Callable[[], str] = lambda: datetime.now(_ZONA).date().isoformat(),
    ) -> None:
        self._consultar = consultar
        self._hoy = hoy
        self._sal = os.urandom(16)
        self._lock = threading.Lock()
        self._dia = _Dia()
        self._altas: Dict[str, Tuple[float, bool]] = {}
        self._generados: Dict[str, float] = {}  # informe → cuándo se generó

    def _hash(self, texto: str) -> str:
        return hashlib.sha256(self._sal + texto.encode()).hexdigest()

    def _al_dia(self) -> _Dia:
        hoy = self._hoy()
        if self._dia.fecha != hoy:
            self._dia = _Dia(hoy)
        return self._dia

    def visitante(self, ip: Optional[str], sesion: str) -> str:
        """Identidad anónima: la IP si es pública (detrás de un proxy no lo es)."""
        try:
            publica = bool(ip) and ipaddress.ip_address(ip).is_global
        except ValueError:
            publica = False
        return self._hash(f"ip:{ip}" if publica else f"sesion:{sesion}")

    def es_suscriptor(self, correo: str, visitante: str, cred: Credenciales) -> bool:
        """
        Raises
        ------
        ValueError           Correo mal escrito o demasiados correos probados.
        ComprobacionFallida  Beehiiv no responde.
        """
        correo = (correo or "").strip().lower()
        if len(correo) > 254 or not _CORREO_RE.match(correo):
            raise ValueError("Ese correo no parece válido.")
        clave = self._hash(f"correo:{correo}")
        with self._lock:
            # Evita que se use el formulario para averiguar quién está suscrito.
            probados = self._al_dia().correos.setdefault(visitante, set())
            if clave not in probados and len(probados) >= MAX_CORREOS_POR_DIA:
                raise ValueError(
                    "Demasiados correos distintos hoy. Vuelve a probar mañana."
                )
            probados.add(clave)
            cacheada = self._altas.get(clave)
        if cacheada:
            momento, alta = cacheada
            if time.monotonic() - momento < (_TTL_ALTA_S if alta else _TTL_BAJA_S):
                return alta
        alta = self._consultar(correo, cred)
        with self._lock:
            self._altas[clave] = (time.monotonic(), alta)
        return alta

    def identidad_suscriptor(self, correo: str) -> str:
        return self._hash(f"correo:{correo.strip().lower()}")

    def restantes(self, identidad: str, limite: int) -> int:
        with self._lock:
            return max(0, limite - len(self._al_dia().usados.get(identidad, ())))

    def reservar(self, identidad: str, limite: int, informe: str) -> Optional[bool]:
        """
        Apunta un informe. `True`: consume cuota. `False`: no la consume (ya pedido
        hoy o ya generado). `None`: no queda. Si la generación falla, `liberar`.
        """
        with self._lock:
            usados = self._al_dia().usados.setdefault(identidad, set())
            generado = self._generados.get(informe)
            if generado is not None and time.monotonic() - generado < TTL_INFORME_S:
                return False
            if informe in usados:
                return False
            if len(usados) >= limite:
                return None
            usados.add(informe)
            return True

    def confirmar(self, informe: str) -> None:
        """El informe está generado y en caché."""
        with self._lock:
            self._generados.setdefault(informe, time.monotonic())

    def liberar(self, identidad: str, informe: str) -> None:
        with self._lock:
            self._al_dia().usados.get(identidad, set()).discard(informe)
