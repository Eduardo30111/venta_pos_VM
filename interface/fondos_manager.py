"""
Gestor centralizado del cliente para Control de Fondos y Origen del Dinero (VmPOS v4.1.7).
- Prioriza el servidor central FastAPI (`/fondos/*`).
- Mantiene respaldo y operación local SQLite coherente en `ventas.db` cuando está sin conexión,
  encolando operaciones en `SyncManager` con `idempotency_key` determinista.
"""
import sqlite3
import uuid
from datetime import datetime
from typing import Optional, Dict, Any, List, Tuple

try:
    from .config import DB_VENTAS_PATH
except ImportError:
    from config import DB_VENTAS_PATH

try:
    from client.api_client import api
except ImportError:
    api = None

try:
    from .sync_manager import sync_mgr
except ImportError:
    try:
        from sync_manager import sync_mgr
    except ImportError:
        sync_mgr = None


FONDO_CAJA = "CAJA_FISICA"
FONDO_GANANCIAS = "FONDO_GANANCIAS"
FONDO_BANCO = "BANCO_TRANSFERENCIA"

FONDOS_BASE_LOCAL = (
    (FONDO_CAJA, "Caja física", "CAJA_FISICA", "Dinero en efectivo en la caja registradora."),
    (FONDO_GANANCIAS, "Fondo de ganancias operativas", "FONDO_GANANCIAS", "Dinero separado expresamente para pagos operativos."),
    (FONDO_BANCO, "Banco / transferencia", "BANCO", "Dinero disponible en cuenta bancaria principal."),
)


def normalizar_origen_fondo_cliente(
    origen_fondo: Optional[str] = None,
    metodo_pago: Optional[str] = None,
) -> Tuple[str, str]:
    of_raw = (origen_fondo or "").strip()
    of_low = of_raw.lower()
    mp_low = (metodo_pago or "").strip().lower()

    if of_low:
        if of_low in ("caja_fisica", "caja fisica", "caja física", "caja", "efectivo", "gaveta"):
            return FONDO_CAJA, "Efectivo"
        if of_low in (
            "fondo_ganancias",
            "fondo ganancias",
            "fondo_operativo",
            "fondo operativo",
            "fondo de ganancias operativas",
            "ganancias operativas",
            "ganancias",
        ):
            return FONDO_GANANCIAS, "Fondo Operativo"
        if of_low in ("banco_transferencia", "banco", "transferencia", "banco / transferencia"):
            return FONDO_BANCO, "Transferencia"
        if of_raw.upper().startswith("BANCO_"):
            return of_raw.upper(), "Transferencia"

    if mp_low in ("fondo operativo", "fondo_ganancias", "fondo de ganancias operativas", "otra cuenta"):
        return FONDO_GANANCIAS, "Fondo Operativo"
    if mp_low in ("transferencia", "nequi", "daviplata", "bancolombia", "banco", "qr"):
        return FONDO_BANCO, "Transferencia"
    return FONDO_CAJA, "Efectivo"


def nombre_legible_fondo(codigo_fondo: Optional[str]) -> str:
    c = str(codigo_fondo or "").strip().upper()
    if c == FONDO_CAJA:
        return "Caja física"
    if c == FONDO_GANANCIAS:
        return "Fondo de ganancias operativas"
    if c == FONDO_BANCO:
        return "Banco / transferencia"
    if c.startswith("BANCO_"):
        return f"Banco ({c[6:].replace('_', ' ').title()})"
    return codigo_fondo or "Caja física"


