"""Transcriptor local: escucha el audio que suena en el equipo y lo pasa a texto.

Captura el audio del sistema con WASAPI loopback (PyAudioWPatch) y lo transcribe
en local con Whisper (faster-whisper). No envia nada a internet; solo descarga el
modelo la primera vez que se usa.

Uso:
    python transcriptor.py                 -> abre la ventana
    python transcriptor.py --prueba 15     -> escucha 15 s y muestra el texto en consola
"""

from __future__ import annotations

import argparse
import os
import queue
import sys
import tempfile
import threading
import time
from collections import deque

import numpy as np

FRECUENCIA_WHISPER = 16000
MODELOS = ["tiny", "base", "small", "medium", "large-v3-turbo"]
MODELO_MUSICA = "large-v3-turbo"
IDIOMAS = {"Español": "es", "Inglés": "en", "Detectar": None}

# Segmentacion: cuando se corta el audio para mandarlo a transcribir.
SILENCIO_PARA_CORTAR = 0.6   # segundos de silencio que cierran una frase
DURACION_MAXIMA = 15.0       # segundos; si nadie hace pausa, se corta igual
VENTANA_DE_CORTE = 5.0       # ...buscando el punto mas silencioso de estos ultimos segundos
SOLAPE = 2.0                 # segundos que se repiten entre dos fragmentos tras un corte forzado
RELLENO = 0.3                # segundos de silencio que se añaden alrededor de cada fragmento
MARGEN_PREVIO = 0.5          # segundos de audio que se conservan antes del primer sonido
DURACION_MINIMA = 0.4        # fragmentos mas cortos se descartan
UMBRAL_SILENCIO = 0.004      # RMS por debajo de esto se considera silencio


# --------------------------------------------------------------------------
# Captura del audio del sistema
# --------------------------------------------------------------------------

class CapturaSistema:
    """Graba lo que suena por la salida de audio predeterminada."""

    def __init__(self) -> None:
        import pyaudiowpatch as pyaudio

        self._pyaudio = pyaudio
        self._pa = pyaudio.PyAudio()
        self._flujo = None
        self.cola: queue.Queue[np.ndarray] = queue.Queue()
        self.frecuencia = 0
        self.canales = 0
        self.dispositivo = ""

    def _dispositivo_loopback(self) -> dict:
        try:
            return self._pa.get_default_wasapi_loopback()
        except Exception:
            pass
        # Alternativa: buscar el loopback que corresponde a la salida predeterminada.
        wasapi = self._pa.get_host_api_info_by_type(self._pyaudio.paWASAPI)
        salida = self._pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
        for info in self._pa.get_loopback_device_info_generator():
            if salida["name"] in info["name"]:
                return info
        raise RuntimeError("No se encontró un dispositivo de salida de audio para escuchar.")

    def iniciar(self) -> None:
        info = self._dispositivo_loopback()
        self.frecuencia = int(info["defaultSampleRate"])
        self.canales = int(info["maxInputChannels"])
        self.dispositivo = info["name"]

        def al_recibir(datos, _cuadros, _tiempo, _estado):
            muestras = np.frombuffer(datos, dtype=np.int16).astype(np.float32) / 32768.0
            if self.canales > 1:
                muestras = muestras.reshape(-1, self.canales).mean(axis=1)
            self.cola.put(muestras)
            return (None, self._pyaudio.paContinue)

        self._flujo = self._pa.open(
            format=self._pyaudio.paInt16,
            channels=self.canales,
            rate=self.frecuencia,
            input=True,
            input_device_index=info["index"],
            frames_per_buffer=int(self.frecuencia * 0.05),
            stream_callback=al_recibir,
        )

    def detener(self) -> None:
        if self._flujo is not None:
            try:
                self._flujo.stop_stream()
                self._flujo.close()
            finally:
                self._flujo = None

    def cerrar(self) -> None:
        self.detener()
        self._pa.terminate()


