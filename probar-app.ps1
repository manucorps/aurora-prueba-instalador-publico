# Prueba la APP de Aurora en un Windows de verdad: que arranque, que quede viva, que tenga
# ventana, que cargue el cerebro local y que haga ordenes reales por el mismo camino que usa
# la app (ultron.aurora_ordenes.probar). Todo queda en un JSON y en capturas.
#
# Uso:  pwsh -File probar-app.ps1 -Base "$env:LOCALAPPDATA\Aurora" -Salida "$env:RUNNER_TEMP\app-prueba.json"

param(
    [string]$Base = "$env:LOCALAPPDATA\Aurora",
    [string]$Salida = "app-prueba.json",
    [int]$Espera = 240
)

$ErrorActionPreference = "Continue"
Add-Type -Namespace Win -Name Api -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc lpEnumFunc, IntPtr lParam);
public delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);
[DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
[DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowTextW(IntPtr hWnd, System.Text.StringBuilder s, int max);
[DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
[DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
[DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
[DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT r);
public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
'@

$carpeta = Split-Path -Parent $Salida
if ($carpeta -and -not (Test-Path $carpeta)) { New-Item -ItemType Directory -Force -Path $carpeta | Out-Null }

$r = [ordered]@{
    cuando = (Get-Date).ToString("o")
    base = $Base
    pasos = @()
    ventanas = @()
    registros = @()
    ordenes = @()
    app_proceso_id = -1
    app_viva = $false
    app_segundos_hasta_ventana = -1
}

function Anotar($nombre, $ok, $detalle) {
    $script:r.pasos += [pscustomobject]@{ paso = $nombre; ok = [bool]$ok; detalle = "$detalle" }
    $marca = "MAL"
    if ($ok) { $marca = "OK " }
    Write-Host ("[{0}] {1} :: {2}" -f $marca, $nombre, $detalle)
}

function Titulo($h) {
    $t = [System.Text.StringBuilder]::new(512)
    [Win.Api]::GetWindowTextW($h, $t, 512) | Out-Null
    return $t.ToString()
}

function Ventanas-De($pids) {
    $lista = New-Object System.Collections.ArrayList
    $cb = [Win.Api+EnumProc] {
        param($h, $l)
        $pid2 = 0
        [Win.Api]::GetWindowThreadProcessId($h, [ref]$pid2) | Out-Null
        if ($pids -contains [int]$pid2) {
            $titulo = Titulo $h
            if ($titulo.Length -gt 0) {
                $esHija = ([Win.Api]::IsWindowVisible($h) -eq $false)
                [void]$lista.Add([pscustomobject]@{
                    titulo = $titulo
                    pid = $pid2
                    visible = [Win.Api]::IsWindowVisible($h)
                    minimizada = [Win.Api]::IsIconic($h)
                })
            }
        }
        return $true
    }
    [Win.Api]::EnumWindows($cb, [IntPtr]::Zero) | Out-Null
    return @($lista)
}

function ArbolPids($raiz) {
    $pids = New-Object System.Collections.ArrayList
    [void]$pids.Add($raiz)
    try {
        $todos = Get-CimInstance Win32_Process -ErrorAction Stop | Select-Object ProcessId, ParentProcessId
        $cambio = $true
        while ($cambio) {
            $cambio = $false
            foreach ($pr in $todos) {
                if ($pids -contains [int]$pr.ParentProcessId -and -not ($pids -contains [int]$pr.ProcessId)) {
                    [void]$pids.Add([int]$pr.ProcessId); $cambio = $true
                }
            }
        }
    } catch { }
    return @($pids)
}

function Foto($ruta) {
    try {
        Add-Type -AssemblyName System.Drawing
        $b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
        $bmp = New-Object System.Drawing.Bitmap($b.Width, $b.Height)
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $g.CopyFromScreen($b.X, $b.Y, 0, 0, $bmp.Size)
        $g.Dispose()
        $bmp.Save($ruta, [System.Drawing.Imaging.ImageFormat]::Png)
        $bmp.Dispose()
        return $true
    } catch { return $false }
}
try { Add-Type -AssemblyName System.Windows.Forms } catch { }

# ---------------------------------------------------------------- 1) lo instalado
$py = Join-Path $Base "python.exe"
$pyw = Join-Path $Base "pythonw.exe"
$launcher = Join-Path $Base "app\src\ultron\launcher.py"
$fastapi = Join-Path $Base "Lib\site-packages\fastapi"
Anotar "python instalado" (Test-Path $py) $py
Anotar "codigo de la app instalado" (Test-Path $launcher) $launcher
Anotar "fastapi instalado" (Test-Path $fastapi) $fastapi

# ---------------------------------------------------------------- 2) la app arranca
$yaCorre = @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine -like "*ultron.launcher*" })
$proceso = $null
if ($yaCorre.Count -gt 0) {
    $r.app_proceso_id = [int]$yaCorre[0].ProcessId
    Anotar "la app ya estaba arrancada (la abre el instalador)" $true ("pid " + $r.app_proceso_id)
} else {
    $proceso = Start-Process -FilePath $pyw -ArgumentList "-m", "ultron.launcher" -WorkingDirectory $Base -PassThru
    $r.app_proceso_id = [int]$proceso.Id
    Anotar "arranque la app" ($null -ne $proceso) ("pid " + $r.app_proceso_id)
}

# ---------------------------------------------------------------- 3) ventana y vida
$reloj = [Diagnostics.Stopwatch]::StartNew()
$ventanaVista = $null
while ($reloj.Elapsed.TotalSeconds -lt $Espera -and -not $ventanaVista) {
    Start-Sleep -Milliseconds 700
    $pids = ArbolPids $r.app_proceso_id
    $vs = @(Ventanas-De $pids) | Where-Object { $_.visible -and $_.titulo -match "Aurora|Ultron" }
    if ($vs) {
        $ventanaVista = $vs[0]
        $r.app_segundos_hasta_ventana = [math]::Round($reloj.Elapsed.TotalSeconds, 1)
    }
}
$pids = ArbolPids $r.app_proceso_id
$r.ventanas = @(Ventanas-De $pids)
$vivo = $false
try { $vivo = ($null -ne (Get-Process -Id $r.app_proceso_id -ErrorAction Stop)) } catch { $vivo = $false }
$r.app_viva = $vivo
Anotar "la app sigue viva" $vivo ("pid " + $r.app_proceso_id)
$detalleVentana = "no aparecio en " + $Espera + " s"
if ($ventanaVista) { $detalleVentana = "titulo '" + $ventanaVista.titulo + "' a los " + $r.app_segundos_hasta_ventana + " s" }
Anotar "ventana principal visible" ($null -ne $ventanaVista) $detalleVentana

$foto = Join-Path $carpeta "pantalla-app.png"
$hayFoto = Foto $foto
Anotar "captura de pantalla" $hayFoto $foto

# ---------------------------------------------------------------- 4) registros
# La primera vez la app avisa que carga la voz y los modelos: hay que darle tiempo y leer
# TODOS los registros que deje, no solo los que yo esperaba.
$relojCarga = [Diagnostics.Stopwatch]::StartNew()
$cerebro = $false
while ($relojCarga.Elapsed.TotalSeconds -lt 240 -and -not $cerebro) {
    $r.registros = @()
    # La app NO escribe en la carpeta del instalador: su carpeta es %USERPROFILE%\.openjarvis
    # (asi lo resuelve core/paths.py). Por eso antes no encontraba nada (29 dic 2026).
    $donde = @($Base, (Join-Path $env:USERPROFILE ".openjarvis"), (Join-Path $env:LOCALAPPDATA "Aurora"))
    $archivos = @()
    foreach ($d in $donde) {
        if (Test-Path $d) {
            $archivos += @(Get-ChildItem -Path $d -Filter "*.log" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 20)
        }
    }
    foreach ($arch in $archivos) {
        $lineas = @(Get-Content $arch.FullName -Tail 120 -ErrorAction SilentlyContinue)
        $r.registros += [pscustomobject]@{ archivo = $arch.FullName; lineas = $lineas }
    }
    $todoLog = ($r.registros | ForEach-Object { $_.lineas }) -join "`n"
    if ($todoLog -match "(?i)(modelo|gguf|llama|motor|cerebro|brain|voz lista|listo para escuchar)") { $cerebro = $true }
    if (-not $cerebro) { Start-Sleep -Seconds 10 }
}
$r.cerebro_segundos = [math]::Round($relojCarga.Elapsed.TotalSeconds, 1)
Anotar "el cerebro local carga" $cerebro ("busque 240 s en los registros; lineas encontradas: " + (($r.registros | ForEach-Object { $_.lineas.Count }) -join "+"))

# ---------------------------------------------------------------- 5) ordenes de verdad
# Se llaman por el MISMO camino que usa la app: ultron.aurora_ordenes.probar(texto).
$escritorio = [Environment]::GetFolderPath("Desktop")
$ordenes = @(
    @{ frase = "abre la calculadora"; efecto = "programa abierto"; comprobar = "calc" },
    @{ frase = "minimiza la ventana"; efecto = "ventana minimizada"; comprobar = "minimiza" },
    @{ frase = "crea una carpeta llamada prueba aurora"; efecto = "carpeta creada"; comprobar = "carpeta" },
    @{ frase = "crea un archivo llamado nota aurora"; efecto = "archivo creado"; comprobar = "archivo" },
    @{ frase = "busca en google aurora asistente"; efecto = "pestana abierta"; comprobar = "pestana" }
)

foreach ($o in $ordenes) {
    $texto = $o.frase
    $adelanteAntes = [Win.Api]::GetForegroundWindow()
    $tituloAntes = Titulo $adelanteAntes
    $codigo = "import ultron.aurora_ordenes as o; print(o.probar('" + $texto + "'))"
    $respuestaOrden = & $py -c $codigo 2>&1 | Out-String
    $dijo = ($respuestaOrden -split "`r?`n" | Where-Object { $_ -ne "" } | Select-Object -Last 1)
    $hecho = $false
    $detalle = ""
    switch ($o.comprobar) {
        "calc" {
            # En Windows 11 la Calculadora es una app de la tienda: el proceso NO se llama
            # "calc". Se mira por nombre de proceso y tambien por ventana con ese titulo.
            Start-Sleep -Seconds 4
            $p = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match "(?i)calc" })
            $ventanasCalc = @(Ventanas-De @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match "(?i)calc" } | ForEach-Object { $_.Id }) |
                Where-Object { $_.titulo -match "(?i)calcul" })
            $hecho = (($p.Count -gt 0) -or ($ventanasCalc.Count -gt 0))
            $detalle = "procesos: " + (($p | ForEach-Object { $_.ProcessName }) -join ",") + " | ventanas: " + (($ventanasCalc | ForEach-Object { $_.titulo }) -join ",")
        }
        "minimiza" {
            Start-Sleep -Milliseconds 800
            $hecho = [Win.Api]::IsIconic($adelanteAntes)
            $detalle = "ventana de adelante antes de la orden: '" + $tituloAntes + "' | minimizada ahora: " + $hecho
        }
        "carpeta" {
            $ruta = Join-Path $escritorio "prueba aurora"
            $hecho = (Test-Path $ruta); $detalle = $ruta
        }
        "archivo" {
            $encontrado = @(Get-ChildItem -Path $escritorio -Filter "*nota*aurora*" -ErrorAction SilentlyContinue)
            $hecho = ($encontrado.Count -gt 0); $detalle = ($encontrado | ForEach-Object { $_.FullName }) -join "; "
        }
        "pestana" {
            $navegadores = @(Get-Process msedge, chrome, firefox -ErrorAction SilentlyContinue)
            $hecho = ($navegadores.Count -gt 0); $detalle = "navegadores abiertos: " + $navegadores.Count
        }
    }
    $r.ordenes += [pscustomobject]@{
        frase = $texto
        dijo = "$dijo"
        salida_completa = "$respuestaOrden"
        efecto_esperado = $o.efecto
        efecto_comprobado = $hecho
        detalle_efecto = $detalle
    }
    Anotar ("orden: " + $texto) $hecho ("dijo: " + $dijo + " | efecto: " + $detalle)
}