def _asegurar_tablas_fondos_local(conn: sqlite3.Connection):
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS fondos_financieros (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            codigo TEXT UNIQUE NOT NULL,
            nombre TEXT NOT NULL,
            tipo_fondo TEXT NOT NULL,
            saldo_actual REAL NOT NULL DEFAULT 0.0,
            numero_cuenta TEXT,
            entidad_bancaria TEXT,
            es_principal INTEGER DEFAULT 1,
            activo INTEGER DEFAULT 1,
            descripcion TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS movimientos_fondos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            codigo_movimiento TEXT UNIQUE NOT NULL,
            fecha TEXT NOT NULL,
            hora TEXT NOT NULL,
            fecha_registro TEXT,
            tipo_movimiento TEXT NOT NULL,
            fondo_id INTEGER NOT NULL,
            fondo_codigo TEXT NOT NULL,
            fondo_destino_codigo TEXT,
            direccion TEXT NOT NULL,
            monto REAL NOT NULL DEFAULT 0.0,
            saldo_anterior REAL NOT NULL DEFAULT 0.0,
            saldo_posterior REAL NOT NULL DEFAULT 0.0,
            concepto TEXT NOT NULL,
            motivo TEXT,
            referencia_documento TEXT,
            modulo_origen TEXT NOT NULL,
            entidad_origen_id TEXT,
            usuario TEXT NOT NULL,
            autorizado_por TEXT,
            estado TEXT DEFAULT 'Aplicado',
            reverso_de_id INTEGER,
            estado_sincronizacion TEXT DEFAULT 'LOCAL',
            idempotency_key TEXT UNIQUE,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    for cod, nom, tf, desc in FONDOS_BASE_LOCAL:
        cur.execute(
            """
            INSERT OR IGNORE INTO fondos_financieros (codigo, nombre, tipo_fondo, saldo_actual, es_principal, activo, descripcion)
            VALUES (?, ?, ?, 0.0, 1, 1, ?)
            """,
            (cod, nom, tf, desc),
        )
    conn.commit()


def _usar_api() -> bool:
    return bool(api is not None and getattr(api, "token", None))


def _es_error_red(exc: Exception) -> bool:
    if isinstance(exc, _NetworkFallbackError):
        return True
    msg = str(exc).lower()
    return any(
        k in msg
        for k in (
            "connection",
            "connect",
            "timeout",
            "timed out",
            "refused",
            "unreachable",
            "network",
            "failed to establish",
            "name or service not known",
            "servidor central no disponible",
        )
    )


class _NetworkFallbackError(RuntimeError):
    """Error de conectividad temporal que habilita el respaldo local SQLite."""


def _procesar_respuesta_api(resp: Any, permitir_fallback_red: bool = False) -> Any:
    """
    Extrae el payload JSON de una respuesta de APIClient (`httpx.Response` / `DummyResponse` / dict).
    - Si hay error de red y `permitir_fallback_red=True`, lanza `_NetworkFallbackError`.
    - Si el servidor respondió 4xx/5xx (regla de negocio o validación), lanza `RuntimeError` sin caer al fallback.
    """
    if resp is None:
        raise _NetworkFallbackError("Sin respuesta del servidor central.")
    if isinstance(resp, (dict, list)):
        return resp
    if getattr(resp, "is_network_error", False):
        msg = "Servidor central no disponible."
        try:
            d = resp.json()
            if isinstance(d, dict) and d.get("detail"):
                msg = str(d["detail"])
        except Exception:
            pass
        if permitir_fallback_red:
            raise _NetworkFallbackError(msg)
        raise RuntimeError(msg)

    status = int(getattr(resp, "status_code", 0) or 0)
    data = None
    try:
        data = resp.json()
    except Exception:
        data = None

    if 200 <= status < 300:
        return data
    if status in (502, 503, 504) and permitir_fallback_red:
        raise _NetworkFallbackError(f"Servidor temporalmente no disponible ({status}).")

    detail = None
    if isinstance(data, dict):
        detail = data.get("detail") or data.get("message")
    if not detail:
        detail = getattr(resp, "text", None) or f"Error en operación de fondos (código {status})."
    raise RuntimeError(str(detail))


def obtener_saldos_fondos() -> Dict[str, Any]:
    """Obtiene los saldos disponibles en tiempo real de las 3 fuentes independientes."""
    if _usar_api():
        try:
            resp = api.get("/fondos/saldos")
            data = _procesar_respuesta_api(resp, permitir_fallback_red=True)
            if isinstance(data, dict) and "caja_fisica" in data:
                return data
        except _NetworkFallbackError:
            pass
        except Exception as e:
            if not _es_error_red(e):
                pass

    # Respaldo local SQLite
    conn = sqlite3.connect(DB_VENTAS_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        _asegurar_tablas_fondos_local(conn)
        cur = conn.cursor()

        # Sincronizar CAJA_FISICA con sesión abierta local en la MISMA conexión (nunca mezclar bases)
        try:
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='sesiones_caja'")
            if cur.fetchone():
                cur.execute("SELECT id, monto_inicial FROM sesiones_caja WHERE estado = 'Abierta' ORDER BY id DESC LIMIT 1")
                ses_r = cur.fetchone()
                if ses_r:
                    sid_loc = ses_r["id"]
                    m_ini_loc = float(ses_r["monto_inicial"] or 0.0)
                    cur.execute(
                        "SELECT tipo, SUM(monto) AS tot FROM movimientos_caja WHERE sesion_caja_id = ? GROUP BY tipo",
                        (sid_loc,),
                    )
                    mp_loc = {r["tipo"]: float(r["tot"] or 0.0) for r in cur.fetchall()}
                    ef_vivo = round(
                        m_ini_loc
                        + mp_loc.get("VENTA_EFECTIVO", 0.0)
                        + mp_loc.get("ABONO_EFECTIVO", 0.0)
                        - mp_loc.get("EGRESO", 0.0)
                        - mp_loc.get("RETIRO", 0.0)
                        - mp_loc.get("DEVOLUCION_VENTA", 0.0)
                        + mp_loc.get("AJUSTE", 0.0),
                        2,
                    )
                    cur.execute("UPDATE fondos_financieros SET saldo_actual = ? WHERE codigo = ?", (ef_vivo, FONDO_CAJA))
                    conn.commit()
        except Exception:
            pass

        cur.execute("SELECT * FROM fondos_financieros WHERE activo = 1 ORDER BY id ASC")
        rows = [dict(r) for r in cur.fetchall()]

        caja_s = 0.0
        gan_s = 0.0
        banco_tot = 0.0
        banco_prin = 0.0
        cuentas_b = []
        fondos_list = []

        for r in rows:
            s_val = round(float(r.get("saldo_actual") or 0.0), 2)
            item = {
                "id": r["id"],
                "codigo": r["codigo"],
                "nombre": r["nombre"],
                "tipo_fondo": r["tipo_fondo"],
                "saldo_actual": s_val,
                "numero_cuenta": r.get("numero_cuenta") or "",
                "entidad_bancaria": r.get("entidad_bancaria") or "",
                "es_principal": bool(r.get("es_principal", 1)),
                "descripcion": r.get("descripcion") or "",
            }
            fondos_list.append(item)
            if r["codigo"] == FONDO_CAJA:
                caja_s = s_val
            elif r["codigo"] == FONDO_GANANCIAS:
                gan_s = s_val
            elif r["tipo_fondo"] == "BANCO":
                banco_tot = round(banco_tot + s_val, 2)
                if r["codigo"] == FONDO_BANCO:
                    banco_prin = s_val
                cuentas_b.append(item)

        return {
            "caja_fisica": caja_s,
            "fondo_ganancias_operativas": gan_s,
            "fondo_ganancias": gan_s,
            "banco_principal": banco_prin,
            "banco_disponible": banco_tot,
            "total_fondos_disponibles": round(caja_s + gan_s + banco_tot, 2),
            "cuentas_bancarias": cuentas_b,
            "fondos": fondos_list,
            "ultima_base_cambio": obtener_ultima_base_cambio(),
            "nota_contable": "Fondos disponibles representan liquidez real por fuente; NO equivalen a la utilidad neta contable.",
        }
    finally:
        conn.close()


def obtener_ultima_base_cambio() -> Dict[str, Any]:
    """Devuelve el dinero reservado para cambio en el último cierre de caja."""
    if _usar_api():
        try:
            resp = api.get("/fondos/ultima-base-cambio")
            data = _procesar_respuesta_api(resp, permitir_fallback_red=True)
            if isinstance(data, dict) and "monto_reservado_cambio" in data:
                return data
        except Exception:
            pass

    conn = sqlite3.connect(DB_VENTAS_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM sesiones_caja WHERE estado = 'Cerrada' ORDER BY id DESC LIMIT 1")
        row = cur.fetchone()
        if not row:
            return {"tiene_cierre_previo": False, "sesion_anterior_id": None, "monto_reservado_cambio": 0.0}
        d = dict(row)
        res_v = d.get("monto_reservado_cambio")
        if res_v is not None and (
            float(res_v or 0.0) > 0
            or float(d.get("monto_trasladado_fondo") or 0.0) > 0
            or float(d.get("monto_retirado_cierre") or 0.0) > 0
        ):
            base_s = max(0.0, round(float(res_v or 0.0), 2))
        else:
            base_s = max(0.0, round(float(d.get("monto_real_contado") or 0.0), 2))
        return {
            "tiene_cierre_previo": True,
            "sesion_anterior_id": d.get("id"),
            "monto_reservado_cambio": base_s,
            "fecha_cierre": d.get("fecha_cierre"),
            "hora_cierre": d.get("hora_cierre"),
            "usuario_cierre": d.get("usuario_cierre"),
        }
    except Exception:
        return {"tiene_cierre_previo": False, "sesion_anterior_id": None, "monto_reservado_cambio": 0.0}
    finally:
        conn.close()


def listar_movimientos_fondos(
    fecha_inicio: Optional[str] = None,
    fecha_fin: Optional[str] = None,
    tipo_movimiento: Optional[str] = None,
    fondo_codigo: Optional[str] = None,
    estado: Optional[str] = None,
    limit: int = 300,
) -> List[Dict[str, Any]]:
    if _usar_api():
        try:
            params: Dict[str, Any] = {"limit": limit}
            if fecha_inicio:
                params["fecha_inicio"] = fecha_inicio
            if fecha_fin:
                params["fecha_fin"] = fecha_fin
            if tipo_movimiento and tipo_movimiento not in ("Todos", "Todas"):
                params["tipo_movimiento"] = tipo_movimiento
            if fondo_codigo and fondo_codigo not in ("Todos", "Todas"):
                params["fondo_codigo"] = fondo_codigo
            if estado and estado not in ("Todos", "Todas"):
                params["estado"] = estado
            resp = api.get("/fondos/movimientos", params=params)
            data = _procesar_respuesta_api(resp, permitir_fallback_red=True)
            if isinstance(data, list):
                return data
        except Exception:
            pass

    conn = sqlite3.connect(DB_VENTAS_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        _asegurar_tablas_fondos_local(conn)
        cur = conn.cursor()
        clauses = ["1=1"]
        vals: List[Any] = []
        if fecha_inicio:
            clauses.append("fecha >= ?")
            vals.append(fecha_inicio[:10])
        if fecha_fin:
            clauses.append("fecha <= ?")
            vals.append(fecha_fin[:10])
        if tipo_movimiento and tipo_movimiento not in ("Todos", "Todas"):
            clauses.append("tipo_movimiento = ?")
            vals.append(tipo_movimiento.upper())
        if fondo_codigo and fondo_codigo not in ("Todos", "Todas"):
            clauses.append("(fondo_codigo = ? OR fondo_destino_codigo = ?)")
            vals.extend([fondo_codigo.upper(), fondo_codigo.upper()])
        if estado and estado not in ("Todos", "Todas"):
            clauses.append("estado = ?")
            vals.append(estado)
        vals.append(int(limit))
        cur.execute(
            f"SELECT * FROM movimientos_fondos WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
            tuple(vals),
        )
        salida = []
        for r in cur.fetchall():
            d = dict(r)
            d["fondo_nombre"] = nombre_legible_fondo(d.get("fondo_codigo"))
            d["fondo_destino_nombre"] = nombre_legible_fondo(d.get("fondo_destino_codigo")) if d.get("fondo_destino_codigo") else ""
            salida.append(d)
        return salida
    finally:
        conn.close()


def aplicar_movimiento_fondo_local(
    conn: sqlite3.Connection,
    codigo_fondo: str,
    direccion: str,
    monto: float,
    tipo_movimiento: str,
    concepto: str,
    modulo_origen: str,
    usuario: str = "Administrador",
    referencia_documento: str = "",
    motivo: str = "",
    fondo_destino_codigo: Optional[str] = None,
    autorizado_por: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    validar_saldo: bool = False,
) -> Dict[str, Any]:
    """Aplica y persiste un movimiento en `fondos_financieros` y `movimientos_fondos` en SQLite local."""
    _asegurar_tablas_fondos_local(conn)
    cur = conn.cursor()
    cod, _ = normalizar_origen_fondo_cliente(codigo_fondo)
    monto_flt = round(abs(float(monto or 0.0)), 2)

    if idempotency_key:
        cur.execute("SELECT id, saldo_anterior, saldo_posterior FROM movimientos_fondos WHERE idempotency_key = ?", (idempotency_key,))
        ex = cur.fetchone()
        if ex:
            return {"ok": True, "repetido": True, "id": ex[0], "saldo_anterior": ex[1], "saldo_posterior": ex[2]}

    cur.execute("SELECT id, nombre, saldo_actual FROM fondos_financieros WHERE codigo = ?", (cod,))
    row_f = cur.fetchone()
    if not row_f:
        raise ValueError(f"Fondo local '{cod}' no encontrado.")
    f_id, f_nom, saldo_ant = row_f[0], row_f[1], round(float(row_f[2] or 0.0), 2)

    dir_u = str(direccion or "SALIDA").upper()
    if dir_u == "SALIDA" and validar_saldo and saldo_ant + 0.005 < monto_flt:
        raise ValueError(
            f"Saldo insuficiente en {f_nom}. Disponible: ${saldo_ant:,.0f} COP | Requerido: ${monto_flt:,.0f} COP."
        )

    saldo_post = round(saldo_ant + monto_flt if dir_u == "ENTRADA" else saldo_ant - monto_flt, 2)
    ahora = datetime.now()
    f_str = ahora.strftime("%Y-%m-%d")
    h_str = ahora.strftime("%H:%M:%S")
    cod_mov = f"MFND-LOC-{ahora.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:5].upper()}"

    cur.execute(
        "UPDATE fondos_financieros SET saldo_actual = ?, updated_at = ? WHERE id = ?",
        (saldo_post, f"{f_str} {h_str}", f_id),
    )
    cur.execute(
        """
        INSERT INTO movimientos_fondos (
            codigo_movimiento, fecha, hora, fecha_registro, tipo_movimiento,
            fondo_id, fondo_codigo, fondo_destino_codigo, direccion, monto,
            saldo_anterior, saldo_posterior, concepto, motivo, referencia_documento,
            modulo_origen, usuario, autorizado_por, estado, estado_sincronizacion, idempotency_key
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Aplicado', 'PENDIENTE', ?)
        """,
        (
            cod_mov,
            f_str,
            h_str,
            f"{f_str} {h_str}",
            tipo_movimiento,
            f_id,
            cod,
            fondo_destino_codigo,
            dir_u,
            monto_flt,
            saldo_ant,
            saldo_post,
            concepto,
            motivo or "",
            referencia_documento or cod_mov,
            modulo_origen,
            usuario,
            autorizado_por,
            idempotency_key,
        ),
    )
    return {"ok": True, "id": cur.lastrowid, "codigo_movimiento": cod_mov, "saldo_anterior": saldo_ant, "saldo_posterior": saldo_post}


def trasladar_entre_fondos(
    fondo_origen: str,
    fondo_destino: str,
    monto: float,
    concepto: str = "Traslado entre fondos",
    motivo: str = "",
    referencia: str = "",
    usuario: str = "Administrador",
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    idem = idempotency_key or f"TR-FND-{uuid.uuid4().hex[:12].upper()}"
    payload = {
        "fondo_origen": fondo_origen,
        "fondo_destino": fondo_destino,
        "monto": float(monto),
        "concepto": concepto,
        "motivo": motivo or concepto,
        "referencia": referencia or "",
        "idempotency_key": idem,
    }
    if _usar_api():
        try:
            resp = api.post("/fondos/trasladar", json=payload)
            data = _procesar_respuesta_api(resp, permitir_fallback_red=True)
            if isinstance(data, dict) and data.get("ok"):
                return data
        except _NetworkFallbackError:
            pass
        except Exception as e:
            if not _es_error_red(e):
                raise RuntimeError(str(e))

    # Fallback offline + cola de sincronización
    conn = sqlite3.connect(DB_VENTAS_PATH, timeout=10)
    try:
        orig_c, _ = normalizar_origen_fondo_cliente(fondo_origen)
        dest_c, _ = normalizar_origen_fondo_cliente(fondo_destino)
        if orig_c == dest_c:
            raise ValueError("El fondo de origen y destino deben ser diferentes.")
        ref = referencia or f"TR-LOC-{datetime.now().strftime('%Y%m%d%H%M%S')}"
        r_out = aplicar_movimiento_fondo_local(
            conn,
            codigo_fondo=orig_c,
            fondo_destino_codigo=dest_c,
            direccion="SALIDA",
            monto=monto,
            tipo_movimiento="TRASLADO_SALIDA",
            concepto=f"{concepto} ({nombre_legible_fondo(orig_c)} → {nombre_legible_fondo(dest_c)})",
            modulo_origen="FONDOS",
            usuario=usuario,
            referencia_documento=ref,
            motivo=motivo or concepto,
            autorizado_por=usuario,
            idempotency_key=f"{idem}:OUT",
            validar_saldo=True,
        )
        r_in = aplicar_movimiento_fondo_local(
            conn,
            codigo_fondo=dest_c,
            fondo_destino_codigo=dest_c,
            direccion="ENTRADA",
            monto=monto,
            tipo_movimiento="TRASLADO_ENTRADA",
            concepto=f"{concepto} ({nombre_legible_fondo(orig_c)} → {nombre_legible_fondo(dest_c)})",
            modulo_origen="FONDOS",
            usuario=usuario,
            referencia_documento=ref,
            motivo=motivo or concepto,
            autorizado_por=usuario,
            idempotency_key=f"{idem}:IN",
            validar_saldo=False,
        )
        conn.commit()
        if sync_mgr is not None:
            try:
                sync_mgr.encolar_operacion("TRASLADO_FONDO", payload, id_local=r_out.get("id"))
            except Exception:
                pass
        return {
            "ok": True,
            "offline": True,
            "referencia": ref,
            "fondo_origen": orig_c,
            "fondo_destino": dest_c,
            "monto": float(monto),
            "salida_id": r_out.get("id"),
            "entrada_id": r_in.get("id"),
            "saldos": obtener_saldos_fondos(),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def asignar_fondos(
    fondo_origen: Optional[str] = None,
    fondo_destino: Optional[str] = None,
    monto: float = 0.0,
    motivo: str = "",
    referencia: str = "",
    usuario: str = "Administrador",
    idempotency_key: Optional[str] = None,
    codigo_fondo: Optional[str] = None,
    concepto: str = "Asignación entre fondos",
) -> Dict[str, Any]:
    """
    Asigna dinero entre dos cuentas del negocio descontando el origen y acreditando el destino.
    Nunca puede crear saldo sin cuenta de origen válida.
    """
    dest_req = (fondo_destino or codigo_fondo or "").strip()
    orig_req = (fondo_origen or "").strip()
    if not orig_req:
        raise ValueError("Debe seleccionar una cuenta de origen con saldo disponible para realizar la asignación.")
    if not dest_req:
        raise ValueError("Debe seleccionar una cuenta de destino válida.")

    idem = idempotency_key or f"ASIG-FND-{uuid.uuid4().hex[:12].upper()}"
    payload = {
        "fondo_origen": orig_req,
        "fondo_destino": dest_req,
        "codigo_fondo": dest_req,
        "monto": float(monto),
        "concepto": concepto or "Asignación entre fondos",
        "motivo": motivo,
        "referencia": referencia or "",
        "idempotency_key": idem,
    }
    if _usar_api():
        try:
            resp = api.post("/fondos/asignar", json=payload)
            data = _procesar_respuesta_api(resp, permitir_fallback_red=True)
            if isinstance(data, dict) and data.get("ok"):
                return data
        except _NetworkFallbackError:
            pass
        except Exception as e:
            if not _es_error_red(e):
                raise RuntimeError(str(e))

    conn = sqlite3.connect(DB_VENTAS_PATH, timeout=10)
    try:
        orig_c, _ = normalizar_origen_fondo_cliente(orig_req)
        dest_c, _ = normalizar_origen_fondo_cliente(dest_req)
        if orig_c == dest_c:
            raise ValueError("La cuenta de origen y destino deben ser diferentes.")
        ref = referencia or f"ASIG-LOC-{datetime.now().strftime('%Y%m%d%H%M%S')}"
        r_out = aplicar_movimiento_fondo_local(
            conn,
            codigo_fondo=orig_c,
            fondo_destino_codigo=dest_c,
            direccion="SALIDA",
            monto=monto,
            tipo_movimiento="ASIGNACION_SALIDA",
            concepto=f"{concepto or 'Asignación entre fondos'} ({nombre_legible_fondo(orig_c)} → {nombre_legible_fondo(dest_c)})",
            modulo_origen="FONDOS",
            usuario=usuario,
            referencia_documento=ref,
            motivo=motivo,
            autorizado_por=usuario,
            idempotency_key=f"{idem}:OUT",
            validar_saldo=True,
        )
        r_in = aplicar_movimiento_fondo_local(
            conn,
            codigo_fondo=dest_c,
            fondo_destino_codigo=dest_c,
            direccion="ENTRADA",
            monto=monto,
            tipo_movimiento="ASIGNACION_ENTRADA",
            concepto=f"{concepto or 'Asignación entre fondos'} ({nombre_legible_fondo(orig_c)} → {nombre_legible_fondo(dest_c)})",
            modulo_origen="FONDOS",
            usuario=usuario,
            referencia_documento=ref,
            motivo=motivo,
            autorizado_por=usuario,
            idempotency_key=f"{idem}:IN",
            validar_saldo=False,
        )
        conn.commit()
        if sync_mgr is not None:
            try:
                sync_mgr.encolar_operacion("ASIGNAR_FONDO", payload, id_local=r_out.get("id"))
            except Exception:
                pass
        return {
            "ok": True,
            "offline": True,
            "referencia": ref,
            "fondo_origen": orig_c,
            "fondo_destino": dest_c,
            "monto": float(monto),
            "saldo_origen_anterior": r_out.get("saldo_anterior"),
            "saldo_origen_posterior": r_out.get("saldo_posterior"),
            "saldo_destino_anterior": r_in.get("saldo_anterior"),
            "saldo_destino_posterior": r_in.get("saldo_posterior"),
            "salida_id": r_out.get("id"),
            "entrada_id": r_in.get("id"),
            "saldos": obtener_saldos_fondos(),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def liquidar_al_dueno(
    origen_fondo: str,
    monto: float,
    concepto: str,
    destinatario: str = "Dueño",
    motivo: str = "",
    referencia: str = "",
    usuario: str = "Administrador",
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Entrega definitiva de dinero al dueño / propietario desde Caja, Fondo de Ganancias o Bancos.
    Reduce el saldo del fondo elegido y disminuye el total disponible del negocio sin registrarse como gasto P&G.
    """
    orig_req = (origen_fondo or "").strip()
    if not orig_req:
        raise ValueError("Debe seleccionar de qué fondo sale el dinero para liquidar al dueño.")
    monto_v = round(float(monto or 0.0), 2)
    if monto_v <= 0:
        raise ValueError("El valor a liquidar al dueño debe ser mayor a $0.")
    conc_clean = (concepto or motivo or "").strip()
    if len(conc_clean) < 3:
        raise ValueError("Debe ingresar un concepto o descripción para la liquidación.")

    idem = idempotency_key or f"LIQ-D-{uuid.uuid4().hex[:12].upper()}"
    payload = {
        "origen_fondo": orig_req,
        "monto": monto_v,
        "concepto": conc_clean,
        "destinatario": (destinatario or "Dueño").strip() or "Dueño",
        "motivo": (motivo or conc_clean).strip(),
        "referencia": referencia or "",
        "idempotency_key": idem,
    }
    if _usar_api():
        try:
            resp = api.post("/fondos/liquidar-dueno", json=payload)
            data = _procesar_respuesta_api(resp, permitir_fallback_red=True)
            if isinstance(data, dict) and data.get("ok"):
                return data
        except _NetworkFallbackError:
            pass
        except Exception as e:
            if not _es_error_red(e):
                raise RuntimeError(str(e))

    conn = sqlite3.connect(DB_VENTAS_PATH, timeout=10)
    try:
        orig_c, _ = normalizar_origen_fondo_cliente(orig_req)
        ref = referencia or f"LIQ-DUENO-LOC-{datetime.now().strftime('%Y%m%d%H%M%S')}"
        res = aplicar_movimiento_fondo_local(
            conn,
            codigo_fondo=orig_c,
            fondo_destino_codigo="PROPIETARIO",
            direccion="SALIDA",
            monto=monto_v,
            tipo_movimiento="LIQUIDACION_DUENO",
            concepto=f"Liquidación a {payload['destinatario']}: {conc_clean}",
            modulo_origen="FONDOS",
            usuario=usuario,
            referencia_documento=ref,
            motivo=payload["motivo"],
            autorizado_por=usuario,
            idempotency_key=idem,
            validar_saldo=True,
        )
        conn.commit()
        if sync_mgr is not None:
            try:
                sync_mgr.encolar_operacion("LIQUIDAR_DUENO", payload, id_local=res.get("id"))
            except Exception:
                pass
        return {
            "ok": True,
            "offline": True,
            "referencia": ref,
            "origen_fondo": orig_c,
            "destinatario": payload["destinatario"],
            "monto": monto_v,
            "saldo_anterior": res.get("saldo_anterior"),
            "saldo_posterior": res.get("saldo_posterior"),
            "movimiento_id": res.get("id"),
            "saldos": obtener_saldos_fondos(),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def crear_cuenta_bancaria(
    nombre: str,
    entidad_bancaria: str = "",
    numero_cuenta: str = "",
    saldo_inicial: float = 0.0,
    descripcion: str = "",
    fondo_origen: Optional[str] = None,
    origen_externo: bool = False,
) -> Dict[str, Any]:
    payload = {
        "nombre": nombre,
        "entidad_bancaria": entidad_bancaria,
        "numero_cuenta": numero_cuenta,
        "saldo_inicial": float(saldo_inicial or 0.0),
        "descripcion": descripcion,
        "fondo_origen": fondo_origen,
        "origen_externo": bool(origen_externo),
    }
    if _usar_api():
        resp = api.post("/fondos/cuentas-bancarias", json=payload)
        return _procesar_respuesta_api(resp, permitir_fallback_red=False)
    raise RuntimeError("Se requiere conexión con el servidor central para crear una cuenta bancaria adicional.")


def revertir_movimiento_fondo(movimiento_id: int, motivo: str) -> Dict[str, Any]:
    if _usar_api():
        resp = api.post(f"/fondos/movimientos/{movimiento_id}/revertir", json={"motivo": motivo})
        return _procesar_respuesta_api(resp, permitir_fallback_red=False)
    raise RuntimeError("Se requiere conexión con el servidor central para revertir un movimiento de fondo.")


def obtener_conciliacion_fondos() -> Dict[str, Any]:
    if _usar_api():
        resp = api.get("/fondos/conciliacion")
        return _procesar_respuesta_api(resp, permitir_fallback_red=False)
    raise RuntimeError("Se requiere conexión con el servidor central para ejecutar la conciliación de fondos.")


def aplicar_correccion_conciliacion(
    codigo_fondo: str,
    direccion: str,
    monto: float,
    motivo: str,
    evidencia_referencia: str,
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    payload = {
        "codigo_fondo": codigo_fondo,
        "direccion": direccion,
        "monto": float(monto),
        "motivo": motivo,
        "evidencia_referencia": evidencia_referencia,
        "idempotency_key": idempotency_key or f"CONC-{uuid.uuid4().hex[:12].upper()}",
    }
    if _usar_api():
        resp = api.post("/fondos/conciliacion/corregir", json=payload)
        return _procesar_respuesta_api(resp, permitir_fallback_red=False)
    raise RuntimeError("Se requiere conexión con el servidor central para aplicar correcciones de conciliación.")
