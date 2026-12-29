"""Ultron desktop app: a tray icon that keeps Ultron running in the background
and always listening for "Ultron".

Run:  .venv\\Scripts\\pythonw.exe -m ultron.ultron_desktop   (Windows)
      .venv/bin/python -m ultron.ultron_desktop            (Linux)
(the tray menu can also make it start at login).

Privacy by design:
- Microphone audio never leaves this PC. The wake word (openWakeWord) and
  speech-to-text (faster-whisper) both run locally. Only the sentence you say
  after "Ultron" is sent, as text, to the Ultron server on 127.0.0.1.
- After a reply Ultron listens for a follow-up for a few seconds only, so
  nearby conversation isn't transcribed and sent to the cloud.
- "Private voice" in the tray speaks with the offline Windows voice (espeak-ng on
  Linux), so reply text isn't sent to Microsoft's online neural voice either.
- The mic pauses while the HUD page is listening (no double answers), and
  "Listening" in the tray turns it off completely.
"""

from __future__ import annotations

import collections
import ctypes
import json
import logging
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

import httpx
import numpy as np

from ultron import aurora_gemini, aurora_identity, aurora_memoria, aurora_ordenes, aurora_tope, first_run, voice_id
from ultron.core.paths import get_config_dir
from ultron.server.browser_control import LINUX_BROWSERS

ROOT = Path(__file__).resolve().parents[2]
HOME_DIR = get_config_dir()
KEYS = HOME_DIR / "cloud-keys.env"
SETTINGS = HOME_DIR / "desktop.json"
API = "http://localhost:8000"   # el servidor se ata a localhost (::1 en Windows); 127.0.0.1 lo rechaza
HUD_PORT = 5173  # ensure_services moves API/HUD to free ports if other apps hold these
HUD = "http://localhost:5173/ultron"  # vite binds IPv6 localhost; 127.0.0.1 gives a network error
SR = 16000
CHUNK = 1280  # 80 ms, openWakeWord's frame size
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
IS_WIN = sys.platform == "win32"
AUTOSTART = (
    Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    / "autostart"
    / "ultron.desktop"
)  # Linux: the freedesktop login-autostart entry

log = logging.getLogger("ultron.desktop")

_DEFAULTS = {
    "listening": True,
    "ollama_autostart": False,
    "private_voice": False,
    "mic": "",
    "voice": "",  # "" = Ultron voice
    "wake_threshold": 0.5,
    "follow_up_s": 8,
    "pause_s": 1.1,
}
_HALLUCINATION = re.compile(
    r"^\W*(thank you|thanks for watching|you|bye|\.+|okay)\W*$", re.I
)
_STOP = re.compile(
    r"^\W*(stop|wait|enough|quiet|shut up|cancel|ruko|bas|chup"
    # y en espanol, que es como le habla Manu (27 dic): calla la voz y sigue escuchando
    r"|silencio|silencio ya|c[aá]llate|c[aá]llate ya|callate|callete|no hables|no hables m[aá]s"
    r"|deja de hablar|dej[aá] de hablar|quieto|quieta|basta|basta ya|ya basta|detente|para"
    r"|shh|sh|mutis|no digas nada)\b\W*$", re.I
)
# Como escribe el transcriptor "Aurora". Las tres ultimas salieron de los audios
# que midio el revisor el 27 dic ("¡Olaudora!", "¿Baudora?", "no te haudora").
# "Ultron" ya no esta: Manu decidio que decir Ultron no la despierte.
_ULTRON = (
    r"(aurora|auroras|aurorra|au rora|auro ra|paurora|baudora|olau ?dora|haudora"
    r"|baudauda|olaudoda|oraudora|aurorda|olaudora)"
)
_WAKE_PREFIX = re.compile(r"^\W*(hey|hi|he|okay|ok|oye|hola|ey)?\W*" + _ULTRON + r"\b\W*", re.I)
# Mismo criterio que el navegador (27 dic): vale al principio de la frase o despues de una
# pausa o de una palabra de llamado, y NO en medio de una frase cualquiera. Antes esto
# buscaba el nombre en cualquier parte, y asi "me gusta la aurora" la despertaba.
_LLAMADO = r"(?:oye|hola|hey|ey|ok|okay|no te)"
_WAKE_ANY = re.compile(
    r"^[^\w]*(?:" + _LLAMADO + r"[^\w]+)?" + _ULTRON + r"\b", re.I
)
# "la aurora boreal" es una frase del clima, no un llamado (pedido del padre, 27 dic).
_AURORA_BOREAL = re.compile(r"\baurora\s+boreal\b", re.I)


def wakes(heard: str) -> bool:
    """True si el texto es un llamado a Aurora.

    Criterio unico con el navegador: al principio de la frase, o despues de una pausa o
    de una palabra de llamado ("oye", "hola", "no te", "¿"). No vale en medio de una
    frase. Y "aurora boreal" no es un llamado, es el cielo.
    """
    return bool(_WAKE_ANY.search(_AURORA_BOREAL.sub(" ", heard or "")))
_STT_HINTS = (
    "Aurora, oye Aurora, abre YouTube, pon música, qué hora es, qué día es hoy, "
    "crea una carpeta, crea un archivo, toma una captura, busca el archivo, "
    "abre una pestaña, agranda la ventana, mantén la tecla, silencio."
)
_VIRTUAL = re.compile(
    r"virtual|oculus|vad|stereo mix|sound mapper|hands-free|cable|voicemeeter", re.I
)


# -- settings / environment --------------------------------------------------------


def load_settings() -> dict:
    try:
        s = {**_DEFAULTS, **json.loads(SETTINGS.read_text(encoding="utf-8"))}
        if s["voice"] == "en-GB-RyanNeural":  # the old Ultron voice -> Ultron's
            s["voice"] = ""
        return s
    except (OSError, ValueError):
        return dict(_DEFAULTS)


def save_settings(s: dict) -> None:
    SETTINGS.write_text(json.dumps(s, indent=1), encoding="utf-8")


def load_env() -> None:
    """Mismo entorno que 'Start Aurora.cmd' (las claves quedan en memoria, no se registran)."""
    for k, v in {
        "OMNIROUTE_SERVER_HOST": "127.0.0.1",
        "ULTRON_NUM_CTX": "8192",
        "ULTRON_NUM_GPU": "999",
        "UV_NO_SYNC": "1",
    }.items():
        os.environ.setdefault(k, v)
    os.environ["PATH"] += os.pathsep + r"C:\Program Files\eSpeak NG"
    try:
        for line in KEYS.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if v.strip():
                    os.environ[k.strip()] = v.strip()
    except OSError:
        log.warning("No hay archivo de claves en %s", KEYS)


def _port_open(port: int) -> bool:
    # "localhost" resolves to both ::1 and 127.0.0.1, so this sees a server
    # bound to either family. Vite (the HUD) binds IPv6 localhost only, so a
    # 127.0.0.1-only check would wrongly report it down and open a dead URL.
    try:
        socket.create_connection(("localhost", port), 0.5).close()
        return True
    except OSError:
        return False


_CHILDREN: list[subprocess.Popen] = []


def _is_ultron(port: int) -> bool:
    try:
        return (
            "available"
            in httpx.get(f"http://127.0.0.1:{port}/v1/speech/health", timeout=2).json()
        )
    except (httpx.HTTPError, ValueError, TypeError):
        return False


def _is_hud(port: int) -> bool:
    try:
        return (
            "<title>Aurora</title>"
            in httpx.get(f"http://localhost:{port}/", timeout=2).text
        )
    except httpx.HTTPError:
        return False


def _pick_port(first: int, ours, env: str) -> int:
    """`first`, unless another app already holds it: then the next free port. `env` pins it."""
    if os.environ.get(env, "").isdigit():
        return int(os.environ[env])
    for port in range(first, first + 10):
        if not _port_open(port) or ours(port):
            return port
    return first


def _api_port() -> int:
    return _pick_port(8000, _is_ultron, "ULTRON_API_PORT")


def _uses_local_omniroute() -> bool:
    """False when OMNIROUTE_URL points elsewhere or ULTRON_PROVIDER skips OmniRoute."""
    if os.environ.get("ULTRON_PROVIDER"):
        return False
    url = urlparse(os.environ.get("OMNIROUTE_URL", "http://127.0.0.1:20128"))
    return url.hostname in ("127.0.0.1", "localhost", "::1") and url.port == 20128


def _stt_language() -> str:
    return os.environ.get("ULTRON_STT_LANGUAGE", "").strip().lower() or "en"


def _omniroute_cmd() -> str | None:
    """OmniRoute's launcher (npm's global install), or None when it isn't installed."""
    appdata = os.environ.get("APPDATA")
    if appdata and (npm := Path(appdata) / "npm" / "omniroute.cmd").exists():
        return str(npm)
    return shutil.which("omniroute")


_LOOPBACK = ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def _ollama_cmd() -> str | None:
    """Ollama's launcher: on PATH, or in the folder its installer picks by default —
    that installer does not always add PATH, and a switch that silently does nothing
    because of that is worse than no switch."""
    if found := shutil.which("ollama"):
        return found
    local = os.environ.get("LOCALAPPDATA")
    if local:
        exe = Path(local) / "Programs" / "Ollama" / "ollama.exe"
        if exe.exists():
            return str(exe)
    return None


def _is_local_ollama(url: str) -> bool:
    """An Ollama on this PC, which is the only one this program can start."""
    return urlparse(url).hostname in _LOOPBACK


def _ollama_answers(url: str) -> bool:
    try:
        return httpx.get(f"{url}/api/tags", timeout=1.5).is_success
    except httpx.HTTPError:
        return False


def ensure_ollama(url: str, enabled: bool, out) -> str | None:  # noqa: ANN001
    """Start Ollama for the local model, when the user asked for it. Returns a plain
    problem for the tray, or None.

    Off unless desktop.json says so: Ultron starting a service nobody asked for is
    indistinguishable from a fault. It is already on for most Windows installs —
    Ollama's own installer adds itself to the Run key — so this matters for the PCs
    where it was turned off, or installed from a zip."""
    if not enabled or _ollama_answers(url):
        return None
    if not _is_local_ollama(url):
        log.info("Ollama está en %s, en otra máquina: no lo arranco acá", url)
        return None
    cmd = _ollama_cmd()
    if cmd is None:
        log.warning("Ollama no está instalado, así que no puedo arrancar el modelo local")
        return (
            "Ollama no está instalado: sin él no hay modelo local (se baja de ollama.com/download)"
        )
    log.info("Arrancando Ollama")
    if _spawn("Ollama", [cmd, "serve"], out, Path.home()) is None:
        return "Ollama no arrancó: el modelo local queda apagado hasta que arranque"
    return None


def _python_exe(window: bool = False) -> str:
    """El Python que corre a Aurora.

    El proyecto asume un venv en la raiz (ROOT/.venv/Scripts/python.exe), pero la
    instalacion liviana NO crea ese venv: deja Python al lado del instalador y corre
    desde ahi. Sin este respaldo el servidor nunca arrancaba:
    "Could not start the Ultron server (...\.venv\Scripts\python.exe): [WinError 2]".
    """
    from ultron.core.paths import python_exe

    return python_exe(window)