# ---------------------------------------------------------------- 6) el cerebro de verdad
# Dos pruebas que no dependen de creerle a un registro: si hay archivos de modelo, y si el
# servidor de la app contesta una pregunta. Sin esto, "carga el cerebro" es una suposicion.
$modelos = @()
foreach ($d in @($Base, (Join-Path $env:USERPROFILE ".openjarvis"))) {
    if (Test-Path $d) {
        $modelos += @(Get-ChildItem -Path $d -Recurse -ErrorAction SilentlyContinue -Include *.gguf, *.safetensors, *.bin |
            Where-Object { $_.Length -gt 10MB } | Select-Object -First 10 |
            ForEach-Object { [pscustomobject]@{ archivo = $_.FullName; mb = [math]::Round($_.Length / 1MB, 1) } })
    }
}
$r.modelos = $modelos
Anotar "hay archivos de modelo" ($modelos.Count -gt 0) (($modelos | ForEach-Object { $_.archivo + " (" + $_.mb + " MB)" }) -join "; ")

$r.servidor = @{ puerto = 0; puertos_abiertos = @(); sano = $false; contesta = $false; respuesta = ""; error = "" }

# El puerto no se adivina: la app deja anotado en que puerto quedo (server.pid), y ademas se
# miran los puertos que tiene abiertos su propio proceso. Si se mira un puerto al azar, un
# "no contesta" puede ser mentira (29 dic 2026).
$puerto = 0
$pidFile = Join-Path (Join-Path $env:USERPROFILE ".openjarvis") "server.pid"
if (Test-Path $pidFile) {
    try {
        $info = Get-Content $pidFile -Raw | ConvertFrom-Json
        if ($info.port) { $puerto = [int]$info.port }
    } catch { }
}
try {
    $pidsApp = ArbolPids $r.app_proceso_id
    $abiertos = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $pidsApp -contains [int]$_.OwningProcess } | ForEach-Object { [int]$_.LocalPort })
    $r.servidor.puertos_abiertos = $abiertos
    if (-not $puerto -and $abiertos.Count -gt 0) { $puerto = $abiertos[0] }
