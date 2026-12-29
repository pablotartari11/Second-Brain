# 🧠 Segundo Cerebro

Asistente de voz para Windows que funciona como una segunda memoria:
le cuentas cualquier cosa y después se la puedes preguntar. La IA decide
qué recordar, actualizar u olvidar.

## Características
- Se activa diciendo "oye" o con un atajo de teclado.
- Permite hablar o escribir.
- Muestra un círculo en pantalla solo mientras escucha o responde.
- Tiene un menú para cambiar atajos, voz y personalidad.
- El modelo de IA funciona en tu propio computador.

## Descargar
1. Ve a **Releases** y descarga `SegundoCerebro.zip`.
2. Descomprímelo completo.
3. Abre `SegundoCerebro.exe`.

La primera vez necesita internet para descargar Ollama, el modelo y la voz.

## Uso
| Acción | Cómo |
|---|---|
| Hablar | Di "oye" o presiona `Ctrl + Alt + Espacio` |
| Escribir |  Di "quiero escribir" o presiona `Ctrl + Alt + T` |
| Configuración | Di "abre configuración" |

## Crear el .exe desde el código
1. Instala Python 3.13 o 3.12.
2. Descarga este repositorio.
3. Ejecuta `CREAR_EXE.bat`.

## Tecnologías
Python, PySide6, Ollama, faster-whisper, Piper y SQLite.
