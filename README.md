# Wusay

Transcriptor de escritorio para Windows: escucha el audio que suena en el equipo (un video, una llamada, una clase, una canción) y lo convierte en texto. Todo se procesa en local con Whisper; el audio no sale a internet.

## Qué hace

- Capta el audio de la salida predeterminada del sistema (WASAPI loopback), sin cables virtuales ni drivers.
- Transcribe con [faster-whisper](https://github.com/SYSTRAN/faster-whisper) en CPU.
- Guarda cada sesión en disco, con marcas de tiempo, y la deja en un historial.
- Tiene un modo **Música** para voz cantada y un modo **Voz** para habla.
- Permite copiar el texto o exportarlo a `.txt`.

## Uso

1. Descarga `Transcriptor.exe` desde [Releases](https://github.com/UtilityForCoders/Wusay/releases) y ábrelo.
2. Pulsa **Escuchar** y reproduce algo en el equipo.
3. El texto aparece al terminar cada frase. Pulsa **Detener** cuando acabes.

Notas:

- El ejecutable no está firmado, así que Windows SmartScreen puede avisar la primera vez ("Más información" → "Ejecutar de todas formas").
- El modelo de Whisper se descarga la primera vez que se usa (hace falta internet solo para eso). El de voz por defecto, `small`, pesa unos 480 MB; el de música, `large-v3-turbo`, unos 1,6 GB.
- Necesita WebView2, que Windows 11 ya trae instalado.

## Modos y modelos

| Modo | Para qué | Modelo por defecto |
|---|---|---|
| Voz | Habla: videos, llamadas, clases | `small` |
| Música | Canciones; no descarta la voz cantada | `large-v3-turbo` |

El modelo de cada modo se cambia en Ajustes (icono a la derecha de la barra inferior). Los modelos grandes son más precisos y más lentos: con `large-v3-turbo` el texto llega con unos 15 a 20 segundos de retraso en una CPU de portátil.

## Dónde se guardan los datos

- Sesiones y configuración: `%USERPROFILE%\.transcriptor`
- Modelos descargados: `%USERPROFILE%\.cache\huggingface`

## Ejecutar desde el código

Requiere Python 3.12 en Windows.

```powershell
.\iniciar.bat
```

La primera vez crea un entorno virtual en `%USERPROFILE%\.venvs\transcriptor` e instala las dependencias de `requirements.txt`.

Para probar el motor sin ventana:

```powershell
python transcriptor.py --prueba 15
```

## Compilar el ejecutable

```powershell
.\compilar.bat
```

Genera `Transcriptor.exe` con PyInstaller en la carpeta del proyecto.

## Estructura

| Archivo | Contenido |
|---|---|
| `transcriptor.py` | Motor: captura de audio, corte en frases y transcripción |
| `interfaz.py` | Ventana, sesiones en disco y conexión con el motor |
| `interfaz.html` | La interfaz (HTML, CSS y JavaScript) |
| `iniciar.bat` | Prepara el entorno y abre el programa desde el código |
| `compilar.bat` | Genera el ejecutable |

## Limitaciones conocidas

- Solo Windows.
- No capta el micrófono, solo lo que suena por la salida de audio.
- El texto sale por frases (tras una pausa) o en bloques de 10 a 15 segundos si no hay pausas, no palabra por palabra.
- Con música muy instrumentada, voces muy procesadas o varias personas hablando a la vez la precisión baja.
