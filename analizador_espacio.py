#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Analizador de espacio en disco para Windows 11
-----------------------------------------------
- Escanea uno o todos tus discos y calcula el peso de cada carpeta.
- Muestra un explorador en árbol ordenado de mayor a menor.
- Marca con colores qué se puede borrar, qué requiere una herramienta de Windows,
  qué conviene revisar y qué NO hay que tocar.
- Permite vaciar (solo) las carpetas de caché/temporales marcadas como seguras.

Requisitos: Python 3.8+ (tkinter viene incluido con el instalador oficial de python.org).
Sin librerías externas.   Ejecutar:  python analizador_espacio.py
Para ver TODO el sistema (Windows, ProgramData, etc.) ejecutalo como administrador.
"""

import ctypes
import glob
import heapq
import json
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter import filedialog, messagebox, ttk

APP_TITLE = "Analizador de espacio en disco"

FILE_ATTRIBUTE_REPARSE_POINT = 0x400
# Archivos "solo en la nube" (OneDrive, etc.): no ocupan espacio real en el disco
OFFLINE_MASK = 0x1000 | 0x40000 | 0x400000

TOP_FILES = 300  # cuántos archivos grandes se guardan
MIN_FILE_FOR_TOP = 1 << 20  # solo archivos >= 1 MB entran al ranking
MAX_CHILDREN_SHOWN = 300  # hijos máximos por carpeta en el árbol

CAT_LABEL = {
    "safe": "Se puede borrar",
    "tool": "Borrar con herramienta de Windows",
    "caution": "Revisar antes de borrar",
    "keep": "No tocar",
    "personal": "Tus archivos",
}
CAT_COLOR = {
    "safe": "#1a7f37",
    "tool": "#0b7285",
    "caution": "#b35900",
    "keep": "#c62828",
    "personal": "#1d4ed8",
}


# ----------------------------------------------------------------------------
# Utilidades
# ----------------------------------------------------------------------------
def fmt(n):
    n = float(n)
    if n < 1024:
        return f"{int(n)} B"
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1024.0
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}".replace(".", ",")


def num(x):
    return f"{x:,}".replace(",", ".")


CONFIG_DIR = os.path.join(
    os.environ.get("APPDATA", os.path.expanduser("~")), "AnalizadorEspacio"
)
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")


def load_config():
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin():
    try:
        if getattr(sys, "frozen", False):
            params = " ".join(f'"{a}"' for a in sys.argv[1:])
        else:
            params = " ".join(f'"{a}"' for a in sys.argv)
        ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable, params, None, 1
        )
        return True
    except Exception:
        return False


def list_drives():
    """Discos fijos (tipo 3). Si falla, prueba letra por letra."""
    drives = []
    try:
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                root = f"{chr(65 + i)}:\\"
                if ctypes.windll.kernel32.GetDriveTypeW(root) == 3:
                    drives.append(root)
    except Exception:
        for c in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            root = f"{c}:\\"
            if os.path.exists(root):
                drives.append(root)
    return drives


def open_location(path, select=True):
    try:
        if os.path.isdir(path):
            os.startfile(path)
        elif select:
            subprocess.Popen(["explorer", f"/select,{path}"])
        else:
            os.startfile(os.path.dirname(path))
    except Exception as exc:
        messagebox.showerror(APP_TITLE, f"No se pudo abrir:\n{path}\n\n{exc}")


def dir_size(path):
    total = 0
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                        attrs = getattr(st, "st_file_attributes", 0)
                        if e.is_dir(follow_symlinks=False):
                            if not attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                                stack.append(e.path)
                        else:
                            total += st.st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def _rmtree(path, handler):
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=handler)
    else:
        shutil.rmtree(path, onerror=handler)


def remove_path(path):
    """Elimina una carpeta o archivo de forma DEFINITIVA.
    Devuelve None si salió bien o un mensaje con el primer error."""
    errors = []

    def on_error(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception as exc:
            errors.append(str(exc))

    try:
        st = os.lstat(path)
    except OSError:
        return None  # ya no existe
    attrs = getattr(st, "st_file_attributes", 0)
    try:
        if stat.S_ISDIR(st.st_mode) and not attrs & FILE_ATTRIBUTE_REPARSE_POINT:
            _rmtree(path, on_error)
        elif (
            stat.S_ISDIR(st.st_mode)
            or attrs & FILE_ATTRIBUTE_REPARSE_POINT
            or stat.S_ISLNK(st.st_mode)
        ):
            try:
                os.rmdir(path)
            except OSError:
                os.remove(path)
        else:
            try:
                os.remove(path)
            except PermissionError:
                os.chmod(path, stat.S_IWRITE)
                os.remove(path)
    except OSError as exc:
        errors.append(str(exc))
    return errors[0] if errors else None


class SHFILEOPSTRUCTW(ctypes.Structure):
    _pack_ = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 1
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("wFunc", ctypes.c_uint),
        ("pFrom", ctypes.c_wchar_p),
        ("pTo", ctypes.c_wchar_p),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", ctypes.c_int),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.c_wchar_p),
    ]


def recycle_path(path):
    """Manda a la Papelera de reciclaje. Devuelve None si salió bien o un mensaje de error."""
    try:
        op = SHFILEOPSTRUCTW()
        op.wFunc = 3  # FO_DELETE
        op.pFrom = os.path.abspath(path) + "\0"  # doble terminador nulo
        op.pTo = None
        # FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI
        op.fFlags = 0x4 | 0x10 | 0x40 | 0x400
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if rc != 0 or op.fAnyOperationsAborted:
            return f"Windows no pudo enviarlo a la Papelera (código {rc})."
        return None
    except Exception as exc:
        return str(exc)


def blocked_paths():
    """Carpetas base que nunca se pueden eliminar desde el programa."""
    g = os.environ.get
    sysdrive = g("SystemDrive", "C:") + "\\"
    prof = g("USERPROFILE", "")
    vals = [
        prof,
        sysdrive + "Users",
        g("ProgramData", ""),
        g("LOCALAPPDATA", ""),
        g("APPDATA", ""),
        os.path.join(prof, "AppData") if prof else "",
    ]
    return {os.path.normcase(v).rstrip("\\/") for v in vals if v}


def delete_contents(path):
    """Borra el CONTENIDO de una carpeta (no la carpeta). Ignora lo que esté en uso."""

    def on_error(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception:
            pass

    try:
        items = list(os.scandir(path))
    except OSError:
        return
    for e in items:
        try:
            st = e.stat(follow_symlinks=False)
            attrs = getattr(st, "st_file_attributes", 0)
            if e.is_dir(follow_symlinks=False):
                if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                    os.rmdir(
                        e.path
                    )  # junction/symlink: se quita el enlace, no el destino
                else:
                    _rmtree(e.path, on_error)
            else:
                try:
                    os.remove(e.path)
                except PermissionError:
                    os.chmod(e.path, stat.S_IWRITE)
                    os.remove(e.path)
        except OSError:
            pass


# ----------------------------------------------------------------------------
# Lista negra (carpetas excluidas del escaneo)
# ----------------------------------------------------------------------------
def _blacklist_config_path():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "AnalizadorEspacio", "lista_negra.json")


def normalize_blacklist_entry(raw):
    """Normaliza una entrada de lista negra (ruta o nombre de carpeta)."""
    entry = raw.strip().strip('"').strip("'")
    if not entry:
        return ""
    if "\\" in entry or "/" in entry or (len(entry) >= 2 and entry[1] == ":"):
        norm = os.path.normpath(entry)
        # Mantener barra final solo si es raíz de unidad (ej. C:\)
        if len(norm) == 2 and norm[1] == ":":
            norm += "\\"
        return norm
    return entry


def is_path_entry(entry):
    return "\\" in entry or "/" in entry or (len(entry) >= 2 and entry[1] == ":")


def compile_blacklist(entries):
    """Prepara conjuntos O(1) para filtrar rutas exactas y nombres de carpeta."""
    paths = set()
    names = set()
    for raw in entries or ():
        entry = normalize_blacklist_entry(raw)
        if not entry:
            continue
        if is_path_entry(entry):
            paths.add(os.path.normcase(entry).rstrip("\\/"))
        else:
            names.add(entry.lower())
    return paths, names


def load_blacklist(config_path=None):
    path = config_path or _blacklist_config_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        entries = [
            normalize_blacklist_entry(x)
            for x in data.get("entries", [])
            if isinstance(x, str)
        ]
        entries = [x for x in entries if x]
        enabled = bool(data.get("enabled", True))
        return enabled, entries
    except Exception:
        return True, []


def save_blacklist(enabled, entries, config_path=None):
    path = config_path or _blacklist_config_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(
                {"enabled": bool(enabled), "entries": list(entries)},
                f,
                ensure_ascii=False,
                indent=2,
            )
    except OSError:
        pass


# ----------------------------------------------------------------------------
# Escaneo
# ----------------------------------------------------------------------------
class ScanResult:
    def __init__(self):
        self.roots = []
        self.total = {}  # ruta -> tamaño total (incluye subcarpetas)
        self.own = {}  # ruta -> bytes de archivos sueltos directamente en la carpeta
        self.children = {}  # ruta -> [rutas hijas]
        self.top_files = []  # heap de (tamaño, ruta)
        self.node_modules = []
        self.dirs = 0
        self.files = 0
        self.errors = 0
        self.skipped = 0
        self.skipped = 0
        self.current = ""
        self.cancel = False


def scan(res, roots, excluded=()):
    ex = {os.path.normcase(x).rstrip("\\/") for x in excluded}
    parent = {}
    order = []
    res.roots = list(roots)
    for root in roots:
        if has_bl:
            rk = os.path.normcase(root).rstrip("\\/")
            rname = os.path.basename(rk).lower()
            if rk in bl_paths or (rname and rname in bl_names):
                res.skipped += 1
                res.own[root] = 0
                res.children[root] = []
                continue
        parent[root] = None
        stack = [root]
        while stack:
            if res.cancel:
                return
            d = stack.pop()
            order.append(d)
            res.dirs += 1
            res.current = d
            own = 0
            kids = []
            try:
                with os.scandir(d) as it:
                    for e in it:
                        try:
                            st = e.stat(follow_symlinks=False)
                            attrs = getattr(st, "st_file_attributes", 0)
                            if e.is_dir(follow_symlinks=False):
                                if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                                    continue  # junctions/enlaces: evitan contar dos veces
                                if ex and os.path.normcase(e.path).rstrip("\\/") in ex:
                                    res.skipped += 1
                                    continue  # carpeta excluida por el usuario
                                parent[e.path] = d
                                kids.append(e.path)
                                stack.append(e.path)
                                if (
                                    e.name.lower() == "node_modules"
                                    and "node_modules" not in d.lower().split(os.sep)
                                ):
                                    res.node_modules.append(e.path)
                            else:
                                size = 0 if attrs & OFFLINE_MASK else st.st_size
                                own += size
                                res.files += 1
                                if size >= MIN_FILE_FOR_TOP:
                                    if len(res.top_files) < TOP_FILES:
                                        heapq.heappush(res.top_files, (size, e.path))
                                    elif size > res.top_files[0][0]:
                                        heapq.heapreplace(res.top_files, (size, e.path))
                        except OSError:
                            res.errors += 1
            except OSError:
                res.errors += 1
            res.own[d] = own
            res.children[d] = kids

    total = dict(res.own)
    for p in reversed(order):  # los hijos aparecen después que su padre en `order`
        par = parent[p]
        if par is not None:
            total[par] += total[p]
    res.total = total


# ----------------------------------------------------------------------------
# Catálogo: qué es cada carpeta y si se puede borrar
# ----------------------------------------------------------------------------
def build_catalog():
    g = os.environ.get
    sysdrive = g("SystemDrive", "C:") + "\\"
    win = g("SystemRoot", sysdrive + "Windows")
    local = g("LOCALAPPDATA", "")
    roam = g("APPDATA", "")
    prof = g("USERPROFILE", "")
    pdata = g("ProgramData", sysdrive + "ProgramData")
    pf = g("ProgramFiles", sysdrive + "Program Files")
    pf86 = g("ProgramFiles(x86)", sysdrive + "Program Files (x86)")
    temp = g("TEMP", "")
    J = os.path.join
    cat = []

    def add(path, c, note, action=None, listed=False):
        if not path:
            return
        paths = glob.glob(path) if "*" in path else [path]
        for p in paths:
            cat.append(
                {
                    "path": p,
                    "key": os.path.normcase(p).rstrip("\\/"),
                    "cat": c,
                    "note": note,
                    "action": action,
                    "listed": listed,
                }
            )

    # --- Se pueden borrar (caché y temporales; se recrean solos) ---
    add(
        temp,
        "safe",
        "Archivos temporales del usuario. Los programas los recrean cuando hace falta.",
        "delete",
        True,
    )
    add(
        J(win, "Temp"),
        "safe",
        "Temporales de Windows. (Necesita administrador para borrar todo.)",
        "delete",
        True,
    )
    add(
        J(local, "Microsoft", "Windows", "INetCache"),
        "safe",
        "Caché de Internet de Windows.",
        "delete",
        True,
    )
    add(
        J(local, "CrashDumps"),
        "safe",
        "Volcados de errores de programas.",
        "delete",
        True,
    )
    add(
        J(local, "Microsoft", "Windows", "WER"),
        "safe",
        "Informes de errores de Windows.",
        "delete",
        True,
    )
    add(
        J(pdata, "Microsoft", "Windows", "WER"),
        "safe",
        "Informes de errores de Windows.",
        "delete",
        True,
    )
    add(
        J(local, "Microsoft", "Windows", "Explorer"),
        "safe",
        "Caché de miniaturas e íconos. Windows la regenera sola.",
        "delete",
        True,
    )
    nav = "Caché del navegador. Cerralo antes. No borra contraseñas ni historial."
    for sub in ("Cache", "Code Cache", "GPUCache"):
        add(
            J(local, "Google", "Chrome", "User Data", "*", sub),
            "safe",
            "Chrome: " + nav,
            "delete",
            True,
        )
        add(
            J(local, "Microsoft", "Edge", "User Data", "*", sub),
            "safe",
            "Edge: " + nav,
            "delete",
            True,
        )
    add(
        J(local, "Mozilla", "Firefox", "Profiles", "*", "cache2"),
        "safe",
        "Firefox: " + nav,
        "delete",
        True,
    )
    add(
        J(local, "pip", "Cache"),
        "safe",
        "Caché de pip (Python). Se vuelve a descargar si hace falta.",
        "delete",
        True,
    )
    add(J(local, "npm-cache"), "safe", "Caché de npm (Node.js).", "delete", True)
    add(J(local, "NuGet", "v3-cache"), "safe", "Caché de NuGet (.NET).", "delete", True)
    add(
        J(roam, "discord", "Cache"),
        "safe",
        "Caché de Discord. Cerralo antes.",
        "delete",
        True,
    )
    add(
        J(roam, "discord", "Code Cache"),
        "safe",
        "Caché de Discord. Cerralo antes.",
        "delete",
        True,
    )
    add(
        J(local, "Spotify", "Storage"),
        "safe",
        "Canciones en caché de Spotify. Se vuelven a bajar.",
        "delete",
        True,
    )

    # --- Se borran, pero mejor con la herramienta de Windows ---
    add(
        J(win, "SoftwareDistribution", "Download"),
        "tool",
        "Descargas de Windows Update. Usá Configuración > Sistema > Almacenamiento > Archivos temporales.",
        None,
        True,
    )
    add(
        sysdrive + "Windows.old",
        "tool",
        "Versión anterior de Windows. Se elimina desde Almacenamiento > Archivos temporales (no a mano).",
        None,
        True,
    )
    add(
        sysdrive + "$Recycle.Bin",
        "tool",
        "Papelera de reciclaje. Vaciala con clic derecho sobre su ícono.",
        None,
        True,
    )
    add(
        J(
            win,
            "ServiceProfiles",
            "NetworkService",
            "AppData",
            "Local",
            "Microsoft",
            "Windows",
            "DeliveryOptimization",
        ),
        "tool",
        "Caché de Optimización de entrega. Se limpia desde Almacenamiento > Archivos temporales.",
        None,
        True,
    )
    add(
        J(win, "Minidump"),
        "tool",
        "Volcados de pantallazos azules. Se limpian con el Liberador de espacio.",
        None,
        True,
    )

    # --- Regenerables, pero revisá antes ---
    add(
        J(prof, ".gradle", "caches"),
        "caution",
        "Caché de Gradle. Se regenera, pero la próxima compilación tarda más.",
        None,
        True,
    )
    add(
        J(prof, ".nuget", "packages"),
        "caution",
        "Paquetes NuGet. Se re-descargan al compilar.",
        None,
        True,
    )
    add(
        J(prof, ".m2", "repository"),
        "caution",
        "Repositorio local de Maven. Se re-descarga.",
        None,
        True,
    )
    add(
        J(local, "Docker"),
        "caution",
        "Datos de Docker Desktop. Limpiá con 'docker system prune'; no borres a mano.",
        None,
        True,
    )
    add(
        J(local, "Packages"),
        "caution",
        "Datos de apps de la Tienda (y WSL). Revisá desde Configuración > Aplicaciones.",
    )
    add(
        J(local),
        "caution",
        "Datos locales de programas. Solo las subcarpetas marcadas en verde son seguras.",
    )
    add(
        J(roam),
        "caution",
        "Configuración y datos de tus programas. Borrar acá suele hacerte perder ajustes.",
    )
    add(
        pdata,
        "caution",
        "Datos compartidos de programas. Revisá subcarpeta por subcarpeta.",
    )
    add(
        sysdrive + "Users", "caution", "Perfiles de usuario. No borres perfiles a mano."
    )

    # --- No tocar ---
    add(win, "keep", "Archivos de Windows. No borres nada a mano acá.")
    add(
        J(win, "WinSxS"),
        "keep",
        "Almacén de componentes. Parte del tamaño es falso (enlaces duros). Solo: DISM /Online /Cleanup-Image /StartComponentCleanup.",
    )
    add(
        J(win, "System32"),
        "keep",
        "Núcleo de Windows. Borrar acá deja el sistema sin arrancar.",
    )
    add(J(win, "SysWOW64"), "keep", "Núcleo de Windows (32 bits).")
    add(
        J(win, "Installer"),
        "keep",
        "Instaladores MSI. Si los borrás, no se pueden reparar ni desinstalar programas.",
    )
    add(
        pf,
        "keep",
        "Programas instalados. Desinstalá desde Configuración > Aplicaciones, nunca borrando la carpeta.",
    )
    add(
        pf86,
        "keep",
        "Programas instalados (32 bits). Desinstalá desde Configuración > Aplicaciones.",
    )
    add(
        sysdrive + "System Volume Information",
        "keep",
        "Puntos de restauración. Se ajustan en Protección del sistema > Configurar.",
    )
    add(sysdrive + "Recovery", "keep", "Entorno de recuperación de Windows.")
    add(sysdrive + "Boot", "keep", "Arranque del sistema.")
    add(sysdrive + "EFI", "keep", "Arranque del sistema.")
    add(sysdrive + "$WinREAgent", "keep", "Datos de recuperación de Windows.")

    # --- Tus archivos ---
    add(prof, "personal", "Tu carpeta de usuario.")
    for name, note in (
        (
            "Downloads",
            "Tus descargas: revisá instaladores y archivos viejos. Lo decidís vos.",
        ),
        ("Desktop", "Tu escritorio."),
        ("Documents", "Tus documentos."),
        ("Pictures", "Tus fotos."),
        ("Videos", "Tus videos."),
        ("Music", "Tu música."),
        ("OneDrive", "Tu OneDrive."),
    ):
        add(J(prof, name), "personal", note, None, name == "Downloads")

    return cat


class Classifier:
    BIG_USER_EXT = {
        ".iso",
        ".zip",
        ".rar",
        ".7z",
        ".mp4",
        ".mkv",
        ".avi",
        ".mov",
        ".msi",
        ".exe",
        ".img",
        ".bak",
    }

    def __init__(self, catalog):
        self.catalog = catalog

    def classify(self, path, is_file=False):
        """Devuelve (categoria|None, nota, entrada_del_catalogo|None)."""
        np_ = os.path.normcase(path)
        best = None
        for e in self.catalog:
            k = e["key"]
            if np_ == k or np_.startswith(k + os.sep):
                if best is None or len(k) > len(best["key"]):
                    best = e
        base = os.path.basename(np_)
        weak = best is None or best["cat"] in ("caution", "personal")

        if is_file:
            if base == "hiberfil.sys":
                return (
                    "tool",
                    "Hibernación / Inicio rápido. Se quita con 'powercfg /h off' (cmd como admin).",
                    None,
                )
            if base in ("pagefile.sys", "swapfile.sys"):
                return (
                    "keep",
                    "Memoria virtual. Se ajusta en Configuración avanzada del sistema; no borrar.",
                    None,
                )
            if base == "memory.dmp":
                return (
                    "tool",
                    "Volcado de memoria tras un pantallazo azul. Se limpia con el Liberador de espacio.",
                    None,
                )
            if (
                base.endswith(".vhdx")
                or base.endswith(".vmdk")
                or base.endswith(".vdi")
            ):
                return (
                    "keep",
                    "Disco virtual (WSL, Docker o máquina virtual). Borrarlo elimina todo su contenido.",
                    None,
                )
            ext = os.path.splitext(base)[1]
            if weak and ext in self.BIG_USER_EXT:
                return (
                    "caution",
                    "Archivo grande tuyo: borralo solo si sabés que ya no lo necesitás.",
                    None,
                )
        else:
            if base == "node_modules" and weak:
                return (
                    "caution",
                    "Dependencias de un proyecto. Se regeneran con 'npm install'. Borrá solo de proyectos que no uses.",
                    None,
                )
        if best:
            return best["cat"], best["note"], best
        return None, "", None


# ----------------------------------------------------------------------------
# Interfaz
# ----------------------------------------------------------------------------
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("1180x720")
        self.minsize(960, 560)

        self.classifier = Classifier(build_catalog())
        self.res = None
        self.scan_thread = None
        self.maps = {}  # treeview -> {iid: ruta}
        self.clean_entries = {}  # iid -> entrada del catálogo / sintética
        self.dummies = set()
        self.file_sizes = {}
        self.actual_paths = {}
        self.del_results = []
        self.last_permanent = False
        self.busy = False
        self.blocked = blocked_paths()
        self.excluded = [
            p for p in load_config().get("excluded", []) if isinstance(p, str)
        ]

        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Treeview", rowheight=24)
        self._build_ui()

    # ---------- construcción ----------
    def _build_ui(self):
        drives = list_drives()
        sysdrive = os.environ.get("SystemDrive", "C:") + "\\"
        self.mode_var = tk.StringVar(value="drive")  # all | drive | folder
        self.drive_var = tk.StringVar(
            value=(
                sysdrive if sysdrive in drives else (drives[0] if drives else sysdrive)
            )
        )
        self.folder_var = tk.StringVar(value="")
        bold = ("Segoe UI", 9, "bold")

        panel = ttk.LabelFrame(self, text=" Configuración del análisis ", padding=10)
        panel.pack(fill="x", padx=10, pady=(8, 4))
        panel.columnconfigure(0, weight=3)
        panel.columnconfigure(1, weight=2)

        # --- columna izquierda: qué analizar ---
        src = ttk.Frame(panel)
        src.grid(row=0, column=0, sticky="nsew", padx=(0, 18))
        src.columnconfigure(1, weight=1)
        ttk.Label(src, text="Qué analizar", font=bold).grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 4)
        )
        ttk.Radiobutton(
            src, text="Todos los discos fijos", variable=self.mode_var, value="all"
        ).grid(row=1, column=0, columnspan=3, sticky="w")
        ttk.Radiobutton(
            src, text="Un disco:", variable=self.mode_var, value="drive"
        ).grid(row=2, column=0, sticky="w", pady=3)
        self.combo = ttk.Combobox(
            src,
            textvariable=self.drive_var,
            values=drives or [sysdrive],
            state="readonly",
            width=8,
        )
        self.combo.grid(row=2, column=1, sticky="w", padx=6)
        self.combo.bind("<<ComboboxSelected>>", lambda _e: self.mode_var.set("drive"))
        ttk.Radiobutton(
            src, text="Una carpeta:", variable=self.mode_var, value="folder"
        ).grid(row=3, column=0, sticky="w")
        ttk.Entry(src, textvariable=self.folder_var, state="readonly").grid(
            row=3, column=1, sticky="ew", padx=6
        )
        ttk.Button(src, text="Examinar…", command=self.choose_folder).grid(
            row=3, column=2
        )

        # --- columna derecha: carpetas excluidas ---
        exc = ttk.Frame(panel)
        exc.grid(row=0, column=1, sticky="nsew")
        exc.columnconfigure(0, weight=1)
        exc.rowconfigure(1, weight=1)
        ttk.Label(exc, text="Carpetas excluidas (no se analizan)", font=bold).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 4)
        )
        self.excl_list = tk.Listbox(
            exc, height=4, selectmode="extended", activestyle="none"
        )
        sb = ttk.Scrollbar(exc, orient="vertical", command=self.excl_list.yview)
        self.excl_list.configure(yscrollcommand=sb.set)
        self.excl_list.grid(row=1, column=0, sticky="nsew")
        sb.grid(row=1, column=1, sticky="ns")
        btns = ttk.Frame(exc)
        btns.grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Button(btns, text="Agregar…", command=self.pick_exclusion).pack(side="left")
        ttk.Button(btns, text="Quitar", command=self.remove_exclusions).pack(
            side="left", padx=6
        )
        self._refresh_exclusions()

        # --- fila inferior: acciones ---
        act = ttk.Frame(panel)
        act.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        self.btn_scan = ttk.Button(act, text="Escanear", command=self.start_scan)
        self.btn_scan.pack(side="left")
        self.btn_cancel = ttk.Button(
            act, text="Cancelar", command=self.cancel_scan, state="disabled"
        )
        self.btn_cancel.pack(side="left", padx=6)
        ttk.Button(
            act,
            text="Almacenamiento de Windows",
            command=lambda: os.startfile("ms-settings:storagesense"),
        ).pack(side="right")
        if not is_admin():
            ttk.Button(
                act, text="Reiniciar como administrador", command=self.restart_admin
            ).pack(side="right", padx=6)

        self.progress = ttk.Progressbar(self, mode="indeterminate")
        self.progress.pack(fill="x", padx=10)
        self.status = tk.StringVar(value="Elegí qué analizar y tocá «Escanear».")
        ttk.Label(self, textvariable=self.status, padding=(10, 4)).pack(fill="x")

        # leyenda
        legend = ttk.Frame(self, padding=(10, 0))
        legend.pack(fill="x")
        for c in ("safe", "tool", "caution", "keep", "personal"):
            tk.Label(legend, text="■ " + CAT_LABEL[c], fg=CAT_COLOR[c]).pack(
                side="left", padx=(0, 14)
            )
        self.btn_delete = ttk.Button(
            legend, text="Eliminar seleccionado…", command=self.delete_selected
        )
        self.btn_delete.pack(side="right")
        self.perm_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            legend, text="Borrar definitivamente (sin Papelera)", variable=self.perm_var
        ).pack(side="right", padx=10)

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=10, pady=8)

        # Pestaña 1: explorador
        f1 = ttk.Frame(self.nb)
        self.nb.add(f1, text="Explorador de carpetas")
        self.tree = self._make_tree(
            f1,
            ("size", "pct", "cls", "note"),
            ("Tamaño", "% del padre", "Clasificación", "Qué es / qué hacer"),
            (100, 90, 190, 520),
            "Carpeta",
            330,
        )
        self.tree.bind("<<TreeviewOpen>>", self._on_open)

        # Pestaña 2: qué se puede borrar
        f2 = ttk.Frame(self.nb)
        self.nb.add(f2, text="Qué puedo borrar")
        bar = ttk.Frame(f2, padding=(0, 6))
        bar.pack(fill="x")
        self.clean_summary = tk.StringVar(value="")
        ttk.Label(
            bar, textvariable=self.clean_summary, font=("Segoe UI", 10, "bold")
        ).pack(side="left")
        self.btn_clean = ttk.Button(
            bar,
            text="Vaciar seleccionadas (solo las verdes)",
            command=self.clean_selected,
        )
        self.btn_clean.pack(side="right")
        ttk.Button(
            bar, text="Seleccionar todas las verdes", command=self.select_green
        ).pack(side="right", padx=6)
        self.clean_tree = self._make_tree(
            f2,
            ("size", "cls", "note"),
            ("Tamaño", "Clasificación", "Qué es / qué hacer"),
            (100, 190, 560),
            "Ubicación",
            380,
            selectmode="extended",
        )

        # Pestaña 3: archivos más grandes
        f3 = ttk.Frame(self.nb)
        self.nb.add(f3, text="Archivos más grandes")
        self.files_tree = self._make_tree(
            f3,
            ("size", "cls", "note"),
            ("Tamaño", "Clasificación", "Qué es / qué hacer"),
            (100, 190, 480),
            "Archivo",
            460,
        )
        self.tab_trees = {
            str(f1): self.tree,
            str(f2): self.clean_tree,
            str(f3): self.files_tree,
        }

        ttk.Label(
            self,
            padding=(10, 0, 10, 8),
            foreground="#555",
            text=(
                "Tamaños = bytes lógicos de los archivos. WinSxS puede verse más grande de lo real (enlaces duros). "
                "Doble clic en una fila abre la ubicación. Clic derecho: copiar ruta o excluir carpeta."
            ),
        ).pack(fill="x")

    def _make_tree(
        self, parent, cols, heads, widths, tree_head, tree_w, selectmode="extended"
    ):
        wrap = ttk.Frame(parent)
        wrap.pack(fill="both", expand=True)
        t = ttk.Treeview(wrap, columns=cols, selectmode=selectmode)
        t.heading("#0", text=tree_head, anchor="w")
        t.column("#0", width=tree_w, stretch=False)
        for c, h, w in zip(cols, heads, widths):
            t.heading(c, text=h, anchor="w")
            t.column(
                c,
                width=w,
                anchor="e" if c in ("size", "pct") else "w",
                stretch=(c == "note"),
            )
        vs = ttk.Scrollbar(wrap, orient="vertical", command=t.yview)
        t.configure(yscrollcommand=vs.set)
        t.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")
        for c, color in CAT_COLOR.items():
            t.tag_configure(c, foreground=color)
        self.maps[t] = {}
        t.bind("<Double-1>", lambda ev, tr=t: self._open_selected(tr))
        t.bind("<Button-3>", lambda ev, tr=t: self._context_menu(ev, tr))
        t.bind("<Delete>", lambda ev: self.delete_selected())
        return t

    # ---------- acciones generales ----------
    def _path_of(self, tree):
        sel = tree.selection()
        return self.maps[tree].get(sel[0]) if sel else None

    def _open_selected(self, tree):
        p = self._path_of(tree)
        if p:
            open_location(p)

    def _context_menu(self, ev, tree):
        iid = tree.identify_row(ev.y)
        if not iid:
            return
        if iid not in tree.selection():
            tree.selection_set(iid)
        path = self.maps[tree].get(iid)
        if not path:
            return
        m = tk.Menu(self, tearoff=0)
        m.add_command(
            label="Abrir en el Explorador", command=lambda: open_location(path)
        )
        m.add_command(
            label="Copiar ruta",
            command=lambda: (self.clipboard_clear(), self.clipboard_append(path)),
        )
        m.add_separator()
        if os.path.isdir(path):
            m.add_command(
                label="Excluir esta carpeta de los análisis",
                command=lambda: self._exclude_from_menu(path),
            )
        m.add_command(label="Eliminar…", command=self.delete_selected)
        m.tk_popup(ev.x_root, ev.y_root)

    def restart_admin(self):
        if relaunch_as_admin():
            self.destroy()
        else:
            messagebox.showerror(APP_TITLE, "No se pudo reiniciar como administrador.")

    # ---------- opciones del análisis ----------
    def choose_folder(self):
        current = self.folder_var.get()
        initial = current if os.path.isdir(current) else os.path.expanduser("~")
        path = filedialog.askdirectory(
            title="Elegí la carpeta a analizar", initialdir=initial, mustexist=True
        )
        if path:
            self.folder_var.set(os.path.normpath(path))
            self.mode_var.set("folder")

    def _refresh_exclusions(self):
        self.excl_list.delete(0, "end")
        for p in self.excluded:
            self.excl_list.insert("end", p)

    def add_exclusion(self, path):
        path = os.path.normpath(path)
        _, tail = os.path.splitdrive(path)
        if tail in ("", "\\", "/"):
            messagebox.showwarning(
                APP_TITLE, "No se puede excluir un disco completo. Elegí una carpeta."
            )
            return False
        key = os.path.normcase(path)
        if any(os.path.normcase(x) == key for x in self.excluded):
            return False
        self.excluded.append(path)
        save_config({"excluded": self.excluded})
        self._refresh_exclusions()
        return True

    def pick_exclusion(self):
        initial = (
            self.folder_var.get()
            if self.mode_var.get() == "folder" and os.path.isdir(self.folder_var.get())
            else os.path.expanduser("~")
        )
        path = filedialog.askdirectory(
            title="Carpeta a excluir del análisis", initialdir=initial, mustexist=True
        )
        if path:
            self.add_exclusion(path)

    def remove_exclusions(self):
        sel = list(self.excl_list.curselection())
        if not sel:
            messagebox.showinfo(
                APP_TITLE,
                "Seleccioná en la lista las carpetas que querés volver a incluir.",
            )
            return
        for i in reversed(sel):
            self.excluded.pop(i)
        save_config({"excluded": self.excluded})
        self._refresh_exclusions()

    def _exclude_from_menu(self, path):
        if self.add_exclusion(path):
            self.status.set(f"Excluida: {path}. Se aplica la próxima vez que escanees.")

    # ---------- escaneo ----------
    def start_scan(self):
        if self.busy or (self.scan_thread and self.scan_thread.is_alive()):
            return
        mode = self.mode_var.get()
        if mode == "all":
            roots = list_drives()
        elif mode == "drive":
            roots = [self.drive_var.get()]
        else:
            if not self.folder_var.get():
                messagebox.showinfo(
                    APP_TITLE, "Elegí una carpeta con «Examinar…» antes de escanear."
                )
                return
            roots = [os.path.normpath(self.folder_var.get())]
        missing = [x for x in roots if not os.path.isdir(x)]
        if missing or not roots:
            messagebox.showerror(
                APP_TITLE,
                "La ubicación no existe o no está disponible:\n"
                + "\n".join(missing or ["(ningún disco encontrado)"]),
            )
            return
        roots = [
            x for x in roots if not any(self._under(x, ex) for ex in self.excluded)
        ]
        if not roots:
            messagebox.showinfo(
                APP_TITLE,
                "Lo que elegiste está dentro de una carpeta excluida. "
                "Sacala de «Exclusiones» para poder analizarla.",
            )
            return
        self.res = ScanResult()
        self.file_sizes = {}
        self.clean_entries = {}
        for t in (self.tree, self.clean_tree, self.files_tree):
            t.delete(*t.get_children())
            self.maps[t].clear()
        self.dummies.clear()
        self.clean_summary.set("")
        self.btn_scan.config(state="disabled")
        self.btn_cancel.config(state="normal")
        self.progress.start(12)
        self.scan_thread = threading.Thread(
            target=scan, args=(self.res, roots, list(self.excluded)), daemon=True
        )
        self.scan_thread.start()
        self.after(150, self._poll_scan)

    def cancel_scan(self):
        if self.res:
            self.res.cancel = True

    def _poll_scan(self):
        r = self.res
        if self.scan_thread.is_alive():
            skipped_txt = f" · {num(r.skipped)} omitidas" if r.skipped else ""
            self.status.set(
                f"Escaneando… {num(r.dirs)} carpetas · {num(r.files)} archivos{skipped_txt} · {r.current[:100]}"
            )
            self.after(150, self._poll_scan)
        else:
            self._scan_finished()

    def _scan_finished(self):
        self.progress.stop()
        self.btn_scan.config(state="normal")
        self.btn_cancel.config(state="disabled")
        r = self.res
        if r.cancel:
            self.status.set("Escaneo cancelado.")
            return
        skipped_txt = (
            f" · {num(r.skipped)} omitidas por lista negra" if r.skipped else ""
        )
        self.status.set(
            f"Listo: {num(r.dirs)} carpetas y {num(r.files)} archivos analizados{skipped_txt}. "
            f"{num(r.errors)} elementos sin acceso"
            + ("" if is_admin() else " (ejecutá como administrador para ver más)")
            + "."
            + (
                f" Se omitieron {num(r.skipped)} carpeta(s) excluida(s)."
                if r.skipped
                else ""
            )
        )
        self._fill_tree()
        self._fill_cleanup()
        self._fill_files()

    # ---------- pestaña 1 ----------
    def _fill_tree(self):
        r = self.res
        for root in sorted(r.roots, key=lambda p: -r.total.get(p, 0)):
            note = ""
            try:
                du = shutil.disk_usage(root)
                if os.path.splitdrive(root)[1] in ("", "\\", "/"):
                    note = f"Disco: {fmt(du.used)} usados de {fmt(du.total)}"
                else:
                    note = f"Carpeta analizada. El disco tiene {fmt(du.free)} libres."
            except OSError:
                pass
            self._insert_node(
                "", root, label=root, pct="", note_override=note, root=True
            )

    def _insert_node(
        self, parent_iid, path, label=None, pct="", note_override=None, root=False
    ):
        r = self.res
        c, note, _ = self.classifier.classify(path)
        values = (
            fmt(r.total.get(path, 0)),
            pct,
            CAT_LABEL.get(c, ""),
            note_override if note_override is not None else note,
        )
        iid = self.tree.insert(
            parent_iid,
            "end",
            text=label or os.path.basename(path) or path,
            values=values,
            tags=(c,) if c else (),
        )
        self.maps[self.tree][iid] = path
        if r.children.get(path):
            d = self.tree.insert(iid, "end", text="…")
            self.dummies.add(d)
        if root:
            self.tree.item(iid, open=False)
        return iid

    def _on_open(self, _ev):
        iid = self.tree.focus()
        kids = self.tree.get_children(iid)
        if len(kids) == 1 and kids[0] in self.dummies:
            self.dummies.discard(kids[0])
            self.tree.delete(kids[0])
            self._populate_children(iid)

    def _populate_children(self, iid):
        r = self.res
        path = self.maps[self.tree][iid]
        parent_total = max(r.total.get(path, 0), 1)
        kids = sorted(r.children.get(path, []), key=lambda p: -r.total.get(p, 0))
        for p in kids[:MAX_CHILDREN_SHOWN]:
            pct = f"{r.total.get(p, 0) * 100.0 / parent_total:.1f} %".replace(".", ",")
            self._insert_node(iid, p, pct=pct)
        if len(kids) > MAX_CHILDREN_SHOWN:
            rest = sum(r.total.get(p, 0) for p in kids[MAX_CHILDREN_SHOWN:])
            self.tree.insert(
                iid,
                "end",
                text=f"… {num(len(kids) - MAX_CHILDREN_SHOWN)} carpetas más",
                values=(fmt(rest), "", "", ""),
            )
        own = r.own.get(path, 0)
        if own >= MIN_FILE_FOR_TOP:
            pct = f"{own * 100.0 / parent_total:.1f} %".replace(".", ",")
            self.tree.insert(
                iid,
                "end",
                text="[archivos sueltos en esta carpeta]",
                values=(
                    fmt(own),
                    pct,
                    "",
                    "Archivos directamente dentro de esta carpeta.",
                ),
            )

    # ---------- pestaña 2 ----------
    def _fill_cleanup(self):
        r = self.res
        listed = [e for e in self.classifier.catalog if e["listed"]]
        needed = {e["key"] for e in listed}
        found, actual = {}, {}
        for p, s in r.total.items():
            k = os.path.normcase(p)
            if k in needed:
                found[k] = s
                actual[k] = p
        self.actual_paths = actual
        rows, seen = [], set()
        for e in listed:
            if e["key"] in seen or found.get(e["key"], 0) <= 0:
                continue
            seen.add(e["key"])
            rows.append((found[e["key"]], e))
        for p in r.node_modules:
            s = r.total.get(p, 0)
            if s > 0:
                c, note, _ = self.classifier.classify(p)
                rows.append(
                    (
                        s,
                        {
                            "path": p,
                            "key": os.path.normcase(p),
                            "cat": "caution",
                            "note": note,
                            "action": None,
                            "listed": True,
                        },
                    )
                )
        rows.sort(key=lambda x: -x[0])

        deletable = 0
        for size, e in rows:
            iid = self.clean_tree.insert(
                "",
                "end",
                text=e["path"],
                values=(fmt(size), CAT_LABEL[e["cat"]], e["note"]),
                tags=(e["cat"],),
            )
            self.maps[self.clean_tree][iid] = self.actual_paths.get(e["key"], e["path"])
            self.clean_entries[iid] = (e, size)
        self._update_clean_summary()

    def select_green(self):
        greens = [
            i
            for i, (e, _) in self.clean_entries.items()
            if e["action"] == "delete" and self.clean_tree.exists(i)
        ]
        self.clean_tree.selection_set(greens)

    def clean_selected(self):
        sel = [i for i in self.clean_tree.selection() if i in self.clean_entries]
        todo = [
            (i, *self.clean_entries[i])
            for i in sel
            if self.clean_entries[i][0]["action"] == "delete"
        ]
        skipped = len(sel) - len(todo)
        if not todo:
            messagebox.showinfo(
                APP_TITLE,
                "Seleccioná al menos una fila verde («Se puede borrar»).\n"
                "Las demás se hacen con las herramientas de Windows o a criterio tuyo.",
            )
            return
        total = sum(s for _, _, s in todo)
        msg = (
            f"Se va a vaciar el contenido de {len(todo)} carpeta(s) (≈ {fmt(total)}).\n\n"
            "Conviene cerrar antes navegadores, Discord y Spotify para liberar más. "
            "Lo que esté en uso se saltea. Los archivos NO van a la Papelera.\n\n¿Continuar?"
        )
        if skipped:
            msg = (
                f"({skipped} fila(s) no borrables desde acá se van a ignorar)\n\n" + msg
            )
        if not messagebox.askyesno(APP_TITLE, msg):
            return
        if self.busy:
            return
        self.busy = True
        self.btn_clean.config(state="disabled")
        self.status.set("Limpiando…")
        self.clean_result = []

        def work():
            for iid, e, before in todo:
                delete_contents(e["path"])
                self.clean_result.append((iid, before, dir_size(e["path"])))

        self.clean_thread = threading.Thread(target=work, daemon=True)
        self.clean_thread.start()
        self.after(300, self._poll_clean)

    def _poll_clean(self):
        if self.clean_thread.is_alive():
            self.after(300, self._poll_clean)
            return
        freed = 0
        for iid, before, after in self.clean_result:
            removed = max(before - after, 0)
            freed += removed
            path = self.maps[self.clean_tree].get(iid)
            if path:
                self._shrink_dir(path, removed, new_total=after)
            if self.clean_tree.exists(iid):
                vals = list(self.clean_tree.item(iid, "values"))
                vals[0] = fmt(after)
                self.clean_tree.item(iid, values=vals)
                if iid in self.clean_entries:
                    self.clean_entries[iid] = (self.clean_entries[iid][0], after)
        self._refresh_tree_values()
        self._update_clean_summary()
        self.busy = False
        self.btn_clean.config(state="normal")
        self.status.set(f"Listo. Se liberaron ≈ {fmt(freed)}.")
        messagebox.showinfo(
            APP_TITLE,
            f"Se liberaron ≈ {fmt(freed)}.\n\n"
            "Lo que quedó es porque estaba en uso o requiere administrador.",
        )

    # ---------- eliminar carpeta / archivo ----------
    @staticmethod
    def _under(path, base):
        a = os.path.normcase(path).rstrip("\\/")
        b = os.path.normcase(base).rstrip("\\/")
        return a == b or a.startswith(b + os.sep)

    def _current_tree(self):
        return self.tab_trees.get(self.nb.select(), self.tree)

    def protection_reason(self, path):
        np_ = os.path.normcase(path).rstrip("\\/")
        _, tail = os.path.splitdrive(path)
        if tail in ("", "\\", "/"):
            return "Es la raíz de un disco."
        if np_ in self.blocked:
            return "Es una carpeta base de Windows o de tu perfil: borrarla rompe programas y configuraciones."
        c, note, _ = self.classifier.classify(path, is_file=os.path.isfile(path))
        if c == "keep":
            return (
                "Es una parte crítica del sistema o de los programas instalados. "
                + note
            )
        for e in self.classifier.catalog:
            if e["cat"] == "keep" and e["key"].startswith(np_ + os.sep):
                return (
                    "Contiene carpetas críticas del sistema (por ejemplo «"
                    + os.path.basename(e["path"])
                    + "»)."
                )
        return None

    def delete_selected(self):
        if self.busy or not self.res:
            return
        tree = self._current_tree()
        paths = []
        for iid in tree.selection():
            p = self.maps[tree].get(iid)
            if p and p not in paths:
                paths.append(p)
        if not paths:
            messagebox.showinfo(
                APP_TITLE, "Primero seleccioná una carpeta o un archivo de la lista."
            )
            return
        # si hay una carpeta y algo dentro de ella, alcanza con la carpeta
        paths = [
            p for p in paths if not any(q != p and self._under(p, q) for q in paths)
        ]

        ok, blocked = [], []
        for p in paths:
            why = self.protection_reason(p)
            (blocked if why else ok).append((p, why))
        if not ok:
            messagebox.showwarning(
                APP_TITLE,
                "Esto está protegido y no se puede eliminar desde el programa:\n\n"
                + "\n".join(f"• {p}\n   {w}" for p, w in blocked[:5]),
            )
            return

        items, cats = [], set()
        for p, _ in ok:
            size = self.res.total.get(p, self.file_sizes.get(p, 0))
            c, _, _ = self.classifier.classify(p, is_file=not os.path.isdir(p))
            cats.add(c)
            items.append((p, size))
        total = sum(sz for _, sz in items)
        permanent = bool(self.perm_var.get())

        lines = [f"• {p}  ({fmt(sz)})" for p, sz in items[:6]]
        if len(items) > 6:
            lines.append(f"… y {len(items) - 6} más")
        msg = (
            f"¿Eliminar {len(items)} elemento(s) (≈ {fmt(total)})?\n\n"
            + "\n".join(lines)
            + "\n\n"
        )
        if permanent:
            msg += "Se eliminará DEFINITIVAMENTE: no pasa por la Papelera y no se puede deshacer."
        else:
            msg += (
                "Se enviará a la Papelera de reciclaje. El espacio se libera recién cuando la vacíes "
                "(lo que sea demasiado grande para la Papelera puede eliminarse directamente)."
            )
        if "personal" in cats:
            msg += "\n\nAtención: incluye archivos tuyos."
        if "tool" in cats:
            msg += "\n\nAtención: esto se hace mejor con la herramienta de Windows; desde acá puede fallar por permisos."
        if "caution" in cats:
            msg += "\n\nAtención: revisá bien qué es antes de borrar; puede haber configuraciones de programas."
        if None in cats:
            msg += "\n\nAtención: hay elementos sin clasificar. Asegurate de saber qué son."
        if blocked:
            msg += f"\n\n({len(blocked)} elemento(s) protegidos se omiten.)"
        if not messagebox.askyesno(APP_TITLE, msg, icon="warning", default="no"):
            return

        self.busy = True
        self.last_permanent = permanent
        self.btn_delete.config(state="disabled")
        self.status.set("Eliminando…")
        self.del_results = []
        self.del_thread = threading.Thread(
            target=self._delete_worker, args=(items, permanent), daemon=True
        )
        self.del_thread.start()
        self.after(250, self._poll_delete)

    def _delete_worker(self, items, permanent):
        for path, before in items:
            try:
                err = remove_path(path) if permanent else recycle_path(path)
            except Exception as exc:
                err = str(exc)
            exists = os.path.lexists(path)
            if exists and os.path.isdir(path) and not os.path.islink(path):
                remaining = dir_size(path)
            else:
                remaining = before if exists else 0
            self.del_results.append((path, before, remaining, exists, err))

    def _poll_delete(self):
        if self.del_thread.is_alive():
            self.after(250, self._poll_delete)
            return
        freed, failed = 0, []
        for path, before, remaining, exists, err in self.del_results:
            freed += max(before - remaining, 0)
            self._apply_deletion(path, before, remaining)
            if exists:
                failed.append((path, err))
        self._refresh_tree_values()
        self._update_clean_summary()
        self.busy = False
        self.btn_delete.config(state="normal")
        if self.last_permanent:
            self.status.set(f"Se eliminaron ≈ {fmt(freed)} definitivamente.")
        else:
            self.status.set(
                f"Se enviaron ≈ {fmt(freed)} a la Papelera. Vaciala para recuperar el espacio."
            )
        if failed:
            detail = "\n".join(
                f"• {p}\n   {e or 'En uso o sin permisos.'}" for p, e in failed[:5]
            )
            messagebox.showwarning(
                APP_TITLE,
                "No se pudo eliminar por completo:\n\n"
                + detail
                + "\n\nProbá cerrar los programas que lo usen o ejecutar como administrador. "
                "Los tamaños de esas carpetas quedaron actualizados con lo que sobró.",
            )

    def _shrink_dir(self, path, removed, new_total=None):
        """Resta `removed` bytes a todas las carpetas que contienen `path`."""
        r = self.res
        if new_total is not None and path in r.total:
            r.total[path] = new_total
        a = os.path.dirname(path)
        while a and a in r.total:
            r.total[a] = max(r.total[a] - removed, 0)
            nxt = os.path.dirname(a)
            if nxt == a:
                break
            a = nxt

    def _apply_deletion(self, path, before, remaining):
        r = self.res
        removed = max(before - remaining, 0)
        was_dir = path in r.total
        exists = os.path.lexists(path)
        parent = os.path.dirname(path)
        self._shrink_dir(path, removed)
        if not exists:
            if was_dir:
                stack = [path]
                while stack:
                    d = stack.pop()
                    stack.extend(r.children.pop(d, []))
                    r.total.pop(d, None)
                    r.own.pop(d, None)
                siblings = r.children.get(parent)
                if siblings and path in siblings:
                    siblings.remove(path)
            elif parent in r.own:
                r.own[parent] = max(r.own[parent] - removed, 0)
        elif was_dir:
            r.total[path] = remaining

        # ranking de archivos grandes y carpetas node_modules
        r.top_files = [
            t
            for t in r.top_files
            if not self._under(t[1], path) or os.path.lexists(t[1])
        ]
        heapq.heapify(r.top_files)
        r.node_modules = [
            p for p in r.node_modules if not self._under(p, path) or os.path.lexists(p)
        ]
        for p in [
            p
            for p in self.file_sizes
            if self._under(p, path) and not os.path.lexists(p)
        ]:
            self.file_sizes.pop(p, None)

        # sacar las filas de las tres listas
        for t in (self.tree, self.clean_tree, self.files_tree):
            m = self.maps[t]
            for iid, p in list(m.items()):
                if self._under(p, path) and not os.path.lexists(p):
                    if t.exists(iid):
                        t.delete(iid)
                    m.pop(iid, None)

        # filas de "Qué puedo borrar" que contienen lo eliminado: bajar su tamaño
        np_ = os.path.normcase(path).rstrip("\\/")
        for iid, (e, size) in list(self.clean_entries.items()):
            if not self.clean_tree.exists(iid):
                self.clean_entries.pop(iid, None)
                continue
            if removed and np_.startswith(e["key"] + os.sep):
                size = max(size - removed, 0)
                self.clean_entries[iid] = (e, size)
                vals = list(self.clean_tree.item(iid, "values"))
                vals[0] = fmt(size)
                self.clean_tree.item(iid, values=vals)

    def _refresh_tree_values(self):
        """Actualiza tamaños y porcentajes del explorador con los totales vigentes."""
        r, t, m = self.res, self.tree, self.maps[self.tree]

        def walk(iid, parent_path):
            for k in t.get_children(iid):
                p = m.get(k)
                if p is None:
                    continue
                if p in r.total:
                    vals = list(t.item(k, "values"))
                    vals[0] = fmt(r.total[p])
                    if parent_path is not None:
                        pt = max(r.total.get(parent_path, 0), 1)
                        vals[1] = f"{r.total[p] * 100.0 / pt:.1f} %".replace(".", ",")
                    t.item(k, values=vals)
                walk(k, p)

        walk("", None)

    def _update_clean_summary(self):
        deletable = sum(
            size for e, size in self.clean_entries.values() if e["action"] == "delete"
        )
        self.clean_summary.set(
            f"Podés liberar ahora desde acá: {fmt(deletable)}  "
            f"(el resto son pistas para hacerlo con herramientas de Windows)"
        )

    # ---------- pestaña 3 ----------
    def _fill_files(self):
        for size, path in sorted(self.res.top_files, reverse=True):
            c, note, _ = self.classifier.classify(path, is_file=True)
            iid = self.files_tree.insert(
                "",
                "end",
                text=path,
                values=(fmt(size), CAT_LABEL.get(c, ""), note),
                tags=(c,) if c else (),
            )
            self.maps[self.files_tree][iid] = path
            self.file_sizes[path] = size


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(
            1
        )  # texto nítido en pantallas HiDPI
    except Exception:
        pass
    App().mainloop()


if __name__ == "__main__":
    main()
