#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Archivo: interface/sync_manager.py
Gestor de Persistencia y Sincronización Fuera de Línea (Offline-First) para VmPOS.

Garantiza:
1. Persistencia local inmediata en SQLite antes de cualquier llamada de red.
2. Cola transaccional persistente (`cola_sincronizacion`) con UUIDs v4 inmutables.
3. Idempotencia total: previene duplicación de ventas, pagos, abonos y movimientos.
4. Auto-recuperación transparente al restablecerse Internet o la red local.
5. Tolerancia a apagones o cierres forzados de la aplicación sin pérdida de datos.
"""

import os
import sys
import json
import time
import uuid
import sqlite3
import threading
from datetime import datetime
from typing import List, Dict, Any, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from client.api_client import api

try:
    from interface.database_manager import conectar_db
except ImportError:
    from database_manager import conectar_db

# Estados de sincronización
ESTADO_PENDIENTE = "PENDIENTE"
ESTADO_SINCRONIZANDO = "SINCRONIZANDO"
ESTADO_SINCRONIZADO = "SINCRONIZADO"
ESTADO_ERROR = "ERROR"
ESTADO_CONFLICTO = "CONFLICTO"

MAX_INTENTOS_AUTO = 8

# Tipos de operaciones soportadas en la cola
OP_VENTA = "VENTA"
OP_ABONO = "ABONO"
OP_MOV_INVENTARIO = "MOVIMIENTO_INVENTARIO"
OP_GASTO = "GASTO"
OP_LIQ_PROVEEDOR = "LIQUIDACION_PROVEEDOR"
OP_LIQ_NOMINA = "LIQUIDACION_NOMINA"


class SyncManager:
    """Singleton para administración de la cola de sincronización offline."""
    _instance = None
    _lock = threading.RLock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super(SyncManager, cls).__new__(cls)
                cls._instance._init_manager()
            return cls._instance

    def _init_manager(self):
        self._daemon_iniciado = False
        self._sincronizando_ahora = False
        self._listeners = []
        self._ultimo_sync_ts = 0.0
        self._ultimo_error_sync = ""
        self._stop_event = threading.Event()
        self._daemon_thread = None
        self.asegurar_tabla_cola()

    def asegurar_tabla_cola(self, conn: Optional[sqlite3.Connection] = None):
        """Crea la tabla `cola_sincronizacion` si no existe aún."""
        cerrar_conn = False
        if conn is None:
            conn = conectar_db()
            cerrar_conn = True
        if not conn:
            return
        try:
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS cola_sincronizacion (
                    id TEXT PRIMARY KEY,
                    empresa TEXT NOT NULL DEFAULT 'VmPOS',
                    usuario TEXT NOT NULL DEFAULT 'Administrador',
                    dispositivo TEXT NOT NULL DEFAULT 'CAJA-01',
                    tipo_operacion TEXT NOT NULL,
                    fecha_hora TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    estado_sync TEXT NOT NULL DEFAULT 'PENDIENTE',
                    intentos INTEGER NOT NULL DEFAULT 0,
                    ultimo_error TEXT DEFAULT '',
                    id_local INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_cola_sync_estado ON cola_sincronizacion(estado_sync)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_cola_sync_fecha ON cola_sincronizacion(fecha_hora)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_cola_sync_tipo ON cola_sincronizacion(tipo_operacion)")
            conn.commit()
        except Exception as e:
            print(f"Aviso asegurando tabla cola_sincronizacion: {e}")
        finally:
            if cerrar_conn and conn:
                conn.close()

    def encolar_operacion(
        self,
        tipo_operacion: str,
        payload: Dict[str, Any],
        usuario: str = "Administrador",
        dispositivo: str = "CAJA-01",
        id_local: Optional[int] = None,
        idempotency_key: Optional[str] = None,
        conn: Optional[sqlite3.Connection] = None
    ) -> str:
        """
        Encola una operación en la base de datos local SQLite con estado 'PENDIENTE'.
        Retorna el UUID único de la operación (idempotency_key).
        """
        op_id = (idempotency_key or payload.get("idempotency_key") or str(uuid.uuid4())).strip()
        payload["idempotency_key"] = op_id

        ahora = datetime.now()
        f_hora_iso = ahora.strftime("%Y-%m-%d %H:%M:%S")
        payload_str = json.dumps(payload, ensure_ascii=False)

        empresa_nom = payload.get("empresa") or "VmPOS"

        cerrar_conn = False
        if conn is None:
            conn = conectar_db()
            cerrar_conn = True
        if not conn:
            return op_id

        try:
            self.asegurar_tabla_cola(conn=conn)
            cur = conn.cursor()
            cur.execute("""
                INSERT OR IGNORE INTO cola_sincronizacion (
                    id, empresa, usuario, dispositivo, tipo_operacion,
                    fecha_hora, payload_json, estado_sync, intentos,
                    ultimo_error, id_local, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, '', ?, ?, ?)
            """, (
                op_id, empresa_nom, usuario, dispositivo, tipo_operacion,
                f_hora_iso, payload_str, ESTADO_PENDIENTE, id_local,
                f_hora_iso, f_hora_iso
            ))
            conn.commit()
            self._notificar_cambio()
        except Exception as e:
            print(f"Error encolando operación {tipo_operacion} ({op_id}): {e}")
        finally:
            if cerrar_conn and conn:
                conn.close()

        # Intentar disparo en segundo plano si hay red disponible y no está pausado
        if not getattr(self, "_pausar_auto_disparo", False):
            self.disparar_sincronizacion_asincrona()
        return op_id

    def marcar_como_sincronizada(self, op_id: str, conn: Optional[sqlite3.Connection] = None) -> bool:
        """Marca una operación como exitosamente sincronizada."""
        cerrar_conn = False
        if conn is None:
            conn = conectar_db()
            cerrar_conn = True
        if not conn:
            return False
        try:
            ahora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cur = conn.cursor()
            cur.execute("""
                UPDATE cola_sincronizacion
                SET estado_sync = ?, updated_at = ?, ultimo_error = ''
                WHERE id = ?
            """, (ESTADO_SINCRONIZADO, ahora_str, op_id))
            conn.commit()
            self._notificar_cambio()
            return True
        except Exception as e:
            print(f"Aviso actualizando estado sync de {op_id}: {e}")
            return False
        finally:
            if cerrar_conn and conn:
                conn.close()

    def marcar_error_sincronizacion(self, op_id: str, error_msg: str, conn: Optional[sqlite3.Connection] = None, es_conflicto: bool = False):
        """Registra el fallo de un intento de sincronización; marca CONFLICTO si no es reintentable o supera el máximo."""
        cerrar_conn = False
        if conn is None:
            conn = conectar_db()
            cerrar_conn = True
        if not conn:
            return
        try:
            ahora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cur = conn.cursor()
            cur.execute("SELECT intentos FROM cola_sincronizacion WHERE id = ?", (op_id,))
            row_i = cur.fetchone()
            msg_low = str(error_msg or "").lower()
            es_auth_pendiente = ("401" in msg_low) or ("re-autentic" in msg_low) or ("sesión de servidor expirada" in msg_low)
            if es_auth_pendiente and not es_conflicto:
                # No quemar intentos ni marcar CONFLICTO por token expirado antes de iniciar sesión
                cur.execute("""
                    UPDATE cola_sincronizacion
                    SET estado_sync = ?, ultimo_error = ?, updated_at = ?
                    WHERE id = ?
                """, (ESTADO_PENDIENTE, str(error_msg)[:300], ahora_str, op_id))
            else:
                nuevos_intentos = int(row_i[0] or 0) + 1 if row_i else 1
                estado_dest = ESTADO_CONFLICTO if (es_conflicto or nuevos_intentos >= MAX_INTENTOS_AUTO) else ESTADO_ERROR
                cur.execute("""
                    UPDATE cola_sincronizacion
                    SET estado_sync = ?, intentos = ?, ultimo_error = ?, updated_at = ?
                    WHERE id = ?
                """, (estado_dest, nuevos_intentos, str(error_msg)[:300], ahora_str, op_id))
            conn.commit()
            self._ultimo_error_sync = str(error_msg)
            self._notificar_cambio()
        except Exception:
            pass
        finally:
            if cerrar_conn and conn:
                conn.close()

    def _marcar_sincronizando(self, op_id: str, conn: Optional[sqlite3.Connection] = None):
        cerrar_conn = False
        if conn is None:
            conn = conectar_db()
            cerrar_conn = True
        if not conn:
            return
        try:
            ahora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                "UPDATE cola_sincronizacion SET estado_sync = ?, updated_at = ? WHERE id = ?",
                (ESTADO_SINCRONIZANDO, ahora_str, op_id),
            )
            conn.commit()
        except Exception:
            pass
        finally:
            if cerrar_conn and conn:
                conn.close()

    def recuperar_operaciones_interrumpidas(self, conn: Optional[sqlite3.Connection] = None):
        """Reencola operaciones que quedaron en SINCRONIZANDO por un cierre abrupto o apagón."""
        cerrar_conn = False
        if conn is None:
            conn = conectar_db()
            cerrar_conn = True
        if not conn:
            return
        try:
            ahora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                "UPDATE cola_sincronizacion SET estado_sync = ?, updated_at = ? "
                "WHERE estado_sync = ? AND datetime(updated_at) <= datetime('now', 'localtime', '-60 seconds')",
                (ESTADO_PENDIENTE, ahora_str, ESTADO_SINCRONIZANDO),
            )
            conn.commit()
        except Exception:
            pass
        finally:
            if cerrar_conn and conn:
                conn.close()

    def obtener_conteo_pendientes(self, conn: Optional[sqlite3.Connection] = None) -> Dict[str, int]:
        """Retorna el conteo exacto de operaciones según su estado de sincronización."""
        res = {"pendientes": 0, "sincronizados": 0, "errores": 0, "conflictos": 0, "total": 0}
        cerrar_conn = False
        if conn is None:
            conn = conectar_db()
            cerrar_conn = True
        if not conn:
            return res
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT estado_sync, COUNT(id)
                FROM cola_sincronizacion
                GROUP BY estado_sync
            """)
            for estado, conteo in cur.fetchall():
                cnt = int(conteo or 0)
                if estado in (ESTADO_PENDIENTE, ESTADO_SINCRONIZANDO):
                    res["pendientes"] += cnt
                elif estado == ESTADO_SINCRONIZADO:
                    res["sincronizados"] += cnt
                elif estado == ESTADO_ERROR:
                    res["errores"] += cnt
                elif estado == ESTADO_CONFLICTO:
                    res["conflictos"] += cnt
                res["total"] += cnt
            return res
        except Exception:
            return res
        finally:
            if cerrar_conn and conn:
                conn.close()

    def obtener_items_pendientes(self, limite: int = 50, conn: Optional[sqlite3.Connection] = None) -> List[Dict[str, Any]]:
        """Obtiene las operaciones pendientes ordenadas cronológicamente (FIFO)."""
        cerrar_conn = False
        if conn is None:
            conn = conectar_db()
            cerrar_conn = True
        if not conn:
            return []
        try:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("""
                SELECT id, empresa, usuario, dispositivo, tipo_operacion,
                       fecha_hora, payload_json, estado_sync, intentos,
                       ultimo_error, id_local, created_at, updated_at
                FROM cola_sincronizacion
                WHERE estado_sync IN (?, ?)
                ORDER BY fecha_hora ASC, id ASC
                LIMIT ?
            """, (ESTADO_PENDIENTE, ESTADO_ERROR, limite))
            rows = cur.fetchall()
            items = []
            for r in rows:
                d = dict(r)
                try:
                    d["payload"] = json.loads(d.get("payload_json") or "{}")
                except Exception:
                    d["payload"] = {}
                items.append(d)
            return items
        except Exception as e:
            print(f"Aviso leyendo items pendientes de sincronización: {e}")
            return []
        finally:
            if cerrar_conn and conn:
                conn.close()

    def procesar_cola(self, conn: Optional[sqlite3.Connection] = None) -> Dict[str, Any]:
        """
        Ejecuta el ciclo de sincronización de la cola:
        1. Verifica salud real del servidor (/api/health).
        2. Despacha cada operación pendiente a su endpoint de destino.
        3. Aplica idempotencia garantizada por el servidor.
        """
        with self._lock:
            if self._sincronizando_ahora:
                return {"status": "en_progreso", "procesados": 0}
            self._sincronizando_ahora = True

        self._notificar_cambio()
        procesados = 0
        exitosos = 0
        fallidos = 0

        try:
            # 1. Comprobar disponibilidad real del servidor
            if not api.esta_disponible(forzar=True):
                # Intentar auto-descubrimiento en LAN antes de suspender
                try:
                    from interface.network_manager import auto_recuperar_conexion_servidor
                    recuperado, nueva_url = auto_recuperar_conexion_servidor()
                    if recuperado:
                        api.base_url = nueva_url
                except Exception:
                    pass

                if not api.esta_disponible(forzar=True):
                    return {"status": "servidor_no_disponible", "procesados": 0}

            self.recuperar_operaciones_interrumpidas(conn=conn)
            items = self.obtener_items_pendientes(limite=30, conn=conn)
            if not items:
                return {"status": "vacio", "procesados": 0}

            ahora_ts = time.time()
            for it in items:
                op_id = it["id"]
                tipo = it["tipo_operacion"]
                payload = it.get("payload", {})
                intentos_prev = int(it.get("intentos") or 0)

                # Backoff exponencial para reintentos en estado ERROR
                if it.get("estado_sync") == ESTADO_ERROR and intentos_prev > 0:
                    try:
                        upd_dt = datetime.strptime(str(it.get("updated_at") or ""), "%Y-%m-%d %H:%M:%S")
                        espera_seg = min(300, 5 * (2 ** min(intentos_prev - 1, 6)))
                        if (ahora_ts - upd_dt.timestamp()) < espera_seg:
                            continue
                    except Exception:
                        pass

                procesados += 1
                self._marcar_sincronizando(op_id, conn=conn)
                exito, err_msg, es_conflicto = self._despachar_operacion(op_id, tipo, payload)
                if exito:
                    exitosos += 1
                    self.marcar_como_sincronizada(op_id, conn=conn)
                else:
                    fallidos += 1
                    self.marcar_error_sincronizacion(op_id, err_msg, conn=conn, es_conflicto=es_conflicto)
                    # Si falla por error de conexión global, pausar el ciclo
                    if not es_conflicto and ("no disponible" in err_msg.lower() or "timeout" in err_msg.lower() or "connect" in err_msg.lower()):
                        break

            self._ultimo_sync_ts = time.time()
            return {
                "status": "completado",
                "procesados": procesados,
                "exitosos": exitosos,
                "fallidos": fallidos
            }
        finally:
            with self._lock:
                self._sincronizando_ahora = False
            self._notificar_cambio()

    @staticmethod
    def _es_duplicado_idempotente(resp) -> bool:
        """Retorna True únicamente si el servidor confirmó duplicidad por idempotencia (NUNCA stock insuficiente)."""
        txt = (getattr(resp, "text", "") or "").lower()
        if "stock insuficiente" in txt or "existencias insuficientes" in txt:
            return False
        if resp.status_code == 409 and ("idempotenc" in txt or "duplicad" in txt or "ya exist" in txt):
            return True
        if resp.status_code in (200, 201):
            return True
        return False

    def _despachar_operacion(self, op_id: str, tipo: str, payload: Dict[str, Any]) -> Tuple[bool, str, bool]:
        """
        Envía una operación específica a la API central respetando idempotencia.
        Retorna (exito: bool, mensaje_error: str, es_conflicto_permanente: bool).
        """
        payload["idempotency_key"] = op_id

        try:
            if tipo == OP_VENTA:
                resp = api.post("/ventas", json=payload, timeout=12.0)
                if self._es_duplicado_idempotente(resp):
                    return True, "", False
                if getattr(resp, "is_network_error", False):
                    return False, f"Fallo de conexión enviando venta: {resp.text}", False
                # Stock insuficiente, validación 400/404/409 no idempotente -> CONFLICTO para revisión manual
                es_conf = resp.status_code in (400, 403, 404, 409, 422)
                return False, f"Servidor rechazó venta ({resp.status_code}): {resp.text}", es_conf

            elif tipo == OP_ABONO:
                cli_id = payload.get("cliente_id")
                if not cli_id:
                    return False, "Abono sin cliente_id válido; requiere resolución manual.", True
                resp = api.post(f"/clientes/{cli_id}/abonos", json=payload, timeout=10.0)
                if self._es_duplicado_idempotente(resp):
                    return True, "", False
                if getattr(resp, "is_network_error", False):
                    return False, f"Fallo de conexión enviando abono: {resp.text}", False
                es_conf = resp.status_code in (400, 403, 404, 409, 422)
                return False, f"Servidor rechazó abono ({resp.status_code}): {resp.text}", es_conf

            elif tipo == OP_GASTO:
                resp = api.post("/gastos", json=payload, timeout=10.0)
                if self._es_duplicado_idempotente(resp):
                    return True, "", False
                if getattr(resp, "is_network_error", False):
                    return False, f"Fallo de conexión enviando gasto: {resp.text}", False
                es_conf = resp.status_code in (400, 403, 404, 409, 422)
                return False, f"Servidor rechazó gasto ({resp.status_code}): {resp.text}", es_conf

            elif tipo == OP_LIQ_PROVEEDOR:
                prov_id = payload.get("proveedor_id")
                if not prov_id:
                    return False, "Liquidación de proveedor sin proveedor_id válido.", True
                resp = api.post(f"/proveedores/{prov_id}/liquidar", json=payload, timeout=10.0)
                if self._es_duplicado_idempotente(resp):
                    return True, "", False
                if getattr(resp, "is_network_error", False):
                    return False, f"Fallo de conexión liquidando proveedor: {resp.text}", False
                es_conf = resp.status_code in (400, 403, 404, 409, 422)
                return False, f"Servidor rechazó liquidación ({resp.status_code}): {resp.text}", es_conf

            elif tipo == OP_LIQ_NOMINA:
                resp = api.post("/nomina/liquidaciones", json=payload, timeout=10.0)
                if getattr(resp, "status_code", 0) == 401:
                    return False, "Sesión de servidor expirada (401). Pendiente de re-autenticación.", False
                if self._es_duplicado_idempotente(resp):
                    try:
                        srv_id = resp.json().get("id") if hasattr(resp, "json") else None
                        from interface.usuarios_db import conectar_usuarios_db
                        cu = conectar_usuarios_db()
                        if cu:
                            cu.execute(
                                "UPDATE nomina_pagos SET sync_estado = 'CONFIRMADO', sync_error = '', servidor_liquidacion_id = COALESCE(?, servidor_liquidacion_id) WHERE idempotency_key = ?",
                                (srv_id, op_id),
                            )
                            cu.commit()
                            cu.close()
                    except Exception:
                        pass
                    return True, "", False
                if getattr(resp, "is_network_error", False):
                    return False, f"Fallo de conexión liquidando nómina: {resp.text}", False
                es_conf = resp.status_code in (400, 403, 404, 409, 422)
                return False, f"Servidor rechazó liquidación de nómina ({resp.status_code}): {resp.text}", es_conf

            elif tipo == "MODIFICAR_FECHA_LIQUIDACION_PROVEEDOR":
                tid = str(payload.get("numero_recibo") or payload.get("liquidacion_id") or "").strip()
                resp = api.post(f"/proveedores/liquidaciones/{tid}/editar-fecha", json=payload, timeout=10.0)
                if getattr(resp, "status_code", 0) == 401:
                    return False, "Sesión de servidor expirada (401). Pendiente de re-autenticación.", False
                if self._es_duplicado_idempotente(resp):
                    return True, "", False
                if getattr(resp, "is_network_error", False):
                    return False, f"Fallo de conexión editando fecha de liquidación: {resp.text}", False
                es_conf = resp.status_code in (400, 403, 404, 409, 422)
                return False, f"Servidor rechazó edición de fecha ({resp.status_code}): {resp.text}", es_conf

            elif tipo == "DINERO_DE_MAS_PROVEEDOR":
                tid = str(payload.get("numero_recibo") or payload.get("liquidacion_id") or "").strip()
                resp = api.post(f"/proveedores/liquidaciones/{tid}/dinero-de-mas", json=payload, timeout=10.0)
                if getattr(resp, "status_code", 0) == 401:
                    return False, "Sesión de servidor expirada (401). Pendiente de re-autenticación.", False
                if self._es_duplicado_idempotente(resp):
                    return True, "", False
                if getattr(resp, "is_network_error", False):
                    return False, f"Fallo de conexión registrando dinero de más: {resp.text}", False
                es_conf = resp.status_code in (400, 403, 404, 409, 422)
                return False, f"Servidor rechazó dinero de más ({resp.status_code}): {resp.text}", es_conf

            elif tipo == "AJUSTAR_SALDO_PROVEEDOR":
                pid = payload.get("proveedor_id")
                resp = api.post(f"/proveedores/{pid}/ajustar-saldo", json=payload, timeout=10.0)
                if getattr(resp, "status_code", 0) == 401:
                    return False, "Sesión de servidor expirada (401). Pendiente de re-autenticación.", False
                if self._es_duplicado_idempotente(resp):
                    return True, "", False
                if getattr(resp, "is_network_error", False):
                    return False, f"Fallo de conexión ajustando saldo de proveedor: {resp.text}", False
                es_conf = resp.status_code in (400, 403, 404, 409, 422)
                return False, f"Servidor rechazó ajuste de saldo ({resp.status_code}): {resp.text}", es_conf

            elif tipo == "TRASLADO_FONDO":
                resp = api.post("/fondos/trasladar", json=payload, timeout=10.0)
                if getattr(resp, "status_code", 0) == 401:
                    return False, "Sesión de servidor expirada (401). Pendiente de re-autenticación.", False
                if self._es_duplicado_idempotente(resp):
                    return True, "", False
                if getattr(resp, "is_network_error", False):
                    return False, f"Fallo de conexión trasladando fondos: {resp.text}", False
                es_conf = resp.status_code in (400, 403, 404, 409, 422)
                return False, f"Servidor rechazó traslado de fondos ({resp.status_code}): {resp.text}", es_conf

            elif tipo == "ASIGNAR_FONDO":
                resp = api.post("/fondos/asignar", json=payload, timeout=10.0)
                if getattr(resp, "status_code", 0) == 401:
                    return False, "Sesión de servidor expirada (401). Pendiente de re-autenticación.", False
                if self._es_duplicado_idempotente(resp):
                    return True, "", False
                if getattr(resp, "is_network_error", False):
                    return False, f"Fallo de conexión asignando fondos: {resp.text}", False
                es_conf = resp.status_code in (400, 403, 404, 409, 422)
                return False, f"Servidor rechazó asignación de fondos ({resp.status_code}): {resp.text}", es_conf

            elif tipo == "LIQUIDAR_DUENO":
                resp = api.post("/fondos/liquidar-dueno", json=payload, timeout=10.0)
                if getattr(resp, "status_code", 0) == 401:
                    return False, "Sesión de servidor expirada (401). Pendiente de re-autenticación.", False
                if self._es_duplicado_idempotente(resp):
                    return True, "", False
                if getattr(resp, "is_network_error", False):
                    return False, f"Fallo de conexión liquidando fondos al dueño: {resp.text}", False
                es_conf = resp.status_code in (400, 403, 404, 409, 422)
                return False, f"Servidor rechazó liquidación al dueño ({resp.status_code}): {resp.text}", es_conf

            elif tipo == "PAGAR_GASTO":
                gid = payload.get("id_gasto")
                resp = api.post(f"/gastos/{gid}/pagar", json=payload, timeout=10.0)
                if getattr(resp, "status_code", 0) == 401:
                    return False, "Sesión de servidor expirada (401). Pendiente de re-autenticación.", False
                if self._es_duplicado_idempotente(resp):
                    return True, "", False
                if getattr(resp, "is_network_error", False):
                    return False, f"Fallo de conexión pagando gasto: {resp.text}", False
                es_conf = resp.status_code in (400, 403, 404, 409, 422)
                return False, f"Servidor rechazó pago de gasto ({resp.status_code}): {resp.text}", es_conf

            elif tipo == OP_MOV_INVENTARIO:
                subtipo = payload.get("subtipo")
                if subtipo == "COMPRA_ENTRADA":
                    endpoint = "/inventario/compras"
                elif subtipo == "AJUSTE_CONTEO":
                    endpoint = "/inventario/ajustes"
                else:
                    endpoint = "/inventario/traslados"
                resp = api.post(endpoint, json=payload, timeout=10.0)
                if self._es_duplicado_idempotente(resp):
                    return True, "", False
                if getattr(resp, "is_network_error", False):
                    return False, f"Fallo de conexión en inventario: {resp.text}", False
                es_conf = resp.status_code in (400, 403, 404, 409, 422)
                return False, f"Error en inventario ({resp.status_code}): {resp.text}", es_conf

            else:
                return False, f"Tipo de operación desconocido o no soportado: {tipo}", True
        except Exception as e:
            return False, str(e), False

    def disparar_sincronizacion_asincrona(self):
        """Inicia una ronda de sincronización en un hilo secundario sin congelar la interfaz."""
        threading.Thread(target=self.procesar_cola, daemon=True, name="VmPOS_SyncWorker").start()

    def iniciar_demonio_sincronizacion(self, intervalo_segundos: int = 15):
        """Inicia el demonio de fondo que intenta sincronizar la cola periódicamente."""
        with self._lock:
            if self._daemon_iniciado and self._daemon_thread is not None and self._daemon_thread.is_alive():
                return
            self._stop_event.clear()
            self._daemon_iniciado = True

        def _bucle():
            while not self._stop_event.wait(intervalo_segundos):
                if self._stop_event.is_set():
                    break
                try:
                    conteo = self.obtener_conteo_pendientes()
                    if self._stop_event.is_set():
                        break
                    if conteo["pendientes"] > 0 or conteo["errores"] > 0:
                        self.procesar_cola()
                except Exception as e:
                    print(f"Aviso en demonio de sincronización: {e}")
            with self._lock:
                self._daemon_iniciado = False

        t = threading.Thread(target=_bucle, daemon=True, name="VmPOS_SyncDaemon")
        self._daemon_thread = t
        t.start()

    def detener_demonio_sincronizacion(self, timeout: float = 1.5):
        """Detiene ordenadamente el hilo demonio de sincronización al cerrar el sistema."""
        self._stop_event.set()
        with self._lock:
            self._daemon_iniciado = False
            t = self._daemon_thread
            self._daemon_thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            try:
                t.join(timeout=timeout)
            except Exception:
                pass

    def agregar_observador(self, callback):
        """Agrega un listener para actualizar indicadores de estado en la UI."""
        if callable(callback) and callback not in self._listeners:
            self._listeners.append(callback)

    def remover_observador(self, callback):
        """Elimina un listener previamente registrado."""
        try:
            if callback in self._listeners:
                self._listeners.remove(callback)
        except Exception:
            pass

    def _notificar_cambio(self):
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:
                pass

    def obtener_estado_visual(self) -> Dict[str, Any]:
        """
        Retorna el estado de conectividad e información de cola para la barra superior:
        - estado: 'conectado' | 'red_local' | 'sin_servidor' | 'sincronizando' | 'offline'
        - texto: etiqueta descriptiva
        - color: color hexadecimal WCAG
        - pendientes: cantidad de operaciones pendientes
        """
        conteo = self.obtener_conteo_pendientes()
        n_pend = conteo["pendientes"] + conteo["errores"]

        if self._sincronizando_ahora:
            return {
                "estado": "sincronizando",
                "texto": f"🔄 Sincronizando ({n_pend} pendientes)...",
                "color": "#3B82F6",
                "color_bg": "#EFF6FF",
                "pendientes": n_pend
            }

        servidor_ok = api.esta_disponible()
        if servidor_ok:
            if n_pend > 0:
                return {
                    "estado": "conectado_con_cola",
                    "texto": f"🟢 En Línea • {n_pend} por sincronizar",
                    "color": "#10B981",
                    "color_bg": "#ECFDF5",
                    "pendientes": n_pend
                }
            return {
                "estado": "conectado",
                "texto": "🟢 Conectado al Servidor",
                "color": "#10B981",
                "color_bg": "#ECFDF5",
                "pendientes": 0
            }

        # Servidor no disponible: Modo Offline activo
        if n_pend > 0:
            return {
                "estado": "offline_con_pendientes",
                "texto": f"🟠 Modo Fuera de Línea • {n_pend} pendientes",
                "color": "#D97706",
                "color_bg": "#FFFBEB",
                "pendientes": n_pend
            }

        return {
            "estado": "offline",
            "texto": "🟡 Modo Fuera de Línea",
            "color": "#F59E0B",
            "color_bg": "#FEF3C7",
            "pendientes": 0
        }


# Instancia global singleton unificada bajo ambos nombres de módulo
sync_mgr = SyncManager()
sys.modules.setdefault("sync_manager", sys.modules[__name__])
sys.modules.setdefault("interface.sync_manager", sys.modules[__name__])