class CapturaArchivo:
    """Misma interfaz que CapturaSistema, pero lee un WAV de 16 bits. Sirve para pruebas repetibles."""

    def __init__(self, ruta: str) -> None:
        self.ruta = ruta
        self.cola: queue.Queue[np.ndarray] = queue.Queue()
        self.frecuencia = 0
        self.dispositivo = os.path.basename(ruta)
        self.terminado = threading.Event()

    def iniciar(self) -> None:
        import wave

        with wave.open(self.ruta) as w:
            self.frecuencia = w.getframerate()
            canales = w.getnchannels()
            datos = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        if canales > 1:
            datos = datos.reshape(-1, canales).mean(axis=1)
        paso = int(self.frecuencia * 0.05)
        for i in range(0, datos.size, paso):
            self.cola.put(datos[i:i + paso])
        self.terminado.set()

    def detener(self) -> None:
        pass

    def cerrar(self) -> None:
        pass


# Frases que Whisper se inventa cuando solo hay musica o silencio (vienen de subtitulos de internet).
ALUCINACIONES = ("amara.org", "subtítulos", "subtitulos", "suscríbete", "suscribete", "gracias por ver",
                 "thanks for watching", "subtitles by", "♪")


def es_alucinacion(segmento) -> bool:
    """Detecta texto inventado en tramos instrumentales (solo se usa en modo musica)."""
    texto = segmento.text.strip().lower()
    if not texto or any(frase in texto for frase in ALUCINACIONES):
        return True
    return segmento.no_speech_prob > 0.8 or segmento.avg_logprob < -1.2


def normalizar(palabra: str) -> str:
    """Palabra en minusculas y sin signos, para comparar dos transcripciones."""
    return "".join(c for c in palabra.lower() if c.isalnum())


def quitar_repetidas(palabras: list, dicho_antes: list[str], ignorar_hasta: float) -> list:
    """Quita del inicio de un fragmento las palabras que el fragmento anterior ya mostro.

    Los dos fragmentos comparten unos segundos de audio. Primero se busca en el texto: si el final
    de lo ya mostrado aparece al principio de este fragmento, se sigue justo despues. Si no hay
    coincidencia, se decide por tiempo, que es menos fiable (sobre todo con musica).
    """
    if ignorar_hasta <= 0:
        return palabras
    inicio = [normalizar(p.word) for centro, p in palabras if centro < SOLAPE + 0.5]
    for cuantas in range(len(dicho_antes), 0, -1):
        final = dicho_antes[-cuantas:]
        if cuantas == 1 and len(final[0]) < 3:
            break  # una sola palabra muy corta coincide por casualidad
        for i in range(len(inicio) - cuantas + 1):
            if inicio[i:i + cuantas] == final:
                return palabras[i + cuantas:]
    return [(centro, p) for centro, p in palabras if centro >= ignorar_hasta]


def remuestrear(audio: np.ndarray, origen: int, destino: int = FRECUENCIA_WHISPER) -> np.ndarray:
    """Convierte el audio a 16 kHz, que es lo que espera Whisper."""
    if origen == destino or audio.size == 0:
        return audio.astype(np.float32)
    factor = origen / destino
    ventana = max(1, int(round(factor)))
    if ventana > 1:  # filtro paso bajo simple para evitar aliasing
        audio = np.convolve(audio, np.ones(ventana, dtype=np.float32) / ventana, mode="same")
    n_destino = int(audio.size / factor)
    posiciones = np.arange(n_destino, dtype=np.float64) * factor
    return np.interp(posiciones, np.arange(audio.size), audio).astype(np.float32)


# --------------------------------------------------------------------------
# Motor: captura -> corta en frases -> transcribe
# --------------------------------------------------------------------------

