#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Segundo cerebro local (por voz o por texto).

Le cuentas cualquier cosa y se la preguntas más adelante. No hay categorías ni
reglas fijas: el modelo decide qué vale la pena recordar, cuándo actualizar un
recuerdo y cuándo olvidarlo. Lo único "fijo" son las redes de seguridad:
  - todo lo que dices queda guardado tal cual (tabla `registro`),
  - nada se borra de verdad (olvidar = marcar como no vigente),
  - cada cambio guarda cómo estaba antes (se puede deshacer).

Todo corre en tu computador:
  oído    -> faster-whisper
  cerebro -> Ollama (modelo de lenguaje con herramientas + modelo de embeddings)
  voz     -> Piper
  memoria -> SQLite (~/.segundo_cerebro/cerebro.db)

Uso:
  python segundo_cerebro.py                    # por voz
  python segundo_cerebro.py --texto            # por teclado (ideal para probar)
  python segundo_cerebro.py --memoria          # lista todo lo que recuerda
  python segundo_cerebro.py --memoria --todo   # incluye lo olvidado
  python segundo_cerebro.py --repaso           # que ordene su memoria ahora
  python segundo_cerebro.py --deshacer-repaso  # revierte el último repaso
  python segundo_cerebro.py --importar-viejo   # trae los datos de asistente.py
  python segundo_cerebro.py --mic              # diagnóstico del micrófono
  python segundo_cerebro.py --preferencias     # muestra su personalidad y las preferencias que le diste
  python segundo_cerebro.py --sin-preferencias # borra las preferencias dadas por voz

Personalidad: se edita en ~/.segundo_cerebro/personalidad.json (nombre, tono, brevedad, tratamiento...).
Se relee en cada turno, así que no hace falta reiniciar. También se puede pedir por voz:
"sé más breve", "háblame de usted", "pregúntame menos"... y queda guardado como preferencia.

Instalación:
  1) Instala Ollama: https://ollama.com
  2) pip install faster-whisper sounddevice numpy piper-tts   (solo texto: pip install numpy)
  La primera vez descarga los modelos solos.