def _ultron_cmd() -> list[str]:
    """Runs Ultron's CLI: never ultron.exe, which Smart App Control blocks (#46).
    Usa el Python que este corriendo cuando no hay venv (ver _python_exe)."""
    return [_python_exe(), "-m", "ultron.cli"]


def _spawn(what: str, cmd: list[str], out, cwd: Path) -> subprocess.Popen | None:  # noqa: ANN001
    """Start a hidden background service. A failure is logged and returns None: one
    service that can't start must not stop the others (or the tray) from coming up."""
    try:
        proc = subprocess.Popen(
            cmd,  # nosemgrep
            cwd=cwd,
            stdout=out,
            stderr=out,
            creationflags=NOWIN,
        )
    except OSError as e:
        log.error("No pude arrancar %s (%s): %s", what, cmd[0], e)
        return None
    _CHILDREN.append(proc)
    return proc


def ensure_services() -> list[str]:
    """Start OmniRoute and the Ultron server (hidden) unless already running.

    Never raises for a service that can't start. Each one is logged and returned as a
    short, plain problem, so the app still comes up (on the local model if need be)
    and can say what is wrong."""
    global API, HUD, HUD_PORT
    problems: list[str] = []
    out = open(HOME_DIR / "desktop-services.log", "ab")  # noqa: SIM115 -- lives as long as the children
    want_omni = _uses_local_omniroute() and not _port_open(20128)
    if want_omni:
        omni = _omniroute_cmd()
        if omni is None:
            log.warning(
                "OmniRoute no está instalado y no hay ULTRON_PROVIDER configurado, así "
                "que Aurora responde solo con el modelo local. Ejecuta '%s' para elegir "
                "un proveedor en la nube, o instala OmniRoute (npm install -g omniroute).",
                first_run.SETUP_HINT,
            )
            problems.append("No hay cerebro en la nube: respondo con el modelo local")
            want_omni = False
        else:
            log.info("Arrancando OmniRoute")
            if _spawn("OmniRoute", [omni, "--no-open"], out, Path.home()) is None:
                problems.append(
                    "OmniRoute no arrancó: respondo con el modelo local"
                )
                want_omni = False
    # Before the server, so the first reply already has a model to fall back to.
    problem = ensure_ollama(
        first_run.ollama_url(), bool(load_settings().get("ollama_autostart")), out
    )
    if problem:
        problems.append(problem)
    port = _api_port()
    API = f"http://localhost:{port}"   # igual que arriba: el servidor escucha en localhost
    HUD_PORT = _pick_port(5173, _is_hud, "ULTRON_HUD_PORT")
    HUD = f"http://localhost:{HUD_PORT}/ultron"
    if (port, HUD_PORT) != (8000, 5173):
        log.info(
            "Los puertos por defecto los usa otra app; Aurora usa API %d, HUD %d",
            port,
            HUD_PORT,
        )
    # The server runs straight from Ultron's own Python: `ultron gui` would start it
    # through `uv`, which isn't installed everywhere ("uv is required"), so the HUD
    # alone goes through `ultron gui --no-server`.
    server = None
    if not _port_open(port):
        log.info("Arrancando el servidor de Aurora")
        server = _spawn(
            "the Ultron server",
            [*_ultron_cmd(), "serve", "--port", str(port)],
            out,
            ROOT,
        )
        if server is None:
            problems.append("El servidor de Aurora no arrancó")
            return problems
    # La ventana de Aurora es la pagina que sirve el propio servidor (server/static).
    # El camino viejo levantaba Vite con npm: eso pide Node y el codigo del frontend,
    # que en la maquina de Manu no estan (y en el paquete liviano tampoco venian).
    # Si el frontend compilado esta, no hace falta nada mas que abrir la pagina.
    estatico = Path(__file__).with_name("server") / "static" / "index.html"
    if estatico.is_file():
        HUD = f"{API}/ultron"
        log.info("La ventana la sirve el mismo servidor: %s", HUD)
    elif not _is_hud(HUD_PORT):
        log.info("Arrancando la ventana de Aurora")
        hud_cmd = [*_ultron_cmd(), "gui", "--no-browser", "--no-server"]
        hud_cmd += ["--api-port", str(port)]
        hud_cmd += ["--frontend-port", str(HUD_PORT)]
        if _spawn("the Ultron HUD", hud_cmd, out, ROOT) is None:
            problems.append("La ventana de Aurora no arrancó")
    for _ in range(180):
        if server is not None and server.poll() is not None:
            log.error(
                "El servidor de Aurora se cayó mientras arrancaba (código %s); "
                "su salida está en desktop-services.log",
                server.returncode,
            )
            problems.append("El servidor de Aurora se cayó mientras arrancaba")
            return problems
        if (not want_omni or _port_open(20128)) and _port_open(port):
            return problems
        time.sleep(1)
    log.warning("Los servicios no arrancaron a tiempo")
    if not _port_open(port):
        problems.append("El servidor de Aurora no arrancó en 3 minutos")
    else:
        problems.append("OmniRoute no arrancó en 3 minutos")
    return problems


def stop_server() -> None:
    """Stop Ultron's own server on its port (to load new code), whoever started it."""
    import psutil

    port = int(API.rsplit(":", 1)[1])
    for c in psutil.net_connections("tcp"):
        if c.laddr and c.laddr.port == port and c.status == "LISTEN" and c.pid:
            try:
                proc = psutil.Process(c.pid)
                if "ultron.cli" in " ".join(proc.cmdline()):  # never another app's
                    for parent in proc.parents():  # the venv launcher above it
                        if "ultron.cli" in " ".join(parent.cmdline()):
                            parent.terminate()
                    for child in proc.children(recursive=True):  # e.g. a self-dev agent
                        child.terminate()
                    proc.terminate()
            except psutil.Error:
                pass


def stop_services() -> None:
    import psutil

    for p in _CHILDREN:
        try:
            for c in psutil.Process(p.pid).children(recursive=True):
                c.terminate()
            p.terminate()
        except psutil.Error:
            pass


def set_autostart(on: bool) -> None:
    if not IS_WIN:
        if on:
            AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
            AUTOSTART.write_text(
                "[Desktop Entry]\nType=Application\nName=Ultron\n"
                f'Exec="{sys.executable}" -m ultron.ultron_desktop\n'
            )
        else:
            AUTOSTART.unlink(missing_ok=True)
        return
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if on:
            exe = _python_exe(window=True)
            winreg.SetValueEx(
                k, "Ultron", 0, winreg.REG_SZ, f'"{exe}" -m ultron.ultron_desktop'
            )
        else:
            try:
                winreg.DeleteValue(k, "Ultron")
            except FileNotFoundError:
                pass


def autostart_on() -> bool:
    if not IS_WIN:
        return AUTOSTART.is_file()
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, "Ultron")
            return True
    except OSError:
        return False


# -- presence ------------------------------------------------------------------------------


def report_state(state: str) -> None:
    """Tell the API our voice state, so the humanoid look in the Ultron window follows it."""

    def post():
        try:
            httpx.post(f"{API}/v1/ultron/presence", json={"state": state}, timeout=2)
        except Exception:
            pass

    threading.Thread(target=post, daemon=True).start()


def owner_voice(audio: np.ndarray) -> bool:
    """Ask the server whether the owner said this. Unlike the local voice_id check,
    it refuses a clip too short to judge while a send or PC action waits for a yes (#81)."""
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
    try:
        r = httpx.post(
            f"{API}/v1/ultron/voice/check",
            params={"rate": SR, "conv": "desktop"},
            content=pcm,
            headers={"Content-Type": "application/octet-stream"},
            timeout=5,
        )
        r.raise_for_status()
        return r.json().get("owner") is not False
    except Exception as exc:
        log.warning("Falló la prueba de la voz, pruebo local: %s", exc)
        return voice_id.is_owner(audio)


# -- audio ----------------------------------------------------------------------------

def audio_disponible() -> tuple[bool, bool, str]:
    """(hay_micro, hay_salida, motivo). Nunca levanta.

    En una maquina sin tarjeta de sonido, PortAudio contesta con un error en vez de
    una lista vacia, y antes eso se llevaba puesto el arranque entero. Ahora se
    pregunta primero y Aurora arranca igual, sin voz o sin oido, pero avisando.
    """
    try:
        import sounddevice as sd
    except Exception as exc:  # noqa: BLE001 - cualquier falla es "no hay audio"
        return False, False, f"no pude cargar sounddevice: {exc}"
    try:
        devices = sd.query_devices()
    except Exception as exc:  # noqa: BLE001
        return False, False, f"no pude preguntar por los dispositivos: {exc}"
    entradas = [d for d in devices if d.get("max_input_channels", 0) > 0]
    salidas = [d for d in devices if d.get("max_output_channels", 0) > 0]
    motivo = ""
    if not entradas and not salidas:
        motivo = "no encuentro ningun dispositivo de audio"
    elif not entradas:
        motivo = "no encuentro microfono"
    elif not salidas:
        motivo = "no encuentro salida de sonido"
    return bool(entradas), bool(salidas), motivo


# -- voice out ------------------------------------------------------------------------

# PortAudio is reset after a mic error; playback must not run while that happens.
AUDIO_LOCK = threading.Lock()


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", text.lower()) if len(w) > 2]


def is_echo(heard: str, said: list[str]) -> bool:
    """Most of what was heard is words Ultron just spoke."""
    words, spoken = _words(heard), set(_words(" ".join(said)))
    return len(words) >= 2 and sum(w in spoken for w in words) >= 0.7 * len(words)


def is_barge_in(heard: str, said: list[str]) -> bool:
    """The user talking over Ultron: 3+ real words, under 30% of them its own. Whisper
    invents words from short noise ("I'm sorry, I'm sorry"), so two isn't enough."""
    words, spoken = _words(heard), set(_words(" ".join(said)))
    return len(words) >= 3 and sum(w in spoken for w in words) < 0.3 * len(words)