class Transcriptor:
    """Une la captura con Whisper. Avisa por callbacks (se llaman desde otro hilo)."""

    def __init__(self, modelo: str, idioma: str | None, al_texto, al_estado, al_nivel=None,
                 musica: bool = False, archivo: str | None = None):
        self.musica = musica      # canciones: sin filtro de voz, que descarta la voz cantada
        self.archivo = archivo    # WAV que se usa en lugar del audio del sistema (pruebas)
        self.nombre_modelo = modelo
        self.idioma = idioma
        self.al_texto = al_texto
        self.al_estado = al_estado
        self.al_nivel = al_nivel or (lambda _n: None)
        self._parar = threading.Event()
        self._fragmentos: queue.Queue = queue.Queue()  # (audio a 16 kHz, corte forzado) o None al terminar
        self._hilos: list[threading.Thread] = []
        self._captura: CapturaSistema | None = None
        self._contexto = ""
        self.bloques = 0          # bloques de audio recibidos (diagnostico)
        self.nivel_maximo = 0.0   # volumen mas alto visto (diagnostico)

    def iniciar(self) -> None:
        self._parar.clear()
        hilo = threading.Thread(target=self._ejecutar, daemon=True)
        self._hilos = [hilo]
        hilo.start()

    def detener(self) -> None:
        self._parar.set()

    def esperar(self, segundos: float | None = None) -> None:
        for hilo in self._hilos:
            hilo.join(segundos)

    # -- hilo principal del motor ------------------------------------------

    def _ejecutar(self) -> None:
        hilo_cortes = None
        try:
            # Se empieza a grabar ANTES de cargar el modelo: lo que suene mientras carga
            # queda en cola y se transcribe en cuanto el modelo esta listo.
            self._captura = CapturaArchivo(self.archivo) if self.archivo else CapturaSistema()
            self._captura.iniciar()
            hilo_cortes = threading.Thread(target=self._segmentar, daemon=True)
            hilo_cortes.start()

            self.al_estado(f"Grabando ya. Cargando modelo «{self.nombre_modelo}» (la primera vez se descarga)…")
            from faster_whisper import WhisperModel

            modelo = WhisperModel(self.nombre_modelo, device="cpu", compute_type="int8")
            self.al_estado(f"Escuchando: {self._captura.dispositivo}")
            self._transcribir(modelo)  # termina cuando _segmentar avisa con None
            self.al_estado("Detenido.")
        except Exception as error:  # se muestra en la interfaz en vez de morir en silencio
            self._parar.set()
            self.al_estado(f"Error: {error}")
        finally:
            if hilo_cortes is not None:
                hilo_cortes.join(5)
            if self._captura is not None:
                self._captura.cerrar()
                self._captura = None

    def _segmentar(self) -> None:
        """Acumula audio y lo corta en frases aprovechando los silencios."""
        captura = self._captura
        frecuencia = captura.frecuencia
        previo: deque[np.ndarray] = deque()   # ultimo tramo de silencio, para no perder el arranque
        duracion_previo = 0.0
        bloques: list[np.ndarray] = []         # frase en curso
        niveles: list[float] = []              # volumen de cada bloque de la frase
        duracion = 0.0
        silencio = 0.0
        reloj = 0.0          # segundos de audio recibidos desde que empezo la grabacion
        inicio_frase = 0.0   # segundo en el que empieza la frase en curso

        def emitir(hasta: int | None = None) -> None:
            """Manda a transcribir la frase (o su parte inicial) y deja el resto como frase nueva."""
            nonlocal bloques, niveles, duracion, silencio, inicio_frase
            parte = bloques if hasta is None else bloques[:hasta]
            if parte:
                audio = np.concatenate(parte)
                if audio.size / frecuencia >= DURACION_MINIMA:
                    self._fragmentos.put((remuestrear(audio, frecuencia), hasta is not None, inicio_frase))
            if hasta is None:
                bloques, niveles = [], []
            else:
                bloques, niveles = bloques[hasta:], niveles[hasta:]
            if parte:
                inicio_frase += sum(b.size for b in parte) / frecuencia
            duracion = sum(b.size for b in bloques) / frecuencia
            silencio = 0.0

        def mejor_corte() -> int:
            """Indice del punto mas silencioso de los ultimos segundos de la frase."""
            por_segundo = len(bloques) / max(duracion, 0.001)
            desde = max(1, len(bloques) - int(VENTANA_DE_CORTE * por_segundo))
            hasta = max(desde + 1, len(bloques) - int(0.3 * por_segundo))
            suave = np.convolve(niveles, np.ones(3) / 3, mode="same")  # evita cortar en un hueco de 50 ms
            return desde + int(np.argmin(suave[desde:hasta])) + 1

        try:
            while not self._parar.is_set():
                try:
                    bloque = captura.cola.get(timeout=0.2)
                except queue.Empty:
                    # Algunos equipos no entregan datos cuando no suena nada: eso es silencio.
                    silencio += 0.2
                    reloj += 0.2
                    self.al_nivel(0.0)
                    if bloques and silencio >= SILENCIO_PARA_CORTAR:
                        emitir()
                    continue

                nivel = float(np.sqrt(np.mean(bloque * bloque))) if bloque.size else 0.0
                self.al_nivel(nivel)
                self.bloques += 1
                self.nivel_maximo = max(self.nivel_maximo, nivel)
                segundos = bloque.size / frecuencia
                reloj += segundos
                hay_sonido = nivel >= UMBRAL_SILENCIO

                if not bloques and not hay_sonido:
                    # Fuera de una frase: se guarda el ultimo medio segundo como margen previo.
                    previo.append(bloque)
                    duracion_previo += segundos
                    while duracion_previo > MARGEN_PREVIO and len(previo) > 1:
                        duracion_previo -= previo.popleft().size / frecuencia
                    continue

                if not bloques:  # empieza una frase: se le antepone el margen previo
                    bloques = list(previo)
                    niveles = [0.0] * len(bloques)
                    duracion = duracion_previo
                    inicio_frase = reloj - segundos - duracion_previo
                    previo.clear()
                    duracion_previo = 0.0

                bloques.append(bloque)
                niveles.append(nivel)
                duracion += segundos
                silencio = 0.0 if hay_sonido else silencio + segundos

                if silencio >= SILENCIO_PARA_CORTAR:
                    emitir()
                elif duracion >= DURACION_MAXIMA:
                    emitir(mejor_corte())  # nadie hizo pausa: se corta en el punto mas silencioso
            emitir()
        finally:
            self._fragmentos.put(None)

    def _transcribir(self, modelo) -> None:
        # Whisper tiende a perder la primera silaba si el audio arranca en seco:
        # cada fragmento se rodea con un poco de silencio.
        relleno = np.zeros(int(FRECUENCIA_WHISPER * RELLENO), dtype=np.float32)
        # Tras un corte forzado (nadie hizo pausa) el fragmento siguiente repite los ultimos
        # segundos del anterior. Asi ninguna palabra se oye a medias, y el empalme se hace en el
        # texto: de la zona repetida, cada fragmento aporta solo las palabras de su lado.
        resto = np.zeros(0, dtype=np.float32)  # audio repetido que se antepone al fragmento siguiente
        descartar = 0.0                        # segundos iniciales de ese audio cuyo texto ya se mostro
        ya_dicho: list[str] = []               # ultimas palabras mostradas de esa zona repetida
        t_resto = 0.0                          # segundo de la grabacion en el que empieza ese audio
        while True:
            elemento = self._fragmentos.get()
            if elemento is None:
                if resto.size < FRECUENCIA_WHISPER * (descartar + 0.3):
                    return
                audio, forzado, ultimo, t_audio = resto, False, True, t_resto
            else:
                audio, forzado, t_audio = elemento
                ultimo = False
                if resto.size:
                    audio = np.concatenate([resto, audio])
                    t_audio = t_resto
            ignorar_hasta, resto, descartar = descartar, np.zeros(0, dtype=np.float32), 0.0
            dicho_antes, ya_dicho = ya_dicho, []
            pendientes = self._fragmentos.qsize()
            inicio = time.time()
            try:
                con_tiempos = forzado or ignorar_hasta > 0
                segmentos, _info = modelo.transcribe(
                    np.concatenate([relleno, audio, relleno]),
                    language=self.idioma,
                    beam_size=5 if self.musica else 3,
                    vad_filter=not self.musica,
                    condition_on_previous_text=False,
                    initial_prompt=self._contexto or None,
                    word_timestamps=con_tiempos,
                )
                segmentos = [s for s in segmentos if not (self.musica and es_alucinacion(s))]
                if not con_tiempos:
                    texto = " ".join(s.text.strip() for s in segmentos).strip()
                else:
                    # (momento central de la palabra dentro de «audio», palabra)
                    palabras = [((p.start + p.end) / 2 - RELLENO, p) for s in segmentos for p in (s.words or [])]
                    palabras = quitar_repetidas(palabras, dicho_antes, ignorar_hasta)
                    if forzado:
                        duracion = audio.size / FRECUENCIA_WHISPER
                        empalme = duracion - SOLAPE / 2
                        # se mueve el empalme al limite entre palabras mas cercano
                        limites = [(a.end + b.start) / 2 - RELLENO
                                   for (_, a), (_, b) in zip(palabras, palabras[1:])]
                        if limites:
                            cercano = min(limites, key=lambda t: abs(t - empalme))
                            if abs(cercano - empalme) < SOLAPE / 2 - 0.2:
                                empalme = cercano
                        inicio_resto = max(0.0, duracion - SOLAPE)
                        resto = audio[int(inicio_resto * FRECUENCIA_WHISPER):]
                        t_resto = t_audio + inicio_resto
                        descartar = empalme - inicio_resto
                        palabras = [(centro, p) for centro, p in palabras if centro < empalme]
                        ya_dicho = [normalizar(p.word) for centro, p in palabras if centro >= inicio_resto]
                    texto = "".join(p.word for _, p in palabras).strip()
            except Exception as error:  # una frase fallida no debe parar las siguientes
                self.al_estado(f"No se pudo transcribir una frase: {error}")
                if ultimo:
                    return
                continue
            if os.environ.get("TRANSCRIPTOR_TIEMPOS"):
                print(f"[{audio.size / FRECUENCIA_WHISPER:.1f} s de audio en {time.time() - inicio:.1f} s]",
                      flush=True)
            if texto:
                self._contexto = (self._contexto + " " + texto)[-200:]
                # forzado: la frase sigue en el fragmento siguiente; el tercer dato es el segundo
                # de la grabacion en el que empieza este texto
                self.al_texto(texto, forzado, max(0.0, t_audio + ignorar_hasta))
            if ultimo:
                return
            if pendientes > 2:
                tardo = time.time() - inicio
                self.al_estado(
                    f"Transcripción atrasada ({pendientes} frases en espera, {tardo:.1f} s por frase). "
                    "Prueba un modelo más pequeño."
                )