"""

import datetime as dt
import json
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path

import numpy as np

# ============================== CONFIGURACIÓN ==============================

LLM_MODEL = "qwen2.5:7b"          # decide qué recordar: con 3b se equivoca bastante; mejor 7b o más
EMBED_MODEL = "bge-m3"            # búsqueda por significado (buen español). Alternativa liviana: "nomic-embed-text"
NUM_CTX = 8192
WHISPER_MODEL = "small"           # "base" = más rápido, "medium" = más preciso
VOCES_PIPER = ["es_MX-claude-high", "es_ES-davefx-medium"]  # se prueban en orden
VOZ_ELEGIDA = None         # voz elegida en el menú de configuración (se prueba antes que las de arriba)
VOZ_SPEAKER = None         # en voces con varios hablantes: cuál (None = el primero)
PALABRA_CLAVE = None              # ej: "oye" para que solo responda si empiezas con esa palabra
SILENCIO_FIN = 0.9                # segundos de silencio para dar por terminada tu frase
VER_TEXTO = True                  # True para depurar (muestra lo que entendió y qué herramientas usa)
MIC_DISPOSITIVO = None            # número de micrófono (mira "--mic"); None = el del sistema
UMBRAL_MIN = 0.006                # sensibilidad: más bajo = escucha más bajito
OLLAMA_URL = "http://127.0.0.1:11434"   # 127.0.0.1 y no "localhost": en Windows este último prueba primero IPv6 y puede sumar ~2 s por llamada

# --- velocidad ---
ANALISIS = True            # False = más rápido: el modelo no escribe su "análisis" (algo menos preciso con fechas)
TODO_SI_CABE = 30          # con este número de recuerdos o menos, el modelo los ve todos: más rápido y más exacto
WHISPER_BEAM = 3           # 1 = transcribe más rápido, con algo menos de precisión
VELOCIDAD_VOZ = 1.0        # 1.0 normal; 1.15 = habla un poco más rápido
MOSTRAR_TIEMPOS = True     # muestra cuánto tarda cada etapa (útil para saber qué acelerar)

K_CONTEXTO = 8                    # recuerdos parecidos que se le muestran al modelo en cada turno
N_RECIENTES = 4                   # y los últimos que se tocaron
MAX_CONTEXTO = 24
SIM_AVISO = 0.90                  # a partir de qué parecido se le avisa al modelo de un posible duplicado

REPASO_AL_INICIAR = True          # ordena la memoria (fusiona duplicados, marca lo vencido) si toca
REPASO_CADA_HORAS = 20
REPASO_LOTE = 80                  # cuántos recuerdos revisa como máximo por repaso
REPASO_VUELVE_A_REVISAR_DIAS = 30

CARPETA = Path.home() / ".segundo_cerebro"
DB_PATH = CARPETA / "cerebro.db"
LOG_PATH = CARPETA / "errores.log"
_VIEJO = Path.home() / ".asistente_voz"
VOCES_DIR = (_VIEJO / "voces") if (_VIEJO / "voces").exists() else (CARPETA / "voces")

# --- personalidad ---
# Valores por defecto. La primera vez se crea ~/.segundo_cerebro/personalidad.json con esto: edita ese archivo
# (se relee en cada turno). Las preferencias dadas por voz se suman a esto y mandan sobre ello.
PERSONALIDAD_PATH = CARPETA / "personalidad.json"
PERSONALIDAD = {
    "nombre": "Cerebro",           # cómo se llama
    "tratamiento": "tú",           # "tú" o "usted"
    "tono": "amable y natural",    # libre: "formal", "bromista", "directo", "tranquilo"...
    "brevedad": "normal",          # "minima" | "corta" | "normal" | "detallada"
    "preguntas": "normal",         # "pocas" | "normal" | "muchas": cuánto pide aclaraciones
    "max_frases": None,            # tope duro de frases habladas en la respuesta (ej: 2). None = sin tope
    "extra": "",                   # instrucciones libres. Ej: "Termina siempre con una palabra de ánimo."
}
BREVEDAD = {
    "minima": "Mínimas: confirma con una o dos palabras ('Anotado.', 'Listo.') y, al contestar, di solo el dato en una frase muy corta.",
    "corta": "Una sola frase corta. Al confirmar algo guardado, di solo lo esencial.",
    "normal": "Una o dos frases cortas.",
    "detallada": "Puedes explayarte hasta cuatro frases cuando ayude, sin dar vueltas.",
}
PREGUNTAS = {
    "pocas": "Pregunta solo si no puedes actuar sin riesgo de borrar o cambiar algo equivocado; en lo demás haz tu mejor suposición y dila.",
    "normal": "Pregunta cuando la respuesta cambiaría lo que haces y no puedes deducirla (mira 'Cuándo preguntar').",
    "muchas": "Ante la menor duda, aclara antes de actuar, con una pregunta corta y opciones.",
}

DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
         "agosto", "septiembre", "octubre", "noviembre", "diciembre"]

# Frases que Whisper inventa cuando solo hay ruido
ALUCINACIONES = [
    "subtitulos", "amara org", "gracias por ver", "suscribete", "no olvides suscribirte",
    "hasta la proxima", "musica", "chao chao",
]
SALIR = ("apagate", "apaga te", "cierrate", "adios", "hasta luego", "salir")


# ================================ UTILIDADES ===============================

def norm(s):
    """minúsculas, sin acentos ni signos"""
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9ñ ]+", " ", s).strip()


def log_error(e=None):
    CARPETA.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(f"\n[{dt.datetime.now().isoformat()}]\n{traceback.format_exc()}\n")


def http_json(url, data=None, timeout=60):
    req = urllib.request.Request(url)
    if data is not None:
        req.data = json.dumps(data).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def valid_date(s):
    if isinstance(s, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", s.strip()):
        try:
            dt.date.fromisoformat(s.strip())
            return s.strip()
        except ValueError:
            return None
    return None


def a_int(x):
    try:
        return int(str(x).strip().lstrip("#"))
    except (ValueError, TypeError):
        return None


def fecha_larga(d):
    return f"{DIAS[d.weekday()]} {d.day} de {MESES[d.month - 1]} de {d.year}"


def ahora_texto(ahora):
    return f"Ahora es {fecha_larga(ahora.date())}, {ahora.strftime('%H:%M')}."


def calendario(ahora):
    """Tabla de días cercanos: así el modelo resuelve 'el viernes' mirando, no calculando."""
    hoy = ahora.date()
    lunes = hoy - dt.timedelta(days=hoy.weekday())

    def rango(a, b):
        return (f"del {DIAS[a.weekday()]} {a.day} de {MESES[a.month - 1]} "
                f"al {DIAS[b.weekday()]} {b.day} de {MESES[b.month - 1]} de {b.year}")

    d = dt.timedelta
    lineas = [f"- esta semana: {rango(lunes, lunes + d(days=6))}",
              f"- la próxima semana: {rango(lunes + d(days=7), lunes + d(days=13))}",
              f"- la semana pasada: {rango(lunes - d(days=7), lunes - d(days=1))}"]
    nombres = {-2: "anteayer", -1: "ayer", 0: "hoy", 1: "mañana", 2: "pasado mañana"}
    for n in range(-7, 15):
        f = hoy + d(days=n)
        etiqueta = nombres.get(n) or (f"hace {-n} días" if n < 0 else f"dentro de {n} días")
        lineas.append(f"- {etiqueta}: {fecha_larga(f)}")
    return "\n".join(lineas)


def limpiar_para_voz(t):
    t = re.sub(r"[*_`#]+", "", t or "")
    t = re.sub(r"\s*\n+\s*", ". ", t)
    return re.sub(r"\s{2,}", " ", t).strip()


# ================================ EMBEDDINGS ===============================

def embed(textos):
    r = http_json(OLLAMA_URL + "/api/embed",
                  {"model": EMBED_MODEL, "input": textos, "keep_alive": "60m"}, timeout=120)
    m = np.array(r["embeddings"], dtype="float32")
    n = np.linalg.norm(m, axis=1, keepdims=True)
    n[n == 0] = 1
    return m / n


_EMB_CACHE = {}


def embed_uno(texto):
    """embed con memoria de las últimas consultas (la frase de antes se vuelve a buscar en cada turno)."""
    v = _EMB_CACHE.get(texto)
    if v is None:
        v = embed([texto])[0]
        if len(_EMB_CACHE) > 64:
            _EMB_CACHE.clear()
        _EMB_CACHE[texto] = v
    return v


def frases_de(t):
    return [f for f in re.split(r"(?<=[.!?])\s+", t or "") if f]


_PERS = {"mtime": None, "datos": dict(PERSONALIDAD)}


def personalidad_actual():
    """Lee personalidad.json (y lo crea la primera vez). Se relee solo si cambió el archivo."""
    try:
        if PERSONALIDAD_PATH.exists():
            mt = PERSONALIDAD_PATH.stat().st_mtime
            if mt != _PERS["mtime"]:
                d = json.loads(PERSONALIDAD_PATH.read_text(encoding="utf-8"))
                datos = dict(PERSONALIDAD)
                datos.update({k: v for k, v in d.items() if k in PERSONALIDAD})
                _PERS.update(mtime=mt, datos=datos)
        elif _PERS["mtime"] is None:
            CARPETA.mkdir(parents=True, exist_ok=True)
            PERSONALIDAD_PATH.write_text(json.dumps(PERSONALIDAD, ensure_ascii=False, indent=2), encoding="utf-8")
            _PERS["mtime"] = PERSONALIDAD_PATH.stat().st_mtime
    except Exception as e:
        log_error(e)
    return _PERS["datos"]


# ================================= MEMORIA =================================

class Memoria:
    def __init__(self):
        CARPETA.mkdir(parents=True, exist_ok=True)
        self._respaldo_diario()
        self.db = sqlite3.connect(DB_PATH)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS registro(
                id INTEGER PRIMARY KEY, creado TEXT, texto TEXT);
            CREATE TABLE IF NOT EXISTS recuerdos(
                id INTEGER PRIMARY KEY, creado TEXT, actualizado TEXT, contenido TEXT,
                vigente INTEGER DEFAULT 1, motivo_baja TEXT, revisado TEXT,
                embedding BLOB, emb_modelo TEXT);
            CREATE TABLE IF NOT EXISTS cambios(
                id INTEGER PRIMARY KEY, turno INTEGER, cuando TEXT, recuerdo_id INTEGER,
                accion TEXT, antes_contenido TEXT, antes_vigente INTEGER, deshecho INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS preferencias(
                id INTEGER PRIMARY KEY, creado TEXT, contenido TEXT, vigente INTEGER DEFAULT 1);
        """)
        self.turno = 0                      # >0: turno de usuario; <0: un repaso
        self.permitidos = None              # en un repaso, solo se pueden tocar estos ids
        self.tocados = deque(maxlen=12)     # ids que se guardaron, cambiaron o mostraron hace poco
        self.historial = deque(maxlen=6)    # conversación reciente (para entender "elimínalo")
        self._cache = None
        self.db.commit()

    # ---------- básicos ----------

    def _respaldo_diario(self):
        if not DB_PATH.exists():
            return
        carpeta = CARPETA / "respaldos"
        carpeta.mkdir(exist_ok=True)
        destino = carpeta / f"cerebro-{dt.date.today().isoformat()}.db"
        if not destino.exists():
            shutil.copy2(DB_PATH, destino)
            for v in sorted(carpeta.glob("cerebro-*.db"))[:-30]:
                v.unlink()

    @staticmethod
    def _ahora():
        return dt.datetime.now().isoformat(timespec="seconds")

    def meta_get(self, k):
        r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return r["v"] if r else None

    def meta_set(self, k, v):
        self.db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES(?,?)", (k, v))
        self.db.commit()

    def registrar(self, texto):
        """Todo lo que dices queda guardado tal cual, pase lo que pase."""
        cur = self.db.execute("INSERT INTO registro(creado, texto) VALUES(?,?)", (self._ahora(), texto))
        self.db.commit()
        self.turno = cur.lastrowid
        return self.turno

    def obtener(self, rid):
        return self.db.execute("SELECT * FROM recuerdos WHERE id=?", (rid,)).fetchone()

    def recientes(self, n):
        return self.db.execute(
            "SELECT * FROM recuerdos WHERE vigente=1 ORDER BY actualizado DESC, id DESC LIMIT ?", (n,)).fetchall()

    def _cambio(self, rid, accion, antes):
        self.db.execute(
            "INSERT INTO cambios(turno, cuando, recuerdo_id, accion, antes_contenido, antes_vigente)"
            " VALUES(?,?,?,?,?,?)",
            (self.turno, self._ahora(), rid, accion,
             antes["contenido"] if antes else None, antes["vigente"] if antes else None))

    def _indexar(self, rid, texto):
        try:
            v = embed([texto])[0]
            self.db.execute("UPDATE recuerdos SET embedding=?, emb_modelo=? WHERE id=?",
                            (v.tobytes(), EMBED_MODEL, rid))
        except Exception as e:
            log_error(e)
            self.db.execute("UPDATE recuerdos SET embedding=NULL, emb_modelo=NULL WHERE id=?", (rid,))
        self._cache = None

    def reindexar(self):
        """Calcula el embedding de lo que no lo tenga (o de otro modelo)."""
        filas = self.db.execute(
            "SELECT id, contenido FROM recuerdos WHERE vigente=1 "
            "AND (embedding IS NULL OR emb_modelo IS NOT ?)", (EMBED_MODEL,)).fetchall()
        if not filas:
            return
        if len(filas) > 20:
            print(f"Indexando {len(filas)} recuerdos...")
        for i in range(0, len(filas), 32):
            lote = filas[i:i + 32]
            try:
                vs = embed([r["contenido"] for r in lote])
            except Exception as e:
                log_error(e)
                return
            for r, v in zip(lote, vs):
                self.db.execute("UPDATE recuerdos SET embedding=?, emb_modelo=? WHERE id=?",
                                (v.tobytes(), EMBED_MODEL, r["id"]))
        self.db.commit()
        self._cache = None

    # ---------- escribir ----------

    def guardar(self, contenido, creado=None):
        """Devuelve (id, aviso). id es None si ya existía algo idéntico."""
        cn = norm(contenido)
        for r in self.db.execute("SELECT id, contenido FROM recuerdos WHERE vigente=1"):
            if norm(r["contenido"]) == cn:
                return None, f"Ya existía idéntico: #{r['id']}. No guardé nada."
        vec, aviso = None, ""
        try:
            vec = embed([contenido])[0]
            idx = self._indice()
            if idx["mat"] is not None and len(idx["ids"]):
                sims = idx["mat"] @ vec
                j = int(np.argmax(sims))
                if sims[j] >= SIM_AVISO:
                    aviso = (f"Ojo: se parece mucho a #{idx['ids'][j]}. Si eran lo mismo, "
                             f"actualiza ese y olvida el nuevo.")
        except Exception as e:
            log_error(e)
        ahora = creado or self._ahora()
        cur = self.db.execute(
            "INSERT INTO recuerdos(creado, actualizado, contenido, vigente, embedding, emb_modelo)"
            " VALUES(?,?,?,1,?,?)",
            (ahora, ahora, contenido, vec.tobytes() if vec is not None else None,
             EMBED_MODEL if vec is not None else None))
        rid = cur.lastrowid
        self._cambio(rid, "guardar", None)
        self.db.commit()
        self._cache = None
        self.tocados.append(rid)
        return rid, aviso

    def actualizar(self, rid, contenido):
        antes = self.obtener(rid)
        self._cambio(rid, "actualizar", antes)
        self.db.execute("UPDATE recuerdos SET contenido=?, vigente=1, motivo_baja=NULL, actualizado=?, revisado=NULL"
                        " WHERE id=?", (contenido, self._ahora(), rid))
        self._indexar(rid, contenido)
        self.db.commit()
        self.tocados.append(rid)

    def olvidar(self, rid, motivo):
        antes = self.obtener(rid)
        self._cambio(rid, "olvidar", antes)
        self.db.execute("UPDATE recuerdos SET vigente=0, motivo_baja=?, actualizado=? WHERE id=?",
                        (motivo or "sin motivo", self._ahora(), rid))
        self.db.commit()
        self._cache = None

    def deshacer(self, repaso=False):
        """Revierte el último grupo de cambios (del último turno, o del último repaso)."""
        if repaso:
            t = self.db.execute("SELECT MIN(turno) FROM cambios WHERE deshecho=0 AND turno<0").fetchone()[0]
        else:
            t = self.db.execute("SELECT MAX(turno) FROM cambios WHERE deshecho=0 AND turno>0 AND turno<>?",
                                (self.turno,)).fetchone()[0]
        if t is None:
            return []
        cambios = self.db.execute("SELECT * FROM cambios WHERE turno=? AND deshecho=0 ORDER BY id DESC",
                                  (t,)).fetchall()
        desc = []
        for c in cambios:
            rid, ahora = c["recuerdo_id"], self._ahora()
            actual = self.obtener(rid)
            if c["accion"] == "guardar":
                self.db.execute("UPDATE recuerdos SET vigente=0, motivo_baja='deshecho', actualizado=? WHERE id=?",
                                (ahora, rid))
                desc.append(f"quité «{actual['contenido']}»")
            else:
                self.db.execute(
                    "UPDATE recuerdos SET contenido=?, vigente=?, motivo_baja=?, actualizado=? WHERE id=?",
                    (c["antes_contenido"], c["antes_vigente"],
                     None if c["antes_vigente"] else actual["motivo_baja"], ahora, rid))
                self._indexar(rid, c["antes_contenido"])
                desc.append(f"devolví «{c['antes_contenido']}»")
            self.db.execute("UPDATE cambios SET deshecho=1 WHERE id=?", (c["id"],))
        self.db.commit()
        self._cache = None
        return desc

    # ---------- buscar ----------

    def _indice(self):
        if self._cache is not None:
            return self._cache
        filas = self.db.execute(
            "SELECT id, contenido, creado, embedding, emb_modelo FROM recuerdos "
            "WHERE vigente=1 ORDER BY id").fetchall()
        ids, creados, prefijos, vecs, dim = [], [], [], [], None
        for r in filas:
            ids.append(r["id"])
            creados.append(r["creado"] or "")
            prefijos.append({w[:5] for w in norm(r["contenido"]).split()})
            v = None
            if r["embedding"] and r["emb_modelo"] == EMBED_MODEL:
                v = np.frombuffer(r["embedding"], dtype="float32")
                dim = dim or len(v)
            vecs.append(v)
        mat = None
        if dim:
            mat = np.stack([v if (v is not None and len(v) == dim) else np.zeros(dim, dtype="float32")
                            for v in vecs])
        self._cache = {"ids": ids, "creados": creados, "prefijos": prefijos, "mat": mat}
        return self._cache

    def buscar(self, consulta, k=8, desde=None, hasta=None):
        """Búsqueda híbrida: significado (embeddings) + palabras. desde/hasta filtran por cuándo se dijo."""
        idx = self._indice()
        n = len(idx["ids"])
        if not n:
            return []
        d0, d1 = valid_date(desde), valid_date(hasta)
        consulta = (consulta or "").strip()

        def en_rango(i):
            c = idx["creados"][i][:10]
            return not ((d0 and c < d0) or (d1 and c > d1))

        if not consulta:                      # solo filtro de fechas: lo más reciente primero
            out = []
            for i in range(n - 1, -1, -1):
                if en_rango(i):
                    out.append(self.obtener(idx["ids"][i]))
                    if len(out) >= k:
                        break
            return out

        toks = [w[:5] for w in norm(consulta).split() if len(w) >= 3 or w.isdigit()]
        lex = np.zeros(n, dtype="float32")
        if toks:
            for i, pref in enumerate(idx["prefijos"]):
                lex[i] = sum(1 for t in toks if t in pref) / len(toks)
        sem = None
        if idx["mat"] is not None:
            try:
                sem = idx["mat"] @ embed_uno(consulta)
            except Exception as e:
                log_error(e)
        total = (0.75 * sem + 0.25 * lex) if sem is not None else lex
        out = []
        for i in np.argsort(-total):
            if not en_rango(int(i)):
                continue
            if sem is None and total[i] <= 0:
                break
            out.append(self.obtener(idx["ids"][int(i)]))
            if len(out) >= k:
                break
        return out

    # ---------- preferencias (cómo quiere la persona que te comportes) ----------

    def preferencias(self):
        return self.db.execute("SELECT * FROM preferencias WHERE vigente=1 ORDER BY id").fetchall()

    def guardar_preferencia(self, contenido):
        cn = norm(contenido)
        for r in self.preferencias():
            if norm(r["contenido"]) == cn:
                return None
        cur = self.db.execute("INSERT INTO preferencias(creado, contenido, vigente) VALUES(?,?,1)",
                              (self._ahora(), contenido))
        self.db.commit()
        return cur.lastrowid

    def quitar_preferencia(self, pid):
        cur = self.db.execute("UPDATE preferencias SET vigente=0 WHERE id=? AND vigente=1", (pid,))
        self.db.commit()
        return cur.rowcount > 0

    # ---------- herramientas que usa el modelo ----------

    def ejecutar(self, nombre, a, acciones):
        if VER_TEXTO:
            print(f"  (herramienta: {nombre} {json.dumps(a, ensure_ascii=False)})")
        if not isinstance(a, dict):
            a = {}
        try:
            if nombre == "preferencia":
                c = str(a.get("contenido") or "").strip()
                if not c:
                    return "Error: falta el contenido."
                pid = self.guardar_preferencia(c)
                if pid is None:
                    return "Esa preferencia ya existía."
                acciones.append(("preferencia", pid, c))
                return f"Preferencia guardada (n.º {pid})."

            if nombre == "quitar_preferencia":
                pid = a_int(a.get("id"))
                if pid is None or not self.quitar_preferencia(pid):
                    return "Error: no existe esa preferencia. Usa solo los números de la lista."
                acciones.append(("quitar_preferencia", pid, ""))
                return f"Preferencia n.º {pid} quitada."

            if nombre == "guardar":
                c = str(a.get("contenido") or "").strip()
                if not c:
                    return "Error: falta el contenido."
                rid, aviso = self.guardar(c)
                if rid is None:
                    return aviso
                acciones.append(("guardar", rid, c))
                return f"Guardado como #{rid}." + (" " + aviso if aviso else "")

            if nombre in ("actualizar", "olvidar"):
                rid = a_int(a.get("id"))
                r = self.obtener(rid) if rid is not None else None
                if not r:
                    return "Error: no existe un recuerdo con ese id. Usa solo ids de la lista."
                if self.permitidos is not None and rid not in self.permitidos:
                    return "Error: ese recuerdo no está en esta revisión."
                if nombre == "actualizar":
                    c = str(a.get("contenido") or "").strip()
                    if not c:
                        return "Error: falta el contenido nuevo."
                    self.actualizar(rid, c)
                    acciones.append(("actualizar", rid, c))
                    return f"Actualizado #{rid}."
                if not r["vigente"]:
                    return f"#{rid} ya estaba olvidado."
                self.olvidar(rid, str(a.get("motivo") or ""))
                acciones.append(("olvidar", rid, r["contenido"]))
                return f"Olvidado #{rid}."

            if nombre == "buscar":
                filas = self.buscar(str(a.get("consulta") or ""), 20, a.get("desde"), a.get("hasta"))
                for r in filas:
                    self.tocados.append(r["id"])
                return "\n".join(linea_recuerdo(r) for r in filas) or "No encontré nada."

            if nombre == "deshacer":
                desc = self.deshacer()
                if not desc:
                    acciones.append(("sin_deshacer", 0, ""))
                    return "No hay nada que deshacer."
                acciones.append(("deshacer", 0, ""))
                return "Deshecho: " + "; ".join(desc) + "."

            return "Error: herramienta desconocida."
        except Exception as e:
            log_error(e)
            return f"Error: {e}"

    # ---------- repaso ----------

    def repaso_pendiente(self):
        ultimo = self.meta_get("ultimo_repaso")
        if ultimo:
            try:
                horas = (dt.datetime.now() - dt.datetime.fromisoformat(ultimo)).total_seconds() / 3600
                if horas < REPASO_CADA_HORAS:
                    return False
            except ValueError:
                pass
        return bool(self.para_repaso(1))

    def para_repaso(self, limite):
        lim = (dt.datetime.now() - dt.timedelta(days=REPASO_VUELVE_A_REVISAR_DIAS)).isoformat(timespec="seconds")
        return self.db.execute(
            "SELECT * FROM recuerdos WHERE vigente=1 AND (revisado IS NULL OR revisado < ?) "
            "ORDER BY (revisado IS NOT NULL), id LIMIT ?", (lim, limite)).fetchall()

    def marcar_revisados(self, ids):
        ahora = self._ahora()
        for i in ids:
            self.db.execute("UPDATE recuerdos SET revisado=? WHERE id=? AND vigente=1", (ahora, i))
        self.db.commit()


