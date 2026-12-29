# Prueba del instalador de Aurora

Este repositorio existe para una sola cosa: medir el instalador de Aurora en un Windows de
verdad, con números, antes de mandárselo a nadie. El repositorio es público porque los
runners estándar de GitHub son gratis en repositorios públicos.

## Qué hay acá

- `AURORA-SETUP-FINAL57-29-dic-2026.exe`: el instalador que se mide.
- `medir-instalador.ps1`: el medidor. Abre el instalador y anota, sin mirarlo a ojo:
  cuánto tarda en aparecer la ventana, si tiene botón de minimizar, cuánto tarda en
  contestar a los 1, 5, 15 y 30 segundos (si no contesta en 5, la marca colgada), si se
  minimiza y se restaura, y cuánto tarda la instalación completa.
- `.github/workflows/medir-instalador.yml`: lo corre solo en un Windows de GitHub.

## Cómo se corre

Actions → "medir-instalador" → Run workflow. Al terminar, el resultado queda en el
artefacto `medicion` (el JSON con los números y los registros del instalador).

## Qué NO hay acá

Nada del código de Aurora, ninguna llave, ningún registro y ninguna ruta de ningún usuario.