if (-not $puerto) { $puerto = 8001 }   # desde el 30 dic el SERVIDOR vive en el 8001; el 8000 es la puerta (la pagina)
} catch { }
$r.servidor.puerto = $puerto
Anotar "el puerto de la app" ($puerto -gt 0) ("anotado: " + $puerto + " | abiertos por la app: " + (($r.servidor.puertos_abiertos) -join ","))

if ($puerto -gt 0) {
    # El servidor tarda en levantar (carga el modelo del oido, entre otras cosas): se le
    # da hasta 120 s en vez de preguntarle una sola vez y darlo por muerto.
    $relojSano = [Diagnostics.Stopwatch]::StartNew()
    while ($relojSano.Elapsed.TotalSeconds -lt 120) {
        try {
            $sano = Invoke-WebRequest -Uri ("http://127.0.0.1:" + $puerto + "/v1/ultron/voice") -Headers @{ Origin = "http://127.0.0.1:8000" } -TimeoutSec 15 -ErrorAction Stop
            if ($sano.StatusCode -eq 200) {
                $r.servidor.sano = $true
                $r.servidor.segundos = [math]::Round($relojSano.Elapsed.TotalSeconds, 1)
                break
            }
        } catch {
            $r.servidor.error = "health: " + $_.Exception.Message
            Start-Sleep -Seconds 3
        }
    }
}
Anotar "el servidor de la app responde (esperando hasta 120 s)" $r.servidor.sano ("listo a los " + $r.servidor.segundos + " s " + $r.servidor.error)

try {
    $cuerpo = @{
        model = "local"
        messages = @(@{ role = "user"; content = "Contesta en una sola palabra: hola" })
        max_tokens = 16
    } | ConvertTo-Json -Depth 5
    $resp = Invoke-WebRequest -Uri ("http://127.0.0.1:" + $puerto + "/v1/chat/completions") -Method POST -Body $cuerpo -ContentType "application/json" -TimeoutSec 120 -ErrorAction Stop
    $r.servidor.contesta = ($resp.StatusCode -eq 200)
    $r.servidor.respuesta = $resp.Content.Substring(0, [math]::Min(600, $resp.Content.Length))
} catch {
    $r.servidor.error = "chat: " + $_.Exception.Message
    if ($_.ErrorDetails -and $_.ErrorDetails.Message) { $r.servidor.respuesta = $_.ErrorDetails.Message.Substring(0, [math]::Min(600, $_.ErrorDetails.Message.Length)) }
}
Anotar "el cerebro contesta una pregunta" $r.servidor.contesta ($r.servidor.respuesta + " " + $r.servidor.error)

# La pagina para pegar la clave la primera vez: si el servidor no la sirve, Manu no
# tiene donde poner su clave de Gemini. Se prueba por localhost, que es como la app
# le habla a su servidor (Windows resuelve localhost a ::1 y 127.0.0.1 lo rechaza).
$r.paginaClave = @{ estado = 0; tiene_texto = $false; error = "" }
if ($puerto -gt 0) {
    try {
        $pg = Invoke-WebRequest -Uri ("http://127.0.0.1:" + $puerto + "/setup") -TimeoutSec 20 -ErrorAction Stop
        $r.paginaClave.estado = [int]$pg.StatusCode
        $r.paginaClave.tiene_texto = ($pg.Content -match "clave") -and ($pg.Content -match "cifrada")
    } catch {
        $r.paginaClave.error = $_.Exception.Message
    }
}
Anotar "la pagina para pegar la clave se abre" (($r.paginaClave.estado -eq 200) -and $r.paginaClave.tiene_texto) ("estado: " + $r.paginaClave.estado + " texto de clave cifrada: " + $r.paginaClave.tiene_texto + " " + $r.paginaClave.error)

# ---------------------------------------------------------------- 7) la clave, cifrada
# Se prueba con una clave inventada: lo que se mide es que quede cifrada y que se pueda
# volver a leer, no que Gemini conteste.
$prueba = @"
import os, pathlib
from ultron import aurora_clave as c
inventada = "prueba-aurora-123"
ok = c.guardar(inventada)
leida = c.leer()
archivo = pathlib.Path(os.path.expanduser("~")) / ".openjarvis" / "cloud-keys.env"
texto = archivo.read_text(encoding="utf-8") if archivo.exists() else ""
en_texto = inventada in texto
c.borrar()
print("GUARDADA=" + str(ok))
print("LEIDA_IGUAL=" + str(leida == inventada))
print("EN_TEXTO_PLANO=" + str(en_texto))
"@
$archivoPrueba = Join-Path $env:TEMP "clave_prueba.py"
[System.IO.File]::WriteAllText($archivoPrueba, $prueba, (New-Object System.Text.UTF8Encoding($false)))
$salidaClave = & $py $archivoPrueba 2>&1 | Out-String
$r.clave = @{ salida = $salidaClave.Trim() }
$guardo = $salidaClave -match "GUARDADA=True"
$leyo = $salidaClave -match "LEIDA_IGUAL=True"
$plano = $salidaClave -match "EN_TEXTO_PLANO=True"
Anotar "la clave se guarda cifrada" ($guardo -and $leyo) $salidaClave.Trim()
Anotar "la clave NO queda en texto plano" (-not $plano) ("en cloud-keys.env: " + $plano)

# ---------------------------------------------------------------- 8) el cerebro hibrido
# Lo que se mide: que la app llegue a Google de verdad (con una clave mala Google
# contesta 400 o 403, que es llegar), que con la clave mala NO se rompa y se caiga a
# las reglas, y que sin red las ordenes sigan andando. Una respuesta de verdad de
# Gemini necesita la clave de Manu; aca no se inventa.
$hibrido = @"
import os
os.environ["GEMINI_API_KEY"] = "clave-inventada-para-probar"
import httpx
from ultron import aurora_gemini as g
estado = -1
try:
    r = httpx.post(g.BASE + "/" + g.MODELOS[0] + ":generateContent",
                   headers={"x-goog-api-key": "clave-inventada-para-probar"},
                   json={"contents": [{"role": "user", "parts": [{"text": "hola"}]}]}, timeout=25)
    estado = r.status_code
except Exception as e:
    estado = "no llego: " + type(e).__name__
print("GOOGLE_ESTADO=" + str(estado))
print("CON_CLAVE_MALA_NO_ROMPE=" + str(g.responder("hola") is None))
os.environ["HTTPS_PROXY"] = "http://127.0.0.1:9"
os.environ["HTTP_PROXY"] = "http://127.0.0.1:9"
import ultron.ultron_desktop as d
print("SIN_RED=" + str(d.hay_internet() is False))
from ultron import aurora_ordenes as o
print("ORDEN_SIN_RED=" + str(bool(o.probar("abre youtube"))))
"@
$archivoHibrido = Join-Path $env:TEMP "hibrido.py"
[System.IO.File]::WriteAllText($archivoHibrido, $hibrido, (New-Object System.Text.UTF8Encoding($false)))
$salidaHibrido = & $py $archivoHibrido 2>&1 | Out-String
$r.hibrido = @{ salida = $salidaHibrido.Trim() }
$llega = $salidaHibrido -match "GOOGLE_ESTADO=(400|403)"
$aguanta = $salidaHibrido -match "CON_CLAVE_MALA_NO_ROMPE=True"
$sinRed = $salidaHibrido -match "SIN_RED=True"
$ordenSinRed = $salidaHibrido -match "ORDEN_SIN_RED=True"
Anotar "la app llega a Gemini (Google contesta 400/403 con clave mala)" $llega $salidaHibrido.Trim()
Anotar "sin clave buena se cae a las reglas y no se rompe" ($aguanta -and $sinRed -and $ordenSinRed) ("aguanta=$aguanta sinred=$sinRed orden=$ordenSinRed")