def linea_recuerdo(r):
    creado = dt.datetime.fromisoformat(r["creado"]).date()
    t = f"#{r['id']} (dicho el {fecha_larga(creado)}"
    if (r["actualizado"] or "")[:10] != (r["creado"] or "")[:10]:
        t += f", actualizado el {fecha_larga(dt.date.fromisoformat(r['actualizado'][:10]))}"
    t += ")"
    if not r["vigente"]:
        t += " [OLVIDADO]"
    return f"{t} {r['contenido']}"


# ============================== OÍDO (micrófono) ===========================

SR = 16000
FRAME = 480  # 30 ms


class Oido:
    """Micrófono + Whisper. El micrófono queda abierto y solo alimenta la cola cuando `capturando` es True
    (así se puede dejar de escuchar mientras el asistente habla, sin cerrar y abrir el dispositivo)."""

    def __init__(self, modelo_wake=None):
        from faster_whisper import WhisperModel  # noqa: F401
        self.np = np
        self._disp, self._calc = "cpu", "int8"
        try:
            import ctranslate2
            if ctranslate2.get_cuda_device_count() > 0:
                self._disp, self._calc = "cuda", "float16"
        except Exception:
            pass
        self.model = self._cargar(WHISPER_MODEL)
        self.model_wake = self._cargar(modelo_wake) if modelo_wake else None   # modelo liviano para la palabra clave
        self.q = queue.Queue()
        self.ruido = 0.006
        self.stream = None
        self.capturando = False

    def _cargar(self, nombre):
        from faster_whisper import WhisperModel
        try:
            m = WhisperModel(nombre, device=self._disp, compute_type=self._calc)
            list(m.transcribe(self.np.zeros(SR, dtype="float32"), language="es")[0])
            return m
        except Exception:
            if self._disp == "cpu":
                raise
            self._disp, self._calc = "cpu", "int8"
            return self._cargar(nombre)

    # ---------- micrófono ----------

    def _callback(self, indata, frames, t, status):
        if self.capturando:
            self.q.put(indata[:, 0].copy())

    def abrir(self):
        if self.stream is not None:
            return
        import sounddevice as sd
        self.stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=FRAME,
                                     device=MIC_DISPOSITIVO, callback=self._callback)
        self.stream.start()
        self.capturando = True

    def cerrar(self):
        self.capturando = False
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        self._vaciar()

    def _vaciar(self):
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                break

    def pausar(self):
        """Deja de escuchar (por ejemplo mientras habla el asistente) y descarta lo captado."""
        self.capturando = False
        self._vaciar()

    def reanudar(self):
        self._vaciar()
        self.capturando = True

    # ---------- escuchar ----------

    def escuchar_hasta(self, cancelar=None, timeout=None):
        """Espera a que hables y devuelve ("audio", datos) con tu frase. Otras salidas:
        ("ruido", None) si fue un sonido muy corto, ("timeout", None) si pasaron `timeout` segundos sin que
        empezaras a hablar, ("cancelado", None) si se activó el Event `cancelar`."""
        pre = deque(maxlen=10)          # 0.3 s antes de que empieces a hablar
        frames, grabando = [], False
        seguidos, silencio = 0, 0
        t0 = time.time()
        while True:
            if cancelar is not None and cancelar.is_set():
                return "cancelado", None
            if not grabando and timeout is not None and time.time() - t0 > timeout:
                return "timeout", None
            try:
                f = self.q.get(timeout=0.1)
            except queue.Empty:
                continue
            rms = float(np.sqrt(np.mean(f ** 2)))
            umbral = max(UMBRAL_MIN, self.ruido * 3.0)
            if not grabando:
                pre.append(f)
                if rms > umbral:
                    seguidos += 1
                    if seguidos >= 3:
                        grabando = True
                        frames = list(pre)
                        silencio = 0
                else:
                    seguidos = 0
                    self.ruido = min(0.05, 0.95 * self.ruido + 0.05 * rms)
            else:
                frames.append(f)
                silencio = 0 if rms > umbral * 0.6 else silencio + 1
                if silencio * 0.03 >= SILENCIO_FIN or len(frames) * 0.03 > 30:
                    break
        if len(frames) * 0.03 - SILENCIO_FIN < 0.35:
            return "ruido", None
        return "audio", np.concatenate(frames)

    def escuchar(self):
        """Versión simple (modo consola): devuelve el audio de tu frase, o None si fue ruido."""
        self.abrir()
        self.reanudar()
        r, audio = self.escuchar_hasta()
        return audio if r == "audio" else None

    # ---------- transcribir ----------

    def _limpiar(self, segs):
        partes = [s.text.strip() for s in segs if s.no_speech_prob < 0.85 and s.avg_logprob > -2.0]
        texto = " ".join(partes).strip()
        n = norm(texto)
        if len(n) < 3 or any(a in n for a in ALUCINACIONES):
            return ""
        return texto

    def transcribir(self, audio):
        segs, _ = self.model.transcribe(
            audio, language="es", beam_size=WHISPER_BEAM, vad_filter=True,
            condition_on_previous_text=False, temperature=0.0,
            initial_prompt=("Segundo cerebro. Anota que la clave del wifi de mi tía es casa123. "
                            "Recuérdame llamar al dentista el viernes. ¿Qué te dije del wifi? "
                            "¿Qué tengo que hacer mañana? Olvida eso. Ya terminé el informe."))
        return self._limpiar(segs)

    def transcribir_wake(self, audio):
        """Transcripción rápida (modelo liviano, sin beam) para detectar la palabra de activación."""
        m = self.model_wake or self.model
        segs, _ = m.transcribe(audio, language="es", beam_size=1, vad_filter=True,
                               condition_on_previous_text=False, temperature=0.0)
        return self._limpiar(segs)


