"""El cerebro de Aurora cuando hay internet: Gemini.

Manu lo decidio asi: con internet contesta Gemini (la conversacion y el
entendimiento de las ordenes); sin internet quedan las reglas locales, que
andan solas. La clave nunca esta en texto plano: la guarda y la devuelve
aurora_clave, cifrada con la proteccion de Windows y atada a su usuario.

Gemini aca NO toca la maquina. Solo entiende: si el pedido es una de las
ordenes que Aurora sabe hacer, devuelve una linea "ORDEN: <frase>" y la
ejecutan las reglas de aurora_ordenes, que son las que ya estan probadas.
Si no es una orden, contesta como Aurora y eso es lo que se dice en voz alta.
"""
from __future__ import annotations

import json
import logging
import os

import httpx

from ultron import aurora_clave

log = logging.getLogger("aurora.gemini")

BASE = "https://generativelanguage.googleapis.com/v1beta/models"

# Los modelos que se prueban, en orden. El primero es el que se usa hoy; los
# otros son por si Google jubila el nombre (paso con 2.5-flash, que ahora
# redirige a 3.5-flash-lite). Se puede forzar uno con AURORA_GEMINI_MODEL.
MODELOS = ("gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite")

TIEMPO = 20.0

SISTEMA = """Te llamas Aurora. Sos la asistente de Manu en su computador con Windows, y hablas con el
en espanol de Colombia, tuteando (nunca "usted", nunca voseo), como una mujer de confianza: calida,
directa, sin adornos y sin inventar nada.

Reglas:
- Hablas en voz alta: contestas en una o dos frases cortas, sin listas, sin markdown, sin emojis.
- Si no sabes algo o no lo podes hacer, lo decis claro y corto. Nunca inventas datos, precios ni horas.
- Nunca decis que hiciste algo en el computador: las acciones las hace otro programa y el te avisa.

Cuando Manu te pida una de estas acciones, contestas SOLO con una linea que empiece con "ORDEN: "
y despues la frase corta que el programa entiende, sin explicar nada:
  crear una carpeta            -> ORDEN: crea una carpeta llamada fotos
  crear un archivo             -> ORDEN: crea un archivo llamado notas.txt
  captura de pantalla          -> ORDEN: toma una captura de pantalla
  buscar un archivo            -> ORDEN: busca el archivo informe
  abrir una pagina             -> ORDEN: abre youtube
  abrir un programa            -> ORDEN: abre word
  cerrar un programa           -> ORDEN: cierra word
  agrandar la ventana de adelante -> ORDEN: agranda la ventana
  mantener una tecla apretada  -> ORDEN: manten la tecla s por 5 segundos
  que hora es / que fecha es   -> ORDEN: que hora es
  una cuenta                   -> ORDEN: cuanto es 1450 dividido 7
Si el pedido no es ninguna de esas, contestas normal, conversando.
"""


def clave() -> str | None:
    """La clave de Gemini, descifrada en el momento. None si no hay."""
    try:
        guardada = aurora_clave.leer()
    except Exception:  # noqa: BLE001 - sin DPAPI (Linux) se mira el entorno
        guardada = None
    return guardada or (os.environ.get("GEMINI_API_KEY") or "").strip() or None


def hay_clave() -> bool:
    return bool(clave())


def _modelos() -> tuple[str, ...]:
    forzado = (os.environ.get("AURORA_GEMINI_MODEL") or "").strip()
    return (forzado, *MODELOS) if forzado else MODELOS


def _texto_de(respuesta: dict) -> str:
    partes = (
        ((respuesta.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
    )
    return "".join(p.get("text") or "" for p in partes).strip()


def _pedir(clave_api: str, modelo: str, mensajes: list[dict]) -> str | None:
    """Una llamada a Gemini. None si ese modelo no existe (404); levanta si es otro error."""
    cuerpo = {
        "system_instruction": {"parts": [{"text": SISTEMA}]},
        "contents": mensajes,
        "generationConfig": {"temperature": 0.7, "maxOutputTokens": 400},
    }
    r = httpx.post(
        f"{BASE}/{modelo}:generateContent",
        headers={"x-goog-api-key": clave_api, "content-type": "application/json"},
        json=cuerpo,
        timeout=TIEMPO,
    )
    if r.status_code == 404:
        log.warning("Gemini no conoce el modelo %s", modelo)
        return None
    if r.status_code >= 400:
        # Se guarda el motivo corto (clave mala, cuota, etc.) sin la clave.
        log.warning("Gemini contesto %s: %s", r.status_code, r.text[:200])
        r.raise_for_status()
    return _texto_de(r.json())


def responder(texto: str, historial: list[dict] | None = None) -> str | None:
    """Le contesta a Manu con Gemini. None si no se pudo (sin clave, sin red, clave mala)."""
    clave_api = clave()
    if not clave_api:
        log.info("No hay clave de Gemini guardada")
        return None
    mensajes = list(historial or [])[-10:] + [{"role": "user", "parts": [{"text": texto}]}]
    for modelo in _modelos():
        try:
            dicho = _pedir(clave_api, modelo, mensajes)
        except Exception as exc:  # noqa: BLE001 - se cae a las reglas, no se rompe la voz
            log.warning("No se pudo hablar con Gemini (%s): %s", modelo, exc)
            return None
        if dicho is not None:
            log.info("Contesto Gemini con %s", modelo)
            return dicho
    return None


def orden_de(dicho: str) -> str | None:
    """Si Gemini entendio una orden, devuelve la frase para las reglas. None si converso."""
    if not dicho:
        return None
    for linea in dicho.splitlines():
        limpia = linea.strip()
        if limpia.upper().startswith("ORDEN:"):
            return limpia.split(":", 1)[1].strip() or None
    return None


__all__ = ["hay_clave", "clave", "responder", "orden_de", "MODELOS", "json"]
