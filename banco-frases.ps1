# Corre el banco de frases con el Python de la app instalada, en Windows de verdad.
# El banco: frases escritas como Manu habla. Se cuentan aciertos, "no entiende" y "entiende mal".
param(
    [string]$Base = "$env:LOCALAPPDATA\Aurora",
    [string]$Salida = "banco-frases.txt"
)
$py = Join-Path $Base "python.exe"
if (-not (Test-Path $py)) { "MAL: no encuentro el python de la app en $py"; exit 1 }
$programa = Join-Path $env:TEMP "banco_aurora.py"
$codigo = @'
BANCO1 = [
    ('abre la calculadora', 'abrir_programa', 'calculadora'),
    ('ábreme la calculadora pues', 'abrir_programa', 'calculadora'),
    ('abre la calculadora porfa', 'abrir_programa', 'calculadora'),
    ('abreme el bloc de notas', 'abrir_programa', 'notepad'),
    ('abre word', 'abrir_programa', 'winword'),
    ('abre el chrome', 'abrir_programa', 'chrome'),
    ('cierra esa vaina', 'cerrar_ventana', None),
    ('cierra eso', 'cerrar_ventana', None),
    ('quita esa ventana', 'cerrar_ventana', None),
    ('quítame esta ventana de encima', 'cerrar_ventana', None),
    ('minimiza la ventana', 'minimizar_ventana', None),
    ('achica esto', 'minimizar_ventana', None),
    ('minimizame esta ventana', 'minimizar_ventana', None),
    ('hazme una carpeta que se llame proyectos', 'crear_carpeta', 'proyectos'),
    ('crea una carpeta llamada fotos', 'crear_carpeta', 'fotos'),
    ('hazme una carpeta en el escritorio que se llame pruebas', 'crear_carpeta', 'pruebas'),
    ('crea un archivo que se llame notas', 'crear_archivo', 'notas'),
    ('hazme un documento llamado tareas', 'crear_archivo', 'tareas'),
    ('búscame en internet recetas de arepas', 'abrir_pestana', None),
    ('busca en google el clima de hoy', 'abrir_pestana', None),
    ('googlea noticias de colombia', 'abrir_pestana', None),
    ('búscame en internet cómo hacer arepas', 'abrir_pestana', None),
    ('búscame el archivo informe', 'buscar_archivos', 'informe'),
    ('dónde está el archivo contrato', 'buscar_archivos', 'contrato'),
    ('busca el pdf de la factura', 'buscar_archivos', 'factura'),
    ('tómame una captura', 'captura', None),
    ('saca un pantallazo', 'captura', None),
    ('pon música', 'pon_musica', None),
    ('ponme música', 'pon_musica', None),
    ('qué hora es', 'la_hora', None),
    ('muéstrame la hora', 'la_hora', None),
    ('qué día es hoy', 'la_fecha', None),
    ('borra el archivo prueba', 'borrar', 'prueba'),
    ('manda esto a la papelera', 'aclarar', None),
    ('abre la carpeta descargas', 'abrir_carpeta', 'descargas'),
    ('sube el volumen', 'volumen', None),
    ('baja el volumen', 'volumen', None),
    ('bloquea la compu', 'bloquear_compu', None),
    ('apaga la compu', 'apagar_compu', None),
    ('anota comprar leche', 'anotar', 'comprar leche'),
    ('léeme las notas', 'leer_notas', None),
    ('trae la ventana de chrome', 'traer_ventana', 'chrome'),
    ('cierra el chrome', 'cerrar_programa', 'chrome'),
    ('cuánto espacio libre hay', 'espacio_libre', None),
    ('abre youtube', 'abrir_pestana', None),
    ('ábreme una pestaña nueva', 'abrir_pestana', None),
    ('abre el correo', 'abrir_pestana', None),
    ('abreme la calculadora pues ome', 'abrir_programa', 'calculadora'),
    ('abre el chrome que quiero ver algo', 'abrir_programa', 'chrome'),
    ('cierra esta vaina ya', 'cerrar_ventana', None),
    ('quítame eso de encima', 'cerrar_ventana', None),
    ('hazme una carpeta que se llame trabajo pues', 'crear_carpeta', 'trabajo'),
    ('creame un archivo que se llame lista', 'crear_archivo', 'lista'),
    ('buscame en internet el precio del dolar', 'abrir_pestana', None),
    ('traeme la ventana de word adelante', 'traer_ventana', 'word'),
    ('dime que hora es', 'la_hora', None),
    ('ponme musica ya', 'pon_musica', None),
]