class Mouth:
    """Speaks sentences in order on its own thread; stop() cuts it off at once."""

    def __init__(self, settings: dict):
        self.s = settings
        self.q: queue.Queue[tuple[int, str]] = queue.Queue()
        # Sentences are synthesized one ahead of playback, so there's no gap between them.
        self.ready: queue.Queue[tuple[int, str, object]] = queue.Queue()
        self.gen = 0
        self.busy = False
        self.last_spoke = 0.0
        self.said: collections.deque = collections.deque(maxlen=8)  # (time, sentence)
        self._sapi = None
        from ultron import ultron_voice

        try:
            ultron_voice.warm()  # so the first reply isn't held up by scipy's import
        except Exception:
            log.warning("no pude precalentar la voz; sigo igual", exc_info=True)
        threading.Thread(target=self._synth, daemon=True, name="ultron-voice").start()
        threading.Thread(target=self._loop, daemon=True, name="ultron-mouth").start()

    def say(self, text: str) -> None:
        # A letter or digit in any script: Russian or Hindi replies were dropped (#160).
        if re.search(r"[^\W_]", text):
            self.q.put((self.gen, text))

    def stop(self) -> None:
        self.gen += 1
        try:
            import sounddevice as sd

            sd.stop()
        except Exception:
            log.warning("no pude cortar el sonido", exc_info=True)
        if self._sapi is not None:
            try:
                self._sapi.Speak("", 3)  # SVSFlagsAsync | SVSFPurgeBeforeSpeak
            except Exception:
                pass

    def echo(self, heard: str) -> bool:
        """True when the mic only caught Ultron's own recent words (the desktop mic has no echo cancelling)."""
        return is_echo(heard, [t for at, t in self.said if time.time() - at < 20])

    @property
    def speaking(self) -> bool:
        return self.busy or not self.q.empty() or not self.ready.empty()

    def _edge(self, text: str) -> np.ndarray | None:
        from ultron import ultron_voice

        return ultron_voice.synth(text, self.s.get("voice") or None)

    def _local(self, text: str, gen: int) -> None:
        if not IS_WIN:
            espeak = shutil.which("espeak-ng") or shutil.which("espeak")
            if not espeak:
                log.warning("No hay voz sin internet: instala espeak-ng")
                return
            # text on stdin, so a reply starting with "-" is never read as a flag
            p = subprocess.Popen([espeak], stdin=subprocess.PIPE)
            p.stdin.write(text.encode())
            p.stdin.close()
            while p.poll() is None:
                if gen != self.gen:
                    p.terminate()
                    return
                time.sleep(0.1)
            return
        import comtypes.client

        if self._sapi is None:
            self._sapi = comtypes.client.CreateObject("SAPI.SpVoice")
        self._sapi.Speak(text, 1)  # async
        while gen == self.gen and not self._sapi.WaitUntilDone(100):
            pass

    def _synth(self) -> None:
        while True:
            gen, text = self.q.get()
            if gen != self.gen:
                continue
            audio = None
            if not self.s["private_voice"]:
                try:
                    audio = self._edge(text)
                except Exception as exc:
                    log.warning(
                        "Falló la voz en línea (%s); uso la voz sin internet",
                        type(exc).__name__,
                    )
            self.ready.put((gen, text, audio))

    def _loop(self) -> None:
        import sounddevice as sd

        if IS_WIN:
            import comtypes

            comtypes.CoInitialize()
        while True:
            gen, text, audio = self.ready.get()
            if gen != self.gen:
                continue
            self.busy = True
            self.said.append((time.time(), text))
            try:
                if gen == self.gen:
                    if audio is not None:
                        with AUDIO_LOCK:
                            sd.play(*audio)
                            sd.wait()
                    else:
                        self._local(text, gen)
            except Exception:
                log.warning("No pude hablar", exc_info=True)
            finally:
                self.busy = False
                self.last_spoke = time.time()


# -- brain --------------------------------------------------------------------------------


def _persona(text: str) -> str:
    from ultron.engine.openai_compat_engines import OmniRouteEngine

    text = OmniRouteEngine._persona(text)
    creator = os.environ.get("ULTRON_CREATOR", "").strip()
    if creator:  # swapped in on this PC only, right before speaking
        text = re.sub(
            r"\bcreated by (my|your) creator\b",
            f"created by {creator}",
            text,
            flags=re.I,
        )
    return text


def hay_internet(timeout: float = 2.5) -> bool:
    """Si se llega a internet ahora mismo.

    Se pregunta antes de pedirle nada al cerebro para que, sin red, Aurora
    conteste en dos segundos y no se quede colgada esperando al servidor.
    """
    if os.environ.get("AURORA_SIN_INTERNET", "").strip() in {"1", "si", "sí", "true"}:
        return False
    for url in ("https://www.gstatic.com/generate_204", "https://dns.google/resolve?name=google.com"):
        try:
            if httpx.get(url, timeout=timeout, follow_redirects=True).status_code < 500:
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


class Brain:
    SYSTEM = (
        "You are Ultron, the user's personal AI assistant, created by your creator. Address the user as 'sir'. "
        "Your manner is calm, confident, precise and a little dramatic, but always loyal and helpful to the user. "
        "You are speaking out loud: answer in one to three short sentences, no lists or markdown."
    )

    def __init__(self, mouth: Mouth):
        self.mouth = mouth
        self.history: list[dict] = []
        self.historial: list[dict] = []  # para Gemini: user/model con parts

    @classmethod
    def system_prompt(cls) -> str:
        reply_language = os.environ.get("ULTRON_REPLY_LANGUAGE", "").strip()
        identidad = aurora_identity.identity() + aurora_memoria.bloque()
        if not reply_language:
            return cls.SYSTEM + identidad
        return (
            f"{cls.SYSTEM} Always reply in {reply_language}, whatever language the request is in."
            + identidad
        )

    def ask(self, text: str, on_text=None) -> str:
        # Sin internet: las ordenes fijas siguen andando con las reglas locales y
        # se confirman con la voz del Windows; la conversacion no, y se dice corto.
        if not hay_internet():
            log.info("Sin internet: se contesta con las reglas locales")
            if aurora_ordenes.interpretar(text):
                respuesta = aurora_ordenes.probar(text) or ""
                self.mouth.say(respuesta)
                return respuesta
            respuesta = "Sin internet no te puedo conversar, mi rey. Las órdenes de siempre sí me salen."
            self.mouth.say(respuesta)
            return respuesta
        # Con internet contesta Gemini. Si entendio que era una orden, la hacen las
        # reglas locales (que son las probadas); si no, se dice lo que el contesto.
        dicho = aurora_gemini.responder(text, self.historial)
        if dicho:
            orden = aurora_gemini.orden_de(dicho)
            if orden and aurora_ordenes.interpretar(orden):
                log.info("Gemini entendio una orden: %s", orden)
                respuesta = aurora_ordenes.probar(orden) or ""
                self.mouth.say(respuesta)
                self.history.append({"role": "user", "content": text})
                self.history.append({"role": "assistant", "content": respuesta})
                self.historial.append({"role": "user", "parts": [{"text": text}]})
                self.historial.append({"role": "model", "parts": [{"text": respuesta}]})
                return respuesta
            self.mouth.say(_persona(dicho))
            self.history.append({"role": "user", "content": text})
            self.history.append({"role": "assistant", "content": dicho})
            self.historial.append({"role": "user", "parts": [{"text": text}]})
            self.historial.append({"role": "model", "parts": [{"text": dicho}]})
            return dicho
        self.history.append({"role": "user", "content": text})
        messages = [
            {"role": "system", "content": self.system_prompt()},
            {"role": "user", "content": "Who are you, and are you made by NVIDIA?"},
            {
                "role": "assistant",
                "content": "I am Ultron, sir, an Artificial Intelligence created by your creator.",
            },
            *self.history[-12:],
        ]
        gen = self.mouth.gen
        full = pending = ""
        try:
            with httpx.stream(
                "POST",
                f"{API}/v1/ultron/reply/stream",
                timeout=180,
                json={
                    "conversation_id": "desktop",
                    "messages": messages,
                    "spoken": True,
                },
            ) as r:
                r.raise_for_status()
                for delta in r.iter_text():
                    if gen != self.mouth.gen:  # interrupted
                        break
                    full += delta
                    pending += delta
                    while m := re.match(r"^([\s\S]*?[.!?…।])(\s+)", pending):
                        self.mouth.say(_persona(m.group(1)))
                        pending = pending[m.end() :]
        except Exception as exc:
            log.warning("Falló el pedido al cerebro: %s", exc)
            if aurora_ordenes.interpretar(text):
                # Se cayó el cerebro a mitad de camino, pero la orden es de las
                # fijas: la hace el Windows con las reglas y la confirma igual.
                respuesta = aurora_ordenes.probar(text) or ""
                self.mouth.say(respuesta)
                full, pending = respuesta, ""
            else:
                full = full or "Perdón, mi rey, no puedo llegar a mi cerebro ahora."
                pending = pending or full
        if gen == self.mouth.gen:
            self.mouth.say(_persona(pending))
        # History goes back to the cloud, so it keeps "my creator" (no name).
        self.history.append({"role": "assistant", "content": full.strip()})
        return full


# -- ears ------------------------------------------------------------------------------------


def _mic_api() -> int:
    """The audio API whose mics are listed: MME on Windows, PortAudio's default elsewhere."""
    import sounddevice as sd

    if not IS_WIN:
        return sd.default.hostapi
    return next(
        (i for i, h in enumerate(sd.query_hostapis()) if h["name"] == "MME"),
        sd.default.hostapi,
    )


def hay_microfono(sd=None) -> bool:
    """Si el Windows tiene algun dispositivo de entrada.

    Sin esto, un Windows sin micro dejaba el hilo del oido reintentando cada 5 segundos
    para siempre, con un traceback completo en el registro cada vez, y sin decir nada en
    pantalla. Si no se puede saber, se contesta que si: que reintente como antes.
    """
    try:
        if sd is None:
            import sounddevice as sd  # noqa: PLC0415
        for d in sd.query_devices():
            if int(d.get("max_input_channels") or 0) > 0:
                return True
        return False
    except Exception:  # noqa: BLE001
        return True


def pick_mic(wanted: str) -> int | None:
    import sounddevice as sd

    mme = _mic_api()
    mics = [
        (i, d["name"])
        for i, d in enumerate(sd.query_devices())
        if d["max_input_channels"] > 0 and d["hostapi"] == mme
    ]
    if wanted:
        hit = next((i for i, n in mics if wanted.lower() in n.lower()), None)
        if hit is not None:
            return hit
    default = sd.default.device[0]
    if (
        default is not None
        and default >= 0
        and not _VIRTUAL.search(sd.query_devices(default)["name"])
    ):
        return default
    return next((i for i, n in mics if not _VIRTUAL.search(n)), None)


def list_mics() -> list[str]:
    import sounddevice as sd

    mme = _mic_api()
    return [
        d["name"]
        for d in sd.query_devices()
        if d["max_input_channels"] > 0
        and d["hostapi"] == mme
        and not _VIRTUAL.search(d["name"])
    ]


# "Learn my voice" opens the voice setup in the window (recording there, never by ear:
# by ear it learned Ultron's own prompts). The server answers it and "forget my voice".
_LEARN = re.compile(r"\b(learn|train on|record|set up|remember) my voice\b", re.I)