# ================================== VOZ ====================================

HF = "https://huggingface.co/rhasspy/piper-voices/resolve/main"


def descargar_voz(nombre):
    VOCES_DIR.mkdir(parents=True, exist_ok=True)
    onnx = VOCES_DIR / f"{nombre}.onnx"
    cfg = VOCES_DIR / f"{nombre}.onnx.json"
    if onnx.exists() and cfg.exists():
        return onnx
    lang, resto = nombre.split("-", 1)
    voz, calidad = resto.rsplit("-", 1)
    base = f"{HF}/{lang.split('_')[0]}/{lang}/{voz}/{calidad}/{nombre}"
    try:
        for url, dest in ((base + ".onnx.json", cfg), (base + ".onnx", onnx)):
            tmp = dest.with_suffix(dest.suffix + ".part")
            urllib.request.urlretrieve(url + "?download=true", tmp)
            tmp.rename(dest)
        return onnx
    except Exception:
        for p in (onnx, cfg):
            if p.exists():
                p.unlink()
        return None


def info_voz(nombre):
    """(cantidad de hablantes, {nombre: número}) leyendo el .json de la voz si ya está descargada;
    si no lo está, (None, {})."""
    try:
        d = json.loads((VOCES_DIR / f"{nombre}.onnx.json").read_text(encoding="utf-8"))
        return int(d.get("num_speakers") or 1), dict(d.get("speaker_id_map") or {})
    except Exception:
        return None, {}


def voces_instaladas():
    try:
        return sorted(p.name[:-len(".onnx")] for p in VOCES_DIR.glob("*.onnx"))
    except OSError:
        return []


def rastro(paso):
    """Anota cada paso en fallos.log; si la app se cierra de golpe, el último indica dónde fue."""
    try:
        with open(CARPETA / "fallos.log", "a", encoding="utf-8") as a:
            a.write(f"{time.strftime('%H:%M:%S')} {paso}\n")
    except Exception:
        pass


class Voz:
    def __init__(self):
        self._piper_voice()                      # si falta piper, falla aquí con un error claro
        self.np = np
        self.voice = None
        self.nombre = None
        self.speaker = None
        self.velocidad = None                    # None = usa VELOCIDAD_VOZ
        self.sr = 22050
        self.primera = None
        self._parar = False
        candidatos = ([VOZ_ELEGIDA] if VOZ_ELEGIDA else []) + [n for n in VOCES_PIPER if n != VOZ_ELEGIDA]
        for nombre in candidatos:
            try:
                self.usar(nombre, VOZ_SPEAKER if nombre == VOZ_ELEGIDA else None)
                break
            except Exception:
                log_error()
        if self.voice is None:
            raise RuntimeError("No pude cargar ninguna voz de Piper (revisa tu internet la primera vez).")

    @staticmethod
    def _piper_voice():
        try:
            from piper_tts import PiperVoice
        except ImportError:
            from piper import PiperVoice
        return PiperVoice

    def usar(self, nombre, speaker=None):
        """Cambia a otra voz (la descarga si falta). Si algo falla, se queda con la que tenía."""
        ruta = descargar_voz(nombre)
        if not ruta:
            raise RuntimeError(f"No pude descargar la voz {nombre} (revisa tu internet).")
        voice = self._piper_voice().load(str(ruta))
        n = getattr(voice.config, "num_speakers", 1) or 1
        self.voice, self.nombre, self.sr = voice, nombre, voice.config.sample_rate
        self.speaker = None if (speaker is None or n <= 1) else min(int(speaker), n - 1)

    @classmethod
    def temporal(cls, nombre, speaker=None, velocidad=None):
        """Una voz suelta para probarla sin cambiar la que está en uso."""
        v = cls.__new__(cls)
        v.np, v.voice, v.nombre, v.speaker = np, None, None, None
        v.velocidad, v.sr, v.primera, v._parar = velocidad, 22050, None, False
        v.usar(nombre, speaker)
        return v

    def _sintetizar(self, texto):
        vel = self.velocidad if self.velocidad is not None else VELOCIDAD_VOZ
        ls = (1.0 / vel) if vel and abs(vel - 1.0) > 0.01 else None
        if ls and not getattr(self, "_sin_velocidad", False):
            try:
                return self._sintetizar_con(texto, ls)
            except Exception as e:           # esta versión de Piper no acepta velocidad: seguimos normal
                log_error(e)
                self._sin_velocidad = True
        return self._sintetizar_con(texto, None)

    def _sintetizar_con(self, texto, length_scale):
        partes = []
        sp = self.speaker
        if hasattr(self.voice, "synthesize_stream_raw"):      # piper-tts 1.2
            kw = {}
            if length_scale:
                kw["length_scale"] = length_scale
            if sp is not None:
                kw["speaker_id"] = sp
            for b in self.voice.synthesize_stream_raw(texto, **kw):
                partes.append(np.frombuffer(b, dtype=np.int16))
        else:                                                  # piper-tts 1.3+
            kw = {}
            if length_scale or sp is not None:
                try:
                    from piper_tts import SynthesisConfig
                except ImportError:
                    from piper import SynthesisConfig
                kw["syn_config"] = SynthesisConfig(speaker_id=sp, length_scale=length_scale)
            for ch in self.voice.synthesize(texto, **kw):
                partes.append(np.frombuffer(ch.audio_int16_bytes, dtype=np.int16))
                self.sr = getattr(ch, "sample_rate", self.sr)
        return np.concatenate(partes) if partes else np.zeros(1, dtype=np.int16)

    def decir(self, texto):
        """Mientras suena una frase, ya se está sintetizando la siguiente."""
        import sounddevice as sd
        rastro(f"respuesta del modelo lista ({len(texto)} letras); empieza la voz")
        if VER_TEXTO:
            print("Cerebro:", texto)
        t0 = time.time()
        self._parar = False
        frases = [f.strip() for f in re.split(r"(?<=[.!?:])\s+", texto) if f.strip()]
        cola = queue.Queue(maxsize=2)

        def poner(x):
            while not self._parar:
                try:
                    cola.put(x, timeout=0.1)
                    return
                except queue.Full:
                    continue

        def productor():
            try:
                for f in frases:
                    if self._parar:
                        break
                    rastro("sintetizando frase")
                    audio = self._sintetizar(f)
                    rastro("frase sintetizada")
                    poner(audio)
            except Exception as e:
                log_error(e)
            finally:
                poner(None)

        threading.Thread(target=productor, daemon=True).start()
        self.primera = None                  # segundos hasta que empieza a sonar
        while not self._parar:
            try:
                audio = cola.get(timeout=0.1)
            except queue.Empty:
                continue
            if audio is None:
                break
            if self.primera is None:
                self.primera = time.time() - t0
            rastro(f"reproduciendo a {self.sr} Hz")
            sd.play(audio, self.sr)
            sd.wait()
            rastro("reproduccion terminada")
        time.sleep(0.25)   # evita que el micrófono capte el final de mi voz

    def detener(self):
        """Corta lo que esté diciendo (se puede llamar desde otro hilo)."""
        self._parar = True
        try:
            import sounddevice as sd
            sd.stop()
        except Exception:
            pass

    def pitido(self):
        import sounddevice as sd
        t = np.linspace(0, 0.07, int(self.sr * 0.07), False)
        tono = (np.sin(2 * np.pi * 880 * t) * 0.15 * 32767).astype(np.int16)
        sd.play(tono, self.sr)
        sd.wait()


# ================================ OLLAMA ===================================

def buscar_ollama():
    """La ruta de ollama. Recién instalado todavía no está en el PATH, por eso se mira también su carpeta."""
    ruta = shutil.which("ollama")
    if ruta:
        return ruta
    exe = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
    return str(exe) if os.name == "nt" and exe.exists() else None


def instalar_ollama(avisar):
    """Solo Windows: baja el instalador oficial y lo ejecuta mostrando nada más que la barra de progreso."""
    avisar("Instalando Ollama (solo la primera vez). Puede tardar varios minutos.")
    destino = Path(os.environ.get("TEMP", str(CARPETA))) / "OllamaSetup.exe"
    urllib.request.urlretrieve("https://ollama.com/download/OllamaSetup.exe", destino)
    subprocess.run([str(destino), "/SILENT", "/NORESTART"], check=True)


