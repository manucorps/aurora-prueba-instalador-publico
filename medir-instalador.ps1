# Mide el instalador de Aurora en un Windows de verdad, sin mirarlo a ojo.
# Devuelve un JSON con: cuánto tarda en aparecer cada ventana, si tiene botón de minimizar,
# cuánto tarda en contestar (WM_NULL con tope), si se deja minimizar y restaurar, si la
# instalación termina, y -cuando no hay ventana de Aurora- qué ventanas hay en su lugar.
# Pensado para correr en un runner de Windows.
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
[DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowTextW(IntPtr hWnd, System.Text.StringBuilder s, int max);
[DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassNameW(IntPtr hWnd, System.Text.StringBuilder s, int max);
[DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
[DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
[DllImport("user32.dll")] public static extern int GetWindowLongW(IntPtr hWnd, int idx);
[DllImport("user32.dll")] public static extern IntPtr SendMessageTimeoutW(IntPtr hWnd, uint msg, IntPtr w, IntPtr l, uint flags, uint timeout, out IntPtr result);
[DllImport("user32.dll")] public static extern bool PostMessageW(IntPtr hWnd, uint msg, IntPtr w, IntPtr l);
'@

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public struct WinRect { public int Left; public int Top; public int Right; public int Bottom; }
public class FotoApi {
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out WinRect r);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint flags);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
}
'@

$WS_MINIMIZEBOX = 0x00020000
$WS_CAPTION = 0x00C00000
$WM_NULL = 0x0000
$WM_SYSCOMMAND = 0x0112
$SC_MINIMIZE = 0xF020
$SC_RESTORE = 0xF120
$SMTO_ABORTIFHUNG = 0x0002

function Info-Ventana($h) {
    $t = [System.Text.StringBuilder]::new(256)
    [Win.Api]::GetWindowTextW($h, $t, 256) | Out-Null
    $c = [System.Text.StringBuilder]::new(256)
    [Win.Api]::GetClassNameW($h, $c, 256) | Out-Null
    $pid2 = 0
    [Win.Api]::GetWindowThreadProcessId($h, [ref]$pid2) | Out-Null
    $nombre = "?"
    try { $nombre = (Get-Process -Id $pid2 -ErrorAction Stop).ProcessName } catch { $nombre = "?" }
    $titulo = $t.ToString()
    if ($titulo.Length -gt 60) { $titulo = $titulo.Substring(0, 60) }
    [pscustomobject]@{
        H = $h
        Titulo = $titulo
        Clase = $c.ToString()
        Proceso = $nombre
        ProcesoId = $pid2
        Visible = [Win.Api]::IsWindowVisible($h)
        Estilo = [Win.Api]::GetWindowLongW($h, -16)
        EsHija = (([Win.Api]::GetWindowLongW($h, -20) -band 0x40000000) -ne 0)
    }
}

function Ventanas-Aurora {
    # La ventana de verdad del instalador. El cartel del lanzador también dice "Instalando",
    # pero se cierra enseguida; por eso primero va la que se llama exactamente "Aurora".
    $lista = New-Object System.Collections.ArrayList
    $cb = [Win.Api+EnumProc] {
        param($h, $l)
        if ([Win.Api]::IsWindowVisible($h)) {
            $i = Info-Ventana $h
            if (-not $i.EsHija -and ($i.Estilo -band 0x10000000) -and ($i.Titulo -match "aurora|instalando")) {
                [void]$lista.Add($i)
            }
        }
        return $true
    }
    [Win.Api]::EnumWindows($cb, [IntPtr]::Zero) | Out-Null
    $ordenada = $lista | Sort-Object @{ Expression = { if ($_.Titulo -match "^Aurora$") { 0 } else { 1 } } }
    return @($ordenada)
}

function Ventanas-De($procesoId) {
    $lista = New-Object System.Collections.ArrayList
    $cb = [Win.Api+EnumProc] {
        param($h, $l)
        $i = Info-Ventana $h
        if ($i.ProcesoId -eq $procesoId -and $i.Visible -and $i.Titulo.Length -gt 0) { [void]$lista.Add($i) }
        return $true
    }
    [Win.Api]::EnumWindows($cb, [IntPtr]::Zero) | Out-Null
    return @($lista)
}

function Ventanas-DelArbol($raiz) {
    # Todas las ventanas (aunque estén ocultas) de los procesos del instalador y sus hijos.
    # Sirve para saber si la ventana existe pero está escondida, que fue el problema del 27 dic.
    $pids = New-Object System.Collections.ArrayList
    [void]$pids.Add($raiz)
    try {
        $todos = Get-CimInstance Win32_Process -ErrorAction Stop | Select-Object ProcessId, ParentProcessId, Name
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
    $lista = New-Object System.Collections.ArrayList
    $cb = [Win.Api+EnumProc] {
        param($h, $l)
        $i = Info-Ventana $h
        if (($pids -contains $i.ProcesoId) -and (-not $i.EsHija) -and $i.Titulo.Length -gt 0) { [void]$lista.Add($i) }
        return $true
    }
    [Win.Api]::EnumWindows($cb, [IntPtr]::Zero) | Out-Null
    return @($lista)
}

function Foto($h, $ruta) {
    # Una foto de la ventana: lo que ve el usuario, no lo que creemos que ve.
    try {
        Add-Type -AssemblyName System.Drawing
        $r = New-Object WinRect
        [FotoApi]::GetWindowRect($h, [ref]$r) | Out-Null
        $ancho = $r.Right - $r.Left
        $alto = $r.Bottom - $r.Top
        if ($ancho -le 0 -or $alto -le 0) { return $false }
        $bmp = New-Object System.Drawing.Bitmap($ancho, $alto)
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $hdc = $g.GetHdc()
        $ok = [FotoApi]::PrintWindow($h, $hdc, 2)
        $g.ReleaseHdc($hdc)
        $g.Dispose()
        $bmp.Save($ruta, [System.Drawing.Imaging.ImageFormat]::Png)
        $bmp.Dispose()
        return [bool]$ok
    } catch { return $false }
}

function Carteles($raiz) {
    # Carteles de Windows (MessageBox y compania) del instalador y sus hijos. En el runner
    # no hay nadie que los cierre: si el instalador se detiene a preguntar algo, la corrida
    # se queda esperando para siempre y sin esto no se sabe por que (29 dic 2026).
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
    $lista = New-Object System.Collections.ArrayList
    $cb = [Win.Api+EnumProc] {
        param($h, $l)
        $i = Info-Ventana $h
        if (($pids -contains $i.ProcesoId) -and $i.Visible -and $i.Clase -eq "#32770") { [void]$lista.Add($i) }
        return $true
    }
    [Win.Api]::EnumWindows($cb, [IntPtr]::Zero) | Out-Null
    return @($lista)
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
    exe_bytes = -1
    exe_sha256 = ""

    empezo = (Get-Date).ToString("o")
    segundos_hasta_ventana = -1
    titulo = ""
    segundos_hasta_ventana_aurora = -1
    titulo_aurora = ""
    tiene_minimizar = $false
    tiene_barra_titulo = $false
    latencias_ms = @()
    arbol = @()
    fotos = @()
    carteles = @()
    fase = @{ archivo = ""; lineas = 0; pasos = @(); retrocesos = @(); bajando_despues_de_armando = $false }
    se_minimiza = $false
    se_minimiza_por_posicion = $false
    rect_minimizada = ""
    se_restaura = $false
    se_restaura_por_posicion = $false
    rect_restaurada = ""
    responde_despues = -9
    linea = @()
    termino = $false
    codigo_salida = -1
    segundos_totales = -1
}

# Huella del archivo que se mide: asi la medicion dice QUE archivo midio y no hay que
# creerle a nadie de palabra (29 dic 2026).
try {
    $info = Get-Item $Exe -ErrorAction Stop
    $medicion.exe_bytes = [int64]$info.Length
    $medicion.exe_sha256 = (Get-FileHash -Path $Exe -Algorithm SHA256 -ErrorAction Stop).Hash.ToLower()
} catch { }

$reloj = [Diagnostics.Stopwatch]::StartNew()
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

$puntos = 1, 5, 15, 20, 30, 40, 60, 90, 120
$yaAviso = @{}
$ultimaMuestra = -1
foreach ($espera in $puntos) {
    while ($reloj.Elapsed.TotalSeconds -lt $espera) {
        # Inventario segundo por segundo de los primeros 25 s: asi se ve EXACTO cuando se
        # cierra el cartel del lanzador y cuando aparece la ventana del instalador, sin
        # deducirlo de los puntos sueltos (29 dic 2026).
        $seg = [int][math]::Floor($reloj.Elapsed.TotalSeconds)
        if ($seg -le 25 -and $seg -ne $ultimaMuestra) {
            $ultimaMuestra = $seg
            $arbolSeg = @(Ventanas-DelArbol $p.Id)
            $medicion.linea += [pscustomobject]@{
                s = $seg
                ventanas = @($arbolSeg | ForEach-Object { [pscustomobject]@{ titulo = $_.Titulo; proceso = $_.Proceso; visible = $_.Visible } })
            }
        }
        Start-Sleep -Milliseconds 200
    }
    $viva = @(Ventanas-Aurora) | Select-Object -First 1
    if (-not $viva) {
        $medicion.latencias_ms += [pscustomobject]@{ a_los_s = $espera; ms = -2; nota = "no hay ventana de Aurora en ese momento" }
        $arbol = @(Ventanas-DelArbol $p.Id)
        $medicion.arbol += [pscustomobject]@{
            a_los_s = $espera
            ventanas = @($arbol | ForEach-Object { [pscustomobject]@{ titulo = $_.Titulo; proceso = $_.Proceso; visible = $_.Visible; clase = $_.Clase } })
        }
        continue
    }
    if ($medicion.segundos_hasta_ventana_aurora -lt 0) {
        $medicion.segundos_hasta_ventana_aurora = [math]::Round($reloj.Elapsed.TotalSeconds, 1)
        $medicion.titulo_aurora = $viva.Titulo
        $estilo = $viva.Estilo
        $medicion.tiene_minimizar = (($estilo -band $WS_MINIMIZEBOX) -ne 0)
        $medicion.tiene_barra_titulo = (($estilo -band $WS_CAPTION) -eq $WS_CAPTION)
    }
    $ventana = $viva
    $medicion.latencias_ms += [pscustomobject]@{ a_los_s = $espera; ms = (Latencia $viva.H); titulo = $viva.Titulo }
    if ($espera -eq 20 -or $espera -eq 60 -or $espera -eq 120) {
        $foto = Join-Path (Split-Path -Parent $Salida) ("foto-" + $espera + "s.png")
        $bien = Foto $viva.H $foto
        $medicion.fotos += [pscustomobject]@{ a_los_s = $espera; archivo = (Split-Path -Leaf $foto); salio = $bien }
    }
}

$viva = @(Ventanas-Aurora) | Select-Object -First 1
if ($viva) { $ventana = $viva }
if ($ventana) {
    $medicion.titulo = $ventana.Titulo
    $estilo = $ventana.Estilo
    if (-not $medicion.tiene_minimizar) {
        $medicion.tiene_minimizar = (($estilo -band $WS_MINIMIZEBOX) -ne 0)
        $medicion.tiene_barra_titulo = (($estilo -band $WS_CAPTION) -eq $WS_CAPTION)
    }
    # Minimizar por la via directa (ShowWindow), que no depende del bucle de mensajes de la
    # aplicacion, y comprobarlo por DOS caminos independientes: IsIconic y la posicion de la
    # ventana (una ventana minimizada se va a -32000). Con un solo camino no se puede afirmar
    # nada: el 29 dic 2026 el mismo instalador "se minimizaba" en una corrida y no en otra.
    [void][FotoApi]::ShowWindow($ventana.H, 6)   # SW_MINIMIZE
    Start-Sleep -Milliseconds 900
    $medicion.se_minimiza = [Win.Api]::IsIconic($ventana.H)
    $r1 = New-Object WinRect
    [void][FotoApi]::GetWindowRect($ventana.H, [ref]$r1)
    $medicion.se_minimiza_por_posicion = ($r1.Left -le -30000)
    $medicion.rect_minimizada = ("" + $r1.Left + "," + $r1.Top)
    [void][FotoApi]::ShowWindow($ventana.H, 9)   # SW_RESTORE
    Start-Sleep -Milliseconds 900
    $medicion.se_restaura = (-not [Win.Api]::IsIconic($ventana.H))
    $r2 = New-Object WinRect
    [void][FotoApi]::GetWindowRect($ventana.H, [ref]$r2)
    $medicion.se_restaura_por_posicion = ($r2.Left -gt -30000)
    $medicion.rect_restaurada = ("" + $r2.Left + "," + $r2.Top + "," + $r2.Right + "," + $r2.Bottom)
    $medicion.responde_despues = (Latencia $ventana.H)
    Foto $ventana.H (Join-Path (Split-Path -Parent $Salida) "despues-de-restaurar.png") | Out-Null
}

# Se espera a que termine sola, con tope. Mientras espera, vigila si aparecio un cartel:
# un cartel abierto en el runner es una corrida que no termina nunca.
$ultimoChequeo = 0
while (-not $p.HasExited -and $reloj.Elapsed.TotalSeconds -lt $Segundos) {
    $ahora = [Environment]::TickCount
    if (($ahora - $ultimoChequeo) -gt 2000) {
        $ultimoChequeo = $ahora
        $car = @(Carteles $p.Id)
        foreach ($c in $car) {
            $ya = $false
            foreach ($v in $medicion.carteles) { if ($v.titulo -eq $c.Titulo) { $ya = $true } }
            if (-not $ya) {
                $seg = [math]::Round($reloj.Elapsed.TotalSeconds, 1)
                $medicion.carteles += [pscustomobject]@{ a_los_s = $seg; titulo = $c.Titulo; proceso = $c.Proceso }
                $foto = Join-Path (Split-Path -Parent $Salida) ("cartel-" + [int]$seg + "s.png")
                Foto $c.H $foto | Out-Null
            }
        }
    }
    Start-Sleep -Milliseconds 500
}
$medicion.termino = $p.HasExited
if ($p.HasExited) { $medicion.codigo_salida = $p.ExitCode }
$medicion.segundos_totales = [math]::Round($reloj.Elapsed.TotalSeconds, 1)

# El texto de la pantalla no puede retroceder: se lee el registro del instalador y se
# revisa el orden de los "Paso N de 5" y que no vuelva a decir "bajando" despues de "armando".
$logInst = Join-Path $env:LOCALAPPDATA "Aurora\instalacion.log"
$medicion.fase.archivo = $logInst
if (Test-Path $logInst) {
    $lineasLog = @(Get-Content $logInst -ErrorAction SilentlyContinue)
    $medicion.fase.lineas = $lineasLog.Count
    $pasoMax = 0
    $yaArmando = $false
    foreach ($l in $lineasLog) {
        if ($l -match "pantalla:\s*Paso (\d) de (\d)") {
            $n = [int]$matches[1]
            $medicion.fase.pasos += [pscustomobject]@{ paso = $n; linea = $l }
            if ($n -lt $pasoMax) { $medicion.fase.retrocesos += $l }
            if ($n -gt $pasoMax) { $pasoMax = $n }
            # Solo dentro del paso 3: el paso 4 dice "bajando la voz" y no es un retroceso.
            if ($n -eq 3) {
                if ($l -match "armando") { $yaArmando = $true }
                elseif ($yaArmando -and $l -match "bajando las piezas") { $medicion.fase.bajando_despues_de_armando = $true }
            }
        }
    }
}

$medicion | ConvertTo-Json -Depth 6 | Tee-Object -FilePath $Salida
