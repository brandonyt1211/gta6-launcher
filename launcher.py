import os
import json
import zipfile
import threading
import subprocess
import requests
import customtkinter as ctk
from tkinter import messagebox

# Configuración de apariencia
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

# Repositorios de GitHub
APPS = {
    "xcl": {
        "repo": "xcl-dev/xcl",
        "dir": os.path.join("apps", "xcl"),
        "exe_hint": "xcl" # Parte del nombre del ejecutable a buscar
    },
    "victory": {
        "repo": "Marvisak/VIctory",
        "dir": os.path.join("apps", "victory"),
        "exe_hint": "victory"
    }
}

VERSION_FILE = "versions.json"

class LauncherApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Lanzador - XCL & Victory")
        self.geometry("520x380")
        self.resizable(False, False)

        self.versions = self.load_versions()
        self.latest_releases = {}

        self.setup_ui()
        # Buscar actualizaciones al iniciar en segundo plano
        threading.Thread(target=self.check_all_updates, daemon=True).start()

    def setup_ui(self):
        self.header = ctk.CTkLabel(self, text="Gestor y Lanzador", font=("Segoe UI", 22, "bold"))
        self.header.pack(pady=(20, 10))

        self.cards = {}
        for key, data in APPS.items():
            frame = ctk.CTkFrame(self)
            frame.pack(fill="x", padx=25, pady=10)

            title = ctk.CTkLabel(frame, text=key.upper(), font=("Segoe UI", 16, "bold"))
            title.grid(row=0, column=0, padx=15, pady=(10, 2), sticky="w")

            status = ctk.CTkLabel(frame, text=f"Instalado: {self.versions.get(key, 'Ninguna')}", font=("Segoe UI", 12), text_color="gray")
            status.grid(row=1, column=0, padx=15, pady=(0, 10), sticky="w")

            btn_launch = ctk.CTkButton(frame, text="Iniciar", width=90, command=lambda k=key: self.launch_app(k))
            btn_launch.grid(row=0, column=1, rowspan=2, padx=(10, 5), pady=10)

            btn_update = ctk.CTkButton(frame, text="Actualizar", width=100, fg_color="#2b7a0b", hover_color="#1e5607",
                                       state="disabled", command=lambda k=key: self.start_download(k))
            btn_update.grid(row=0, column=2, rowspan=2, padx=(5, 15), pady=10)

            frame.grid_columnconfigure(0, weight=1)
            self.cards[key] = {"status": status, "launch": btn_launch, "update": btn_update}

        self.progress = ctk.CTkProgressBar(self, width=470)
        self.progress.set(0)
        self.progress.pack(pady=(15, 5))

        self.log_label = ctk.CTkLabel(self, text="Comprobando actualizaciones en GitHub...", font=("Segoe UI", 12))
        self.log_label.pack(pady=5)

    def load_versions(self):
        if os.path.exists(VERSION_FILE):
            with open(VERSION_FILE, "r") as f:
                return json.load(f)
        return {}

    def save_versions(self):
        with open(VERSION_FILE, "w") as f:
            json.dump(self.versions, f, indent=4)

    def check_all_updates(self):
        for key, data in APPS.items():
            self.check_github_release(key, data["repo"])
        self.log_label.configure(text="Comprobación finalizada.")

    def check_github_release(self, key, repo):
        url = f"https://api.github.com/repos/{repo}/releases/latest"
        try:
            res = requests.get(url, timeout=10)
            if res.status_code == 200:
                release_data = res.json()
                latest_tag = release_data.get("tag_name", "desconocida")
                assets = release_data.get("assets", [])
                
                # Buscar un archivo .zip o .exe en los assets
                download_url = None
                asset_name = None
                for asset in assets:
                    if asset["name"].lower().endswith((".zip", ".exe")):
                        download_url = asset["browser_download_url"]
                        asset_name = asset["name"]
                        break
                
                # Si no hay assets compilados, usar el zipball del código fuente
                if not download_url:
                    download_url = release_data.get("zipball_url")
                    asset_name = f"{key}_{latest_tag}.zip"

                self.latest_releases[key] = {
                    "tag": latest_tag,
                    "url": download_url,
                    "filename": asset_name
                }

                installed_tag = self.versions.get(key)
                if installed_tag != latest_tag:
                    self.cards[key]["status"].configure(
                        text=f"Instalado: {installed_tag or 'No'} | Nueva: {latest_tag}",
                        text_color="#4cc9f0"
                    )
                    self.cards[key]["update"].configure(state="normal", text="Instalar" if not installed_tag else "Actualizar")
                else:
                    self.cards[key]["status"].configure(text=f"Actualizado ({installed_tag})", text_color="#80ed99")
            else:
                self.cards[key]["status"].configure(text="Sin releases públicos en GitHub", text_color="#f72585")
        except Exception as e:
            self.cards[key]["status"].configure(text="Error de conexión", text_color="red")

    def start_download(self, key):
        self.cards[key]["update"].configure(state="disabled")
        self.cards[key]["launch"].configure(state="disabled")
        threading.Thread(target=self.download_and_extract, args=(key,), daemon=True).start()

    def download_and_extract(self, key):
        release = self.latest_releases.get(key)
        if not release:
            return

        target_dir = APPS[key]["dir"]
        os.makedirs(target_dir, exist_ok=True)
        temp_file = os.path.join(target_dir, release["filename"])

        try:
            self.log_label.configure(text=f"Descargando {key.upper()} ({release['tag']})...")
            self.progress.set(0)

            with requests.get(release["url"], stream=True) as r:
                r.raise_for_status()
                total_size = int(r.headers.get("content-length", 0))
                downloaded = 0

                with open(temp_file, "wb") as f:
                    for chunk in r.iter_content(chunk_size=8192):
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total_size > 0:
                            self.progress.set(downloaded / total_size)

            if temp_file.lower().endswith(".zip"):
                self.log_label.configure(text=f"Extrayendo {key.upper()}...")
                with zipfile.ZipFile(temp_file, "r") as zip_ref:
                    zip_ref.extractall(target_dir)
                os.remove(temp_file)

            self.versions[key] = release["tag"]
            self.save_versions()

            self.cards[key]["status"].configure(text=f"Actualizado ({release['tag']})", text_color="#80ed99")
            self.cards[key]["update"].configure(text="Al día", state="disabled")
            self.log_label.configure(text=f"{key.upper()} listo para usar.")
            self.progress.set(1)

        except Exception as e:
            self.log_label.configure(text=f"Error al descargar {key.upper()}: {e}")
            self.cards[key]["update"].configure(state="normal")
        finally:
            self.cards[key]["launch"].configure(state="normal")

    def launch_app(self, key):
        target_dir = APPS[key]["dir"]
        hint = APPS[key]["exe_hint"].lower()

        if not os.path.exists(target_dir):
            messagebox.showwarning("No instalado", f"Primero debes instalar {key.upper()}.")
            return

        # Buscar el archivo .exe dentro de la carpeta (incluyendo subcarpetas)
        found_exe = None
        for root, _, files in os.walk(target_dir):
            for file in files:
                if file.lower().endswith(".exe"):
                    if hint in file.lower():
                        found_exe = os.path.join(root, file)
                        break
                    elif not found_exe:
                        found_exe = os.path.join(root, file)
            if found_exe and hint in os.path.basename(found_exe).lower():
                break

        if found_exe:
            self.log_label.configure(text=f"Ejecutando {os.path.basename(found_exe)}...")
            subprocess.Popen([found_exe], cwd=os.path.dirname(found_exe))
        else:
            messagebox.showerror("Ejecutable no encontrado",
                                 f"No se encontró un archivo .exe en '{target_dir}'.\n"
                                 "Es posible que este repositorio solo contenga código fuente sin compilar.")

if __name__ == "__main__":
    app = LauncherApp()
    app.mainloop()