#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sistema Centralizado de Notificaciones, Traducción al Cliente y Registro Técnico - VmPOS
Archivo: interface/notificaciones.py

Separa estrictamente dos niveles:
  - Nivel 1 (Usuario / Cliente): Mensajes visuales modernos, claros, concisos y sin
    rutas, excepciones ni detalles técnicos internos.
  - Nivel 2 (Registro técnico): Logs rotativos con excepción original, traza, archivo,
    función, línea, fecha/hora, módulo, operación y código de referencia (ERR-...),
    con redacción automática de datos sensibles (contraseñas, tokens, PINs, claves).
"""

import inspect
import logging
import os
import re
import sys
import threading
import traceback
import uuid
from datetime import datetime
from logging.handlers import RotatingFileHandler

try:
    import tkinter as tk
    from tkinter import messagebox as _tk_messagebox
except (ImportError, ModuleNotFoundError):
    tk = None
    _tk_messagebox = None

# Garantizar instancia única compartida entre `notificaciones` e `interface.notificaciones`
if __name__ in ("notificaciones", "interface.notificaciones") and __name__ in sys.modules:
    sys.modules["notificaciones"] = sys.modules[__name__]
    sys.modules["interface.notificaciones"] = sys.modules[__name__]

try:
    from interface.config import LOGS_DIR as _DEFAULT_LOGS_DIR
except ImportError:
    try:
        from config import LOGS_DIR as _DEFAULT_LOGS_DIR
    except ImportError:
        _DEFAULT_LOGS_DIR = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs"
        )

try:
    from interface.theme_manager import (
        FONT_FAMILY,
        calcular_color_texto_optimo,
        crear_boton,
        theme_mgr,
    )
except ImportError:
    try:
        from theme_manager import (
            FONT_FAMILY,
            calcular_color_texto_optimo,
            crear_boton,
            theme_mgr,
        )
    except ImportError:
        FONT_FAMILY = "Helvetica Neue" if sys.platform == "darwin" else "Segoe UI"
        theme_mgr = None
        crear_boton = None
        calcular_color_texto_optimo = None


# =============================================================================
# NIVEL 2: REGISTRO TÉCNICO ROTATIVO Y REDACCIÓN DE DATOS SENSIBLES
# =============================================================================

_PATRONES_SENSIBLES = [
    # Bearer JWT / Authorization headers
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-_\.=]{8,}"), r"\1[TOKEN_REDACTADO]"),
    (
        re.compile(r"(?i)(authorization\s*[:=]\s*['\"]?)([^\s'\",;}]+)"),
        r"\1[REDACTADO]",
    ),
    # Hashes bcrypt ($2a$, $2b$, $2y$)
    (re.compile(r"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{20,}"), "[HASH_REDACTADO]"),
    # Pares clave-valor sensibles (JSON, repr, query, kwargs)
    (
        re.compile(
            r"(?i)(['\"]?(?:password|password_hash|pass|pwd|clave|contrasena|contraseña|"
            r"pin|secret|secret_key|api_key|private_key|access_token|refresh_token|token)"
            r"['\"]?\s*[:=]\s*['\"]?)([^'\",\s\}\)\]]+)"
        ),
        r"\1[REDACTADO]",
    ),
]


def obtener_ruta_log_tecnico() -> str:
    """Devuelve la ruta actual del archivo rotativo de logs técnicos."""
    logs_dir = os.environ.get("VMPOS_LOGS_DIR") or _DEFAULT_LOGS_DIR
    os.makedirs(logs_dir, exist_ok=True)
    return os.path.join(logs_dir, "vmpos_tecnico.log")


def redactar_datos_sensibles(texto) -> str:
    """Enmascara contraseñas, tokens, PINs, claves privadas y hashes bcrypt."""
    if texto is None:
        return ""
    res = str(texto)
    for patron, reemplazo in _PATRONES_SENSIBLES:
        res = patron.sub(reemplazo, res)
    return res


def _obtener_logger_tecnico():
    """Configura o actualiza el RotatingFileHandler hacia la ruta vigente."""
    ruta_log = os.path.abspath(obtener_ruta_log_tecnico())
    logger = logging.getLogger("vmpos.tecnico")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    # Reutilizar si ya apunta exactamente al mismo archivo
    for h in list(logger.handlers):
        if isinstance(h, RotatingFileHandler):
            if os.path.abspath(getattr(h, "baseFilename", "")) == ruta_log:
                return logger
            try:
                h.close()
            except Exception:
                pass
            logger.removeHandler(h)

    try:
        handler = RotatingFileHandler(
            ruta_log,
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        formatter = logging.Formatter("%(message)s")
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    except Exception:
        pass
    return logger


def _capturar_origen_llamada():
    """Obtiene archivo, función y línea del código llamador externo a notificaciones.py."""
    try:
        este_archivo = os.path.abspath(__file__)
        for frame_info in inspect.stack():
            f_path = os.path.abspath(frame_info.filename or "")
            if f_path == este_archivo:
                continue
            if "unittest" in f_path and frame_info.function.startswith("_"):
                continue
            return (
                os.path.basename(f_path) or "desconocido",
                frame_info.function or "<modulo>",
                int(frame_info.lineno or 0),
            )
    except Exception:
        pass
    return ("desconocido", "<modulo>", 0)


def registrar_evento_tecnico(
    modulo: str = "",
    operacion: str = "",
    mensaje: str = "",
    error=None,
    status_code=None,
    detalles_extra=None,
    nivel: str = "ERROR",
) -> str:
    """
    Registra un evento o falla técnica en el log rotativo y retorna un identificador
    de referencia único (`ERR-YYYYMMDD-XXXXXX` o `WRN-YYYYMMDD-XXXXXX`).
    """
    prefijo = "WRN" if str(nivel).upper().startswith("W") else "ERR"
    fecha_hoy = datetime.now().strftime("%Y%m%d")
    hora_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ref_id = f"{prefijo}-{fecha_hoy}-{uuid.uuid4().hex[:6].upper()}"

    archivo, funcion, linea = _capturar_origen_llamada()
    modulo_limpio = (modulo or "").strip() or os.path.splitext(archivo)[0]
    operacion_limpia = (operacion or "").strip() or funcion

    exc_tipo = ""
    exc_texto = ""
    traza = ""
    if isinstance(error, BaseException):
        exc_tipo = type(error).__name__
        exc_texto = str(error)
        try:
            traza = "".join(
                traceback.format_exception(type(error), error, error.__traceback__)
            ).strip()
        except Exception:
            traza = ""
    elif error is not None:
        exc_texto = str(error)

    if not traza:
        try:
            tb_act = traceback.format_exc()
            if tb_act and "NoneType: None" not in tb_act:
                traza = tb_act.strip()
        except Exception:
            pass

    lineas_log = [
        f"[{hora_iso}] [{str(nivel).upper()}] ref={ref_id} modulo={modulo_limpio} "
        f"operacion={operacion_limpia} origen={archivo}:{funcion}:{linea}"
        + (f" http_status={status_code}" if status_code is not None else ""),
        f"  mensaje_crudo: {redactar_datos_sensibles(mensaje)}",
    ]
    if exc_tipo or exc_texto:
        lineas_log.append(
            f"  excepcion: {exc_tipo}: {redactar_datos_sensibles(exc_texto)}"
            if exc_tipo
            else f"  excepcion: {redactar_datos_sensibles(exc_texto)}"
        )
    if detalles_extra is not None:
        lineas_log.append(f"  detalles: {redactar_datos_sensibles(detalles_extra)}")
    if traza:
        lineas_log.append(f"  traceback:\n{redactar_datos_sensibles(traza)}")

    try:
        logger = _obtener_logger_tecnico()
        lvl = logging.WARNING if prefijo == "WRN" else logging.ERROR
        logger.log(lvl, "\n".join(lineas_log))
    except Exception:
        pass

    return ref_id


# =============================================================================
# NIVEL 1: DETECCIÓN TÉCNICA, SANITIZACIÓN Y TRADUCCIÓN AL IDIOMA DEL CLIENTE
# =============================================================================

_ARCHIVOS_INTERNOS = (
    "business_config.json",
    "printer_config.json",
    "network_config.json",
    "theme_config.json",
    "cajon_pin.json",
    "ventas.db",
    "vmpos_server.db",
    "usuarios.db",
)

_PATRONES_EXCEPCIONES_PYTHON = (
    "filenotfounderror",
    "permissionerror",
    "attributeerror",
    "nameerror",
    "typeerror",
    "valueerror",
    "keyerror",
    "indexerror",
    "zerodivisionerror",
    "unboundlocalerror",
    "runtimeerror",
    "syntaxerror",
    "importerror",
    "modulenotfounderror",
    "oserror",
    "ioerror",
    "operationalerror",
    "integrityerror",
    "programmingerror",
    "jsondecodeerror",
    "nonetype",
    "is not defined",
    "has no attribute",
    "cannot import",
    "traceback (most recent call last)",
    "traceback",
)

_PATRONES_SQL_O_HTTP = (
    "sqlite3",
    "sqlalchemy",
    "aiosqlite",
    "asyncpg",
    "no such table",
    "no such column",
    "not null constraint",
    "unique constraint",
    "foreign key constraint",
    "database is locked",
    "internal server error",
    "http 500",
    "http 404",
    "status_code",
    "<html",
    "<!doctype",
)

_PATRONES_RED = (
    "connecterror",
    "connecttimeout",
    "readtimeout",
    "writetimeout",
    "timeoutexception",
    "remoteprotocolerror",
    "connectionrefused",
    "connectionreset",
    "connection aborted",
    "failed to establish",
    "max retries exceeded",
    "all connection attempts failed",
    "network is unreachable",
    "name or service not known",
    "nodename nor servname",
    "winerror",
    "[errno 61]",
    "[errno 111]",
    "[errno 110]",
    "[errno 60]",
    "[errno 54]",
    "[errno 104]",
    "[errno 8]",
    "[errno -2]",
    "[errno -3]",
    "errno 10061",
    "errno 10060",
    "errno 10054",
    "timed out",
    "sin conexión",
    "sin conexion",
    "sin respuesta del servidor",
    "servidor central no responde",
    "servidor no responde",
)

_PATRONES_IMPRESORA = (
    "no se encontró impresora",
    "no se encontro impresora",
    "impresora no detectada",
    "impresora física no detectada",
    "impresora fisica no detectada",
    "usb.core",
    "usberror",
    "no such device",
    "escpos",
    "win32raw",
    "openprinter",
    "no hay impresora",
    "cajón monedero",
    "rj11",
)

_RE_RUTA_UNIX = re.compile(
    r"(?:/Users|/home|/var|/tmp|/opt|/etc|/Library|/Applications|/private)(?:/[^\s,;:'\"\)\]]+)+"
)
_RE_RUTA_WIN = re.compile(r"[A-Za-z]:\\(?:[^\\\s,;:'\"\)\]]+\\?)+")
_RE_URL = re.compile(r"https?://[^\s,;'\")]+")
_RE_ARCHIVOS_CONF = re.compile(
    r"(?i)\b(?:config[/\\])?(?:"
    + "|".join(re.escape(f) for f in _ARCHIVOS_INTERNOS)
    + r")\b"
)
_RE_EMOJIS_TITULO = re.compile(
    r"^[\s✅❌⚠️ℹ️🖨️💾🎨🔄🧾💸👤🛡️⚡📂🗑️🔌🔍📊💰✨🚫🔒]+\s*"
)


def limpiar_titulo_usuario(titulo: str, defecto: str = "Información") -> str:
    """Elimina emojis iniciales redundantes para mantener una cabecera elegante."""
    limpio = _RE_EMOJIS_TITULO.sub("", str(titulo or "")).strip()
    return limpio or defecto


def contiene_jerga_tecnica(texto: str) -> bool:
    """Indica si un texto contiene excepciones, rutas internas, SQL o códigos HTTP técnicos."""
    if not texto:
        return False
    s = str(texto)
    s_low = s.lower()

    if _RE_RUTA_UNIX.search(s) or _RE_RUTA_WIN.search(s) or _RE_URL.search(s):
        return True
    if _RE_ARCHIVOS_CONF.search(s):
        return True
    if any(p in s_low for p in _PATRONES_EXCEPCIONES_PYTHON):
        return True
    if any(p in s_low for p in _PATRONES_SQL_O_HTTP):
        return True
    if any(p in s_low for p in _PATRONES_RED):
        return True
    if re.search(r"\b(select|insert into|update\s+\w+\s+set|delete from|alter table|pragma)\b", s_low):
        return True
    if re.search(r"\b[A-Za-z]+Error\s*:", s) or re.search(r"\b[A-Za-z]+Exception\s*:", s):
        return True
    return False


def sanitizar_mensaje_usuario(texto: str, permitir_saltos: bool = True) -> str:
    """
    Limpia rutas absolutas, archivos internos de configuración, URLs y etiquetas
    técnicas sin alterar datos comerciales útiles del usuario.
    """
    if texto is None:
        return ""
    s = str(texto).strip()
    if not s:
        return ""

    # Eliminar URLs y paréntesis vacíos resultantes
    s = _RE_URL.sub("", s)
    # Reemplazar rutas del SO por referencia neutra sin ruta
    s = _RE_RUTA_UNIX.sub("el archivo seleccionado", s)
    s = _RE_RUTA_WIN.sub("el archivo seleccionado", s)
    # Eliminar menciones explícitas a archivos internos JSON/DB
    s = _RE_ARCHIVOS_CONF.sub("la configuración del sistema", s)

    # Limpiar líneas que quedaron solo con viñetas vacías o "Negocio: el archivo..."
    lineas_limpias = []
    for linea in s.splitlines():
        l = linea.strip()
        l = re.sub(r"\(\s*\)", "", l).strip()
        l = re.sub(r"en\s+la configuración del sistema", "en el sistema", l, flags=re.IGNORECASE)
        l = re.sub(r"en\s+el archivo seleccionado", "en el equipo", l, flags=re.IGNORECASE)
        if not l or l in ("•", "-", ":", "• Negocio:", "• Impresora:"):
            continue
        if re.match(r"^[•\-]\s*(Negocio|Impresora)\s*:\s*la configuración del sistema\.?$", l, flags=re.IGNORECASE):
            continue
        lineas_limpias.append(l)

    if permitir_saltos:
        res = "\n".join(lineas_limpias)
    else:
        res = " ".join(lineas_limpias)
    res = re.sub(r" {2,}", " ", res).strip()
    return res


def _extraer_detalle_crudo(error_raw, status_code=None):
    """Extrae `(status_code, raw_detail)` desde HTTP response, dict, Exception o str."""
    if error_raw is not None and hasattr(error_raw, "status_code") and (
        hasattr(error_raw, "json") or hasattr(error_raw, "text")
    ):
        if status_code is None:
            status_code = getattr(error_raw, "status_code", None)
        extraido = None
        try:
            data = error_raw.json()
            if isinstance(data, dict):
                extraido = data.get("detail") or data.get("message")
            elif data is not None:
                extraido = data
        except Exception:
            pass
        if extraido is None:
            extraido = getattr(error_raw, "text", None)
        return status_code, extraido

    if isinstance(error_raw, dict):
        return status_code, error_raw.get("detail") or error_raw.get("message") or str(error_raw)

    return status_code, error_raw


def _formatear_validacion_pydantic(errores_lista: list) -> str:
    """Convierte listas 422 de FastAPI/Pydantic en una indicación legible para el cliente."""
    campos_amigables = {
        "cliente_id": "cliente",
        "cliente_documento": "documento del cliente",
        "pagos": "formas de pago",
        "monto": "monto del pago",
        "detalles": "productos o servicios",
        "cantidad": "cantidad",
        "precio_vendido": "precio",
        "precio_original": "precio",
        "precio_venta": "precio de venta",
        "precio_costo": "costo",
        "total": "total",
        "metodo_pago_principal": "método de pago",
        "nombre": "nombre",
        "codigo": "código",
        "usuario": "usuario",
        "password": "contraseña",
        "fecha": "fecha",
        "hora": "hora",
        "stock": "existencias",
    }
    nombres = []
    for err_item in errores_lista:
        if isinstance(err_item, dict):
            loc = err_item.get("loc") or ()
            for part in reversed(loc):
                p_str = str(part)
                if p_str not in ("body", "query") and not p_str.isdigit():
                    nombres.append(campos_amigables.get(p_str, p_str.replace("_", " ")))
                    break
    if nombres:
        unicos = list(dict.fromkeys(nombres))
        return f"Revisa los datos de {', '.join(unicos[:3])}: falta información o hay un valor inválido."
    return "Falta un dato obligatorio o hay un valor inválido. Verifica los campos e inténtalo nuevamente."


def _titulo_defecto_por_contexto(contexto: str) -> str:
    c = (contexto or "").lower()
    if "venta" in c or "orden" in c:
        return "No se pudo completar la venta"
    if "config" in c:
        return "No pudimos guardar los cambios"
    if "impres" in c or "cajon" in c or "cajón" in c:
        return "Problema con la impresora"
    if "caja" in c:
        return "No se pudo completar la operación de caja"
    if "nomina" in c or "nómina" in c:
        return "No se pudo completar el pago de nómina"
    if "proveedor" in c:
        return "No se pudo completar la operación con el proveedor"
    if "inventario" in c or "producto" in c or "stock" in c or "compra" in c:
        return "No se pudo guardar en inventario"
    if "cliente" in c or "abono" in c or "fiado" in c:
        return "No se pudo completar la gestión del cliente"
    if "backup" in c or "respaldo" in c or "restaur" in c:
        return "No se pudo completar el respaldo"
    if "red" in c or "sincron" in c or "conexion" in c:
        return "Problema de conexión"
    return "No pudimos completar la operación"


def traducir_error_usuario(
    error_raw,
    contexto: str = "",
    status_code=None,
    sugerencia: str = "",
) -> tuple:
    """
    Convierte cualquier error técnico, HTTP o excepción en `(titulo, mensaje, instruccion)`
    orientado al usuario final del negocio.
    """
    status_code, detalle = _extraer_detalle_crudo(error_raw, status_code=status_code)
    titulo_def = _titulo_defecto_por_contexto(contexto)

    if isinstance(detalle, list):
        return (
            "Revisa los datos ingresados",
            _formatear_validacion_pydantic(detalle),
            sugerencia or "Verifica que los valores estén completos y en el formato correcto.",
        )

    texto_orig = "" if detalle is None else str(detalle).strip()
    texto_low = texto_orig.lower()

    # 0. Impresora / Cajón monedero / Hardware USB (prioritario para evitar solape con errnos)
    if "impres" in (contexto or "").lower() or any(p in texto_low for p in _PATRONES_IMPRESORA):
        if any(
            p in texto_low
            for p in (
                "no detectada",
                "no se encontró",
                "no se encontro",
                "usb",
                "no such device",
                "win32raw",
                "escpos",
                "openprinter",
                "no disponible",
                "apagada",
                "desconect",
            )
        ):
            return (
                "No encontramos la impresora",
                "No fue posible comunicarse con la impresora seleccionada.",
                sugerencia or "Verifica que esté encendida, con papel y correctamente conectada al equipo.",
            )

    # 1. Problemas de conexión / red / sincronización
    if (
        isinstance(error_raw, (ConnectionError, TimeoutError))
        or status_code in (502, 503, 504)
        or any(p in texto_low for p in _PATRONES_RED)
    ):
        return (
            "No hay conexión con el servidor",
            "No hay conexión con el equipo principal; en este momento no podemos sincronizar la información.",
            sugerencia
            or "Revisa tu conexión de red y verifica que el equipo principal esté encendido, luego inténtalo nuevamente.",
        )

    # 2. Sesión vencida (401)
    patrones_401 = (
        "not authenticated",
        "could not validate credentials",
        "signature has expired",
        "token expirado",
        "invalid token",
    )
    if status_code == 401 or any(p in texto_low for p in patrones_401):
        return (
            "Tu sesión ha vencido",
            "Por seguridad debes iniciar sesión nuevamente para continuar.",
            sugerencia or "Cierra sesión y vuelve a ingresar con tu usuario y contraseña.",
        )

    # 3. Permisos (403)
    if status_code == 403 or "forbidden" in texto_low or "not enough permissions" in texto_low:
        msg_403 = sanitizar_mensaje_usuario(texto_orig)
        if not msg_403 or contiene_jerga_tecnica(msg_403) or msg_403.lower() in (
            "forbidden",
            "not enough permissions",
        ):
            msg_403 = "No tienes permiso para realizar esta acción."
        return (
            "Permiso insuficiente",
            msg_403,
            sugerencia or "Solicita autorización a un administrador si necesitas realizar esta operación.",
        )

    # 4. Base de datos / SQLite / SQLAlchemy
    if any(
        p in texto_low
        for p in (
            "database is locked",
            "sqlite3",
            "sqlalchemy",
            "aiosqlite",
            "asyncpg",
            "operationalerror",
            "integrityerror",
            "programmingerror",
            "no such table",
            "no such column",
            "not null constraint",
            "unique constraint",
            "foreign key constraint",
        )
    ):
        if "locked" in texto_low or "busy" in texto_low:
            return (
                "Información temporalmente ocupada",
                "Otro equipo está guardando datos en este mismo instante.",
                sugerencia or "Espera unos segundos e inténtalo nuevamente.",
            )
        return (
            "No pudimos guardar la información",
            "Ocurrió un inconveniente temporal con la base de datos y la operación no se completó.",
            sugerencia or "Inténtalo nuevamente. Si el problema persiste, avisa al administrador.",
        )

    # 5. Archivos y permisos del sistema operativo
    if isinstance(error_raw, (FileNotFoundError, PermissionError, OSError)) or any(
        p in texto_low
        for p in ("filenotfounderror", "permissionerror", "errno", "no such file or directory")
    ):
        return (
            "No pudimos guardar los cambios",
            "No fue posible acceder al archivo necesario en este equipo.",
            sugerencia or "Verifica los datos e inténtalo nuevamente.",
        )

    # 7. Recurso no encontrado genérico en inglés (404) o errores internos Python / HTML / HTTP 5xx
    if status_code == 404 and (
        not texto_orig or texto_low in ("not found", "404 not found", "http 404", "detail not found")
    ):
        return (
            "Información no encontrada",
            "No encontramos el registro o dato solicitado.",
            sugerencia or "Verifica la selección e inténtalo nuevamente.",
        )

    if (
        (status_code is not None and status_code >= 500)
        or any(p in texto_low for p in _PATRONES_EXCEPCIONES_PYTHON)
        or any(p in texto_low for p in _PATRONES_SQL_O_HTTP)
    ):
        return (
            titulo_def,
            "Ocurrió un problema interno en el sistema y la operación no se realizó.",
            sugerencia or "Verifica los datos e inténtalo nuevamente. Si persiste, avisa al administrador.",
        )

    # 8. Mensajes de negocio concretos (conservar detalle útil del negocio)
    limpio = sanitizar_mensaje_usuario(texto_orig)
    if not limpio or limpio.lower() in (
        "error desconocido",
        "unknown error",
        "none",
        "error",
        "internal server error",
    ):
        return (
            titulo_def,
            "Ocurrió un problema al procesar la solicitud y no se guardaron cambios.",
            sugerencia or "Verifica los datos e inténtalo nuevamente.",
        )

    # Detectar casos semánticos específicos conservando montos/productos reales
    if "saldo insuficiente" in texto_low or "dinero insuficiente" in texto_low or "fondos insuficientes" in texto_low:
        return (
            "Dinero insuficiente",
            limpio,
            sugerencia or "Selecciona otra fuente de dinero o revisa el saldo disponible.",
        )
    if "stock insuficiente" in texto_low or "existencias insuficientes" in texto_low:
        return (
            "Stock insuficiente",
            limpio,
            sugerencia or "Revisa las existencias disponibles antes de continuar.",
        )
    if "límite de crédito" in texto_low or "limite de credito" in texto_low:
        return (
            "Límite de crédito superado",
            limpio,
            sugerencia or "Reduce el monto fiado o solicita autorización de un administrador.",
        )
    if "caja se encuentra cerrada" in texto_low or "caja cerrada" in texto_low:
        return (
            "La caja está cerrada",
            limpio,
            sugerencia or "Abre un turno de caja para poder continuar.",
        )

    return titulo_def, limpio, sugerencia


# =============================================================================
# COMPONENTE VISUAL UNIFICADO (DIÁLOGO MODERNO COMPATIBLE CON CLARO / OSCURO)
# =============================================================================

def _tokens_seguros():
    if theme_mgr is not None:
        try:
            return theme_mgr.get_tokens(), theme_mgr.es_oscuro()
        except Exception:
            pass
    return (
        {
            "bg_app": "#F8FAFC",
            "bg_surface": "#FFFFFF",
            "bg_surface_alt": "#F1F5F9",
            "text_main": "#0F172A",
            "text_secondary": "#334155",
            "text_muted": "#64748B",
            "border_subtle": "#E2E8F0",
            "btn_primary_bg": "#DB2777",
            "btn_primary_fg": "#FFFFFF",
            "btn_success_bg": "#047857",
            "btn_danger_bg": "#DC2626",
            "btn_warning_bg": "#D97706",
            "btn_info_bg": "#0369A1",
            "btn_secondary_bg": "#475569",
        },
        False,
    )


def _display_disponible(parent=None) -> bool:
    if tk is None:
        return False
    if os.environ.get("VMPOS_HEADLESS_NOTIFICATIONS", "").strip().lower() in ("1", "true", "yes"):
        return False
    if parent is not None and hasattr(parent, "winfo_exists"):
        try:
            return bool(parent.winfo_exists())
        except Exception:
            return False
    try:
        return getattr(tk, "_default_root", None) is not None
    except Exception:
        return False


# Registro global de diálogos activos para evitar ventanas emergentes duplicadas
_DIALOGOS_ACTIVOS = {}


def _es_ventana_visible(w) -> bool:
    """Retorna True si el widget pertenece a una ventana Tk/Toplevel existente y no oculta/minimizada."""
    if w is None or tk is None:
        return False
    try:
        if not bool(w.winfo_exists()):
            return False
        top = w.winfo_toplevel()
        if not bool(top.winfo_exists()):
            return False
        est = str(top.state() or "").lower()
        return est not in ("withdrawn", "iconic")
    except Exception:
        return False


def _buscar_ventana_visible_activa():
    """
    Busca una ventana visible en pantalla para usarla como padre seguro de notificaciones.
    Nunca devuelve una ventana oculta (withdrawn) ni minimizada (iconic).
    """
    if tk is None:
        return None
    root = getattr(tk, "_default_root", None)
    if root is None:
        return None
    try:
        if not root.winfo_exists():
            return None
    except Exception:
        return None

    activos_set = set(_DIALOGOS_ACTIVOS.values())

    # 1. Ventana enfocada actualmente si está visible y no es un diálogo de notificación
    for getter_name in ("focus_displayof", "focus_get"):
        try:
            foc = getattr(root, getter_name)()
            if foc is not None and foc.winfo_exists():
                top = foc.winfo_toplevel()
                if top not in activos_set and _es_ventana_visible(top):
                    return top
        except Exception:
            pass

    # 2. Toplevels hijos visibles (orden inverso: el más reciente/superior primero)
    try:
        for ch in reversed(root.winfo_children()):
            if isinstance(ch, tk.Toplevel) and ch not in activos_set and _es_ventana_visible(ch):
                return ch
    except Exception:
        pass

    # 3. Root principal solo si está visible (nunca si tiene withdraw())
    if _es_ventana_visible(root):
        return root
    return None


def hay_dialogo_activo(firma) -> bool:
    """Indica si ya existe una ventana emergente viva con la misma firma."""
    w = _DIALOGOS_ACTIVOS.get(firma)
    if w is None:
        return False
    try:
        return bool(w.winfo_exists())
    except Exception:
        _DIALOGOS_ACTIVOS.pop(firma, None)
        return False


class DialogoNotificacion:
    """
    Ventana modal unificada y moderna de VmPOS para mostrar éxito, advertencia,
    error, información o confirmación respetando tema claro/oscuro, macOS y Windows.
    """

    ESTILOS_TIPO = {
        "success": ("btn_success_bg", "#047857", "#ECFDF5", "#064E3B", "✓"),
        "warning": ("btn_warning_bg", "#D97706", "#FFFBEB", "#78350F", "!"),
        "error": ("btn_danger_bg", "#DC2626", "#FEF2F2", "#7F1D1D", "✕"),
        "info": ("btn_info_bg", "#0369A1", "#F0F9FF", "#0C4A6E", "i"),
        "confirm": ("btn_primary_bg", "#DB2777", "#FDF2F8", "#831843", "?"),
    }

    def __init__(
        self,
        parent=None,
        tipo="info",
        titulo="",
        mensaje="",
        instruccion="",
        codigo_referencia="",
        botones=None,
        boton_defecto=None,
    ):
        self.parent = parent
        self.tipo = tipo if tipo in self.ESTILOS_TIPO else "info"
        self.titulo = limpiar_titulo_usuario(titulo or "Información")
        self.mensaje = str(mensaje or "").strip()
        self.instruccion = str(instruccion or "").strip()
        self.codigo_referencia = str(codigo_referencia or "").strip()
        self.botones = botones or [("ok", "Entendido", "primary")]
        self.boton_defecto = boton_defecto or self.botones[-1][0]
        self.resultado = None
        self.win = None

    def _resolver_padre_tk(self):
        if _es_ventana_visible(self.parent):
            try:
                return self.parent.winfo_toplevel()
            except Exception:
                pass
        return _buscar_ventana_visible_activa()

    def mostrar(self):
        if threading.current_thread() is not threading.main_thread():
            registrar_evento_tecnico(
                modulo="notificaciones",
                operacion="mostrar",
                mensaje=f"Diálogo '{self.titulo}' invocado fuera del hilo principal: {self.mensaje}",
                nivel="WARNING",
            )
            return self.boton_defecto

        firma = (self.tipo, self.titulo, self.mensaje)
        win_existente = _DIALOGOS_ACTIVOS.get(firma)
        if win_existente is not None:
            try:
                if win_existente.winfo_exists():
                    win_existente.deiconify()
                    win_existente.lift()
                    win_existente.focus_force()
                    return self.boton_defecto
            except Exception:
                pass
            _DIALOGOS_ACTIVOS.pop(firma, None)

        if not _display_disponible(self.parent):
            # En pruebas sin UI/headless retorna el valor lógico por defecto sin bloquear
            return self.boton_defecto

        padre = self._resolver_padre_tk()
        t, es_oscuro = _tokens_seguros()
        token_key, fallback_color, bg_badge_light, bg_badge_dark, simbolo = self.ESTILOS_TIPO[
            self.tipo
        ]
        accent_color = t.get(token_key, fallback_color)
        badge_bg = bg_badge_dark if es_oscuro else bg_badge_light

        master_tk = padre if padre is not None else getattr(tk, "_default_root", None)
        if master_tk is not None:
            win = tk.Toplevel(master_tk)
        else:
            win = tk.Toplevel()
        self.win = win
        _DIALOGOS_ACTIVOS[firma] = win
        win.title(self.titulo)
        win.configure(bg=t["bg_surface"])
        win.resizable(False, False)

        try:
            win.withdraw()
        except Exception:
            pass

        if padre is not None and _es_ventana_visible(padre):
            try:
                win.transient(padre)
            except Exception:
                pass
        else:
            try:
                win.attributes("-topmost", True)
            except Exception:
                pass

        # Franja superior de acento semántico
        barra = tk.Frame(win, bg=accent_color, height=5)
        barra.pack(fill="x", side="top")

        # Cuerpo principal
        cuerpo = tk.Frame(win, bg=t["bg_surface"], padx=22, pady=18)
        cuerpo.pack(fill="both", expand=True)

        fila_sup = tk.Frame(cuerpo, bg=t["bg_surface"])
        fila_sup.pack(fill="x", anchor="n")

        # Insignia circular vectorial dibujada en Canvas (consistente en macOS/Windows)
        canvas_ico = tk.Canvas(
            fila_sup,
            width=44,
            height=44,
            bg=t["bg_surface"],
            highlightthickness=0,
            bd=0,
        )
        canvas_ico.pack(side="left", anchor="n", padx=(0, 14), pady=(2, 0))
        canvas_ico.create_oval(2, 2, 42, 42, fill=badge_bg, outline=accent_color, width=2)
        canvas_ico.create_text(
            22,
            22,
            text=simbolo,
            fill=accent_color if not es_oscuro else "#FFFFFF",
            font=(FONT_FAMILY, 16, "bold"),
        )

        # Textos principales
        col_txt = tk.Frame(fila_sup, bg=t["bg_surface"])
        col_txt.pack(side="left", fill="both", expand=True)

        tk.Label(
            col_txt,
            text=self.titulo,
            font=(FONT_FAMILY, 13, "bold"),
            fg=t["text_main"],
            bg=t["bg_surface"],
            anchor="w",
            justify="left",
            wraplength=365,
        ).pack(fill="x", anchor="w", pady=(0, 6))

        if self.mensaje:
            tk.Label(
                col_txt,
                text=self.mensaje,
                font=(FONT_FAMILY, 10),
                fg=t["text_secondary"],
                bg=t["bg_surface"],
                anchor="w",
                justify="left",
                wraplength=365,
            ).pack(fill="x", anchor="w")

        # Bloque de recomendación / instrucción si existe
        if self.instruccion:
            caja_inst = tk.Frame(
                cuerpo,
                bg=t["bg_surface_alt"],
                padx=12,
                pady=9,
                highlightthickness=1,
                highlightbackground=t.get("border_subtle", "#E2E8F0"),
            )
            caja_inst.pack(fill="x", pady=(14, 0))
            tk.Label(
                caja_inst,
                text=self.instruccion,
                font=(FONT_FAMILY, 9),
                fg=t["text_secondary"],
                bg=t["bg_surface_alt"],
                anchor="w",
                justify="left",
                wraplength=405,
            ).pack(fill="x", anchor="w")

        # Código de referencia discreto para soporte técnico
        if self.codigo_referencia:
            tk.Label(
                cuerpo,
                text=f"Código de referencia: {self.codigo_referencia}",
                font=(FONT_FAMILY, 8),
                fg=t.get("text_muted", "#64748B"),
                bg=t["bg_surface"],
                anchor="w",
            ).pack(fill="x", pady=(10, 0))

        # Divisor + barra inferior de botones
        tk.Frame(win, bg=t.get("border_subtle", "#E2E8F0"), height=1).pack(fill="x")
        footer = tk.Frame(win, bg=t["bg_surface_alt"], padx=18, pady=12)
        footer.pack(fill="x", side="bottom")

        botones_widgets = []
        cerrado = [False]

        def _elegir(clave):
            if cerrado[0]:
                return "break"
            cerrado[0] = True
            self.resultado = clave
            for bw in botones_widgets:
                try:
                    bw.config(state="disabled")
                except Exception:
                    pass
            try:
                if win.winfo_exists():
                    win.grab_release()
                    win.destroy()
            except Exception:
                pass
            _DIALOGOS_ACTIVOS.pop(firma, None)
            return "break"

        for clave, etiqueta, estilo_btn in self.botones:
            if crear_boton is not None:
                btn = crear_boton(
                    footer,
                    texto=etiqueta,
                    comando=lambda c=clave: _elegir(c),
                    tipo=estilo_btn,
                    tam_fuente=10,
                )
            else:
                btn = tk.Button(
                    footer,
                    text=etiqueta,
                    command=lambda c=clave: _elegir(c),
                    font=(FONT_FAMILY, 10, "bold"),
                    padx=12,
                    pady=6,
                )
            btn.pack(side="right", padx=(8, 0))
            botones_widgets.append(btn)
            if clave == self.boton_defecto:
                try:
                    btn.focus_set()
                except Exception:
                    pass

        win.protocol("WM_DELETE_WINDOW", lambda: _elegir(self.botones[0][0]))
        win.bind("<Escape>", lambda e: _elegir(self.botones[0][0]))
        win.bind("<Return>", lambda e: _elegir(self.boton_defecto))

        prev_grab = None
        try:
            prev_grab = win.grab_current()
        except Exception:
            prev_grab = None

        self._posicionar_y_mostrar(win, padre)
        try:
            if win.winfo_exists():
                win.deiconify()
                win.lift()
                win.focus_force()
                win.grab_set()
        except Exception:
            pass
        try:
            if win.winfo_exists():
                win.wait_window()
        except Exception:
            pass
        finally:
            try:
                if win.winfo_exists():
                    win.grab_release()
            except Exception:
                pass
            if _DIALOGOS_ACTIVOS.get(firma) is win:
                _DIALOGOS_ACTIVOS.pop(firma, None)
            if prev_grab is not None and prev_grab is not win and _es_ventana_visible(prev_grab):
                try:
                    prev_grab.grab_set()
                    prev_grab.lift()
                except Exception:
                    pass
        return self.resultado

    @staticmethod
    def _posicionar_y_mostrar(win, padre):
        try:
            win.update_idletasks()
            req_w = max(440, min(500, win.winfo_reqwidth() + 12))
            req_h = max(175, min(420, win.winfo_reqheight() + 8))
            sw = win.winfo_screenwidth()
            sh = win.winfo_screenheight()

            if padre is not None and padre.winfo_exists():
                px = padre.winfo_rootx()
                py = padre.winfo_rooty()
                pw = padre.winfo_width()
                ph = padre.winfo_height()
                if pw > 100 and ph > 100:
                    pos_x = px + (pw - req_w) // 2
                    pos_y = py + (ph - req_h) // 2
                else:
                    pos_x = (sw - req_w) // 2
                    pos_y = (sh - req_h) // 2
            else:
                pos_x = (sw - req_w) // 2
                pos_y = (sh - req_h) // 2

            pos_x = max(20, min(pos_x, max(20, sw - req_w - 20)))
            pos_y = max(30, min(pos_y, max(30, sh - req_h - 60)))

            win.geometry(f"{req_w}x{req_h}+{pos_x}+{pos_y}")
            win.deiconify()
            win.lift()
            win.focus_force()
        except Exception:
            try:
                win.deiconify()
            except Exception:
                pass


# =============================================================================
# FUNCIONES SEMÁNTICAS PÚBLICAS (API CENTRAL DE NOTIFICACIONES)
# =============================================================================

def mostrar_exito(
    titulo: str,
    mensaje: str,
    instruccion: str = "",
    parent=None,
    boton_texto: str = "Entendido",
) -> None:
    dlg = DialogoNotificacion(
        parent=parent,
        tipo="success",
        titulo=titulo,
        mensaje=sanitizar_mensaje_usuario(mensaje),
        instruccion=sanitizar_mensaje_usuario(instruccion),
        botones=[("ok", boton_texto, "success")],
        boton_defecto="ok",
    )
    dlg.mostrar()


def mostrar_info(
    titulo: str,
    mensaje: str,
    instruccion: str = "",
    parent=None,
    boton_texto: str = "Entendido",
) -> None:
    dlg = DialogoNotificacion(
        parent=parent,
        tipo="info",
        titulo=titulo,
        mensaje=sanitizar_mensaje_usuario(mensaje),
        instruccion=sanitizar_mensaje_usuario(instruccion),
        botones=[("ok", boton_texto, "info")],
        boton_defecto="ok",
    )
    dlg.mostrar()


def mostrar_advertencia(
    titulo: str,
    mensaje: str,
    instruccion: str = "",
    parent=None,
    boton_texto: str = "Entendido",
    registrar_log: bool = False,
    contexto: str = "",
) -> None:
    msg_limpio = sanitizar_mensaje_usuario(mensaje)
    if contiene_jerga_tecnica(str(mensaje)):
        registrar_evento_tecnico(
            modulo=contexto or "ui",
            operacion="advertencia",
            mensaje=str(mensaje),
            nivel="WARNING",
        )
        _, msg_limpio, inst_auto = traducir_error_usuario(mensaje, contexto=contexto)
        if not instruccion:
            instruccion = inst_auto
    elif registrar_log:
        registrar_evento_tecnico(
            modulo=contexto or "ui",
            operacion="advertencia",
            mensaje=str(mensaje),
            nivel="WARNING",
        )

    dlg = DialogoNotificacion(
        parent=parent,
        tipo="warning",
        titulo=titulo,
        mensaje=msg_limpio,
        instruccion=sanitizar_mensaje_usuario(instruccion),
        botones=[("ok", boton_texto, "warning")],
        boton_defecto="ok",
    )
    dlg.mostrar()


def mostrar_error(
    titulo: str = "",
    mensaje: str = "",
    instruccion: str = "",
    parent=None,
    error=None,
    status_code=None,
    contexto: str = "",
    operacion: str = "",
    boton_texto: str = "Entendido",
) -> str:
    """
    Muestra un error amigable al usuario (Nivel 1) y registra los detalles técnicos
    completos en `vmpos_tecnico.log` con código de referencia (Nivel 2) si hay
    excepción o información técnica.
    """
    entrada_raw = error if error is not None else mensaje
    es_tecnico = (
        isinstance(error, BaseException)
        or (status_code is not None and int(status_code) >= 500)
        or contiene_jerga_tecnica(str(mensaje))
        or (error is not None and contiene_jerga_tecnica(str(error)))
    )

    ref_id = ""
    if es_tecnico:
        ref_id = registrar_evento_tecnico(
            modulo=contexto,
            operacion=operacion,
            mensaje=str(mensaje),
            error=error,
            status_code=status_code,
            nivel="ERROR",
        )

    tit_trad, msg_trad, inst_trad = traducir_error_usuario(
        entrada_raw if (isinstance(error, BaseException) and not mensaje) else (mensaje or error),
        contexto=contexto,
        status_code=status_code,
        sugerencia=instruccion,
    )
    # Si la excepción tenía información técnica no presente en `mensaje`, usar traductor sobre `error`
    if isinstance(error, BaseException) and contiene_jerga_tecnica(str(error)) and not mensaje:
        tit_trad, msg_trad, inst_trad = traducir_error_usuario(
            error, contexto=contexto, status_code=status_code, sugerencia=instruccion
        )

    tit_final = limpiar_titulo_usuario(titulo) if titulo and not contiene_jerga_tecnica(titulo) else tit_trad
    # Si el título era genérico "Error" y el traductor propuso uno más descriptivo, usar el descriptivo
    if tit_final.lower() in ("error", "aviso", "atención", "fallo") and tit_trad:
        tit_final = tit_trad

    dlg = DialogoNotificacion(
        parent=parent,
        tipo="error",
        titulo=tit_final,
        mensaje=msg_trad,
        instruccion=inst_trad,
        codigo_referencia=ref_id,
        botones=[("ok", boton_texto, "danger")],
        boton_defecto="ok",
    )
    dlg.mostrar()
    return ref_id


def confirmar(
    titulo: str,
    mensaje: str,
    instruccion: str = "",
    parent=None,
    texto_si: str = "Sí, continuar",
    texto_no: str = "Cancelar",
    tipo_si: str = "primary",
) -> bool:
    dlg = DialogoNotificacion(
        parent=parent,
        tipo="confirm",
        titulo=titulo,
        mensaje=sanitizar_mensaje_usuario(mensaje),
        instruccion=sanitizar_mensaje_usuario(instruccion),
        botones=[("no", texto_no, "secondary"), ("si", texto_si, tipo_si)],
        boton_defecto="si",
    )
    return dlg.mostrar() == "si"


def confirmar_reintento(
    titulo: str = "No pudimos guardar los cambios",
    mensaje: str = "Ocurrió un problema al guardar la información. Verifica los datos e inténtalo nuevamente.",
    instruccion: str = "",
    parent=None,
    error=None,
    contexto: str = "",
    operacion: str = "",
    texto_reintentar: str = "Intentar nuevamente",
    texto_cerrar: str = "Cerrar",
) -> bool:
    """Muestra error con botones 'Intentar nuevamente' y 'Cerrar'; retorna True si elige reintentar."""
    ref_id = ""
    if error is not None or contiene_jerga_tecnica(str(mensaje)):
        ref_id = registrar_evento_tecnico(
            modulo=contexto,
            operacion=operacion,
            mensaje=str(mensaje),
            error=error,
            nivel="ERROR",
        )
    dlg = DialogoNotificacion(
        parent=parent,
        tipo="error",
        titulo=limpiar_titulo_usuario(titulo),
        mensaje=sanitizar_mensaje_usuario(mensaje),
        instruccion=sanitizar_mensaje_usuario(instruccion),
        codigo_referencia=ref_id,
        botones=[("cerrar", texto_cerrar, "secondary"), ("reintentar", texto_reintentar, "primary")],
        boton_defecto="reintentar",
    )
    return dlg.mostrar() == "reintentar"


# =============================================================================
# ADAPTADOR COMPATIBLE `messagebox` PARA TODOS LOS MÓDULOS DE VmPOS
# =============================================================================

_PALABRAS_EXITO = (
    "éxito",
    "exito",
    "exitosa",
    "exitoso",
    "guardad",
    "actualizad",
    "registrad",
    "cread",
    "eliminad",
    "completad",
    "autorizad",
    "abierta",
    "revertid",
    "activ",
    "cargad",
    "sincronizad",
    "enviad",
    "generad",
    "copiado",
    "liquidada",
    "anulado",
    "anulada",
)


class NotificacionesMessageBox:
    """
    Reemplazo directo y retrocompatible de `tkinter.messagebox`.
    Redirige automáticamente todas las llamadas al sistema visual centralizado,
    sanitiza mensajes técnicos y registra errores en `vmpos_tecnico.log`.
    """

    def showinfo(self, title="", message="", parent=None, **kwargs):
        tit_str = str(title or "")
        msg_str = str(message or "")
        tit_clean = limpiar_titulo_usuario(tit_str, "Información")
        combinado = f"{tit_str} {msg_str}".lower()
        es_exito = (
            "✅" in tit_str
            or "✅" in msg_str
            or any(p in combinado for p in _PALABRAS_EXITO)
        )
        if es_exito:
            mostrar_exito(tit_clean, msg_str, parent=parent)
        else:
            mostrar_info(tit_clean, msg_str, parent=parent)
        return "ok"

    def showwarning(self, title="", message="", parent=None, **kwargs):
        mostrar_advertencia(
            limpiar_titulo_usuario(title, "Atención"),
            str(message or ""),
            parent=parent,
        )
        return "ok"

    def showerror(self, title="", message="", parent=None, **kwargs):
        mostrar_error(
            titulo=str(title or ""),
            mensaje=str(message or ""),
            parent=parent,
            contexto=kwargs.get("contexto", ""),
        )
        return "ok"

    def askyesno(self, title="", message="", parent=None, **kwargs) -> bool:
        tit_clean = limpiar_titulo_usuario(title, "Confirmar")
        msg_clean = sanitizar_mensaje_usuario(str(message or ""))
        es_destructiva = any(
            w in f"{tit_clean} {msg_clean}".lower()
            for w in ("eliminar", "anular", "vaciar", "borrar", "revertir", "cerrar caja")
        )
        return confirmar(
            tit_clean,
            msg_clean,
            parent=parent,
            texto_si="Sí, continuar",
            texto_no="Cancelar",
            tipo_si="danger" if es_destructiva else "primary",
        )

    def askokcancel(self, title="", message="", parent=None, **kwargs) -> bool:
        return confirmar(
            limpiar_titulo_usuario(title, "Confirmar"),
            sanitizar_mensaje_usuario(str(message or "")),
            parent=parent,
            texto_si="Continuar",
            texto_no="Cancelar",
        )

    def askretrycancel(self, title="", message="", parent=None, **kwargs) -> bool:
        return confirmar_reintento(
            titulo=limpiar_titulo_usuario(title, "No pudimos completar la operación"),
            mensaje=sanitizar_mensaje_usuario(str(message or "")),
            parent=parent,
        )

    def askyesnocancel(self, title="", message="", parent=None, **kwargs):
        dlg = DialogoNotificacion(
            parent=parent,
            tipo="confirm",
            titulo=limpiar_titulo_usuario(title, "Confirmar"),
            mensaje=sanitizar_mensaje_usuario(str(message or "")),
            botones=[
                ("cancel", "Cancelar", "secondary"),
                ("no", "No", "secondary"),
                ("yes", "Sí", "primary"),
            ],
            boton_defecto="yes",
        )
        res = dlg.mostrar()
        if res == "yes":
            return True
        if res == "no":
            return False
        return None


messagebox = NotificacionesMessageBox()
