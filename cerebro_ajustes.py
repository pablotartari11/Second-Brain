#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Menú de configuración del segundo cerebro (lo abre cerebro_gui.py).

Se abre desde el ícono de la bandeja → «Configuración…», diciendo «abre la configuración», o con un atajo
opcional (TECLA_AJUSTES). Lo que cambies se guarda en:
  ~/.segundo_cerebro/ajustes.json        atajos, palabra de activación, voz, modelos...
  ~/.segundo_cerebro/personalidad.json   cómo habla (nombre, trato, tono, largo, preguntas, tus palabras)

La mayoría de los cambios se aplican al instante. Los que necesitan reiniciar (el modelo de reconocimiento de
voz) te lo avisa y te ofrece reiniciar.

Este módulo no importa a cerebro_gui.py: recibe ese módulo como parámetro (`gui`), así no hay importaciones
circulares ni dos copias del programa en memoria.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import segundo_cerebro as sc

AJUSTES_PATH = sc.CARPETA / "ajustes.json"

# =============================== VALIDADORES ===============================

_MODS = ("<ctrl>", "<alt>", "<shift>", "<cmd>")
_ESPECIALES_QT = {"Space": "<space>", "Return": "<enter>", "Enter": "<enter>", "Esc": "<esc>", "Tab": "<tab>",
                  "Backspace": "<backspace>", "Del": "<delete>", "Ins": "<insert>", "Home": "<home>",
                  "End": "<end>", "PgUp": "<page_up>", "PgDown": "<page_down>", "Up": "<up>", "Down": "<down>",
                  "Left": "<left>", "Right": "<right>"}
_MODS_QT = {"Ctrl": "<ctrl>", "Alt": "<alt>", "Shift": "<shift>", "Meta": "<cmd>"}
_HUMANO = {"<ctrl>": "Ctrl", "<alt>": "Alt", "<shift>": "Mayús", "<cmd>": "Windows", "<space>": "Espacio",
           "<enter>": "Enter", "<esc>": "Esc", "<tab>": "Tab", "<backspace>": "Retroceso", "<delete>": "Supr",
           "<insert>": "Insert", "<home>": "Inicio", "<end>": "Fin", "<page_up>": "RePág",
           "<page_down>": "AvPág", "<up>": "↑", "<down>": "↓", "<left>": "←", "<right>": "→"}


def qt_a_pynput(texto):
    """'Ctrl+Alt+Space' (lo que entrega Qt) → '<ctrl>+<alt>+<space>' (lo que entiende pynput). None si no se puede."""
    if not texto or texto.endswith("+"):
        return None
    mods, tecla = [], None
    for p in texto.split("+"):
        if p in _MODS_QT:
            mods.append(_MODS_QT[p])
        elif tecla is None:
            tecla = p
        else:
            return None
    if tecla is None:
        return None
    if tecla in _ESPECIALES_QT:
        t = _ESPECIALES_QT[tecla]
    elif re.fullmatch(r"F([1-9]|1\d|2[0-4])", tecla):
        t = f"<{tecla.lower()}>"
    elif len(tecla) == 1 and tecla.isprintable() and tecla != " ":
        t = tecla.lower()
    else:
        return None
    return "+".join([m for m in _MODS if m in mods] + [t])


def pynput_a_qt(texto):
    """Lo contrario: para mostrar el atajo actual en el campo de captura."""
    inverso = {v: k for k, v in _MODS_QT.items()}
    inverso.update({"<space>": "Space", "<enter>": "Return", "<esc>": "Esc", "<tab>": "Tab",
                    "<backspace>": "Backspace", "<delete>": "Del", "<insert>": "Ins", "<home>": "Home",
                    "<end>": "End", "<page_up>": "PgUp", "<page_down>": "PgDown", "<up>": "Up",
                    "<down>": "Down", "<left>": "Left", "<right>": "Right"})
    partes = []
    for p in (texto or "").split("+"):
        if p in inverso:
            partes.append(inverso[p])
        elif re.fullmatch(r"<f\d+>", p):
            partes.append(p[1:-1].upper())
        else:
            partes.append(p.upper() if len(p) == 1 else p)
    return "+".join(partes)


def pynput_a_humano(texto):
    if not texto:
        return "(sin atajo)"
    out = []
    for p in texto.split("+"):
        if p in _HUMANO:
            out.append(_HUMANO[p])
        elif re.fullmatch(r"<f\d+>", p):
            out.append(p[1:-1].upper())
        else:
            out.append(p.upper())
    return "+".join(out)


def validar_atajo(texto):
    """None si sirve; si no, el motivo. Los atajos son globales: se exige algo poco probable de chocar con
    otros programas (dos modificadores y una tecla, o una tecla de función)."""
    if not texto or not isinstance(texto, str):
        return "Elige una combinación de teclas."
    partes = texto.split("+")
    tecla = partes[-1]
    mods = [p for p in partes[:-1] if p in _MODS]
    if len(mods) != len(partes) - 1 or tecla in _MODS:
        return "La combinación no es válida."
    if re.fullmatch(r"<f\d+>", tecla):
        return None
    if len(set(mods)) >= 2:
        return None
    return ("Usa dos teclas modificadoras (Ctrl, Alt, Mayús) más una tecla —por ejemplo Ctrl+Alt+T— o una tecla "
            "de función (F1 a F12), para no pisar los atajos de otros programas.")


def _bool(v):
    if isinstance(v, bool):
        return v
    raise ValueError("no es sí/no")