# --------------------------------------------------------------------------
# Modo consola (para probar sin ventana)
# --------------------------------------------------------------------------

def probar_en_consola(segundos: float, modelo: str, idioma: str | None, musica: bool = False,
                      archivo: str | None = None) -> None:
    motor = Transcriptor(
        modelo,
        idioma,
        al_texto=lambda t, sigue, seg: print(f"TEXTO {int(seg) // 60:02d}:{int(seg) % 60:02d}{' (sigue)' if sigue else ''}: {t}", flush=True),
        al_estado=lambda e: print(f"[{e}]", flush=True),
        musica=musica,
        archivo=archivo,
    )
    motor.iniciar()
    escuchando = False
    limite = time.time() + 600  # margen para la descarga del modelo
    while time.time() < limite and motor._hilos[0].is_alive():
        if motor._captura is not None and motor._captura.frecuencia:
            escuchando = True
            break
        time.sleep(0.2)
    if escuchando and archivo:
        motor._captura.terminado.wait()
        time.sleep(1.0)  # deja que el cortador vacie la cola
    elif escuchando:
        time.sleep(segundos)
    motor.detener()
    motor.esperar(120)
    print(f"[bloques de audio recibidos: {motor.bloques}; nivel máximo: {motor.nivel_maximo:.4f}]", flush=True)


