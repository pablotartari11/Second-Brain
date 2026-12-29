#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Interfaz del segundo cerebro.

Si no está escuchando ni hablando, NO se ve nada en pantalla. Cuando se activa:
  - por voz: aparece un círculo en la esquina inferior derecha (escuchando / pensando / hablando).
  - por texto: aparece el panel con la conversación y una caja para escribir.

Cómo se activa
  - Palabra de activación (por defecto «oye cerebro»): escucha en segundo plano y, al oírla, empieza una
    sesión de voz. Si dices la orden en la misma frase («oye cerebro, qué tengo mañana») la responde.
  - Botón: atajo de teclado global (Ctrl+Alt+Espacio) o clic en el ícono de la bandeja del sistema. Hace
    exactamente lo mismo que decir la palabra de activación: abre la sesión de voz, sin repetir nada.
  - Modo texto: atajo Ctrl+Alt+T, o decir «modo texto» / «quiero escribir». Esc o el mismo atajo lo cierra.
    Con la rueda del ratón sobre los mensajes (no sobre la caja de escribir) subes y bajas por la conversación.
  - La sesión de voz termina sola tras unos segundos sin hablar, o al decir «adiós» / «eso es todo».
  - «apágate» cierra la aplicación por completo (también: ícono de la bandeja → Salir).

Por voz también puedes decir: «no hables» / «quiero leer» (te responde por escrito), «modo voz» (vuelve a hablar).

Configuración: ícono de la bandeja → «Configuración…», o decir «abre la configuración». Ahí cambias los atajos, la
personalidad, la palabra de activación, la voz y más (ver cerebro_ajustes.py). Se guarda en ~/.segundo_cerebro/.

Imágenes (opcional): deja tus archivos en ~/.segundo_cerebro/imagenes/ con estos nombres y se usan solos
  orbe.png            círculo para todos los estados  (o escuchando.png, pensando.png, hablando.png por separado)
  *.gif / *.webp      si son animados, se animan
  icono.png           ícono de la bandeja del sistema
Mientras no haya imágenes se dibuja un círculo simple de color.