# ---------------------------------------------------------------- 9) la pagina puede escribir
# El error que vio Manu: "Couldn't save it: Origin not allowed" al guardar su voz. El POST
# de la pagina se rechazaba porque el origen del propio servidor no estaba en la lista.
# Aca se prueba con el origen real de la pagina, que el POST de la voz pasa, que un origen
# de internet sigue rechazado, que el POST de la clave tambien pasa, y que el servidor
# sigue vivo despues de todo.
$puedeEscribir = @"
import io, json, wave, math, struct
import httpx

# Todo esto es lo que hace LA PAGINA, asi que va por la puerta (8000), que es la que
# la sirve y la que le pasa los pedidos al servidor local. Probarlo directo contra el
# servidor seria probar un camino que la pagina ya no usa (30 dic).
BASE = "http://127.0.0.1:8000"
PROPIO = {"Origin": "http://127.0.0.1:8000"}
AJENO = {"Origin": "http://evil.example"}

def wav(seg=1.8, sr=16000, hz=440.0):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * hz * i / sr)))
                               for i in range(int(sr * seg))))
    return b.getvalue()

def linea(nombre, valor):
    print(nombre + "=" + str(valor))

# A) el origen propio de la pagina lee
try:
    r = httpx.get(BASE + "/v1/ultron/voice", headers=PROPIO, timeout=30)
    linea("LEE_PROPIO", r.status_code)
except Exception as e:
    linea("LEE_PROPIO", "no llego: " + type(e).__name__)

# B) el origen propio guarda la voz (3 muestras de 1,8 s)
archivos = [(f"clip{i}", (f"clip{i}.wav", wav(hz=440 + 60 * i), "audio/wav")) for i in range(3)]
try:
    r = httpx.post(BASE + "/v1/ultron/voice", headers=PROPIO, files=archivos, timeout=300)
    detalle = ""
    try:
        detalle = str(r.json().get("detail") or r.json())[:160]
    except Exception:
        detalle = r.text[:160]
    linea("GUARDA_ESTADO", r.status_code)
    linea("GUARDA_DETALLE", detalle.replace("\n", " "))
    linea("GUARDA_ORIGEN_RECHAZADO", "Origin not allowed" in detalle)
except Exception as e:
    linea("GUARDA_ESTADO", "no llego: " + type(e).__name__)

# C) un origen de internet sigue rechazado
try:
    r = httpx.post(BASE + "/v1/ultron/voice", headers=AJENO, files=archivos, timeout=60)
    linea("AJENO_ESTADO", r.status_code)
except Exception as e:
    linea("AJENO_ESTADO", "no llego: " + type(e).__name__)

# D) el POST de la clave, desde el origen de la pagina
try:
    r = httpx.post(BASE + "/setup/key", headers=PROPIO, data={"clave": "clave-inventada"}, timeout=60)
    texto = r.text.lower()
    linea("CLAVE_ESTADO", r.status_code)
    linea("CLAVE_ORIGEN_OK", ("no vino de la ventana" not in texto))
except Exception as e:
    linea("CLAVE_ESTADO", "no llego: " + type(e).__name__)

# D2) el endpoint que usa el asistente de la ventana para guardar la clave (JSON)
try:
    r = httpx.post(BASE + "/setup/key.json", headers={**PROPIO, "Content-Type": "application/json"},
                   json={"clave": "clave-inventada"}, timeout=60)
    linea("CLAVE_JSON_ESTADO", r.status_code)
    linea("CLAVE_JSON_DETALLE", str((r.json() or {}).get("detail") or "")[:120].replace("\n", " "))
except Exception as e:
    linea("CLAVE_JSON_ESTADO", "no llego: " + type(e).__name__)

# E) el servidor sigue vivo despues de todo
try:
    r = httpx.get(BASE + "/v1/ultron/voice", headers=PROPIO, timeout=30)
    linea("SIGUE_VIVO", r.status_code == 200)
except Exception as e:
    linea("SIGUE_VIVO", "no llego: " + type(e).__name__)
"@
$archivoEscribir = Join-Path $env:TEMP "puede_escribir.py"
[System.IO.File]::WriteAllText($archivoEscribir, $puedeEscribir, (New-Object System.Text.UTF8Encoding($false)))
$salidaEscribir = & $py $archivoEscribir 2>&1 | Out-String
$r.puedeEscribir = @{ salida = $salidaEscribir.Trim() }
$leePropio = $salidaEscribir -match "LEE_PROPIO=200"
$guarda = $salidaEscribir -match "GUARDA_ESTADO=(200|400|500|503)"
$guardaOrigen = -not ($salidaEscribir -match "GUARDA_ORIGEN_RECHAZADO=True")
$ajeno = $salidaEscribir -match "AJENO_ESTADO=403"
$claveOk = $salidaEscribir -match "CLAVE_ORIGEN_OK=True"
$vivo = $salidaEscribir -match "SIGUE_VIVO=True"
Anotar "la pagina lee desde su propio origen" $leePropio ("LEE_PROPIO " + ($salidaEscribir -match "LEE_PROPIO=(\d+)") )
Anotar "la pagina guarda la voz desde su propio origen (sin Origin not allowed)" ($guarda -and $guardaOrigen) $salidaEscribir.Trim()
Anotar "un origen de internet sigue rechazado" $ajeno ("AJENO " + $salidaEscribir)
Anotar "el POST de la clave pasa desde la pagina" $claveOk ("CLAVE " + $salidaEscribir)
$claveJson = $salidaEscribir -match "CLAVE_JSON_ESTADO=400"
Anotar "el asistente de la ventana puede guardar la clave (endpoint JSON contesta, no 403)" $claveJson ($salidaEscribir -split "`n" | Select-String "CLAVE_JSON" | Out-String)
Anotar "el servidor sigue vivo despues de todo" $vivo ""

# ---------------------------------------------------------------- 10) memoria, medida
# Manu tiene 8 GB y la app le tumbo el equipo. Aca se mide de verdad: RAM del sistema,
# RAM de la app en reposo (la app y su servidor) y RAM despues de mandar el POST de la
# voz, que es la parte pesada (decodifica audio y puede bajar el modelo del oido).
$memoria = @"
import io, math, struct, time, wave
import httpx, psutil

BASE = "http://127.0.0.1:8001"   # el servidor local (la pagina es el 8000)
PROPIO = {"Origin": "http://127.0.0.1:8000"}

def wav(seg=1.8, sr=16000, hz=440.0):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * hz * i / sr)))
                               for i in range(int(sr * seg))))
    return b.getvalue()

