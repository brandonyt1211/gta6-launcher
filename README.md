# Xbox PC Launcher

Lanzador de escritorio para Windows que descarga, compila y ejecuta los proyectos comunitarios de emulación / compatibilidad de Xbox Series en PC, **ordenados en vivo por su % de avance en [PortWatch VI](https://portwatch-vi.xyz/)**.

> [!IMPORTANT]
> **Esto es un instalador y lanzador de emuladores, no incluye el juego.** Antes de usarlo necesitas tener **los archivos de la versión de Xbox de GTA VI ya instalados/extraídos** en tu PC. El lanzador solo descarga y compila los emuladores; luego tú le indicas la carpeta donde está el juego.

🌐 **Página web con video tutorial y ranking en vivo:** https://brandonyt1211.github.io/gta6-launcher/

![Captura del lanzador](docs/screenshot.png)

## Características

- **Ranking en vivo de PortWatch**: lee los datos públicos de la web (`data/tracker.json`) y calcula el % con la misma fórmula que usa la página. Se actualiza al abrir, al añadir un repo, con el botón *Sync PortWatch* y cada 30 minutos.
- **Añadir cualquier repo por URL de GitHub**: se clona, se configura y se compila automáticamente, y se busca en PortWatch para mostrar su %.
- **Interfaz animada**: banner con degradado en movimiento, barras de avance que se rellenan, % que cuenta hacia arriba, medallas para el top 3, notificaciones emergentes y registro en color.
- **Instalador de requisitos**: Git, Rust, Visual Studio Build Tools, DirectX Shader Compiler, .NET 8 y Vulkan SDK.
- **Modo seguro y argumentos por emulador**, registros separados por proyecto y modo reposo (0% CPU) mientras juegas.

## Requisitos

- **Los archivos de GTA VI de Xbox ya instalados/extraídos en tu PC** (obligatorio: el lanzador no los incluye ni los descarga).
- Windows 10/11
- Python 3.10 o superior (solo si lo ejecutas desde el código; el `.exe` de [Releases](../../releases) no lo necesita)

## Uso

**Opción fácil:** descarga `Xbox_PC_Launcher.exe` desde [Releases](../../releases), ponlo en una carpeta propia y ábrelo.

**Desde el código:**

```powershell
pip install -r requirements.txt
python xbox_pc_launcher.py
```

1. En la pestaña **Instalar**, instala los requisitos que falten.
2. Pulsa **Cambiar** en *Carpeta del juego* y selecciona la carpeta donde tienes instalados los archivos de GTA VI de Xbox.
3. En **Jugar**, pulsa *Jugar con …* en el emulador que prefieras.

Haz clic en el % de una tarjeta para fijarlo a mano (déjalo vacío para volver al valor de PortWatch).

## Crear el .exe

```powershell
pip install pyinstaller
pyinstaller Xbox_PC_Launcher.spec
```

## Aviso

Este lanzador no incluye ni descarga archivos de ningún juego: debes tener tu propia copia de GTA VI de Xbox instalada previamente. Solo gestiona proyectos de código abierto de terceros alojados en GitHub; cada uno tiene su propia licencia. Usa únicamente copias de juegos que te pertenezcan legalmente.