Instalación:  pip install PySide6 pynput
Uso:          python cerebro_gui.py          (o pythonw cerebro_gui.py, sin ventana de consola)
Necesita estar en la misma carpeta que segundo_cerebro.py y cerebro_ajustes.py.
"""

import html
import math
import os
import queue
import signal
import sys
import threading
import time
from collections import deque
from difflib import SequenceMatcher

# Como .exe no hay consola: lo que se imprimiría va a registro.log (algunas librerías fallan si no hay dónde).
if getattr(sys, "frozen", False) and sys.stdout is None:
    from pathlib import Path
    _carpeta = Path.home() / ".segundo_cerebro"
    _carpeta.mkdir(parents=True, exist_ok=True)
    sys.stdout = sys.stderr = open(_carpeta / "registro.log", "w", encoding="utf-8", buffering=1)

import cerebro_ajustes as aj
import segundo_cerebro as sc

# Si una librería nativa (voz, audio) tumba la app, Python deja aquí el detalle.
import faulthandler
sc.CARPETA.mkdir(parents=True, exist_ok=True)
_fallos = open(sc.CARPETA / "fallos.log", "a", encoding="utf-8")
faulthandler.enable(file=_fallos, all_threads=True)

norm = sc.norm

# ============================== CONFIGURACIÓN ==============================

# --- activación ---
PALABRAS_ACTIVACION = ["oye cerebro"]   # puedes poner varias: ["oye cerebro", "hola cerebro"]
UMBRAL_ACTIVACION = 0.8                 # 0-1: más bajo = acepta pronunciaciones más distintas (y más falsas alarmas)
WAKE_ACTIVO = True                      # False = solo se activa con el atajo o la bandeja (el micrófono queda cerrado)
WAKE_MODELO = "base"                    # modelo de Whisper liviano que busca la palabra ("tiny" = más rápido)
WAKE_MAX_SEG = 8                        # frases más largas que esto no se revisan buscando la palabra
BEEP_ACTIVACION = True                  # pitido corto al activarse
SESION_SILENCIO = 20                    # segundos sin hablar para que la sesión de voz termine sola
TECLA_ACTIVAR = "<ctrl>+<alt>+<space>"  # activa la escucha (equivale a decir la palabra de activación)
TECLA_DETENER = None                    # opcional: corta lo que esté diciendo y cierra la sesión. Ej: "<ctrl>+<alt>+q"
TECLA_TEXTO = "<ctrl>+<alt>+t"          # abre / cierra el modo texto
TECLA_AJUSTES = None                    # opcional: abre la configuración. Ej: "<ctrl>+<alt>+<f12>"

# --- texto ---
TEXTO_HABLA = False                     # True = en modo texto además te habla
TEXTO_TIMEOUT = 60                      # segundos sin escribir para cerrar el panel solo (0 = nunca)

# --- aspecto ---
ORB_TAM = 240                           # tamaño del círculo en píxeles
MARGEN_ORB = (40, 60)                   # distancia (derecha, abajo) al borde del área libre del escritorio
MARGEN_PANEL = (16, 50)
PANEL_ANCHO = 480
PANEL_ALTO_TEXTO = 230                  # altura de la zona donde se ven los mensajes
PANEL_HISTORIAL = 200                   # cuántos mensajes se guardan en el panel para subir con la rueda del ratón
PANEL_FONDO_ALPHA = 0                   # 0 = sin fondo (solo texto con sombra). 120 = fondo oscuro suave
IMG_DIR = sc.CARPETA / "imagenes"
COLORES = {"escuchando": (59, 130, 246), "pensando": (245, 158, 11), "hablando": (34, 197, 94)}

# --- comandos de voz que controlan la aplicación (se comparan sin acentos ni mayúsculas, frase completa) ---
APAGAR = ("apagate", "apaga te", "cierrate", "cierra la aplicacion")
FIN_EXACTO = ("gracias", "muchas gracias", "listo gracias", "ok gracias", "eso es todo", "nada mas",
              "nada mas gracias", "eso seria todo")
FIN_PREFIJO = ("adios", "hasta luego", "chao", "nos vemos")
CMD_TEXTO = ("modo texto", "quiero escribir", "escribeme", "dejame escribir", "voy a escribir", "pasemos a texto")
CMD_VOZ = ("modo voz", "hablame", "quiero hablar", "vuelve a hablar", "ya puedes hablar")
CMD_AJUSTES = ("configuracion", "ajustes", "abre la configuracion", "abre los ajustes", "abre ajustes",
               "abre configuracion", "abrir configuracion", "abrir ajustes", "menu de configuracion")
CMD_LEER = ("no hables", "no me hables", "solo texto", "quiero leer", "dejame leer", "solo leer")


# ============================ DETECCIÓN Y COMANDOS =========================

def detectar_activacion(texto, frases=None, umbral=None, max_pos=3):
    """¿Empieza el texto con la palabra de activación? Devuelve (True, lo_que_sigue) o (False, "").
    Es aproximado (tolera errores de transcripción como «oye celebro») y solo mira el comienzo de la frase."""
    frases = frases or PALABRAS_ACTIVACION
    umbral = UMBRAL_ACTIVACION if umbral is None else umbral
    palabras = [w for w in (texto or "").split() if norm(w)]
    nw = [norm(w) for w in palabras]
    mejor = None
    for frase in frases:
        fn = norm(frase).split()
        k = len(fn)
        if not k:
            continue
        objetivo = " ".join(fn)
        for i in range(0, min(max_pos, len(nw) - k + 1)):
            ventana = nw[i:i + k]
            # cada palabra debe parecerse a la suya («el cerebro» no es «oye cerebro»), y la frase completa también
            if any(SequenceMatcher(None, x, y).ratio() < 0.6 for x, y in zip(ventana, fn)):
                continue
            r = SequenceMatcher(None, " ".join(ventana), objetivo).ratio()
            if r >= umbral and (mejor is None or r > mejor[0]):
                mejor = (r, i + k)
    if not mejor:
        return False, ""
    resto = " ".join(palabras[mejor[1]:]).lstrip(" ,.;:!¡¿?-—")
    return True, resto


def limpiar_comando(texto):
    """Quita muletillas («por favor», «oye», el nombre del asistente) para comparar la frase completa."""
    n = " " + norm(texto) + " "
    nombre = norm(str(sc.personalidad_actual().get("nombre") or ""))
    for x in ("por favor", "oye", nombre):
        if x:
            n = n.replace(f" {x} ", " ")
    return " ".join(n.split())


def comando_ui(texto):
    """'apagar' | 'fin' | 'texto' | 'voz' | 'leer' | 'ajustes' | None. Solo frases completas, para no confundir con
    peticiones normales (por ejemplo «háblame de usted» es una preferencia, no el comando «háblame»)."""
    n = limpiar_comando(texto)
    if n in APAGAR:
        return "apagar"
    if n in CMD_TEXTO:
        return "texto"
    if n in CMD_VOZ:
        return "voz"
    if n in CMD_LEER:
        return "leer"
    if n in CMD_AJUSTES:
        return "ajustes"
    if n in FIN_EXACTO or (len(n.split()) <= 4 and any(n == p or n.startswith(p + " ") for p in FIN_PREFIJO)):
        return "fin"
    return None


# ================================== MOTOR ==================================

class Motor:
    """El hilo que oye, piensa y habla. No sabe nada de ventanas: avisa de lo que pasa con `emisor`
    (vista, mensaje, aviso, terminado; cada uno con .emit) y recibe órdenes por `pedir(...)`."""

    def __init__(self, emisor):
        self.emisor = emisor
        self.mem = self.oido = self.voz = None
        self.peticiones = queue.Queue()
        self.interrumpir = threading.Event()   # despierta las esperas para atender una petición
        self.fin = threading.Event()
        self.sesion = False                    # ¿hay una sesión de voz abierta?
        self.entrada_texto = False             # modo texto: escribes
        self.salida_texto = False              # las respuestas se leen en vez de oírse
        self.estado = "reposo"                 # reposo | escuchando | pensando | hablando
        self.wake_activo = WAKE_ACTIVO
        self.ultima_actividad = 0.0
        self.hilo = None

    # ---------- API pública (se puede llamar desde cualquier hilo) ----------

    def iniciar(self):
        self.hilo = threading.Thread(target=self.run, daemon=True)
        self.hilo.start()

    def pedir(self, tipo, valor=None):
        self.peticiones.put((tipo, valor))
        self.interrumpir.set()
        if tipo in ("terminar_sesion", "modo_texto") and self.estado == "hablando":
            self._cortar_voz()

    def activar(self):
        self.pedir("activar")

    def detener(self):
        """Corta lo que esté diciendo y cierra la sesión de voz (atajo opcional TECLA_DETENER)."""
        self.pedir("terminar_sesion")

    def alternar_texto(self):
        self.pedir("modo_texto", None)

    def modo_texto(self, valor):
        self.pedir("modo_texto", bool(valor))

    def enviar_texto(self, texto):
        self.pedir("texto", texto)

    def activar_wake(self, valor):
        self.pedir("wake", bool(valor))

    # peticiones que vienen del menú de configuración
    def cambiar_voz(self, nombre, speaker=None):
        self.pedir("cambiar_voz", (nombre, speaker))

    def probar_voz(self, nombre, speaker=None, velocidad=None):
        self.pedir("probar_voz", (nombre, speaker, velocidad))

    def reabrir_microfono(self):
        self.pedir("reabrir_mic")

    def calentar_modelo(self, anterior=None):
        self.pedir("calentar_llm", anterior)

    def listar_preferencias(self):
        self.pedir("listar_pref")

    def quitar_preferencia(self, pid):
        self.pedir("quitar_pref", pid)

    def salir(self):
        self.fin.set()
        self.interrumpir.set()
        self._cortar_voz()

    def _cortar_voz(self):
        if self.voz is not None:
            try:
                self.voz.detener()
            except Exception:
                pass

    # ---------- arranque ----------

    def _progreso(self, texto):
        print(texto)
        self.emisor.aviso.emit(texto)

    def cargar(self):
        sc.preparar_ollama(self._progreso)
        self.mem = sc.Memoria()
        self.mem.reindexar()
        sc.personalidad_actual()
        sc.info_gpu()
        self.voz = sc.Voz()
        self.oido = sc.Oido(modelo_wake=WAKE_MODELO)
        if self.wake_activo:
            self.oido.abrir()
        if sc.REPASO_AL_INICIAR and self.mem.repaso_pendiente():
            sc.repaso(self.mem, None)

    def run(self):
        try:
            self.cargar()
        except Exception as e:
            sc.log_error(e)
            print("No pude iniciar:", e)
            getattr(self.emisor, "error", self.emisor.aviso).emit(f"No pude iniciar: {e}")
            return
        self.emisor.aviso.emit(f"Listo. Di «{PALABRAS_ACTIVACION[0]}» o usa el atajo.")
        print(f"Listo. Di «{PALABRAS_ACTIVACION[0]}», {TECLA_ACTIVAR} para hablar, {TECLA_TEXTO} para escribir.")
        while not self.fin.is_set():
            try:
                self.ciclo()
            except Exception as e:
                sc.log_error(e)
                time.sleep(0.5)
        try:
            self.oido.cerrar()
        except Exception:
            pass
        self.emisor.terminado.emit()

    def ciclo(self):
        self._atender()
        if self.fin.is_set():
            return
        if self.entrada_texto:
            self.interrumpir.wait(0.3)          # el texto llega como petición
        elif self.sesion:
            self._turno_voz()
        else:
            self._reposo()

    # ---------- estado hacia la interfaz ----------

    def _emitir(self):
        self.emisor.vista.emit(self.estado, self.sesion, self.entrada_texto, self.salida_texto)

    def _estado(self, nuevo):
        if nuevo != self.estado:
            self.estado = nuevo
            self._emitir()

    # ---------- peticiones ----------

    def _atender(self):
        self.interrumpir.clear()
        while True:
            try:
                tipo, valor = self.peticiones.get_nowait()
            except queue.Empty:
                break
            if tipo == "activar":
                self.entrada_texto = self.salida_texto = False
                if self.sesion:
                    self.ultima_actividad = time.time()
                    self._emitir()
                else:
                    self._iniciar_sesion(beep=BEEP_ACTIVACION)
            elif tipo == "terminar_sesion":
                self._terminar_sesion()
            elif tipo == "modo_texto":
                self._modo_texto((not self.entrada_texto) if valor is None else valor)
            elif tipo == "texto":
                self._atender_texto(valor)
            elif tipo == "wake":
                self.wake_activo = valor
                if not valor and not self.sesion and not self.entrada_texto:
                    self.oido.cerrar()
            elif tipo == "cambiar_voz":
                self._cambiar_voz(*valor)
            elif tipo == "probar_voz":
                self._probar_voz(*valor)
            elif tipo == "reabrir_mic":
                self._reabrir_mic()
            elif tipo == "calentar_llm":
                self._calentar_llm(valor)
            elif tipo == "listar_pref":
                self._listar_pref()
            elif tipo == "quitar_pref":
                self.mem.quitar_preferencia(valor)
                self._listar_pref()
            elif tipo == "salir":
                self.fin.set()

    def _atender_texto(self, texto):
        texto = (texto or "").strip()
        if not texto or not self.entrada_texto:
            return
        if texto.lower() in ("/voz", "/hablar"):         # pasar de escribir a hablar
            self.entrada_texto = self.salida_texto = False
            self._iniciar_sesion(beep=False)
            return
        self._responder(texto, mostrar_tu=False)         # la interfaz ya mostró lo que escribiste

    # ---------- configuración ----------

    def _cambiar_voz(self, nombre, speaker):
        error = ""
        try:
            self.voz.usar(nombre, speaker)
        except Exception as e:
            sc.log_error(e)
            error = str(e)
            self.emisor.aviso.emit(f"No pude cambiar la voz: {e} Sigo con la anterior.")
        self.emisor.voz_lista.emit(nombre, error)

    def _probar_voz(self, nombre, speaker, velocidad):
        """Descarga la voz si hace falta y dice una frase de prueba, sin cambiar la voz en uso."""
        error = ""
        reanudar = bool(self.oido.capturando)
        try:
            tmp = sc.Voz.temporal(nombre, speaker, velocidad)
            if reanudar:
                self.oido.pausar()                 # que no se escuche a sí mismo
            tmp.decir(aj.TEXTO_PRUEBA_VOZ)
        except Exception as e:
            sc.log_error(e)
            error = str(e)
        finally:
            if reanudar:
                self.oido.reanudar()
        self.emisor.voz_lista.emit(nombre, error)

    def _reabrir_mic(self):
        self.oido.cerrar()
        if (self.wake_activo or self.sesion) and not self.entrada_texto:
            self.oido.abrir()

    def _calentar_llm(self, anterior):
        modelo = sc.LLM_MODEL
        try:
            nombres = [m["name"] for m in sc.http_json(sc.OLLAMA_URL + "/api/tags").get("models", [])]
            if modelo not in nombres and f"{modelo}:latest" not in nombres:
                self.emisor.aviso.emit(f"Descargando el modelo {modelo}… puede tardar.")
                sc._descargar_modelo(modelo)
            sc.llamar_chat([{"role": "user", "content": "hola"}])
            self.emisor.aviso.emit(f"Modelo {modelo} listo.")
        except Exception as e:
            sc.log_error(e)
            if anterior:
                sc.LLM_MODEL = anterior
            self.emisor.aviso.emit(f"No pude usar «{modelo}» ({e}). Sigo con {sc.LLM_MODEL}.")

    def _listar_pref(self):
        self.emisor.preferencias.emit([(r["id"], r["contenido"]) for r in self.mem.preferencias()])

    def _modo_texto(self, activo):
        self.sesion = False
        self.entrada_texto = self.salida_texto = bool(activo)
        if activo and self.oido is not None:
            self.oido.cerrar()                           # en modo texto el micrófono queda cerrado
        self.estado = "reposo"
        self._emitir()

    # ---------- sesión de voz ----------

    def _iniciar_sesion(self, beep):
        self.oido.abrir()
        self.sesion = True
        self.ultima_actividad = time.time()
        self.estado = "escuchando"
        self._emitir()
        if beep:
            self.oido.pausar()
            try:
                self.voz.pitido()
            except Exception as e:
                sc.log_error(e)
        self.oido.reanudar()

    def _terminar_sesion(self):
        self.sesion = False
        if not self.entrada_texto:
            self.salida_texto = False
        if not self.wake_activo and self.oido is not None:
            self.oido.cerrar()
        self.estado = "reposo"
        self._emitir()

    def _reposo(self):
        self._estado("reposo")
        if not self.wake_activo:
            self.oido.cerrar()
            self.interrumpir.wait(0.5)
            return
        self.oido.abrir()
        if not self.oido.capturando:
            self.oido.reanudar()
        r, audio = self.oido.escuchar_hasta(self.interrumpir)
        if r != "audio" or len(audio) / sc.SR > WAKE_MAX_SEG:
            return
        texto = self.oido.transcribir_wake(audio)
        if not texto:
            return
        ok, resto = detectar_activacion(texto)
        if sc.VER_TEXTO:
            print(f"(oído en reposo: «{texto}» → {'ACTIVADO' if ok else 'ignorado'})")
        if not ok:
            return
        if resto:                                        # trajo la orden en la misma frase: se re-transcribe mejor
            try:
                ok2, resto2 = detectar_activacion(self.oido.transcribir(audio))
                if ok2:
                    resto = resto2
            except Exception as e:
                sc.log_error(e)
        self._iniciar_sesion(beep=BEEP_ACTIVACION)
        if resto:
            self._manejar_frase(resto)

    def _turno_voz(self):
        if not self.oido.capturando:
            self.oido.reanudar()
        self._estado("escuchando")
        resta = max(1.0, SESION_SILENCIO - (time.time() - self.ultima_actividad))
        r, audio = self.oido.escuchar_hasta(self.interrumpir, timeout=resta)
        if r == "cancelado" or r == "ruido":
            return
        if r == "timeout":
            if time.time() - self.ultima_actividad >= SESION_SILENCIO:
                self._terminar_sesion()
            return
        self._estado("pensando")
        t0 = time.time()
        texto = self.oido.transcribir(audio)
        if sc.MOSTRAR_TIEMPOS:
            print(f"(oído {time.time() - t0:.1f}s)")
        if not texto:
            self._estado("escuchando")
            return
        if sc.VER_TEXTO:
            print("Tú:", texto)
        self._manejar_frase(texto)

    # ---------- qué hacer con lo que dices ----------

    def _manejar_frase(self, texto):
        cmd = comando_ui(texto)
        if cmd == "apagar":
            self._decir_corto("Hasta luego.")
            self.fin.set()
        elif cmd == "fin":
            self._decir_corto("Hasta luego.")
            self._terminar_sesion()
        elif cmd == "ajustes":
            self.emisor.abrir_ajustes.emit()
            self._decir_corto("Abriendo la configuración.")
        elif cmd == "texto":
            self._modo_texto(True)
        elif cmd == "voz":
            self.salida_texto = False
            self._emitir()
            self._decir_corto("Listo, vuelvo a hablar.")
        elif cmd == "leer":
            self.salida_texto = True
            self._emitir()
            self.emisor.mensaje.emit("cerebro", "Listo, te respondo por escrito.")
        else:
            self._responder(texto, mostrar_tu=True)

    def _responder(self, texto, mostrar_tu):
        if mostrar_tu:
            self.emisor.mensaje.emit("tu", texto)
        self._estado("pensando")
        t0 = time.time()
        try:
            resp = sc.procesar(texto, self.mem)
        except Exception as e:
            sc.log_error(e)
            resp = "Tuve un problema, intenta de nuevo."
        if sc.MOSTRAR_TIEMPOS:
            print(f"(cerebro {time.time() - t0:.1f}s)")
        self.emisor.mensaje.emit("cerebro", resp)
        self._decir_corto(resp, ya_mostrado=True)
        self.ultima_actividad = time.time()

    def _decir_corto(self, texto, ya_mostrado=False):
        """Lo dice en voz alta, o solo lo muestra si estás leyendo."""
        if self.salida_texto and not TEXTO_HABLA:
            if not ya_mostrado:
                self.emisor.mensaje.emit("cerebro", texto)
            self._estado("escuchando" if self.sesion else "reposo")
            return
        self._estado("hablando")
        self.oido.pausar()
        try:
            self.voz.decir(texto)
        finally:
            if self.sesion:
                self.oido.reanudar()
        self._estado("escuchando" if self.sesion else "reposo")
        self.ultima_actividad = time.time()


# ================================= INTERFAZ ================================

try:
    from PySide6.QtCore import QObject, QPointF, QSize, Qt, QTimer, Signal
    from PySide6.QtGui import (QBrush, QColor, QGuiApplication, QIcon, QMovie, QPainter, QPixmap,
                               QRadialGradient)
    from PySide6.QtWidgets import (QApplication, QFrame, QGraphicsDropShadowEffect, QLabel, QLineEdit, QMenu,
                                   QMessageBox, QScrollArea, QSystemTrayIcon, QVBoxLayout, QWidget)
    HAY_QT = True
except ImportError:
    HAY_QT = False


def buscar_imagen(nombre):
    for base in (nombre, "orbe"):
        for ext in ("gif", "webp", "png"):
            f = IMG_DIR / f"{base}.{ext}"
            if f.exists():
                return f
    return None


def forzar_foco(widget):
    """Windows no deja que una app que no está en primer plano pase al frente; este truco lo permite."""
    widget.raise_()
    widget.activateWindow()
    if os.name == "nt":
        try:
            import ctypes
            u = ctypes.windll.user32
            u.keybd_event(0x12, 0, 0, 0)      # un Alt "falso" habilita SetForegroundWindow
            u.keybd_event(0x12, 0, 2, 0)
            u.SetForegroundWindow(int(widget.winId()))
        except Exception as e:
            sc.log_error(e)


if HAY_QT:

    class Senales(QObject):
        """Puente seguro entre el hilo del motor y las ventanas."""
        vista = Signal(str, bool, bool, bool)    # estado, sesión, entrada_texto, salida_texto
        mensaje = Signal(str, str)               # rol ("tu" | "cerebro"), texto
        aviso = Signal(str)
        terminado = Signal()
        abrir_ajustes = Signal()
        error = Signal(str)                      # algo falló: se muestra en un diálogo, no en silencio
        preferencias = Signal(list)              # [(id, texto)] lo que se le pidió por voz
        voz_lista = Signal(str, str)             # (voz, error) al terminar de probar / cambiar una voz

    def _esquina(widget, margen):
        g = QGuiApplication.primaryScreen().availableGeometry()
        widget.move(g.right() + 1 - widget.width() - margen[0], g.bottom() + 1 - widget.height() - margen[1])

    class OrbWindow(QWidget):
        """El círculo. No roba el foco ni bloquea clics."""

        def __init__(self):
            super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
                             Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
            self.setAttribute(Qt.WA_TranslucentBackground)
            self.setAttribute(Qt.WA_ShowWithoutActivating)
            self.resize(ORB_TAM, ORB_TAM)
            self.estado = "escuchando"
            self.fase = 0.0
            self._medios = {}
            self._actual = None
            self.timer = QTimer(self)
            self.timer.timeout.connect(self._tick)

        def reconfigurar(self):
            """Cambió el tamaño en la configuración."""
            self.resize(ORB_TAM, ORB_TAM)
            if self.isVisible():
                _esquina(self, MARGEN_ORB)
            self.update()

        def _medio(self, estado):
            ruta = buscar_imagen(estado)
            if ruta is None:
                return None
            if ruta not in self._medios:
                if ruta.suffix in (".gif", ".webp"):
                    m = QMovie(str(ruta))
                    m.setParent(self)
                    m.frameChanged.connect(lambda *_: self.update())
                    self._medios[ruta] = m if m.isValid() else None
                else:
                    pix = QPixmap(str(ruta))
                    self._medios[ruta] = None if pix.isNull() else pix
            return self._medios[ruta]

        def mostrar(self, estado):
            self.estado = estado
            if isinstance(self._actual, QMovie):
                self._actual.stop()
            self._actual = self._medio(estado)
            if isinstance(self._actual, QMovie):
                self._actual.start()
            _esquina(self, MARGEN_ORB)
            if not self.isVisible():
                self.show()
                self.timer.start(33)
            self.update()

        def ocultar(self):
            self.timer.stop()
            if isinstance(self._actual, QMovie):
                self._actual.stop()
            self.hide()

        def _tick(self):
            self.fase += {"escuchando": 0.07, "pensando": 0.2, "hablando": 0.14}.get(self.estado, 0.07)
            self.update()

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            a = self._actual
            pix = a.currentPixmap() if isinstance(a, QMovie) else a
            if pix is not None and not pix.isNull():
                pix = pix.scaled(self.width(), self.height(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
                p.drawPixmap((self.width() - pix.width()) // 2, (self.height() - pix.height()) // 2, pix)
                return
            # círculo provisional (hasta que pongas tu imagen)
            r, g, b = COLORES.get(self.estado, (200, 200, 200))
            centro = QPointF(self.width() / 2, self.height() / 2)
            radio = ORB_TAM * 0.26 * (1 + 0.07 * math.sin(self.fase))
            halo = QRadialGradient(centro, radio * 1.9)
            halo.setColorAt(0.0, QColor(r, g, b, 120))
            halo.setColorAt(1.0, QColor(r, g, b, 0))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(halo))
            p.drawEllipse(centro, radio * 1.9, radio * 1.9)
            p.setBrush(QColor(r, g, b, 210))
            p.drawEllipse(centro, radio, radio)

    class _Entrada(QLineEdit):
        cerrar = Signal()

        def keyPressEvent(self, e):
            if e.key() == Qt.Key_Escape:
                self.cerrar.emit()
                return
            super().keyPressEvent(e)

    class PanelWindow(QWidget):
        """Mensajes arriba y caja para escribir abajo, esquina inferior derecha."""
        enviado = Signal(str)
        cerrado = Signal()

        def __init__(self):
            super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
            self.setAttribute(Qt.WA_TranslucentBackground)
            self.mensajes = deque(maxlen=PANEL_HISTORIAL)
            self.pensando = False
            self.interactivo = None
            self.ultimo = time.time()
            self._pegado = True                 # True = la vista sigue lo más nuevo; al subir con la rueda se suelta
            self.setFixedWidth(PANEL_ANCHO)
            lay = QVBoxLayout(self)
            lay.setContentsMargins(12, 12, 12, 0)
            lay.setSpacing(10)
            self.texto = QLabel()
            self.texto.setWordWrap(True)
            self.texto.setTextFormat(Qt.RichText)
            self.texto.setAlignment(Qt.AlignBottom | Qt.AlignLeft)
            # los mensajes van dentro de una zona con scroll (sin barra visible; se mueve con la rueda).
            # El espacio sobrante queda arriba, así una conversación corta sigue pegada a la caja de escribir.
            fondo = QWidget()
            fondo.setStyleSheet("background: transparent;")
            lf = QVBoxLayout(fondo)
            lf.setContentsMargins(0, 0, 0, 0)
            lf.setSpacing(0)
            lf.addStretch(1)
            lf.addWidget(self.texto)
            self.scroll = QScrollArea()
            self.scroll.setWidget(fondo)
            self.scroll.setWidgetResizable(True)
            self.scroll.setFrameShape(QFrame.NoFrame)
            self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
            self.scroll.viewport().setAutoFillBackground(False)
            self.scroll.setFixedHeight(PANEL_ALTO_TEXTO)
            sombra = QGraphicsDropShadowEffect(self.scroll)       # la sombra va en la zona visible, no en todo el historial
            sombra.setBlurRadius(10)
            sombra.setOffset(0, 1)
            sombra.setColor(QColor(0, 0, 0, 230))
            self.scroll.setGraphicsEffect(sombra)
            barra = self.scroll.verticalScrollBar()
            barra.rangeChanged.connect(self._rango)
            barra.valueChanged.connect(self._movio)
            self.entrada = _Entrada()
            self.entrada.setFixedHeight(48)
            self.entrada.setPlaceholderText("Escribe aquí…")
            self.entrada.setStyleSheet(
                "QLineEdit { background: white; color: #111; border: 3px solid #7a7cff; border-radius: 24px;"
                " padding: 0 20px; font-size: 16px; selection-background-color: #bcbdff; }")
            lay.addWidget(self.scroll)
            lay.addWidget(self.entrada)
            self.entrada.returnPressed.connect(self._enviar)
            self.entrada.cerrar.connect(self.cerrado)
            self.entrada.textEdited.connect(self._toco)

        def _toco(self, *_):
            self.ultimo = time.time()

        def _rango(self, _minimo, maximo):
            """Cambió el largo del contenido: si estás viendo lo último, la vista se queda en lo último."""
            if self._pegado:
                self.scroll.verticalScrollBar().setValue(maximo)

        def _movio(self, valor):
            """Moviste la vista (rueda): leer el historial cuenta como actividad, para que el panel no se cierre solo."""
            self._toco()
            self._pegado = valor >= self.scroll.verticalScrollBar().maximum() - 2

        def agregar(self, rol, texto):
            self.mensajes.append((rol, texto))
            self.ultimo = time.time()
            self._pegado = True                 # un mensaje nuevo (tuyo o de la IA) siempre te lleva al final
            self._pintar()

        def limpiar(self):
            self.mensajes.clear()
            self._pegado = True
            self._pintar()

        def set_pensando(self, valor):
            if valor != self.pensando:
                self.pensando = valor
                self._pintar()

        def _pintar(self):
            partes = []
            for rol, txt in self.mensajes:                      # toda la conversación; con la rueda se sube y se baja
                t = html.escape(txt).replace("\n", "<br>")
                if rol == "tu":
                    partes.append(f'<p style="margin:0 0 8px 0; color:#cfd3d8;"><i>{t}</i></p>')
                else:
                    partes.append(f'<p style="margin:0 0 8px 0; color:#ffffff;">{t}</p>')
            if self.pensando:
                partes.append('<p style="margin:0; color:#aeb4bb;">…</p>')
            self.texto.setText(f'<div style="font-size:15px;">{"".join(partes)}</div>')

        def _enviar(self):
            t = self.entrada.text().strip()
            self.entrada.clear()
            self.ultimo = time.time()
            if t:
                self.enviado.emit(t)

        def mostrar(self, interactivo):
            cambia = self.interactivo != interactivo
            if cambia or not self.isVisible():
                self.interactivo = interactivo
                self.setWindowFlag(Qt.WindowTransparentForInput, not interactivo)
                self.setWindowFlag(Qt.WindowDoesNotAcceptFocus, not interactivo)
                self.setAttribute(Qt.WA_ShowWithoutActivating, not interactivo)
                self.entrada.setVisible(interactivo)
                self.layout().setContentsMargins(12, 12, 12, 0 if interactivo else 12)
                self.adjustSize()
                _esquina(self, MARGEN_PANEL)
                if not self.isVisible() or cambia:
                    self.ultimo = time.time()
                if not self.isVisible():
                    self._pegado = True                # al abrir, se ve lo último
                self.show()
                if interactivo:
                    forzar_foco(self)
                    self.entrada.setFocus()

        def ocultar(self):
            self.interactivo = None
            self.hide()

        def paintEvent(self, e):
            if PANEL_FONDO_ALPHA > 0:
                p = QPainter(self)
                p.setRenderHint(QPainter.Antialiasing)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(0, 0, 0, PANEL_FONDO_ALPHA))
                p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 18, 18)

    def _icono_bandeja():
        f = IMG_DIR / "icono.png"
        if f.exists():
            ic = QIcon(str(f))
            if not ic.isNull():
                return ic
        pix = QPixmap(64, 64)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(*COLORES["escuchando"]))
        p.drawEllipse(10, 10, 44, 44)
        p.end()
        return QIcon(pix)

    class Interfaz(QObject):
        """Decide qué se ve según lo que informa el motor."""

        def __init__(self, app, motor, senales):
            super().__init__()
            self.app, self.motor, self.senales = app, motor, senales
            self.atajos = None                 # el oyente de atajos globales (lo crea main)
            self.ventana = None                # la ventana de configuración, si está abierta
            self.orb, self.panel = OrbWindow(), PanelWindow()
            self.vista = ("reposo", False, False, False)
            senales.vista.connect(self.on_vista)
            senales.mensaje.connect(self.on_mensaje)
            senales.aviso.connect(self.on_aviso)
            senales.terminado.connect(self.salir)
            senales.abrir_ajustes.connect(self.abrir_ajustes)
            senales.error.connect(self.on_error)
            self.panel.enviado.connect(self.on_enviado)
            self.panel.cerrado.connect(lambda: motor.modo_texto(False))
            self.vigia = QTimer(self)
            self.vigia.timeout.connect(self._vigilar)
            self.vigia.start(1000)
            self.bandeja = self._crear_bandeja()

        def _crear_bandeja(self):
            tray = QSystemTrayIcon(_icono_bandeja(), self)
            tray.setToolTip("Segundo cerebro (cargando…)")
            menu = QMenu()
            self.act_activar = menu.addAction("Activar")
            self.act_activar.triggered.connect(self.motor.activar)
            menu.addAction("Modo texto").triggered.connect(self.motor.alternar_texto)
            self.act_wake = menu.addAction("Escuchar")
            self.act_wake.setCheckable(True)
            self.act_wake.toggled.connect(self.motor.activar_wake)
            menu.addSeparator()
            menu.addAction("Configuración…").triggered.connect(self.abrir_ajustes)
            menu.addAction("Salir").triggered.connect(self.salir)
            self._textos_bandeja()
            tray.setContextMenu(menu)
            tray.activated.connect(lambda r: self.motor.activar() if r == QSystemTrayIcon.Trigger else None)
            tray.show()
            if QSystemTrayIcon.supportsMessages():
                tray.showMessage("Segundo cerebro", "Iniciando… en unos segundos estará listo. "
                                 "Verás un ícono en la bandeja del sistema (si no lo ves, está bajo la flecha ^).",
                                 QSystemTrayIcon.Information, 5000)
            self._menu = menu
            return tray

        def on_vista(self, estado, sesion, entrada_texto, salida_texto):
            self.vista = (estado, sesion, entrada_texto, salida_texto)
            hay_orbe = estado in ("escuchando", "pensando", "hablando") and not entrada_texto
            hay_orbe = hay_orbe and self.ventana is None      # la configuración ocupa esa misma esquina
            hay_panel = entrada_texto or (salida_texto and sesion)
            if sc.VER_TEXTO:
                print(f"(pantalla: estado={estado} → círculo={'visible' if hay_orbe else 'oculto'}, "
                      f"panel={'visible' if hay_panel else 'oculto'})")
            if hay_orbe:
                self.orb.mostrar(estado)
            else:
                self.orb.ocultar()
            if hay_panel:
                if not self.panel.isVisible() and time.time() - self.panel.ultimo > 60:
                    self.panel.limpiar()
                self.panel.set_pensando(estado == "pensando")
                self.panel.mostrar(interactivo=entrada_texto)
            else:
                self.panel.set_pensando(False)
                self.panel.ocultar()

        def on_mensaje(self, rol, texto):
            self.panel.agregar(rol, texto)

        def on_enviado(self, texto):
            self.panel.agregar("tu", texto)
            self.motor.enviar_texto(texto)

        def on_error(self, texto):
            QMessageBox.critical(None, "Segundo cerebro", f"{texto}\n\nEl detalle queda en:\n{sc.LOG_PATH}")

        def on_aviso(self, texto):
            self.bandeja.setToolTip("Segundo cerebro")
            if QSystemTrayIcon.supportsMessages():
                self.bandeja.showMessage("Segundo cerebro", texto, QSystemTrayIcon.Information, 4000)

        def _vigilar(self):
            if (TEXTO_TIMEOUT and self.panel.isVisible() and self.panel.interactivo
                    and self.vista[0] != "pensando"
                    and time.time() - self.panel.ultimo > TEXTO_TIMEOUT):
                self.motor.modo_texto(False)

        # ---------- configuración ----------

        def _textos_bandeja(self):
            """El menú de la bandeja nombra la palabra de activación vigente."""
            self.act_activar.setText("Activar (como decir «{}»)".format(PALABRAS_ACTIVACION[0]))
            self.act_wake.setText(f"Escuchar «{PALABRAS_ACTIVACION[0]}»")
            self.act_wake.blockSignals(True)
            self.act_wake.setChecked(WAKE_ACTIVO)
            self.act_wake.blockSignals(False)

        def pausar_atajos(self):
            if self.atajos is not None:
                try:
                    self.atajos.stop()
                except Exception:
                    pass
                self.atajos = None

        def recargar_atajos(self):
            self.pausar_atajos()
            self.atajos = iniciar_atajos(self.motor, self.senales)

        def abrir_ajustes(self):
            if self.ventana is not None:
                self.ventana.raise_()
                forzar_foco(self.ventana)
                return
            self.pausar_atajos()               # mientras eliges una tecla, los atajos actuales no deben dispararse
            try:
                self.ventana = aj.VentanaAjustes(sys.modules[__name__], self.motor, self.senales)
                self.ventana.guardado.connect(self.on_guardado)
                self.ventana.finished.connect(self._cerro_ajustes)
                self.ventana.show()
                self.orb.ocultar()
                forzar_foco(self.ventana)
            except Exception as e:
                sc.log_error(e)
                self.ventana = None
                self.recargar_atajos()
                self.on_error(f"No pude abrir la configuración: {e}")

        def _cerro_ajustes(self, *_):
            if self.ventana is not None:
                self.ventana.deleteLater()
                self.ventana = None
            self.on_vista(*self.vista)         # vuelve el círculo si había una sesión abierta
            self.recargar_atajos()             # con las teclas nuevas (o las de siempre si cancelaste)

        def on_guardado(self, antes, despues):
            """Ya se aplicó y se escribió todo; aquí se avisa a lo que necesita enterarse."""
            cambio = lambda *ks: any(antes.get(k) != despues.get(k) for k in ks)
            self._textos_bandeja()
            if cambio("wake_activo"):
                self.motor.activar_wake(WAKE_ACTIVO)
            if cambio("voz", "voz_speaker"):
                self.motor.cambiar_voz(sc.VOZ_ELEGIDA, sc.VOZ_SPEAKER)
            if cambio("mic"):
                self.motor.reabrir_microfono()
            if cambio("llm"):
                self.motor.calentar_modelo(antes.get("llm"))
            if cambio("orb_tam"):
                self.orb.reconfigurar()
            if cambio("whisper"):
                r = QMessageBox.question(None, "Reiniciar", "Cambiaste el modelo de reconocimiento de voz. Para "
                                         "aplicarlo hay que reiniciar el programa. ¿Reiniciar ahora?")
                if r == QMessageBox.Yes:
                    aj.reiniciar()
                    self.salir()

        def salir(self):
            self.motor.salir()
            self.bandeja.hide()
            self.app.quit()


def iniciar_atajos(motor, senales=None):
    """Atajos de teclado globales (funcionan aunque otra aplicación esté en primer plano)."""
    try:
        from pynput import keyboard
        teclas = {TECLA_ACTIVAR: motor.activar, TECLA_TEXTO: motor.alternar_texto}
        if TECLA_DETENER:
            teclas[TECLA_DETENER] = motor.detener
        if TECLA_AJUSTES and senales is not None:
            teclas[TECLA_AJUSTES] = senales.abrir_ajustes.emit
        hk = keyboard.GlobalHotKeys(teclas)
        hk.start()
        return hk
    except Exception as e:
        sc.log_error(e)
        print("No pude registrar los atajos de teclado (¿falta pynput?). Puedes usar el ícono de la bandeja.")
        return None


def instalar_aviso_de_errores():
    """Un error inesperado se anota en errores.log y se muestra en un diálogo, en vez de perderse en silencio
    (sobre todo con pythonw, que no tiene consola)."""
    import traceback
    mostrando = []

    def registrar(tipo, valor, tb):
        try:
            sc.CARPETA.mkdir(parents=True, exist_ok=True)
            with open(sc.LOG_PATH, "a", encoding="utf-8") as f:
                f.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}]\n" + "".join(traceback.format_exception(tipo, valor, tb)))
        except Exception:
            pass

    def gancho(tipo, valor, tb):
        registrar(tipo, valor, tb)
        sys.__excepthook__(tipo, valor, tb)
        if HAY_QT and QApplication.instance() is not None and not mostrando:
            mostrando.append(1)
            try:
                QMessageBox.critical(None, "Segundo cerebro", f"Ocurrió un error inesperado:\n{valor}\n\n"
                                     f"El detalle queda en:\n{sc.LOG_PATH}")
            finally:
                mostrando.clear()

    sys.excepthook = gancho
    threading.excepthook = lambda a: registrar(a.exc_type, a.exc_value, a.exc_traceback)


def autoprueba():
    """Comprueba que el .exe lleve todo adentro (lo usa CREAR_EXE.bat)."""
    try:
        import ctranslate2, faster_whisper, numpy, onnxruntime, sounddevice  # noqa: F401
        from faster_whisper.utils import get_assets_path
        from pynput import keyboard  # noqa: F401
        sc.Voz._piper_voice()
        from piper_tts.phonemize_espeak import ESPEAK_DATA_DIR
        assert (ESPEAK_DATA_DIR / "phontab").exists(), f"faltan los datos de la voz en {ESPEAK_DATA_DIR}"
        assert HAY_QT and os.listdir(get_assets_path())
    except Exception as e:
        print("Falta algo:", repr(e))
        sys.exit(1)
    print("Todo incluido.")
    sys.exit(0)


def main():
    if "--probar" in sys.argv:
        autoprueba()
    if not HAY_QT:
        print("Falta PySide6. Instálalo con:  pip install PySide6 pynput")
        sys.exit(1)
    sc.CARPETA.mkdir(parents=True, exist_ok=True)
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    for aviso in aj.cargar_ajustes(sys.modules[__name__]):     # lo guardado en el menú de configuración
        print(aviso)
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    instalar_aviso_de_errores()
    try:                                   # nombres de teclas y botones de Qt en español (Espacio, Sí / No…)
        from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
        tr = QTranslator(app)
        if tr.load(QLocale("es"), "qtbase", "_", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
            app.installTranslator(tr)
    except Exception as e:
        sc.log_error(e)
    print(f"INTERFAZ GRÁFICA iniciada · plataforma Qt: {app.platformName()} · "
          f"bandeja del sistema disponible: {'sí' if QSystemTrayIcon.isSystemTrayAvailable() else 'NO'}")
    senales = Senales()
    motor = Motor(senales)
    ui = Interfaz(app, motor, senales)
    motor.iniciar()
    ui.atajos = iniciar_atajos(motor, senales)
    signal.signal(signal.SIGINT, lambda *a: ui.salir())
    latido = QTimer()                       # deja que Python atienda Ctrl+C mientras corre Qt
    latido.timeout.connect(lambda: None)
    latido.start(300)
    codigo = app.exec()
    motor.salir()
    ui.pausar_atajos()
    sys.exit(codigo)


if __name__ == "__main__":
    main()