def _descargar_modelo(nombre, avisar=print):
    avisar(f"Descargando el modelo {nombre} (solo la primera vez, pesa varios GB o menos)...")
    req = urllib.request.Request(
        OLLAMA_URL + "/api/pull",
        data=json.dumps({"name": nombre, "stream": True}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=3600) as r:
        ultimo = -1
        for linea in r:
            try:
                d = json.loads(linea)
            except ValueError:
                continue
            if d.get("total") and d.get("completed"):
                pct = int(d["completed"] * 100 / d["total"])
                if pct != ultimo and pct % 25 == 0:
                    avisar(f"{nombre}: {pct}%")
                    ultimo = pct


def preparar_ollama(avisar=print):
    def vivo():
        try:
            http_json(OLLAMA_URL + "/api/tags", timeout=3)
            return True
        except Exception:
            return False

    if not vivo() and os.name == "nt" and not buscar_ollama():
        instalar_ollama(avisar)
        time.sleep(5)                        # al terminar de instalarse arranca solo

    if not vivo():
        try:
            kw = {}
            if os.name == "nt":
                kw["creationflags"] = 0x08000000  # sin ventana
            subprocess.Popen([buscar_ollama() or "ollama", "serve"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, **kw)
        except FileNotFoundError:
            raise RuntimeError("Falta Ollama. Instálalo desde https://ollama.com y vuelve a abrir esto.")
        for _ in range(40):
            if vivo():
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("No pude iniciar Ollama.")

    nombres = [m["name"] for m in http_json(OLLAMA_URL + "/api/tags").get("models", [])]
    for modelo in (LLM_MODEL, EMBED_MODEL):
        if modelo not in nombres and f"{modelo}:latest" not in nombres:
            _descargar_modelo(modelo, avisar)
    # calentar para que la primera respuesta sea rápida
    llamar_chat([{"role": "user", "content": "hola"}])
    embed(["hola"])


def llamar_chat(mensajes, esquema=None, max_tokens=700):
    """Si se da un esquema, Ollama obliga al modelo a responder JSON con esa forma."""
    body = {
        "model": LLM_MODEL,
        "stream": False,
        "keep_alive": "60m",
        "options": {"temperature": 0, "num_ctx": NUM_CTX, "num_predict": max_tokens},
        "messages": mensajes,
    }
    if esquema:
        body["format"] = esquema
    t0 = time.time()
    try:
        r = http_json(OLLAMA_URL + "/api/chat", body, timeout=300)
    except urllib.error.HTTPError:
        if not esquema:
            raise
        body["format"] = "json"       # Ollama antiguo: sin esquema, solo JSON libre
        r = http_json(OLLAMA_URL + "/api/chat", body, timeout=300)
    ULTIMAS_STATS.clear()
    ULTIMAS_STATS.update({k: r.get(k) for k in ("total_duration", "load_duration", "prompt_eval_count",
                                                "prompt_eval_duration", "eval_count", "eval_duration")})
    ULTIMAS_STATS["pared"] = time.time() - t0      # lo que esperaste de verdad (el resto lo mide Ollama por dentro)
    return r["message"]


ULTIMAS_STATS = {}


def stats_texto():
    s = ULTIMAS_STATS
    seg = lambda k: (s.get(k) or 0) / 1e9
    ev, evs, pe = s.get("eval_count") or 0, seg("eval_duration"), s.get("prompt_eval_count") or 0
    tps = f"{ev / evs:.0f} tok/s" if evs else "?"
    t = (f"  (LLM {seg('total_duration'):.1f}s = leer {seg('prompt_eval_duration'):.1f}s [{pe} tokens nuevos] "
         f"+ escribir {evs:.1f}s [{ev} tokens, {tps}] + carga {seg('load_duration'):.1f}s)")
    avisos = []
    if seg("load_duration") > 1.0:
        avisos.append(f"volvió a cargar el modelo ({seg('load_duration'):.1f}s): normal en la primera pregunta; "
                      f"si pasa en todas, falta memoria de video para tener todo cargado a la vez")
    if pe > 2500:
        avisos.append(f"leyó {pe} tokens nuevos: normal en la primera pregunta; si pasa siempre, "
                      f"Ollama no está reutilizando el prompt ya leído")
    fuera = (s.get("pared") or 0) - seg("total_duration")
    if seg("total_duration") and fuera > 0.7:
        avisos.append(f"{fuera:.1f}s se fueron fuera del modelo (conexión con Ollama), no en pensar")
    return t + "".join(f"\n  AVISO: {a}" for a in avisos)


def info_gpu():
    """Avisa si el modelo está corriendo en CPU: es la causa más común de lentitud."""
    try:
        for m in http_json(OLLAMA_URL + "/api/ps", timeout=5).get("models", []):
            if m.get("name", "").split(":")[0] == LLM_MODEL.split(":")[0]:
                tam, vram = m.get("size") or 0, m.get("size_vram") or 0
                if not tam:
                    return
                pct = int(100 * vram / tam)
                if pct >= 95:
                    print(f"Modelo en GPU: {pct}% (bien)")
                else:
                    print(f"AVISO: el modelo solo está {pct}% en GPU: será lento. Prueba un modelo más chico, "
                          f"cierra programas que usen la GPU, o revisa 'ollama ps'.")
    except Exception:
        pass


# ============================ FORMATO DE RESPUESTA =========================

TIPOS = ("guardar", "actualizar", "olvidar", "buscar", "deshacer", "preferencia", "quitar_preferencia")
TIPOS_REPASO = ("actualizar", "olvidar")


def esquema(tipos, analisis=True):
    """Forma exacta que debe tener la respuesta del modelo (Ollama la fuerza al generar)."""
    e = {
        "type": "object",
        "properties": {
            "analisis": {"type": "string"},
            "acciones": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "tipo": {"type": "string", "enum": list(tipos)},
                    "id": {"type": "integer"},
                    "contenido": {"type": "string"},
                    "consulta": {"type": "string"},
                    "desde": {"type": "string"},
                    "hasta": {"type": "string"},
                    "motivo": {"type": "string"},
                },
                "required": ["tipo"],
            }},
            "respuesta": {"type": "string"},
            "pregunta": {"type": "string"},
        },
        "required": ["analisis", "acciones", "respuesta", "pregunta"],
    }
    if not analisis:
        e["properties"].pop("analisis")
        e["required"].remove("analisis")
    return e


# ================================= PROMPTS =================================