def _num(minimo, maximo, tipo=float):
    def f(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError("no es un número")
        v = tipo(v)
        if not minimo <= v <= maximo:
            raise ValueError("fuera de rango")
        return v
    return f


def _texto(v):
    if isinstance(v, str) and v.strip():
        return v.strip()
    raise ValueError("texto vacío")


def _texto_o_none(v):
    return None if v is None else _texto(v)


def _int_o_none(v):
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise ValueError("número inválido")
    return v


def _lista_texto(v):
    if not isinstance(v, list):
        raise ValueError("no es una lista")
    out = [str(x).strip() for x in v if str(x).strip()]
    if not out:
        raise ValueError("lista vacía")
    return out


def _atajo(opcional):
    def f(v):
        if v is None and opcional:
            return None
        if validar_atajo(v):
            raise ValueError("atajo inválido")
        return v
    return f


# clave guardada -> (dónde vive la variable: "gui" = cerebro_gui.py, "core" = segundo_cerebro.py, nombre, validador)
CAMPOS = {
    "palabras_activacion": ("gui", "PALABRAS_ACTIVACION", _lista_texto),
    "umbral_activacion": ("gui", "UMBRAL_ACTIVACION", _num(0.5, 0.99)),
    "wake_activo": ("gui", "WAKE_ACTIVO", _bool),
    "beep": ("gui", "BEEP_ACTIVACION", _bool),
    "sesion_silencio": ("gui", "SESION_SILENCIO", _num(3, 600, int)),
    "tecla_activar": ("gui", "TECLA_ACTIVAR", _atajo(False)),
    "tecla_texto": ("gui", "TECLA_TEXTO", _atajo(False)),
    "tecla_detener": ("gui", "TECLA_DETENER", _atajo(True)),
    "tecla_ajustes": ("gui", "TECLA_AJUSTES", _atajo(True)),
    "texto_habla": ("gui", "TEXTO_HABLA", _bool),
    "texto_timeout": ("gui", "TEXTO_TIMEOUT", _num(0, 3600, int)),
    "orb_tam": ("gui", "ORB_TAM", _num(100, 600, int)),
    "panel_fondo": ("gui", "PANEL_FONDO_ALPHA", _num(0, 255, int)),
    "voz": ("core", "VOZ_ELEGIDA", _texto_o_none),
    "voz_speaker": ("core", "VOZ_SPEAKER", _int_o_none),
    "velocidad_voz": ("core", "VELOCIDAD_VOZ", _num(0.5, 2.0)),
    "whisper": ("core", "WHISPER_MODEL", _texto),
    "llm": ("core", "LLM_MODEL", _texto),
    "analisis": ("core", "ANALISIS", _bool),
    "mic": ("core", "MIC_DISPOSITIVO", _int_o_none),
    "ver_texto": ("core", "VER_TEXTO", _bool),
    "mostrar_tiempos": ("core", "MOSTRAR_TIEMPOS", _bool),
}

ATAJOS = (  # (clave, texto del menú, opcional, valor por defecto)
    ("tecla_activar", "Activar la escucha (como la palabra de activación)", False, "<ctrl>+<alt>+<space>"),
    ("tecla_texto", "Abrir / cerrar el modo texto", False, "<ctrl>+<alt>+t"),
    ("tecla_detener", "Cortar la voz y cerrar la sesión", True, None),
    ("tecla_ajustes", "Abrir esta configuración", True, None),
)

# Voces de Piper en español. No tengo verificado cuáles suenan a hombre o a mujer: el botón «Probar» las
# descarga y las reproduce para que las escuches. Puedes escribir cualquier otro nombre de voz de Piper.
VOCES = (
    ("es_MX-claude-high", "Claude · México · calidad alta"),
    ("es_AR-daniela-high", "Daniela · Argentina · calidad alta"),
    ("es_MX-ald-medium", "Ald · México"),
    ("es_ES-davefx-medium", "Davefx · España"),
    ("es_ES-sharvard-medium", "Sharvard · España (puede traer varios hablantes)"),
    ("es_ES-carlfm-x_low", "Carlfm · España (muy liviana, calidad baja)"),
    ("es_ES-mls_10246-low", "MLS 10246 · España (calidad baja)"),
    ("es_ES-mls_9972-low", "MLS 9972 · España (calidad baja)"),
)
MODELOS_WHISPER = ("tiny", "base", "small", "medium", "large-v3")
TEXTO_PRUEBA_VOZ = "Hola, así suena mi voz. ¿Te gusta como hablo?"


# ================================ PERSISTENCIA =============================

def _donde(gui, donde):
    return gui if donde == "gui" else sc


def valores_actuales(gui):
    """Los valores que hoy están en uso, con las mismas claves que ajustes.json."""
    out = {}
    for clave, (donde, var, _) in CAMPOS.items():
        mod = _donde(gui, donde)
        if hasattr(mod, var):
            out[clave] = getattr(mod, var)
    if "voz" in out and not out["voz"]:
        out["voz"] = sc.VOCES_PIPER[0]
    return out


def guardar_ajustes(gui):
    AJUSTES_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = AJUSTES_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(valores_actuales(gui), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(AJUSTES_PATH)


def cargar_ajustes(gui):
    """Lee ajustes.json y lo aplica sobre los valores por defecto. Lo que venga dañado se ignora (queda el
    valor por defecto). Devuelve los avisos, por si se quieren mostrar."""
    avisos = []
    if not AJUSTES_PATH.exists():
        return avisos
    try:
        datos = json.loads(AJUSTES_PATH.read_text(encoding="utf-8"))
        if not isinstance(datos, dict):
            raise ValueError("no es un objeto")
    except Exception as e:
        sc.log_error(e)
        return [f"No pude leer ajustes.json ({e}); uso los valores por defecto."]
    for clave, valor in datos.items():
        if clave not in CAMPOS:
            continue
        donde, var, validar = CAMPOS[clave]
        try:
            setattr(_donde(gui, donde), var, validar(valor))
        except Exception:
            avisos.append(f"Ignoré el ajuste «{clave}» (valor no válido).")
    return avisos


def aplicar_ajustes(gui, nuevos):
    """Valida, aplica a las variables en uso y guarda. Si algún valor no es válido no cambia nada."""
    ok = {}
    for clave, valor in nuevos.items():
        if clave in CAMPOS:
            ok[clave] = CAMPOS[clave][2](valor)
    for clave, valor in ok.items():
        donde, var, _ = CAMPOS[clave]
        setattr(_donde(gui, donde), var, valor)
    guardar_ajustes(gui)


def guardar_personalidad(cambios):
    """Escribe personalidad.json (el núcleo lo relee solo en el siguiente turno)."""
    datos = dict(sc.personalidad_actual())
    datos.update({k: v for k, v in cambios.items() if k in sc.PERSONALIDAD})
    sc.PERSONALIDAD_PATH.parent.mkdir(parents=True, exist_ok=True)
    sc.PERSONALIDAD_PATH.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
    sc._PERS["mtime"] = None        # fuerza a releerlo aunque el reloj del archivo no haya cambiado


def restablecer_todo():
    """Borra ajustes.json y personalidad.json. Hay que reiniciar para volver a los valores originales."""
    for f in (AJUSTES_PATH, sc.PERSONALIDAD_PATH):
        try:
            f.unlink()
        except FileNotFoundError:
            pass


# ================================== SISTEMA ================================

_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
_NOMBRE_RUN = "SegundoCerebro"


def inicio_windows_activo():
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN) as k:
            winreg.QueryValueEx(k, _NOMBRE_RUN)
            return True
    except OSError:
        return False


def fijar_inicio_windows(activo, script):
    """Registra (o quita) el programa para que arranque al iniciar sesión en Windows, sin ventana de consola."""
    if os.name != "nt":
        return False
    import winreg
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    ejecutable = pythonw if pythonw.exists() else Path(sys.executable)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN, 0, winreg.KEY_SET_VALUE) as k:
        if activo:
            winreg.SetValueEx(k, _NOMBRE_RUN, 0, winreg.REG_SZ, f'"{sys.executable}"' if getattr(sys, "frozen", False)
                              else f'"{ejecutable}" "{Path(script).resolve()}"')
        else:
            try:
                winreg.DeleteValue(k, _NOMBRE_RUN)
            except FileNotFoundError:
                pass
    return True