def aurora_mb(con_webview=False):
    """RAM de Aurora. Con con_webview=True suma tambien los procesos del WebView."""
    total = 0.0
    for p in psutil.process_iter(["name", "memory_info", "cmdline"]):
        nombre = (p.info.get("name") or "").lower()
        cmd = " ".join(p.info.get("cmdline") or []).lower()
        cuenta = False
        if nombre in ("python.exe", "pythonw.exe"):
            cuenta = ("ultron" in cmd or "aurora" in cmd or "serve" in cmd)
        elif con_webview and nombre.startswith(("msedgewebview2", "msedge")):
            # El WebView de la ventana de Aurora: se reconoce por su carpeta de datos
            # o por la URL que carga.
            cuenta = ("aurora" in cmd or "ultron" in cmd or "localhost:8000" in cmd)
        if cuenta:
            info = p.info.get("memory_info")
            if info:
                total += info.rss / (1024 * 1024)
    return round(total, 1)

vm = psutil.virtual_memory()
print("SISTEMA_TOTAL_MB=" + str(round(vm.total / (1024 * 1024))))
print("SISTEMA_LIBRE_MB=" + str(round(vm.available / (1024 * 1024))))
print("AURORA_REPOSO_MB=" + str(aurora_mb()))
print("AURORA_REPOSO_CON_WEBVIEW_MB=" + str(aurora_mb(True)))
archivos = [(f"clip{i}", (f"clip{i}.wav", wav(hz=440 + 60 * i), "audio/wav")) for i in range(3)]
try:
    httpx.post(BASE + "/v1/ultron/voice", headers=PROPIO, files=archivos, timeout=300)
except Exception as e:
    print("VOZ_ERROR=" + type(e).__name__)
time.sleep(2)
vm2 = psutil.virtual_memory()
print("AURORA_TRAS_VOZ_MB=" + str(aurora_mb()))
print("AURORA_TRAS_VOZ_CON_WEBVIEW_MB=" + str(aurora_mb(True)))
print("SISTEMA_LIBRE_TRAS_MB=" + str(round(vm2.available / (1024 * 1024))))
"@
$archivoMemoria = Join-Path $env:TEMP "memoria_aurora.py"
[System.IO.File]::WriteAllText($archivoMemoria, $memoria, (New-Object System.Text.UTF8Encoding($false)))
$salidaMemoria = & $py $archivoMemoria 2>&1 | Out-String
$r.memoria = @{ salida = $salidaMemoria.Trim() }
function NumeroDe($texto, $clave) {
    $m = [regex]::Match($texto, $clave + "=([0-9.]+)")
    if ($m.Success) { return [double]$m.Groups[1].Value }
    return -1
}
$total = NumeroDe $salidaMemoria "SISTEMA_TOTAL_MB"
$libre = NumeroDe $salidaMemoria "SISTEMA_LIBRE_MB"
$reposo = NumeroDe $salidaMemoria "AURORA_REPOSO_MB"
$trasVoz = NumeroDe $salidaMemoria "AURORA_TRAS_VOZ_MB"
$libreTras = NumeroDe $salidaMemoria "SISTEMA_LIBRE_TRAS_MB"
# Techos con margen para un equipo de 8 GB: en reposo no mas de 1,5 GB; despues de la
# voz no mas de 3,5 GB; y al sistema le tienen que quedar al menos 800 MB libres.
Anotar "RAM del sistema medida" ($total -gt 0) ("total: $total MB, libre: $libre MB")
$reposoOk = (($reposo -gt 0) -and ($reposo -le 1500))
$trasVozOk = (($trasVoz -gt 0) -and ($trasVoz -le 3500))
Anotar "la app en reposo no pasa de 1500 MB" $reposoOk ("Aurora en reposo: " + $reposo + " MB, con WebView: " + (NumeroDe $salidaMemoria "AURORA_REPOSO_CON_WEBVIEW_MB") + " MB")
Anotar "la app despues de la voz no pasa de 3500 MB" $trasVozOk ("Aurora tras la voz: " + $trasVoz + " MB, con WebView: " + (NumeroDe $salidaMemoria "AURORA_TRAS_VOZ_CON_WEBVIEW_MB") + " MB")
Anotar "al sistema le quedan 800 MB o mas" (($libreTras -gt 800)) ("libre tras la voz: $libreTras MB")

# ---------------------------------------------------------------- 11) el servidor vuelve solo
# Manu se quedo con la ventana en blanco cuando el servidor se cayo. Ahora hay un
# vigilante que lo levanta solo. Aca se mata el servidor a proposito y se mira si
# vuelve y si la pagina puede hablarle otra vez.
$r.servidorVuelve = @{ matado = $false; volvio = $false; segundos = -1; error = "" }
$con = Get-NetTCPConnection -LocalPort $puerto -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($con) {
    try {
        Stop-Process -Id $con.OwningProcess -Force -ErrorAction Stop
        $r.servidorVuelve.matado = $true
    } catch {
        $r.servidorVuelve.error = "no pude matarlo: " + $_.Exception.Message
    }
} else {
    $r.servidorVuelve.error = "no habia nada escuchando en " + $puerto
}
if ($r.servidorVuelve.matado) {
    $reloj = [Diagnostics.Stopwatch]::StartNew()
    while ($reloj.Elapsed.TotalSeconds -lt 120) {
        Start-Sleep -Seconds 3
        try {
            $ok = Invoke-WebRequest -Uri ("http://127.0.0.1:" + $puerto + "/v1/ultron/voice") -Headers @{ Origin = "http://127.0.0.1:8000" } -TimeoutSec 10 -ErrorAction Stop
            if ($ok.StatusCode -eq 200) {
                $r.servidorVuelve.volvio = $true
                $r.servidorVuelve.segundos = [math]::Round($reloj.Elapsed.TotalSeconds, 1)
                break
            }
        } catch { }
    }
}
Anotar "el servidor se levanta solo si se cae" ($r.servidorVuelve.volvio) ("matado: " + $r.servidorVuelve.matado + " volvio en " + $r.servidorVuelve.segundos + " s " + $r.servidorVuelve.error)