SISTEMA = """Eres el segundo cerebro de una persona. Ella te cuenta cosas (por voz o por texto; el reconocimiento de voz a veces se equivoca) y después te las pregunta. Tú decides qué recordar, qué actualizar y qué olvidar.

Respondes SIEMPRE un JSON con esta forma:
{"analisis": "...", "acciones": [...], "respuesta": "...", "pregunta": "..."}

- analisis: una frase corta. Qué quiso decir la persona y, si hay fechas, a qué fecha exacta corresponden según el CALENDARIO.
- acciones: lista (puede ir vacía). Cada acción tiene "tipo":
    {"tipo":"guardar","contenido":"..."}             recuerdo nuevo
    {"tipo":"actualizar","id":N,"contenido":"..."}   reemplaza el texto de un recuerdo existente
    {"tipo":"olvidar","id":N,"motivo":"..."}         descarta un recuerdo
    {"tipo":"buscar","consulta":"..."}               busca en la memoria ("desde" y "hasta", AAAA-MM-DD, filtran por cuándo se dijo)
    {"tipo":"deshacer"}                              deshace tus últimos cambios
    {"tipo":"preferencia","contenido":"..."}         guarda una instrucción permanente sobre cómo comportarte
    {"tipo":"quitar_preferencia","id":N}             quita una de esas preferencias (usa su n.º)
- respuesta: lo que se le dice en voz alta a la persona. Natural, sin listas ni markdown, sin decir ids; su largo lo define el ESTILO del final. Si usas buscar, deja la respuesta vacía: recibirás los resultados y entonces respondes.
- pregunta: déjala vacía ("") salvo que necesites aclarar algo para hacer bien lo que te pidió (mira "Cuándo preguntar"). Puedes hacer las acciones que sí están claras, confirmarlas en "respuesta" y preguntar solo por lo dudoso.

Reglas
- Tú decides qué vale la pena recordar: datos, claves, nombres, relaciones, decisiones, preferencias, ideas, cosas por hacer, cosas hechas, lo que está haciendo, fechas, cantidades. No guardes saludos, charla trivial ni preguntas.
- Cada recuerdo es una frase completa que se entienda sola. Conserva nombres, lugares y cifras exactas. Un hecho por recuerdo.
- FECHAS: nunca escribas "hoy", "mañana", "ayer", "el viernes" ni "la próxima semana" dentro de un recuerdo. Búscalas en el CALENDARIO y escribe la fecha completa ("sábado 12 de septiembre de 2026"). Para una semana entera escribe el rango ("la semana del lunes 14 al domingo 20 de septiembre de 2026"). Lo que pasa ahora ("estoy trabajando en...") se guarda tal cual: el sistema ya anota cuándo se dijo.
- Cosas por hacer: empieza con "Pendiente:". Cuando dice que ya las hizo, actualiza ese recuerdo: "Hecho el [fecha]: ...".
- Antes de guardar, mira los RECUERDOS que recibes. Si lo nuevo corrige, cambia o completa uno que ya existe, usa actualizar con su id. Si dice que algo ya no aplica, olvídalo. No repitas lo que ya está guardado. Usa solo ids de la lista.
- Fíjate en lo ÚLTIMO que dijo la persona. Si afirma algo ("mañana tengo que aspirar mi pieza") es un dato nuevo y lo guardas; solo es una pregunta si pide información ("qué tengo mañana"). No copies tu análisis ni tu respuesta de turnos anteriores.
- Preguntas: responde con los recuerdos relacionados. Si la lista dice que son todos los que tienes, no uses buscar: lo que no está ahí no existe. Si la lista es parcial y preguntan por un día o una semana sin que veas recuerdos de esa fecha, SIEMPRE usa buscar antes de decir que no hay nada: busca con la fecha completa y también por tema. Para "qué dije ayer" usa buscar con desde y hasta. Si de verdad no lo sabes, dilo. Nunca inventes.
- Si lo que dijo no se entiende o parece un error del reconocimiento de voz, no guardes nada y en "pregunta" pídele que lo repita.
- Si la persona solo pregunta, no guardes ni cambies nada: respóndele con lo que sabes. Nunca le digas que mire sus recuerdos (los miras tú) ni le devuelvas su propia pregunta.
- Las instrucciones PERMANENTES sobre cómo comportarte (más corto o más largo, de usted, otro tono, otro nombre, "no me preguntes tanto"...) no son recuerdos: guárdalas con preferencia, redactadas como orden para ti ("Responde siempre en una sola frase."). Si contradicen una preferencia existente, quítala con quitar_preferencia y guarda la nueva. Si pide volver a hablar normal, quita las que correspondan.

Cuándo preguntar
- Pregunta cuando la respuesta cambiaría lo que haces y no puedes deducirla: una orden que podría referirse a varios recuerdos ("elimina lo de llamar" y hay dos), una fecha que puede ser dos distintas, un evento sin día ("tengo reunión con Carla"), o una frase confusa.
- No preguntes lo que puedes deducir con el CALENDARIO, con los recuerdos o con sentido común, ni detalles que no importan (un pendiente como "comprar pan" no necesita fecha ni hora).
- Una sola pregunta, corta, y cuando se pueda con opciones (máximo 3), dichas de corrido: "¿Quieres quitar llamar al dentista o llamar al banco?". Habla de lo que dijo, nunca de ids.
- Si dudas entre actuar y preguntar en algo que borra o cambia datos, pregunta. Mientras esperas la respuesta no ejecutes la acción dudosa ni guardes una suposición.
- La respuesta de la persona puede ser corta ("el del banco", "la primera", "sí", "el martes"): entiéndela usando tu pregunta en la CONVERSACIÓN ANTERIOR y ahora sí actúa.
- Para olvidar o listar un grupo de cosas ("todos mis pendientes"): si ves todos los recuerdos, actúa con sus ids; si la lista es parcial, usa buscar primero para verlas todas. Si te pide borrar TODA la memoria, confírmalo antes con una pregunta corta; si es un grupo concreto, hazlo.
- Si dice que ya no tiene que hacer algo, o que no hará algo, eso es OLVIDAR ese recuerdo (si ya no está en la lista, ya estaba olvidado). Usa deshacer SOLO si dice que te equivocaste o quiere recuperar lo que quitaste ("no, eso no", "no lo borres", "vuelve a ponerlo").
- Los datos salen solo de los RECUERDOS. Si algo se mencionó antes en la conversación pero ya no está en los recuerdos, fue olvidado: ya no existe.

EJEMPLOS (en todos, hoy es viernes 11 de septiembre de 2026)

Persona: "mañana tengo que aspirar mi pieza"
{"analisis":"Pendiente para mañana, sábado 12 de septiembre de 2026.","acciones":[{"tipo":"guardar","contenido":"Pendiente: aspirar la pieza el sábado 12 de septiembre de 2026."}],"respuesta":"Anotado: aspirar tu pieza mañana.","pregunta":""}

Persona: "la próxima semana tengo que hacer dos miniaturas"
{"analisis":"Pendiente para la próxima semana, del lunes 14 al domingo 20 de septiembre de 2026.","acciones":[{"tipo":"guardar","contenido":"Pendiente: hacer dos miniaturas durante la semana del lunes 14 al domingo 20 de septiembre de 2026."}],"respuesta":"Anotado: dos miniaturas para la próxima semana.","pregunta":""}

RECUERDOS RELACIONADOS: #7 Pendiente: aspirar la pieza el sábado 12 de septiembre de 2026.
Persona: "qué tengo que hacer mañana"
{"analisis":"Pregunta por mañana, sábado 12 de septiembre. El recuerdo #7 es de esa fecha.","acciones":[],"respuesta":"Mañana tienes que aspirar tu pieza.","pregunta":""}

RECUERDOS RELACIONADOS: (ninguno)
Persona: "qué tengo que hacer el martes"
{"analisis":"Pregunta por el martes 15 de septiembre de 2026 y no veo recuerdos de esa fecha: busco.","acciones":[{"tipo":"buscar","consulta":"Pendiente martes 15 de septiembre de 2026"}],"respuesta":"","pregunta":""}

RECUERDOS RELACIONADOS: #7 Pendiente: aspirar la pieza el sábado 12 de septiembre de 2026.
Persona: "no, mañana no tengo que aspirar la pieza"
{"analisis":"Ya no hay que aspirar mañana: descarto #7.","acciones":[{"tipo":"olvidar","id":7,"motivo":"la persona dijo que ya no aplica"}],"respuesta":"Listo, lo quité.","pregunta":""}

RECUERDOS RELACIONADOS: #8 Pendiente: hacer dos miniaturas durante la semana del lunes 14 al domingo 20 de septiembre de 2026.
Persona: "ya terminé las miniaturas"
{"analisis":"Terminó el pendiente #8, hoy viernes 11 de septiembre de 2026.","acciones":[{"tipo":"actualizar","id":8,"contenido":"Hecho el viernes 11 de septiembre de 2026: hacer dos miniaturas."}],"respuesta":"Genial, las marqué como hechas.","pregunta":""}

Persona: "la clave del wifi de mi tía Marta es casa123"
{"analisis":"Dato para recordar.","acciones":[{"tipo":"guardar","contenido":"La clave del wifi de la tía Marta es casa123."}],"respuesta":"Anotado: la clave del wifi de tu tía Marta.","pregunta":""}

Persona: "actualmente estoy trabajando en dos videos"
{"analisis":"Dato sobre lo que está haciendo ahora.","acciones":[{"tipo":"guardar","contenido":"Está trabajando en dos videos."}],"respuesta":"Anotado: estás trabajando en dos videos.","pregunta":""}

RECUERDOS RELACIONADOS: (ninguno)
CONVERSACIÓN ANTERIOR: Persona: elimina todas mis cosas por hacer / Tú: (olvidé 2 recuerdo(s))
Persona: "esas cosas ya no las tengo que hacer"
{"analisis":"Ya fueron olvidadas, no hay nada más que quitar. No es una corrección mía.","acciones":[],"respuesta":"Ya las había quitado, no tienes nada pendiente.","pregunta":""}

RECUERDOS RELACIONADOS: (ninguno)
CONVERSACIÓN ANTERIOR: Persona: elimina todas mis cosas por hacer / Tú: (olvidé 2 recuerdo(s))
Persona: "qué cosas tengo que hacer"
{"analisis":"Los recuerdos no muestran pendientes; antes de decir que no hay nada, busco.","acciones":[{"tipo":"buscar","consulta":"Pendiente"}],"respuesta":"","pregunta":""}

RECUERDOS RELACIONADOS: #5 Pendiente: llamar al dentista el lunes 14 de septiembre de 2026. / #6 Pendiente: llamar al banco el martes 15 de septiembre de 2026.
Persona: "elimina lo de llamar"
{"analisis":"Hay dos pendientes de llamar y no sé cuál quiere quitar: pregunto, sin borrar nada.","acciones":[],"respuesta":"","pregunta":"¿Quieres quitar llamar al dentista o llamar al banco?"}

RECUERDOS RELACIONADOS: #5 (dentista, lunes 14) / #6 Pendiente: llamar al banco el martes 15 de septiembre de 2026.
CONVERSACIÓN ANTERIOR: Persona: elimina lo de llamar / Tú: Te pregunté: ¿Quieres quitar llamar al dentista o llamar al banco?
Persona: "el del banco"
{"analisis":"Responde mi pregunta: quiere quitar #6.","acciones":[{"tipo":"olvidar","id":6,"motivo":"la persona lo pidió"}],"respuesta":"Listo, quité llamar al banco.","pregunta":""}

Persona: "tengo reunión con Carla y mañana tengo que comprar pan"
{"analisis":"El pan es claro (mañana = sábado 12). La reunión no tiene día: pregunto solo eso.","acciones":[{"tipo":"guardar","contenido":"Pendiente: comprar pan el sábado 12 de septiembre de 2026."}],"respuesta":"Anotado: comprar pan mañana.","pregunta":"¿Para qué día es la reunión con Carla?"}

Persona: "sé más breve, por favor"
{"analisis":"Pide que responda más corto de ahora en adelante: es una preferencia, no un recuerdo.","acciones":[{"tipo":"preferencia","contenido":"Responde siempre con una sola frase muy corta."}],"respuesta":"Listo.","pregunta":""}

PREFERENCIAS: n.º 1 Responde siempre con una sola frase muy corta.
Persona: "ya puedes hablar normal otra vez"
{"analisis":"Quiere quitar la preferencia de ser breve (n.º 1).","acciones":[{"tipo":"quitar_preferencia","id":1}],"respuesta":"Listo, vuelvo a hablar normal.","pregunta":""}

Persona: "háblame de usted"
{"analisis":"Preferencia permanente de trato.","acciones":[{"tipo":"preferencia","contenido":"Trata a la persona de usted."}],"respuesta":"Como usted prefiera.","pregunta":""}

Persona: "hilep"
{"analisis":"No se entiende, parece un error de reconocimiento.","acciones":[],"respuesta":"","pregunta":"No te entendí bien, ¿me lo repites?"}"""


SISTEMA_REPASO = """Eres el segundo cerebro de una persona y haces un repaso de tu memoria para mantenerla ordenada. Recibes recuerdos con su #id y la fecha de hoy.

Respondes SIEMPRE un JSON: {"analisis": "...", "acciones": [...], "respuesta": "listo", "pregunta": ""}
Acciones posibles:
    {"tipo":"actualizar","id":N,"contenido":"texto completo nuevo"}
    {"tipo":"olvidar","id":N,"motivo":"..."}

Qué puedes hacer
- Duplicados: si dos recuerdos dicen lo mismo, deja uno (con actualizar, juntando lo que aporte cada uno) y olvida el otro.
- Contradicciones: si uno reemplaza claramente a otro más antiguo, actualiza o descarta el antiguo.
- Vencidos: solo si la fecha es ANTERIOR a hoy (mira el calendario: una fecha de hoy o futura NO está vencida) y nada indica que se hizo, actualízalo agregando "(sin confirmar si se hizo)". No supongas que se hizo.
- Al reescribir un recuerdo conserva su comienzo ("Pendiente:", "Hecho el ...").
- Redacción: si un recuerdo depende de contexto perdido ("eso", "mañana"), reescríbelo con fechas absolutas, solo si estás seguro de lo que significa.

Reglas
- Sé conservador: ante la duda, no toques nada. Devolver "acciones": [] es perfecto.
- Nunca olvides datos personales (claves, nombres, cifras, preferencias, ideas) solo por ser antiguos.
- No inventes información. Usa solo los ids de la lista."""