BANCO2 = [
    ('abreme el explorador de archivos', 'abrir_programa', 'explorador'),
    ('abre el paint', 'abrir_programa', 'paint'),
    ('quiero abrir el bloc de notas', 'abrir_programa', 'bloc de notas'),
    ('cierra la ventana esta', 'cerrar_ventana', None),
    ('hazme una carpeta nueva que se llame viaje', 'crear_carpeta', 'viaje'),
    ('crea una carpeta llamada musica vieja', 'crear_carpeta', 'musica vieja'),
    ('escribime un archivo que se llame pendientes', 'crear_archivo', 'pendientes'),
    ('búscame en google quién ganó el partido', 'abrir_pestana', None),
    ('busca el archivo de la declaración', 'buscar_archivos', None),
    ('sácame una captura de pantalla', 'captura', None),
    ('qué fecha es hoy', 'la_fecha', None),
    ('sube el volumen un poco', 'volumen', None),
    ('cierra el word', 'cerrar_programa', 'word'),
    ('trae el chrome adelante', 'traer_ventana', 'chrome'),
    ('abre la carpeta de descargas', 'abrir_carpeta', 'descargas'),
]

BANCO3 = [
    ('abreme el word pues', 'abrir_programa', 'word'),
    ('abre el excel porfa', 'abrir_programa', 'excel'),
    ('necesito abrir la calculadora', 'abrir_programa', 'calculadora'),
    ('cierrame esta ventana ya', 'cerrar_ventana', None),
    ('quitame esa vaina de encima', 'cerrar_ventana', None),
    ('hazme una carpeta que se llame respaldos', 'crear_carpeta', 'respaldos'),
    ('creame un documento que se llame diario', 'crear_archivo', 'diario'),
    ('buscame en internet recetas de sancocho', 'abrir_pestana', None),
    ('dime la hora porfa', 'la_hora', None),
    ('bajale el volumen', 'volumen', None),
]

import ultron.aurora_ordenes as o

ALIAS = {"volumen": {"volumen_subir", "volumen_bajar"}}

def clasificar(texto, esperada, dato):
    try:
        r = o.interpretar(texto)
    except Exception as e:
        return "mal", "excepcion: " + str(e)
    if esperada == "aclarar":
        return ("aclarar", "") if not r else ("acierto", str(r))
    if not r:
        return "no", ""
    accion, datos = r
    if accion not in ALIAS.get(esperada, {esperada}):
        return "mal", accion + " " + str(datos)[:50]
    if dato:
        if accion == "abrir_programa":
            prog = o._programa_de(str(datos.get("nombre", "")))
            if not prog or dato.lower() not in str(prog).lower():
                return "dato", "programa: " + str(prog)
        else:
            juntar = " ".join(str(v) for v in datos.values()).lower()
            if dato.lower() not in juntar:
                return "dato", str(datos)[:50]
    return "acierto", ""

for nombre, lista in (("banco 1", BANCO1), ("banco 2 (nuevo)", BANCO2), ("banco 3 (nuevo)", BANCO3)):
    ac = no = mal = acl = 0
    fallos = []
    for texto, esperada, dato in lista:
        tipo, detalle = clasificar(texto, esperada, dato)
        if tipo == "acierto": ac += 1
        elif tipo == "no": no += 1; fallos.append(("NO ENTIENDE", texto, detalle))
        elif tipo == "aclarar": acl += 1
        else: mal += 1; fallos.append(("ENTIENDE MAL", texto, detalle))
    base = ac + no + mal
    print(nombre + ": aciertos " + str(ac) + " de " + str(base) + " (" + str(round(100.0*ac/max(1,base),1)) + "%), no entiende " + str(no) + ", entiende mal " + str(mal) + ", pide aclaracion " + str(acl))
    for f in fallos:
        print("   " + f[0] + " | " + f[1] + " | " + f[2])

'@
[System.IO.File]::WriteAllText($programa, $codigo, (New-Object System.Text.UTF8Encoding($false)))
$env:PYTHONPATH = (Join-Path $Base "app\src")
$env:PYTHONIOENCODING = "utf-8"
& $py $programa 2>&1 | Tee-Object -FilePath $Salida
exit $LASTEXITCODE
