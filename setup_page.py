"""La página que pide la clave del modelo cuando falta.

Aurora abre igual sin clave: en vez de morirse, el escritorio abre esta página, que
pide la clave y la guarda en cloud-keys.env. Es HTML plano servido por el mismo
servidor, así que no depende del frontend compilado ni de Node.
"""

from __future__ import annotations

import html
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

from fastapi import APIRouter, Body, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse

router = APIRouter()

# Las claves que el servidor mira para armar el motor de nube.
_CLAVES = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENROUTER_API_KEY",
)

_ESTILO = """
  body { margin:0; font-family: 'Segoe UI', system-ui, sans-serif; background:#2f2c4e; color:#fdf3e0; }
  .caja { max-width: 620px; margin: 0 auto; padding: 48px 28px 60px; }
  h1 { font-size: 30px; margin: 0 0 8px; }
  p  { font-size: 16px; line-height: 1.55; color:#f3e6cf; }
  label { display:block; margin: 26px 0 8px; font-size: 14px; color:#ffd9a8; }
  input[type=password] { width:100%; box-sizing:border-box; padding:12px 14px; font-size:16px;
                         border-radius:10px; border:1px solid #6d4a6b; background:#241f3a; color:#fdf3e0; }
  button { margin-top: 18px; padding:12px 22px; font-size:16px; border:0; border-radius:10px;
           background:#ffd08a; color:#3a2a1a; font-weight:600; cursor:pointer; }
  .nota { margin-top: 26px; font-size: 13px; color:#cdbfae; }
  .ok { background:#2e4b32; border-radius:10px; padding:14px 16px; margin-top:22px; }
  .mal { background:#5a2c2c; border-radius:10px; padding:14px 16px; margin-top:22px; }
"""


def _archivo() -> Path:
    from ultron.core.paths import get_config_dir

    return get_config_dir() / "cloud-keys.env"


def hay_clave() -> bool:
    """True si ya hay alguna clave de nube: en el ambiente o guardada cifrada."""
    if any(os.environ.get(k) for k in _CLAVES):
        return True
    try:
        from ultron import aurora_clave

        return aurora_clave.hay()
    except Exception:  # noqa: BLE001 - si el cifrado no esta, se sigue como antes
        return False


def probar_clave(clave: str) -> tuple[bool, str, str]:
    """Prueba la clave con una llamada barata: listar los modelos de Gemini.

    No gasta cuota de chat y no guarda nada. Devuelve (sirve, motivo en castellano).
    """
    try:
        import httpx
    except Exception as exc:  # noqa: BLE001
        return False, f"No pude probar la clave porque falta httpx ({exc}).", ""
    try:
        r = httpx.get(
            "https://generativelanguage.googleapis.com/v1beta/models",
            params={"key": clave},
            timeout=20.0,
        )
    except Exception as exc:  # noqa: BLE001 - sin internet, DNS, proxy: todo es "no pude"
        return False, (
            "No pude conectarme para probar la clave "
            f"({type(exc).__name__}). Revisa que haya internet y prueba otra vez."
        ), ""
    if r.status_code == 200:
        return True, "", ""
    if r.status_code == 429:
        # La clave sirve, pero esta saturada: se acepta y se avisa.
        return True, "", (
            "La clave sirve, pero Google la tiene saturada ahora mismo: puede que las "
            "primeras respuestas tarden o te diga que se acabó la cuota. Se renueva solo."
        )
    if r.status_code in (400, 403):
        detalle = ""
        try:
            detalle = ((r.json() or {}).get("error") or {}).get("message", "")
        except Exception:  # noqa: BLE001
            detalle = ""
        # El texto de Google va detras, en un detalle: en la cara, castellano.
        crudo = (detalle or "").strip()
        return (
            False,
            "Google rechazó esa clave: dice que no es válida. Cópiala de nuevo desde Google "
            "AI Studio, revisa que no se haya cortado al pegar, y prueba otra vez.",
            crudo,
        )
    if r.status_code >= 500:
        return False, (
            f"Google está teniendo problemas ahora mismo (contestó {r.status_code}). La clave "
            "puede estar bien: espera unos minutos y prueba otra vez."
        ), ""
    return False, f"La prueba de la clave contestó {r.status_code}. Prueba otra vez en un rato.", ""