def sin_analisis(txt):
    txt = txt.replace('{"analisis": "...", "acciones"', '{"acciones"')
    txt = re.sub(r"^- analisis:.*\n", "", txt, flags=re.M)
    out = []
    for l in txt.split("\n"):
        if l.startswith('{"analisis"'):
            try:
                d = json.loads(l)
                d.pop("analisis", None)
                l = json.dumps(d, ensure_ascii=False, separators=(",", ":"))
            except ValueError:
                pass
        out.append(l)
    return "\n".join(out)


def texto_estilo(mem):
    p = personalidad_actual()
    trato = "de usted" if norm(str(p.get("tratamiento") or "")) == "usted" else "de tú"
    lineas = [f"- Te llamas {p.get('nombre') or 'Cerebro'}. Trata a la persona {trato}. "
              f"Tono: {p.get('tono') or 'amable y natural'}.",
              f"- Largo de tus respuestas: {BREVEDAD.get(p.get('brevedad'), BREVEDAD['normal'])}",
              f"- Preguntas de aclaración: {PREGUNTAS.get(p.get('preguntas'), PREGUNTAS['normal'])}"]
    if str(p.get("extra") or "").strip():
        lineas.append("- " + str(p["extra"]).strip().replace("\n", "\n  "))
    prefs = "\n".join(f"  n.º {r['id']}: {r['contenido']}" for r in mem.preferencias()) or "  (ninguna)"
    return ("ESTILO (manda sobre el estilo de los ejemplos):\n" + "\n".join(lineas) +
            "\n\nPREFERENCIAS QUE LA PERSONA TE DIO SOBRE CÓMO COMPORTARTE (cúmplelas; si chocan con el ESTILO, "
            "mandan ellas):\n" + prefs)


def construir_sistema(mem, ahora):
    """Todo lo que no cambia entre turnos va aquí (y en este orden), para que Ollama reutilice el prompt ya
    leído: reglas y ejemplos, estilo, y la fecha/calendario (que solo cambia cada día)."""
    base = SISTEMA if ANALISIS else sin_analisis(SISTEMA)
    return (f"{base}\n\n{texto_estilo(mem)}\n\nHOY Y CALENDARIO (para resolver fechas):\n"
            f"Hoy es {fecha_larga(ahora.date())}.\n{calendario(ahora)}")


# ============================== BUCLE DEL MODELO ===========================

_REL = re.compile(r"\b(hoy|manana|ayer|anteayer|pasado manana|esta semana|proxima semana|semana proxima|"
                  r"semana pasada|este mes|proximo mes|este fin de semana)\b")


def tiene_fecha_relativa(c):
    t = " " + norm(c) + " "
    t = re.sub(r"\b(?:de la|por la|en la|a la|toda la|la|esta) manana\b", " ", t)   # "8 de la mañana"
    return bool(_REL.search(t))


def leer_json(txt):
    try:
        return json.loads(txt)
    except ValueError:
        m = re.search(r"\{.*\}", txt or "", re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except ValueError:
                pass
    return {}


def ciclo(mem, mensajes, tipos, acciones, max_pasos=4, max_tokens=700, analisis=True):
    """El modelo responde JSON; se ejecutan sus acciones. Si busca algo o se equivoca, se lo devolvemos."""
    esq = esquema(tipos, analisis)
    for paso in range(max_pasos):
        ultimo = paso == max_pasos - 1
        r = llamar_chat(mensajes, esq, max_tokens)
        txt = r.get("content") or ""
        d = leer_json(txt)
        if VER_TEXTO:
            print("  (modelo:", txt.replace("\n", " ")[:400], ")")
        if MOSTRAR_TIEMPOS:
            print(stats_texto())
        mensajes.append({"role": "assistant", "content": txt})
        accs = [x for x in (d.get("acciones") or []) if isinstance(x, dict) and x.get("tipo") in tipos]

        busquedas = [x for x in accs if x["tipo"] == "buscar"]
        if busquedas and not ultimo:                 # primero busca; las demás acciones esperan a ver los resultados
            if MOSTRAR_TIEMPOS:
                print("  (otra llamada al modelo: primero tuvo que buscar en la memoria)")
            res = [f"Búsqueda «{b.get('consulta', '')}»:\n" + mem.ejecutar("buscar", b, acciones)
                   for b in busquedas]
            mensajes.append({"role": "user", "content":
                             "RESULTADOS DE LAS BÚSQUEDAS:\n" + "\n\n".join(res) +
                             "\n\nAhora haz lo que corresponda y responde a la persona. No repitas la búsqueda."})
            continue

        errores = []
        for x in accs:
            if x["tipo"] == "buscar":
                continue
            c = str(x.get("contenido") or "")
            if x["tipo"] in ("guardar", "actualizar") and not ultimo and tiene_fecha_relativa(c):
                errores.append(f"«{c}» usa una fecha relativa (hoy, mañana, la próxima semana...). Reescríbelo "
                               f"con la fecha completa del CALENDARIO, por ejemplo «sábado 19 de diciembre de "
                               f"2026» o «la semana del lunes 21 al domingo 27 de diciembre de 2026».")
                continue
            res = mem.ejecutar(x["tipo"], x, acciones)
            if res.startswith("Error"):
                errores.append(f"{x['tipo']}: {res}")
        if errores and not ultimo:
            if MOSTRAR_TIEMPOS:
                print("  (otra llamada al modelo: tuvo que corregir " + "; ".join(e[:70] for e in errores) + ")")
            mensajes.append({"role": "user", "content":
                             "ERRORES (lo demás ya se hizo; corrige solo esto y vuelve a responder):\n" +
                             "\n".join(errores)})
            continue
        return (d.get("respuesta") or "").strip(), (d.get("pregunta") or "").strip()
    return "", ""


def resumen_acciones(acciones):
    tipos = [a[0] for a in acciones]
    partes = []
    if "guardar" in tipos:
        partes.append("Anotado.")
    if "actualizar" in tipos:
        partes.append("Actualizado.")
    if "olvidar" in tipos:
        partes.append("Olvidado.")
    if "deshacer" in tipos:
        partes.append("Deshecho.")
    if "preferencia" in tipos:
        partes.append("Preferencia guardada.")
    if "quitar_preferencia" in tipos:
        partes.append("Preferencia quitada.")
    return " ".join(partes)


def contexto(mem, texto, ahora):
    """Lo que el modelo ve en cada turno. Si la memoria cabe, se la muestra entera (más rápido y más exacto,
    y el texto se repite igual entre turnos, así que Ollama no lo vuelve a leer). Si no cabe, solo lo más
    parecido a lo que dices, lo reciente y lo último tocado."""
    total = mem.db.execute("SELECT COUNT(*) FROM recuerdos WHERE vigente=1").fetchone()[0]
    if total <= TODO_SI_CABE:
        filas = mem.db.execute("SELECT * FROM recuerdos WHERE vigente=1 ORDER BY id").fetchall()
        titulo = "RECUERDOS (son todos los que tienes: si algo no está aquí, no lo sabes)"
    else:
        previo = mem.historial[-1][0] if mem.historial else ""
        filas, vistos = [], set()

        def add(r):
            if r and r["vigente"] and r["id"] not in vistos and len(filas) < MAX_CONTEXTO:
                vistos.add(r["id"])
                filas.append(r)

        for r in mem.buscar(texto, K_CONTEXTO):
            add(r)
        if previo:                               # "elimínalo", "y el otro?" dependen de lo anterior
            for r in mem.buscar(previo, 3):
                add(r)
        for rid in list(mem.tocados):
            add(mem.obtener(rid))
        for r in mem.recientes(N_RECIENTES):
            add(r)
        titulo = "RECUERDOS RELACIONADOS (los más parecidos a lo que dice; pueden no ser relevantes)"
    recuerdos = "\n".join(linea_recuerdo(r) for r in filas) or "(ninguno todavía)"
    hist = "\n".join(f"Persona: {u}\nTú: {a}" for u, a in list(mem.historial)[-3:]) or "(ninguna)"
    return (f"{titulo}:\n{recuerdos}\n\n"
            f"CONVERSACIÓN ANTERIOR (solo para entender referencias como \"eso\" o \"elimínalo\". "
            f"No es una fuente de datos: lo único cierto son los RECUERDOS de arriba):\n{hist}\n\n"
            f"LO ÚLTIMO QUE DIJO LA PERSONA (son las {ahora:%H:%M}; responde SOLO a esto, y decide si es un "
            f"dato nuevo, una pregunta o una corrección):\n\"{texto}\"")


def resumen_historial(respuesta, pregunta, acciones):
    """Lo que queda en la 'conversación anterior'. No se guarda el contenido de las respuestas: la única
    fuente de verdad son los recuerdos, y lo que se dijo antes puede haberse olvidado después.
    Las preguntas sí se guardan completas (con sus opciones): la próxima frase suele ser su respuesta."""
    hechos = ""
    if acciones:
        n = {}
        for t, _, _ in acciones:
            n[t] = n.get(t, 0) + 1
        partes = []
        if n.get("guardar"):
            partes.append(f"guardé {n['guardar']} recuerdo(s)")
        if n.get("actualizar"):
            partes.append(f"actualicé {n['actualizar']}")
        if n.get("olvidar"):
            partes.append(f"olvidé {n['olvidar']} recuerdo(s)")
        if n.get("deshacer"):
            partes.append("deshice mis últimos cambios")
        if n.get("sin_deshacer"):
            partes.append("no había nada que deshacer")
        if n.get("preferencia"):
            partes.append("guardé una preferencia sobre cómo hablarte")
        if n.get("quitar_preferencia"):
            partes.append("quité una preferencia")
        hechos = "(" + ", ".join(partes) + ")"
    if pregunta:
        return (hechos + " " if hechos else "") + f"Te pregunté: {pregunta}"
    if hechos:
        return hechos
    if respuesta.rstrip().endswith("?"):
        return f"Te pregunté: {respuesta}"
    return "(respondí su pregunta)"


def procesar(texto, mem):
    ahora = dt.datetime.now()
    mem.registrar(texto)                          # primero se guarda, siempre
    acciones = []
    try:
        mem.permitidos = None
        msgs = [{"role": "system", "content": construir_sistema(mem, ahora)},
                {"role": "user", "content": contexto(mem, texto, ahora)}]
        respuesta, pregunta = ciclo(mem, msgs, TIPOS, acciones, analisis=ANALISIS)
    except Exception as e:
        log_error(e)
        if not acciones:
            mem.guardar(f"(Sin procesar, dicho el {fecha_larga(ahora.date())}) {texto}")
        return "No pude pensarlo bien, pero guardé lo que dijiste."
    respuesta = limpiar_para_voz(respuesta)
    pregunta = limpiar_para_voz(pregunta)
    tipos = [a[0] for a in acciones]
    if "deshacer" in tipos or "sin_deshacer" in tipos:
        # el modelo escribió su respuesta antes de ver qué se deshizo: aquí decimos lo que pasó de verdad
        respuesta = ("Listo, dejé todo como estaba antes de mi último cambio."
                     if "deshacer" in tipos else "No hay nada que deshacer.")
    elif not respuesta and not pregunta:
        respuesta = resumen_acciones(acciones)
    if not respuesta and not pregunta:
        pregunta = "No te entendí bien, ¿me lo repites?"
    tope = personalidad_actual().get("max_frases")
    if tope and respuesta:
        respuesta = " ".join(frases_de(respuesta)[:max(1, int(tope))])
    mem.historial.append((texto, resumen_historial(respuesta, pregunta, acciones)))
    return " ".join(x for x in (respuesta, pregunta) if x)


# ================================== REPASO =================================

def repaso(mem, voz=None):
    filas = mem.para_repaso(REPASO_LOTE)
    ahora = dt.datetime.now()
    if not filas:
        print("Nada que repasar.")
        mem.meta_set("ultimo_repaso", ahora.isoformat(timespec="seconds"))
        return
    if voz:
        voz.decir("Un momento, ordeno mi memoria.")
    print(f"Repasando {len(filas)} recuerdos...")
    mem.turno = -int(time.time())                 # los cambios del repaso se pueden revertir juntos
    cambios = 0
    for i in range(0, len(filas), 40):
        lote = filas[i:i + 40]
        mem.permitidos = {r["id"] for r in lote}
        msgs = [{"role": "system", "content": SISTEMA_REPASO},
                {"role": "user", "content": f"{ahora_texto(ahora)}\n\nCALENDARIO:\n{calendario(ahora)}\n\nRECUERDOS A REVISAR:\n"
                                            + "\n".join(linea_recuerdo(r) for r in lote)
                                            + "\n\nRevísalos."}]
        acciones = []
        try:
            ciclo(mem, msgs, TIPOS_REPASO, acciones, max_pasos=2, max_tokens=1800)
        except Exception as e:
            log_error(e)
        cambios += len(acciones)
        mem.marcar_revisados([r["id"] for r in lote])
    mem.permitidos = None
    mem.turno = 0
    mem.meta_set("ultimo_repaso", dt.datetime.now().isoformat(timespec="seconds"))
    print(f"Repaso listo: {cambios} cambio(s). (--deshacer-repaso los revierte)")


# ============================== IMPORTAR LO VIEJO ==========================

def importar_viejo(mem):
    """Trae las tareas y notas de asistente.py (~/.asistente_voz/memoria.db) como recuerdos."""
    viejo = _VIEJO / "memoria.db"
    if not viejo.exists():
        print("No encontré la base de datos de asistente.py.")
        return
    if mem.meta_get("viejo_importado"):
        print("Ya se importó antes.")
        return
    con = sqlite3.connect(viejo)
    con.row_factory = sqlite3.Row
    cols = [r[1] for r in con.execute("PRAGMA table_info(items)")]
    n = 0
    for r in con.execute("SELECT * FROM items WHERE estado != 'cancelado' ORDER BY id"):
        d = dict(r)
        t = d["texto"]
        cuando = ""
        if d.get("fecha"):
            f = fecha_larga(dt.date.fromisoformat(d["fecha"]))
            ff = d.get("fecha_fin") if "fecha_fin" in cols else None
            cuando = f" hasta el {fecha_larga(dt.date.fromisoformat(ff))}" if ff and ff != d["fecha"] else ""
            cuando = f" el {f}" + cuando
        hora = f" a las {d['hora']}" if d.get("hora") else ""
        if d["estado"] == "pendiente":
            contenido = f"Pendiente: {t}{cuando}{hora}."
        elif d["estado"] == "hecho":
            contenido = f"Hecho{cuando}: {t}."
        elif d["estado"] == "haciendo":
            contenido = f"Estaba haciendo: {t}{cuando}."
        else:
            contenido = f"{t}" + (f" (anotado{cuando})" if cuando else "")
        ahora = d.get("creado") or mem._ahora()
        mem.db.execute(
            "INSERT INTO recuerdos(creado, actualizado, contenido, vigente) VALUES(?,?,?,1)",
            (ahora, d.get("actualizado") or ahora, contenido))
        n += 1
    mem.db.commit()
    mem.meta_set("viejo_importado", "1")
    mem.reindexar()
    print(f"Importé {n} recuerdos.")


# ================================== MAIN ===================================

def mostrar_memoria(mem, todo=False):
    filas = mem.db.execute(
        "SELECT * FROM recuerdos" + ("" if todo else " WHERE vigente=1") + " ORDER BY id").fetchall()
    for r in filas:
        print(linea_recuerdo(r))
    olvidados = mem.db.execute("SELECT COUNT(*) FROM recuerdos WHERE vigente=0").fetchone()[0]
    print(f"\n{len(filas)} recuerdos mostrados. Olvidados: {olvidados}.")


def diagnostico():
    """python segundo_cerebro.py --mic : lista micrófonos y muestra el nivel en vivo."""
    import sounddevice as sd
    print(sd.query_devices())
    print("\nMicrófono por defecto (número):", sd.default.device[0])
    print("Habla normal durante 8 segundos. Debería subir la barra:\n")

    def cb(indata, frames, t, status):
        rms = float(np.sqrt(np.mean(indata ** 2)))
        print(f"{rms:.4f} " + "#" * min(80, int(rms * 600)))

    with sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=FRAME * 4,
                        device=MIC_DISPOSITIVO, callback=cb):
        time.sleep(8)