# ------------------------------------------------ 11b) la pagina no depende del servidor
# Manu, 30 dic: "no quiero que caiga la pagina". Se mata el servidor y la pagina (que la
# sirve la puerta, en el 8000) tiene que seguir contestando; cuando el servidor vuelve,
# lo que solo el sabe hacer (las ordenes) tiene que andar sin reiniciar la app.
$r.puerta = @{ conversa_caido = $false; dice = ""; proxy_caido = -1; proxy_vuelve = -1; detalle = "" }
$con2 = Get-NetTCPConnection -LocalPort $puerto -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($con2) { Stop-Process -Id $con2.OwningProcess -Force -ErrorAction SilentlyContinue; Start-Sleep -Seconds 2 }
try {
    $cuerpoChat = '{"model":"aurora","messages":[{"role":"user","content":"hola, estas ahi?"}]}'
    $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8000/v1/chat/completions" -Method POST -Body $cuerpoChat -ContentType "application/json" -TimeoutSec 90 -ErrorAction Stop
    $r.puerta.conversa_caido = ($resp.StatusCode -eq 200 -and $resp.Content.Length -gt 0)
    $r.puerta.dice = $resp.Content.Substring(0, [Math]::Min(200, $resp.Content.Length))
} catch { $r.puerta.detalle = "chat con el servidor caido: " + $_.Exception.Message }
Anotar "la pagina conversa con el servidor local caido" $r.puerta.conversa_caido $r.puerta.dice
# La PRIMERA llamada de la pagina al abrir es /v1/ultron/health, y el 30 dic tumbo la
# ventana de Manu en el primer arranque: llego sin ollama/omniroute/mic y el frontend
# leyo .status de undefined. Aca se comprueba, con el servidor caido, que la puerta
# contesta esa llamada completa (200 y las tres piezas), o sea que la ventana abre.
$r.estadoInicial = @{ ok = $false; detalle = "" }
try {
    $eh = Invoke-WebRequest -Uri "http://127.0.0.1:8000/v1/ultron/health" -TimeoutSec 15 -ErrorAction Stop
    $ej = $eh.Content | ConvertFrom-Json
    $tiene = ($null -ne $ej.ollama) -and ($null -ne $ej.ollama.status) -and ($null -ne $ej.omniroute) -and ($null -ne $ej.omniroute.status) -and ($null -ne $ej.mic) -and ($null -ne $ej.mic.status)
    $r.estadoInicial.ok = ($eh.StatusCode -eq 200) -and $tiene
    $r.estadoInicial.detalle = "estado " + $eh.StatusCode + " | mode: " + $ej.mode + " | ollama: " + $ej.ollama.status + " | omniroute: " + $ej.omniroute.status + " | mic: " + $ej.mic.status
} catch { $r.estadoInicial.detalle = "no contesto: " + $_.Exception.Message }
Anotar "la primera llamada de la pagina (estado) contesta completa sin el servidor" $r.estadoInicial.ok $r.estadoInicial.detalle
try {
    $rp = Invoke-WebRequest -Uri "http://127.0.0.1:8000/v1/ultron/history?limit=1" -TimeoutSec 10 -ErrorAction Stop
    $r.puerta.proxy_caido = $rp.StatusCode
} catch {
    if ($_.Exception.Response) { $r.puerta.proxy_caido = [int]$_.Exception.Response.StatusCode } else { $r.puerta.proxy_caido = -1 }
}
# OJO: el vigilante levanta el servidor solo en unos segundos, asi que esto puede
# encontrar 503 (todavia caido) o 200 (ya volvio). Lo que se comprueba es que la puerta
# contesta algo coherente y no se rompe.
Anotar "la puerta contesta con el servidor caido (503, o 200 si ya volvio)" (($r.puerta.proxy_caido -eq 503) -or ($r.puerta.proxy_caido -eq 200)) ("contesto: " + $r.puerta.proxy_caido)
# El servidor tiene que volver solo (lo levanta el vigilante) y la puerta lo tiene que notar.
$reloj = [Diagnostics.Stopwatch]::StartNew()
while ($reloj.Elapsed.TotalSeconds -lt 150) {
    Start-Sleep -Seconds 3
    try {
        $rp = Invoke-WebRequest -Uri "http://127.0.0.1:8000/v1/ultron/history?limit=1" -TimeoutSec 8 -ErrorAction Stop
        if ($rp.StatusCode -eq 200) { $r.puerta.proxy_vuelve = [math]::Round($reloj.Elapsed.TotalSeconds, 1); break }
    } catch { }
}
Anotar "cuando el servidor vuelve, la puerta lo pasa sin reiniciar la app" ($r.puerta.proxy_vuelve -gt 0) ("a los " + $r.puerta.proxy_vuelve + " s")

# ---------------------------------------------------------------- 12) freno de mano de memoria
# Se prueba la decision sola, sin esperar a que la maquina se quede sin memoria: con
# 900 MB de Aurora y 100 MB libres tiene que avisar y pedir el cierre.
$freno = @"
from ultron import aurora_tope as T
v = T.VigilanteTope(medidor=lambda: 900.0, libre=lambda: 100.0, cada_s=1, cerrar=lambda: None)
print("APURO_DIJO=" + str(v.revisar() is not None))
print("APURO_CERRADO=" + str(v.cerrado))
print("APURO_PEDIDO=" + str(v._cerrar_pedido))
w = T.VigilanteTope(medidor=lambda: 1000.0, libre=lambda: 4000.0, cada_s=1)
print("NORMAL_DIJO=" + str(w.revisar()))
print("UMBRAL_LIBRE_MB=" + str(T.LIBRE_MIN_MB))
print("APURO_MB=" + str(T.APURO_MB))
print("TOPE_MB=" + str(T.TOPE_MB))
"@
$archivoFreno = Join-Path $env:TEMP "freno_memoria.py"
[System.IO.File]::WriteAllText($archivoFreno, $freno, (New-Object System.Text.UTF8Encoding($false)))
$salidaFreno = & $py $archivoFreno 2>&1 | Out-String
$r.freno = @{ salida = $salidaFreno.Trim() }
$apuroOk = ($salidaFreno -match "APURO_DIJO=True") -and ($salidaFreno -match "APURO_CERRADO=True") -and ($salidaFreno -match "APURO_PEDIDO=True")
$normalOk = $salidaFreno -match "NORMAL_DIJO=None"
$umbralOk = $salidaFreno -match "UMBRAL_LIBRE_MB=600"
Anotar "el freno de memoria cierra cuando hay apuro" $apuroOk $salidaFreno.Trim()
Anotar "sin apuro no cierra nada y el umbral es 600 MB" ($normalOk -and $umbralOk) $salidaFreno.Trim()

# ---------------------------------------------------------------- 13) el registro de la app
# Lo ultimo de desktop.log queda en el JSON: ahi estan las lineas de memoria cada 10 s y
# la traza de cualquier error del servidor. Es la evidencia para saber que paso.
$r.desktopLog = @()
# El registro de la app vive en la carpeta de configuracion (~/.openjarvis), no en $Base.
$logApp = Join-Path $env:USERPROFILE ".openjarvis\desktop.log"
if (-not (Test-Path $logApp)) { $logApp = Join-Path $Base "desktop.log" }
if (Test-Path $logApp) {
    try {
        $r.desktopLog = @(Get-Content $logApp -Tail 120 -ErrorAction Stop)
    } catch {
        $r.desktopLog = @("no pude leer desktop.log: " + $_.Exception.Message)
    }
}
$r.serviciosLog = @()
$logSvc = Join-Path $env:USERPROFILE ".openjarvis\desktop-services.log"
if (Test-Path $logSvc) {
    try { $r.serviciosLog = @(Get-Content $logSvc -Tail 80 -ErrorAction Stop) } catch { }
}
$lineasMemoria = @($r.desktopLog | Select-String "memoria: Aurora").Count
Anotar "el registro de memoria deja lineas cada 10 s" ($lineasMemoria -gt 0) ("lineas de memoria en desktop.log: " + $lineasMemoria)

