"""Tope de memoria de Aurora: 6144 MB, el presupuesto que fijo Manu.

Su PC tiene 8 GB en un solo modulo y no va a comprar mas RAM, asi que Aurora
tiene un techo duro de 6 GB. Este modulo lo vigila y, cuando se pasa, hace algo
util en vez de morir:

  1. Avisa en voz alta (una sola vez, no en cada vuelta).
  2. Suelta lo que se puede soltar sin romper nada: el modelo chico del oido se
     descarta y se vuelve a cargar cuando haga falta.
  3. Si despues de eso sigue arriba, apaga el oido y lo dice: queda conversando
     por la ventana, que es lo que Manu pidio para el caso de quedarse sin micro.

Nunca mata el proceso: apagar a Aurora de golpe es peor que ir lento.
"""
from __future__ import annotations

import logging
import os
import threading
import time

log = logging.getLogger("aurora.tope")

TOPE_MB = int(os.environ.get("ULTRON_AURORA_TOPE_MB", "6144"))
CADA_S = float(os.environ.get("ULTRON_AURORA_TOPE_CADA", "20"))
AVISO_MB = 128  # por debajo del tope no se dice nada

# Apuro: no es el tope de Manu (6144 MB, que se respeta), es el freno de mano para
# que Aurora no arrastre el Windows entero. En un equipo de 8 GB, si al sistema le
# quedan menos de estos megas libres, Windows empieza a pagar con el disco y se
# cuelga todo. Antes de llegar ahi, Aurora se cierra sola y lo dice.
LIBRE_MIN_MB = int(os.environ.get("ULTRON_AURORA_LIBRE_MIN_MB", "400"))
APURO_MB = int(os.environ.get("ULTRON_AURORA_APURO_MB", "5120"))


def libre_sistema_mb() -> float:
    """Cuanta memoria le queda libre al Windows entero, en MB (0 si no se puede saber)."""
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return 0.0
    try:
        return round(psutil.virtual_memory().available / (1024 * 1024), 1)
    except Exception:  # noqa: BLE001
        return 0.0


def medir_mb(pid: int | None = None) -> float:
    """Cuanto ocupa Aurora entera (el proceso y todo lo que cuelga de el), en MB."""
    try:
        import psutil
    except Exception:  # noqa: BLE001 - sin psutil no se puede medir, y se dice
        return 0.0
    try:
        raiz = psutil.Process(pid or os.getpid())
        procesos = [raiz] + raiz.children(recursive=True)
    except Exception:  # noqa: BLE001
        return 0.0
    total = 0
    vistos = set()
    for p in procesos:
        try:
            total += p.memory_info().rss
            vistos.add(p.pid)
        except Exception:  # noqa: BLE001 - un proceso que se cerro justo ahora
            continue
    # Ollama puede correr como servicio aparte (no cuelga de Aurora), y es la
    # pieza mas pesada: si esta, se cuenta igual.
    try:
        for p in psutil.process_iter(["name", "memory_info"]):
            nombre = (p.info.get("name") or "").lower()
            if p.pid in vistos:
                continue
            if nombre.startswith(("ollama", "llama-server", "llama_server")):
                info = p.info.get("memory_info")
                if info:
                    total += info.rss
    except Exception:  # noqa: BLE001 - sin permiso para ver procesos ajenos
        pass
    return round(total / (1024 * 1024), 1)


class VigilanteTope:
    """Mide cada tanto y avisa. La decision vive en revisar(), que es pura
    (salvo el medidor, que se puede reemplazar para probarla)."""

    def __init__(self, decir=None, aliviar=None, tope_mb: int | None = None,
                 medidor=None, cada_s: float | None = None, cerrar=None,
                 libre=None):
        self.decir = decir
        self.aliviar = aliviar
        self.cerrar = cerrar
        self.libre = libre or libre_sistema_mb
        self.cerrado = False
        self._cerrar_pedido = False
        self.tope = int(tope_mb or TOPE_MB)
        self.medidor = medidor or medir_mb
        self.cada_s = float(cada_s or CADA_S)
        self.avisado = False
        self.aliviado = False
        self.apagado = False
        self.ultimo = 0.0
        self._parar = threading.Event()
        self._hilo: threading.Thread | None = None

    # -- la decision -------------------------------------------------
    def revisar(self) -> str | None:
        """Una vuelta. Devuelve lo que hay que decir, o None si no hay nada."""
        self.ultimo = self.medidor()
        if not self.ultimo:
            return None
        # Primero el freno de mano: quedarse sin memoria para todo el Windows es lo
        # que tumba el equipo, y eso no se arregla soltando el modelo del oido.
        libre = self.libre()
        if self.cerrar and not self.cerrado and (
            self.ultimo >= APURO_MB or (libre and libre < LIBRE_MIN_MB)
        ):
            self.cerrado = True
            self._cerrar_pedido = True
            log.error(
                "memoria de apuro: Aurora %.0f MB, libre del sistema %.0f MB "
                "(disparo: %d MB o libre < %d MB)",
                self.ultimo,
                libre,
                APURO_MB,
                LIBRE_MIN_MB,
            )
            return ("Me estoy quedando sin memoria y no quiero arrastrar tu compu. "
                    "Me cierro; abrime de nuevo cuando puedas.")
        if self.ultimo <= self.tope:
            if self.avisado:  # bajo otra vez: se puede volver a avisar si sube
                log.info("memoria de vuelta abajo: %.0f MB", self.ultimo)
                self.avisado = False
                self.aliviado = False
            return None
        if not self.aliviado:
            self.aliviado = True
            if self.aliviar:
                try:
                    self.aliviar()
                except Exception as e:  # noqa: BLE001
                    log.warning("no pude soltar nada: %s", e)
            log.warning("memoria arriba del tope: %.0f MB (tope %d)", self.ultimo, self.tope)
            return ("Me estoy pasando de memoria: %.0f megas de %d. Suelto lo que puedo."
                    % (self.ultimo, self.tope))
        if not self.apagado:
            self.apagado = True
            log.warning("sigo arriba del tope (%.0f MB): apago el oido", self.ultimo)
            return ("Sigo pasado de memoria. Apago el oído hasta que me reinicies; "
                    "por la ventana te sigo haciendo caso.")
        if not self.avisado:
            self.avisado = True
        return None

    # -- el hilo -----------------------------------------------------
    def arrancar(self) -> None:
        if self._hilo:
            return

        def vuelta():
            while not self._parar.wait(self.cada_s):
                dicho = self.revisar()
                if dicho and self.decir:
                    try:
                        self.decir(dicho)
                    except Exception as e:  # noqa: BLE001
                        log.warning("no pude avisar del tope: %s", e)
                if self._cerrar_pedido:
                    self._cerrar_pedido = False
                    try:
                        self.cerrar()
                    except Exception as e:  # noqa: BLE001
                        log.warning("no pude cerrarme por memoria: %s", e)
                    return

        self._hilo = threading.Thread(target=vuelta, daemon=True, name="aurora-tope")
        self._hilo.start()

    def parar(self) -> None:
        self._parar.set()


def arrancar(decir=None, aliviar=None, cerrar=None) -> VigilanteTope:
    """Atajo: arma el vigilante con el tope de siempre y lo pone a andar."""
    v = VigilanteTope(decir=decir, aliviar=aliviar, cerrar=cerrar)
    v.arrancar()
    return v


if __name__ == "__main__":  # comprobacion rapida, sin app
    print("tope:", TOPE_MB, "MB | ahora:", medir_mb(), "MB")