def reiniciar():
    """Lanza otra copia del programa (el que llama debe cerrarse enseguida)."""
    args = sys.argv[1:] if getattr(sys, "frozen", False) else sys.argv     # el .exe ya es el programa
    subprocess.Popen([sys.executable] + args)


def abrir_carpeta(ruta):
    ruta = Path(ruta)
    ruta.mkdir(parents=True, exist_ok=True)
    try:
        if os.name == "nt":
            os.startfile(str(ruta))
        else:
            subprocess.Popen(["xdg-open", str(ruta)])
    except Exception as e:
        sc.log_error(e)


def listar_microfonos():
    """[(número, nombre)] de las entradas de audio. En Windows el mismo micrófono aparece una vez por cada
    sistema de audio (MME, WASAPI...), por eso se muestra cuál es."""
    try:
        import sounddevice as sd
        apis = [a["name"] for a in sd.query_hostapis()]
        return [(i, f"{d['name']}  ({apis[d['hostapi']]})") for i, d in enumerate(sd.query_devices())
                if d.get("max_input_channels", 0) > 0]
    except Exception:
        return []


def modelos_instalados():
    try:
        return sorted(m["name"] for m in sc.http_json(sc.OLLAMA_URL + "/api/tags", timeout=2).get("models", []))
    except Exception:
        return []


def voces_conocidas():
    """[(id, texto)] con las voces sugeridas más las que ya tengas descargadas."""
    vistos = {v for v, _ in VOCES}
    extra = [(v, f"{v} (instalada)") for v in sc.voces_instaladas() if v not in vistos]
    return list(VOCES) + extra


# ================================== VENTANA ================================

try:
    from PySide6.QtCore import QTimer, Qt, Signal
    from PySide6.QtGui import QColor, QGuiApplication, QKeySequence, QPalette
    from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QKeySequenceEdit,
                                   QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
                                   QPushButton, QScrollArea, QSlider, QSpinBox, QStackedWidget, QVBoxLayout, QWidget)
    HAY_QT = True
except ImportError:
    HAY_QT = False


