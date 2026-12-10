#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Archivo: interface/diagnostico_estabilidad.py
Módulo central de diagnóstico técnico, observabilidad, watchdog de interfaz
y despacho seguro de cola UI para VmPOS (Windows y macOS).

Solo utiliza biblioteca estándar de Python para cero sobrecarga de empaquetado.
"""

import contextlib
import ctypes
import logging
import os
import queue
import re
import sys
import tempfile
import threading
import time
import traceback
import uuid
from logging.handlers import RotatingFileHandler
from typing import Any, Callable, Dict, List, Optional

try:
    from interface.config import LOGS_DIR
except Exception:
    try:
        from config import LOGS_DIR  # type: ignore
    except Exception:
        LOGS_DIR = os.path.join(
            os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")),
            "logs",
        )


def _resolver_ruta_log() -> str:
    """Devuelve una ruta escribible para vmpos_estabilidad.log."""
    candidatos = [
        LOGS_DIR,
        os.path.join(os.path.expanduser("~"), ".vmpos", "logs"),
        os.path.join(tempfile.gettempdir(), "VmPOS", "logs"),
    ]
    for d in candidatos:
        if not d:
            continue
        try:
            os.makedirs(d, exist_ok=True)
            return os.path.join(d, "vmpos_estabilidad.log")
        except Exception:
            continue
    return os.path.join(tempfile.gettempdir(), "vmpos_estabilidad.log")


_PATRON_BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_PATRON_CLAVE_VALOR = re.compile(
    r"""(["']?(?:password|contrasena|contraseña|passwd|secret|token|access_token|refresh_token|authorization|jwt|pin|clave)["']?\s*[:=]\s*["']?)([^"',\s\}\]]+)""",
    re.IGNORECASE,
)
_PATRON_BCRYPT = re.compile(r"\$2[aby]\$\d{2}\$[A-Za-z0-9./]{20,}")
_PATRON_RUTA_MAC = re.compile(r"/Users/[^/\s'\"]+")
_PATRON_RUTA_WIN = re.compile(r"[A-Za-z]:\\Users\\[^\\\s'\"]+")


def redactar_sensible(texto: Any) -> str:
    """Enmascara contraseñas, tokens, PINs, hashes bcrypt y rutas de usuario antes de loggear."""
    if texto is None:
        return ""
    s = str(texto)
    if not s:
        return ""
    s = _PATRON_BEARER.sub(r"\1[REDACTED]", s)
    s = _PATRON_BCRYPT.sub("[BCRYPT_REDACTED]", s)
    s = _PATRON_CLAVE_VALOR.sub(r"\1[REDACTED]", s)
    s = _PATRON_RUTA_MAC.sub("/Users/[USER]", s)
    s = _PATRON_RUTA_WIN.sub(r"C:\\Users\\[USER]", s)
    return s


class _SafeRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler tolerante a bloqueos WinError 32 en Windows multiproceso."""

    def doRollover(self):
        try:
            super().doRollover()
        except (PermissionError, OSError):
            # En Windows otro proceso (--run-server) podría mantener handle; seguir escribiendo sin fallar
            if self.stream is None:
                try:
                    self.stream = self._open()
                except Exception:
                    pass


def _crear_logger_estabilidad() -> logging.Logger:
    logger = logging.getLogger("vmpos.estabilidad")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        ruta_log = _resolver_ruta_log()
        try:
            handler = _SafeRotatingFileHandler(
                ruta_log,
                maxBytes=3 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
                delay=True,
            )
            handler.setFormatter(
                logging.Formatter("[%(asctime)s] [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
            )
            logger.addHandler(handler)
        except Exception:
            logger.addHandler(logging.NullHandler())
    return logger


def _metricas_windows() -> Dict[str, Any]:
    """Obtiene RSS MB y tiempo CPU (segundos) en Windows mediante Win32 ctypes."""
    rss_mb = 0.0
    cpu_seg = 0.0
    try:
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        h_proc = kernel32.GetCurrentProcess()

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        if psapi.GetProcessMemoryInfo(h_proc, ctypes.byref(pmc), pmc.cb):
            rss_mb = round(float(pmc.WorkingSetSize) / (1024.0 * 1024.0), 2)

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

        ft_create, ft_exit, ft_kernel, ft_user = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        if kernel32.GetProcessTimes(
            h_proc,
            ctypes.byref(ft_create),
            ctypes.byref(ft_exit),
            ctypes.byref(ft_kernel),
            ctypes.byref(ft_user),
        ):
            k_100ns = (ft_kernel.dwHighDateTime << 32) | ft_kernel.dwLowDateTime
            u_100ns = (ft_user.dwHighDateTime << 32) | ft_user.dwLowDateTime
            cpu_seg = round((k_100ns + u_100ns) / 1e7, 3)
    except Exception:
        pass
    return {"rss_mb": rss_mb, "cpu_seg": cpu_seg}


def _metricas_posix() -> Dict[str, Any]:
    """Obtiene RSS MB y tiempo CPU (segundos) en macOS/Linux usando resource."""
    rss_mb = 0.0
    cpu_seg = 0.0
    try:
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF)
        cpu_seg = round(float(usage.ru_utime + usage.ru_stime), 3)
        raw_rss = float(usage.ru_maxrss or 0)
        # En macOS ru_maxrss viene en bytes; en Linux en KiB
        if sys.platform == "darwin":
            rss_mb = round(raw_rss / (1024.0 * 1024.0), 2)
        else:
            rss_mb = round(raw_rss / 1024.0, 2)
    except Exception:
        pass
    return {"rss_mb": rss_mb, "cpu_seg": cpu_seg}


class EstabilidadMonitor:
    """Singleton de observabilidad de módulos, operaciones activas, recursos e hilos."""

    _instance = None
    _init_lock = threading.Lock()

    def __new__(cls):
        with cls._init_lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._inicializar()
            return cls._instance

    def _inicializar(self):
        self._lock = threading.RLock()
        self._logger = _crear_logger_estabilidad()
        self._modulo_activo = "Inicio"
        self._operaciones_activas: Dict[str, Dict[str, Any]] = {}
        self._watchdogs: List[Any] = []

    @property
    def ruta_log(self) -> str:
        for h in self._logger.handlers:
            if hasattr(h, "baseFilename"):
                return str(h.baseFilename)
        return _resolver_ruta_log()

    def registrar_modulo_activo(self, modulo: str):
        nom = str(modulo or "").strip() or "General"
        with self._lock:
            self._modulo_activo = nom

    def obtener_modulo_activo(self) -> str:
        with self._lock:
            return self._modulo_activo

    def iniciar_operacion(self, modulo: str, operacion: str, detalle: str = "") -> str:
        op_id = uuid.uuid4().hex[:12]
        ahora = time.monotonic()
        hilo = threading.current_thread().name
        mod_clean = redactar_sensible(modulo or self._modulo_activo)
        op_clean = redactar_sensible(operacion or "operacion")
        det_clean = redactar_sensible(detalle)[:240]
        with self._lock:
            if modulo:
                self._modulo_activo = mod_clean
            self._operaciones_activas[op_id] = {
                "id": op_id,
                "modulo": mod_clean,
                "operacion": op_clean,
                "detalle": det_clean,
                "hilo": hilo,
                "inicio_mono": ahora,
            }
        return op_id

    def finalizar_operacion(self, op_id: str, ok: bool = True, detalle: str = ""):
        if not op_id:
            return
        ahora = time.monotonic()
        with self._lock:
            info = self._operaciones_activas.pop(op_id, None)
        if not info:
            return
        dur = round(max(0.0, ahora - info["inicio_mono"]), 3)
        if not ok or dur > 3.0:
            det_extra = redactar_sensible(detalle)[:200] if detalle else info["detalle"]
            estado = "LENTA" if ok else "ERROR"
            self._logger.warning(
                "OP_%s modulo=%s op=%s hilo=%s duracion=%.3fs detalle=%s",
                estado,
                info["modulo"],
                info["operacion"],
                info["hilo"],
                dur,
                det_extra,
            )

    @contextlib.contextmanager
    def rastrear_operacion(self, modulo: str, operacion: str, detalle: str = ""):
        op_id = self.iniciar_operacion(modulo, operacion, detalle=detalle)
        ok = True
        try:
            yield op_id
        except Exception as exc:
            ok = False
            self.finalizar_operacion(op_id, ok=False, detalle=str(exc))
            raise
        else:
            self.finalizar_operacion(op_id, ok=True, detalle=detalle)

    def obtener_metricas_proceso(self) -> Dict[str, Any]:
        base = _metricas_windows() if sys.platform.startswith("win") else _metricas_posix()
        base["hilos_activos"] = threading.active_count()
        base["pid"] = os.getpid()
        return base

    def registrar_evento(self, nivel: str, modulo: str, mensaje: str):
        msg = redactar_sensible(mensaje)
        mod = redactar_sensible(modulo or self.obtener_modulo_activo())
        line = f"modulo={mod} | {msg}"
        niv = str(nivel or "INFO").upper()
        if niv == "ERROR":
            self._logger.error(line)
        elif niv == "WARNING":
            self._logger.warning(line)
        else:
            self._logger.info(line)

    def capturar_estado_diagnostico(self, motivo: str = "DIAGNOSTICO", loggear: bool = True) -> Dict[str, Any]:
        ahora = time.monotonic()
        with self._lock:
            modulo = self._modulo_activo
            ops = []
            for op in self._operaciones_activas.values():
                ops.append(
                    {
                        "id": op["id"],
                        "modulo": op["modulo"],
                        "operacion": op["operacion"],
                        "detalle": op["detalle"],
                        "hilo": op["hilo"],
                        "duracion_seg": round(max(0.0, ahora - op["inicio_mono"]), 2),
                    }
                )

        metricas = self.obtener_metricas_proceso()

        red_info: Dict[str, Any] = {"servidor_disponible": None, "base_url": ""}
        api_mod = sys.modules.get("client.api_client") or sys.modules.get("api_client")
        if api_mod is not None and hasattr(api_mod, "api"):
            api_obj = getattr(api_mod, "api", None)
            if api_obj is not None:
                red_info["servidor_disponible"] = getattr(api_obj, "servidor_disponible", None)
                red_info["base_url"] = redactar_sensible(getattr(api_obj, "base_url", ""))

        # Trazas de pila actuales de todos los hilos activos
        frames = sys._current_frames()
        hilos_map = {t.ident: t.name for t in threading.enumerate()}
        trazas_hilos: Dict[str, str] = {}
        for tid, frame in frames.items():
            nombre_h = hilos_map.get(tid, f"Thread-{tid}")
            pila = "".join(traceback.format_stack(frame)[-8:])
            trazas_hilos[nombre_h] = redactar_sensible(pila)

        snapshot = {
            "motivo": redactar_sensible(motivo),
            "modulo_activo": modulo,
            "operaciones_en_curso": ops,
            "metricas": metricas,
            "red": red_info,
            "trazas_hilos": trazas_hilos,
        }

        if loggear:
            resumen_ops = (
                "; ".join(
                    f"{o['operacion']}({o['hilo']}, {o['duracion_seg']}s)" for o in ops
                )
                or "ninguna"
            )
            hilos_texto = "\n".join(
                f"  --- Hilo {nom} ---\n{pila.rstrip()}" for nom, pila in trazas_hilos.items()
            )
            self._logger.warning(
                "SNAPSHOT motivo=%s modulo=%s rss_mb=%.2f cpu_s=%.3f hilos=%d srv_ok=%s url=%s ops_activas=[%s]\n%s",
                snapshot["motivo"],
                modulo,
                metricas["rss_mb"],
                metricas["cpu_seg"],
                metricas["hilos_activos"],
                red_info["servidor_disponible"],
                red_info["base_url"],
                resumen_ops,
                hilos_texto,
            )
            for h in self._logger.handlers:
                try:
                    h.flush()
                except Exception:
                    pass
        return snapshot

    def registrar_watchdog(self, wd: "WatchdogUI"):
        with self._lock:
            if wd not in self._watchdogs:
                self._watchdogs.append(wd)

    def detener_watchdogs(self):
        with self._lock:
            lista = list(self._watchdogs)
            self._watchdogs.clear()
        for wd in lista:
            try:
                wd.detener()
            except Exception:
                pass


monitor_estabilidad = EstabilidadMonitor()


class WatchdogUI:
    """
    Detecta congelamientos del hilo principal de Tkinter.
    El hilo principal actualiza un latido periódico vía `after(...)`;
    un hilo secundario liviano vigila con Event.wait() y captura trazas si la UI deja de responder.
    """

    def __init__(self, intervalo_latido_ms: int = 1000, umbral_bloqueo_seg: float = 6.0, cooldown_log_seg: float = 15.0):
        self._intervalo_ms = max(250, int(intervalo_latido_ms))
        self._umbral_bloqueo = max(1.0, float(umbral_bloqueo_seg))
        self._cooldown_log = max(2.0, float(cooldown_log_seg))
        self._root = None
        self._after_id = None
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ultimo_latido = time.monotonic()
        self._ultimo_reporte = 0.0
        self._activo = False

    def iniciar(self, root_widget):
        if root_widget is None:
            return
        self.detener()
        self._root = root_widget
        self._stop_event.clear()
        self._ultimo_latido = time.monotonic()
        self._activo = True
        monitor_estabilidad.registrar_watchdog(self)

        def _latido():
            if not self._activo or self._stop_event.is_set():
                return
            w = self._root
            if w is None:
                return
            try:
                if not w.winfo_exists():
                    self.detener()
                    return
                self._ultimo_latido = time.monotonic()
                self._after_id = w.after(self._intervalo_ms, _latido)
            except Exception:
                self.detener()

        try:
            self._after_id = root_widget.after(self._intervalo_ms, _latido)
            root_widget.bind(
                "<Destroy>",
                lambda e, rw=root_widget: self.detener() if getattr(e, "widget", None) is rw else None,
                add="+",
            )
        except Exception:
            self._activo = False
            return

        def _vigilante():
            espera = min(2.0, max(0.3, self._umbral_bloqueo / 3.0))
            while not self._stop_event.wait(espera):
                if not self._activo:
                    break
                retraso = time.monotonic() - self._ultimo_latido
                if retraso >= self._umbral_bloqueo:
                    ahora = time.monotonic()
                    if (ahora - self._ultimo_reporte) >= self._cooldown_log:
                        self._ultimo_reporte = ahora
                        try:
                            monitor_estabilidad.capturar_estado_diagnostico(
                                motivo=f"BLOQUEO_UI_DETECTADO({retraso:.1f}s)"
                            )
                        except Exception:
                            pass

        self._thread = threading.Thread(target=_vigilante, daemon=True, name="VmPOS-UIWatchdog")
        self._thread.start()

    def detener(self):
        self._activo = False
        self._stop_event.set()
        w = self._root
        aid = self._after_id
        self._after_id = None
        self._root = None
        if w is not None and aid is not None and threading.current_thread() is threading.main_thread():
            try:
                if w.winfo_exists():
                    w.after_cancel(aid)
            except Exception:
                pass
        t = self._thread
        self._thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            try:
                t.join(timeout=0.3)
            except Exception:
                pass


class UIQueueDispatcher:
    """
    Cola thread-safe de callbacks para ejecutar actualizaciones en el hilo principal de Tkinter.
    Los hilos secundarios nunca llaman a `winfo_exists()` ni `after()`: solo invocan `.publicar(fn)`.
    """

    def __init__(self, widget, intervalo_ms: int = 40):
        self._widget = widget
        self._intervalo_ms = max(15, int(intervalo_ms))
        self._cola: queue.Queue = queue.Queue()
        self._activo = True
        self._after_id = None
        self._programar()

    def _programar(self):
        if not self._activo or self._widget is None:
            return
        try:
            if not self._widget.winfo_exists():
                self.detener()
                return
            self._after_id = self._widget.after(self._intervalo_ms, self._drenar)
        except Exception:
            self._activo = False

    def _drenar(self):
        self._after_id = None
        if not self._activo or self._widget is None:
            return
        try:
            if not self._widget.winfo_exists():
                self.detener()
                return
        except Exception:
            self.detener()
            return

        procesados = 0
        while procesados < 50:
            try:
                fn, args, kwargs = self._cola.get_nowait()
            except queue.Empty:
                break
            procesados += 1
            try:
                if self._widget is not None and self._widget.winfo_exists():
                    fn(*args, **kwargs)
            except Exception:
                pass

        if self._activo:
            self._programar()

    def publicar(self, fn: Callable[..., Any], *args, **kwargs):
        """Encola una función para ejecutarse en el hilo principal de Tkinter."""
        if not self._activo or not callable(fn):
            return
        try:
            self._cola.put_nowait((fn, args, kwargs))
        except Exception:
            pass

    def detener(self):
        """Detiene el drenaje y cancela el temporizador pendiente."""
        self._activo = False
        w = self._widget
        aid = self._after_id
        self._after_id = None
        self._widget = None
        if w is not None and aid is not None and threading.current_thread() is threading.main_thread():
            try:
                if w.winfo_exists():
                    w.after_cancel(aid)
            except Exception:
                pass
        while not self._cola.empty():
            try:
                self._cola.get_nowait()
            except queue.Empty:
                break


sys.modules.setdefault("diagnostico_estabilidad", sys.modules[__name__])
sys.modules.setdefault("interface.diagnostico_estabilidad", sys.modules[__name__])
