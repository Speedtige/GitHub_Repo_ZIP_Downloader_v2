# 🚀 Mi Proyecto Libre

━━━━━━━━━━━━━━━━━━━━━━━━━

Nombre del Software: "GitHub Repo ZIP Downloader"
Versión: v_01
Distribución: Gratuita / Open Source
================================================================================

Analiza repositorios públicos de GitHub desde una lista de URLs y los descarga
como ZIP mediante el endpoint codeload, el mismo que usa el botón "Code ->
Download ZIP" del sitio.

Requisitos:
    pip install PyQt5 requests

Notas:
    - Sin token: 60 consultas/hora por IP. Con token: 5.000/hora, pero ese
      cupo es el mismo que consume cualquier otro programa que use el token.
    - Token clásico: basta 'public_repo'. Fine-grained: Public repositories
      (read) + Contents (Read). Sólo use scope 'repo' para repos privados.
    - El ZIP de GitHub NO incluye archivos de Git LFS ni submódulos: los
      archivos LFS bajan como puntero de texto. Limitación de GitHub.
    - Las URLs que no son de GitHub se leen como sitios: se extraen los
      enlaces a repositorios que contengan (máx. 500, un nivel).

━━━━━━━━━━━━━━━━━━━━━━━━━

## Uso

```
python main.py
```

## Licencia

MIT