# ---------------------------------------------------------------- 14) arranque: dos numeros
# Desde el doble clic hasta que la app tiene contenido usable. Se mide dos veces: el
# arranque desde cero del programa y el segundo arranque (el que Manu vive todos los dias).
function MedirArranque($etiqueta) {
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and ($_.CommandLine -like "*ultron*" -or $_.CommandLine -like "*aurora*") } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 3
    $pyw = Join-Path $Base "pythonw.exe"
    $reloj = [Diagnostics.Stopwatch]::StartNew()
    Start-Process -FilePath $pyw -ArgumentList "-m ultron.launcher" -WorkingDirectory $Base | Out-Null
    $seg = -1
    while ($reloj.Elapsed.TotalSeconds -lt 180) {
        try {
            $r1 = Invoke-WebRequest -Uri "http://127.0.0.1:8000/ultron" -TimeoutSec 5 -ErrorAction Stop
            if ($r1.StatusCode -eq 200 -and $r1.Content.Length -gt 200) {
                $seg = [math]::Round($reloj.Elapsed.TotalSeconds, 1)
                # Tiempo hasta poder CONVERSAR: la puerta (8000) contesta el chat sin
                # esperar al servidor local. Es el numero que pidio Manu el 30 dic.
                try {
                    $cuerpoChat = '{"model":"aurora","messages":[{"role":"user","content":"hola"}]}'
                    $rc = Invoke-WebRequest -Uri "http://127.0.0.1:8000/v1/chat/completions" -Method POST -Body $cuerpoChat -ContentType "application/json" -TimeoutSec 60 -ErrorAction Stop
                    if ($rc.StatusCode -eq 200 -and $rc.Content.Length -gt 0) {
                        $script:charlaSegundos = [math]::Round($reloj.Elapsed.TotalSeconds, 1)
                    }
                } catch { }
                break
            }
        } catch { }
        Start-Sleep -Milliseconds 500
    }
    return $seg
}
$r.arranque = @{}
$r.arranque.segundo = MedirArranque "segundo"
$r.arranque.otra_vez = MedirArranque "otra"
Anotar "el segundo arranque da contenido usable en 15 s o menos" (($r.arranque.segundo -gt 0) -and ($r.arranque.segundo -le 15)) ("segundo arranque: " + $r.arranque.segundo + " s | siguiente: " + $r.arranque.otra_vez + " s")

# ---------------------------------------------------------------- 15) que tarda en arrancar
# Para saber que se come los segundos: cuanto tarda Python solo, cuanto tarda en importar
# el servidor, y cuanto tarda en importar el motor de voz.
$r.tiempos = @{}
$src = Join-Path $Base "app\src"
$t0 = (Measure-Command { & $py -c "pass" 2>&1 | Out-Null }).TotalSeconds
$t1 = (Measure-Command { Push-Location $src; & $py -c "import ultron.server.app" 2>&1 | Out-Null; Pop-Location }).TotalSeconds
$t2 = (Measure-Command { Push-Location $src; & $py -c "from faster_whisper import WhisperModel" 2>&1 | Out-Null; Pop-Location }).TotalSeconds
$t3 = (Measure-Command { Push-Location $src; & $py -c "import sounddevice, numpy, fastapi" 2>&1 | Out-Null; Pop-Location }).TotalSeconds
$partes = @{}
foreach ($mod in @("ultron.server.ultron_brain", "ultron.server.app", "ultron.speech", "ultron.engine", "ultron.server.routes", "ultron.server.static")) {
    $s = (Measure-Command { Push-Location $src; & $py -c ("import " + $mod) 2>&1 | Out-Null; Pop-Location }).TotalSeconds
    $partes[$mod] = [math]::Round($s, 1)
}
$r.partes = $partes
# Que importacion pesa de verdad: python lo dice con -X importtime (microsegundos
# acumulados por modulo). Se guardan las 15 mas lentas.
try {
    Push-Location $src
    $imp = & $py -X importtime -c "import ultron.server.app" 2>&1 | Out-String
    Pop-Location
    $r.importtime = @($imp -split "`n" | ForEach-Object {
            $m = [regex]::Match($_, '^import time:\s+(\d+)\s+\|\s+(\d+)\s+\|\s+(.+)$')
            if ($m.Success) { [pscustomobject]@{ us = [int]$m.Groups[2].Value; mod = $m.Groups[3].Value.Trim() } }
        } | Sort-Object us -Descending | Select-Object -First 15)
} catch { $r.importtime = @() }
$r.tiempos = @{ python = [math]::Round($t0,1); servidor = [math]::Round($t1,1); whisper = [math]::Round($t2,1); audio = [math]::Round($t3,1) }
Anotar "el servidor importa en 12 s o menos" ($r.tiempos.servidor -le 12) ("python " + $r.tiempos.python + " s | servidor " + $r.tiempos.servidor + " s | whisper " + $r.tiempos.whisper + " s | audio " + $r.tiempos.audio + " s")

# ---------------------------------------------------------------- 16) rendimiento
# Numeros comparables, con mediana y rango (no promedios que escondan la dispersion).
$rend = @"
import io, json, math, os, statistics, struct, sys, time, wave
import httpx, psutil

APP_SRC = sys.argv[1]
BASE = "http://127.0.0.1:8001"   # el servidor local (la pagina es el 8000)
PROPIO = {"Origin": BASE}
os.chdir(APP_SRC)
sys.path.insert(0, APP_SRC)

def wav(seg=2.0, sr=16000, hz=300.0):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(b"".join(struct.pack("<h", int(9000 * math.sin(2 * math.pi * hz * i / sr)))
                               for i in range(int(sr * seg))))
    return b.getvalue()

def es_app(p, con_webview=False):
    try:
        n = (p.info.get("name") or "").lower()
        cmd = " ".join(p.info.get("cmdline") or []).lower()
    except Exception:
        return False
    if n in ("python.exe", "pythonw.exe"):
        return "ultron" in cmd or "aurora" in cmd or "serve" in cmd
    if con_webview and n.startswith(("msedgewebview2", "msedge")):
        return "aurora" in cmd or "ultron" in cmd or "localhost:8000" in cmd or "127.0.0.1:8000" in cmd
    return False

def mb(con_webview=False):
    total = 0.0
    for p in psutil.process_iter(["name", "cmdline", "memory_info"]):
        if not es_app(p, con_webview):
            continue
        info = p.info.get("memory_info")
        if info:
            total += info.rss / (1024 * 1024)
    return round(total, 1)

def cpu(seg=3.0):
    ps = [p for p in psutil.process_iter(["name", "cmdline"]) if es_app(p, True)]
    for p in ps:
        try:
            p.cpu_percent(None)
        except Exception:
            pass
    time.sleep(seg)
    total = 0.0
    for p in ps:
        try:
            total += p.cpu_percent(None)
        except Exception:
            pass
    return round(total, 1)

def mediana(xs):
    xs = [x for x in xs if isinstance(x, (int, float)) and x >= 0]
    if not xs:
        return None
    return round(statistics.median(xs), 2)

out = {}
# --- memoria en tres momentos
out["memoria_reposo"] = {"python": mb(), "webview": round(mb(True) - mb(), 1), "total": mb(True)}
out["cpu_reposo_pct"] = cpu(3)

