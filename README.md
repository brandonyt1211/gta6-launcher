# Xbox PC Launcher

Lanzador de escritorio para Windows que descarga, compila y ejecuta los proyectos comunitarios de emulación / compatibilidad de Xbox Series en PC, **ordenados en vivo por su % de avance en [PortWatch VI](https://portwatch-vi.xyz/)**.

![Captura del lanzador](docs/screenshot.png)

## Características

- **Ranking en vivo de PortWatch**: lee los datos públicos de la web (`data/tracker.json`) y calcula el % con la misma fórmula que usa la página. Se actualiza al abrir, al añadir un repo, con el botón *Sync PortWatch* y cada 30 minutos.
- **Añadir cualquier repo por URL de GitHub**: se clona, se configura y se compila automáticamente, y se busca en PortWatch para mostrar su %.
- **Interfaz animada**: banner con degradado en movimiento, barras de avance que se rellenan, % que cuenta hacia arriba, medallas para el top 3, notificaciones emergentes y registro en color.
- **Instalador de requisitos**: Git, Rust, Visual Studio Build Tools, DirectX Shader Compiler, .NET 8 y Vulkan SDK.
- **Modo seguro y argumentos por emulador**, registros separados por proyecto y modo reposo (0% CPU) mientras juegas.

## Requisitos

- Windows 10/11
- Python 3.10 o superior

## Uso

```powershell
pip install -r requirements.txt
python xbox_pc_launcher.py
```

1. En la pestaña **Instalar**, instala los requisitos que falten.
2. Selecciona la carpeta del juego (tu propia copia).
3. En **Jugar**, pulsa *Jugar con …* en el emulador que prefieras.

Haz clic en el % de una tarjeta para fijarlo a mano (déjalo vacío para volver al valor de PortWatch).

## Crear el .exe

```powershell
pip install pyinstaller
pyinstaller XboxPCLauncher.spec
```

## Aviso

Este lanzador no incluye ni descarga archivos de ningún juego. Solo gestiona proyectos de código abierto de terceros alojados en GitHub; cada uno tiene su propia licencia. Usa únicamente copias de juegos que te pertenezcan legalmente.