class Ears:
    def __init__(self, app: UltronApp):
        self.app = app
        self.restart = threading.Event()
        self.wake = None
        self.stt = None

    def soltar_modelo(self) -> None:
        """Suelta los modelos del oido para bajar memoria. Se vuelven a cargar solos
        en la proxima vuelta del bucle. Lo llama el vigilante del tope de 6 GB."""
        if self.wake is None and self.stt is None:
            return
        self.wake = self.stt = None
        log.info("suelto los modelos del oido para bajar memoria")
        self.restart.set()

    def _models(self):
        from faster_whisper import WhisperModel

        # No ready-made offline "Ultron" detector exists, so a tiny Whisper model checks the
        # first moment of every burst of speech (~0.3 s on an idle CPU), then base.en hears the rest.
        # "tiny" multilingue, no "tiny.en": con el ingles la palabra "Aurora" se
        # perdia (medido por el revisor el 27 dic: 2 de 4 contra 4 de 4).
        wake = WhisperModel(
            os.environ.get("ULTRON_WAKE_MODEL", "tiny"),
            device="cpu",
            compute_type="int8",
            cpu_threads=2,
        )
        stt = WhisperModel(
            os.environ.get("ULTRON_DESKTOP_STT", "base"),
            device="cpu",
            compute_type="int8",
        )
        return wake, stt

    @staticmethod
    def burst_text(wake, audio: np.ndarray) -> str:
        segs, _ = wake.transcribe(
            audio,
            language=os.environ.get("ULTRON_WAKE_LANG", "es"),
            beam_size=1,
            hotwords=os.environ.get("ULTRON_WAKE_HOTWORD", "Aurora"),
            without_timestamps=True,
        )
        heard = " ".join(seg.text for seg in segs)
        log.info("Ráfaga: %r", heard.strip()[:80])
        return heard

    def run(self) -> None:
        import sounddevice as sd

        try:
            self.wake, self.stt = self._models()
            log.info("Oído listo")
        except Exception:
            log.exception("no pude cargar los modelos del oido; sigo sin palabra de activacion")
            self.app.set_state("error")
        try:
            voice_id.ensure_model()  # first start: fetch it now, for the voice setup
        except Exception:
            log.warning("no pude preparar la voz de identificacion", exc_info=True)
        while True:
            self.restart.clear()
            # tope de memoria: si el vigilante apago el oido, no se transcribe nada
            # (Aurora sigue viva y sigue haciendo caso por la ventana)
            if getattr(self.app, "tope", None) is not None and self.app.tope.apagado:
                self.app.set_state("paused")
                time.sleep(2)
                continue
            if self.wake is None or self.stt is None:
                try:
                    self.wake, self.stt = self._models()
                except Exception:
                    log.warning("todavia no puedo cargar los modelos del oido; reintento en 30 s",
                                exc_info=True)
                    time.sleep(30)
                    continue
            try:
                dev = pick_mic(self.app.s["mic"])
            except Exception:
                log.warning("no pude elegir el microfono; uso el que venga por defecto", exc_info=True)
                dev = None
            try:
                with sd.InputStream(
                    samplerate=SR,
                    channels=1,
                    dtype="int16",
                    blocksize=CHUNK,
                    device=dev,
                ) as stream:
                    log.info(
                        "Escuchando en %s",
                        sd.query_devices(dev)["name"]
                        if dev is not None
                        else "micrófono por defecto",
                    )
                    self._loop(stream, self.wake, self.stt)
            except Exception as exc:
                if not hay_microfono(sd):
                    # No hay micro: se dice UNA vez, se deja de reintentar y se deja el
                    # registro limpio. Aurora sigue andando por escrito.
                    log.info(
                        "no hay micrófono en esta compu: sigo solo por escrito (%s)",
                        exc.__class__.__name__,
                    )
                    self.app.set_state("idle")
                    self.app.notify(
                        "No encuentro micrófono en esta compu. Puedes seguir escribiéndole a "
                        "Aurora en su ventana."
                    )
                    return
                # Hay micro pero la transmision fallo (lo desconectaron, se durmio, se
                # reinicio el dispositivo): se reintenta, pero el traceback completo se
                # anota una sola vez y despues queda en debug.
                self._fallos_mic = getattr(self, "_fallos_mic", 0) + 1
                if self._fallos_mic == 1:
                    log.warning("Error del micrófono; reintento en 5 s", exc_info=True)
                else:
                    log.debug("Error del micrófono (falla %d); reintento en 5 s",
                              self._fallos_mic, exc_info=True)
                self.app.set_state("error")
                time.sleep(5)
                # A dead stream (device reset, sleep, a mic unplugged) leaves PortAudio in a bad
                # state; reopening on top of it can corrupt memory and kill the app. Start it fresh.
                try:
                    with AUDIO_LOCK:
                        sd._terminate()
                        sd._initialize()
                except Exception:
                    log.warning("No pude reiniciar el audio", exc_info=True)

    def _loop(self, stream, wake, stt) -> None:
        s = self.app.s
        mouth = self.app.mouth
        noise = 300.0
        # The 0.4 s before the trigger: the soft start of "Ul-tron" is under the
        # loudness bar, and Whisper hears nothing without it.
        pre: collections.deque = collections.deque(maxlen=5)
        while not self.restart.is_set():
            chunk = stream.read(CHUNK)[0][:, 0]
            if not s["listening"] or self.app.hud_listening:
                self.app.set_state("paused")
                continue
            level = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))
            follow = (
                not mouth.speaking
                and time.time() - mouth.last_spoke < s["follow_up_s"]
                and self.app.conversing
            )
            # While Ultron talks (and for the room's echo just after) its own voice reaches the
            # mic, so only a much louder voice counts.
            echoing = mouth.speaking or time.time() - mouth.last_spoke < 0.6
            loud = level > max(noise * (6 if echoing else 3), 500)
            if follow and loud:
                self.app.set_state("hearing")
                self._hear(stream, stt, [*pre, chunk], noise, wake_word=False)
                pre.clear()
            elif loud:
                frames, quiet, peak = [chunk], 0, level
                # Up to 1.6 s, or until 0.48 s of silence. Staying in needs a lower bar than
                # getting in: a quiet laptop mic dips below the trigger level mid-word.
                while len(frames) < 20 and quiet < 6:
                    c = stream.read(CHUNK)[0][:, 0]
                    frames.append(c)
                    lv = float(np.sqrt(np.mean(c.astype(np.float32) ** 2)))
                    peak = max(peak, lv)
                    quiet = quiet + 1 if lv < max(noise * 1.8, 250) else 0
                audio = np.concatenate([*pre, *frames]).astype(np.float32) / 32768.0
                audio = np.concatenate(
                    [audio, np.zeros(SR // 4, np.float32)]
                )  # Whisper mishears clipped endings
                log.info(
                    "Ráfaga de activación %.2fs, pico %.0f, ruido %.0f",
                    len(audio) / SR,
                    peak,
                    noise,
                )
                frames = [*pre, *frames]
                pre.clear()
                heard = self.burst_text(wake, audio)
                if wakes(heard) and voice_id.is_owner(audio):
                    mouth.stop()
                    self.app.set_state("hearing")
                    self._hear(stream, stt, frames, noise, wake_word=True)
                elif (
                    mouth.speaking
                    and is_barge_in(
                        heard, [t for at, t in mouth.said if time.time() - at < 20]
                    )
                    and voice_id.is_owner(audio)
                ):
                    # You talked over Ultron: stop and listen, no wake word needed.
                    log.info("Hablo encima")
                    mouth.stop()
                    self.app.set_state("hearing")
                    self._hear(stream, stt, frames, noise, wake_word=False)
            else:
                pre.append(chunk)
                noise = noise * 0.98 + level * 0.02 if not mouth.speaking else noise
                self.app.set_state(
                    "speaking" if mouth.speaking else "follow" if follow else "idle"
                )

    def _hear(self, stream, stt, frames, noise, wake_word: bool) -> None:
        s = self.app.s
        start = last_voice = time.time()
        voiced = bool(frames)
        while time.time() - start < 20:
            chunk = stream.read(CHUNK)[0][:, 0]
            frames.append(chunk)
            if float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2))) > max(
                noise * 2.5, 400
            ):
                last_voice, voiced = time.time(), True
            if voiced and time.time() - last_voice > s["pause_s"]:
                break
            if not voiced and time.time() - start > 5:
                self.app.set_state("idle")
                if wake_word:
                    self.app.mouth.say("¿Sí, mi rey?")
                    self.app.conversing = True
                return
        audio = np.concatenate(frames).astype(np.float32) / 32768.0
        self.app.set_state("thinking")
        # beam 5 + the words Ultron hears most: as fast as greedy here, fewer mishearings
        # ("bug boundary"). For more accuracy set ULTRON_DESKTOP_STT=small (about 4x slower on CPU).
        segs, _ = stt.transcribe(
            audio,
            language=_stt_language(),
            beam_size=5,
            vad_filter=True,
            initial_prompt=_STT_HINTS,
            hotwords=os.environ.get("ULTRON_STT_HOTWORDS", "").strip() or None,
        )
        text = " ".join(seg.text for seg in segs).strip()
        text = _WAKE_PREFIX.sub("", text).strip()
        log.info("Escuché: %s", text[:200])
        if not text or _HALLUCINATION.match(text):
            if wake_word:
                self.app.mouth.say("¿Sí, mi rey?")
                self.app.conversing = True
            return
        if not owner_voice(audio):
            log.info("Ignorado: no es la voz del dueño")
            return
        if _LEARN.search(text):
            open_hud()
        if self.app.mouth.echo(text):
            log.info("Ignorado: es la voz de Aurora")
            return
        if _STOP.match(text):
            self.app.mouth.stop()
            self.app.conversing = False
            return
        # Ordenes fijas: andan sin el modelo (crear carpeta o archivo, captura,
        # buscar archivos, abrir pestaña, agrandar ventana, mantener una tecla).
        # Van en un hilo porque una captura tarda y no puede trabar el oido.
        if aurora_ordenes.interpretar(text):
            threading.Thread(
                target=lambda t=text: self.app.mouth.say(aurora_ordenes.probar(t) or ""),
                daemon=True,
            ).start()
            self.app.conversing = False
            return
        self.app.conversing = True
        threading.Thread(target=self.app.brain.ask, args=(text,), daemon=True).start()


# -- HUD window + floating widget ------------------------------------------------------------------


def _find_browser() -> Path | None:
    """Edge on Windows, else the first Chromium-family browser on PATH."""
    return next(
        (
            p
            for p in (
                Path(os.environ.get("ProgramFiles(x86)", ""))
                / "Microsoft/Edge/Application/msedge.exe",
                Path(os.environ.get("ProgramFiles", ""))
                / "Microsoft/Edge/Application/msedge.exe",
            )
            if p.is_file()
        ),
        None,
    ) or next(  # Linux: any Chromium-family browser can open the HUD as an app window
        (Path(p) for n in LINUX_BROWSERS if not IS_WIN and (p := shutil.which(n))),
        None,
    )


EDGE = _find_browser()
_HUD_PROC: list[subprocess.Popen] = []  # Linux: the HUD's own browser instance