# --- ordenes: 5 ordenes x 3 veces, de punta a punta
from ultron import aurora_ordenes
ORDENES = [
    "abre la calculadora",
    "minimiza la ventana",
    "crea una carpeta llamada rendimiento aurora",
    "crea un archivo llamado nota rendimiento",
    "busca en google aurora asistente",
]
tiempos = {}
for texto in ORDENES:
    xs = []
    for _ in range(3):
        t0 = time.perf_counter()
        try:
            aurora_ordenes.probar(texto)
        except Exception:
            pass
        xs.append(time.perf_counter() - t0)
    tiempos[texto] = {"mediana_s": mediana(xs), "min_s": round(min(xs), 2), "max_s": round(max(xs), 2)}
out["ordenes"] = tiempos
out["memoria_tras_ordenes"] = {"python": mb(), "webview": round(mb(True) - mb(), 1), "total": mb(True)}

# --- voz: transcripcion de un archivo fijo (en el runner no hay microfono)
voces = []
estado_voz = ""
for _ in range(3):
    try:
        t0 = time.perf_counter()
        r = httpx.post(BASE + "/v1/speech/transcribe", headers=PROPIO,
                       files={"file": ("prueba.wav", wav(), "audio/wav")}, timeout=300)
        dt = time.perf_counter() - t0
        estado_voz = r.status_code
        if r.status_code == 200:
            voces.append(dt)
    except Exception as e:
        estado_voz = "no llego: " + type(e).__name__
out["voz"] = {"estado": estado_voz, "mediana_s": mediana(voces),
              "min_s": round(min(voces), 2) if voces else None,
              "max_s": round(max(voces), 2) if voces else None,
              "nota": "archivo wav fijo de 2 s; en el runner no hay microfono"}
out["memoria_tras_voz"] = {"python": mb(), "webview": round(mb(True) - mb(), 1), "total": mb(True)}
out["cpu_tras_voz_pct"] = cpu(3)
out["nucleos"] = psutil.cpu_count(logical=True)
print("RENDIMIENTO=" + json.dumps(out))
"@
$archivoRend = Join-Path $env:TEMP "rendimiento.py"
[System.IO.File]::WriteAllText($archivoRend, $rend, (New-Object System.Text.UTF8Encoding($false)))
$salidaRend = & $py $archivoRend $src 2>&1 | Out-String
$r.rendimientoCrudo = $salidaRend.Trim()
$lineaRend = ($salidaRend -split "`n" | Where-Object { $_ -match "^RENDIMIENTO=" } | Select-Object -Last 1)
if ($lineaRend) {
    try { $r.rendimiento = ($lineaRend -replace "^RENDIMIENTO=", "") | ConvertFrom-Json } catch { $r.rendimiento = $null }
}
Anotar "rendimiento medido" ($null -ne $r.rendimiento) "ver bloque rendimiento"

# ---------------------------------------------------------------- 17) arranques x3
$arranques = @()
for ($i = 0; $i -lt 3; $i++) { $arranques += (MedirArranque ("arranque" + $i)) }
$r.arranques = $arranques
$r.charla_segundos = if ($null -ne $script:charlaSegundos) { $script:charlaSegundos } else { -1 }
$buenos = @($arranques | Where-Object { $_ -gt 0 })
$medArranque = if ($buenos.Count) { [math]::Round(($buenos | Sort-Object)[[int][math]::Floor($buenos.Count / 2)], 1) } else { -1 }
Anotar "arranques medidos (3 veces)" ($buenos.Count -ge 2) ("valores: " + ($arranques -join ", ") + " s | mediana: " + $medArranque + " s")

# ---------------------------------------------------------------- 18) caida del servidor x3
$vueltas = @()
for ($i = 0; $i -lt 3; $i++) {
    $c = Get-NetTCPConnection -LocalPort $puerto -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $c) { continue }
    Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
    $reloj = [Diagnostics.Stopwatch]::StartNew()
    while ($reloj.Elapsed.TotalSeconds -lt 120) {
        Start-Sleep -Seconds 2
        try {
            $ok = Invoke-WebRequest -Uri ("http://127.0.0.1:" + $puerto + "/v1/ultron/voice") -Headers @{ Origin = "http://127.0.0.1:8000" } -TimeoutSec 8 -ErrorAction Stop
            if ($ok.StatusCode -eq 200) { $vueltas += [math]::Round($reloj.Elapsed.TotalSeconds, 1); break }
        } catch { }
    }
}
$r.vueltasServidor = $vueltas
$medVuelta = if ($vueltas.Count) { [math]::Round(($vueltas | Sort-Object)[[int][math]::Floor($vueltas.Count / 2)], 1) } else { -1 }
Anotar "el servidor vuelve solo (3 veces)" ($vueltas.Count -ge 2) ("valores: " + ($vueltas -join ", ") + " s | mediana: " + $medVuelta + " s")

# ---------------------------------------------------------------- 19) se suelta lo que no se usa
# Manu pidio que los recursos se tomen solo cuando hacen falta. El motor de voz se suelta
# a los 5 minutos sin usarse; aca se espera 6 y se mira si la memoria bajo y si el
# registro lo dice.
$r.ocioso = @{}
$r.ocioso.antes_mb = 0
$r.ocioso.despues_mb = 0
$r.ocioso.soltado = $false
$medirOcioso = @"
import psutil
def mb():
    total = 0.0
    for p in psutil.process_iter(["name", "cmdline", "memory_info"]):
        n = (p.info.get("name") or "").lower()
        cmd = " ".join(p.info.get("cmdline") or []).lower()
        ok = (n in ("python.exe", "pythonw.exe") and ("ultron" in cmd or "aurora" in cmd or "serve" in cmd)) \
             or (n.startswith(("msedgewebview2", "msedge")) and ("aurora" in cmd or "ultron" in cmd or "8000" in cmd))
        if ok and p.info.get("memory_info"):
            total += p.info["memory_info"].rss / (1024 * 1024)
    return round(total, 1)
print("MB=" + str(mb()))
"@
$archivoOcioso = Join-Path $env:TEMP "ocioso.py"
[System.IO.File]::WriteAllText($archivoOcioso, $medirOcioso, (New-Object System.Text.UTF8Encoding($false)))
$lineaAntes = (& $py $archivoOcioso 2>&1 | Out-String)
$r.ocioso.antes_mb = [double]([regex]::Match($lineaAntes, "MB=([0-9.]+)").Groups[1].Value)
Start-Sleep -Seconds 360
$lineaDespues = (& $py $archivoOcioso 2>&1 | Out-String)
$r.ocioso.despues_mb = [double]([regex]::Match($lineaDespues, "MB=([0-9.]+)").Groups[1].Value)
$logAhora = @()
$logApp2 = Join-Path $env:USERPROFILE ".openjarvis\desktop.log"
if (Test-Path $logApp2) { $logAhora = @(Get-Content $logApp2 -Tail 200) }
$r.ocioso.soltado = [bool](@($logAhora | Select-String "solte el motor de voz").Count)
Anotar "la memoria baja despues de 6 minutos sin usar nada" (($r.ocioso.antes_mb -gt 0) -and ($r.ocioso.despues_mb -lt $r.ocioso.antes_mb)) ("antes: " + $r.ocioso.antes_mb + " MB | despues: " + $r.ocioso.despues_mb + " MB | el registro dice que solto: " + $r.ocioso.soltado)

$r | ConvertTo-Json -Depth 6 | Tee-Object -FilePath $Salida
Write-Host ("resultado escrito en " + $Salida)
