"""Ventana del transcriptor: una página web local (interfaz.html) dentro de una ventana nativa.

Este archivo une tres cosas: la página (lo que se ve), el motor de transcriptor.py
(captura + Whisper) y las sesiones guardadas en disco.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from transcriptor import IDIOMAS, MODELOS, Transcriptor

CARPETA = Path.home() / ".transcriptor"
CARPETA_SESIONES = CARPETA / "sesiones"
ARCHIVO_CONFIG = CARPETA / "config.json"
CONFIG_INICIAL = {"modo": "voz", "idioma": "es", "modelo_voz": "small", "modelo_musica": "large-v3-turbo"}
CODIGOS_IDIOMA = list(IDIOMAS.values())  # ["es", "en", None]


def _leer_json(ruta: Path, por_defecto):
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return por_defecto


def _escribir_json(ruta: Path, datos) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    temporal = ruta.with_suffix(".tmp")
    temporal.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporal, ruta)  # o queda el archivo viejo o el nuevo, nunca uno a medias


def _reloj(segundos: float) -> str:
    segundos = int(segundos)
    if segundos >= 3600:
        return f"{segundos // 3600}:{segundos % 3600 // 60:02d}:{segundos % 60:02d}"
    return f"{segundos // 60:02d}:{segundos % 60:02d}"


class Api:
    """Lo que la página puede pedirle a Python. Cada método público se llama desde JavaScript."""

    def __init__(self, autoprueba: float | None = None) -> None:
        self._ventana = None
        self._autoprueba = autoprueba
        self._candado = threading.RLock()
        self._motor: Transcriptor | None = None
        self._sesion: dict | None = None   # sesión que se está grabando
        self._desfase = 0.0                # duración que ya tenía la sesión al pulsar Escuchar
        self._inicio = 0.0                 # momento en que se pulsó Escuchar
        self._sigue = False                # el próximo texto continúa el párrafo anterior
        self._al_redimensionar = None      # posición y tamaño al empezar a arrastrar el tirador
        self._nivel = 0.0                  # volumen más alto captado desde la última consulta
        config = _leer_json(ARCHIVO_CONFIG, {})
        self._config = {**CONFIG_INICIAL, **{k: v for k, v in config.items() if k in CONFIG_INICIAL}}

    # -- sesiones en disco ---------------------------------------------------

    def _ruta(self, id_sesion: str) -> Path:
        limpio = "".join(c for c in str(id_sesion) if c.isalnum() or c in "-_")
        return CARPETA_SESIONES / f"{limpio}.json"

    def _resumen(self, sesion: dict) -> dict:
        return {k: sesion.get(k) for k in ("id", "titulo", "creado", "duracion")}

    def _listar(self) -> list[dict]:
        sesiones = []
        for ruta in CARPETA_SESIONES.glob("*.json") if CARPETA_SESIONES.exists() else []:
            sesion = _leer_json(ruta, None)
            if isinstance(sesion, dict) and "id" in sesion:
                sesiones.append(self._resumen(sesion))
        return sorted(sesiones, key=lambda s: s.get("creado") or "", reverse=True)

    def _nueva(self) -> dict:
        ahora = datetime.now()
        sesion = {
            "id": ahora.strftime("%Y%m%d-%H%M%S"),
            "titulo": f"Sesión del {ahora.day} {MESES[ahora.month - 1]}, {ahora:%H:%M}",
            "creado": ahora.isoformat(timespec="seconds"),
            "duracion": 0.0,
            "parrafos": [],
        }
        _escribir_json(self._ruta(sesion["id"]), sesion)
        return sesion

    # -- llamadas desde la página ---------------------------------------------

    def estado_inicial(self) -> dict:
        return {"config": self._config, "sesiones": self._listar(), "modelos": MODELOS}

    def abrir(self, id_sesion: str) -> dict | None:
        with self._candado:
            if self._sesion and self._sesion["id"] == id_sesion:
                return self._sesion
        return _leer_json(self._ruta(id_sesion), None)

    def crear(self) -> dict:
        return self._nueva()

    def renombrar(self, id_sesion: str, titulo: str) -> list[dict]:
        titulo = " ".join(str(titulo).split())[:80]
        with self._candado:
            sesion = self._sesion if self._sesion and self._sesion["id"] == id_sesion else _leer_json(self._ruta(id_sesion), None)
            if sesion and titulo:
                sesion["titulo"] = titulo
                _escribir_json(self._ruta(id_sesion), sesion)
        return self._listar()

    def eliminar(self, id_sesion: str) -> list[dict]:
        with self._candado:
            if not (self._sesion and self._sesion["id"] == id_sesion):  # la que se está grabando no se borra
                try:
                    self._ruta(id_sesion).unlink()
                except OSError:
                    pass
        return self._listar()

    def configurar(self, cambios: dict) -> dict:
        for clave, valor in (cambios or {}).items():
            if clave == "modo" and valor in ("voz", "musica"):
                self._config["modo"] = valor
            elif clave == "idioma" and valor in CODIGOS_IDIOMA:
                self._config["idioma"] = valor
            elif clave in ("modelo_voz", "modelo_musica") and valor in MODELOS:
                self._config[clave] = valor
        _escribir_json(ARCHIVO_CONFIG, self._config)
        return self._config

    def iniciar(self, id_sesion: str | None = None) -> dict:
        """Empieza a escuchar. Sigue en la sesión indicada o crea una nueva."""
        with self._candado:
            if self._motor is not None:
                return self._sesion
            sesion = _leer_json(self._ruta(id_sesion), None) if id_sesion else None
            if not sesion:
                sesion = self._nueva()
            self._sesion = sesion
            self._desfase = float(sesion.get("duracion") or 0.0)
            self._inicio = time.time()
            self._sigue = False
            musica = self._config["modo"] == "musica"
            self._motor = Transcriptor(
                self._config["modelo_musica" if musica else "modelo_voz"],
                self._config["idioma"],
                al_texto=self._al_texto,
                al_estado=self._al_estado,
                al_nivel=self._al_nivel,
                musica=musica,
            )
            self._motor.iniciar()
            return sesion

    def detener(self) -> None:
        with self._candado:
            if self._motor is not None:
                self._motor.detener()
                self._sesion["duracion"] = self._desfase + (time.time() - self._inicio)
                self._inicio = 0.0
                # se guarda ya: si la ventana se está cerrando, el aviso de «Detenido» puede no llegar
                _escribir_json(self._ruta(self._sesion["id"]), self._sesion)

    def guardar(self, id_sesion: str) -> str | None:
        """Exporta la sesión a un .txt elegido por el usuario."""
        import webview

        sesion = self.abrir(id_sesion)
        if not sesion or not sesion.get("parrafos"):
            return None
        nombre = "".join(c if c.isalnum() or c in " -_" else " " for c in sesion["titulo"]).strip() or "transcripcion"
        destino = self._ventana.create_file_dialog(
            webview.FileDialog.SAVE, save_filename=f"{nombre}.txt", file_types=("Texto (*.txt)",)
        )
        if not destino:
            return None
        ruta = destino if isinstance(destino, str) else destino[0]
        lineas = [sesion["titulo"], ""] + [f"[{_reloj(p['t'])}] {p['texto']}" for p in sesion["parrafos"]]
        Path(ruta).write_text("\n".join(lineas) + "\n", encoding="utf-8")
        return ruta

    # -- la ventana no tiene marco de Windows: estos son sus botones ------------

    def minimizar(self) -> None:
        self._ventana.minimize()

    def cerrar(self) -> None:
        self.detener()
        self._ventana.destroy()

    def empezar_redimension(self) -> None:
        self._al_redimensionar = _rectangulo(self._manija())

    def redimensionar(self, dx: float, dy: float, escala: float = 1.0) -> None:
        """Arrastre del tirador de la esquina: dx y dy son píxeles reales desde que empezó."""
        if self._al_redimensionar is None:
            return
        x, y, ancho, alto = self._al_redimensionar
        ancho = max(int(ANCHO_MINIMO * escala), int(ancho + dx))
        alto = max(int(ALTO_MINIMO * escala), int(alto + dy))
        ctypes.windll.user32.SetWindowPos(self._manija(), None, x, y, ancho, alto, 0x0004 | 0x0010)

    def _manija(self):
        return ctypes.c_void_p(self._ventana.native.Handle.ToInt64())

    def _esquinas(self, *_) -> None:
        """Pide a Windows 11 que redondee las esquinas de la ventana."""
        try:
            valor = ctypes.c_int(2)  # 2 = redondeadas
            ctypes.windll.dwmapi.DwmSetWindowAttribute(self._manija(), 33, ctypes.byref(valor), ctypes.sizeof(valor))
        except Exception:
            pass  # es solo estética: en Windows 10 la ventana queda con esquinas rectas

    def nivel(self) -> float:
        """Volumen más alto captado desde la última vez que se preguntó (0 = silencio)."""
        nivel, self._nivel = self._nivel, 0.0
        return nivel

    def _al_nivel(self, nivel: float) -> None:
        if nivel > self._nivel:
            self._nivel = nivel

    # -- avisos del motor (llegan desde otros hilos) --------------------------

    def _enviar(self, evento: dict) -> None:
        if self._ventana is not None:
            try:
                self._ventana.evaluate_js(f"recibir({json.dumps(evento, ensure_ascii=False)})")
            except Exception:
                pass  # la ventana se está cerrando

    def _al_texto(self, texto: str, sigue: bool, segundo: float) -> None:
        with self._candado:
            sesion = self._sesion
            if sesion is None:
                return
            parrafos = sesion["parrafos"]
            if self._sigue and parrafos:
                parrafos[-1]["texto"] += " " + texto
            else:
                parrafos.append({"t": round(self._desfase + segundo, 1), "texto": texto})
            self._sigue = sigue
            if self._inicio:
                sesion["duracion"] = self._desfase + (time.time() - self._inicio)
            _escribir_json(self._ruta(sesion["id"]), sesion)
            evento = {"tipo": "texto", "id": sesion["id"], "indice": len(parrafos) - 1, "parrafo": parrafos[-1]}
        self._enviar(evento)

    def _al_estado(self, mensaje: str) -> None:
        if mensaje.startswith("Grabando"):
            evento = {"tipo": "estado", "estado": "cargando"}
        elif mensaje.startswith("Escuchando"):
            evento = {"tipo": "estado", "estado": "escuchando", "dispositivo": mensaje.split(": ", 1)[-1].replace(" [Loopback]", "")}
        elif mensaje.startswith(("Detenido", "Error")):
            with self._candado:
                sesion, self._sesion, self._motor = self._sesion, None, None
                if sesion is not None:
                    if self._inicio:  # terminó por un error, sin pasar por detener()
                        sesion["duracion"] = self._desfase + (time.time() - self._inicio)
                        self._inicio = 0.0
                    _escribir_json(self._ruta(sesion["id"]), sesion)
            evento = {"tipo": "estado", "estado": "detenido", "sesiones": self._listar(),
                      "error": mensaje[7:] if mensaje.startswith("Error") else None}
        else:
            evento = {"tipo": "aviso", "mensaje": mensaje}
        if self._autoprueba:
            print(f"[{mensaje}]", flush=True)
        self._enviar(evento)
        if self._autoprueba:
            self._paso_de_autoprueba(evento, sesion if evento.get("estado") == "detenido" else None)

    # -- autoprueba: pulsa Escuchar y Detener sola y deja el resultado en el registro --------

    def _al_cargar(self) -> None:
        if self._autoprueba:
            threading.Timer(1.5, lambda: self._ventana.evaluate_js("document.getElementById('escuchar').click()")).start()

    def _paso_de_autoprueba(self, evento: dict, sesion: dict | None) -> None:
        if evento.get("estado") == "escuchando":
            threading.Timer(self._autoprueba, lambda: self._ventana.evaluate_js("document.getElementById('escuchar').click()")).start()
        elif evento.get("estado") == "detenido":
            def terminar() -> None:
                parrafos = (sesion or {}).get("parrafos", [])
                print("VENTANA:", " | ".join(f"{_reloj(p['t'])} {p['texto']}" for p in parrafos), flush=True)
                print("PANTALLA:", self._ventana.evaluate_js(
                    "document.getElementById('escuchar').textContent.trim() + ' / ' + "
                    "document.getElementById('subtitulo').textContent.trim() + ' / parrafos=' + "
                    "document.querySelectorAll('#texto .parrafo').length + ' / sesiones=' + "
                    "document.querySelectorAll('#lista .sesion').length"), flush=True)
                self._ventana.destroy()
            threading.Timer(0.8, terminar).start()


MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


ANCHO_MINIMO, ALTO_MINIMO = 880, 580


def _rectangulo(manija) -> tuple[int, int, int, int]:
    """Posición y tamaño de la ventana en píxeles reales: (x, y, ancho, alto)."""
    r = ctypes.wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(manija, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def abrir_ventana(autoprueba: float | None = None) -> None:
    import webview

    carpeta = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    api = Api(autoprueba)
    ventana = webview.create_window(
        "Transcriptor",
        html=(carpeta / "interfaz.html").read_text(encoding="utf-8"),
        js_api=api,
        width=1120,
        height=740,
        min_size=(ANCHO_MINIMO, ALTO_MINIMO),
        frameless=True,      # sin marco ni barra de título de Windows; las esquinas las da Api._esquinas
        easy_drag=False,     # se arrastra solo desde la cabecera, no desde cualquier punto
        background_color="#090B10",
    )
    ventana.events.shown += api._esquinas
    webview.settings["DRAG_REGION_DIRECT_TARGET_ONLY"] = True  # los botones de la cabecera no arrastran
    api._ventana = ventana
    ventana.events.loaded += api._al_cargar
    ventana.events.closing += api.detener
    webview.start()