def main() -> None:
    # Con pythonw (sin consola) no hay salida estandar: se manda a un archivo de registro
    # para que las librerias no fallen al escribir y los errores queden en algun sitio.
    if sys.stdout is None or sys.stderr is None:
        registro = open(os.path.join(tempfile.gettempdir(), "transcriptor.log"), "w",
                        encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or registro
        sys.stderr = sys.stderr or registro
    elif hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    analizador = argparse.ArgumentParser(description="Transcribe en local el audio que suena en el equipo.")
    analizador.add_argument("--prueba", type=float, metavar="SEGUNDOS",
                            help="escucha esos segundos y muestra el texto en consola, sin ventana")
    analizador.add_argument("--autoprueba", type=float, metavar="SEGUNDOS",
                            help="abre la ventana, transcribe esos segundos y se cierra sola (para comprobar la instalación)")
    analizador.add_argument("--modelo", default="small", choices=MODELOS)
    analizador.add_argument("--musica", action="store_true", help="modo canciones: no descarta la voz cantada")
    analizador.add_argument("--archivo", metavar="WAV", help="con --prueba: transcribe ese WAV en vez del audio del sistema")
    analizador.add_argument("--idioma", default="es", help="es, en… o «auto» para detectar")
    args = analizador.parse_args()
    idioma = None if args.idioma == "auto" else args.idioma
    if args.prueba:
        probar_en_consola(args.prueba, args.modelo, idioma, args.musica, args.archivo)
    else:
        from interfaz import abrir_ventana

        abrir_ventana(autoprueba=args.autoprueba)


if __name__ == "__main__":
    main()
