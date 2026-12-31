# Mide el instalador de Aurora en un Windows de verdad, sin mirarlo a ojo.
# Devuelve un JSON con: cuánto tarda en aparecer la ventana, si tiene botón de minimizar,
# cuánto tarda en contestar (WM_NULL con tope), si se deja minimizar y restaurar, y si la
# instalación termina. Pensado para correr en un runner de Windows.
#
# Uso:  pwsh -File medir-instalador.ps1 -Exe "C:\ruta\AURORA-SETUP.exe" -Segundos 900

param(
    [Parameter(Mandatory = $true)][string]$Exe,
    [int]$Segundos = 900,
    [string]$Salida = "medicion.json"
)

$ErrorActionPreference = "Stop"

Add-Type -Namespace Win -Name Api -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc lpEnumFunc, IntPtr lParam);
public delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);
[DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
[DllImport("user32.dll")] public static extern int GetWindowTextW(IntPtr hWnd, System.Text.StringBuilder s, int max);
[DllImport("user32.dll")] public static extern int GetClassNameW(IntPtr hWnd, System.Text.StringBuilder s, int max);
[DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
[DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
[DllImport("user32.dll")] public static extern int GetWindowLongW(IntPtr hWnd, int idx);
[DllImport("user32.dll")] public static extern IntPtr SendMessageTimeoutW(IntPtr hWnd, uint msg, IntPtr w, IntPtr l, uint flags, uint timeout, out IntPtr result);
[DllImport("user32.dll")] public static extern bool PostMessageW(IntPtr hWnd, uint msg, IntPtr w, IntPtr l);
'@

$WS_MINIMIZEBOX = 0x00020000
$WS_CAPTION = 0x00C00000
$WM_NULL = 0x0000
$WM_SYSCOMMAND = 0x0112
$SC_MINIMIZE = 0xF020
$SC_RESTORE = 0xF120
$SMTO_ABORTIFHUNG = 0x0002

function Ventanas-De($procesoId) {
    $lista = New-Object System.Collections.ArrayList
    $cb = [Win.Api+EnumProc] {
        param($h, $l)
        $pid2 = 0
        [Win.Api]::GetWindowThreadProcessId($h, [ref]$pid2) | Out-Null
        if ($pid2 -eq $procesoId -and [Win.Api]::IsWindowVisible($h)) {
            $t = New-Object System.Text.StringBuilder 256
            [Win.Api]::GetWindowTextW($h, $t, 256) | Out-Null
            if ($t.Length -gt 0) { [void]$lista.Add([pscustomobject]@{ H = $h; Titulo = $t.ToString() }) }
        }
        return $true
    }
    [Win.Api]::EnumWindows($cb, [IntPtr]::Zero) | Out-Null
    return $lista
}

function Latencia($h) {
    $r = [IntPtr]::Zero
    $t0 = [Diagnostics.Stopwatch]::StartNew()
    $ok = [Win.Api]::SendMessageTimeoutW($h, $WM_NULL, [IntPtr]::Zero, [IntPtr]::Zero, $SMTO_ABORTIFHUNG, 5000, [ref]$r)
    $t0.Stop()
    if ($ok -eq [IntPtr]::Zero) { return -1 }   # no contestó en 5 s: colgada
    return [int]$t0.ElapsedMilliseconds
}

$medicion = [ordered]@{
    exe = $Exe
    empezo = (Get-Date).ToString("o")
    segundos_hasta_ventana = -1
    titulo = ""
    tiene_minimizar = $false
    tiene_barra_titulo = $false
    latencias_ms = @()
    se_minimiza = $false
    se_restaura = $false
    termino = $false
    codigo_salida = -1
    clave_rechazada_sale_con_4 = $false
    segundos_totales = -1
}

$reloj = [Diagnostics.Stopwatch]::StartNew()
# Clave de mentira, para que el instalador no se quede esperando a que alguien escriba:
# Google la rechaza y el instalador tiene que cerrarse con codigo 4. No es una clave real.
$env:ULTRON_CLAVE_PRUEBA = "AIzaSyCLAVE-DE-PRUEBA-QUE-GOOGLE-RECHAZA"
$p = Start-Process -FilePath $Exe -PassThru
$ventana = $null
while ($reloj.Elapsed.TotalSeconds -lt 60 -and -not $ventana) {
    Start-Sleep -Milliseconds 250
    $v = Ventanas-De $p.Id | Select-Object -First 1
    if ($v) {
        $ventana = $v
        $medicion.segundos_hasta_ventana = [math]::Round($reloj.Elapsed.TotalSeconds, 2)
        $medicion.titulo = $v.Titulo
    }
}

if ($ventana) {
    $estilo = [Win.Api]::GetWindowLongW($ventana.H, -16)   # GWL_STYLE
    $medicion.tiene_minimizar = (($estilo -band $WS_MINIMIZEBOX) -ne 0)
    $medicion.tiene_barra_titulo = (($estilo -band $WS_CAPTION) -eq $WS_CAPTION)

    # Late en varios momentos de la instalación: al segundo, a los 5 s, a los 15 s y a los 30 s.
    foreach ($espera in 1, 5, 15, 30) {
        while ($reloj.Elapsed.TotalSeconds -lt $espera) { Start-Sleep -Milliseconds 200 }
        $medicion.latencias_ms += [pscustomobject]@{ a_los_s = $espera; ms = (Latencia $ventana.H) }
    }

    [Win.Api]::PostMessageW($ventana.H, $WM_SYSCOMMAND, [IntPtr]$SC_MINIMIZE, [IntPtr]::Zero) | Out-Null
    Start-Sleep -Milliseconds 800
    $medicion.se_minimiza = [Win.Api]::IsIconic($ventana.H)
    [Win.Api]::PostMessageW($ventana.H, $WM_SYSCOMMAND, [IntPtr]$SC_RESTORE, [IntPtr]::Zero) | Out-Null
    Start-Sleep -Milliseconds 800
    $medicion.se_restaura = (-not [Win.Api]::IsIconic($ventana.H))
}

# Se espera a que termine sola, con tope.
while (-not $p.HasExited -and $reloj.Elapsed.TotalSeconds -lt $Segundos) { Start-Sleep -Milliseconds 500 }
$medicion.termino = $p.HasExited
if ($p.HasExited) {
    $medicion.codigo_salida = $p.ExitCode
    # La clave de prueba la rechaza Google: el instalador tiene que salir con 4, no con 3.
    $medicion.clave_rechazada_sale_con_4 = ($p.ExitCode -eq 4)
}
$medicion.segundos_totales = [math]::Round($reloj.Elapsed.TotalSeconds, 1)

# --- Si lo que se instaló es Open Ultron, comprobar lo que Manu va a ver: que abra, que el
# servidor conteste y que la página cargue. Aurora no cambia: esto solo corre cuando existe
# la carpeta de Open Ultron.
$ou = Join-Path $env:LOCALAPPDATA "OpenUltron"
if (Test-Path $ou) {
    # Si el instalador se cerro por la clave, se abre la app igual: hay que ver que dice
    # sin clave (mensaje claro), no que se quede en blanco.
    if ($medicion.codigo_salida -eq 4) {
        $pw = Join-Path $ou "pythonw.exe"
        if (Test-Path $pw) {
            try {
                Start-Process -FilePath $pw -ArgumentList "-m", "ultron.launcher" -WorkingDirectory $ou
                $ultron_arrancada = $true
            } catch { $ultron_arrancada = $false }
        }
    }
    # Rastro de Ollama o del modelo local: no tiene que quedar ninguno.
    $ollamaDir = Join-Path $env:LOCALAPPDATA "Programs\Ollama"
    $ollamaProcs = @(Get-CimInstance Win32_Process -Filter "Name='ollama.exe'" -ErrorAction SilentlyContinue).Count
    $clavesEnv = Join-Path $env:USERPROFILE ".openjarvis\cloud-keys.env"
    $lineasClave = @()
    if (Test-Path $clavesEnv) { $lineasClave = @(Get-Content $clavesEnv | Where-Object { $_ -match "=" } | ForEach-Object { ($_ -split "=")[0] }) }
    $ultron = [ordered]@{
        ollama_carpeta = (Test-Path $ollamaDir)
        ollama_procesos = $ollamaProcs
        claves_guardadas = $lineasClave
        carpeta = $ou
        proceso_abierto = $false
        segundos_hasta_proceso = -1
        servidor_contesta = $false
        segundos_hasta_servidor = -1
        estado_http = -1
        frases_aprobacion = ""
        ingles_que_quedan = @()
        pagina_carga = $false
        bytes_pagina = 0
        tiene_root = $false
        pagina_en_espanol = $false
        error = ""
        puerto = 0
    }
    $relojU = [Diagnostics.Stopwatch]::StartNew()
    while ($relojU.Elapsed.TotalSeconds -lt 180) {
        $procs = @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -and $_.CommandLine -like "*OpenUltron*" })
        if ($procs.Count -gt 0) {
            $ultron.proceso_abierto = $true
            $ultron.segundos_hasta_proceso = [math]::Round($relojU.Elapsed.TotalSeconds, 1)
            break
        }
        Start-Sleep -Milliseconds 500
    }
    # El lanzador mueve el puerto si otro programa tiene el 8000: se prueban los primeros.
    $puertos = @(8000, 8001, 8002, 8003)
    while ($relojU.Elapsed.TotalSeconds -lt 300) {
        foreach ($puerto in $puertos) {
            try {
                $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$puerto/" -UseBasicParsing -TimeoutSec 5
                $texto = [string]$resp.Content
                $ultron.servidor_contesta = $true
                $ultron.segundos_hasta_servidor = [math]::Round($relojU.Elapsed.TotalSeconds, 1)
                $ultron.estado_http = [int]$resp.StatusCode
                $ultron.bytes_pagina = $texto.Length
                $ultron.tiene_root = ($texto -match 'id="root"')
                # La página que sirve el instalador tiene que estar en español.
                $ultron.pagina_en_espanol = ($texto -match 'Ajustes|Soy Ultron|Cerebro')
                $ultron.pagina_carga = ($resp.StatusCode -eq 200 -and $texto.Length -gt 500)
                $ultron.puerto = $puerto
                break
            } catch {
                $ultron.error = $_.Exception.Message
            }
        }
        if ($ultron.servidor_contesta) { break }
        Start-Sleep -Seconds 3
    }
    # Una foto DE LA PAGINA, no del escritorio: Edge en modo headless dibuja la app y la
    # guarda en un PNG. Abrir el navegador normal en una maquina nueva muestra la pantalla
    # de bienvenida de Edge y no la app, que fue lo que salio la primera vez.
    if ($ultron.servidor_contesta -and $ultron.puerto -gt 0) {
        $edge = @(
            "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            "C:\Program Files\Microsoft\Edge\Application\msedge.exe"
        ) | Where-Object { Test-Path $_ } | Select-Object -First 1
        if ($edge) {
            $png = Join-Path $env:RUNNER_TEMP "pagina.png"
            if (-not $env:RUNNER_TEMP) { $png = Join-Path $env:TEMP "pagina.png" }
            try {
                & $edge --headless=new --disable-gpu --hide-scrollbars --window-size=1280,900 `
                    --virtual-time-budget=9000 --screenshot="$png" "http://127.0.0.1:$($ultron.puerto)/" 2>$null | Out-Null
                Start-Sleep -Seconds 2
                if (Test-Path $png) {
                    $b64p = [Convert]::ToBase64String([IO.File]::ReadAllBytes($png))
                    if ($b64p.Length -lt 1200000) { $ultron['pagina_png_base64'] = $b64p }
                    $ultron['pagina_png_bytes'] = (Get-Item $png).Length
                }
            } catch { $ultron['pagina_error'] = $_.Exception.Message }
        } else { $ultron['pagina_error'] = 'no encontre Edge' }
    }
    # Una foto de la pantalla, para ver con los ojos lo que ve Manu (no solo el texto del HTML).
    try {
        Add-Type -AssemblyName System.Windows.Forms, System.Drawing
        $pantalla = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
        $bmp = New-Object System.Drawing.Bitmap $pantalla.Width, $pantalla.Height
        $grafico = [System.Drawing.Graphics]::FromImage($bmp)
        $grafico.CopyFromScreen($pantalla.X, $pantalla.Y, 0, 0, $bmp.Size)
        $ms = New-Object System.IO.MemoryStream
        $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Jpeg)
        $b64 = [Convert]::ToBase64String($ms.ToArray())
        if ($b64.Length -lt 900000) { $ultron['captura_jpeg_base64'] = $b64 }
        $grafico.Dispose(); $bmp.Dispose(); $ms.Dispose()
    } catch {
        $ultron['captura_error'] = $_.Exception.Message
    }
    # Conversar de verdad: se le manda una pregunta al mismo camino que usa la voz
    # (/v1/ultron/reply) y se guarda lo que contesta.
    if ($ultron.servidor_contesta -and $ultron.puerto -gt 0) {
        $base = "http://127.0.0.1:$($ultron.puerto)"
        try {
            $cuerpo = '{"messages":[{"role":"user","content":"Hola, contestame en una sola frase corta: como te llamas?"}]}'
            $r = Invoke-RestMethod -Uri "$base/v1/ultron/reply" -Method Post -ContentType "application/json" -Body $cuerpo -TimeoutSec 300
            $ultron['charla_respuesta'] = [string]$r.text
            $ultron['charla_ok'] = (([string]$r.text).Length -gt 3)
        } catch {
            $ultron['charla_error'] = $_.Exception.Message
            # En PowerShell 5.1 el cuerpo del error queda en ErrorDetails: es el texto
            # exacto que la app le muestra al usuario.
            try { if ($_.ErrorDetails -and $_.ErrorDetails.Message) { $ultron['charla_detalle'] = $_.ErrorDetails.Message } } catch { }
        }
        try {
            $br = Invoke-RestMethod -Uri "$base/v1/ultron/brain" -TimeoutSec 30
            $ultron['cerebro'] = ($br | ConvertTo-Json -Depth 3 -Compress)
        } catch { $ultron['cerebro_error'] = $_.Exception.Message }
        try {
            $antes = @(Get-Process notepad -ErrorAction SilentlyContinue).Count
            $cuerpo2 = '{"messages":[{"role":"user","content":"Abre el Bloc de notas."}]}'
            $r2 = Invoke-RestMethod -Uri "$base/v1/ultron/reply" -Method Post -ContentType "application/json" -Body $cuerpo2 -TimeoutSec 300
            $ultron['orden_respuesta'] = [string]$r2.text
            Start-Sleep -Seconds 8
            $ultron['orden_notepad_abierto'] = (@(Get-Process notepad -ErrorAction SilentlyContinue).Count -gt $antes)
        } catch { $ultron['orden_error'] = $_.Exception.Message }
    }
    $cfg = Join-Path $env:USERPROFILE ".openjarvis"
    foreach ($nombre in @("desktop.log", "desktop-services.log")) {
        $f = Join-Path $cfg $nombre
        if (Test-Path $f) { $ultron[$nombre] = @(Get-Content $f -Tail 200 -ErrorAction SilentlyContinue) }
    }
    $log = Join-Path $ou "instalacion.log"
    if (Test-Path $log) { $ultron['log'] = @(Get-Content $log -Tail 400 -ErrorAction SilentlyContinue) }
    # Lo que el producto instalado dice de verdad: la lista de frases de aprobacion del
    # paquete espanol y si quedo algun mensaje en ingles en el cerebro.
    $esPack = Get-ChildItem -Path $ou -Filter "es.json" -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match "languages" } | Select-Object -First 1
    if ($esPack) {
        try {
            $pack = Get-Content $esPack.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
            $ultron['frases_aprobacion'] = [string]$pack.yes
        } catch { $ultron['frases_aprobacion'] = "no se pudo leer es.json" }
    }
    $marcas = @("I can't reach", "My offline model", "Ollama isn", "AI brain", "My AI provider",
        "Check your internet", "didn't accept the key", "usage limit", "overloaded right now",
        "The Ultron server", "OmniRoute didn't", "Sorry, something went wrong")
    $quedan = @()
    foreach ($py in @("ultron_brain.py", "ultron_desktop.py")) {
        $f = Get-ChildItem -Path $ou -Filter $py -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($f) {
            $texto = Get-Content $f.FullName -Raw -Encoding UTF8
            foreach ($m in $marcas) { if ($texto.Contains($m)) { $quedan += "$py : $m" } }
        }
    }
    $ultron['ingles_que_quedan'] = @($quedan)
    $medicion['ultron'] = $ultron
}

$medicion | ConvertTo-Json -Depth 6 | Tee-Object -FilePath $Salida