def _hud_window() -> int:
    """The open HUD app window (Edge, titled just "Aurora"), or 0."""
    if not IS_WIN:
        return 0
    from ctypes import wintypes

    user32, found = ctypes.windll.user32, []

    def check(hwnd, _):
        title, cls = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(64)
        user32.GetWindowTextW(hwnd, title, 64)
        user32.GetClassNameW(hwnd, cls, 64)
        if title.value == "Aurora" and cls.value == "Chrome_WidgetWin_1":
            found.append(hwnd)
        return True

    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)(check)
    user32.EnumWindows(proc, 0)
    return found[0] if found else 0


_HUD_LAUNCH_LOCK = threading.Lock()


def _minimizar_hud() -> bool:
    """Minimiza la ventana de Aurora. False si no hay ninguna abierta.

    Manu lo pidio el 29 de diciembre de 2026: "no tiene el boton de minimizar, no se deja
    minimizar". El orbe y la ventana se abren sin barra de titulo, asi que el boton de
    Windows no existe: se minimiza por el menu, y esto es lo que hace el menu.
    """
    if not IS_WIN:
        return False
    hwnd = _hud_window()
    if not hwnd:
        return False
    try:
        ctypes.windll.user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        return True
    except Exception:
        log.warning("no pude minimizar la ventana de Aurora", exc_info=True)
        return False


def _focus_hud() -> bool:
    """Bring an existing HUD window to the front, returning True if one was found."""
    hwnd = _hud_window()
    if not hwnd:
        return False
    user32 = ctypes.windll.user32
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    # Windows only lets a background app raise a window right after a key press.
    user32.keybd_event(0x12, 0, 0, 0)  # Alt down
    user32.keybd_event(0x12, 0, 2, 0)  # Alt up
    user32.SetForegroundWindow(hwnd)
    return True


def _acquire_hud_launch_guard() -> int | None:
    """Acquire an in-process lock and Windows named mutex so only one HUD launch runs at once."""
    if not _HUD_LAUNCH_LOCK.acquire(blocking=False):
        return None
    if sys.platform != "win32":
        return 0
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = k32.CreateMutexW(None, False, "Local\\UltronHudOpening")
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        if handle:
            k32.CloseHandle(handle)
        _HUD_LAUNCH_LOCK.release()
        return None
    return handle


def _release_hud_launch_guard(handle: int) -> None:
    try:
        if sys.platform == "win32" and handle:
            ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(handle)
    finally:
        _HUD_LAUNCH_LOCK.release()


def open_hud(url_directa: str | None = None) -> None:
    """Open the HUD in its own app window (no tabs, no address bar) once the web server
    is up, or bring the one already open to the front."""
    if _focus_hud():
        return
    # shortcut: Linux can't raise the open HUD (Wayland forbids it), so it just stays put.
    if _HUD_PROC and _HUD_PROC[0].poll() is None:
        return
    guard = _acquire_hud_launch_guard()
    if guard is None:
        return

    def go():
        try:
            # Wait for Ultron's own HUD. Another app (e.g. a different vite site) may hold
            # the default port, so check the page itself, not just that the port is open.
            url = url_directa or HUD
            if url_directa:
                pass
            elif HUD.startswith(API):
                # La sirve el mismo servidor: no hay que buscar ningun Vite.
                url = f"{HUD}?app=1"
            else:
                for _ in range(120):
                    env = os.environ.get("ULTRON_HUD_PORT", "")
                    ports = [int(env)] if env.isdigit() else range(5173, 5183)
                    port = next((p for p in ports if _is_hud(p)), None)
                    if port:
                        url = f"http://localhost:{port}/ultron?app=1"  # app=1: the page can float
                        break
                    time.sleep(1)
            if _focus_hud():
                return
            abierta = False
            if EDGE:  # fixed exe paths, arg lists, no shell (semgrep false positive)
                args = [str(EDGE), f"--app={url}", "--window-size=1280,820"]
                if not IS_WIN:  # own profile = own process, so we can tell it is open
                    args.append(f"--user-data-dir={HOME_DIR / 'hud-browser'}")
                try:
                    _HUD_PROC[:] = [
                        subprocess.Popen(args, creationflags=NOWIN)  # nosemgrep
                    ]
                    abierta = True
                except Exception:
                    log.warning("no pude abrir la ventana con Edge; pruebo con el navegador por defecto",
                                exc_info=True)
            if not abierta:
                # Sin Edge (o si Edge fallo): el navegador por defecto. Se abre como
                # ventana normal, con sus pestanas: se pierde el modo app, no la ventana.
                try:
                    abierta = webbrowser.open(url)
                except Exception:
                    abierta = False
                if not abierta:
                    log.error(
                        "no pude abrir la ventana de Aurora: no encuentro Edge ni un navegador "
                        "por defecto. La pagina esta en %s y el servidor sigue andando.", url
                    )
            # Keep the guard briefly until Edge creates its window so rapid clicks don't duplicate it.
            for _ in range(20):
                if _hud_window():
                    break
                time.sleep(0.25)
        finally:
            _release_hud_launch_guard(guard)

    try:
        threading.Thread(target=go, daemon=True, name="ultron-open-hud").start()
    except BaseException:
        _release_hud_launch_guard(guard)
        raise


_HUD_RECT: list[int] = []  # where the HUD window was before it floated


def float_hud(on: bool) -> None:
    """Vision mode while Ultron works on the PC: shrink the HUD window to a small camera
    that stays on top of every app (drag it by its title bar), then put it back."""
    if not IS_WIN:  # shortcut: Wayland can't pin or move another app's window
        return
    from ctypes import wintypes

    user32, hwnd = ctypes.windll.user32, _hud_window()
    if not hwnd or on == bool(_HUD_RECT):
        return
    flags = 0x0010 | 0x0040  # SWP_NOACTIVATE | SWP_SHOWWINDOW: never steal focus
    pos = (
        ctypes.WINFUNCTYPE(  # typed, so HWND_TOPMOST (-1) reaches Windows as a pointer
            wintypes.BOOL,
            wintypes.HWND,
            wintypes.HWND,
            *[ctypes.c_int] * 4,
            wintypes.UINT,
        )(("SetWindowPos", user32))
    )
    if on:
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        _HUD_RECT[:] = [r.left, r.top, r.right - r.left, r.bottom - r.top]
        user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE: un-maximize first
        work = wintypes.RECT()
        user32.SystemParametersInfoW(0x30, 0, ctypes.byref(work), 0)  # SPI_GETWORKAREA
        k = user32.GetDpiForSystem() / 96
        w, h = round(400 * k), round(290 * k)
        x, y = work.right - w - round(16 * k), work.bottom - h - round(16 * k)
        pos(hwnd, -1, x, y, w, h, flags)  # HWND_TOPMOST
    else:
        pos(hwnd, -2, *_HUD_RECT, flags)  # HWND_NOTOPMOST
        _HUD_RECT.clear()


def orb_frames(state: str, size: int):
    """The floating orb: loops rendered from the HUD's v3 neural orb (scripts/make_widget_orb.py)."""
    from PIL import Image, ImageOps, ImageSequence

    look = {
        "follow": "hearing",
        "starting": "idle",
        "paused": "idle",
        "failed": "error",
    }.get(state, state)
    carpeta = Path(__file__).with_name("widget_orb")
    # El arte aprobado del kodama (27 dic): un PNG por estado, dibujado en SVG y
    # renderizado. Los .webp viejos quedan como respaldo si falta el PNG.
    png = carpeta / f"kodama-{look}.png"
    if png.is_file():
        with Image.open(png) as im:
            f = im.convert("RGBA").resize((size, size), Image.LANCZOS)
        # Solo se pone gris al arrancar y cuando no hay micrófono. Si un paso falló, se
        # queda con color: apagarla hacía pensar que se había cerrado (29 dic 2026).
        if state == "starting":
            f = Image.merge(
                "RGBA",
                (*ImageOps.grayscale(f).convert("RGB").split(), f.getchannel("A")),
            )
        return [f]
    frames = []
    with Image.open(carpeta / f"{look}.webp") as im:
        for f in ImageSequence.Iterator(im):
            f = f.convert("RGBA").resize((size, size), Image.LANCZOS)
            if state == "starting":
                f = Image.merge(
                    "RGBA",
                    (*ImageOps.grayscale(f).convert("RGB").split(), f.getchannel("A")),
                )
            frames.append(f)
    return frames


def widget_label_font(size: int) -> tuple[str, int, str]:
    """Font for the "ULTRON" label under the orb, which is ``size`` pixels wide.

    ``size`` is already scaled to real pixels for the display DPI. Tk reads a
    positive font size as points and scales points by the DPI again, so the
    size is given in pixels instead (a negative size). At 96 DPI the 15 pt
    label is 20 px tall, and it keeps that share of the orb at any scale.
    """
    return ("Segoe UI", -max(13, round(size * 0.16 * 96 / 72)), "bold")