def _pagina(mensaje: str = "", ok: bool = False, detalle: str = "") -> str:
    aviso = ""
    if mensaje:
        clase = "ok" if ok else "mal"
        aviso = f'<div class="{clase}">{html.escape(mensaje)}</div>'
    if detalle:
        aviso += (
            '<details style="margin-top:10px;color:#cdbfae;font-size:13px">'
            "<summary>Lo que contestó Google</summary><code>"
            + html.escape(detalle)
            + "</code></details>"
        )
    return f"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Aurora: falta la clave</title>
  <style>{_ESTILO}</style>
</head>
<body>
  <div class="caja">
    <h1>Falta la clave del modelo</h1>
    <p>Aurora ya está instalada y abrió, pero todavía no tiene con qué pensar.
       Pega tu clave de Gemini y queda guardada. Es lo único que falta para que hable.</p>
    {aviso}
    <form method="post" action="/setup/key">
      <label for="clave">Clave de Gemini</label>
      <input id="clave" name="clave" type="password" autocomplete="off" spellcheck="false"
             placeholder="Pégala acá">
      <button type="submit">Guardar la clave</button>
    </form>
    <div class="nota">
      Queda guardada cifrada con la protección de Windows, en tu propia máquina: no se puede
      leer abriendo un archivo, y no sirve en otra compu. Después de guardarla, cierra esta
      ventana y abre Aurora otra vez.
    </div>
  </div>