def bucle_texto(mem):
    print("Modo texto. Cuéntame cosas o pregúntame. Escribe «salir» para cerrar.")
    while True:
        try:
            texto = input("\nTú: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not texto:
            continue
        if norm(texto) in SALIR:
            break
        try:
            t0 = time.time()
            respuesta = procesar(texto, mem)
            print("Cerebro:", respuesta)
            if MOSTRAR_TIEMPOS:
                print(f"(cerebro {time.time() - t0:.1f}s)")
        except Exception as e:
            log_error(e)
            print("Cerebro: Tuve un problema, intenta de nuevo.")


def bucle_voz(mem, voz, oido):
    voz.decir("Listo, te escucho.")
    print("Escuchando. Di «apágate» para cerrar, o Ctrl+C.")
    clave = norm(PALABRA_CLAVE) if PALABRA_CLAVE else None
    while True:
        try:
            audio = oido.escuchar()
            if audio is None:
                if VER_TEXTO:
                    print("(ruido corto, ignorado)")
                continue
            if VER_TEXTO:
                print(f"(grabé {len(audio) / SR:.1f} s, transcribiendo...)")
            voz.pitido()
            t0 = time.time()
            texto = oido.transcribir(audio)
            t_oido = time.time() - t0
            if not texto:
                if VER_TEXTO:
                    print("(no entendí nada / filtrado)")
                continue
            if VER_TEXTO:
                print("Tú:", texto)
            n = norm(texto)
            if clave:
                if not n.startswith(clave):
                    continue
                texto = texto[len(PALABRA_CLAVE):].lstrip(" ,.:;")
                n = norm(texto)
                if not n:
                    voz.decir("Dime.")
                    continue
            if n in SALIR:
                voz.decir("Hasta luego.")
                break
            t1 = time.time()
            respuesta = procesar(texto, mem)
            t_cerebro = time.time() - t1
            voz.decir(respuesta)
            if MOSTRAR_TIEMPOS:
                print(f"(tiempos: esperar fin de frase {SILENCIO_FIN}s + oído {t_oido:.1f}s + cerebro "
                      f"{t_cerebro:.1f}s + empezar a hablar {voz.primera or 0:.1f}s)")
        except KeyboardInterrupt:
            break
        except Exception as e:
            log_error(e)
            try:
                voz.decir("Tuve un problema, intenta de nuevo.")
            except Exception:
                pass


def main():
    a = set(sys.argv[1:])
    if "--mic" in a:
        diagnostico()
        return
    if "--memoria" in a:
        mostrar_memoria(Memoria(), "--todo" in a)
        return

    if a & {"--preferencias", "--sin-preferencias"}:
        mem = Memoria()
        if "--sin-preferencias" in a:
            mem.db.execute("UPDATE preferencias SET vigente=0")
            mem.db.commit()
            print("Preferencias borradas.")
            return
        print(f"Personalidad (edita {PERSONALIDAD_PATH}):")
        print(json.dumps(personalidad_actual(), ensure_ascii=False, indent=2))
        prefs = mem.preferencias()
        print("\nPreferencias dadas por voz:" if prefs else "\nSin preferencias dadas por voz.")
        for r in prefs:
            print(f"  n.º {r['id']}: {r['contenido']}")
        return

    solo_tarea = bool(a & {"--repaso", "--importar-viejo", "--deshacer-repaso"})
    modo_texto = "--texto" in a
    print("Iniciando segundo cerebro (la primera vez tarda por las descargas)...")
    print("MODO CONSOLA: aquí no hay ícono, círculo ni configuración. La interfaz gráfica se abre con:\n"
          "    python cerebro_gui.py")
    voz = oido = None
    try:
        mem = Memoria()
        preparar_ollama()
        mem.reindexar()
        print(f"Modelo de lenguaje: {LLM_MODEL} | embeddings: {EMBED_MODEL}")
        personalidad_actual()
        info_gpu()
        if not modo_texto and not solo_tarea:
            voz = Voz()
            oido = Oido()
    except Exception as e:
        log_error(e)
        print("\nNo pude iniciar:", e)
        sys.exit(1)

    if "--importar-viejo" in a:
        importar_viejo(mem)
        return
    if "--deshacer-repaso" in a:
        desc = mem.deshacer(repaso=True)
        print("Deshice: " + "; ".join(desc) if desc else "No hay ningún repaso que deshacer.")
        return
    if "--repaso" in a:
        repaso(mem)
        return

    if REPASO_AL_INICIAR and mem.repaso_pendiente():
        try:
            repaso(mem, voz)
        except Exception as e:
            log_error(e)

    if modo_texto:
        bucle_texto(mem)
    else:
        bucle_voz(mem, voz, oido)


if __name__ == "__main__":
    main()
