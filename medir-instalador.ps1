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

function Ventanas-Aurora {
    # Las ventanas visibles del escritorio cuyo titulo habla de Aurora.
    # El lanzador abre un cartel ("Instalando Aurora") y lo cierra enseguida; despues la
    # ventana de verdad es la de PowerShell, titulada "Aurora". Antes se tomaba la primera
    # ventana del proceso y se medía el cartel, que ya no existía: eso daba -1 en las
    # mediciones siguientes y parecía un cuelgue (29 dic 2026).
    $lista = New-Object System.Collections.ArrayList
    $cb = [Win.Api+EnumProc] {
        param($h, $l)
        if ([Win.Api]::IsWindowVisible($h)) {
            $t = New-Object System.Text.StringBuilder 256
            [Win.Api]::GetWindowTextW($h, $t, 256) | Out-Null
            $titulo = $t.ToString()
            if ($titulo -match "aurora|instalando") {
                $estilo = [Win.Api]::GetWindowLongW($h, -16)
                $esHija = ([Win.Api]::GetWindowLongW($h, -20) -band 0x40000000) -ne 0
                if (-not $esHija -and (($estilo -band 0x10000000) -ne 0)) {   # WS_VISIBLE
                    [void]$lista.Add([pscustomobject]@{ H = $h; Titulo = $titulo; Estilo = $estilo })
                }
            }
        }
        return $true
    }
    [Win.Api]::EnumWindows($cb, [IntPtr]::Zero) | Out-Null
    # primero la ventana del instalador ("Aurora"), despues el cartel del lanzador
    $ordenada = $lista | Sort-Object @{ Expression = { if ($_.Titulo -match "^Aurora$") { 0 } else { 1 } } }
    return @($ordenada)
}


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
    segundos_totales = -1
}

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

if ($ventana) {
    $estilo = [Win.Api]::GetWindowLongW($ventana.H, -16)   # GWL_STYLE
    $medicion.tiene_minimizar = (($estilo -band $WS_MINIMIZEBOX) -ne 0)
    $medicion.tiene_barra_titulo = (($estilo -band $WS_CAPTION) -eq $WS_CAPTION)

    # Late en varios momentos de la instalación: al segundo, a los 5 s, a los 15 s y a los 30 s.
    foreach ($espera in 1, 5, 15, 30) {
        while ($reloj.Elapsed.TotalSeconds -lt $espera) { Start-Sleep -Milliseconds 200 }
        # Se vuelve a buscar: el cartel del lanzador se cierra y la ventana buena es otra.
        $viva = @(Ventanas-Aurora) | Select-Object -First 1
        if (-not $viva) {
            $medicion.latencias_ms += [pscustomobject]@{ a_los_s = $espera; ms = -2; nota = "no hay ventana de Aurora en ese momento" }
            continue
        }
        $ventana = $viva
        $medicion.latencias_ms += [pscustomobject]@{ a_los_s = $espera; ms = (Latencia $viva.H); titulo = $viva.Titulo }
    }

    $viva = @(Ventanas-Aurora) | Select-Object -First 1
    if ($viva) { $ventana = $viva }
    $medicion.titulo = $ventana.Titulo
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
if ($p.HasExited) { $medicion.codigo_salida = $p.ExitCode }
$medicion.segundos_totales = [math]::Round($reloj.Elapsed.TotalSeconds, 1)

$medicion | ConvertTo-Json -Depth 4 | Tee-Object -FilePath $Salida