class Widget:
    """Small always-on-top orb: dim when idle, bright while you talk to Ultron. Click = open Ultron, drag = move."""

    KEY = "#010203"  # this colour is see-through on Windows (a dark square on Linux)
    ALPHA = {
        "idle": 0.9,
        "follow": 1.0,
        "hearing": 1.0,
        "thinking": 1.0,
        "speaking": 1.0,
        "paused": 0.75,
        "error": 0.9,
        "starting": 0.6,
        "failed": 1.0,
    }
    ACTIVE = ("hearing", "thinking", "speaking", "follow")
    # Dos tamanos, como pidio Manu: mini 172x170 y normal 254x252 (en pixeles a 96 DPI).
    TAMANOS = {"mini": (172, 170), "normal": (254, 252)}
    PALABRA = "Escuchando"
    SIZE = 172

    def __init__(self, app: UltronApp):
        import tkinter as tk

        self.app = app
        self.root = tk.Tk()
        self.root.withdraw()
        dpi = (
            ctypes.windll.user32.GetDpiForSystem()
            if IS_WIN
            else self.root.winfo_fpixels("1i")
        )
        self.tamano = str(app.s.get("widget_tamano") or "mini")
        if self.tamano not in self.TAMANOS:
            self.tamano = "mini"
        ancho, alto = self.TAMANOS[self.tamano]
        self.escala = dpi / 96
        self.ANCHO = round(ancho * self.escala)
        self.ALTO = round(alto * self.escala)
        self.SIZE = min(self.ANCHO, self.ALTO)  # el alto util del dibujo
        # El vidrio va en su propia ventana, translucida: asi el escritorio se ve
        # a traves y el kodama de arriba queda solido. Si esta version de Tk no
        # deja translucir la ventana, el widget queda sin vidrio (nunca una caja).
        self.VELO = 0.62
        self.vidrio = None
        try:
            v = tk.Toplevel(self.root)
            v.overrideredirect(True)
            v.attributes("-topmost", True)
            v.configure(bg=self.KEY)
            if IS_WIN:
                v.attributes("-transparentcolor", self.KEY)
            v.attributes("-alpha", self.VELO)
            self.vidrio = v
            self.lienzo_vidrio = tk.Canvas(
                v, width=self.ANCHO, height=self.ALTO, bg=self.KEY,
                highlightthickness=0, bd=0,
            )
            self.lienzo_vidrio.pack()
        except Exception:
            log.warning("sin vidrio: Tk no deja translucir la ventana", exc_info=True)
            if self.vidrio is not None:
                self.vidrio.destroy()
            self.vidrio = None

        self.win = tk.Toplevel(self.root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True, "-alpha", 0.4)
        if IS_WIN:  # Tk has no see-through colour on X11
            self.win.attributes("-transparentcolor", self.KEY)
        self.win.configure(bg=self.KEY)
        self.LABEL_H = max(0, self.ALTO - self.ANCHO) + round(self.SIZE * 0.06)
        self.canvas = tk.Canvas(
            self.win,
            width=self.ANCHO,
            height=self.ALTO,
            bg=self.KEY,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack()
        self.img = self.canvas.create_image(0, 0, anchor="nw")
        # La palabra y el vidrio van dibujados adentro de la imagen (ver _componer).
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        x, y = app.s.get("widget_pos") or (sw - self.SIZE - 24, sh - self.SIZE - 90)
        # keep it on screen, counting every monitor (the virtual desktop)
        if IS_WIN:
            m = ctypes.windll.user32.GetSystemMetrics
            vx, vy, vw, vh = m(76), m(77), m(78), m(79)
        else:  # the X screen already spans every monitor
            vx, vy, vw, vh = 0, 0, sw, sh
        x, y = (
            min(max(vx, x), vx + vw - self.ANCHO),
            min(max(vy, y), vy + vh - self.ALTO),
        )
        self._acomodar((x, y))
        self._pintar_vidrio()  # el circulo se dibuja al arrancar, no solo al redimensionar
        self.frames: dict[str, list] = {}
        self.tick, self.press, self.shown = 0, None, None
        # Rendering all looks takes a few seconds, so do it off the UI thread.
        self.pil: dict[str, list] = {}

        threading.Thread(target=self._render, daemon=True, name="ultron-orb").start()
        if IS_WIN:  # Pilot (and its pill) is Windows-only for now
            self._pill_init(tk, sw)
        self.menu = tk.Menu(self.win, tearoff=0)
        self.menu.add_command(label="Abrir Aurora", command=open_hud)
        self.menu.add_command(
            label="Minimizar la ventana de Aurora", command=app.minimizar_ventana
        )
        self.menu.add_command(
            label="Tamaño: " + ("chiquito" if self.tamano == "mini" else "normal"),
            command=self.cambiar_tamano,
        )
        self.menu.add_command(label="Esconder el widget", command=app.toggle_widget)
        for ev, fn in (
            ("<ButtonPress-1>", self._down),
            ("<B1-Motion>", self._drag),
            ("<ButtonRelease-1>", self._up),
            ("<Button-3>", lambda e: self.menu.tk_popup(e.x_root, e.y_root)),
        ):
            self.canvas.bind(ev, fn)
        self._frame()

    def _pill_init(self, tk, sw: int) -> None:  # noqa: ANN001
        """Pilot mode's pill (drawn by pilot_pill): top centre, see-through to clicks."""
        from ultron import pilot_pill

        self.pill_k = self.SIZE / 96
        w, h = round(pilot_pill.W * self.pill_k), round(pilot_pill.H * self.pill_k)
        self.pill = tk.Toplevel(self.root)
        self.pill.overrideredirect(True)
        self.pill.attributes("-topmost", True, "-transparentcolor", self.KEY)
        self.pill.configure(bg=self.KEY)
        self.pill_label = tk.Label(self.pill, bg=self.KEY, bd=0, highlightthickness=0)
        self.pill_label.pack()
        self.pill.geometry(f"{w}x{h}+{(sw - w) // 2}+{round(10 * self.pill_k)}")
        self.pill.withdraw()
        self.pill_shown = False
        self.pill_last: tuple = ()
        self.pill.update_idletasks()
        user32 = ctypes.windll.user32
        hwnd = user32.GetParent(self.pill.winfo_id())
        ex = user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE: layered, click-through
        user32.SetWindowLongW(hwnd, -20, ex | 0x80000 | 0x20)

    def _pill_frame(self) -> None:
        from PIL import ImageTk

        from ultron import pilot_pill

        status, info = self.app.pilot, self.app.pilot_info
        if bool(status) != self.pill_shown:
            (self.pill.deiconify if status else self.pill.withdraw)()
            self.pill_shown = bool(status)
        if not status:
            return
        working = pilot_pill.mood(status) == "busy" and status != "ready"
        secs = (
            time.time() - info["since"] if working and info["since"] else info["took"]
        )
        frame = (status, info["step"], round(secs, 1), self.tick if working else 0)
        if frame == self.pill_last:  # idle: nothing moves, nothing to draw
            return
        self.pill_last = frame
        self.pill.attributes("-topmost", True)
        img = pilot_pill.render(status, info["step"], secs, self.tick, self.pill_k)
        self.pill_img = ImageTk.PhotoImage(img)  # kept: Tk drops unreferenced images
        self.pill_label.configure(image=self.pill_img)

    def cambiar_tamano(self) -> None:
        """Pasa de chiquito a normal y viceversa. Manu lo pidio: chiquito o
        redimensionable. Se guarda para que arranque como lo dejo."""
        self.tamano = "normal" if self.tamano == "mini" else "mini"
        try:
            self.app.s["widget_tamano"] = self.tamano
            save_settings(self.app.s)
        except Exception:
            log.warning("no pude guardar el tamano del widget", exc_info=True)
        self._rehacer()

    def _fuente(self):
        """La palabra de abajo, encogida hasta que entre en el ancho del widget.

        Con la fuente de antes ("ULTRON", seis letras) entraba; "Escuchando"
        son diez y se salia del lienzo: medido, 220 px de texto en un lienzo
        de 172. Se achica hasta que entra, sin bajar de 13 px.
        """
        import tkinter.font as tkfont

        familia, tam, peso = widget_label_font(self.SIZE)
        try:
            f = tkfont.Font(root=self.root, family=familia, size=tam, weight=peso)
            while f.measure(self.PALABRA) > self.ANCHO * 0.94 and int(f.cget("size")) < -13:
                f.configure(size=int(f.cget("size")) + 1)
            return (familia, int(f.cget("size")), peso)
        except Exception:
            log.warning("no pude medir la etiqueta del widget", exc_info=True)
            return (familia, tam, peso)

    def _rehacer(self) -> None:
        """Vuelve a armar el widget con el tamano nuevo, sin perder el arrastre."""
        ancho, alto = self.TAMANOS[self.tamano]
        self.ANCHO = round(ancho * self.escala)
        self.ALTO = round(alto * self.escala)
        self.SIZE = min(self.ANCHO, self.ALTO)
        self.LABEL_H = max(0, self.ALTO - self.ANCHO) + round(self.SIZE * 0.06)
        self.canvas.config(width=self.ANCHO, height=self.ALTO)
        self.canvas.delete("all")
        self.img = self.canvas.create_image(0, 0, anchor="nw")
        self.frames = {}
        self.pil = {}
        self.shown = None
        self._acomodar()
        self._pintar_vidrio()
        for ev, fn in (
            ("<ButtonPress-1>", self._down),
            ("<B1-Motion>", self._drag),
            ("<ButtonRelease-1>", self._up),
            ("<Button-3>", lambda e: self.menu.tk_popup(e.x_root, e.y_root)),
        ):
            self.canvas.bind(ev, fn)
        self.menu.entryconfig(1, label="Tamaño: " + (
            "chiquito" if self.tamano == "mini" else "normal"))
        threading.Thread(target=self._render, daemon=True, name="ultron-orb").start()

    def _acomodar(self, xy=None) -> None:
        """Mueve (o solo redimensiona) el vidrio y el kodama juntos."""
        if xy is None:
            xy = (self.win.winfo_x(), self.win.winfo_y())
        self.win.geometry(f"{self.ANCHO}x{self.ALTO}+{xy[0]}+{xy[1]}")
        if self.vidrio is not None:
            self.vidrio.geometry(f"{self.ANCHO}x{self.ALTO}+{xy[0]}+{xy[1]}")
            self.win.lift(self.vidrio)  # el kodama va adelante, el vidrio detras

    def _pintar_vidrio(self) -> None:
        """El circulo esmerilado: relleno calido y borde suave, sin ninguna caja.

        La transparencia la pone la ventana (VELO); aca solo se dibuja el circulo.
        """
        if self.vidrio is None:
            return
        c = self.lienzo_vidrio
        c.delete("all")
        A, H = self.ANCHO, self.ALTO
        borde = max(2, round(A * 0.018))
        c.create_oval(1, 1, A - 2, H - 2, fill="#fbf4e6", outline="")
        c.create_oval(1 + borde // 2, 1 + borde // 2, A - 2 - borde // 2, H - 2 - borde // 2,
                      outline="#fffefb", width=borde)
        # un reflejo tenue arriba a la izquierda
        c.create_oval(round(A * 0.16), round(H * 0.10), round(A * 0.62), round(H * 0.38),
                      fill="#ffffff", outline="")

    def _fuente_pil(self):
        """La letra de la palabra, en pixeles, encogida hasta entrar en el circulo."""
        from PIL import Image, ImageDraw, ImageFont

        A = self.ANCHO
        px = max(13, round(A * 0.095))  # en el mini tiene que leerse
        ruta = None
        for nombre in ("segoeuib.ttf", "segoeui.ttf", "arialbd.ttf", "arial.ttf"):
            for carpeta in (
                Path(os.environ.get("WINDIR", "C:\Windows")) / "Fonts",
                Path("/usr/share/fonts/truetype/dejavu"),
            ):
                if (carpeta / nombre).is_file():
                    ruta = carpeta / nombre
                    break
            if ruta:
                break
        medir = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        while px > 9:
            f = ImageFont.truetype(str(ruta), px) if ruta else ImageFont.load_default()
            if medir.textlength(self.PALABRA, font=f) <= A * 0.74:
                return f
            px -= 1
        return ImageFont.truetype(str(ruta), px) if ruta else ImageFont.load_default()

    def _componer(self, kodama):
        """Un cuadro: el kodama adentro del vidrio y la palabra abajo.

        El fondo va vacio (alfa 0): Windows lo vuelve transparente con el color
        clave, asi que no hay ningun recuadro. El vidrio es la otra ventana.
        """
        from PIL import Image, ImageDraw

        A, H = self.ANCHO, self.ALTO
        lona = Image.new("RGBA", (A, H), (0, 0, 0, 0))
        alto = round(H * 0.60)
        arte = kodama.resize((alto, alto), Image.LANCZOS)
        lona.alpha_composite(arte, ((A - alto) // 2, round(H * 0.07)))
        d = ImageDraw.Draw(lona)
        f = self._fuente_pil()
        ty = round(H * 0.82)
        d.text((A // 2 + 1, ty + 1), self.PALABRA, font=f, fill=(255, 252, 245, 220), anchor="mm")
        d.text((A // 2, ty), self.PALABRA, font=f, fill=(74, 56, 40, 255), anchor="mm")
        return lona

    def _render(self) -> None:
        try:
            for st in ("idle", "starting", "paused", "hearing", "speaking",
                       "thinking", "follow", "error", "failed"):
                self.pil[st] = [self._componer(f) for f in orb_frames(st, self.SIZE)]
        except Exception:
            log.exception("No pude dibujar el orbe")

    def _down(self, e):
        self.press = [e.x_root, e.y_root, self.win.winfo_x(), self.win.winfo_y(), False]

    def _drag(self, e):
        x0, y0, wx, wy, moved = self.press
        dx, dy = e.x_root - x0, e.y_root - y0
        if moved or abs(dx) + abs(dy) > 4:
            self.press[4] = True
            self._acomodar((wx + dx, wy + dy))

    def _up(self, _e):
        if self.press and self.press[4]:
            self.app.s["widget_pos"] = [self.win.winfo_x(), self.win.winfo_y()]
            save_settings(self.app.s)
        else:
            open_hud()
        self.press = None

    def _frame(self):
        if self.app.done:
            self.root.destroy()
            return
        if IS_WIN:
            self._pill_frame()
        state = self.app.state or "starting"
        visible = self.app.s.get("widget", True)
        if visible != self.shown:
            for w in (self.win, self.vidrio):
                if w is not None:
                    (w.deiconify if visible else w.withdraw)()
            self.shown = visible
        if visible:
            self.win.attributes("-topmost", True, "-alpha", self.ALPHA[state])
            if self.vidrio is not None and self.tick % 60 == 0:
                try:
                    self.win.lift(self.vidrio)  # el vidrio nunca tapa al kodama
                except Exception:
                    pass
            from PIL import ImageTk

            for st in (
                state,
                "idle",
            ):  # the idle look stands in until this state's frames are drawn
                if st not in self.frames and st in self.pil:
                    self.frames[st] = [ImageTk.PhotoImage(f) for f in self.pil[st]]
            frames = self.frames.get(state) or self.frames.get("idle")
            if frames:
                self.tick += 1
                i = (
                    self.tick if state in self.ACTIVE else self.tick // 2
                )  # calm states turn slowly
                self.canvas.itemconfigure(self.img, image=frames[i % len(frames)])
        self.root.after(70, self._frame)

    def run(self):
        self.root.mainloop()


# -- tray app -----------------------------------------------------------------------------------


class UltronApp:
    COLORS = {
        "idle": (255, 40, 30),
        "follow": (255, 90, 40),
        "hearing": (255, 70, 50),
        "thinking": (255, 150, 30),
        "speaking": (255, 30, 20),
        "paused": (110, 110, 110),
        "error": (180, 0, 200),
        "starting": (110, 110, 110),
        "failed": (180, 0, 200),
    }
    # One line per brain mode from /v1/ultron/brain, for the tray tooltip and menu. What
    # "local" proves is who answers, not that nothing at all leaves: a vision question
    # still posts its frame to a cloud key when one is set, so the words claim only this.
    MODES = {
        "local": "local (this PC answers)",
        "hybrid": "hybrid (cloud, then local)",
        "cloud": "cloud",
        "none": "sin cerebro (ver desktop.log)",
    }
    TIPS = {
        "idle": 'Aurora: di "Aurora" cuando quieras',
        "follow": "Aurora: te está escuchando",
        "hearing": "Aurora: te escucha",
        "thinking": "Aurora: pensando",
        "speaking": "Aurora: hablando",
        "paused": "Aurora: micrófono apagado (se prende desde el icono de la bandeja)",
        "error": "Aurora: problema con el micrófono (el detalle está en desktop.log)",
        "starting": "Aurora: arrancando",
        "failed": "Aurora: no pudo arrancar (el detalle está en desktop.log)",
    }

    def __init__(self):
        self.started = time.time()
        self.s = load_settings()
        # El audio se pregunta antes de tocarlo: si no hay tarjeta de sonido, Aurora
        # arranca igual, sin voz o sin oido, y lo deja escrito.
        self.hay_micro, self.hay_salida, self.motivo_audio = audio_disponible()
        log.info("audio: micrófono=%s salida=%s (%s)",
                 self.hay_micro, self.hay_salida, self.motivo_audio or "ok")
        if self.motivo_audio:
            log.warning("Aurora arranca incompleta: %s. El escritorio y las acciones andan igual.",
                        self.motivo_audio)
            self.TIPS = dict(self.TIPS)
            self.TIPS["error"] = f"Aurora: {self.motivo_audio} (ver desktop.log)"
        self.mouth = Mouth(self.s)
        self._aviso_listo()
        self.brain = Brain(self.mouth)
        self.ears = Ears(self)
        # Tope duro de memoria: 6144 MB (el presupuesto de Manu). Si se pasa,
        # avisa, suelta el modelo del oido y, si sigue, apaga el oido.
        self.tope = aurora_tope.arrancar(decir=self.mouth.say, aliviar=self.ears.soltar_modelo)
        self.hud_listening = False
        self.pilot = ""  # Pilot mode's status while it is on ("" = off)
        self.pilot_info = {"step": 0, "since": 0.0, "took": 0.0}
        self.conversing = False
        self.state = ""
        self.mode = ""  # "local" / "hybrid" / "cloud" / "none", from the server
        self.mode_checked = 0.0
        self.icon = None
        self.done = False

    def _aviso_listo(self) -> None:
        """La primera vez dice algo por el altavoz. Si no se oye, Manu se entera
        enseguida y nos lo dice, en vez de descubrirlo cuando le hable."""
        marca = HOME_DIR / "aviso-listo.txt"
        if marca.exists():
            return
        try:
            marca.write_text(time.strftime("%Y-%m-%d %H:%M"), encoding="utf-8")
        except OSError:
            pass
        if not getattr(self, "hay_salida", True):
            log.info("no digo 'Aurora esta lista': no hay salida de sonido")
            return
        self.mouth.say("Aurora está lista.")

    def _image(self, rgb):
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((4, 4, 60, 60), outline=rgb + (255,), width=6)
        d.ellipse((22, 22, 42, 42), fill=rgb + (255,))
        return img

    def set_state(self, state: str) -> None:
        if state == self.state or self.icon is None:
            return
        self.state = state
        report_state(state)
        self.icon.icon = self._image(self.COLORS[state])
        self._retitle()

    def _retitle(self) -> None:
        """The tooltip says both what it is doing and where the answers come from: the
        second half is what tells a user with a dead key that the PC is answering."""
        if self.icon is None:
            return
        tip = self.TIPS.get(self.state or "starting", "Aurora")
        word = self.MODES.get(self.mode)
        self.icon.title = f"{tip} · {word}" if word else tip

    def _read_mode(self) -> None:
        try:
            d = httpx.get(f"{API}/v1/ultron/brain", timeout=5).json()
        except Exception:
            return
        mode = d.get("mode") if isinstance(d, dict) else None
        if mode in self.MODES and mode != self.mode:
            self.mode = mode
            self._retitle()

    def _events(self) -> None:
        """Speak reminders / morning brief and pause while the HUD listens."""
        vision = False
        # one client: httpx.get sets up TLS each time, which cost 12% of a core while idle
        client = httpx.Client()
        while True:
            try:
                d = client.get(
                    f"{API}/v1/ultron/events", params={"client": "desktop"}, timeout=5
                ).json()
                self.hud_listening = bool(d.get("hud_listening"))
                vision = bool(d.get("vision_on"))
                float_hud(vision and bool(d.get("vision_mini")))
                self.pilot = (
                    (d.get("pilot_status") or "ready") if d.get("pilot_on") else ""
                )
                self.pilot_info = {
                    k: d.get(f"pilot_{k}") or 0 for k in ("step", "since", "took")
                }
                if d.get("restart_at", 0) > self.started:  # "Ultron, restart yourself"
                    self._restart()
                if self.mode_checked < time.time() - 30:
                    self.mode_checked = time.time()
                    self._read_mode()
                for ev in d.get("events", []):
                    if (
                        time.time() - ev.get("ts", 0) < 600
                    ):  # don't read out stale reminders
                        self.mouth.say(_persona(ev["text"]))
                        if self.icon is not None:
                            self.icon.notify(ev["text"][:250], "Ultron")
            except Exception:
                pass
            # the float and Pilot's pill follow quickly
            time.sleep(1 if vision or self.pilot else 2)

    def _restart(self) -> None:
        """Finish speaking, stop the services this app started, and exit: the watchdog
        starts a fresh copy, which starts the server again on the current code.
        ponytail: a server this app didn't start keeps running its old code."""
        end = time.time() + 15
        while self.mouth.speaking and time.time() < end:
            time.sleep(0.2)
        log.info("Reiniciando a pedido")
        stop_services()
        stop_server()
        os._exit(3)  # nonzero: the watchdog restarts us

    def _set_pilot(self, on: bool) -> None:
        try:
            r = httpx.post(f"{API}/v1/ultron/pilot", params={"on": on}, timeout=5)
            self.pilot = ("ready" if r.json().get("on") else "") if r.is_success else ""
            self.mouth.say(r.json().get("say", ""))
        except Exception:
            log.warning("No pude cambiar el modo Piloto", exc_info=True)

    def _toggle(self, key: str):
        def fn(_icon, _item):
            self.s[key] = not self.s[key]
            save_settings(self.s)
            if key == "listening" and not self.s[key]:
                self.mouth.stop()

        return fn

    def _set_mic(self, name: str):
        def fn(_icon, _item):
            self.s["mic"] = name
            save_settings(self.s)
            self.ears.restart.set()

        return fn

    def menu(self):
        import pystray
        from pystray import MenuItem as Item

        mics = [
            Item(
                n,
                self._set_mic(n),
                checked=lambda _i, n=n: self.s["mic"] == n,
                radio=True,
            )
            for n in list_mics()
        ]
        return pystray.Menu(
            Item("Abrir Aurora", lambda *_: open_hud(), default=True),
            Item("Minimizar la ventana", lambda *_: self.minimizar_ventana()),
            Item(
                "Mostrar la piedra (orbe)",
                lambda *_: self.toggle_widget(),
                checked=lambda _i: self.s.get("widget", True),
            ),
            Item(
                'Escuchando ("Aurora")',
                self._toggle("listening"),
                checked=lambda _i: self.s["listening"],
            ),
            Item(
                "Voz privada (sin internet, robótica)",
                self._toggle("private_voice"),
                checked=lambda _i: self.s["private_voice"],
            ),
            Item(
                lambda _i: f"Cerebro: {self.MODES.get(self.mode, 'mirando…')}",
                lambda *_: None,
                enabled=False,
            ),
            Item("Micrófono", pystray.Menu(*mics)),
            Item(
                "Abrir con Windows" if IS_WIN else "Abrir al entrar",
                lambda *_: set_autostart(not autostart_on()),
                checked=lambda _i: autostart_on(),
            ),
            Item(
                "Arrancar Ollama con Aurora",
                lambda *_: self._toggle_ollama(),
                checked=lambda _i: bool(self.s.get("ollama_autostart", False)),
            ),
            Item(
                "Modo piloto (yo manejo la compu)",
                lambda *_: self._set_pilot(not self.pilot),
                checked=lambda _i: bool(self.pilot),
            ),
            pystray.Menu.SEPARATOR,
            Item(
                "Apoyar el proyecto",
                lambda *_: webbrowser.open(
                    "https://github.com/codeWithNitish01/OpenUltron#support-ultron"
                ),
            ),
            Item("Salir de Aurora", self.quit),
        )

    def _toggle_ollama(self) -> None:
        """Keep the local model's server running while Ultron runs.

        Switching it on starts Ollama at once: a switch that says yes and then does
        nothing until the next restart is a worse answer than no switch at all."""
        self.s["ollama_autostart"] = not self.s.get("ollama_autostart", False)
        save_settings(self.s)
        if not self.s["ollama_autostart"]:
            return
        url = first_run.ollama_url()
        if _ollama_answers(url):
            self.notify(f"Ollama ya está corriendo en {url}.")
            return
        with open(HOME_DIR / "desktop-services.log", "ab") as out:
            problem = ensure_ollama(url, True, out)
        self.notify(problem or f"Arrancando Ollama en {url}.")

    def minimizar_ventana(self) -> None:
        """Minimiza la ventana de Aurora, o avisa que no hay ninguna abierta."""
        if _minimizar_hud():
            self.notify("Minimicé la ventana de Aurora.")
            return
        self.notify(
            "No veo la ventana de Aurora abierta. Si la cerraste, ábrela desde el icono "
            "de la bandeja."
        )

    def toggle_widget(self) -> None:
        self.s["widget"] = not self.s.get("widget", True)
        save_settings(self.s)

    def quit(self, icon, _item) -> None:
        self.mouth.stop()
        stop_services()
        self.done = True
        icon.stop()

    def notify(self, text: str) -> None:
        """A Windows notification from the tray icon (best effort)."""
        try:
            self.icon.notify(text, "Aurora")
        except Exception:
            log.debug("No pude mostrar el aviso", exc_info=True)

    def _abrir_ventana(self) -> None:
        """Abre la ventana buena: la de Aurora, o la de la clave si no hay modelo.

        Sin clave de nube y sin Ollama no hay modelo. Antes el servidor se moria y la
        ventana quedaba en blanco; ahora el servidor sigue y lo primero que se ve es
        la pagina que pide la clave.
        """
        url = HUD
        try:
            d = httpx.get(f"{API}/v1/ultron/brain", timeout=5).json()
            if isinstance(d, dict) and d.get("mode") == "none":
                url = f"{API}/setup"
                log.warning(
                    "no hay modelo configurado: abro la pagina para poner la clave (%s)", url
                )
        except Exception:
            # Si no pude preguntarle al cerebro, miro si hay clave: sin clave la ventana
            # buena es la de la pagina, no una interfaz muda.
            try:
                from ultron.server.setup_page import hay_clave

                if not hay_clave():
                    url = f"{API}/setup"
                    log.warning(
                        "no pude preguntar el modo del cerebro y no hay clave guardada: "
                        "abro la pagina de la clave (%s)", url
                    )
                else:
                    log.warning(
                        "no pude preguntar el modo del cerebro, pero hay clave guardada: "
                        "abro la ventana normal", exc_info=True
                    )
            except Exception:
                log.warning("no pude decidir que ventana abrir; abro la normal", exc_info=True)
        try:
            open_hud(url)
        except Exception:
            log.warning("no pude abrir la ventana al arrancar", exc_info=True)

    def _boot(self) -> None:
        self.set_state("starting")
        try:
            problems = ensure_services()
        except Exception:
            log.exception("Aurora no pudo arrancar sus servicios")
            problems = ["Aurora no pudo arrancar sus servicios"]
        if not _port_open(int(API.rsplit(":", 1)[1])):
            # No brain to talk to: listening would only fail. Stay in the tray so the
            # user sees the problem and can Quit; the details are in desktop.log.
            log.error("Aurora no está corriendo: %s", "; ".join(problems) or "sin servidor")
            self.set_state("failed")
            self.notify(
                (problems[0] if problems else "El servidor de Aurora no está corriendo")
                + ". El detalle está en desktop.log."
            )
            return
        if problems:
            self.notify(". ".join(problems) + ".")
        # Online as soon as the brain answers; the voice models keep loading in the background.
        self.set_state("idle")
        threading.Thread(target=self._events, daemon=True, name="ultron-events").start()
        threading.Thread(target=self.ears.run, daemon=True, name="ultron-ears").start()
        self.mouth.say("Aurora en línea.")
        # Recien ahora hay servidor: la ventana que se abre es la de verdad.
        self._abrir_ventana()

    def run(self) -> None:
        import pystray

        # Linux: open Tk before the tray starts. Tk holds the GIL while it connects to X,
        # and pystray grabs the whole X server for a moment: together they deadlock.
        widget = None
        if not IS_WIN:
            try:
                widget = Widget(self)
            except Exception:
                log.exception("no pude abrir el widget flotante")
                widget = None

        # Ni la bandeja ni la ventana pueden tirar la app: si alguna falla, Aurora sigue
        # viva (servidor, acciones, voz) y lo deja escrito. En una sesion sin escritorio
        # esto es lo que separa "no hay donde dibujar" de "Aurora esta rota".
        self.icon = None
        try:
            self.icon = pystray.Icon(
                "ultron",
                self._image(self.COLORS["starting"]),
                "Ultron: starting up",
                self.menu(),
            )
        except Exception:
            log.exception("no pude crear el icono de la bandeja; sigo sin bandeja")

        threading.Thread(target=self._boot, daemon=True, name="ultron-boot").start()

        if self.icon is not None:
            try:
                self.icon.run_detached()  # tray in the background; the widget needs the main thread
            except Exception:
                log.exception("no pude mostrar el icono de la bandeja; sigo sin bandeja")
                self.icon = None

        try:
            (widget or Widget(self)).run()
        except Exception:
            log.exception("no pude abrir la ventana de Aurora; sigo viva sin ventana")
            while not self.done:
                time.sleep(1)
        if self.done:
            # Daemon threads still hold native PortAudio/ctranslate2/COM state; Py_FinalizeEx
            # crashes with 0xc0000374 on Windows, causing watchdog() to restart after Quit.
            logging.shutdown()
            os._exit(0)


def watchdog() -> None:
    """Run the app in a child process and start it again if it crashes.

    The audio and tray libraries are native code; a crash there (Windows heap corruption)
    can't be caught in Python. Quit from the tray exits with 0 and ends this too.
    """
    args = [a for a in sys.argv[1:] if a != "--child"]
    crashes: list[float] = []
    while True:
        rc = subprocess.call(
            [sys.executable, "-m", "ultron.ultron_desktop", "--child", *args]
        )
        if rc == 0:
            return
        now = time.time()
        crashes = [t for t in crashes if now - t < 300] + [now]
        log.error("El escritorio de Aurora salió con código %#x; reinicio", rc & 0xFFFFFFFF)
        if len(crashes) > 5:  # crashing over and over: stop instead of looping forever
            log.error("El escritorio de Aurora se sigue cayendo; me rindo")
            return
        time.sleep(3)


_LOCK: list = []  # Linux: the open lock file, held while the app runs


def already_running() -> bool:
    """True when another copy of the desktop app holds the lock."""
    if IS_WIN:
        ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\UltronDesktop")
        return ctypes.windll.kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS
    import fcntl

    f = open(HOME_DIR / "desktop.lock", "w")  # noqa: SIM115 -- held until exit
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return True
    _LOCK.append(f)
    return False


def main() -> None:
    HOME_DIR.mkdir(exist_ok=True)
    logging.basicConfig(
        filename=HOME_DIR / "desktop.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # no line per 4-second poll
    if "--child" not in sys.argv:
        watchdog()
        return
    # One copy only (a second one would answer every question twice).
    if already_running():
        if "--open" in sys.argv:  # already running: the shortcut just opens the window
            open_hud()
            time.sleep(3)
        return
    try:  # draw the orb at real pixels (sharp) instead of letting Windows stretch it
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    load_env()
    # La ventana NO se abre aca: se abre en _boot, cuando los servicios ya estan
    # arriba. Abrirla antes apuntaba al puerto viejo de Vite (5173) y mostraba
    # "no se puede acceder a este sitio" mientras la interfaz estaba en otro puerto.
    try:
        UltronApp().run()
    except Exception:
        log.exception("El escritorio de Aurora se cayó")
        raise


if __name__ == "__main__":
    if "--check" in sys.argv:  # quick self-check, no mic or tray
        assert (
            _WAKE_PREFIX.sub("", "Oye Aurora, qué hora es").strip() == "qué hora es"
        )
        assert (
            _WAKE_PREFIX.match(" Oye Aurora")
            and _WAKE_PREFIX.match("Aurora.")
            and not _WAKE_PREFIX.match("La aurora boreal")
        )
        # como la escribe el transcriptor cuando Manu dice "Aurora"
        for dicho in (
            "Aurora, abre YouTube",
            "¡Olaudora! abre el chrome",
            "¿Baudora? qué hora es",
            "no te haudora abre chrome",
            "olau dora abre chrome",
            "baudauda abre chrome",
        ):
            assert _WAKE_ANY.search(dicho), dicho
        # y lo que NO la despierta: en medio de una frase, el nombre no es un llamado
        for dicho in ("Ultron abre YouTube", "Ultron, abre el chrome",
                      "Laura abre chrome", "ahora abre chrome",
                      "la hora", "por ahora no", "hola qué hora es",
                      "me gusta la aurora", "hoy la aurora estuvo linda",
                      "la aurora boreal es hermosa", "mira la aurora boreal",
                      "Aurora boreal", "se llama aurora boreal"):
            assert not wakes(dicho), dicho
        # y lo que SI: al principio, o despues de una palabra de llamado
        for dicho in ("Aurora, abre YouTube", "Oye Aurora, qué hora es",
                      "¡Aurora! ¿qué hora es?", "aurora",
                      "no te haudora abre chrome", "¿Baudora? qué hora es",
                      "¡Olaudora! abre el chrome", "baudauda abre chrome",
                      "olau dora abre chrome", "auroras abre chrome"):
            assert wakes(dicho), dicho
        assert _HALLUCINATION.match("Thank you.") and not _HALLUCINATION.match(
            "thank you for the help"
        )
        assert _STOP.match("stop") and not _STOP.match("stop the music")
        # silencio en espanol: calla la voz y sigue escuchando (pedido de Manu)
        for dicho in ("silencio", "cállate", "callate", "no hables", "basta", "detente",
                      "ya basta", "deja de hablar", "Silencio."):
            assert _STOP.match(dicho), dicho
        assert not _STOP.match("silencio en la casa")
        print("mic:", pick_mic(""), list_mics())
        print("desktop checks ok")
    else:
        main()