</body>
</html>"""


@router.get("/setup", response_class=HTMLResponse)
def ver_setup() -> HTMLResponse:
    if hay_clave():
        return HTMLResponse(_pagina("Ya hay una clave guardada. Si quieres cambiarla, pega la nueva."))
    return HTMLResponse(_pagina())


def _es_de_la_propia_pagina(request: Request) -> bool:
    """True si el pedido sale de esta misma pagina.

    Sin esto, cualquier sitio que Manu abra puede mandar un POST acá y cambiarle la
    clave. No le roban nada, pero lo dejan sin voz hasta que la vuelva a poner.
    """
    from urllib.parse import urlparse

    puerto = request.url.port or (443 if request.url.scheme == "https" else 80)
    hosts_ok = {request.url.hostname or "127.0.0.1", "localhost", "127.0.0.1"}

    def mismo_sitio(valor: str) -> bool:
        """Compara esquema, host y puerto EXACTOS.

        Nada de startswith sobre el texto: "http://127.0.0.1:8765.evil.example/x"
        empieza igual que el nuestro y pasaba el filtro (lo encontro el revisor).
        """
        try:
            u = urlparse(valor)
        except Exception:  # noqa: BLE001
            return False
        if u.scheme not in ("http", "https"):
            return False
        if (u.hostname or "") not in hosts_ok:
            return False
        try:
            p = u.port
        except ValueError:  # puerto basura en la URL
            return False
        return (p or (443 if u.scheme == "https" else 80)) == puerto

    origen = (request.headers.get("origin") or "").strip()
    if origen:
        return mismo_sitio(origen)
    # Algunos navegadores no mandan Origin en un POST de formulario: se mira el Referer.
    referer = (request.headers.get("referer") or "").strip()
    if not referer:
        return False
    return mismo_sitio(referer)


@router.post("/setup/key.json")
def guardar_clave_json(request: Request, datos: dict = Body(default_factory=dict)) -> JSONResponse:
    """Guarda la clave que manda la ventana de Aurora, y contesta en JSON.

    Existe porque el asistente de la app llamaba a una funcion que solo esta en la
    version Tauri (save_cloud_key) y en la ventana normal tiraba "Las claves de API
    en la nube solo se pueden guardar en la app de escritorio": Manu pegaba la clave
    y no se guardaba nada. Aca usa el mismo control de origen y el mismo cifrado que
    la pagina /setup.
    """
    if not _es_de_la_propia_pagina(request):
        return JSONResponse(
            {
                "ok": False,
                "detail": (
                    "Ese pedido no vino de la ventana de Aurora, asi que no lo acepte. "
                    "Abre la pagina de la clave desde Aurora y prueba ahi."
                ),
            },
            status_code=403,
        )
    clave = str((datos or {}).get("clave") or "").strip()
    if not clave:
        return JSONResponse(
            {"ok": False, "detail": "No pegaste nada. Copia la clave y prueba otra vez."},
            status_code=400,
        )
    sirve, motivo, extra = probar_clave(clave)
    if not sirve:
        logger.warning("La clave que mandaron no sirvio: %s", motivo)
        return JSONResponse({"ok": False, "detail": motivo}, status_code=400)
    try:
        from ultron import aurora_clave

        guardada = aurora_clave.guardar(clave)
    except Exception:  # noqa: BLE001
        guardada = False
    if not guardada:
        return JSONResponse(
            {
                "ok": False,
                "detail": (
                    "La clave sirve, pero no pude guardarla cifrada en esta computadora, "
                    "asi que no la guarde. Probá otra vez; si sigue igual, avisame."
                ),
            },
            status_code=500,
        )
    os.environ["GEMINI_API_KEY"] = clave
    os.environ["ULTRON_PROVIDER"] = "gemini"
    try:
        archivo = _archivo()
        lineas = []
        if archivo.exists():
            lineas = [
                ln
                for ln in archivo.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.startswith(("GEMINI_API_KEY=", "GOOGLE_API_KEY=", "ULTRON_PROVIDER="))
            ]
        archivo.parent.mkdir(parents=True, exist_ok=True)
        archivo.write_text("\n".join(["ULTRON_PROVIDER=gemini", *lineas]) + "\n", encoding="utf-8")
    except OSError:
        logger.warning("No pude escribir cloud-keys.env, pero la clave quedo cifrada", exc_info=True)
    logger.info("Clave de Gemini guardada cifrada desde la ventana")
    return JSONResponse({"ok": True, "detail": "Listo, la clave quedo guardada cifrada."})


@router.post("/setup/key", response_class=HTMLResponse)
def guardar_clave(request: Request, clave: str = Form("")) -> HTMLResponse:
    if not _es_de_la_propia_pagina(request):
        return HTMLResponse(
            _pagina(
                "Ese pedido no vino de la ventana de Aurora, así que no lo acepté. "
                "Abre la página de la clave desde Aurora y prueba ahí."
            ),
            status_code=403,
        )
    clave = (clave or "").strip()
    if not clave:
        return HTMLResponse(_pagina("No pegaste nada. Copia la clave y prueba otra vez."))
    # Se prueba ANTES de guardar: una clave que no sirve no se guarda, y la página
    # dice por qué en vez de mentir con un "listo".
    sirve, motivo, extra = probar_clave(clave)
    if not sirve:
        # extra es, aca, el texto crudo de Google: va detras, no en la cara.
        return HTMLResponse(_pagina("No la guardé. " + motivo, detalle=extra))
    archivo = _archivo()
    lineas: list[str] = []
    if archivo.exists():
        try:
            lineas = [
                ln
                for ln in archivo.read_text(encoding="utf-8").splitlines()
                if ln.strip()
                and not ln.startswith(("ULTRON_PROVIDER=", "GEMINI_API_KEY=", "GOOGLE_API_KEY="))
            ]
        except OSError:
            lineas = []
    # La clave NO se escribe en texto plano: se cifra con la proteccion de Windows (DPAPI),
    # que la ata a esta cuenta y a esta compu. En cloud-keys.env solo queda cual es el
    # proveedor, nunca la clave (29 dic 2026).
    cifrada = False
    try:
        from ultron import aurora_clave

        cifrada = aurora_clave.guardar(clave)
    except Exception:  # noqa: BLE001
        cifrada = False
    lineas = ["ULTRON_PROVIDER=gemini", *[l for l in lineas if not l.startswith(("GEMINI_API_KEY=", "GOOGLE_API_KEY="))]]
    if not cifrada:
        # Sin cifrado disponible no se guarda nada en texto plano: se avisa y se sigue.
        os.environ["GEMINI_API_KEY"] = clave
        os.environ["ULTRON_PROVIDER"] = "gemini"
        return HTMLResponse(
            _pagina(
                "Probé la clave y sirve, pero no pude guardarla cifrada en esta computadora, "
                "así que no la guardé. Aurora la va a usar ahora; si cierras y abres Aurora, "
                "te la voy a pedir otra vez."
            )
        )
    try:
        archivo.parent.mkdir(parents=True, exist_ok=True)
        archivo.write_text("\n".join(lineas) + "\n", encoding="utf-8")  # sin BOM
    except OSError as exc:
        return HTMLResponse(_pagina(f"No pude guardar la clave: {exc}"))
    os.environ["GEMINI_API_KEY"] = clave
    os.environ["ULTRON_PROVIDER"] = "gemini"
    mensaje = (
        "Listo, quedó guardada cifrada con la protección de Windows: nadie la puede leer "
        "abriendo un archivo, y no sirve en otra compu. Cierra esta ventana y abre Aurora "
        "otra vez desde el acceso directo del escritorio."
    )
    if extra:
        mensaje += " " + extra
    return HTMLResponse(_pagina(mensaje, ok=True))