if HAY_QT:

    # Misma estética que la caja de escribir del panel: blanco, borde violeta y todo redondeado.
    ANCHO, ALTO = 400, 500
    ESTILO = """
    #tarjeta { background: white; border: 3px solid #7a7cff; border-radius: 24px; }
    QWidget { color: #111; font-size: 13px; }
    QScrollArea, QStackedWidget, #pagina { background: transparent; border: none; }
    #titulo { font-size: 16px; font-weight: 600; }
    #nota { color: #6b6b76; font-size: 12px; }
    #error { color: #d33; font-size: 12px; }
    QPushButton { background: #efefff; border: none; border-radius: 14px; padding: 6px 12px; min-height: 16px; }
    QPushButton:hover { background: #dedeff; }
    QPushButton:focus { border: 2px solid #7a7cff; padding: 4px 10px; }
    QPushButton:checked, QPushButton#principal { background: #7a7cff; color: white; }
    QPushButton:disabled { color: #999; }
    QPushButton#cerrar { background: transparent; font-size: 18px; padding: 0; min-width: 28px; min-height: 28px; }
    QPushButton#cerrar:hover { background: #efefff; }
    QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QListWidget {
        background: white; border: 2px solid #d5d5ff; border-radius: 12px; padding: 4px 8px;
        selection-background-color: #bcbdff; selection-color: #111; }
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus { border-color: #7a7cff; }
    QComboBox QLineEdit, QSpinBox QLineEdit, QKeySequenceEdit QLineEdit:!focus { padding: 0; }
    QComboBox QLineEdit, QSpinBox QLineEdit { border: none; }
    QComboBox::drop-down { border: none; width: 22px; }
    QKeySequenceEdit QLineEdit { border-radius: 8px; min-height: 18px; }
    QComboBox QAbstractItemView { background: white; selection-background-color: #dedeff; selection-color: #111; }
    QSlider::groove:horizontal { height: 4px; background: #d5d5ff; border-radius: 2px; }
    QSlider::sub-page:horizontal { background: #7a7cff; border-radius: 2px; }
    QSlider::handle:horizontal { width: 16px; margin: -6px 0; border-radius: 8px; background: #7a7cff; }
    QCheckBox::indicator { width: 14px; height: 14px; border: 2px solid #7a7cff; border-radius: 5px; background: white; }
    QCheckBox::indicator:checked { background: #7a7cff; }
    QCheckBox::indicator:disabled { border-color: #ccc; }
    QScrollBar:vertical { width: 6px; background: transparent; }
    QScrollBar::handle:vertical { background: #c4c4ff; border-radius: 3px; min-height: 30px; }
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
    QMessageBox { background: white; }
    QToolTip { background: white; color: #111; border: 1px solid #7a7cff; }
    """

    def _estilo():
        """ESTILO más la flecha de las listas: Qt la pide como archivo, así que se crea uno chiquito."""
        flecha = sc.CARPETA / "flecha.svg"
        try:
            sc.CARPETA.mkdir(parents=True, exist_ok=True)
            flecha.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="6">'
                              '<path d="M1 1l4 4 4-4" fill="none" stroke="#7a7cff" stroke-width="2"/></svg>',
                              encoding="utf-8")
        except OSError as e:
            sc.log_error(e)
        return ESTILO + 'QComboBox::down-arrow { image: url("%s"); }' % flecha.as_posix()

    def _nota(texto):
        """Texto de ayuda, atenuado."""
        l = QLabel(texto)
        l.setWordWrap(True)
        l.setObjectName("nota")
        return l

    def _form():
        w = QWidget()
        w.setObjectName("pagina")
        f = QFormLayout(w)
        f.setContentsMargins(2, 2, 8, 2)
        f.setVerticalSpacing(8)
        f.setRowWrapPolicy(QFormLayout.WrapAllRows)       # ventana angosta: etiqueta arriba, control abajo
        f.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        return w, f

    class CampoAtajo(QWidget):
        """Un atajo: se hace clic y se aprieta la combinación. Avisa si no sirve."""

        def __init__(self, valor, defecto, opcional):
            super().__init__()
            self.defecto, self.opcional = defecto, opcional
            caja = QVBoxLayout(self)
            caja.setContentsMargins(0, 0, 0, 0)
            lay = QHBoxLayout()
            caja.addLayout(lay)
            self.edit = QKeySequenceEdit()
            if hasattr(self.edit, "setMaximumSequenceLength"):
                self.edit.setMaximumSequenceLength(1)
            self.edit.setMinimumWidth(120)
            if hasattr(self.edit, "setPlaceholderText"):
                self.edit.setPlaceholderText("Haz clic y aprieta las teclas")
            lay.addWidget(self.edit, 1)
            b = QPushButton("Restablecer")
            b.clicked.connect(lambda: self.poner(self.defecto))
            lay.addWidget(b)
            if opcional:
                q = QPushButton("Quitar")
                q.clicked.connect(lambda: self.poner(None))
                lay.addWidget(q)
            self.aviso = QLabel()
            self.aviso.setObjectName("error")
            self.aviso.setWordWrap(True)
            caja.addWidget(self.aviso)
            self.poner(valor)
            self.edit.keySequenceChanged.connect(lambda *_: self._revisar())

        def poner(self, valor):
            self.edit.setKeySequence(QKeySequence(pynput_a_qt(valor)) if valor else QKeySequence())
            self._revisar()

        def valor(self):
            """El atajo en formato pynput, None si está vacío, o False si la combinación no es usable."""
            texto = self.edit.keySequence().toString(QKeySequence.PortableText)
            if not texto:
                return None
            p = qt_a_pynput(texto)
            return p if p else False

        def error(self):
            v = self.valor()
            if v is None:
                return None if self.opcional else "Falta elegir una combinación."
            if v is False:
                return "Esa tecla no se puede usar como atajo."
            return validar_atajo(v)

        def _revisar(self):
            e = self.error()
            self.aviso.setText("⚠ " + e.split(" —")[0].split(".")[0] if e else "")
            self.aviso.setToolTip(e or "")
            self.aviso.setVisible(bool(e))

    class VentanaAjustes(QDialog):
        """El menú de configuración. `guardado(antes, despues)` se emite al guardar, ya aplicado y escrito."""
        guardado = Signal(dict, dict)

        def __init__(self, gui, motor, senales, parent=None):
            super().__init__(parent)
            self.gui, self.motor, self.senales = gui, motor, senales
            self.w = {}
            self.antes = valores_actuales(gui)
            self.setWindowTitle("Segundo cerebro · Configuración")
            self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
            self.setAttribute(Qt.WA_TranslucentBackground)
            self.setStyleSheet(_estilo())

            tarjeta = QFrame()
            tarjeta.setObjectName("tarjeta")
            fuera = QVBoxLayout(self)
            fuera.setContentsMargins(0, 0, 0, 0)
            fuera.addWidget(tarjeta)
            lay = QVBoxLayout(tarjeta)
            lay.setContentsMargins(14, 12, 14, 12)
            lay.setSpacing(10)

            cabecera = QHBoxLayout()
            titulo_v = QLabel("Configuración")
            titulo_v.setObjectName("titulo")
            cerrar = QPushButton("×")
            cerrar.setObjectName("cerrar")
            cerrar.setToolTip("Cerrar sin guardar (Esc)")
            cerrar.setAutoDefault(False)
            cerrar.clicked.connect(self.reject)
            cabecera.addWidget(titulo_v, 1)
            cabecera.addWidget(cerrar)
            lay.addLayout(cabecera)

            # secciones: botones redondos en dos filas en vez de pestañas (no caben en una)
            rejilla = QGridLayout()
            rejilla.setSpacing(6)
            self.paginas = QStackedWidget()
            self.secciones = QButtonGroup(self)
            for n, (titulo, constructor) in enumerate((
                    ("Atajos", self._tab_atajos), ("Personalidad", self._tab_personalidad),
                    ("Activación", self._tab_activacion), ("Voz", self._tab_voz),
                    ("Apariencia", self._tab_apariencia), ("Avanzado", self._tab_avanzado))):
                boton = QPushButton(titulo)
                boton.setCheckable(True)
                boton.setAutoDefault(False)
                boton.setChecked(n == 0)
                self.secciones.addButton(boton, n)
                rejilla.addWidget(boton, n // 3, n % 3)
                zona = QScrollArea()
                zona.setWidgetResizable(True)
                zona.setFrameShape(QFrame.NoFrame)
                zona.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                zona.viewport().setAutoFillBackground(False)
                pagina = constructor()
                zona.setWidget(pagina)
                pagina.setAutoFillBackground(False)
                self.paginas.addWidget(zona)
            self.secciones.idClicked.connect(self.paginas.setCurrentIndex)
            lay.addLayout(rejilla)
            lay.addWidget(self.paginas, 1)

            for s in self.findChildren(QSpinBox):          # sin flechitas: se escribe o se usa la rueda
                s.setButtonSymbols(QSpinBox.NoButtons)

            # que los textos largos (micrófonos, voces) no ensanchen la ventana
            for c in self.findChildren(QComboBox):
                c.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
                c.setMinimumContentsLength(10)

            guardar = QPushButton("Guardar")
            guardar.setObjectName("principal")
            guardar.setDefault(True)
            guardar.clicked.connect(self._guardar)
            cancelar = QPushButton("Cancelar")
            cancelar.clicked.connect(self.reject)
            fila = QHBoxLayout()
            fila.addStretch(1)
            fila.addWidget(cancelar)
            fila.addWidget(guardar)
            lay.addLayout(fila)
            senales.preferencias.connect(self._llenar_preferencias)
            senales.voz_lista.connect(self._voz_lista)
            motor.listar_preferencias()

        def showEvent(self, e):
            """Abajo a la derecha, igual que el círculo y el panel."""
            g = QGuiApplication.primaryScreen().availableGeometry()
            derecha, abajo = self.gui.MARGEN_PANEL
            self.setFixedSize(ANCHO, min(ALTO, g.height() - abajo - 10))
            self.move(g.right() + 1 - self.width() - derecha, g.bottom() + 1 - self.height() - abajo)
            super().showEvent(e)

        def done(self, r):
            for sig, slot in ((self.senales.preferencias, self._llenar_preferencias),
                              (self.senales.voz_lista, self._voz_lista)):
                try:
                    sig.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
            super().done(r)

        # ---------- pestañas ----------

        def _tab_atajos(self):
            w, f = _form()
            for clave, texto, opcional, defecto in ATAJOS:
                campo = CampoAtajo(self.antes.get(clave), defecto, opcional)
                self.w[clave] = campo
                etiqueta = QLabel(texto + ":")
                etiqueta.setWordWrap(True)
                f.addRow(etiqueta, campo)
            f.addRow(_nota("Haz clic en la casilla y aprieta la combinación que quieras. Los atajos funcionan en "
                           "todo el sistema, incluso con otro programa en primer plano; por eso se piden dos "
                           "teclas modificadoras (Ctrl, Alt, Mayús) más una tecla, o una tecla de función (F1–F12). "
                           "Los opcionales pueden quedar vacíos."))
            return w

        def _tab_personalidad(self):
            w, f = _form()
            p = sc.personalidad_actual()
            self.w["p_nombre"] = QLineEdit(str(p.get("nombre") or ""))
            f.addRow("Nombre:", self.w["p_nombre"])
            self.w["p_trato"] = self._combo((("Tú", "tú"), ("Usted", "usted")), p.get("tratamiento"))
            f.addRow("Te trata de:", self.w["p_trato"])
            self.w["p_tono"] = QLineEdit(str(p.get("tono") or ""))
            self.w["p_tono"].setPlaceholderText("amable y natural, formal, bromista, directo…")
            f.addRow("Tono:", self.w["p_tono"])
            self.w["p_largo"] = self._combo((("Mínimas (una o dos palabras)", "minima"), ("Cortas (una frase)", "corta"),
                                             ("Normales (una o dos frases)", "normal"),
                                             ("Detalladas (hasta cuatro frases)", "detallada")), p.get("brevedad"))
            f.addRow("Largo de las respuestas:", self.w["p_largo"])
            self.w["p_max"] = QSpinBox()
            self.w["p_max"].setRange(0, 10)
            self.w["p_max"].setSpecialValueText("Sin tope")
            self.w["p_max"].setValue(int(p.get("max_frases") or 0))
            f.addRow("Máximo de frases al hablar:", self.w["p_max"])
            self.w["p_preg"] = self._combo((("Pocas: decide ella", "pocas"), ("Normales", "normal"),
                                            ("Muchas: confirma todo", "muchas")), p.get("preguntas"))
            f.addRow("Preguntas de aclaración:", self.w["p_preg"])
            self.w["p_extra"] = QPlainTextEdit(str(p.get("extra") or ""))
            self.w["p_extra"].setPlaceholderText("Cuéntale cómo quieres que sea, con tus palabras. Por ejemplo: "
                                                 "«Háblame como un amigo cercano, con humor suave. Si te pido "
                                                 "ideas, dame tres opciones.»")
            self.w["p_extra"].setMinimumHeight(110)
            f.addRow("Con tus palabras:", self.w["p_extra"])
            f.addRow(_nota("Lo que le pidas por voz («sé más breve», «háblame de usted»…) queda aquí abajo y "
                           "manda sobre lo de arriba. Puedes quitar lo que ya no quieras."))
            self.w["prefs"] = QListWidget()
            self.w["prefs"].setMinimumHeight(80)
            f.addRow("Pedido por voz:", self.w["prefs"])
            quitar = QPushButton("Quitar la seleccionada")
            quitar.clicked.connect(self._quitar_preferencia)
            f.addRow("", quitar)
            return w

        def _tab_activacion(self):
            w, f = _form()
            a = self.antes
            self.w["wake_activo"] = QCheckBox("Escuchar la palabra de activación")
            self.w["wake_activo"].setChecked(bool(a.get("wake_activo", True)))
            f.addRow(self.w["wake_activo"])
            f.addRow(_nota("Si lo apagas, el micrófono queda cerrado y solo se activa con el atajo o el ícono."))
            self.w["palabras"] = QLineEdit(", ".join(a.get("palabras_activacion") or []))
            f.addRow("Palabra o frase:", self.w["palabras"])
            self.w["aviso_palabra"] = _nota("")
            f.addRow(self.w["aviso_palabra"])
            self.w["palabras"].textChanged.connect(self._revisar_palabra)
            self._revisar_palabra()
            self.w["umbral"] = QSlider(Qt.Horizontal)
            self.w["umbral"].setRange(70, 95)
            self.w["umbral"].setValue(int(round(float(a.get("umbral_activacion", 0.8)) * 100)))
            f.addRow("Sensibilidad:", self._con_extremos(self.w["umbral"], "Se activa más fácil", "Más estricta"))
            self.w["beep"] = QCheckBox("Pitido corto al activarse")
            self.w["beep"].setChecked(bool(a.get("beep", True)))
            f.addRow(self.w["beep"])
            self.w["sesion"] = QSpinBox()
            self.w["sesion"].setRange(3, 600)
            self.w["sesion"].setSuffix(" s")
            self.w["sesion"].setValue(int(a.get("sesion_silencio", 20)))
            f.addRow("Cerrar la sesión tras:", self.w["sesion"])
            f.addRow(_nota("Segundos sin hablar antes de que deje de escuchar. Mientras dure la sesión no hace "
                           "falta repetir la palabra de activación."))
            self.w["mic"] = QComboBox()
            self.w["mic"].addItem("Predeterminado del sistema", None)
            for i, nombre in listar_microfonos():
                self.w["mic"].addItem(nombre, i)
            idx = self.w["mic"].findData(a.get("mic"))
            self.w["mic"].setCurrentIndex(max(0, idx))
            f.addRow("Micrófono:", self.w["mic"])
            return w

        def _tab_voz(self):
            w, f = _form()
            a = self.antes
            self.w["voz"] = QComboBox()
            self.w["voz"].setEditable(True)
            for vid, texto in voces_conocidas():
                self.w["voz"].addItem(texto, vid)
            actual = a.get("voz") or sc.VOCES_PIPER[0]
            i = self.w["voz"].findData(actual)
            if i >= 0:
                self.w["voz"].setCurrentIndex(i)
            else:
                self.w["voz"].setEditText(actual)
            self.w["voz"].currentTextChanged.connect(lambda *_: self._actualizar_hablantes())
            fila = QHBoxLayout()
            fila.addWidget(self.w["voz"], 1)
            self.w["probar"] = QPushButton("▶ Probar")
            self.w["probar"].clicked.connect(self._probar_voz)
            fila.addWidget(self.w["probar"])
            f.addRow("Voz:", fila)
            self.w["estado_voz"] = _nota("Cada voz se descarga la primera vez que la eliges (pesa decenas de MB).")
            f.addRow(self.w["estado_voz"])
            self.w["speaker"] = QSpinBox()
            self.w["speaker"].setRange(0, 0)
            f.addRow("Hablante:", self.w["speaker"])
            self.w["info_speaker"] = _nota("")
            f.addRow(self.w["info_speaker"])
            self.w["vel"] = QSlider(Qt.Horizontal)
            self.w["vel"].setRange(70, 150)
            self.w["vel"].setValue(int(round(float(a.get("velocidad_voz", 1.0)) * 100)))
            self.w["vel_txt"] = QLabel()
            self.w["vel"].valueChanged.connect(lambda v: self.w["vel_txt"].setText(f"{v / 100:.2f}×"))
            self.w["vel_txt"].setText(f"{self.w['vel'].value() / 100:.2f}×")
            fila2 = QHBoxLayout()
            fila2.addWidget(self.w["vel"], 1)
            fila2.addWidget(self.w["vel_txt"])
            f.addRow("Velocidad:", fila2)
            self.w["texto_habla"] = QCheckBox("En modo texto, que además me hable")
            self.w["texto_habla"].setChecked(bool(a.get("texto_habla", False)))
            f.addRow(self.w["texto_habla"])
            f.addRow(_nota("La lista no indica cuáles voces son de hombre o de mujer: usa «Probar» para "
                           "escucharlas. Algunas voces traen varios hablantes: si es el caso, se activa el selector "
                           "«Hablante». También puedes escribir el nombre de cualquier otra voz de Piper."))
            self._actualizar_hablantes(hablante=a.get("voz_speaker"))
            return w

        def _tab_apariencia(self):
            w, f = _form()
            a = self.antes
            self.w["orb_tam"] = QSpinBox()
            self.w["orb_tam"].setRange(100, 600)
            self.w["orb_tam"].setSuffix(" px")
            self.w["orb_tam"].setValue(int(a.get("orb_tam", 240)))
            f.addRow("Tamaño del círculo:", self.w["orb_tam"])
            self.w["fondo"] = QSlider(Qt.Horizontal)
            self.w["fondo"].setRange(0, 255)
            self.w["fondo"].setValue(int(a.get("panel_fondo", 0)))
            f.addRow("Fondo del panel de texto:", self._con_extremos(self.w["fondo"], "Sin fondo", "Fondo oscuro"))
            self.w["timeout"] = QSpinBox()
            self.w["timeout"].setRange(0, 3600)
            self.w["timeout"].setSuffix(" s")
            self.w["timeout"].setSpecialValueText("Nunca")
            self.w["timeout"].setValue(int(a.get("texto_timeout", 60)))
            f.addRow("Cerrar el modo texto tras:", self.w["timeout"])
            f.addRow(_nota("Segundos sin escribir ni mover los mensajes."))
            abrir = QPushButton("Abrir la carpeta de imágenes…")
            abrir.clicked.connect(lambda: abrir_carpeta(self.gui.IMG_DIR))
            f.addRow("Tus imágenes:", abrir)
            f.addRow(_nota("Deja ahí orbe.png (o escuchando / pensando / hablando, .png .gif .webp) e icono.png "
                           "para la bandeja. Los archivos nuevos se usan al activarse; si reemplazas uno que ya existe, reinicia."))
            return w

        def _tab_avanzado(self):
            w, f = _form()
            a = self.antes
            self.w["llm"] = QComboBox()
            self.w["llm"].setEditable(True)
            instalados = modelos_instalados()
            for m in instalados:
                self.w["llm"].addItem(m)
            self.w["llm"].setEditText(a.get("llm", sc.LLM_MODEL))
            self._instalados = instalados
            f.addRow("Modelo de lenguaje:", self.w["llm"])
            f.addRow(_nota("El que piensa y responde. Uno más chico responde más rápido pero se equivoca más. "
                           "Si escribes uno que no tienes, se descarga."))
            self.w["whisper"] = QComboBox()
            for m in MODELOS_WHISPER:
                self.w["whisper"].addItem(m)
            self.w["whisper"].setCurrentText(a.get("whisper", "small"))
            f.addRow("Reconocimiento de voz:", self.w["whisper"])
            f.addRow(_nota("«base» es más rápido, «small» equilibrado, «medium» más preciso. "
                           "Este cambio necesita reiniciar."))
            self.w["analisis"] = QCheckBox("Pensar antes de responder")
            self.w["analisis"].setChecked(bool(a.get("analisis", True)))
            f.addRow(self.w["analisis"])
            f.addRow(_nota("Es más preciso con las fechas, pero tarda un poco más."))
            self.w["consola"] = QCheckBox("Mostrar detalles en la consola")
            self.w["consola"].setChecked(bool(a.get("ver_texto", True) or a.get("mostrar_tiempos", True)))
            f.addRow(self.w["consola"])
            f.addRow(_nota("Tiempos y lo que entendió."))
            self.w["inicio"] = QCheckBox("Iniciar con Windows")
            self.w["inicio"].setChecked(inicio_windows_activo())
            self.w["inicio"].setEnabled(os.name == "nt")
            f.addRow(self.w["inicio"])
            borrar = QPushButton("Restablecer todo a lo original…")
            borrar.clicked.connect(self._restablecer)
            f.addRow("", borrar)
            return w

        # ---------- piezas ----------

        @staticmethod
        def _combo(opciones, actual):
            c = QComboBox()
            for texto, clave in opciones:
                c.addItem(texto, clave)
            i = c.findData(actual)
            c.setCurrentIndex(max(0, i))
            return c

        @staticmethod
        def _con_extremos(slider, izq, der):
            cont = QWidget()
            lay = QHBoxLayout(cont)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.addWidget(QLabel(izq))
            lay.addWidget(slider, 1)
            lay.addWidget(QLabel(der))
            return cont

        def _revisar_palabra(self, *_):
            frases = [p.strip() for p in self.w["palabras"].text().split(",") if p.strip()]
            if not frases:
                t = "⚠ Escribe al menos una palabra o frase."
            elif any(len(f.split()) < 2 for f in frases):
                t = ("Una sola palabra se activa por error con más facilidad (basta que alguien la diga). "
                     "Mejor dos, como «oye cerebro».")
            else:
                t = "Puedes poner varias separadas por coma."
            self.w["aviso_palabra"].setText(t)

        # ---------- voz ----------

        def _voz_actual(self):
            c = self.w["voz"]
            i = c.findText(c.currentText())
            return (c.itemData(i) if i >= 0 else c.currentText().strip()) or None

        def _speaker_actual(self):
            s = self.w["speaker"]
            return s.value() if s.isEnabled() else None

        def _actualizar_hablantes(self, hablante=None):
            nombre = self._voz_actual()
            n, mapa = sc.info_voz(nombre) if nombre else (None, {})
            s = self.w["speaker"]
            if n and n > 1:
                s.setEnabled(True)
                s.setRange(0, n - 1)
                if hablante is not None:
                    s.setValue(min(int(hablante), n - 1))
                nombres = ", ".join(f"{num} = {nom}" for nom, num in sorted(mapa.items(), key=lambda x: x[1]))
                self.w["info_speaker"].setText(f"Esta voz trae {n} hablantes" + (f": {nombres}." if nombres else "."))
            else:
                s.setEnabled(False)
                s.setRange(0, 0)
                self.w["info_speaker"].setText(
                    "Esta voz tiene un solo hablante." if n else
                    "Todavía no se sabe cuántos hablantes trae: se sabe al descargarla (pulsa «Probar»).")

        def _probar_voz(self):
            nombre = self._voz_actual()
            if not nombre:
                return
            self.w["probar"].setEnabled(False)
            self.w["estado_voz"].setText("Descargando (si hace falta) y probando…")
            self.motor.probar_voz(nombre, self._speaker_actual(), self.w["vel"].value() / 100)
            QTimer.singleShot(120000, lambda: self.w["probar"].setEnabled(True))   # por si algo falla

        def _voz_lista(self, nombre, error):
            self.w["probar"].setEnabled(True)
            self.w["estado_voz"].setText(f"No pude: {error}" if error else "Listo.")
            self._actualizar_hablantes(hablante=self.antes.get("voz_speaker") if nombre == self.antes.get("voz") else None)

        # ---------- preferencias dadas por voz ----------

        def _llenar_preferencias(self, filas):
            lista = self.w["prefs"]
            lista.clear()
            for pid, texto in filas:
                it = QListWidgetItem(texto)
                it.setData(Qt.UserRole, pid)
                lista.addItem(it)
            if not filas:
                lista.addItem("(nada pedido por voz)")
                lista.item(0).setFlags(Qt.NoItemFlags)

        def _quitar_preferencia(self):
            it = self.w["prefs"].currentItem()
            if it is not None and it.data(Qt.UserRole) is not None:
                self.motor.quitar_preferencia(it.data(Qt.UserRole))

        # ---------- guardar ----------

        def _recoger(self):
            d = {
                "palabras_activacion": [p.strip() for p in self.w["palabras"].text().split(",") if p.strip()],
                "umbral_activacion": self.w["umbral"].value() / 100,
                "wake_activo": self.w["wake_activo"].isChecked(),
                "beep": self.w["beep"].isChecked(),
                "sesion_silencio": self.w["sesion"].value(),
                "mic": self.w["mic"].currentData(),
                "texto_habla": self.w["texto_habla"].isChecked(),
                "texto_timeout": self.w["timeout"].value(),
                "orb_tam": self.w["orb_tam"].value(),
                "panel_fondo": self.w["fondo"].value(),
                "voz": self._voz_actual() or sc.VOCES_PIPER[0],
                "voz_speaker": self._speaker_actual(),
                "velocidad_voz": self.w["vel"].value() / 100,
                "llm": self.w["llm"].currentText().strip(),
                "whisper": self.w["whisper"].currentText(),
                "analisis": self.w["analisis"].isChecked(),
                "ver_texto": self.w["consola"].isChecked(),
                "mostrar_tiempos": self.w["consola"].isChecked(),
            }
            for clave, _, _, _ in ATAJOS:
                d[clave] = self.w[clave].valor()
            return d

        def _problemas(self, d):
            for clave, texto, _, _ in ATAJOS:
                e = self.w[clave].error()
                if e:
                    return f"Atajo «{texto}»: {e}"
            usados = {}
            for clave, texto, _, _ in ATAJOS:
                v = d.get(clave)
                if v:
                    if v in usados:
                        return f"«{texto}» y «{usados[v]}» tienen el mismo atajo ({pynput_a_humano(v)})."
                    usados[v] = texto
            if not d["palabras_activacion"]:
                return "Escribe al menos una palabra o frase de activación."
            if not d["llm"]:
                return "Falta el nombre del modelo de lenguaje."
            return None

        def _guardar(self):
            d = self._recoger()
            problema = self._problemas(d)
            if problema:
                QMessageBox.warning(self, "Revisa la configuración", problema)
                return
            if d["llm"] != self.antes.get("llm") and self._instalados and d["llm"] not in self._instalados \
                    and f"{d['llm']}:latest" not in self._instalados:
                r = QMessageBox.question(self, "Modelo nuevo",
                                         f"«{d['llm']}» no está instalado. Se va a descargar (puede ser grande). "
                                         f"¿Seguir?")
                if r != QMessageBox.Yes:
                    return
            try:
                aplicar_ajustes(self.gui, d)
                p = self.w
                guardar_personalidad({
                    "nombre": p["p_nombre"].text().strip() or sc.PERSONALIDAD["nombre"],
                    "tratamiento": p["p_trato"].currentData(),
                    "tono": p["p_tono"].text().strip() or sc.PERSONALIDAD["tono"],
                    "brevedad": p["p_largo"].currentData(),
                    "max_frases": p["p_max"].value() or None,
                    "preguntas": p["p_preg"].currentData(),
                    "extra": p["p_extra"].toPlainText().strip(),
                })
                if os.name == "nt" and p["inicio"].isChecked() != inicio_windows_activo():
                    fijar_inicio_windows(p["inicio"].isChecked(), sys.modules[self.gui.__name__].__file__)
            except Exception as e:
                sc.log_error(e)
                QMessageBox.critical(self, "No pude guardar", str(e))
                return
            self.guardado.emit(self.antes, valores_actuales(self.gui))
            self.accept()

        def _restablecer(self):
            r = QMessageBox.question(self, "Restablecer",
                                     "Se borran todos los ajustes y la personalidad (lo que te recuerda no se "
                                     "toca) y se vuelve a lo original al reiniciar. ¿Seguir?")
            if r == QMessageBox.Yes:
                restablecer_todo()
                QMessageBox.information(self, "Listo", "Se aplicará la próxima vez que se inicie el programa.")
                self.reject()
