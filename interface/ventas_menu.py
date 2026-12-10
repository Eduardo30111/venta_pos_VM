# ====================================================================================
#   SISTEMA DE VENTAS - VARIEDADES MARCE - VERSIÓN MEJORADA Y CORREGIDA
# ====================================================================================

import tkinter as tk
from tkinter import ttk
try:
    from interface.notificaciones import (
        messagebox,
        mostrar_advertencia,
        mostrar_error,
        registrar_evento_tecnico,
        traducir_error_usuario,
    )
except ImportError:
    from notificaciones import (
        messagebox,
        mostrar_advertencia,
        mostrar_error,
        registrar_evento_tecnico,
        traducir_error_usuario,
    )
from datetime import datetime
import os
import re
import sys
import uuid
import time
import sqlite3
import subprocess
import threading
try:
    import httpx
except ImportError:
    httpx = None
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from client.api_client import api

try:
    from database_manager import conectar_db
except ImportError:
    from interface.database_manager import conectar_db

try:
    from theme_manager import theme_mgr, aplicar_tema, calcular_geometria_segura, calcular_color_texto_optimo, crear_boton, ScrollableContainer
except ImportError:
    from interface.theme_manager import theme_mgr, aplicar_tema, calcular_geometria_segura, calcular_color_texto_optimo, crear_boton, ScrollableContainer

try:
    from interface.business_manager import business_mgr
except ImportError:
    from business_manager import business_mgr

try:
    from escpos.printer import Usb, Win32Raw
    import usb.core
    import usb.util
    IMPRESION_DISPONIBLE = True
except Exception:
    Usb = None
    Win32Raw = None
    IMPRESION_DISPONIBLE = False

try:
    from components.currency_entry import CurrencyEntry, formatear_cop
except ImportError:
    from interface.components.currency_entry import CurrencyEntry, formatear_cop

try:
    from caja_manager import (
        obtener_sesion_activa, abrir_sesion_caja, registrar_movimiento_caja, registrar_movimiento_financiero,
        normalizar_hora, normalizar_fecha
    )
except ImportError:
    from interface.caja_manager import (
        obtener_sesion_activa, abrir_sesion_caja, registrar_movimiento_caja, registrar_movimiento_financiero,
        normalizar_hora, normalizar_fecha
    )

def calcular_detalles_adicionales_orden(detalles_carrito, detalles_originales):
    """
    Compara los ítems actuales del carrito contra las líneas originales de una orden
    enviada por un operario (`Pendiente_Caja`).

    Devuelve `(detalles_adicionales, orig_faltantes)`:
    - `detalles_adicionales`: solo las líneas nuevas o incrementos de cantidad agregados en caja.
    - `orig_faltantes`: líneas originales que falten o tengan menor cantidad en el carrito.
    """
    pendientes_orig = []
    for d in detalles_originales or []:
        cod = str(d.get("item_codigo") or "").strip().upper()
        nom = str(d.get("item_nombre") or "").strip().lower()
        pre = round(float(d.get("precio_vendido", 0.0) or 0.0), 2)
        cant_val = float(d.get("cantidad", 0.0) or 0.0)
        if cant_val <= 0:
            continue
        pendientes_orig.append({
            "codigo": cod,
            "nombre": nom,
            "precio": pre,
            "restante": cant_val,
            "raw": d,
        })

    detalles_adicionales = []
    for item in detalles_carrito or []:
        cod_c = str(item.get("item_codigo") or "").strip().upper()
        nom_c = str(item.get("item_nombre") or "").strip().lower()
        pre_c = round(float(item.get("precio_vendido", 0.0) or 0.0), 2)
        cant_c = float(item.get("cantidad", 0.0) or 0.0)
        if cant_c <= 0:
            continue

        restante_linea = cant_c
        # Emparejamiento exacto (código, precio, nombre) primero; luego fallback por código y precio
        for pass_exact in (True, False):
            if restante_linea <= 1e-6:
                break
            for orig in pendientes_orig:
                if orig["restante"] <= 1e-6:
                    continue
                if pass_exact:
                    coincide = (
                        orig["codigo"] == cod_c
                        and abs(orig["precio"] - pre_c) < 0.01
                        and orig["nombre"] == nom_c
                    )
                else:
                    coincide = (
                        orig["codigo"] == cod_c
                        and abs(orig["precio"] - pre_c) < 0.01
                    )
                if coincide:
                    usado = min(restante_linea, orig["restante"])
                    orig["restante"] = round(orig["restante"] - usado, 4)
                    restante_linea = round(restante_linea - usado, 4)
                    if restante_linea <= 1e-6:
                        break

        if restante_linea > 1e-6:
            nuevo_item = dict(item)
            cant_extra = int(restante_linea) if float(restante_linea).is_integer() else round(restante_linea, 3)
            nuevo_item["cantidad"] = cant_extra
            nuevo_item["subtotal"] = round(pre_c * cant_extra, 2)
            detalles_adicionales.append(nuevo_item)

    orig_faltantes = [o["raw"] for o in pendientes_orig if o["restante"] > 1e-6]
    return detalles_adicionales, orig_faltantes


def _extraer_error_respuesta_venta(resp):
    """Extrae código HTTP y detalle crudo desde una respuesta de API de ventas."""
    if resp is None:
        return None, "Sin conexión con el servidor"
    status_code = getattr(resp, "status_code", None)
    raw_err = None
    try:
        data = resp.json()
        if isinstance(data, dict):
            raw_err = data.get("detail") or data.get("message")
        elif data is not None:
            raw_err = data
    except Exception:
        pass
    if raw_err is None:
        raw_err = getattr(resp, "text", None) or "Sin conexión con el servidor"
    return status_code, raw_err


def formatear_error_venta_usuario(error_raw, status_code=None) -> str:
    """
    Traduce respuestas HTTP o excepciones técnicas al registrar una venta
    en un mensaje concreto, directo y entendible para el usuario final.
    """
    _tit, msg, _inst = traducir_error_usuario(
        error_raw,
        contexto="ventas",
        status_code=status_code,
    )
    return msg


def guardar_venta_sqlite(
    doc_cliente,
    total,
    metodo_pago,
    detalles,
    operario_nombre="Administrador",
    cliente_id=None,
    recibido=0.0,
    cambio=0.0,
    numero_factura="",
    snapshot_negocio=None,
    pagos=None,
    fecha=None,
    hora=None,
    es_venta_atrasada=False,
    motivo_modificacion_fecha=None
):
    """Guarda la venta de forma local en SQLite (database/ventas.db) para persistencia y respaldo."""
    try:
        try:
            from database_manager import conectar_db
        except ImportError:
            from interface.database_manager import conectar_db

        try:
            from receipt_manager import asegurar_columnas_factura_ventas, guardar_snapshot_venta_sqlite
        except ImportError:
            from interface.receipt_manager import asegurar_columnas_factura_ventas, guardar_snapshot_venta_sqlite

        conn = conectar_db()
        if not conn:
            return None
        cur = conn.cursor()
        hoy_str = str(fecha).strip() if fecha else datetime.now().strftime("%Y-%m-%d")
        hora_str = str(hora).strip() if hora else datetime.now().strftime("%H:%M:%S")
        fecha_reg_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        doc = str(doc_cliente or "Consumidor Final").strip() or "Consumidor Final"

        # Obtener o vincular sesión de caja activa (OBLIGATORIO)
        activa = obtener_sesion_activa(conn=conn)
        if not activa:
            try:
                sesion_id = abrir_sesion_caja(
                    usuario=operario_nombre or "Administrador",
                    monto_inicial=0.0,
                    conn=conn
                )
            except Exception:
                sesion_id = 1
        else:
            sesion_id = activa["id"]

        # Asegurar columnas de cartera y de snapshot de factura en ventas
        asegurar_columnas_factura_ventas(conn=conn)
        cur.execute("PRAGMA table_info(ventas)")
        v_cols = [c[1] for c in cur.fetchall()]
        if "cliente_id" not in v_cols:
            try:
                cur.execute("ALTER TABLE ventas ADD COLUMN cliente_id INTEGER DEFAULT NULL")
            except Exception:
                pass
        if "saldo_pendiente" not in v_cols:
            try:
                cur.execute("ALTER TABLE ventas ADD COLUMN saldo_pendiente REAL DEFAULT 0.0")
            except Exception:
                pass
        if "fecha_registro" not in v_cols:
            try:
                cur.execute("ALTER TABLE ventas ADD COLUMN fecha_registro TEXT")
            except Exception:
                pass
        if "es_venta_atrasada" not in v_cols:
            try:
                cur.execute("ALTER TABLE ventas ADD COLUMN es_venta_atrasada INTEGER DEFAULT 0")
            except Exception:
                pass
        if "motivo_modificacion_fecha" not in v_cols:
            try:
                cur.execute("ALTER TABLE ventas ADD COLUMN motivo_modificacion_fecha TEXT")
            except Exception:
                pass

        # Si es Fiado y vino cliente_id o doc, sincronizar documento_cliente real
        cli_id_int = None
        if cliente_id is not None and str(cliente_id).strip().isdigit():
            cli_id_int = int(str(cliente_id).strip())
            try:
                cur.execute("SELECT cedula, nombre FROM clientes WHERE id = ?", (cli_id_int,))
                cr = cur.fetchone()
                if cr and cr[0]:
                    doc = str(cr[0]).strip()
                elif not cr and doc and doc != "Consumidor Final":
                    cur.execute("""
                        INSERT INTO clientes (id, cedula, nombre, permite_fiado, saldo_pendiente, fecha_registro)
                        VALUES (?, ?, ?, 1, 0.0, ?)
                    """, (cli_id_int, doc, f"Cliente #{cli_id_int}", datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
            except Exception:
                pass
        elif doc and doc != "Consumidor Final":
            try:
                cur.execute("SELECT id, cedula FROM clientes WHERE cedula = ? OR LOWER(nombre) = LOWER(?)", (doc, doc))
                cr = cur.fetchone()
                if cr:
                    cli_id_int = int(cr[0])
                    if cr[1]:
                        doc = str(cr[1]).strip()
            except Exception:
                pass

        monto_fiado_calc = 0.0
        if str(metodo_pago) == "Fiado":
            monto_fiado_calc = float(total)
        elif str(metodo_pago) == "Mixto" and pagos:
            monto_fiado_calc = sum(float(p.get("monto", 0.0) or 0.0) for p in pagos if p.get("metodo") == "Fiado")

        saldo_pend_venta = monto_fiado_calc

        cur.execute("""
            INSERT INTO ventas (
                fecha_venta, hora_venta, documento_cliente, cliente_id,
                total_venta, saldo_pendiente, metodo_pago, operario, estado, sesion_caja_id,
                fecha_registro, es_venta_atrasada, motivo_modificacion_fecha
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Completada', ?, ?, ?, ?)
        """, (hoy_str, hora_str, doc, cli_id_int, float(total), saldo_pend_venta, str(metodo_pago), str(operario_nombre), sesion_id,
              fecha_reg_str, 1 if es_venta_atrasada else 0, motivo_modificacion_fecha or ""))
        id_venta = cur.lastrowid

        # Guardar snapshot histórico inmutable del negocio y datos de cobro en la venta
        guardar_snapshot_venta_sqlite(
            id_venta=id_venta,
            numero_factura=numero_factura,
            recibido=recibido if recibido > 0 else (0.0 if str(metodo_pago) == "Fiado" else float(total)),
            cambio=cambio,
            snapshot_negocio=snapshot_negocio,
            conn=conn
        )

        detalles_enriquecidos = []
        for idx, d in enumerate(detalles, start=1):
            cod = str(d.get("item_codigo", d.get("codigo", "00000")))
            nom = str(d.get("item_nombre", d.get("nombre", "Producto")))
            pre = float(d.get("precio_vendido", d.get("precio", 0.0)))
            c_raw = float(d.get("cantidad", 1))
            cant = int(c_raw) if c_raw.is_integer() else round(c_raw, 3)
            sub = float(d.get("subtotal", pre * cant))

            # Obtener costo unitario histórico del producto en este instante exacto
            costo_unit = 0.0
            tipo_prod = str(d.get("tipo_item", "Fisico") or "Fisico")
            try:
                cur.execute("SELECT costo, tipo_producto FROM productos WHERE codigo = ?", (cod,))
                p_row = cur.fetchone()
                if p_row:
                    if p_row[0] is not None:
                        costo_unit = float(p_row[0])
                    if p_row[1]:
                        tipo_prod = str(p_row[1])
            except Exception:
                pass

            # Si es servicio, el costo de mercancía de inventario es 0
            if tipo_prod == "Servicio":
                costo_unit = 0.0

            orig_lin = d.get("origen_linea") or ("OPERARIO" if tipo_prod == "Servicio" else "VENTA")
            resp_uid = d.get("responsable_usuario_id")
            resp_nom = d.get("responsable_nombre")
            try:
                cur.execute("PRAGMA table_info(detalle_ventas)")
                det_cols_loc = {c[1] for c in cur.fetchall()}
            except Exception:
                det_cols_loc = set()

            if {"origen_linea", "responsable_usuario_id", "responsable_nombre"}.issubset(det_cols_loc):
                cur.execute("""
                    INSERT INTO detalle_ventas (
                        id_venta, codigo_producto, nombre_producto, precio_unitario, cantidad, subtotal,
                        costo_unitario, origen_linea, responsable_usuario_id, responsable_nombre
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (id_venta, cod, nom, pre, cant, sub, costo_unit, orig_lin, resp_uid, resp_nom))
            else:
                cur.execute("""
                    INSERT INTO detalle_ventas (id_venta, codigo_producto, nombre_producto, precio_unitario, cantidad, subtotal, costo_unitario)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (id_venta, cod, nom, pre, cant, sub, costo_unit))
            id_det = cur.lastrowid

            d_copy = dict(d)
            d_copy["id_detalle"] = id_det
            d_copy["tipo_item"] = "Servicio" if tipo_prod == "Servicio" else "Producto"
            d_copy["item_nombre"] = nom
            d_copy["subtotal"] = sub
            d_copy["costo_unitario"] = d.get("costo_unitario") or costo_unit
            d_copy["proveedor_id"] = d.get("proveedor_id")
            d_copy["porcentaje_comision"] = d.get("porcentaje_comision")
            d_copy["origen_linea"] = orig_lin
            d_copy["responsable_usuario_id"] = resp_uid
            d_copy["responsable_nombre"] = resp_nom
            detalles_enriquecidos.append(d_copy)

            # Registrar la Cuenta por Pagar al proveedor si el ítem (producto físico o servicio) tiene proveedor asignado
            try:
                try:
                    from interface.proveedores_manager import registrar_cxp_servicio_venta
                except ImportError:
                    from proveedores_manager import registrar_cxp_servicio_venta
                registrar_cxp_servicio_venta(
                    id_venta=id_venta,
                    detalle_item=d_copy,
                    operario_nombre=operario_nombre,
                    numero_venta=numero_factura or f"V-{id_venta:05d}",
                    fecha_str=hoy_str,
                    hora_str=hora_str,
                    conn=conn
                )
            except Exception as e_cxp:
                print(f"Aviso registrando cuenta por pagar a proveedor: {e_cxp}")

            if tipo_prod != "Servicio":
                try:
                    # Descontar de vitrina prioritariamente y mantener stock = stock_bodega + stock_vitrina
                    cur.execute("SELECT id, stock_vitrina, stock_bodega, unidad_medida FROM productos WHERE codigo = ?", (cod,))
                    p_info = cur.fetchone()
                    if p_info:
                        p_id = p_info[0]
                        sv_ant = float(p_info[1] or 0.0)
                        sb_ant = float(p_info[2] or 0.0)
                        u_med = str(p_info[3] or "Unidad")
                        sv_des = max(0.0, sv_ant - cant)
                        stock_tot = sb_ant + sv_des
                        cur.execute("""
                            UPDATE productos 
                            SET stock_vitrina = ?, stock = ? 
                            WHERE codigo = ?
                        """, (sv_des, stock_tot, cod))

                        # Registrar movimiento de Venta en el Kárdex de Inventario
                        cur.execute("""
                            INSERT INTO movimientos_inventario (
                                fecha, hora, producto_id, codigo_producto, nombre_producto,
                                tipo_movimiento, cantidad, unidad_medida, ubicacion_origen,
                                ubicacion_destino, stock_origen_ant, stock_origen_des,
                                stock_destino_ant, stock_destino_des, costo_unitario, valor_total,
                                referencia, usuario, observaciones, estado
                            ) VALUES (?, ?, ?, ?, ?, 'VENTA', ?, ?, 'VITRINA', 'CLIENTE', ?, ?, 0, 0, ?, ?, ?, ?, 'Salida por venta en mostrador', 'Completado')
                        """, (
                            hoy_str, hora_str, p_id, cod, nom,
                            cant, u_med, sv_ant, sv_des, costo_unit, costo_unit * cant,
                            f"VENTA-{id_venta}", operario_nombre
                        ))
                except Exception as e:
                    print(f"Aviso actualizando stock en venta: {e}")

        # Registrar medio de pago en libro mayor de pagos
        try:
            if pagos and str(metodo_pago) == "Mixto":
                for p_it in pagos:
                    cur.execute("""
                        INSERT INTO pagos_venta (id_venta, metodo_pago, monto, referencia, fecha, hora)
                        VALUES (?, ?, ?, '', ?, ?)
                    """, (id_venta, str(p_it.get("metodo", "Efectivo")), float(p_it.get("monto", 0.0)), hoy_str, hora_str))
            else:
                cur.execute("""
                    INSERT INTO pagos_venta (id_venta, metodo_pago, monto, referencia, fecha, hora)
                    VALUES (?, ?, ?, '', ?, ?)
                """, (id_venta, str(metodo_pago), float(total), hoy_str, hora_str))
        except Exception:
            pass

        # Asegurar commit previo para evitar bloqueo de SQLite durante sincronización de caja
        conn.commit()

        # Impacto contable en libro central según método de pago
        # Si es venta atrasada, sincronizar_caja se desactiva para no alterar el arqueo físico de hoy
        sinc_caja_efectivo = not bool(es_venta_atrasada)
        try:
            if str(metodo_pago) == "Mixto" and pagos:
                for p_it in pagos:
                    m_n = p_it.get("metodo")
                    m_v = float(p_it.get("monto", 0.0) or 0.0)
                    if m_v <= 0:
                        continue
                    if m_n == "Efectivo":
                        registrar_movimiento_financiero(
                            tipo="VENTA_EFECTIVO",
                            concepto=f"Venta mixta en efectivo #{id_venta}",
                            monto=m_v,
                            metodo_pago="Efectivo",
                            cuenta_afectada="CAJA_FISICA",
                            usuario=operario_nombre,
                            referencia_origen=f"VENTA-{id_venta}",
                            sesion_id=sesion_id,
                            conn=conn,
                            sincronizar_caja=sinc_caja_efectivo
                        )
                    elif m_n == "Transferencia":
                        registrar_movimiento_financiero(
                            tipo="VENTA_TRANSFERENCIA",
                            concepto=f"Venta mixta por transferencia #{id_venta}",
                            monto=m_v,
                            metodo_pago="Transferencia",
                            cuenta_afectada="BANCO_TRANSFERENCIA",
                            usuario=operario_nombre,
                            referencia_origen=f"VENTA-{id_venta}",
                            sesion_id=sesion_id,
                            conn=conn,
                            sincronizar_caja=False
                        )
                    elif m_n == "Fiado":
                        registrar_movimiento_financiero(
                            tipo="VENTA_CREDITO",
                            concepto=f"Venta mixta a crédito/fiado #{id_venta} - {doc}",
                            monto=m_v,
                            metodo_pago="Fiado",
                            cuenta_afectada="CARTERA_CLIENTES",
                            usuario=operario_nombre,
                            referencia_origen=f"VENTA-{id_venta}",
                            sesion_id=sesion_id,
                            conn=conn,
                            sincronizar_caja=False
                        )
                        try:
                            if cli_id_int is not None:
                                cur.execute("UPDATE clientes SET saldo_pendiente = COALESCE(saldo_pendiente, 0.0) + ? WHERE id = ?", (m_v, cli_id_int))
                            elif doc and doc != "Consumidor Final":
                                cur.execute("UPDATE clientes SET saldo_pendiente = COALESCE(saldo_pendiente, 0.0) + ? WHERE cedula = ? OR LOWER(nombre) = LOWER(?)", (m_v, doc, doc))
                        except Exception as e_fiado:
                            print(f"Aviso actualizando deuda de cliente en venta mixta: {e_fiado}")
            elif str(metodo_pago) == "Efectivo":
                registrar_movimiento_financiero(
                    tipo="VENTA_EFECTIVO",
                    concepto=f"Venta en efectivo #{id_venta}",
                    monto=float(total),
                    metodo_pago="Efectivo",
                    cuenta_afectada="CAJA_FISICA",
                    usuario=operario_nombre,
                    referencia_origen=f"VENTA-{id_venta}",
                    sesion_id=sesion_id,
                    conn=conn,
                    sincronizar_caja=sinc_caja_efectivo
                )
            elif str(metodo_pago) == "Transferencia":
                registrar_movimiento_financiero(
                    tipo="VENTA_TRANSFERENCIA",
                    concepto=f"Venta por transferencia #{id_venta}",
                    monto=float(total),
                    metodo_pago="Transferencia",
                    cuenta_afectada="BANCO_TRANSFERENCIA",
                    usuario=operario_nombre,
                    referencia_origen=f"VENTA-{id_venta}",
                    sesion_id=sesion_id,
                    conn=conn,
                    sincronizar_caja=False
                )
            elif str(metodo_pago) == "Fiado":
                registrar_movimiento_financiero(
                    tipo="VENTA_CREDITO",
                    concepto=f"Venta fiada/crédito #{id_venta} - {doc}",
                    monto=float(total),
                    metodo_pago="Fiado",
                    cuenta_afectada="CARTERA_CLIENTES",
                    usuario=operario_nombre,
                    referencia_origen=f"VENTA-{id_venta}",
                    sesion_id=sesion_id,
                    conn=conn,
                    sincronizar_caja=False
                )
                try:
                    if cli_id_int is not None:
                        cur.execute("UPDATE clientes SET saldo_pendiente = COALESCE(saldo_pendiente, 0.0) + ? WHERE id = ?", (float(total), cli_id_int))
                    elif doc and doc != "Consumidor Final":
                        cur.execute("UPDATE clientes SET saldo_pendiente = COALESCE(saldo_pendiente, 0.0) + ? WHERE cedula = ? OR LOWER(nombre) = LOWER(?)", (float(total), doc, doc))
                except Exception as e_fiado:
                    print(f"Aviso actualizando deuda de cliente: {e_fiado}")
        except Exception as e_fin:
            print(f"Aviso registrando movimiento financiero: {e_fin}")

        conn.commit()
        conn.close()

        # Procesar devengo de jornada (1ª venta del día) y comisiones de forma idempotente
        try:
            try:
                from nomina_manager import procesar_venta_nomina_y_comisiones
            except ImportError:
                from interface.nomina_manager import procesar_venta_nomina_y_comisiones
            procesar_venta_nomina_y_comisiones(
                id_venta=id_venta,
                operario_nombre=str(operario_nombre),
                total_venta=float(total),
                metodo_pago=str(metodo_pago),
                detalles_payload=detalles_enriquecidos,
                fecha=hoy_str
            )
        except Exception as e_nom_v:
            print(f"Aviso procesando nómina/comisiones de venta #{id_venta}: {e_nom_v}")

        print(f"✅ Venta local #{id_venta} registrada en SQLite por {operario_nombre} (${total:,.0f} COP)")
        return id_venta
    except Exception as e:
        print(f"Aviso guardando venta local en SQLite: {e}")
        return None

class PrinterManager:
    """Manejador de impresoras con configuración automática"""
    
    def __init__(self):
        self.printer = None
        self.printer_type = None
        self.config_exitosa = None
        self.ultima_factura = None  # Guardar última factura para reimpresión
    
    def conectar_impresora(self):
        """Conecta automáticamente usando el método que funcione"""
        # Configuraciones comunes de impresoras térmicas
        configs = [
            # DIG ISH58 / XP-58 - TU IMPRESORA ESPECÍFICA
            {"vid": 0x0fe6, "pid": 0x811e, "in_ep": 0x82, "out_ep": 0x01, "model": "DIG_ISH58"},
            {"vid": 0x0fe6, "pid": 0x811f, "in_ep": 0x82, "out_ep": 0x01, "model": "DIG_ISH58"}, 
            {"vid": 0x0fe6, "pid": 0x811d, "in_ep": 0x82, "out_ep": 0x01, "model": "DIG_ISH58"},
            # XP-58 genérico
            {"vid": 0x1fc9, "pid": 0x2016, "in_ep": 0x82, "out_ep": 0x01, "model": "XP58"},
            {"vid": 0x04b8, "pid": 0x0e28, "in_ep": 0x82, "out_ep": 0x01, "model": "XP58"},
            # DigitalPOS otros modelos
            {"vid": 0x0fe6, "pid": 0x811e, "in_ep": 0x82, "out_ep": 0x01},
            {"vid": 0x0fe6, "pid": 0x811f, "in_ep": 0x82, "out_ep": 0x01},
            {"vid": 0x0fe6, "pid": 0x811d, "in_ep": 0x82, "out_ep": 0x01},
            # Gprinter GP-58
            {"vid": 0x0416, "pid": 0x5011, "in_ep": 0x82, "out_ep": 0x01},
            {"vid": 0x0416, "pid": 0x5011, "in_ep": 0x81, "out_ep": 0x02},
            # Epson
            {"vid": 0x04b8, "pid": 0x0202, "in_ep": 0x82, "out_ep": 0x01},
            {"vid": 0x04b8, "pid": 0x0e15, "in_ep": 0x82, "out_ep": 0x01},
        ]
        
        print("🔍 Detectando impresora...")
        
        # Intentar conexión USB directa
        devices = usb.core.find(find_all=True)
        for device in devices:
            if device.bDeviceClass == 7:  # Clase de impresora
                vid, pid = device.idVendor, device.idProduct
                print(f"📱 Probando impresora: VID={hex(vid)}, PID={hex(pid)}")
                
                # Probar configuraciones conocidas
                for config in configs:
                    if config["vid"] == vid and config["pid"] == pid:
                        if self._probar_config_usb(config):
                            return True
                
                # Probar configuración genérica
                config_generica = {"vid": vid, "pid": pid, "in_ep": 0x82, "out_ep": 0x01}
                if self._probar_config_usb(config_generica):
                    return True
        
        # Intentar conexión Windows
        return self._conectar_windows()
    
    def _probar_config_usb(self, config):
        """Prueba una configuración USB específica"""
        try:
            printer = Usb(
                idVendor=config["vid"],
                idProduct=config["pid"],
                timeout=5000,
                in_ep=config["in_ep"],
                out_ep=config["out_ep"]
            )
            
            # Test básico
            printer.text("")
            
            self.printer = printer
            self.printer_type = "USB"
            self.config_exitosa = config
            
            # Detectar si es DIG ISH58/XP-58 para manejo especial
            if config.get("model") in ["DIG_ISH58", "XP58"] or config["vid"] == 0x0fe6:
                print(f"✅ Conexión USB exitosa - DIG ISH58/XP-58: {hex(config['vid'])}:{hex(config['pid'])}")
                self.is_dig_ish58 = True
            else:
                print(f"✅ Conexión USB exitosa: {hex(config['vid'])}:{hex(config['pid'])}")
                self.is_dig_ish58 = False
            
            return True
            
        except Exception as e:
            print(f"❌ Config fallida: {str(e)[:30]}...")
            return False
    
    def _conectar_windows(self):
        """Intenta conexión usando driver Windows"""
        try:
            import win32print
            printers = [p[2] for p in win32print.EnumPrinters(win32print.PRINTER_ENUM_LOCAL)]
            
            if printers:
                printer = Win32Raw(printers[0])
                self.printer = printer
                self.printer_type = "Windows"
                print(f"✅ Conexión Windows: {printers[0]}")
                return True
                
        except Exception as e:
            print(f"❌ Error Windows: {e}")
            
        return False
    
    def imprimir_factura(self, factura_data, callback=None, config_override=None):
        """Imprime factura usando el motor unificado (58mm, 80mm, A4, logo y caracteres español)."""
        try:
            from receipt_manager import (
                imprimir_factura_unificada,
                normalizar_datos_factura,
                generar_texto_factura,
                _imagen_a_escpos_raster,
                _codificar_texto_escpos
            )
        except ImportError:
            from interface.receipt_manager import (
                imprimir_factura_unificada,
                normalizar_datos_factura,
                generar_texto_factura,
                _imagen_a_escpos_raster,
                _codificar_texto_escpos
            )

        self.ultima_factura = dict(factura_data) if isinstance(factura_data, dict) else factura_data
        ok, msg = imprimir_factura_unificada(factura_data, config_override=config_override)
        if ok:
            if callback:
                callback(True, msg)
            return True

        # Fallback al objeto self.printer si ya estaba conectado en sesión
        if self.printer:
            try:
                norm = normalizar_datos_factura(factura_data)
                cfg = business_mgr.obtener_config_impresora()
                if isinstance(config_override, dict):
                    cfg.update(config_override)
                fmt = cfg.get("formato_papel", "58mm")
                if fmt not in ("58mm", "80mm"):
                    fmt = "58mm"
                neg = norm["negocio"]
                logo_b = b""
                if cfg.get("mostrar_logo", True) and neg.get("logo_path"):
                    logo_b = _imagen_a_escpos_raster(neg["logo_path"], max_width_dots=240 if fmt == "58mm" else 360)
                txt_b = _codificar_texto_escpos(generar_texto_factura(norm, formato=fmt, config_impresora=cfg) + "\n\n\n")
                corte_b = b"\x1D\x56\x41\x03" if cfg.get("corte_automatico", True) else b""
                self.printer._raw(b"\x1B\x40" + logo_b + txt_b + corte_b)
                if callback:
                    callback(True, "Factura impresa por conexión directa")
                return True
            except Exception as e_fb:
                msg = f"{msg} ({e_fb})"

        if callback:
            callback(False, msg)
        return False
    
    def reimprimir_ultima_factura(self):
        """Reimprime la última factura guardada"""
        if not self.ultima_factura:
            raise Exception("No hay factura previa para reimprimir")
        
        print("🔄 Reimprimiendo última factura...")
        self.imprimir_factura(self.ultima_factura)
    
    def abrir_caja_registradora(self):
        """Abre la caja registradora enviando comando ESC/POS multi-compatible."""
        try:
            try:
                from interface.receipt_manager import pulsar_apertura_cajon
            except ImportError:
                from receipt_manager import pulsar_apertura_cajon
            ok, _ = pulsar_apertura_cajon()
            if ok:
                return True
        except Exception:
            pass

        if self.printer:
            try:
                try:
                    from interface.receipt_manager import construir_comando_cajon
                except ImportError:
                    from receipt_manager import construir_comando_cajon
                self.printer._raw(construir_comando_cajon())
                return True
            except Exception:
                pass
        return False

# ====================================================================================
#   VENTANAS INDEPENDIENTES: CATÁLOGO INTELIGENTE Y VENTAS DE OPERARIOS
# ====================================================================================

class VentanaCatalogo:
    """Ventana independiente no bloqueante para el Catálogo de Productos y Servicios con Buscador Inteligente."""

    def __init__(self, app):
        self.app = app
        self.top = tk.Toplevel(self.app.ventana)
        self.es_operario = getattr(app, "es_operario", False)
        titulo_cat = (
            f"{business_mgr.nombre} - Mis Servicios (Operario)"
            if self.es_operario
            else f"{business_mgr.nombre} - Catálogo de Productos y Servicios"
        )
        self.top.title(titulo_cat)
        self.top.protocol("WM_DELETE_WINDOW", self.cerrar)
        self.t = aplicar_tema(self.top)
        self.top.configure(bg=self.t["bg_app"])
        calcular_geometria_segura(self.top, 980, 620, 750, 460)

        self.busqueda_var = tk.StringVar()
        self.tipo_var = tk.StringVar(value="Servicio" if self.es_operario else "Todos")
        self.incluir_servicios_operarios_var = tk.BooleanVar(value=False)
        if not self.es_operario and hasattr(app, "obtener_productos"):
            try:
                app.productos_inventario = app.obtener_productos(incluir_servicios_operarios=False)
            except Exception:
                pass
        self._items_catalogo_actuales = list(getattr(app, "productos_inventario", []) or [])
        self._debounce_id = None

        self._crear_ui()
        self.filtrar_catalogo()

    def _crear_ui(self):
        bg_h = self.t["bg_header"]
        fg_h = self.t["text_header"]
        bg_panel = self.t["bg_surface"]
        bg_panel_head = self.t["bg_surface_alt"]
        fg_main = self.t["text_main"]
        fg_muted = self.t["text_muted"]

        # 1. Header
        header = tk.Frame(self.top, bg=bg_h)
        header.pack(side="top", fill="x")
        tk.Label(
            header,
            text="🛎️ CATÁLOGO PRIVADO DE MIS SERVICIOS" if self.es_operario else "📦 CATÁLOGO DE PRODUCTOS Y SERVICIOS",
            font=("Segoe UI", 12, "bold"),
            bg=bg_h,
            fg=fg_h,
        ).pack(side="left", padx=15, pady=8)

        crear_boton(
            header,
            "Refrescar",
            command=self.refrescar_datos,
            tipo="info",
            icono="🔄",
            tam_fuente=9,
            pady=2,
            padx=8,
        ).pack(side="right", padx=12, pady=6)

        if self.es_operario:
            crear_boton(
                header,
                "Gestionar Mis Servicios",
                command=lambda: self.app._abrir_gestor_servicios_operario(
                    parent_ref=self.top, on_saved=self.refrescar_datos
                ),
                tipo="warning",
                icono="🛠️",
                tam_fuente=9,
                pady=2,
                padx=8,
            ).pack(side="right", padx=4, pady=6)

        # 2. Barra de Búsqueda y Filtros
        filtro_frame = tk.Frame(self.top, bg=bg_panel, bd=1, relief="solid")
        filtro_frame.pack(side="top", fill="x", padx=12, pady=(8, 4))

        # Selector de Tipo
        tipo_box = tk.Frame(filtro_frame, bg=bg_panel)
        tipo_box.pack(side="left", padx=10, pady=6)
        tk.Label(tipo_box, text="Tipo:", font=("Segoe UI", 9, "bold"), bg=bg_panel, fg=fg_main).pack(side="left", padx=(0, 4))
        opciones_tipo = [("Servicio", "🛎️ Mis Servicios")] if self.es_operario else [("Todos", "📑 Todos"), ("Fisico", "📦 Físicos"), ("Servicio", "🛎️ Servicios")]
        for val, txt in opciones_tipo:
            rb = tk.Radiobutton(
                tipo_box,
                text=txt,
                variable=self.tipo_var,
                value=val,
                bg=bg_panel,
                activebackground=bg_panel,
                font=("Segoe UI", 9, "bold"),
                fg=fg_main,
                selectcolor=bg_panel_head,
                command=self.filtrar_catalogo,
            )
            rb.pack(side="left", padx=3)

        if not self.es_operario:
            self.chk_servicios_operarios = tk.Checkbutton(
                filtro_frame,
                text="Servicios de operarios",
                variable=self.incluir_servicios_operarios_var,
                bg=bg_panel,
                activebackground=bg_panel,
                font=("Segoe UI", 9, "bold"),
                fg=fg_main,
                selectcolor=bg_panel_head,
                cursor="hand2",
                command=self._on_toggle_servicios_operarios,
            )
            self.chk_servicios_operarios.pack(side="left", padx=(6, 4), pady=6)

        # Buscador inteligente multi-criterio
        busq_box = tk.Frame(filtro_frame, bg=bg_panel)
        busq_box.pack(side="left", fill="x", expand=True, padx=10, pady=6)
        tk.Label(busq_box, text="🔍", font=("Segoe UI", 11), bg=bg_panel, fg=fg_main).pack(side="left", padx=(0, 4))

        self.entry_busqueda = tk.Entry(
            busq_box,
            textvariable=self.busqueda_var,
            font=("Segoe UI", 10),
            bg=self.t["input_bg"],
            fg=self.t["input_fg"],
            insertbackground=self.t["input_insert"],
            bd=1,
            relief="solid",
        )
        self.entry_busqueda.pack(side="left", fill="x", expand=True, ipady=3)
        self.entry_busqueda.focus_set()

        def _on_search_changed(*args):
            if self._debounce_id:
                try:
                    self.top.after_cancel(self._debounce_id)
                except Exception:
                    pass
            self._debounce_id = self.top.after(140, self.filtrar_catalogo)

        self.busqueda_var.trace_add("write", _on_search_changed)

        btn_limpiar = crear_boton(
            filtro_frame,
            "Limpiar Filtros",
            command=self.limpiar_filtros,
            tipo="secondary",
            icono="🧹",
            tam_fuente=9,
            pady=2,
            padx=8,
        )
        btn_limpiar.pack(side="right", padx=10, pady=6)

        # 3. Contenedor de la Tabla
        table_frame = tk.Frame(self.top, bg=bg_panel, bd=1, relief="solid")
        table_frame.pack(side="top", fill="both", expand=True, padx=12, pady=4)

        cols = ("Código", "Nombre", "Tipo", "Categoría", "Stock", "Precio")
        self.tabla = ttk.Treeview(table_frame, columns=cols, show="headings", selectmode="browse")
        anchos = {"Código": 110, "Nombre": 320, "Tipo": 90, "Categoría": 140, "Stock": 90, "Precio": 130}
        alineaciones = {"Código": "center", "Nombre": "w", "Tipo": "center", "Categoría": "center", "Stock": "center", "Precio": "e"}

        for col in cols:
            self.tabla.heading(col, text=col)
            self.tabla.column(col, width=anchos.get(col, 100), anchor=alineaciones.get(col, "center"))

        sc_y = ttk.Scrollbar(table_frame, orient="vertical", command=self.tabla.yview)
        sc_x = ttk.Scrollbar(table_frame, orient="horizontal", command=self.tabla.xview)
        self.tabla.configure(yscrollcommand=sc_y.set, xscrollcommand=sc_x.set)

        self.tabla.grid(row=0, column=0, sticky="nsew")
        sc_y.grid(row=0, column=1, sticky="ns")
        sc_x.grid(row=1, column=0, sticky="ew")
        table_frame.grid_rowconfigure(0, weight=1)
        table_frame.grid_columnconfigure(0, weight=1)

        self.tabla.bind("<Double-1>", self.agregar_al_carrito)
        self.tabla.bind("<Return>", self.agregar_al_carrito)
        self.top.bind("<Escape>", lambda e: self.cerrar())

        # 4. Footer con info y acciones
        footer = tk.Frame(self.top, bg=bg_panel_head, bd=1, relief="solid")
        footer.pack(side="bottom", fill="x", padx=12, pady=(2, 8))

        self.lbl_info = tk.Label(
            footer,
            text="💡 Doble clic o Enter para agregar producto al carrito  |  0 ítems encontrados",
            font=("Segoe UI", 9, "italic"),
            bg=bg_panel_head,
            fg=fg_muted,
        )
        self.lbl_info.pack(side="left", padx=10, pady=6)

        btn_cerrar = crear_boton(footer, "Cerrar (Esc)", command=self.cerrar, tipo="secondary", icono="✖", tam_fuente=9)
        btn_cerrar.pack(side="right", padx=8, pady=4)

        btn_add = crear_boton(footer, "Agregar al Carrito (Enter)", command=self.agregar_al_carrito, tipo="success", icono="➕", tam_fuente=9)
        btn_add.pack(side="right", padx=4, pady=4)

    def _on_toggle_servicios_operarios(self):
        incluir = bool(self.incluir_servicios_operarios_var.get()) and (not self.es_operario)
        if incluir:
            self._items_catalogo_actuales = self.app.obtener_productos(incluir_servicios_operarios=True)
        else:
            self._items_catalogo_actuales = []
            self.app.productos_inventario = self.app.obtener_productos(incluir_servicios_operarios=False)
            self._items_catalogo_actuales = list(self.app.productos_inventario)
        self.filtrar_catalogo()

    def refrescar_datos(self):
        incluir = bool(self.incluir_servicios_operarios_var.get()) and (not self.es_operario)
        if incluir:
            self._items_catalogo_actuales = self.app.obtener_productos(incluir_servicios_operarios=True)
        else:
            self._items_catalogo_actuales = []
            self.app.refrescar_catalogo_central()
            self._items_catalogo_actuales = list(self.app.productos_inventario)
        self.filtrar_catalogo()

    def limpiar_filtros(self):
        self.busqueda_var.set("")
        self.tipo_var.set("Servicio" if self.es_operario else "Todos")
        if self.incluir_servicios_operarios_var.get():
            self.incluir_servicios_operarios_var.set(False)
            self._items_catalogo_actuales = []
            self.app.productos_inventario = self.app.obtener_productos(incluir_servicios_operarios=False)
            self._items_catalogo_actuales = list(self.app.productos_inventario)
        self.entry_busqueda.focus_set()
        self.filtrar_catalogo()

    def filtrar_catalogo(self):
        try:
            from interface.table_filter_sorter import normalizar_texto
        except ImportError:
            try:
                from table_filter_sorter import normalizar_texto
            except ImportError:
                def normalizar_texto(t):
                    return str(t or "").lower().strip()

        query_norm = normalizar_texto(self.busqueda_var.get())
        tipo_sel = self.tipo_var.get().strip()
        incluir_op = bool(self.incluir_servicios_operarios_var.get()) and (not self.es_operario)

        self.tabla.delete(*self.tabla.get_children())
        if incluir_op:
            prods = list(getattr(self, "_items_catalogo_actuales", []) or [])
        else:
            prods = [
                p for p in (getattr(self.app, "productos_inventario", []) or [])
                if self.es_operario or not self.app._es_servicio_privado_operario(p)
            ]
            self._items_catalogo_actuales = prods
        total_coincidencias = 0

        for p in prods:
            cod = str(p[0] or "").strip()
            nom = str(p[1] or "").strip()
            stock = p[2]
            precio = p[3]
            t_prod = p[4]
            es_var = p[8] if len(p) > 8 else False
            cod_barras = str(p[10] or "").strip() if len(p) > 10 else ""
            cat = str(p[11] or "").strip() if len(p) > 11 else ""
            prov = str(p[12] or "").strip() if len(p) > 12 else ""
            marca = str(p[13] or "").strip() if len(p) > 13 else ""
            desc = str(p[14] or "").strip() if len(p) > 14 else ""
            op_nom = str(p[16] or "").strip() if len(p) > 16 else ""

            # Garantizar ocultación absoluta si la casilla está desmarcada
            if (not self.es_operario) and (not incluir_op) and self.app._es_servicio_privado_operario(p):
                continue

            # Filtro por tipo
            if tipo_sel != "Todos" and t_prod != tipo_sel:
                continue

            # Filtro por texto multi-criterio normalizado sin acentos
            if query_norm:
                campo_completo = f"{cod} {nom} {cod_barras} {cat} {prov} {marca} {desc} {t_prod} {op_nom}"
                if query_norm not in normalizar_texto(campo_completo):
                    continue

            precio_str = "Variable" if es_var else self.app.formato_peso(precio)
            stock_str = "—" if t_prod == "Servicio" else str(stock)
            nom_disp = f"{nom} [Op: {op_nom}]" if op_nom and (not self.es_operario) else nom
            cat_disp = f"{cat or 'Servicios'} (Op: {op_nom})" if op_nom and (not self.es_operario) else (cat or "General")

            self.tabla.insert(
                "",
                tk.END,
                text=cod,
                values=(
                    cod,
                    nom_disp,
                    t_prod,
                    cat_disp,
                    stock_str,
                    precio_str,
                ),
            )
            total_coincidencias += 1

        if hasattr(self, "lbl_info"):
            self.lbl_info.config(
                text=f"💡 Doble clic o Enter para agregar producto al carrito  |  {total_coincidencias} ítems encontrados"
            )

    def agregar_al_carrito(self, event=None):
        if not self.app.verificar_caja_abierta("agregar productos del catálogo"):
            return
        sel = self.tabla.selection()
        if not sel:
            return
        cod = self.tabla.item(sel[0], "text")
        fuente = list(getattr(self, "_items_catalogo_actuales", []) or []) + list(getattr(self.app, "productos_inventario", []) or [])
        producto = next(
            (
                p
                for p in fuente
                if str(p[0]) == str(cod) or str(p[0]).zfill(5) == str(cod).zfill(5)
            ),
            None,
        )
        if not producto:
            return

        if len(producto) > 16 and producto[16]:
            if not hasattr(self.app, "_servicios_operarios_extra_cache"):
                self.app._servicios_operarios_extra_cache = {}
            self.app._servicios_operarios_extra_cache[str(producto[0]).strip().upper()] = producto

        tipo_prod = producto[4]
        es_var = producto[8] if len(producto) > 8 else False
        precio = producto[3]

        if producto[2] > 0 or tipo_prod == "Servicio":
            if es_var:
                precio_ingresado = self.app.solicitar_precio_variable(producto[1], precio, parent=self.top)
                if precio_ingresado is None:
                    return
                precio = precio_ingresado
            self.app.agregar_producto(producto[0], producto[1], precio)
        else:
            messagebox.showwarning(
                "Sin Stock",
                f"El producto '{producto[1]}' no tiene stock disponible en vitrina.",
                parent=self.top,
            )

    def cerrar(self):
        if getattr(self, "_debounce_id", None):
            try:
                if self.top.winfo_exists():
                    self.top.after_cancel(self._debounce_id)
            except Exception:
                pass
            self._debounce_id = None
        if hasattr(self.app, "ventana_catalogo_instancia"):
            self.app.ventana_catalogo_instancia = None
        try:
            self.top.destroy()
        except Exception:
            pass


class VentanaOperarios:
    """Ventana independiente para consultar, atender y procesar pedidos pendientes de operarios."""

    def __init__(self, app):
        self.app = app
        self.top = tk.Toplevel(self.app.ventana)
        self.top.title(f"{business_mgr.nombre} - Ventas de Operarios")
        self.top.protocol("WM_DELETE_WINDOW", self.cerrar)
        self.t = aplicar_tema(self.top)
        self.top.configure(bg=self.t["bg_app"])
        calcular_geometria_segura(self.top, 780, 520, 620, 400)

        self._crear_ui()
        self.actualizar_tabla(list(self.app.ventas_pendientes_cache.values()))

    def _crear_ui(self):
        bg_h = self.t["bg_header"]
        fg_h = self.t["text_header"]
        bg_panel = self.t["bg_surface"]
        bg_panel_head = self.t["bg_surface_alt"]
        fg_main = self.t["text_main"]
        fg_muted = self.t["text_muted"]

        # Header
        header = tk.Frame(self.top, bg=bg_h)
        header.pack(side="top", fill="x")
        tk.Label(
            header,
            text="📥 VENTAS Y PEDIDOS DE OPERARIOS",
            font=("Segoe UI", 12, "bold"),
            bg=bg_h,
            fg=fg_h,
        ).pack(side="left", padx=15, pady=8)

        self.lbl_badge = tk.Label(
            header,
            text="🟢 0 Órdenes",
            font=("Segoe UI", 9, "bold"),
            bg="#16A34A",
            fg="white",
            padx=8,
            pady=2,
        )
        self.lbl_badge.pack(side="left", padx=6)

        crear_boton(
            header,
            "Refrescar",
            command=self.app.actualizar_ventas_operarios,
            tipo="info",
            icono="🔄",
            tam_fuente=9,
            pady=2,
            padx=8,
        ).pack(side="right", padx=12, pady=6)

        # Contenedor Tabla
        table_frame = tk.Frame(self.top, bg=bg_panel, bd=1, relief="solid")
        table_frame.pack(side="top", fill="both", expand=True, padx=12, pady=(8, 4))

        cols = ("Venta", "Operario", "Total", "Hora")
        self.tabla = ttk.Treeview(table_frame, columns=cols, show="headings", selectmode="browse")
        anchos = {"Venta": 110, "Operario": 240, "Total": 140, "Hora": 110}

        for c in cols:
            self.tabla.heading(c, text=c)
            self.tabla.column(c, width=anchos.get(c, 100), anchor="center")

        sc_y = ttk.Scrollbar(table_frame, orient="vertical", command=self.tabla.yview)
        sc_x = ttk.Scrollbar(table_frame, orient="horizontal", command=self.tabla.xview)
        self.tabla.configure(yscrollcommand=sc_y.set, xscrollcommand=sc_x.set)

        self.tabla.grid(row=0, column=0, sticky="nsew")
        sc_y.grid(row=0, column=1, sticky="ns")
        sc_x.grid(row=1, column=0, sticky="ew")
        table_frame.grid_rowconfigure(0, weight=1)
        table_frame.grid_columnconfigure(0, weight=1)

        self.tabla.bind("<Double-1>", self.atender_orden)
        self.tabla.bind("<Return>", self.atender_orden)
        self.top.bind("<Escape>", lambda e: self.cerrar())

        # Footer acciones
        footer = tk.Frame(self.top, bg=bg_panel_head, bd=1, relief="solid")
        footer.pack(side="bottom", fill="x", padx=12, pady=(2, 8))

        tk.Label(
            footer,
            text="💡 Seleccione un pedido para atenderlo y cobrarlo en caja",
            font=("Segoe UI", 9, "italic"),
            bg=bg_panel_head,
            fg=fg_muted,
        ).pack(side="left", padx=10, pady=6)

        btn_cerrar = crear_boton(footer, "Cerrar (Esc)", command=self.cerrar, tipo="secondary", icono="✖", tam_fuente=9)
        btn_cerrar.pack(side="right", padx=6, pady=4)

        btn_rechazar = crear_boton(footer, "Rechazar Pedido", command=self.rechazar_orden, tipo="danger", icono="❌", tam_fuente=9)
        btn_rechazar.pack(side="right", padx=6, pady=4)

        btn_devolver = crear_boton(footer, "Devolver al Operario", command=self.devolver_orden, tipo="warning", icono="↩️", tam_fuente=9)
        btn_devolver.pack(side="right", padx=6, pady=4)

        btn_atender = crear_boton(footer, "Atender Pedido (Enter)", command=self.atender_orden, tipo="success", icono="📥", tam_fuente=9)
        btn_atender.pack(side="right", padx=6, pady=4)

    def actualizar_tabla(self, ventas):
        sel_prev = self.tabla.selection()
        sel_id = self.tabla.item(sel_prev[0], "text") if sel_prev else None

        self.tabla.delete(*self.tabla.get_children())
        cant = len(ventas)
        for v in ventas:
            v_id = v.get("id")
            num = v.get("numero", f"ID {v_id}")
            operario = v.get("operario_nombre", f"Operario {v.get('usuario_id')}")
            total_fmt = self.app.formato_peso(v.get("total", 0.0))
            hora = v.get("hora", "")
            item_row = self.tabla.insert("", tk.END, text=str(v_id), values=(num, operario, total_fmt, hora))
            if sel_id and str(v_id) == str(sel_id):
                self.tabla.selection_set(item_row)

        if hasattr(self, "lbl_badge"):
            if cant > 0:
                self.lbl_badge.config(text=f"🔴 {cant} Órdenes Pendientes", bg="#DC2626")
            else:
                self.lbl_badge.config(text="🟢 0 Órdenes", bg="#16A34A")

    def atender_orden(self, event=None):
        sel = self.tabla.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Seleccione una orden de la lista para atender.", parent=self.top)
            return
        v_id_str = self.tabla.item(sel[0], "text")
        try:
            v_id = int(v_id_str)
        except Exception:
            return
        ok = self.app.cargar_orden_operario_por_id(v_id)
        if ok:
            self.cerrar()

    def rechazar_orden(self):
        sel = self.tabla.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Seleccione una orden para rechazar.", parent=self.top)
            return
        v_id_str = self.tabla.item(sel[0], "text")
        try:
            v_id = int(v_id_str)
        except Exception:
            return
        self.app.descartar_orden_operario_por_id(v_id)

    def devolver_orden(self):
        sel = self.tabla.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Seleccione una orden para devolver al operario.", parent=self.top)
            return
        v_id_str = self.tabla.item(sel[0], "text")
        try:
            v_id = int(v_id_str)
        except Exception:
            return
        if self.app.devolver_orden_operario_por_id(v_id, parent_win=self.top):
            self.actualizar_tabla(list(self.app.ventas_pendientes_cache.values()))

    def cerrar(self):
        if hasattr(self.app, "ventana_operarios_instancia"):
            self.app.ventana_operarios_instancia = None
        try:
            self.top.destroy()
        except Exception:
            pass


class VentanaOrdenesDevueltas:
    """Ventana para que el operario consulte, corrija y reenvíe órdenes devueltas desde Caja."""

    def __init__(self, app):
        self.app = app
        self.top = tk.Toplevel(self.app.ventana)
        self.top.title(f"{business_mgr.nombre} - Órdenes Devueltas para Corrección")
        self.top.protocol("WM_DELETE_WINDOW", self.cerrar)
        self.t = aplicar_tema(self.top)
        self.top.configure(bg=self.t["bg_app"])
        calcular_geometria_segura(self.top, 820, 480, 640, 380)

        self._crear_ui()
        self.actualizar_tabla(list(getattr(self.app, "ordenes_devueltas_cache", {}).values()))

    def _crear_ui(self):
        bg_h = self.t["bg_header"]
        fg_h = self.t["text_header"]
        bg_panel = self.t["bg_surface"]
        bg_panel_head = self.t["bg_surface_alt"]
        fg_muted = self.t["text_muted"]

        header = tk.Frame(self.top, bg=bg_h)
        header.pack(side="top", fill="x")
        tk.Label(
            header,
            text="↩️ ÓRDENES DEVUELTAS POR CAJA",
            font=("Segoe UI", 12, "bold"),
            bg=bg_h,
            fg=fg_h,
        ).pack(side="left", padx=15, pady=8)

        crear_boton(
            header,
            "Refrescar",
            command=self.app.actualizar_ordenes_devueltas_operario,
            tipo="info",
            icono="🔄",
            tam_fuente=9,
            pady=2,
            padx=8,
        ).pack(side="right", padx=12, pady=6)

        table_frame = tk.Frame(self.top, bg=bg_panel, bd=1, relief="solid")
        table_frame.pack(side="top", fill="both", expand=True, padx=12, pady=(8, 4))

        cols = ("Orden", "Devuelta por", "Motivo", "Total", "Fecha Dev.")
        self.tabla = ttk.Treeview(table_frame, columns=cols, show="headings", selectmode="browse")
        anchos = {"Orden": 100, "Devuelta por": 140, "Motivo": 270, "Total": 110, "Fecha Dev.": 140}
        for c in cols:
            self.tabla.heading(c, text=c)
            self.tabla.column(c, width=anchos.get(c, 110), anchor="w" if c == "Motivo" else "center")

        sc_y = ttk.Scrollbar(table_frame, orient="vertical", command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=sc_y.set)
        self.tabla.grid(row=0, column=0, sticky="nsew")
        sc_y.grid(row=0, column=1, sticky="ns")
        table_frame.grid_rowconfigure(0, weight=1)
        table_frame.grid_columnconfigure(0, weight=1)

        self.tabla.bind("<Double-1>", self.corregir_seleccionada)
        self.tabla.bind("<Return>", self.corregir_seleccionada)
        self.top.bind("<Escape>", lambda e: self.cerrar())

        footer = tk.Frame(self.top, bg=bg_panel_head, bd=1, relief="solid")
        footer.pack(side="bottom", fill="x", padx=12, pady=(2, 8))
        tk.Label(
            footer,
            text="💡 Abre una orden devuelta para ajustar precio, cantidad o servicios y reenviarla a Caja",
            font=("Segoe UI", 9, "italic"),
            bg=bg_panel_head,
            fg=fg_muted,
        ).pack(side="left", padx=10, pady=6)

        crear_boton(footer, "Cerrar (Esc)", command=self.cerrar, tipo="secondary", icono="✖", tam_fuente=9).pack(side="right", padx=6, pady=4)
        crear_boton(footer, "Corregir y Reenviar (Enter)", command=self.corregir_seleccionada, tipo="warning", icono="✏️", tam_fuente=9).pack(side="right", padx=6, pady=4)

    def actualizar_tabla(self, ordenes):
        self.tabla.delete(*self.tabla.get_children())
        for v in ordenes:
            v_id = v.get("id")
            self.tabla.insert(
                "",
                tk.END,
                text=str(v_id),
                values=(
                    v.get("numero", f"ID {v_id}"),
                    v.get("devuelta_por_nombre") or "Caja",
                    v.get("motivo_devolucion_operario") or "Para corrección",
                    self.app.formato_peso(v.get("total", 0.0)),
                    v.get("fecha_devolucion_operario") or "",
                ),
            )

    def corregir_seleccionada(self, event=None):
        sel = self.tabla.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Seleccione una orden devuelta para corregir.", parent=self.top)
            return
        try:
            v_id = int(self.tabla.item(sel[0], "text"))
        except Exception:
            return
        if self.app.cargar_orden_devuelta_para_editar(v_id):
            self.cerrar()

    def cerrar(self):
        if hasattr(self.app, "ventana_devueltas_instancia"):
            self.app.ventana_devueltas_instancia = None
        try:
            self.top.destroy()
        except Exception:
            pass


class App:
    def __init__(self, ventana, user_id="", rol="", parent_pid="", usuario_nombre=""):
        self.ventana = ventana
        self.parent_pid = parent_pid or os.environ.get("VMPOS_PARENT_PID")
        try:
            from session_manager import session_mgr
        except ImportError:
            from interface.session_manager import session_mgr
        session_mgr.iniciar_vigilante_padre(self.ventana, parent_pid=self.parent_pid)
        try:
            from interface.diagnostico_estabilidad import UIQueueDispatcher, monitor_estabilidad
        except ImportError:
            from diagnostico_estabilidad import UIQueueDispatcher, monitor_estabilidad  # type: ignore
        self._ui_dispatcher = UIQueueDispatcher(self.ventana)
        self._poll_operarios_en_curso = False
        self._poll_devueltas_en_curso = False
        self._op_critica_id = None
        self._op_mon_id = None
        monitor_estabilidad.registrar_modulo_activo("Ventas")
        try:
            from theme_manager import iniciar_observador_tema
        except ImportError:
            from interface.theme_manager import iniciar_observador_tema
        iniciar_observador_tema(self.ventana)

        business_mgr.recargar()
        self.user_id = user_id
        self.rol = rol
        self.user_nombre = usuario_nombre or ""
        self.user_login = usuario_nombre or ""
        
        # Obtener información del usuario desde la API si no vino completa
        if not self.user_nombre or not self.rol:
            try:
                me = api.get("/auth/me")
                if me.status_code == 200:
                    me_data = me.json()
                    self.user_id = self.user_id or str(me_data.get("id", ""))
                    self.rol = self.rol or me_data.get("rol", "")
                    self.user_login = me_data.get("usuario", "") or self.user_login
                    self.user_nombre = self.user_nombre or f"{me_data.get('nombre', '')} {me_data.get('apellidos', '')}".strip() or self.user_login
            except Exception as e:
                print("DEBUG: Error obteniendo perfil:", e)

        # Fallback local a usuarios.db si estamos offline o falta información
        if not self.user_nombre or not self.rol:
            try:
                try:
                    from interface.usuarios_db import conectar_usuarios_db
                except ImportError:
                    from usuarios_db import conectar_usuarios_db
                conn_u = conectar_usuarios_db()
                if conn_u:
                    cur_u = conn_u.cursor()
                    if self.user_id:
                        cur_u.execute("SELECT id, usuario, rol, nombre, apellidos FROM usuarios WHERE id = ? OR usuario = ?", (self.user_id, str(self.user_id)))
                    elif self.rol:
                        cur_u.execute("SELECT id, usuario, rol, nombre, apellidos FROM usuarios WHERE LOWER(rol) = LOWER(?) LIMIT 1", (str(self.rol),))
                    else:
                        cur_u.execute("SELECT id, usuario, rol, nombre, apellidos FROM usuarios LIMIT 1")
                    row_u = cur_u.fetchone()
                    if row_u:
                        nom_comp = f"{row_u[3] or ''} {row_u[4] or ''}".strip()
                        self.user_login = self.user_login or row_u[1]
                        self.user_nombre = self.user_nombre or nom_comp or row_u[1]
                        self.rol = self.rol or row_u[2]
                        self.user_id = self.user_id or str(row_u[0])
                    conn_u.close()
            except Exception as e_loc:
                print("DEBUG: Error obteniendo perfil local:", e_loc)

        if not self.user_nombre:
            self.user_nombre = str(self.rol or "Usuario").capitalize()
        if not getattr(self, "user_login", None):
            self.user_login = self.user_nombre
            
        rol_clean = str(self.rol or "").strip().lower()
        self.es_admin = rol_clean in ("administrador", "admin", "gerente")
        self.es_operario = rol_clean in ("operario", "operador")
        self.es_vendedor = not self.es_admin and not self.es_operario
        # Solo los operarios están restringidos a MANDAR A CAJA. Administradores y Vendedores pueden procesar pago directamente.
        self.puede_procesar_venta = not self.es_operario
        self.orden_id_activa = None
        self.orden_numero_activa = None
        self._orden_activa_data = None
        self._orden_detalles_originales = []
        self._items_bloqueados_operario = set()
        self.orden_devuelta_id_activa = None
        self.orden_devuelta_data = None
        self.ventas_pendientes_cache = {}
        self.ordenes_devueltas_cache = {}

        # Registrar apertura de jornada (Fase 3: Para vendedor registra 'Asistencia Marcada (Sin Venta)' sin salario diario)
        if not self.es_admin:
            try:
                try:
                    from interface.nomina_manager import registrar_asistencia_jornada
                except ImportError:
                    from nomina_manager import registrar_asistencia_jornada
                registrar_asistencia_jornada(
                    usuario_id=int(self.user_id) if str(self.user_id).isdigit() else None,
                    usuario_nombre=self.user_nombre,
                    rol=self.rol,
                    origen="APERTURA_POS",
                    responsable=self.user_nombre
                )
            except Exception as e_asist:
                print("DEBUG: Error registrando jornada inicial en POS:", e_asist)

        self.setup_ventana()
        self.setup_variables()
        self.setup_datos()
        self.crear_interfaz()
        self.configurar_eventos()
        
        # Inicializar impresora
        self.printer_manager = PrinterManager() if IMPRESION_DISPONIBLE else None
        self.impresora_conectada = False
        
        # Conectar impresora al inicio
        if self.printer_manager:
            self.conectar_impresora_async()

    def setup_ventana(self):
        """Configuración inicial de la ventana adaptada dinámicamente al monitor y rol con temas"""
        if self.es_admin:
            rol_titulo = "Administrador - Caja"
        elif self.es_vendedor:
            rol_titulo = f"Vendedor ({self.user_nombre or self.rol})"
        else:
            rol_titulo = f"Operario ({self.user_nombre or self.rol})"

        self.ventana.title(f"{business_mgr.nombre} - POS [{rol_titulo}]")
        self.ventana.resizable(True, True)
        
        self.t = aplicar_tema(self.ventana)
        default_w = 1220 if self.es_admin else 1060
        calcular_geometria_segura(self.ventana, default_w, 720, 860, 520)
        self.ventana.configure(bg=self.t["bg_app"])
        
        # Configurar estilos
        self.setup_estilos()

    def setup_estilos(self):
        """Configuración de estilos TTK acordes al tema activo"""
        pass

    def setup_variables(self):
        """Inicialización de variables de control"""
        self.documento = tk.StringVar()
        self.codigo_entrada = tk.StringVar()
        self.total_general = tk.DoubleVar(value=0.0)
        self.factura_num = datetime.now().strftime("%Y%m%d%H%M%S")
        self.tipo_filtro = tk.StringVar(value="Todos")
        self.busqueda_catalogo = tk.StringVar()
        self.cliente_id_seleccionado = None
        self._exceso_credito_autorizado = False
        self._registrando_venta = False
        self._venta_idempotency_key = None
        self._venta_fingerprint = None
        self._ultimo_refresh_catalogo = 0.0

        # Ventanas emergentes y control de fecha atrasada
        self.ventana_catalogo_instancia = None
        self.ventana_operarios_instancia = None
        self.ventana_devueltas_instancia = None
        self.fecha_operacion_atrasada = None
        self.hora_operacion_atrasada = None
        self.motivo_venta_atrasada = None
        self.banner_venta_atrasada = None
        self.btn_operarios_popup = None
        self.btn_devueltas_popup = None

        # Variables de control para Lector de Código de Barras (Hardware USB Keyboard Wedge)
        self._scanner_burst_chars = []
        self._scanner_modal_burst = []
        self._scanner_last_time = 0.0
        self._scanner_focused_widget = None
        self._scanner_widget_initial_val = ""
        self._scanner_no_enter_timer = None
        self._ultimo_escaneo_codigo = ""
        self._ultimo_escaneo_tiempo = 0.0
        self._dialogo_pago_activo = False
        self.materiales_cargados = []

    def setup_datos(self):
        """Carga de datos desde la base de datos"""
        self.productos_inventario = self.obtener_productos()

    def conectar_impresora_async(self):
        """Conecta la impresora en segundo plano"""
        def conectar():
            try:
                if self.printer_manager.conectar_impresora():
                    self.impresora_conectada = True
                    print("✅ Impresora lista para usar")
                else:
                    print("⚠️ No se pudo conectar la impresora")
            except Exception as e:
                print(f"⚠️ Error conectando impresora: {e}")
        
        thread = threading.Thread(target=conectar, daemon=True)
        thread.start()

    def crear_interfaz(self):
        """Construye la interfaz de usuario con arquitectura de 3 capas responsive y paneles según rol"""
        bg_h = self.t["bg_header"]
        fg_h = self.t["text_header"]
        bg_app = self.t["bg_app"]
        bg_panel = self.t["bg_surface"]
        bg_panel_head = self.t["bg_surface_alt"]
        fg_main = self.t["text_main"]
        fg_muted = self.t["text_muted"]

        # 1. HEADER (Fijo arriba)
        header = tk.Frame(self.ventana, bg=bg_h)
        header.pack(side="top", fill="x")
        tk.Label(header, text=f"{business_mgr.nombre} • POS", font=("Segoe UI", 15, "bold"), 
                bg=bg_h, fg=fg_h).pack(side="left", padx=15, pady=6)

        if self.es_admin:
            rol_badge = "🔑 ADMINISTRADOR - CAJA"
            badge_bg = self.t["bg_header_sub"]
        elif self.es_vendedor:
            rol_badge = f"🛍️ VENDEDOR: {self.user_nombre or self.rol}"
            badge_bg = self.t.get("success", "#10B981")
        else:
            rol_badge = f"💼 OPERARIO: {self.user_nombre or self.rol}"
            badge_bg = self.t["btn_info_bg"]

        tk.Label(header, text=rol_badge, font=("Segoe UI", 9, "bold"), 
                bg=badge_bg, fg="white", padx=10, pady=3).pack(side="right", padx=15, pady=6)

        # 2. FOOTER ACCIONES (Sticky abajo - NUNCA SE CORTA)
        footer_container = tk.Frame(self.ventana, bg=bg_h)
        footer_container.pack(side="bottom", fill="x")

        # Fila del total
        total_frame = tk.Frame(footer_container, bg=bg_h)
        total_frame.pack(fill="x", padx=15, pady=(6, 2))
        tk.Label(total_frame, text="💸 TOTAL A PAGAR:", font=("Segoe UI", 14, "bold"),
                bg=bg_h, fg=fg_h).pack(side="left", padx=10)
        self.total_label = tk.Label(total_frame, text=self.formato_peso(0), font=("Segoe UI", 18, "bold"),
                                   bg=bg_h, fg="#FEF08A")
        self.total_label.pack(side="right", padx=15)

        # Botones de pago y nueva venta
        payment_frame = tk.Frame(footer_container, bg=bg_h)
        payment_frame.pack(fill="x", padx=15, pady=(2, 8))
        
        self.var_turno_especial = tk.BooleanVar(value=False)
        self.var_motivo_especial = tk.StringVar(value="Cliente solicita específicamente al operario")
        chk_esp = tk.Checkbutton(payment_frame, text="⭐ Turno Especial", variable=self.var_turno_especial,
                                 font=("Segoe UI", 9, "bold"), bg=bg_h, fg=fg_h, selectcolor=self.t["bg_header_sub"],
                                 activebackground=bg_h, activeforeground=fg_h)
        chk_esp.pack(side="left", padx=5)

        btn_mat_bar = crear_boton(payment_frame, "Cargar Material (F8)", command=self.abrir_modal_cargar_material, tipo="info", icono="📦", tam_fuente=10)
        btn_mat_bar.pack(side="left", padx=5)

        if self.puede_procesar_venta:
            btn_accion = crear_boton(payment_frame, "PROCESAR PAGO (F12)", command=self.pagar, tipo="success", icono="💳", tam_fuente=11)
        else:
            btn_accion = crear_boton(payment_frame, "MANDAR A CAJA (F12)", command=self.mandar_a_caja, tipo="info", icono="📤", tam_fuente=11)
        self.btn_accion_principal = btn_accion
        btn_accion.pack(side="right", padx=5)

        btn_nueva = crear_boton(payment_frame, "Nueva Venta (F5)", command=self.limpiar_formulario, tipo="warning", icono="🆕", tam_fuente=10)
        btn_nueva.pack(side="right", padx=5)

        btn_cajon = crear_boton(payment_frame, "Abrir Cajón (F7)", command=self.abrir_cajon_manual, tipo="secondary", icono="🔓", tam_fuente=10)
        btn_cajon.pack(side="right", padx=5)

        # 3. CUERPO CENTRAL (Flexible y expandible)
        central_frame = tk.Frame(self.ventana, bg=bg_app)
        central_frame.pack(side="top", fill="both", expand=True, padx=8, pady=3)

        # Barra de info de factura y reloj
        info_frame = tk.Frame(central_frame, bg=bg_panel_head, bd=1, relief="solid")
        info_frame.pack(fill="x", pady=(1, 2))
        
        self.lbl_factura = tk.Label(info_frame, text=f"🧾 Factura: {self.factura_num}",
                                   font=("Segoe UI", 9, "bold"), bg=bg_panel_head, fg=fg_main)
        self.lbl_factura.pack(side="left", padx=(8, 12), pady=3)
        
        self.lbl_fecha = tk.Label(info_frame, text="", font=("Segoe UI", 9), bg=bg_panel_head, fg=fg_muted)
        self.lbl_fecha.pack(side="left", padx=8, pady=3)
        
        self.lbl_hora = tk.Label(info_frame, text="", font=("Segoe UI", 9), bg=bg_panel_head, fg=fg_muted)
        self.lbl_hora.pack(side="left", padx=8, pady=3)

        self.btn_estado_caja = tk.Button(
            info_frame, text="🔴 Caja Cerrada [Abrir]",
            font=("Segoe UI", 8, "bold"), bg="#DC2626", fg="white",
            relief="flat", cursor="hand2", padx=8, pady=1,
            command=self.gestionar_caja_pos
        )
        self.btn_estado_caja.pack(side="right", padx=8, pady=2)

        # Botón Catálogo Emergente (F2)
        self.btn_catalogo_popup = crear_boton(
            info_frame, "Catálogo (F2)", command=self.abrir_catalogo_popup, tipo="info", icono="📦", tam_fuente=9, pady=1, padx=8
        )
        self.btn_catalogo_popup.pack(side="left", padx=6, pady=2)

        # Botón Abrir Nueva Ventana independiente de Ventas
        self.btn_nueva_ventana = crear_boton(
            info_frame, "Abrir Nueva Ventana", command=self.abrir_nueva_ventana_ventas, tipo="primary", icono="🪟", tam_fuente=9, pady=1, padx=8
        )
        self.btn_nueva_ventana.pack(side="left", padx=4, pady=2)

        # Botón Ventas de Operarios (solo para roles con cobro en caja) / Gestor Mis Servicios (Operarios)
        if self.puede_procesar_venta:
            self.btn_operarios_popup = tk.Button(
                info_frame, text="📥 Operarios [🟢 0]", command=self.abrir_operarios_popup,
                font=("Segoe UI", 9, "bold"), bg="#16A34A", fg="white",
                relief="flat", cursor="hand2", padx=8, pady=2
            )
            self.btn_operarios_popup.pack(side="left", padx=6, pady=2)
        else:
            self.btn_operarios_popup = None

        if self.es_operario:
            self.btn_mis_servicios = crear_boton(
                info_frame, "Mis Servicios", command=self._abrir_gestor_servicios_operario, tipo="warning", icono="🛠️", tam_fuente=9, pady=1, padx=8
            )
            self.btn_mis_servicios.pack(side="left", padx=6, pady=2)

            self.btn_devueltas_popup = tk.Button(
                info_frame,
                text="↩️ Devueltas [0]",
                command=self.abrir_devueltas_popup,
                font=("Segoe UI", 9, "bold"),
                bg="#475569",
                fg="white",
                relief="flat",
                cursor="hand2",
                padx=8,
                pady=2,
            )
            self.btn_devueltas_popup.pack(side="left", padx=4, pady=2)

        if self.es_admin:
            self.btn_venta_atrasada = crear_boton(
                info_frame, "Venta Atrasada", command=self.abrir_modal_venta_atrasada, tipo="secondary", icono="🕒", tam_fuente=9, pady=1, padx=8
            )
            self.btn_venta_atrasada.pack(side="left", padx=6, pady=2)

        # Barra de Indicadores de Ventas, Recaudo y Nómina (Fase 6)
        self.indicadores_frame = tk.Frame(central_frame, bg=bg_panel, bd=1, relief="solid")
        self.indicadores_frame.pack(fill="x", pady=(0, 3))

        if self.es_operario:
            self.lbl_ind_por_cobrar = tk.Label(
                self.indicadores_frame, text="📋 Mis trabajos hoy: $0 COP",
                font=("Segoe UI", 9, "bold"), bg=bg_panel, fg="#2563EB"
            )
            self.lbl_ind_por_cobrar.pack(side="left", padx=(10, 12), pady=3)

            self.lbl_ind_total_pagado = tk.Label(
                self.indicadores_frame, text="💵 Recaudado trabajos: $0 COP",
                font=("Segoe UI", 9, "bold"), bg=bg_panel, fg="#059669"
            )
            self.lbl_ind_total_pagado.pack(side="left", padx=12, pady=3)

            self.lbl_ind_recaudado_hoy = tk.Label(
                self.indicadores_frame, text="⏳ Pendiente cobrar: $0 COP",
                font=("Segoe UI", 9, "bold"), bg=bg_panel, fg="#D97706"
            )
            self.lbl_ind_recaudado_hoy.pack(side="left", padx=12, pady=3)
        else:
            self.lbl_ind_por_cobrar = tk.Label(
                self.indicadores_frame, text="📝 Por cobrar: $0 COP",
                font=("Segoe UI", 9, "bold"), bg=bg_panel, fg="#D97706"
            )
            self.lbl_ind_por_cobrar.pack(side="left", padx=(10, 12), pady=3)

            self.lbl_ind_total_pagado = tk.Label(
                self.indicadores_frame, text="✅ Total pagado: $0 COP",
                font=("Segoe UI", 9, "bold"), bg=bg_panel, fg="#059669"
            )
            self.lbl_ind_total_pagado.pack(side="left", padx=12, pady=3)

            self.lbl_ind_recaudado_hoy = tk.Label(
                self.indicadores_frame, text="💰 Recaudado hoy: $0 COP",
                font=("Segoe UI", 9, "bold"), bg=bg_panel, fg="#2563EB"
            )
            self.lbl_ind_recaudado_hoy.pack(side="left", padx=12, pady=3)

        if not self.es_admin:
            self.lbl_ind_nomina_pend = tk.Label(
                self.indicadores_frame, text="🧾 Mi Nómina pendiente: $0 COP",
                font=("Segoe UI", 8, "bold"), bg=bg_panel, fg="#7C3AED"
            )
            self.lbl_ind_nomina_pend.pack(side="left", padx=12, pady=3)

            self.lbl_ind_asistencia = tk.Label(
                self.indicadores_frame, text="📅 Asistencia: Pendiente",
                font=("Segoe UI", 8, "bold"), bg=bg_panel, fg=fg_muted
            )
            self.lbl_ind_asistencia.pack(side="right", padx=10, pady=3)

        btn_ref_ind = tk.Button(
            self.indicadores_frame, text="🔄",
            command=self.actualizar_indicadores_empleado_pos,
            font=("Segoe UI", 8, "bold"), bg=bg_panel_head, fg=fg_main,
            relief="flat", cursor="hand2", padx=5, pady=1
        )
        btn_ref_ind.pack(side="right", padx=6, pady=2)

        # Banner informativo cuando se atiende orden de operario o se edita orden devuelta (oculto por defecto)
        self.banner_frame = tk.Frame(central_frame, bg="#FEF08A", bd=1, relief="solid")
        self.lbl_banner_orden = tk.Label(self.banner_frame, text="", font=("Segoe UI", 9, "bold"), bg="#FEF08A", fg="#854D0E")
        self.lbl_banner_orden.pack(side="left", padx=10, pady=3)
        btn_cancel_orden = tk.Button(self.banner_frame, text="✖ Salir del Pedido", command=self.cancelar_orden_activa, 
                                    bg="#EF4444", fg="white", font=("Segoe UI", 8, "bold"), relief="flat", cursor="hand2")
        btn_cancel_orden.pack(side="right", padx=8, pady=2)
        self.btn_devolver_banner = tk.Button(
            self.banner_frame,
            text="↩️ Devolver al Operario",
            command=self.devolver_orden_activa,
            bg="#D97706",
            fg="white",
            font=("Segoe UI", 8, "bold"),
            relief="flat",
            cursor="hand2",
        )
        if self.puede_procesar_venta:
            self.btn_devolver_banner.pack(side="right", padx=4, pady=2)

        # Banner de advertencia cuando la caja está cerrada
        self.banner_caja_cerrada = tk.Frame(central_frame, bg="#FEE2E2", bd=1, relief="solid")
        lbl_aviso_caja = tk.Label(
            self.banner_caja_cerrada,
            text="⚠️ ATENCIÓN: La caja se encuentra CERRADA. Debe abrir el turno de caja antes de registrar o cobrar ventas.",
            font=("Segoe UI", 9, "bold"), bg="#FEE2E2", fg="#991B1B"
        )
        lbl_aviso_caja.pack(side="left", padx=10, pady=3)
        btn_abrir_banner = tk.Button(
            self.banner_caja_cerrada,
            text="🟢 Abrir Turno de Caja Ahora",
            command=self.modal_abrir_caja,
            bg="#059669", fg="white",
            font=("Segoe UI", 8, "bold"),
            relief="flat", cursor="hand2",
            padx=8, pady=2
        )
        btn_abrir_banner.pack(side="right", padx=8, pady=2)

        # Contenedor principal de la Venta (Carrito Dominante a Pantalla Completa)
        self.split_frame = tk.Frame(central_frame, bg=bg_app)
        self.split_frame.pack(fill="both", expand=True, pady=2)

        # PANEL VENTA ACTUAL (CARRITO DOMINANTE - OCUPA EL ESPACIO COMPLETO)
        cart_panel = tk.Frame(self.split_frame, bg=bg_panel, bd=1, relief="solid")
        cart_panel.pack(fill="both", expand=True, padx=2, pady=2)

        # Header carrito
        cart_head = tk.Frame(cart_panel, bg=bg_panel_head)
        cart_head.pack(fill="x", padx=2, pady=2)
        tk.Label(cart_head, text="🛒 VENTA ACTUAL (CARRITO DE COMPRAS)", font=("Segoe UI", 10, "bold"), bg=bg_panel_head, fg=fg_main).pack(side="left", padx=6, pady=4)

        # Inputs: Doc cliente, Código y Botones de acción rápida
        cart_in_frame = tk.Frame(cart_panel, bg=bg_panel)
        cart_in_frame.pack(fill="x", padx=6, pady=3)

        tk.Label(cart_in_frame, text="👤 Doc Cliente:", font=("Segoe UI", 9, "bold"), bg=bg_panel, fg=fg_main).pack(side="left", padx=(0, 2))
        self.entry_doc = tk.Entry(cart_in_frame, textvariable=self.documento, width=12, font=("Segoe UI", 9), 
                                  bg=self.t["input_bg"], fg=self.t["input_fg"], insertbackground=self.t["input_insert"])
        self.entry_doc.pack(side="left", padx=(0, 6))

        tk.Label(cart_in_frame, text="🔢 Cód / Barcode:", font=("Segoe UI", 9, "bold"), bg=bg_panel, fg=fg_main).pack(side="left", padx=(0, 2))
        self.entry_codigo = tk.Entry(cart_in_frame, textvariable=self.codigo_entrada, width=14, font=("Segoe UI", 9), 
                                     bg=self.t["input_bg"], fg=self.t["input_fg"], insertbackground=self.t["input_insert"])
        self.entry_codigo.pack(side="left", padx=(0, 6))

        btn_cat_rapido = crear_boton(cart_in_frame, "Catálogo (F2)", command=self.abrir_catalogo_popup, tipo="info", icono="📦", tam_fuente=8, pady=2, padx=6)
        btn_cat_rapido.pack(side="left", padx=2)

        btn_escanear = crear_boton(cart_in_frame, "📲 Escanear", command=self.escanear_codigo, tipo="purple", tam_fuente=8, pady=2, padx=6)
        btn_escanear.pack(side="left", padx=2)

        btn_editar = crear_boton(cart_in_frame, "✏️ Modificar", command=self.editar_item_carrito_click, tipo="secondary", tam_fuente=8, pady=2, padx=6, tooltip="Modificar cantidad o precio del ítem")
        btn_editar.pack(side="left", padx=2)

        btn_eliminar = crear_boton(cart_in_frame, "🗑️ Eliminar", command=self.eliminar_seleccionado, tipo="danger", tam_fuente=8, pady=2, padx=6)
        btn_eliminar.pack(side="left", padx=2)

        btn_vaciar = crear_boton(cart_in_frame, "🧹 Vaciar", command=self.limpiar_formulario, tipo="secondary", tam_fuente=8, pady=2, padx=6)
        btn_vaciar.pack(side="left", padx=2)

        if self.puede_procesar_venta:
            btn_abrir_caja = crear_boton(cart_in_frame, "💰 Caja", command=self.gestionar_caja_pos, tipo="warning", tam_fuente=8, pady=2, padx=6)
            btn_abrir_caja.pack(side="right", padx=2)

        # Tabla carrito dominante con columnas claras y código visible
        cart_table_frame = tk.Frame(cart_panel, bg=bg_panel, bd=1, relief="solid")
        cart_table_frame.pack(fill="both", expand=True, padx=6, pady=(2, 4))

        cols_cart = ("Producto", "Precio", "Cantidad", "Total")
        self.tabla = ttk.Treeview(cart_table_frame, columns=cols_cart, show="tree headings")
        self.tabla.heading("#0", text="Código / SKU", anchor="center")
        self.tabla.column("#0", width=130, anchor="center")
        self.tabla.heading("Producto", text="Descripción / Nombre del Producto o Servicio", anchor="w")
        self.tabla.column("Producto", width=420, anchor="w")
        self.tabla.heading("Precio", text="Precio Unitario", anchor="e")
        self.tabla.column("Precio", width=140, anchor="e")
        self.tabla.heading("Cantidad", text="Cantidad", anchor="center")
        self.tabla.column("Cantidad", width=95, anchor="center")
        self.tabla.heading("Total", text="Subtotal", anchor="e")
        self.tabla.column("Total", width=150, anchor="e")

        sc_cart_y = ttk.Scrollbar(cart_table_frame, orient="vertical", command=self.tabla.yview)
        sc_cart_x = ttk.Scrollbar(cart_table_frame, orient="horizontal", command=self.tabla.xview)
        self.tabla.configure(yscrollcommand=sc_cart_y.set, xscrollcommand=sc_cart_x.set)
        self.tabla.bind("<Double-1>", self.editar_item_carrito_click)
        self.tabla.bind("<Return>", self.editar_item_carrito_click)

        def _on_click_tabla_carrito(event):
            row_id = self.tabla.identify_row(event.y)
            if row_id:
                self.tabla.selection_set(row_id)
                self.tabla.focus(row_id)
                self.editar_item_carrito_click(event)
        self.tabla.bind("<ButtonRelease-1>", _on_click_tabla_carrito)

        self.tabla.grid(row=0, column=0, sticky="nsew")
        sc_cart_y.grid(row=0, column=1, sticky="ns")
        sc_cart_x.grid(row=1, column=0, sticky="ew")
        cart_table_frame.grid_rowconfigure(0, weight=1)
        cart_table_frame.grid_columnconfigure(0, weight=1)

        # Referencias de compatibilidad retrocompatible
        self.tabla_catalogo = None
        self.tabla_operarios = None

        # Cargar catálogo inicial y arrancar sondeo de operarios para todo rol que cobra en caja
        self._servicios_operarios_extra_cache = {}
        self._timer_hora_id = None
        self._timer_devueltas = None
        self.actualizar_catalogo_live()
        if getattr(self, "puede_procesar_venta", False):
            self.actualizar_ventas_operarios()
        if getattr(self, "es_operario", False):
            self.actualizar_ordenes_devueltas_operario()
        self.actualizar_estado_caja()
        self.actualizar_indicadores_empleado_pos()

    def abrir_catalogo_popup(self, event=None):
        """Abre o enfoca la ventana emergente no bloqueante del catálogo."""
        if self.ventana_catalogo_instancia is not None and getattr(self.ventana_catalogo_instancia, "top", None) and self.ventana_catalogo_instancia.top.winfo_exists():
            self.ventana_catalogo_instancia.top.deiconify()
            self.ventana_catalogo_instancia.top.lift()
            self.ventana_catalogo_instancia.top.focus_force()
            return
        self.ventana_catalogo_instancia = VentanaCatalogo(self)

    def abrir_nueva_ventana_ventas(self, event=None):
        """Abre una nueva ventana independiente y completamente funcional del módulo de Ventas."""
        try:
            parent_root = None
            try:
                if getattr(self.ventana, "master", None) and self.ventana.master.winfo_exists():
                    parent_root = self.ventana.master
                else:
                    parent_root = self.ventana._root()
            except Exception:
                parent_root = None

            if parent_root is None or parent_root == self.ventana:
                parent_root = self.ventana._root() if hasattr(self.ventana, "_root") else None

            nueva_app = iniciar_ventas(
                parent=parent_root,
                user_id=getattr(self, "user_id", ""),
                rol=getattr(self, "rol", ""),
                parent_pid=getattr(self, "parent_pid", ""),
                usuario_nombre=getattr(self, "user_nombre", ""),
            )
            if nueva_app and getattr(nueva_app, "ventana", None) and nueva_app.ventana.winfo_exists():
                try:
                    nueva_app.ventana.update_idletasks()
                    x_act = self.ventana.winfo_rootx() + 34
                    y_act = self.ventana.winfo_rooty() + 28
                    w_n = max(860, nueva_app.ventana.winfo_width() or 1100)
                    h_n = max(540, nueva_app.ventana.winfo_height() or 720)
                    sw = nueva_app.ventana.winfo_screenwidth()
                    sh = nueva_app.ventana.winfo_screenheight()
                    pos_x = min(max(10, x_act), max(10, sw - w_n - 10))
                    pos_y = min(max(25, y_act), max(25, sh - h_n - 40))
                    nueva_app.ventana.geometry(f"{w_n}x{h_n}+{pos_x}+{pos_y}")
                    nueva_app.ventana.deiconify()
                    nueva_app.ventana.lift()
                    nueva_app.ventana.focus_force()
                except Exception:
                    pass
            return nueva_app
        except Exception as e_nv:
            mostrar_error(
                "No pudimos abrir una nueva ventana",
                "Ocurrió un problema al abrir la ventana independiente de ventas.",
                error=e_nv,
                parent=self.ventana,
                contexto="ventas.nueva_ventana",
                operacion="abrir_nueva_ventana_ventas",
            )
            return None

    def abrir_operarios_popup(self, event=None):
        """Abre o enfoca la ventana emergente de ventas de operarios."""
        if self.ventana_operarios_instancia is not None and getattr(self.ventana_operarios_instancia, "top", None) and self.ventana_operarios_instancia.top.winfo_exists():
            self.ventana_operarios_instancia.top.deiconify()
            self.ventana_operarios_instancia.top.lift()
            self.ventana_operarios_instancia.top.focus_force()
            return
        self.ventana_operarios_instancia = VentanaOperarios(self)

    def abrir_devueltas_popup(self, event=None):
        """Abre o enfoca la ventana de órdenes devueltas desde Caja para el operario."""
        self.actualizar_ordenes_devueltas_operario(reprogramar=False)
        if (
            self.ventana_devueltas_instancia is not None
            and getattr(self.ventana_devueltas_instancia, "top", None)
            and self.ventana_devueltas_instancia.top.winfo_exists()
        ):
            self.ventana_devueltas_instancia.top.deiconify()
            self.ventana_devueltas_instancia.top.lift()
            self.ventana_devueltas_instancia.top.focus_force()
            self.ventana_devueltas_instancia.actualizar_tabla(list(self.ordenes_devueltas_cache.values()))
            return
        self.ventana_devueltas_instancia = VentanaOrdenesDevueltas(self)

    def actualizar_ordenes_devueltas_operario(self, reprogramar: bool = True):
        """Consulta en segundo plano las órdenes devueltas desde Caja para el operario actual."""
        if not getattr(self, "es_operario", False):
            return
        if not self._poll_devueltas_en_curso:
            self._poll_devueltas_en_curso = True

            def _worker_dev():
                ordenes = None
                try:
                    resp = api.get("/ventas/devueltas-operario", timeout=4.0)
                    if resp.status_code == 200:
                        ordenes = resp.json()
                except Exception as e_dev:
                    print("DEBUG: Error actualizando órdenes devueltas:", e_dev)

                def _aplicar():
                    self._poll_devueltas_en_curso = False
                    if ordenes is None or not self.ventana.winfo_exists():
                        return
                    self.ordenes_devueltas_cache = {v["id"]: v for v in ordenes}
                    cant = len(ordenes)
                    if getattr(self, "btn_devueltas_popup", None) and self.btn_devueltas_popup.winfo_exists():
                        if cant > 0:
                            self.btn_devueltas_popup.config(text=f"↩️ Devueltas [{cant}]", bg="#D97706", fg="white")
                        else:
                            self.btn_devueltas_popup.config(text="↩️ Devueltas [0]", bg="#475569", fg="white")
                    if (
                        self.ventana_devueltas_instancia
                        and getattr(self.ventana_devueltas_instancia, "top", None)
                        and self.ventana_devueltas_instancia.top.winfo_exists()
                    ):
                        self.ventana_devueltas_instancia.actualizar_tabla(ordenes)

                self._ui_dispatcher.publicar(_aplicar)

            threading.Thread(target=_worker_dev, daemon=True, name="VmPOS-PollDevueltas").start()

        if reprogramar:
            if getattr(self, "_timer_devueltas", None):
                try:
                    if self.ventana.winfo_exists():
                        self.ventana.after_cancel(self._timer_devueltas)
                except Exception:
                    pass
                self._timer_devueltas = None
            try:
                if self.ventana.winfo_exists():
                    self._timer_devueltas = self.ventana.after(4000, self.actualizar_ordenes_devueltas_operario)
            except Exception:
                pass

    def cargar_orden_devuelta_para_editar(self, v_id: int) -> bool:
        """Carga en el POS del operario una orden devuelta para que ajuste sus servicios y la reenvíe sin duplicar."""
        orden = self.ordenes_devueltas_cache.get(v_id)
        if not orden:
            try:
                r_o = api.get(f"/ventas/{v_id}")
                if r_o.status_code == 200:
                    orden = r_o.json()
            except Exception:
                pass
        if not orden:
            messagebox.showerror("Error", f"No se encontró la orden devuelta #{v_id}.", parent=self.ventana)
            return False

        self.tabla.delete(*self.tabla.get_children())
        self._items_bloqueados_operario = set()
        self.orden_id_activa = None
        self.orden_numero_activa = None
        self._orden_activa_data = None
        self._orden_detalles_originales = []
        self.orden_devuelta_id_activa = orden["id"]
        self.orden_devuelta_data = dict(orden)

        for d in orden.get("detalles", []):
            nombre = d.get("item_nombre", "")
            cod = d.get("item_codigo", "")
            p_unit = float(d.get("precio_vendido", 0.0))
            c_raw = float(d.get("cantidad", 1))
            cant = int(c_raw) if c_raw.is_integer() else round(c_raw, 3)
            sub = float(d.get("subtotal", p_unit * cant))
            self.tabla.insert("", tk.END, text=str(cod), values=(
                nombre,
                self.formato_peso(p_unit),
                cant,
                self.formato_peso(sub),
            ))

        self.cliente_id_seleccionado = orden.get("cliente_id")
        self.documento.set(orden.get("cliente_documento") or "")
        self.factura_num = orden.get("numero") or f"ID-{orden['id']}"
        self.lbl_factura.config(text=f"↩️ Corrigiendo Orden: {self.factura_num}")
        self.actualizar_total()
        self._restaurar_boton_principal_pos()

        motivo_dev = orden.get("motivo_devolucion_operario") or "Corrección solicitada"
        dev_por = orden.get("devuelta_por_nombre") or "Caja"
        self.lbl_banner_orden.config(
            text=f"↩️ CORRIGIENDO ORDEN {self.factura_num} (Devuelta por {dev_por}: {motivo_dev})"
        )
        try:
            if hasattr(self, "btn_devolver_banner") and self.btn_devolver_banner:
                self.btn_devolver_banner.pack_forget()
        except Exception:
            pass
        self.banner_frame.pack(side="top", fill="x", pady=(0, 4), before=self.split_frame)
        self.ventana.lift()
        self.ventana.focus_force()
        return True

    def es_linea_operario_bloqueada(self, item_id) -> bool:
        """Determina si una fila del carrito pertenece al trabajo protegido del operario recibido en Caja."""
        if not item_id or not getattr(self, "orden_id_activa", None):
            return False
        return item_id in getattr(self, "_items_bloqueados_operario", set())

    def _solicitar_motivo_devolucion_operario(self, numero_orden: str, operario_nom: str, parent_win=None):
        """Solicita confirmación y motivo opcional para devolver una orden al operario."""
        p_win = parent_win or self.ventana
        dlg = tk.Toplevel(p_win)
        dlg.title("↩️ Devolver Orden al Operario")
        t_d = aplicar_tema(dlg)
        dlg.configure(bg=t_d["bg_surface"])
        dlg.transient(p_win)
        dlg.grab_set()
        calcular_geometria_segura(dlg, 480, 290, 420, 250)
        dlg.resizable(False, False)

        tk.Label(
            dlg,
            text=f"↩️ DEVOLVER ORDEN {numero_orden} A {operario_nom.upper()}",
            font=("Segoe UI", 11, "bold"),
            bg=t_d["bg_surface"],
            fg=t_d["bg_header"],
        ).pack(pady=(14, 6), padx=16, anchor="w")
        tk.Label(
            dlg,
            text=(
                "La orden saldrá temporalmente de Caja para que el operario pueda corregir precios, cantidades o descripción y volver a enviarla."
            ),
            font=("Segoe UI", 9),
            bg=t_d["bg_surface"],
            fg=t_d["text_muted"],
            wraplength=440,
            justify="left",
        ).pack(padx=16, pady=(0, 10), anchor="w")

        tk.Label(
            dlg,
            text="Motivo de devolución (opcional):",
            font=("Segoe UI", 9, "bold"),
            bg=t_d["bg_surface"],
            fg=t_d["text_main"],
        ).pack(padx=16, anchor="w")
        var_mot = tk.StringVar()
        ent_mot = tk.Entry(
            dlg,
            textvariable=var_mot,
            font=("Segoe UI", 10),
            bg=t_d["input_bg"],
            fg=t_d["input_fg"],
            insertbackground=t_d["input_insert"],
            relief="solid",
            bd=1,
        )
        ent_mot.pack(fill="x", padx=16, pady=(4, 14), ipady=3)
        ent_mot.focus_set()

        res = {"confirmado": False, "motivo": ""}

        def _ok(_e=None):
            res["confirmado"] = True
            res["motivo"] = var_mot.get().strip() or "Devuelta desde caja para corrección"
            dlg.destroy()

        f_btn = tk.Frame(dlg, bg=t_d["bg_surface_alt"], padx=14, pady=10)
        f_btn.pack(side="bottom", fill="x")
        crear_boton(f_btn, "Cancelar", command=dlg.destroy, tipo="secondary", tam_fuente=9).pack(side="right", padx=4)
        crear_boton(f_btn, "Confirmar Devolución", command=_ok, tipo="warning", icono="↩️", tam_fuente=9).pack(side="right", padx=4)
        dlg.bind("<Return>", _ok)
        dlg.bind("<Escape>", lambda e: dlg.destroy())
        p_win.wait_window(dlg)
        return res["confirmado"], res["motivo"]

    def devolver_orden_activa(self):
        """Devuelve al operario la orden actualmente cargada en el carrito de Caja."""
        v_id = getattr(self, "orden_id_activa", None)
        if not v_id:
            messagebox.showinfo("Aviso", "No hay ninguna orden de operario cargada actualmente en Caja.", parent=self.ventana)
            return False
        return self.devolver_orden_operario_por_id(int(v_id), parent_win=self.ventana)

    def devolver_orden_operario_por_id(self, v_id: int, parent_win=None) -> bool:
        """Devuelve una orden pendiente en Caja al operario original solicitando confirmación y motivo."""
        orden = self.ventas_pendientes_cache.get(v_id) or getattr(self, "_orden_activa_data", None)
        op_nom = (orden or {}).get("operario_nombre", "Operario")
        num = (orden or {}).get("numero", f"ID {v_id}")
        p_win = parent_win or self.ventana

        ok_conf, motivo = self._solicitar_motivo_devolucion_operario(num, op_nom, parent_win=p_win)
        if not ok_conf:
            return False

        try:
            term_id = api.sincronizar_terminal_id() or api.terminal_id or 1
            resp = api.post(
                f"/ventas/{int(v_id)}/devolver-operario",
                json={"motivo": motivo, "terminal_id": term_id},
                timeout=10.0,
            )
            if resp is not None and resp.status_code in (200, 201):
                if getattr(self, "orden_id_activa", None) == int(v_id):
                    self.cancelar_orden_activa()
                self.actualizar_ventas_operarios()
                messagebox.showinfo(
                    "Orden Devuelta al Operario",
                    f"La orden {num} fue devuelta a {op_nom} para su corrección.\n\nMotivo: {motivo}",
                    parent=p_win,
                )
                return True
            _st, raw_e = _extraer_error_respuesta_venta(resp)
            messagebox.showerror(
                "No se pudo devolver la orden",
                formatear_error_venta_usuario(raw_e, status_code=_st),
                parent=p_win,
            )
            return False
        except Exception as e_dev:
            messagebox.showerror("Error", f"No se pudo devolver la orden al operario: {e_dev}", parent=p_win)
            return False

    def abrir_modal_venta_atrasada(self):
        """Permite al administrador fijar una fecha de operación manual/atrasada para la venta actual."""
        if not self.es_admin:
            messagebox.showerror("Acceso Denegado", "Solo usuarios administradores pueden registrar ventas con fecha manual o atrasada.", parent=self.ventana)
            return

        modal = tk.Toplevel(self.ventana)
        modal.title("🕒 Registrar Venta con Fecha Atrasada / Manual")
        modal.transient(self.ventana)
        modal.grab_set()
        t_m = aplicar_tema(modal)
        modal.configure(bg=t_m["bg_app"])
        calcular_geometria_segura(modal, 480, 420, 420, 360)

        # Header
        head = tk.Frame(modal, bg=t_m["bg_header"], padx=15, pady=10)
        head.pack(fill="x")
        tk.Label(head, text="🕒 FECHA DE OPERACIÓN MANUAL", font=("Segoe UI", 12, "bold"), bg=t_m["bg_header"], fg=t_m["text_header"]).pack(anchor="w")
        tk.Label(head, text="La venta afectará los informes contables de la fecha indicada sin alterar el arqueo físico de la caja de hoy.",
                 font=("Segoe UI", 8), bg=t_m["bg_header"], fg=t_m["text_header"], wraplength=440, justify="left").pack(anchor="w", pady=(2, 0))

        body = tk.Frame(modal, bg=t_m["bg_app"], padx=20, pady=15)
        body.pack(fill="both", expand=True)

        tk.Label(body, text="Fecha de Operación (YYYY-MM-DD):", font=("Segoe UI", 9, "bold"), bg=t_m["bg_app"], fg=t_m["text_main"]).pack(anchor="w", pady=(5, 2))
        fecha_default = self.fecha_operacion_atrasada or datetime.now().strftime("%Y-%m-%d")
        ent_fecha = tk.Entry(body, font=("Segoe UI", 10), bg=t_m["input_bg"], fg=t_m["input_fg"], insertbackground=t_m["input_insert"])
        ent_fecha.insert(0, fecha_default)
        ent_fecha.pack(fill="x", pady=(0, 8))

        tk.Label(body, text="Hora de Operación (HH:MM:SS):", font=("Segoe UI", 9, "bold"), bg=t_m["bg_app"], fg=t_m["text_main"]).pack(anchor="w", pady=(5, 2))
        hora_default = self.hora_operacion_atrasada or datetime.now().strftime("%H:%M:%S")
        ent_hora = tk.Entry(body, font=("Segoe UI", 10), bg=t_m["input_bg"], fg=t_m["input_fg"], insertbackground=t_m["input_insert"])
        ent_hora.insert(0, hora_default)
        ent_hora.pack(fill="x", pady=(0, 8))

        tk.Label(body, text="Motivo o Justificación (Obligatorio):", font=("Segoe UI", 9, "bold"), bg=t_m["bg_app"], fg=t_m["text_main"]).pack(anchor="w", pady=(5, 2))
        ent_motivo = tk.Entry(body, font=("Segoe UI", 10), bg=t_m["input_bg"], fg=t_m["input_fg"], insertbackground=t_m["input_insert"])
        if self.motivo_venta_atrasada:
            ent_motivo.insert(0, self.motivo_venta_atrasada)
        else:
            ent_motivo.insert(0, "Registro de venta física atrasada")
        ent_motivo.pack(fill="x", pady=(0, 15))

        btn_box = tk.Frame(modal, bg=t_m["bg_app"], padx=15, pady=10)
        btn_box.pack(fill="x", side="bottom")

        def _aplicar():
            f_raw = ent_fecha.get().strip()
            h_raw = ent_hora.get().strip()
            m_val = ent_motivo.get().strip()

            f_val = normalizar_fecha(f_raw)
            try:
                dt_op = datetime.strptime(f_val, "%Y-%m-%d")
            except ValueError:
                messagebox.showerror("Fecha Inválida", "La fecha debe tener el formato YYYY-MM-DD o DD/MM/YYYY.", parent=modal)
                return

            try:
                h_val = normalizar_hora(h_raw)
            except ValueError:
                messagebox.showerror("Hora Inválida", "La hora debe tener formato válido (ejemplo: 14:30:00 o 02:30 p. m.).", parent=modal)
                return

            if not m_val:
                messagebox.showerror("Motivo Requerido", "Debe ingresar una justificación o motivo para la venta atrasada.", parent=modal)
                return

            # Comprobar si es fecha futura
            hoy_dt = datetime.now()
            if dt_op.date() > hoy_dt.date():
                if not messagebox.askyesno("Confirmar Fecha Futura", f"La fecha indicada ({f_val}) es posterior a hoy. ¿Desea continuar de todas formas?", parent=modal):
                    return

            self.fecha_operacion_atrasada = f_val
            self.hora_operacion_atrasada = h_val
            self.motivo_venta_atrasada = m_val
            self._mostrar_banner_venta_atrasada()
            modal.destroy()

        def _quitar():
            self.fecha_operacion_atrasada = None
            self.hora_operacion_atrasada = None
            self.motivo_venta_atrasada = None
            self._quitar_banner_venta_atrasada()
            modal.destroy()

        crear_boton(btn_box, "Aplicar Fecha", command=_aplicar, tipo="success", icono="✅").pack(side="right", padx=4)
        if self.fecha_operacion_atrasada:
            crear_boton(btn_box, "Volver a Fecha Actual", command=_quitar, tipo="warning", icono="🔄").pack(side="right", padx=4)
        crear_boton(btn_box, "Cancelar", command=modal.destroy, tipo="secondary", icono="❌").pack(side="right", padx=4)

    def _mostrar_banner_venta_atrasada(self):
        """Muestra un banner visible indicando que la próxima venta se registrará con fecha atrasada."""
        if not self.fecha_operacion_atrasada:
            self._quitar_banner_venta_atrasada()
            return
        if not hasattr(self, "banner_venta_atrasada") or not self.banner_venta_atrasada:
            self.banner_venta_atrasada = tk.Frame(self.ventana, bg="#FEF3C7", bd=1, relief="solid")
            lbl = tk.Label(self.banner_venta_atrasada, font=("Segoe UI", 9, "bold"), bg="#FEF3C7", fg="#92400E")
            lbl.pack(side="left", padx=10, pady=4)
            btn_q = tk.Button(self.banner_venta_atrasada, text="✖ Volver a Hoy", command=self._restablecer_fecha_hoy, bg="#DC2626", fg="white", font=("Segoe UI", 8, "bold"), relief="flat", cursor="hand2")
            btn_q.pack(side="right", padx=8, pady=2)
            self.lbl_texto_banner_atrasada = lbl

        txt = f"⚠️ MODO VENTA ATRASADA ACTIVO: Fecha de Operación = {self.fecha_operacion_atrasada} {self.hora_operacion_atrasada or ''} | Motivo: {self.motivo_venta_atrasada}"
        self.lbl_texto_banner_atrasada.config(text=txt)
        self.banner_venta_atrasada.pack(side="top", fill="x", pady=(0, 2), before=self.split_frame)

    def _quitar_banner_venta_atrasada(self):
        if hasattr(self, "banner_venta_atrasada") and self.banner_venta_atrasada:
            self.banner_venta_atrasada.pack_forget()

    def _restablecer_fecha_hoy(self):
        self.fecha_operacion_atrasada = None
        self.hora_operacion_atrasada = None
        self.motivo_venta_atrasada = None
        self._quitar_banner_venta_atrasada()

    def cargar_orden_operario_por_id(self, v_id: int):
        """Carga una orden de operario específica en el carrito principal."""
        if not self.verificar_caja_abierta("atender u ordenar cobro de operario"):
            return False
        orden = self.ventas_pendientes_cache.get(v_id)
        if not orden:
            try:
                resp = api.get(f"/ventas/{v_id}")
                if resp.status_code == 200:
                    orden = resp.json()
            except Exception:
                pass
        if not orden:
            messagebox.showerror("Error", f"No se encontró la orden #{v_id}.", parent=self.ventana)
            return False

        self.tabla.delete(*self.tabla.get_children())
        self._items_bloqueados_operario = set()
        self.orden_devuelta_id_activa = None
        self.orden_devuelta_data = None
        total_calc = 0.0
        for d in orden.get("detalles", []):
            nombre = d.get("item_nombre", "")
            cod = d.get("item_codigo", "")
            p_unit = float(d.get("precio_vendido", 0.0))
            c_raw = float(d.get("cantidad", 1))
            cant = int(c_raw) if c_raw.is_integer() else round(c_raw, 3)
            sub = float(d.get("subtotal", p_unit * cant))
            total_calc += sub
            iid_row = self.tabla.insert("", tk.END, text=str(cod), values=(
                nombre,
                self.formato_peso(p_unit),
                cant,
                self.formato_peso(sub)
            ), tags=("linea_operario",))
            self._items_bloqueados_operario.add(iid_row)

        self._orden_activa_data = dict(orden)
        self._orden_detalles_originales = [dict(d) for d in orden.get("detalles", [])]
        self.orden_id_activa = orden["id"]
        self.orden_numero_activa = orden.get("numero", "")
        self.total_general.set(orden.get("total", total_calc))
        self.actualizar_total()
        self.factura_num = self.orden_numero_activa
        self.lbl_factura.config(text=f"🧾 Factura (Operario): {self.factura_num}")
        self.cliente_id_seleccionado = orden.get("cliente_id")
        self.documento.set(orden.get("cliente_documento") or "")

        op_nombre = orden.get("operario_nombre", "Operario")
        self.lbl_banner_orden.config(text=f"👤 ATENDIENDO ORDEN DE: {op_nombre}  |  🧾 {self.orden_numero_activa}  |  💸 {self.formato_peso(self.total_general.get())}")
        try:
            if self.puede_procesar_venta and hasattr(self, "btn_devolver_banner") and self.btn_devolver_banner:
                self.btn_devolver_banner.pack(side="right", padx=4, pady=2)
        except Exception:
            pass
        self.banner_frame.pack(side="top", fill="x", pady=(0, 4), before=self.split_frame)

        self.ventana.lift()
        self.ventana.focus_force()
        return True

    def descartar_orden_operario_por_id(self, v_id: int):
        orden = self.ventas_pendientes_cache.get(v_id)
        op_nom = orden.get("operario_nombre", "Operario") if orden else "Operario"
        num = orden.get("numero", "") if orden else f"ID {v_id}"

        confirma = messagebox.askyesno(
            "Descartar Orden",
            f"¿Desea rechazar/anular la orden {num} enviada por {op_nom}?\n\nLos productos reservados se devolverán al inventario.",
            parent=self.ventana
        )
        if not confirma:
            return False
        try:
            resp = api.post(f"/ventas/{v_id}/anular")
            if resp.status_code in (200, 204):
                messagebox.showinfo("Orden Descartada", f"La orden {num} fue anulada y el stock fue liberado.", parent=self.ventana)
                if getattr(self, "orden_id_activa", None) == v_id:
                    self.cancelar_orden_activa()
                self.actualizar_ventas_operarios()
                self.productos_inventario = self.obtener_productos()
                return True
            else:
                messagebox.showerror("Error", f"No se pudo anular la orden: {resp.text}", parent=self.ventana)
                return False
        except Exception as e:
            messagebox.showerror("Error", f"Error al anular orden: {e}", parent=self.ventana)
            return False

    def refrescar_catalogo_central(self):
        """Recarga el catálogo en tiempo real desde el servidor central."""
        if getattr(self, "_registrando_venta", False):
            return
        self._ultimo_refresh_catalogo = time.time()
        self.productos_inventario = self.obtener_productos()
        self.actualizar_catalogo_live()

    def _on_focus_in_pos(self, event=None):
        """Refresca estado de caja, indicadores y catálogo central al recuperar foco (con debounce)."""
        if event is not None and getattr(event, "widget", None) is not self.ventana:
            return
        if getattr(self, "_registrando_venta", False):
            return
        ahora = time.time()
        if ahora - getattr(self, "_ultimo_refresh_catalogo", 0.0) >= 2.5:
            self._ultimo_refresh_catalogo = ahora
            self.productos_inventario = self.obtener_productos()
            self.actualizar_catalogo_live()
            self.actualizar_estado_caja()
            self.actualizar_indicadores_empleado_pos()

        # Si no hay ningún campo de texto enfocado activamente, mantener el cursor en entry_codigo
        try:
            foco_act = self.ventana.focus_get()
            if foco_act is None or foco_act == self.ventana or foco_act == getattr(self, "tabla", None):
                self.entry_codigo.focus_set()
        except Exception:
            pass

    def configurar_eventos(self):
        """Configurar eventos de teclado y focus continuo para lector de código de barras"""
        self.entry_codigo.bind('<Return>', lambda e: self.escanear_codigo())
        self.entry_codigo.bind('<KeyRelease>', self.on_codigo_change)
        self.entry_doc.bind('<Return>', lambda e: self.entry_codigo.focus_set())

        # Receptor de teclado local a la ventana de Ventas (evita fugas globales entre ventanas con bind_all)
        self.ventana.bind('<Key>', self._on_global_key_event, add="+")

        # La pantalla abre lista inmediatamente para escanear en entry_codigo
        self.entry_codigo.focus_set()
        self.actualizar_hora()
        self.ventana.bind('<FocusIn>', self._on_focus_in_pos)
        self._ultimo_refresh_catalogo = time.time()
        self.actualizar_estado_caja()
        self.actualizar_indicadores_empleado_pos()

        # Atajos de teclado globales
        comando_f12 = self.pagar if self.puede_procesar_venta else self.mandar_a_caja
        self.ventana.bind('<F12>', lambda e: comando_f12())
        self.ventana.bind('<F5>', lambda e: self.limpiar_formulario())
        self.ventana.bind('<F7>', lambda e: self.abrir_cajon_manual())
        self.ventana.bind('<F8>', lambda e: self.abrir_modal_cargar_material())
        self.ventana.bind('<F2>', self.abrir_catalogo_popup)
        self.ventana.bind('<F3>', self.abrir_operarios_popup)
        self.ventana.bind('<Control-n>', self.abrir_nueva_ventana_ventas)
        if sys.platform == "darwin":
            self.ventana.bind('<Command-n>', self.abrir_nueva_ventana_ventas)

    def abrir_cajon_manual(self, event=None):
        """Abre el cajón monedero manualmente (F7 / Botón) solicitando PIN de seguridad."""
        try:
            try:
                from interface.cajon_pin_manager import solicitar_pin_y_abrir_cajon
            except ImportError:
                from cajon_pin_manager import solicitar_pin_y_abrir_cajon
            solicitar_pin_y_abrir_cajon(
                parent=self.ventana,
                rol_usuario=getattr(self, "rol", "Operario"),
                nombre_usuario=getattr(self, "user_nombre", None) or getattr(self, "rol", "Usuario")
            )
        except Exception as e:
            messagebox.showerror("Error Cajón Monedero", f"Error al abrir cajón: {e}", parent=self.ventana)

    def actualizar_indicadores_empleado_pos(self):
        """
        Actualiza en tiempo real los indicadores de ventas, recaudo de clientes
        y nómina del empleado en la pantalla POS (Fase 6).
        Separa claramente la cartera/recaudo de clientes respecto a la nómina del empleado.
        """
        try:
            try:
                from interface.nomina_manager import obtener_resumen_ventas_y_recaudo_empleado
            except ImportError:
                from nomina_manager import obtener_resumen_ventas_y_recaudo_empleado

            uid = int(self.user_id) if str(self.user_id).isdigit() else None
            resumen = obtener_resumen_ventas_y_recaudo_empleado(
                usuario_id=uid,
                usuario_nombre=self.user_nombre,
                rol=self.rol
            )

            por_cobrar = float(resumen.get("por_cobrar_clientes", 0.0))
            total_pagado = float(resumen.get("total_pagado_clientes", 0.0))
            recaudado_hoy = float(resumen.get("recaudado_hoy", 0.0))

            if self.es_operario:
                val_trab = float(resumen.get("valor_trabajos_hoy", 0.0) or 0.0)
                rec_trab = float(resumen.get("dinero_recaudado_trabajos", 0.0) or 0.0)
                pend_trab = float(resumen.get("pendiente_por_cobrar_trabajos", 0.0) or 0.0)
                if hasattr(self, "lbl_ind_por_cobrar"):
                    self.lbl_ind_por_cobrar.config(text=f"📋 Mis trabajos hoy: {self.formato_peso(val_trab)}")
                if hasattr(self, "lbl_ind_total_pagado"):
                    self.lbl_ind_total_pagado.config(text=f"💵 Recaudado trabajos: {self.formato_peso(rec_trab)}")
                if hasattr(self, "lbl_ind_recaudado_hoy"):
                    self.lbl_ind_recaudado_hoy.config(text=f"⏳ Pendiente cobrar: {self.formato_peso(pend_trab)}")
            else:
                if hasattr(self, "lbl_ind_por_cobrar"):
                    self.lbl_ind_por_cobrar.config(text=f"📝 Por cobrar: {self.formato_peso(por_cobrar)}")
                if hasattr(self, "lbl_ind_total_pagado"):
                    self.lbl_ind_total_pagado.config(text=f"✅ Total pagado: {self.formato_peso(total_pagado)}")
                if hasattr(self, "lbl_ind_recaudado_hoy"):
                    self.lbl_ind_recaudado_hoy.config(text=f"💰 Recaudado hoy: {self.formato_peso(recaudado_hoy)}")

            if hasattr(self, "lbl_ind_nomina_pend"):
                nom_pend = float(resumen.get("nomina_por_cobrar", 0.0))
                com_pend = float(resumen.get("comision_pendiente", 0.0))
                porc_com = float(resumen.get("porcentaje_comision", 0.0))
                if getattr(self, "es_operario", False) or porc_com > 0:
                    suf_pct = f" ({porc_com:.0f}%)" if porc_com > 0 else ""
                    val_show = com_pend if com_pend > 0 else nom_pend
                    self.lbl_ind_nomina_pend.config(
                        text=f"💼 Comisión Pend.{suf_pct}: {self.formato_peso(val_show)}"
                    )
                else:
                    self.lbl_ind_nomina_pend.config(
                        text=f"🧾 Mi Nómina pendiente: {self.formato_peso(nom_pend)}"
                    )

            if hasattr(self, "lbl_ind_asistencia"):
                est_asist = resumen.get("asistencia_estado", "No registrada")
                sal_gen = bool(resumen.get("salario_diario_generado_hoy", False))
                if est_asist == "Presente":
                    color_a = "#059669"
                    txt_a = "📅 Asistencia: Confirmada ✅" if sal_gen else "📅 Asistencia: Presente ✅"
                elif "Sin Venta" in str(est_asist):
                    color_a = "#D97706"
                    txt_a = "📅 Asistencia: Marcada (Realiza 1ra venta para activar día)"
                else:
                    color_a = self.t["text_muted"]
                    txt_a = f"📅 Asistencia: {est_asist}"
                self.lbl_ind_asistencia.config(text=txt_a, fg=color_a)
        except Exception as e_ind:
            print("DEBUG: Error actualizando indicadores POS:", e_ind)

    def _on_global_key_event(self, event):
        """
        Receptor global de pulsaciones de teclado para soporte continuo de escáneres USB de código de barras.
        - Detecta ráfagas de alta velocidad (< 65ms entre teclas) enviadas por lectores USB.
        - Protege las ventanas modales de cobro para evitar alterar montos o confirmar accidentalmente.
        - Si un escaneo ocurre mientras el usuario está en otro campo (como documento de cliente),
          restaura el texto original del campo, procesa el código escaneado y reenfoca self.entry_codigo.
        - Si el foco está en self.entry_codigo, procesa normalmente al recibir Enter o al finalizar la ráfaga.
        """
        # 0. Aislamiento estricto por ventana: ignorar teclas provenientes de otras ventanas de Ventas o Dashboard
        try:
            if not self.ventana or not self.ventana.winfo_exists():
                return
            w_src = getattr(event, "widget", None)
            if w_src is not None and hasattr(w_src, "winfo_toplevel"):
                top_src = w_src.winfo_toplevel()
                if top_src is not None and top_src != self.ventana:
                    grab_act = self.ventana.grab_current()
                    if grab_act is None or grab_act.winfo_toplevel() != self.ventana:
                        return
        except Exception:
            pass

        now = time.time()
        delta = now - getattr(self, "_scanner_last_time", 0.0)
        self._scanner_last_time = now

        # 1. Ignorar teclas modificadoras
        if event.keysym in ("Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", 
                            "Caps_Lock", "Meta_L", "Meta_R", "Super_L", "Super_R"):
            return

        # 2. Protección de modales activos (ej: cobro/pago, autorización de crédito)
        grab_widget = None
        try:
            grab_widget = self.ventana.grab_current()
        except Exception:
            pass

        modal_activo = (grab_widget is not None and grab_widget != self.ventana) or getattr(self, "_dialogo_pago_activo", False)
        if modal_activo:
            if delta < 0.065:
                # Carácter rápido dentro de ventana modal -> ráfaga de escáner accidental
                self._scanner_modal_burst.append(event.char or "")
                return "break"
            if event.keysym in ("Return", "KP_Enter"):
                if len(getattr(self, "_scanner_modal_burst", [])) >= 3:
                    burst_code = "".join(self._scanner_modal_burst)
                    self._scanner_modal_burst = []
                    f_w = None
                    try:
                        f_w = self.ventana.focus_get()
                    except Exception:
                        pass
                    if f_w and hasattr(f_w, "get") and hasattr(f_w, "delete") and hasattr(f_w, "insert"):
                        try:
                            curr_val = f_w.get()
                            if curr_val.endswith(burst_code):
                                f_w.delete(0, tk.END)
                                f_w.insert(0, curr_val[:-len(burst_code)])
                        except Exception:
                            pass
                    return "break"
                self._scanner_modal_burst = []
            return

        focused_widget = None
        try:
            focused_widget = self.ventana.focus_get()
        except Exception:
            pass

        # 3. Tecla Return / Enter (final de escaneo o envío manual)
        if event.keysym in ("Return", "KP_Enter"):
            if getattr(self, "_scanner_no_enter_timer", None):
                try:
                    self.ventana.after_cancel(self._scanner_no_enter_timer)
                except Exception:
                    pass
                self._scanner_no_enter_timer = None

            burst = getattr(self, "_scanner_burst_chars", [])
            burst_str = "".join(burst).strip()
            self._scanner_burst_chars = []

            # Caso A: El foco está en el campo de código de barras
            if focused_widget == self.entry_codigo:
                codigo = self.codigo_entrada.get().strip() or burst_str
                self.escanear_codigo(codigo)
                return "break"

            # Caso B: Ráfaga de escaneo recibida mientras el usuario estaba en otro campo o control
            if burst_str and len(burst_str) >= 3:
                self._limpiar_sufijo_escaneo_en_entradas(burst_str)
                self.escanear_codigo(burst_str)
                try:
                    self.entry_codigo.focus_set()
                except Exception:
                    pass
                return "break"

            return

        # 4. Caracteres individuales
        ch = event.char
        if not ch or ch in ("\r", "\n"):
            return

        if delta <= 0.065:
            # Parte de ráfaga rápida
            self._scanner_burst_chars.append(ch)
            # Temporizador de respaldo para lectores sin tecla Enter
            if getattr(self, "_scanner_no_enter_timer", None):
                try:
                    self.ventana.after_cancel(self._scanner_no_enter_timer)
                except Exception:
                    pass
            self._scanner_no_enter_timer = self.ventana.after(85, self._on_scanner_burst_sin_enter)
        else:
            # Nueva secuencia de teclas
            self._scanner_burst_chars = [ch]
            if focused_widget is not None and focused_widget != self.entry_codigo:
                self._scanner_focused_widget = focused_widget
                if hasattr(focused_widget, "get"):
                    try:
                        self._scanner_widget_initial_val = focused_widget.get()
                    except Exception:
                        self._scanner_widget_initial_val = ""
                else:
                    self._scanner_widget_initial_val = ""
            else:
                self._scanner_focused_widget = None
                self._scanner_widget_initial_val = ""

    def _limpiar_sufijo_escaneo_en_entradas(self, codigo_escaneado):
        """
        Garantiza que el código de barras escaneado no quede incrustado accidentalmente
        en ningún campo de texto de la pantalla (documento del cliente, búsqueda de catálogo, etc.).
        """
        if not codigo_escaneado:
            return
        cod_s = str(codigo_escaneado).strip()
        if not cod_s:
            return

        # 1. Documento del cliente (self.documento y self.entry_doc)
        if hasattr(self, "documento"):
            doc_val = str(self.documento.get() or "")
            if doc_val.endswith(cod_s):
                limpio = doc_val[:-len(cod_s)]
                self.documento.set(limpio)
                if hasattr(self, "entry_doc"):
                    try:
                        self.entry_doc.delete(0, tk.END)
                        self.entry_doc.insert(0, limpio)
                    except Exception:
                        pass
        elif hasattr(self, "entry_doc"):
            try:
                curr = self.entry_doc.get()
                if curr.endswith(cod_s):
                    self.entry_doc.delete(0, tk.END)
                    self.entry_doc.insert(0, curr[:-len(cod_s)])
            except Exception:
                pass

        # 2. Búsqueda de catálogo
        if hasattr(self, "busqueda_catalogo"):
            b_val = str(self.busqueda_catalogo.get() or "")
            if b_val.endswith(cod_s):
                self.busqueda_catalogo.set(b_val[:-len(cod_s)])

        # 3. Widget que tenía foco si es distinto a entry_codigo
        try:
            f_w = self.ventana.focus_get()
            if f_w and f_w != getattr(self, "entry_codigo", None):
                if hasattr(f_w, "get") and hasattr(f_w, "delete") and hasattr(f_w, "insert"):
                    txt = f_w.get()
                    if txt.endswith(cod_s):
                        f_w.delete(0, tk.END)
                        f_w.insert(0, txt[:-len(cod_s)])
        except Exception:
            pass

    def _on_scanner_burst_sin_enter(self):
        """Maneja escáneres ópticos configurados sin envío de tecla Return al final."""
        self._scanner_no_enter_timer = None
        burst = getattr(self, "_scanner_burst_chars", [])
        if len(burst) >= 4:
            burst_str = "".join(burst).strip()
            self._scanner_burst_chars = []
            self._limpiar_sufijo_escaneo_en_entradas(burst_str)
            self.escanear_codigo(burst_str)
            try:
                self.entry_codigo.focus_set()
            except Exception:
                pass
        else:
            self._scanner_burst_chars = []

    def on_codigo_change(self, event):
        """Controlador de eventos de teclado en el campo de código de barras."""
        if event.keysym in ('Return', 'KP_Enter'):
            self.escanear_codigo()

    # ====================================================================================
    #   CATÁLOGO RÁPIDO Y FILTRADO EN TIEMPO REAL
    # ====================================================================================

    def actualizar_catalogo_live(self):
        """Filtra y actualiza la tabla del catálogo en tiempo real según el Tipo y la búsqueda"""
        if self.ventana_catalogo_instancia and getattr(self.ventana_catalogo_instancia, 'top', None) and self.ventana_catalogo_instancia.top.winfo_exists():
            self.ventana_catalogo_instancia.filtrar_catalogo()

        if not hasattr(self, 'tabla_catalogo') or self.tabla_catalogo is None or not getattr(self.tabla_catalogo, 'winfo_exists', lambda: False)():
            return

        tipo_sel = self.tipo_filtro.get().strip()
        if "Físico" in tipo_sel or "Fisico" in tipo_sel:
            tipo_filtro_clean = "Fisico"
        elif "Servicio" in tipo_sel:
            tipo_filtro_clean = "Servicio"
        else:
            tipo_filtro_clean = "Todos"

        busq = self.busqueda_catalogo.get().strip().lower()

        self.tabla_catalogo.delete(*self.tabla_catalogo.get_children())

        for p in self.productos_inventario:
            cod, nom, stock, precio, t_prod = p[0], p[1], p[2], p[3], p[4]
            es_var = p[8] if len(p) > 8 else False
            cod_barras = str(p[10] or "") if len(p) > 10 else ""

            # Filtro por tipo
            if tipo_filtro_clean != "Todos" and t_prod != tipo_filtro_clean:
                continue

            # Filtro por texto de búsqueda
            if busq and (
                busq not in str(cod).lower()
                and busq not in str(nom).lower()
                and busq not in cod_barras.lower()
            ):
                continue

            precio_str = "Variable" if es_var else self.formato_peso(precio)
            stock_str = "—" if t_prod == "Servicio" else str(stock)
            self.tabla_catalogo.insert("", tk.END, text=str(cod), values=(
                cod,
                nom,
                stock_str,
                precio_str
            ))

    def _abrir_gestor_servicios_operario(self, parent_ref=None, on_saved=None):
        """Gestor completo del catálogo privado de servicios de producción para el operario actual."""
        parent_win = parent_ref or self.ventana
        dlg = tk.Toplevel(parent_win)
        dlg.title("🛠️ Mis Servicios Privados - Operario")
        dlg.transient(parent_win)
        dlg.grab_set()
        t = aplicar_tema(dlg)
        dlg.configure(bg=t["bg_app"])
        calcular_geometria_segura(dlg, 920, 600, 740, 460)

        header = tk.Frame(dlg, bg=t["bg_header"])
        header.pack(fill="x")
        tk.Label(
            header,
            text=f"🛠️ CATÁLOGO PRIVADO DE SERVICIOS — {self.user_nombre or 'Operario'}",
            font=("Segoe UI", 12, "bold"),
            bg=t["bg_header"],
            fg=t["text_header"],
        ).pack(side="left", padx=15, pady=10)

        body = tk.Frame(dlg, bg=t["bg_app"], padx=14, pady=10)
        body.pack(fill="both", expand=True)

        # Panel superior: formulario de creación/edición
        form = tk.LabelFrame(
            body,
            text=" 📝 Crear o Editar Servicio Privado ",
            font=("Segoe UI", 10, "bold"),
            bg=t["bg_surface"],
            fg=t["text_main"],
            padx=12,
            pady=8,
        )
        form.pack(fill="x", pady=(0, 8))

        servicio_sel_id = {"id": None, "codigo": None, "estado": "Activo"}
        var_nombre = tk.StringVar()
        var_desc = tk.StringVar()
        var_categoria = tk.StringVar(value="Producción")
        var_precio_var = tk.BooleanVar(value=False)
        var_buscar = tk.StringVar()
        servicios_cache = []

        tk.Label(form, text="Nombre *:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).grid(row=0, column=0, sticky="w", padx=4, pady=4)
        ent_nombre = tk.Entry(form, textvariable=var_nombre, font=("Segoe UI", 10), width=28, bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"], relief="solid", bd=1)
        ent_nombre.grid(row=0, column=1, sticky="ew", padx=4, pady=4)

        tk.Label(form, text="Precio ($ COP) *:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).grid(row=0, column=2, sticky="w", padx=(12, 4), pady=4)
        ent_precio = CurrencyEntry(form, initial_value=0, show_symbol=True, width=18, bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"], relief="solid", bd=1)
        ent_precio.grid(row=0, column=3, sticky="w", padx=4, pady=4)

        tk.Label(form, text="Descripción:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).grid(row=1, column=0, sticky="w", padx=4, pady=4)
        ent_desc = tk.Entry(form, textvariable=var_desc, font=("Segoe UI", 9), width=28, bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"], relief="solid", bd=1)
        ent_desc.grid(row=1, column=1, sticky="ew", padx=4, pady=4)

        tk.Label(form, text="Categoría:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).grid(row=1, column=2, sticky="w", padx=(12, 4), pady=4)
        ent_cat = tk.Entry(form, textvariable=var_categoria, font=("Segoe UI", 9), width=18, bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"], relief="solid", bd=1)
        ent_cat.grid(row=1, column=3, sticky="w", padx=4, pady=4)

        chk_var = tk.Checkbutton(
            form,
            text="Permitir precio variable al agregar al carrito",
            variable=var_precio_var,
            bg=t["bg_surface"],
            fg=t["text_main"],
            activebackground=t["bg_surface"],
            selectcolor=t["bg_surface_alt"],
            font=("Segoe UI", 9),
        )
        chk_var.grid(row=2, column=0, columnspan=2, sticky="w", padx=4, pady=(2, 4))

        lbl_modo = tk.Label(form, text="➕ Modo: Nuevo servicio privado", font=("Segoe UI", 9, "italic"), bg=t["bg_surface"], fg="#2563EB")
        lbl_modo.grid(row=2, column=2, columnspan=2, sticky="e", padx=4, pady=(2, 4))
        form.columnconfigure(1, weight=1)

        def _limpiar_form():
            servicio_sel_id["id"] = None
            servicio_sel_id["codigo"] = None
            servicio_sel_id["estado"] = "Activo"
            var_nombre.set("")
            var_desc.set("")
            var_categoria.set("Producción")
            var_precio_var.set(False)
            ent_precio.set_value(0)
            lbl_modo.config(text="➕ Modo: Nuevo servicio privado", fg="#2563EB")
            ent_nombre.focus_set()

        # Barra de búsqueda y tabla
        barra_busq = tk.Frame(body, bg=t["bg_app"])
        barra_busq.pack(fill="x", pady=(0, 6))
        tk.Label(barra_busq, text="🔍 Buscar servicio:", font=("Segoe UI", 9, "bold"), bg=t["bg_app"], fg=t["text_main"]).pack(side="left", padx=(0, 6))
        ent_buscar = tk.Entry(barra_busq, textvariable=var_buscar, font=("Segoe UI", 10), bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"], relief="solid", bd=1)
        ent_buscar.pack(side="left", fill="x", expand=True, ipady=2)

        table_box = tk.Frame(body, bg=t["bg_surface"], bd=1, relief="solid")
        table_box.pack(fill="both", expand=True)
        table_box.rowconfigure(0, weight=1)
        table_box.columnconfigure(0, weight=1)

        cols = ("ID", "Código", "Servicio", "Descripción", "Categoría", "Precio", "Variable", "Estado")
        tree_srv = ttk.Treeview(table_box, columns=cols, show="headings", selectmode="browse")
        anchos = {"ID": 50, "Código": 90, "Servicio": 190, "Descripción": 190, "Categoría": 100, "Precio": 110, "Variable": 65, "Estado": 80}
        for c in cols:
            tree_srv.heading(c, text=c)
            tree_srv.column(c, width=anchos.get(c, 90), anchor="e" if c == "Precio" else ("w" if c in ("Servicio", "Descripción") else "center"))
        sc_y = ttk.Scrollbar(table_box, orient="vertical", command=tree_srv.yview)
        tree_srv.configure(yscrollcommand=sc_y.set)
        tree_srv.grid(row=0, column=0, sticky="nsew")
        sc_y.grid(row=0, column=1, sticky="ns")

        def _poblar_tabla(*_args):
            for it in tree_srv.get_children():
                tree_srv.delete(it)
            q = var_buscar.get().strip().lower()
            for s in servicios_cache:
                texto = f"{s.get('codigo', '')} {s.get('nombre', '')} {s.get('descripcion', '')} {s.get('categoria', '')}".lower()
                if q and q not in texto:
                    continue
                tree_srv.insert(
                    "",
                    tk.END,
                    values=(
                        s.get("id"),
                        s.get("codigo", ""),
                        s.get("nombre", ""),
                        s.get("descripcion") or "",
                        s.get("categoria") or "Servicios",
                        self.formato_peso(float(s.get("precio_venta") or 0.0)),
                        "Sí" if s.get("precio_variable") else "No",
                        s.get("estado") or "Activo",
                    ),
                )

        def _cargar_servicios():
            servicios_cache.clear()
            try:
                resp = api.get("/servicios?solo_activos=false&size=500")
                if resp.status_code == 200:
                    data = resp.json()
                    items = data.get("items", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                    servicios_cache.extend(items)
            except Exception as exc:
                messagebox.showerror("Error", f"No fue posible consultar tus servicios: {exc}", parent=dlg)
            _poblar_tabla()

        def _sync_catalogo_pos():
            self.productos_inventario = self.obtener_productos()
            self.actualizar_catalogo_live()
            if callable(on_saved):
                try:
                    on_saved()
                except Exception:
                    pass

        def _guardar_servicio():
            nom = var_nombre.get().strip()
            pre = float(ent_precio.get_value() or 0.0)
            if not nom or pre <= 0:
                messagebox.showwarning("Datos incompletos", "Ingresa el nombre y un precio mayor a cero.", parent=dlg)
                return
            payload = {
                "nombre": nom,
                "descripcion": var_desc.get().strip(),
                "categoria": var_categoria.get().strip() or "Producción",
                "precio_venta": pre,
                "tipo_servicio": "Interno",
                "costo_proveedor": 0.0,
                "genera_comision": True,
                "precio_variable": bool(var_precio_var.get()),
            }
            try:
                sid = servicio_sel_id["id"]
                if sid:
                    resp = api.put(f"/servicios/{sid}", json=payload)
                else:
                    resp = api.post("/servicios", json=payload)
                if resp.status_code not in (200, 201):
                    _st, raw = _extraer_error_respuesta_venta(resp)
                    messagebox.showerror("Error", str(raw), parent=dlg)
                    return
                _limpiar_form()
                _cargar_servicios()
                _sync_catalogo_pos()
                messagebox.showinfo("✅ Servicio Guardado", f"El servicio '{nom}' se guardó en tu catálogo privado.", parent=dlg)
            except Exception as exc:
                messagebox.showerror("Error", f"No se pudo guardar el servicio: {exc}", parent=dlg)

        def _on_select(_e=None):
            sel = tree_srv.selection()
            if not sel:
                return
            vals = tree_srv.item(sel[0], "values")
            if not vals:
                return
            sid = int(vals[0])
            srv = next((s for s in servicios_cache if int(s.get("id", 0)) == sid), None)
            if not srv:
                return
            servicio_sel_id["id"] = sid
            servicio_sel_id["codigo"] = srv.get("codigo")
            servicio_sel_id["estado"] = srv.get("estado") or "Activo"
            var_nombre.set(srv.get("nombre") or "")
            var_desc.set(srv.get("descripcion") or "")
            var_categoria.set(srv.get("categoria") or "Producción")
            var_precio_var.set(bool(srv.get("precio_variable", False)))
            ent_precio.set_value(float(srv.get("precio_venta") or 0.0))
            lbl_modo.config(text=f"✏️ Editando: {srv.get('codigo')} - {srv.get('nombre')}", fg="#D97706")

        def _toggle_estado():
            sel = tree_srv.selection()
            if not sel:
                messagebox.showwarning("Selecciona un servicio", "Elige primero un servicio de la tabla.", parent=dlg)
                return
            vals = tree_srv.item(sel[0], "values")
            sid = int(vals[0])
            srv = next((s for s in servicios_cache if int(s.get("id", 0)) == sid), None)
            if not srv:
                return
            est_actual = str(srv.get("estado") or "Activo")
            nuevo_est = "Inactivo" if est_actual == "Activo" else "Activo"
            accion_txt = "desactivar (conservando su historial)" if nuevo_est == "Inactivo" else "reactivar"
            if not messagebox.askyesno("Confirmar cambio", f"¿Deseas {accion_txt} el servicio '{srv.get('nombre')}'?", parent=dlg):
                return
            try:
                if nuevo_est == "Inactivo":
                    resp = api.delete(f"/servicios/{sid}")
                else:
                    resp = api.patch(f"/inventario/articulo/{srv.get('codigo')}/estado", params={"estado": "Activo"})
                if resp.status_code not in (200, 204):
                    _st, raw = _extraer_error_respuesta_venta(resp)
                    messagebox.showerror("Error", str(raw), parent=dlg)
                    return
                _limpiar_form()
                _cargar_servicios()
                _sync_catalogo_pos()
            except Exception as exc:
                messagebox.showerror("Error", f"No se pudo cambiar el estado: {exc}", parent=dlg)

        def _agregar_al_carrito_desde_gestor():
            sel = tree_srv.selection()
            if not sel:
                messagebox.showwarning("Selecciona un servicio", "Elige primero un servicio de la tabla.", parent=dlg)
                return
            vals = tree_srv.item(sel[0], "values")
            sid = int(vals[0])
            srv = next((s for s in servicios_cache if int(s.get("id", 0)) == sid), None)
            if not srv:
                return
            if str(srv.get("estado") or "Activo") != "Activo":
                messagebox.showwarning("Servicio Inactivo", "Reactiva el servicio antes de agregarlo a una orden.", parent=dlg)
                return
            precio_u = float(srv.get("precio_venta") or 0.0)
            if srv.get("precio_variable"):
                p_in = self.solicitar_precio_variable(srv.get("nombre"), precio_u, parent=dlg)
                if p_in is None:
                    return
                precio_u = p_in
            self.agregar_producto(srv.get("codigo"), srv.get("nombre"), precio_u)
            dlg.destroy()

        tree_srv.bind("<<TreeviewSelect>>", _on_select)
        tree_srv.bind("<Double-1>", lambda _e: _agregar_al_carrito_desde_gestor())
        var_buscar.trace_add("write", _poblar_tabla)

        footer = tk.Frame(body, bg=t["bg_app"])
        footer.pack(fill="x", pady=(8, 0))
        crear_boton(footer, "Guardar Servicio", command=_guardar_servicio, tipo="success", icono="💾", tam_fuente=9).pack(side="left", padx=(0, 6))
        crear_boton(footer, "Nuevo / Limpiar", command=_limpiar_form, tipo="secondary", icono="➕", tam_fuente=9).pack(side="left", padx=4)
        crear_boton(footer, "Activar / Desactivar", command=_toggle_estado, tipo="warning", icono="⏯️", tam_fuente=9).pack(side="left", padx=4)
        crear_boton(footer, "Refrescar", command=_cargar_servicios, tipo="info", icono="🔄", tam_fuente=9).pack(side="left", padx=4)
        crear_boton(footer, "Cerrar", command=dlg.destroy, tipo="secondary", icono="✖", tam_fuente=9).pack(side="right", padx=(6, 0))
        crear_boton(footer, "Agregar al Carrito", command=_agregar_al_carrito_desde_gestor, tipo="primary", icono="🛒", tam_fuente=9).pack(side="right", padx=4)

        _cargar_servicios()
        ent_nombre.focus_set()

    def _abrir_modal_servicio_operario(self):
        """Crea un servicio privado visible únicamente para el operario actual."""
        modal = tk.Toplevel(self.ventana)
        modal.title("Agregar servicio propio")
        modal.transient(self.ventana)
        modal.grab_set()
        t = aplicar_tema(modal)
        modal.configure(bg=t["bg_surface"])
        calcular_geometria_segura(modal, 440, 360, 380, 300)

        body = tk.Frame(modal, bg=t["bg_surface"], padx=18, pady=14)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="➕ NUEVO SERVICIO DEL OPERARIO", font=("Segoe UI", 12, "bold"), bg=t["bg_surface"], fg=t["text_main"]).pack(pady=(0, 12))

        tk.Label(body, text="Nombre:", bg=t["bg_surface"], fg=t["text_main"]).pack(anchor="w")
        nombre = tk.Entry(body, bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"])
        nombre.pack(fill="x", pady=(2, 8))
        tk.Label(body, text="Descripción:", bg=t["bg_surface"], fg=t["text_main"]).pack(anchor="w")
        descripcion = tk.Entry(body, bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"])
        descripcion.pack(fill="x", pady=(2, 8))
        tk.Label(body, text="Precio:", bg=t["bg_surface"], fg=t["text_main"]).pack(anchor="w")
        precio = CurrencyEntry(body, initial_value=0, show_symbol=True, width=30, bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"])
        precio.pack(fill="x", pady=(2, 14))

        def guardar():
            nombre_val = nombre.get().strip()
            precio_val = precio.get_value()
            if not nombre_val or precio_val <= 0:
                messagebox.showwarning("Datos incompletos", "El nombre y el precio son obligatorios.", parent=modal)
                return
            try:
                resp = api.post("/servicios", json={
                    "nombre": nombre_val,
                    "descripcion": descripcion.get().strip(),
                    "precio_venta": precio_val,
                    "tipo_servicio": "Interno",
                    "costo_proveedor": 0,
                    "genera_comision": True,
                    "precio_variable": False
                })
                if resp.status_code not in (200, 201):
                    detalle = resp.json().get("detail", resp.text)
                    messagebox.showerror("Error", str(detalle), parent=modal)
                    return
                modal.destroy()
                self.productos_inventario = self.obtener_productos()
                self.actualizar_catalogo_live()
            except Exception as exc:
                messagebox.showerror("Error de conexión", str(exc), parent=modal)

        botones = tk.Frame(body, bg=t["bg_surface"])
        botones.pack(fill="x")
        crear_boton(botones, text="Cancelar", command=modal.destroy, tipo="secondary", tam_fuente=9).pack(side="left")
        crear_boton(botones, text="Guardar servicio", command=guardar, tipo="success", tam_fuente=9).pack(side="right")

    def on_catalogo_doble_click(self, event=None):
        """Agrega al carrito el producto seleccionado en el catálogo rápido"""
        if not self.verificar_caja_abierta("agregar productos del catálogo"):
            return
        sel = self.tabla_catalogo.selection()
        if not sel:
            return
        cod = self.tabla_catalogo.item(sel[0], "text")
        producto = next((p for p in self.productos_inventario if str(p[0]) == str(cod) or str(p[0]).zfill(5) == str(cod).zfill(5)), None)
        if not producto:
            return

        tipo_prod = producto[4]
        es_var = producto[8] if len(producto) > 8 else False
        precio = producto[3]

        if producto[2] > 0 or tipo_prod == "Servicio":
            if es_var:
                precio_ingresado = self.solicitar_precio_variable(producto[1], precio, parent=self.ventana)
                if precio_ingresado is None:
                    return
                precio = precio_ingresado
            self.agregar_producto(producto[0], producto[1], precio)
        else:
            messagebox.showwarning("Sin Stock", f"El producto '{producto[1]}' no tiene stock disponible.", parent=self.ventana)

    # ====================================================================================
    #   FLUJO CAJA Y OPERARIOS (MANDAR A CAJA / AUTORIZACIÓN ADMIN)
    # ====================================================================================

    def _calcular_fingerprint_carrito(self, metodo_pago: str, total: float, id_cliente=None, doc_cli: str = ""):
        """Construye una huella determinística del intento lógico de venta actual."""
        filas = []
        for i in self.tabla.get_children():
            cod = str(self.tabla.item(i, "text") or "").strip()
            vals = self.tabla.item(i, "values") or ()
            nom = str(vals[0]) if len(vals) > 0 else ""
            pre = round(self.limpiar_precio(vals[1]), 2) if len(vals) > 1 else 0.0
            c_raw = float(vals[2]) if len(vals) > 2 else 1.0
            cant = int(c_raw) if c_raw.is_integer() else round(c_raw, 3)
            filas.append((cod, nom, pre, cant))
        return (
            getattr(self, "orden_id_activa", None),
            str(metodo_pago or ""),
            round(float(total or 0.0), 2),
            str(id_cliente or ""),
            str(doc_cli or "").strip(),
            tuple(filas),
        )

    def _obtener_idempotency_key_venta(self, fingerprint) -> str:
        """
        Devuelve el idempotency_key para el intento actual.
        Si se reintenta exactamente la misma operación tras un error de red, reutiliza la misma clave
        para impedir ventas duplicadas. Si cambia el carrito o se limpia el formulario, genera una nueva.
        """
        if self._venta_idempotency_key and self._venta_fingerprint == fingerprint:
            return self._venta_idempotency_key
        self._venta_idempotency_key = f"pos-{uuid.uuid4()}"
        self._venta_fingerprint = fingerprint
        return self._venta_idempotency_key

    def _restaurar_boton_principal_pos(self):
        """Restaura el botón principal del footer POS según el rol."""
        if not hasattr(self, "btn_accion_principal") or not self.btn_accion_principal:
            return
        try:
            if self.btn_accion_principal.winfo_exists():
                if self.puede_procesar_venta:
                    txt = "💳 PROCESAR PAGO (F12)"
                elif getattr(self, "orden_devuelta_id_activa", None):
                    txt = "📤 REENVIAR A CAJA (F12)"
                else:
                    txt = "📤 MANDAR A CAJA (F12)"
                self.btn_accion_principal.config(state="normal", text=txt)
        except Exception:
            pass

    def mandar_a_caja(self):
        """Envía (o reenvía si fue devuelta) la orden actual a Caja en estado Pendiente_Caja."""
        if getattr(self, "_registrando_venta", False):
            return
        if not self.verificar_caja_abierta("enviar pedidos a caja"):
            return
        if len(self.tabla.get_children()) == 0:
            messagebox.showwarning("Carrito Vacío", "Agregue al menos un producto o servicio antes de mandar a caja.", parent=self.ventana)
            return

        total = self.total_general.get()
        if total <= 0:
            messagebox.showwarning("Total Inválido", "El total de la venta debe ser mayor a cero.", parent=self.ventana)
            return

        orden_dev_id = getattr(self, "orden_devuelta_id_activa", None)
        es_reenvio = bool(orden_dev_id)
        num_dev = (getattr(self, "orden_devuelta_data", None) or {}).get("numero", f"#{orden_dev_id}")
        confirma = messagebox.askyesno(
            "Confirmar Reenvío a Caja" if es_reenvio else "Confirmar Envío a Caja",
            (
                f"¿Desea reenviar la orden corregida {num_dev} por {self.formato_peso(total)} a Caja?"
                if es_reenvio
                else f"¿Desea enviar esta orden por {self.formato_peso(total)} a Caja?\n\nEl Administrador la cobrará."
            ),
            parent=self.ventana,
        )
        if not confirma:
            return

        try:
            detalles_payload = []
            for i in self.tabla.get_children():
                codigo = self.tabla.item(i, "text")
                valores = self.tabla.item(i, "values")
                nombre = valores[0]
                precio_limpio = self.limpiar_precio(valores[1])
                c_raw = float(valores[2])
                cantidad = int(c_raw) if c_raw.is_integer() else round(c_raw, 3)
                subtotal = round(precio_limpio * cantidad, 2)

                tipo_item = "Producto"
                item_id = None
                costo = 0.0

                for p in self.productos_inventario:
                    cod_p = str(p[0]).strip()
                    cod_c = str(codigo).strip()
                    if cod_p.lower() == cod_c.lower() or cod_p.zfill(5) == cod_c.zfill(5):
                        tipo_item = "Servicio" if p[4] == "Servicio" else "Producto"
                        item_id = p[6]
                        costo = p[7]
                        prov_id = p[5]
                        if tipo_item == "Servicio" and prov_id and (costo is None or float(costo or 0) <= 0):
                            costo = precio_limpio
                        break

                if not item_id and orden_dev_id:
                    for d_ex in (getattr(self, "orden_devuelta_data", None) or {}).get("detalles", []):
                        if str(d_ex.get("item_codigo") or "").strip().lower() == str(codigo).strip().lower():
                            item_id = d_ex.get("item_id")
                            tipo_item = d_ex.get("tipo_item", "Servicio")
                            costo = float(d_ex.get("costo_unitario") or 0.0)
                            break

                if not item_id:
                    messagebox.showerror("Error", f"No se pudo identificar el producto o servicio con código '{codigo}'.", parent=self.ventana)
                    return

                detalles_payload.append({
                    "tipo_item": tipo_item,
                    "item_id": item_id,
                    "item_codigo": str(codigo),
                    "item_nombre": nombre,
                    "precio_original": precio_limpio,
                    "precio_vendido": precio_limpio,
                    "cantidad": cantidad,
                    "descuento": 0.0,
                    "subtotal": subtotal,
                    "costo_unitario": costo,
                })

            doc_val = self.documento.get().strip()
            cliente_id_val = (
                int(self.cliente_id_seleccionado)
                if getattr(self, "cliente_id_seleccionado", None) and str(self.cliente_id_seleccionado).isdigit()
                else None
            )
            es_esp = getattr(self, "var_turno_especial", None) and self.var_turno_especial.get()
            motivo_esp = (
                getattr(self, "var_motivo_especial", None)
                and self.var_motivo_especial.get()
                or "Cliente solicita específicamente al operario"
            )
            fp = self._calcular_fingerprint_carrito("Pendiente_Caja", total, cliente_id_val, doc_val)
            idem_key = self._obtener_idempotency_key_venta(fp)

            self._registrando_venta = True
            _op_crit_orden = f"orden_{idem_key}"
            try:
                from session_manager import session_mgr as _sm_ord
            except ImportError:
                from interface.session_manager import session_mgr as _sm_ord
            try:
                from interface.diagnostico_estabilidad import monitor_estabilidad as _mon_ord
            except ImportError:
                from diagnostico_estabilidad import monitor_estabilidad as _mon_ord  # type: ignore
            _sm_ord.registrar_operacion_critica(_op_crit_orden)
            _mon_ord_id = _mon_ord.iniciar_operacion("Ventas", "mandar_a_caja", f"total={total}")

            if hasattr(self, "btn_accion_principal") and self.btn_accion_principal:
                self.btn_accion_principal.config(state="disabled", text="⏳ Registrando venta...")
                self.ventana.update_idletasks()

            def _worker_orden():
                try:
                    term_id = api.sincronizar_terminal_id() or api.terminal_id or 1
                    if orden_dev_id:
                        payload_reenvio = {
                            "cliente_id": cliente_id_val,
                            "cliente_documento": doc_val if doc_val else None,
                            "terminal_id": term_id,
                            "subtotal": total,
                            "descuento": 0.0,
                            "total": total,
                            "detalles": detalles_payload,
                        }
                        resp = api.put(f"/ventas/{int(orden_dev_id)}/reenviar-caja", json=payload_reenvio, timeout=12.0)
                    else:
                        payload = {
                            "idempotency_key": idem_key,
                            "cliente_id": cliente_id_val,
                            "cliente_documento": doc_val if doc_val else None,
                            "terminal_id": term_id,
                            "subtotal": total,
                            "descuento": 0.0,
                            "total": total,
                            "estado": "Pendiente_Caja",
                            "pagos": [],
                            "detalles": detalles_payload,
                            "es_turno_especial": bool(es_esp),
                            "motivo_especial": motivo_esp if es_esp else None,
                        }
                        resp = api.post("/ventas", json=payload, timeout=12.0)
                        if getattr(resp, "is_network_error", False):
                            time.sleep(0.8)
                            if api.esta_disponible(forzar=True):
                                resp_rec = api.get(f"/ventas/por-idempotencia/{idem_key}", timeout=6.0)
                                if resp_rec.status_code == 200:
                                    resp = resp_rec
                    self._ui_dispatcher.publicar(lambda r=resp: _finalizar_orden(r, None))
                except Exception as exc_w:
                    _sm_ord.finalizar_operacion_critica(_op_crit_orden)
                    _mon_ord.finalizar_operacion(_mon_ord_id, ok=False, detalle=str(exc_w))
                    self._registrando_venta = False
                    self._ui_dispatcher.publicar(lambda _e=exc_w: _finalizar_orden(None, _e))

            def _finalizar_orden(resp, exc_w):
                _sm_ord.finalizar_operacion_critica(_op_crit_orden)
                _mon_ord.finalizar_operacion(_mon_ord_id, ok=(exc_w is None and resp is not None and resp.status_code in (200, 201)))
                self._registrando_venta = False
                if exc_w is not None:
                    self._restaurar_boton_principal_pos()
                    msg_claro = formatear_error_venta_usuario(exc_w)
                    messagebox.showerror(
                        "No se pudo enviar la venta a caja",
                        f"{msg_claro}\n\nLa orden no se envió.",
                        parent=self.ventana,
                    )
                    return
                if resp is not None and resp.status_code in (200, 201):
                    venta_resp = resp.json()
                    numero_venta = venta_resp.get("numero", "")
                    id_central = venta_resp.get("id", "")
                    self._venta_idempotency_key = None
                    self._venta_fingerprint = None
                    self.orden_devuelta_id_activa = None
                    self.orden_devuelta_data = None
                    self._restaurar_boton_principal_pos()
                    self.limpiar_formulario()
                    self.productos_inventario = self.obtener_productos()
                    self.actualizar_catalogo_live()
                    self.actualizar_ordenes_devueltas_operario(reprogramar=False)
                    titulo_ok = "✅ Orden Reenviada a Caja" if es_reenvio else "✅ Venta Enviada a Caja"
                    cuerpo_ok = (
                        f"Orden corregida reenviada exitosamente a Caja.\n\n"
                        if es_reenvio
                        else "Venta registrada correctamente en cola de Caja.\n\n"
                    )
                    messagebox.showinfo(
                        titulo_ok,
                        f"{cuerpo_ok}"
                        f"🧾 N° de Venta: {numero_venta} (ID #{id_central})\n"
                        f"💸 Monto: {self.formato_peso(total)}\n"
                        f"👤 Operario: {self.user_nombre or 'Operario'}\n\n"
                        f"El Administrador ya puede verla y procesar el cobro en su caja.",
                        parent=self.ventana,
                    )
                else:
                    self._restaurar_boton_principal_pos()
                    status_code, raw_err = _extraer_error_respuesta_venta(resp)
                    msg_claro = formatear_error_venta_usuario(raw_err, status_code=status_code)
                    messagebox.showerror(
                        "No se pudo enviar la venta a caja",
                        f"{msg_claro}\n\nLa orden no se envió.",
                        parent=self.ventana,
                    )

            threading.Thread(target=_worker_orden, daemon=True).start()
        except Exception as e:
            self._registrando_venta = False
            self._restaurar_boton_principal_pos()
            msg_claro = formatear_error_venta_usuario(e)
            messagebox.showerror(
                "No se pudo enviar la venta a caja",
                f"{msg_claro}\n\nLa orden no se envió.",
                parent=self.ventana,
            )

    def actualizar_ventas_operarios(self, reprogramar: bool = True):
        """Consulta periódicamente en segundo plano las ventas pendientes de caja enviadas por operarios."""
        if not getattr(self, 'puede_procesar_venta', False):
            return

        if not self._poll_operarios_en_curso:
            self._poll_operarios_en_curso = True

            def _worker_ops():
                ventas = None
                try:
                    resp = api.get("/ventas/pendientes-caja", timeout=4.0)
                    if resp.status_code == 200:
                        ventas = resp.json()
                    else:
                        print(f"DEBUG Admin: Error al consultar pendientes de caja: {resp.status_code}")
                except Exception as e:
                    print("DEBUG: Error actualizando ventas operarios:", e)

                def _aplicar_ops():
                    self._poll_operarios_en_curso = False
                    if ventas is None or not self.ventana.winfo_exists():
                        return
                    try:
                        new_cache = {v['id']: v for v in ventas}
                        cant = len(ventas)
                        prev_cant = len(self.ventas_pendientes_cache)

                        if set(new_cache.keys()) != set(self.ventas_pendientes_cache.keys()):
                            if cant > prev_cant:
                                try:
                                    self.ventana.bell()
                                except Exception:
                                    pass

                            if getattr(self, 'tabla_operarios', None) and getattr(self.tabla_operarios, 'winfo_exists', lambda: False)():
                                sel_prev = self.tabla_operarios.selection()
                                sel_id = self.tabla_operarios.item(sel_prev[0], "text") if sel_prev else None

                                self.tabla_operarios.delete(*self.tabla_operarios.get_children())
                                for v in ventas:
                                    v_id = v['id']
                                    num = v.get('numero', '')
                                    operario = v.get('operario_nombre', f"Operario {v.get('usuario_id')}")
                                    total_fmt = self.formato_peso(v.get('total', 0.0))
                                    hora = v.get('hora', '')
                                    item_row = self.tabla_operarios.insert("", tk.END, text=str(v_id), values=(num, operario, total_fmt, hora))
                                    if sel_id and str(v_id) == str(sel_id):
                                        self.tabla_operarios.selection_set(item_row)

                        self.ventas_pendientes_cache = new_cache

                        if hasattr(self, "btn_operarios_popup") and self.btn_operarios_popup and self.btn_operarios_popup.winfo_exists():
                            if cant > 0:
                                self.btn_operarios_popup.config(text=f"📥 Operarios [🔴 {cant}]", bg="#DC2626", fg="white")
                            else:
                                self.btn_operarios_popup.config(text="📥 Operarios [🟢 0]", bg="#16A34A", fg="white")

                        if getattr(self, 'lbl_badge_operarios', None) and self.lbl_badge_operarios.winfo_exists():
                            if cant > 0:
                                self.lbl_badge_operarios.config(text=f"🔴 {cant} Pend.", fg="#DC2626")
                            else:
                                self.lbl_badge_operarios.config(text="🟢 0 Pend.", fg="#16A34A")

                        if self.ventana_operarios_instancia and getattr(self.ventana_operarios_instancia, 'top', None) and self.ventana_operarios_instancia.top.winfo_exists():
                            self.ventana_operarios_instancia.actualizar_tabla(ventas)
                    except Exception:
                        pass

                self._ui_dispatcher.publicar(_aplicar_ops)

            threading.Thread(target=_worker_ops, daemon=True, name="VmPOS-PollOperarios").start()

        if reprogramar:
            if hasattr(self, '_timer_operarios') and self._timer_operarios:
                try:
                    if self.ventana.winfo_exists():
                        self.ventana.after_cancel(self._timer_operarios)
                except Exception:
                    pass
                self._timer_operarios = None
            try:
                if self.ventana.winfo_exists():
                    self._timer_operarios = self.ventana.after(3000, self.actualizar_ventas_operarios)
            except Exception:
                pass

    def on_operario_venta_select(self, event=None):
        """Carga en la caja del Administrador la venta seleccionada enviada por el operario"""
        if not self.verificar_caja_abierta("atender u ordenar cobro de operario"):
            return
        sel = self.tabla_operarios.selection()
        if not sel:
            return
        v_id_str = self.tabla_operarios.item(sel[0], "text")
        try:
            v_id = int(v_id_str)
        except:
            return

        orden = self.ventas_pendientes_cache.get(v_id)
        if not orden:
            return

        # Limpiar carrito actual y cargar los ítems del operario
        self.tabla.delete(*self.tabla.get_children())
        self._items_bloqueados_operario = set()
        self.orden_devuelta_id_activa = None
        self.orden_devuelta_data = None
        total_calc = 0.0

        for d in orden.get('detalles', []):
            nombre = d.get('item_nombre', '')
            cod = d.get('item_codigo', '')
            p_unit = float(d.get('precio_vendido', 0.0))
            c_raw = float(d.get('cantidad', 1))
            cant = int(c_raw) if c_raw.is_integer() else round(c_raw, 3)
            sub = float(d.get('subtotal', p_unit * cant))
            total_calc += sub
            iid_row = self.tabla.insert("", tk.END, text=str(cod), values=(
                nombre,
                self.formato_peso(p_unit),
                cant,
                self.formato_peso(sub)
            ), tags=("linea_operario",))
            self._items_bloqueados_operario.add(iid_row)

        self._orden_activa_data = dict(orden)
        self._orden_detalles_originales = [dict(d) for d in orden.get('detalles', [])]
        self.orden_id_activa = orden['id']
        self.orden_numero_activa = orden.get('numero', '')
        self.total_general.set(orden.get('total', total_calc))
        self.actualizar_total()

        self.factura_num = self.orden_numero_activa
        self.lbl_factura.config(text=f"🧾 Factura (Operario): {self.factura_num}")
        self.cliente_id_seleccionado = orden.get('cliente_id')
        doc_mostrar = orden.get('cliente_documento') or ""
        self.documento.set(doc_mostrar)

        # Mostrar banner
        op_nombre = orden.get('operario_nombre', 'Operario')
        self.lbl_banner_orden.config(text=f"👤 ATENDIENDO ORDEN DE: {op_nombre}  |  🧾 {self.orden_numero_activa}  |  💸 {self.formato_peso(self.total_general.get())}")
        try:
            if self.puede_procesar_venta and hasattr(self, "btn_devolver_banner") and self.btn_devolver_banner:
                self.btn_devolver_banner.pack(side="right", padx=4, pady=2)
        except Exception:
            pass
        self.banner_frame.pack(side="top", fill="x", pady=(0, 4), before=self.split_frame)

    def cancelar_orden_activa(self):
        """Cancela la selección de la orden de operario y vuelve a una venta nueva"""
        self.orden_id_activa = None
        self.orden_numero_activa = None
        self._orden_activa_data = None
        self._orden_detalles_originales = []
        self._items_bloqueados_operario = set()
        self.orden_devuelta_id_activa = None
        self.orden_devuelta_data = None
        if hasattr(self, 'banner_frame'):
            self.banner_frame.pack_forget()
        self.limpiar_formulario()

    def descartar_orden_operario(self):
        """Anula/descarta una orden pendiente enviada por operario si el cliente desistió"""
        sel = self.tabla_operarios.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Seleccione una orden de la lista de operarios para descartar.", parent=self.ventana)
            return
        v_id_str = self.tabla_operarios.item(sel[0], "text")
        try:
            v_id = int(v_id_str)
        except:
            return
        orden = self.ventas_pendientes_cache.get(v_id)
        op_nom = orden.get('operario_nombre', 'Operario') if orden else 'Operario'
        num = orden.get('numero', '') if orden else f"ID {v_id}"

        confirma = messagebox.askyesno("Descartar Orden", 
                                      f"¿Desea rechazar/anular la orden {num} enviada por {op_nom}?\n\nLos productos reservados se devolverán al inventario.",
                                      parent=self.ventana)
        if not confirma:
            return

        try:
            resp = api.post(f"/ventas/{v_id}/anular")
            if resp.status_code in (200, 204):
                messagebox.showinfo("Orden Descartada", f"La orden {num} fue anulada y el stock fue liberado.", parent=self.ventana)
                if getattr(self, 'orden_id_activa', None) == v_id:
                    self.cancelar_orden_activa()
                self.actualizar_ventas_operarios()
                self.productos_inventario = self.obtener_productos()
                self.actualizar_catalogo_live()
            else:
                messagebox.showerror("Error", f"No se pudo anular la orden: {resp.text}", parent=self.ventana)
        except Exception as e:
            messagebox.showerror("Error", f"Error al anular orden: {e}", parent=self.ventana)

    # ====================================================================================
    #   CONTROL DE CAJA Y ARQUEO EN POS (VENDEDORES Y ADMINISTRADORES)
    # ====================================================================================

    def actualizar_estado_caja(self):
        """Actualiza el indicador y banner de estado de la caja."""
        try:
            activa = obtener_sesion_activa()
            if activa and activa.get("id"):
                if hasattr(self, 'btn_estado_caja') and self.btn_estado_caja:
                    self.btn_estado_caja.config(
                        text=f"🟢 Turno #{activa['id']} Abierto",
                        bg="#059669",
                        fg="white"
                    )
                if hasattr(self, 'banner_caja_cerrada') and self.banner_caja_cerrada:
                    self.banner_caja_cerrada.pack_forget()
                return True
            else:
                if hasattr(self, 'btn_estado_caja') and self.btn_estado_caja:
                    self.btn_estado_caja.config(
                        text="🔴 Caja Cerrada [Abrir]",
                        bg="#DC2626",
                        fg="white"
                    )
                if hasattr(self, 'banner_caja_cerrada') and self.banner_caja_cerrada and hasattr(self, 'split_frame'):
                    self.banner_caja_cerrada.pack(side="top", fill="x", pady=(0, 4), before=self.split_frame)
                return False
        except Exception as e:
            print("DEBUG: Error al actualizar estado de caja:", e)
            return False

    def modal_abrir_caja(self):
        """
        Abre el modal de apertura de turno de caja para vendedor o administrador.
        Permite fijar la base inicial en efectivo y activa la sesión en el libro mayor.
        Retorna True si la caja quedó abierta exitosamente, False si fue cancelado.
        """
        activa = obtener_sesion_activa()
        if activa:
            self.actualizar_estado_caja()
            return True

        dlg = tk.Toplevel(self.ventana)
        dlg.title("🟢 Apertura de Turno de Caja - POS")
        t_dlg = aplicar_tema(dlg)
        calcular_geometria_segura(dlg, 440, 310, 380, 260)
        dlg.configure(bg=t_dlg["bg_surface"])
        dlg.transient(self.ventana)
        dlg.grab_set()

        # Header
        h_frame = tk.Frame(dlg, bg="#059669", height=45)
        h_frame.pack(fill="x")
        h_frame.pack_propagate(False)
        tk.Label(
            h_frame, text="🟢 APERTURA DE TURNO DE CAJA",
            font=("Segoe UI", 12, "bold"), bg="#059669", fg="white"
        ).pack(pady=10)

        # Body
        b_frame = tk.Frame(dlg, bg=t_dlg["bg_surface"])
        b_frame.pack(fill="both", expand=True, padx=20, pady=12)

        usuario_actual = self.user_nombre or self.rol or "Vendedor"
        rol_display = "Vendedor" if self.es_vendedor else ("Administrador" if self.es_admin else str(self.rol or "Cajero"))

        tk.Label(
            b_frame, text=f"👤 Responsable: {usuario_actual} ({rol_display})",
            font=("Segoe UI", 10, "bold"), bg=t_dlg["bg_surface"], fg=t_dlg["text_main"]
        ).pack(anchor="w", pady=(0, 6))

        tk.Label(
            b_frame, text="Ingrese el monto base inicial en efectivo para la gaveta:",
            font=("Segoe UI", 9), bg=t_dlg["bg_surface"], fg=t_dlg["text_muted"]
        ).pack(anchor="w", pady=(0, 4))

        entry_base = CurrencyEntry(
            b_frame, initial_value=0, show_symbol=True,
            font=("Segoe UI", 13, "bold"), width=18,
            bg=t_dlg["input_bg"], fg=t_dlg["input_fg"],
            insertbackground=t_dlg["input_insert"], relief="solid", bd=1
        )
        entry_base.pack(pady=10)
        entry_base.focus()

        resultado = {"exito": False}

        def confirmar():
            base_val = entry_base.get_value()
            try:
                sesion_id = abrir_sesion_caja(usuario=usuario_actual, monto_inicial=base_val)
                resultado["exito"] = True
                dlg.destroy()
                self.actualizar_estado_caja()
                messagebox.showinfo(
                    "✅ Caja Abierta",
                    f"Turno de caja #{sesion_id} abierto exitosamente.\n\n"
                    f"Base inicial: ${base_val:,.0f} COP\n"
                    f"Responsable: {usuario_actual}\n\n"
                    f"Ya puede registrar y procesar ventas.",
                    parent=self.ventana
                )
            except Exception as e:
                messagebox.showerror("Error", f"No se pudo abrir la caja: {e}", parent=dlg)

        def abrir_modulo_completo():
            dlg.destroy()
            self._abrir_caja_menu_completo()

        btn_f = tk.Frame(dlg, bg=t_dlg["bg_surface"])
        btn_f.pack(side="bottom", fill="x", padx=15, pady=12)

        crear_boton(btn_f, "Cancelar", dlg.destroy, tipo="secondary", tam_fuente=9).pack(side="left", padx=3)
        crear_boton(btn_f, "🖥️ Módulo Completo", abrir_modulo_completo, tipo="info", tam_fuente=9).pack(side="left", padx=3)
        crear_boton(btn_f, "🟢 Confirmar Apertura", confirmar, tipo="success", tam_fuente=9).pack(side="right", padx=3)

        dlg.bind("<Return>", lambda e: confirmar())
        dlg.bind("<Escape>", lambda e: dlg.destroy())

        self.ventana.wait_window(dlg)
        return resultado["exito"]

    def verificar_caja_abierta(self, accion="realizar ventas") -> bool:
        """
        Verifica si la caja está abierta.
        Si está cerrada:
        1. Muestra un mensaje de error explícito.
        2. Abre inmediatamente el diálogo de apertura de turno de caja.
        Retorna True si la caja quedó abierta, False si continúa cerrada.
        """
        activa = obtener_sesion_activa()
        if activa and activa.get("id"):
            self.actualizar_estado_caja()
            return True

        self.actualizar_estado_caja()

        # Si es un operario, no puede abrir caja física directamente
        if self.es_operario:
            messagebox.showerror(
                "⚠️ Caja Cerrada",
                f"No se puede {accion} porque la caja se encuentra CERRADA.\n\n"
                f"El Administrador o Vendedor debe abrir el turno de caja antes de recibir pedidos.",
                parent=self.ventana
            )
            return False

        # 1. Alerta de error obligatoria para Vendedor o Administrador
        messagebox.showerror(
            "⚠️ Caja Cerrada",
            f"No se puede {accion} porque la caja se encuentra CERRADA.\n\n"
            f"Debe abrir el turno de caja antes de registrar o procesar ventas.\n\n"
            f"Presione ACEPTAR para realizar la apertura de caja ahora mismo.",
            parent=self.ventana
        )

        # 2. Redireccionar de inmediato a la apertura de caja
        return self.modal_abrir_caja()

    def gestionar_caja_pos(self):
        """Gestiona la caja desde el POS (apertura de turno, menú de opciones o gaveta física)."""
        activa = obtener_sesion_activa()
        if not activa:
            self.modal_abrir_caja()
            return

        menu = tk.Menu(self.ventana, tearoff=0)
        menu.add_command(
            label=f"🟢 Turno #{activa['id']} Activo ({activa.get('usuario_apertura', 'Cajero')})",
            state="disabled"
        )
        menu.add_separator()
        menu.add_command(
            label="💵 Abrir Control de Caja Completo (Arqueo / Movimientos)",
            command=self._abrir_caja_menu_completo
        )
        menu.add_command(
            label="⚡ Abrir Gaveta Física (Impresora RJ11)",
            command=self.emergencia_abrir_caja
        )
        try:
            menu.tk_popup(self.ventana.winfo_pointerx(), self.ventana.winfo_pointery())
        except Exception:
            self._abrir_caja_menu_completo()

    def _abrir_caja_menu_completo(self):
        """Abre el módulo caja_menu in-process pasando usuario y rol."""
        try:
            try:
                from interface.caja_menu import iniciar_control_caja
            except ImportError:
                from caja_menu import iniciar_control_caja
            w = iniciar_control_caja(usuario_actual=self.user_nombre or "Vendedor", rol_actual=self.rol or "Vendedor", parent=self.ventana)
            if w:
                try:
                    from interface.session_manager import session_mgr
                except ImportError:
                    from session_manager import session_mgr
                session_mgr.registrar_ventana(w)
                return
        except Exception as e_inp:
            print("Aviso abriendo caja in-process desde ventas:", e_inp)
            if not getattr(sys, 'frozen', False):
                try:
                    caja_path = os.path.join(os.path.dirname(__file__), "caja_menu.py")
                    if os.path.exists(caja_path):
                        args = [sys.executable, caja_path]
                        if self.user_nombre: args.extend(["--usuario", str(self.user_nombre)])
                        if self.rol: args.extend(["--rol", str(self.rol)])
                        if self.user_id: args.extend(["--user_id", str(self.user_id)])
                        subprocess.Popen(args)
                        return
                except Exception as e_sub:
                    print("Error abriendo subproceso caja:", e_sub)
            messagebox.showerror("Error", f"No se pudo abrir el módulo de Control de Caja:\n{e_inp}", parent=self.ventana)

    # ====================================================================================
    #   FUNCIONES DE EMERGENCIA - NUEVAS
    # ====================================================================================
    
    def emergencia_abrir_caja(self):
        """Abre la gaveta física conectada al puerto RJ11 de la impresora térmica."""
        self.abrir_cajon_manual()
    
    def emergencia_reimprimir(self):
        """Función de emergencia para reimprimir última factura"""
        try:
            if not self.printer_manager:
                messagebox.showerror("Error", "Sistema de impresión no disponible")
                return
            
            if not self.printer_manager.ultima_factura:
                messagebox.showwarning("Sin factura", "No hay factura previa para reimprimir")
                return
            
            if not self.impresora_conectada:
                messagebox.showwarning("Impresora", "Intentando conectar impresora...")
                if not self.printer_manager.conectar_impresora():
                    messagebox.showerror("Error", "No se pudo conectar con la impresora")
                    return
                self.impresora_conectada = True
            
            # Mostrar confirmación con datos de la factura
            factura = self.printer_manager.ultima_factura
            confirmacion = f"""¿Reimprimir esta factura?

🧾 Factura: {factura['factura']}
📅 Fecha: {factura['fecha']} {factura['hora']}
👤 Cliente: {factura['cliente']}
💸 Total: ${factura['total']:,.0f}"""
            
            if messagebox.askyesno("Confirmar Reimpresión", confirmacion):
                def callback_reimprimir(exito, mensaje):
                    if exito:
                        self.ventana.after(0, lambda: messagebox.showinfo("✅ Reimpresión", "Factura reimpresa correctamente 🖨️"))
                    else:
                        self.ventana.after(0, lambda: messagebox.showerror("Error Reimpresión", f"Error: {mensaje}"))
                
                self.printer_manager.imprimir_factura(factura, callback_reimprimir)
            
        except Exception as e:
            messagebox.showerror("Error", f"No se pudo reimprimir:\n{str(e)}")

    # ====================================================================================
    #   FUNCIONES DE DATOS Y UTILIDADES
    # ====================================================================================

    @staticmethod
    def _es_servicio_privado_operario(p) -> bool:
        """Indica si una tupla de catálogo corresponde a un servicio privado de un operario."""
        if not p:
            return False
        if isinstance(p, dict):
            return bool(
                p.get("solo_operarios")
                or p.get("es_servicio_operario")
                or p.get("creado_por_operario_id") is not None
                or str(p.get("operario_nombre") or "").strip()
            )
        es_priv = bool(p[17]) if len(p) > 17 else False
        op_id = p[15] if len(p) > 15 else None
        op_nom = str(p[16] or "").strip() if len(p) > 16 else ""
        return bool(es_priv or (op_id is not None) or op_nom)

    def obtener_productos(self, incluir_servicios_operarios: bool = False):
        """
        Obtiene el catálogo activo directamente desde el Servidor Central (`/inventario/catalogo`).
        Para productos físicos, el stock disponible para venta en mostrador es `stock_vitrina`.
        Los servicios privados de otros operarios quedan ocultos por defecto (`incluir_servicios_operarios=False`).
        """
        todos_los_productos = []
        es_op_rol = str(getattr(self, "rol", "") or "").strip().lower() in ("operario", "operador")
        try:
            try:
                from interface.inventario_manager import obtener_catalogo
            except ImportError:
                from inventario_manager import obtener_catalogo
            items = obtener_catalogo(
                solo_activos=True,
                incluir_servicios_operarios=bool(incluir_servicios_operarios) and (not es_op_rol),
                excluir_privados_operarios=(not es_op_rol) and (not incluir_servicios_operarios),
            )
            if items is not None:
                for it in items:
                    cod = str(it.get("codigo", "")).strip()
                    nom = str(it.get("nombre", "")).strip()
                    tipo_p = str(it.get("tipo_producto", "Fisico")).strip()
                    precio_v = float(it.get("precio", 0.0))
                    costo_u = float(it.get("costo", 0.0))
                    prov_id = it.get("proveedor_id")
                    p_id = it.get("id")
                    cod_barras = str(it.get("codigo_barras") or "").strip()

                    cat = str(it.get("categoria") or "").strip()
                    prov_nom = str(it.get("proveedor_nombre") or it.get("proveedor") or "").strip()
                    marca = str(it.get("marca") or "").strip()
                    desc = str(it.get("descripcion") or "").strip()
                    op_id_srv = it.get("creado_por_operario_id")
                    op_nom_srv = str(it.get("operario_nombre") or "").strip()
                    es_priv_srv = bool(it.get("solo_operarios") or it.get("es_servicio_operario") or (op_id_srv is not None) or op_nom_srv)

                    if tipo_p == "Servicio":
                        if (not es_op_rol) and (not incluir_servicios_operarios) and es_priv_srv:
                            continue
                        es_var = bool(it.get("precio_variable", 0))
                        todos_los_productos.append(
                            (cod, nom, 9999, precio_v, "Servicio", prov_id, p_id, costo_u, es_var, 0.0, cod_barras, cat, prov_nom, marca, desc, op_id_srv, op_nom_srv, es_priv_srv)
                        )
                    else:
                        sv = float(it.get("stock_vitrina", 0.0))
                        sb = float(it.get("stock_bodega", 0.0))
                        try:
                            sv_fmt = int(sv) if sv.is_integer() else sv
                        except Exception:
                            sv_fmt = sv
                        es_var_prod = bool(it.get("precio_variable", 0))
                        todos_los_productos.append(
                            (cod, nom, sv_fmt, precio_v, "Fisico", prov_id, p_id, costo_u, es_var_prod, sb, cod_barras, cat, prov_nom, marca, desc, None, "", False)
                        )

                if todos_los_productos or items == []:
                    if es_op_rol:
                        return [item for item in todos_los_productos if item[4] == "Servicio"]
                    return todos_los_productos
        except Exception as e:
            print(f"Aviso consultando catálogo central `/inventario/catalogo`: {e}")

        # Respaldo directo contra `/productos` y `/servicios` centrales
        try:
            resp_prod = None if es_op_rol else api.get("/productos?size=1000")
            resp_serv = api.get(
                "/servicios?size=1000",
                params={"incluir_servicios_operarios": bool(incluir_servicios_operarios)} if not es_op_rol else {},
            )

            if resp_prod is not None and resp_prod.status_code == 200:
                prod_data = resp_prod.json()
                productos = (
                    prod_data.get("items", [])
                    if isinstance(prod_data, dict)
                    else (prod_data if isinstance(prod_data, list) else [])
                )
                for p in productos:
                    if str(p.get("estado") or "Activo").strip().lower() in ("inactivo", "eliminado"):
                        continue
                    stock_val = p.get("stock_vitrina", p.get("stock", 0))
                    sb_val = float(p.get("stock_bodega", 0.0) or 0.0)
                    try:
                        stock_fmt = int(stock_val) if float(stock_val).is_integer() else stock_val
                    except Exception:
                        stock_fmt = stock_val
                    precio_v = p.get("precio_venta", p.get("precio", 0.0))
                    costo_u = p.get("precio_costo", p.get("costo", 0.0))
                    cod_barras = str(p.get("codigo_barras") or "").strip()
                    todos_los_productos.append(
                        (
                            p.get("codigo", ""),
                            p.get("nombre", ""),
                            stock_fmt,
                            precio_v,
                            "Fisico",
                            p.get("proveedor_id"),
                            p.get("id"),
                            costo_u,
                            bool(p.get("precio_variable", False)),
                            sb_val,
                            cod_barras,
                            str(p.get("categoria") or "").strip(),
                            "",
                            str(p.get("marca") or "").strip(),
                            str(p.get("descripcion") or "").strip(),
                            None,
                            "",
                            False,
                        )
                    )

            if resp_serv.status_code == 200:
                serv_data = resp_serv.json()
                servicios = (
                    serv_data.get("items", [])
                    if isinstance(serv_data, dict)
                    else (serv_data if isinstance(serv_data, list) else [])
                )
                for s in servicios:
                    if str(s.get("estado") or "Activo").strip().lower() in ("inactivo", "eliminado"):
                        continue
                    op_id_fb = s.get("creado_por_operario_id")
                    op_nom_fb = str(s.get("operario_nombre") or "").strip()
                    es_priv_fb = bool(s.get("solo_operarios") or (op_id_fb is not None) or op_nom_fb)
                    if (not es_op_rol) and (not incluir_servicios_operarios) and es_priv_fb:
                        continue
                    precio_s = s.get("precio_venta", s.get("precio", 0.0))
                    costo_s = s.get("costo_proveedor", s.get("costo", 0.0))
                    precio_var = bool(s.get("precio_variable", False))
                    todos_los_productos.append(
                        (
                            s.get("codigo", ""),
                            s.get("nombre", ""),
                            9999,
                            precio_s,
                            "Servicio",
                            s.get("proveedor_id"),
                            s.get("id"),
                            costo_s,
                            precio_var,
                            0.0,
                            str(s.get("codigo_barras") or "").strip(),
                            str(s.get("categoria") or "").strip(),
                            "",
                            str(s.get("marca") or "").strip(),
                            str(s.get("descripcion") or "").strip(),
                            op_id_fb,
                            op_nom_fb,
                            es_priv_fb,
                        )
                    )

            if not todos_los_productos and getattr(self, "productos_inventario", None):
                print("Aviso: Catálogo temporalmente inaccesible. Preservando productos en memoria.")
                res_mem = list(self.productos_inventario)
                if (not es_op_rol) and (not incluir_servicios_operarios):
                    res_mem = [x for x in res_mem if not self._es_servicio_privado_operario(x)]
                return res_mem

            if es_op_rol:
                return [item for item in todos_los_productos if item[4] == "Servicio"]
            if not incluir_servicios_operarios:
                return [item for item in todos_los_productos if not self._es_servicio_privado_operario(item)]
            return todos_los_productos
        except Exception as e:
            print(f"Aviso respaldo API productos/servicios: {e}")
            if getattr(self, "productos_inventario", None):
                res_mem = list(self.productos_inventario)
                if (not es_op_rol) and (not incluir_servicios_operarios):
                    res_mem = [x for x in res_mem if not self._es_servicio_privado_operario(x)]
                return res_mem
            return todos_los_productos

    def formato_peso(self, valor):
        """Formato de pesos colombianos"""
        return f"${int(valor):,.0f} COP"

    def limpiar_precio(self, texto):
        """Convertir texto de precio a número, soportando separadores de miles con coma o punto"""
        if isinstance(texto, (int, float)):
            return float(texto)
        s = str(texto or "").replace("$", "").replace("COP", "").strip()
        if "." in s and "," not in s:
            partes = s.split(".")
            if len(partes) > 1 and all(len(p) == 3 for p in partes[1:]):
                s = "".join(partes)
        s = s.replace(",", "").strip()
        try:
            return float(s or 0.0)
        except Exception:
            return 0.0

    def actualizar_total(self):
        """Actualizar el total general y su etiqueta en pantalla sumando las filas del carrito."""
        total_calculado = 0.0
        for item_id in self.tabla.get_children():
            valores = self.tabla.item(item_id, "values")
            if valores and len(valores) >= 4:
                total_calculado += self.limpiar_precio(valores[3])
        total_redondeado = round(total_calculado, 2)
        self.total_general.set(total_redondeado)
        if hasattr(self, "total_label") and self.total_label:
            self.total_label.config(text=self.formato_peso(total_redondeado))
        if getattr(self, "orden_id_activa", None) and hasattr(self, "lbl_banner_orden") and self.lbl_banner_orden:
            op_nom = (getattr(self, "_orden_activa_data", None) or {}).get("operario_nombre", "Operario")
            num_ord = getattr(self, "orden_numero_activa", "") or f"#{self.orden_id_activa}"
            self.lbl_banner_orden.config(
                text=f"👤 ATENDIENDO ORDEN DE: {op_nom}  |  🧾 {num_ord}  |  💸 Total Actualizado: {self.formato_peso(total_redondeado)}"
            )

    def actualizar_hora(self):
        """Actualizar hora cada segundo de forma segura para múltiples ventanas"""
        try:
            if not self.ventana or not self.ventana.winfo_exists():
                return
            ahora = datetime.now()
            self.lbl_fecha.config(text=f"📅 {ahora.strftime('%d-%m-%Y')}")
            self.lbl_hora.config(text=f"🕒 {ahora.strftime('%H:%M:%S')}")
            self._timer_hora_id = self.ventana.after(1000, self.actualizar_hora)
        except Exception:
            pass

    # ====================================================================================
    #   FUNCIONES DE INTERFAZ - MEJORADAS
    # ====================================================================================

    def solicitar_precio_variable(self, nombre, precio_sugerido=0.0, parent=None):
        """Muestra un modal estilizado para ingresar el precio acordado de un producto o servicio con precio variable"""
        parent_win = parent or self.ventana
        dialog = tk.Toplevel(parent_win)
        dialog.title("💰 Definir Precio de Venta")
        t_d = aplicar_tema(dialog)
        dialog.configure(bg=t_d["bg_surface"])
        dialog.transient(parent_win)
        dialog.grab_set()

        calcular_geometria_segura(dialog, 460, 260, 400, 220)
        dialog.resizable(False, False)

        tk.Label(dialog, text="⚙️ ARTÍCULO CON PRECIO VARIABLE", font=("Segoe UI", 11, "bold"), 
                 bg=t_d["bg_surface"], fg=t_d["bg_header"]).pack(pady=(16, 5))
        tk.Label(dialog, text=f"Ingrese el precio acordado para la venta:\n'{nombre}'", font=("Segoe UI", 10), 
                 bg=t_d["bg_surface"], fg=t_d["text_secondary"], justify="center").pack(pady=(0, 10))

        entry_frame = tk.Frame(dialog, bg=t_d["bg_surface"])
        entry_frame.pack(pady=5)
        tk.Label(entry_frame, text="$", font=("Segoe UI", 14, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(side="left", padx=(0, 5))
        
        entry_monto = CurrencyEntry(
            entry_frame,
            initial_value=precio_sugerido,
            show_symbol=False,
            font=("Segoe UI", 14, "bold"),
            width=15,
            justify="center",
            bd=1,
            relief="solid",
            bg=t_d["input_bg"],
            fg=t_d["input_fg"],
            insertbackground=t_d["input_insert"]
        )
        entry_monto.pack(side="left")
        entry_monto.focus()

        resultado = [None]

        def confirmar(event=None):
            monto = entry_monto.get_value()
            if monto <= 0:
                messagebox.showwarning("Atención", "El precio de venta debe ser mayor a 0", parent=dialog)
                return
            resultado[0] = float(monto)
            dialog.destroy()

        btn_frame = tk.Frame(dialog, bg=t_d["bg_surface"])
        btn_frame.pack(side="bottom", fill="x", padx=15, pady=15)

        btn_canc = crear_boton(btn_frame, "Cancelar", command=dialog.destroy, tipo="secondary", icono="❌", tam_fuente=9)
        btn_canc.pack(side="right", padx=5)

        btn_ok = crear_boton(btn_frame, "Cargar al Carrito", command=confirmar, tipo="success", icono="✅", tam_fuente=9)
        btn_ok.pack(side="right", padx=5)

        dialog.bind("<Return>", confirmar)
        dialog.bind("<Escape>", lambda e: dialog.destroy())
        parent_win.wait_window(dialog)
        try:
            self.entry_codigo.focus_set()
        except Exception:
            pass
        return resultado[0]

    def buscar_producto(self):
        """Ventana de búsqueda de productos con layout responsive y scrollbar"""
        if not self.verificar_caja_abierta("buscar o agregar productos"):
            return
        ventana = tk.Toplevel(self.ventana)
        ventana.title("🔎 Buscar Producto en Catálogo")
        t_b = aplicar_tema(ventana)
        calcular_geometria_segura(ventana, 780, 520, 550, 380)
        ventana.configure(bg=t_b["bg_app"])
        self._dialogo_pago_activo = True
        ventana.grab_set()

        # 1. Header de búsqueda
        top_frame = tk.Frame(ventana, bg=t_b["bg_app"])
        top_frame.pack(side="top", fill="x", padx=15, pady=(10, 4))

        tipo_busq = tk.StringVar(value="Todos")
        var_op_busq = tk.BooleanVar(value=False)
        items_busq_holder = [list(self.productos_inventario)]
        f_tipo_m = tk.Frame(top_frame, bg=t_b["bg_app"])
        f_tipo_m.pack(fill="x", pady=(0, 5))
        tk.Label(f_tipo_m, text="🏷️ Tipo:", bg=t_b["bg_app"], fg=t_b["text_main"], font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 5))
        for val, txt in [("Todos", "📑 Todos"), ("Fisico", "📦 Físicos"), ("Servicio", "🛎️ Servicios")]:
            tk.Radiobutton(f_tipo_m, text=txt, variable=tipo_busq, value=val, bg=t_b["bg_app"], activebackground=t_b["bg_app"],
                           font=("Segoe UI", 9, "bold"), fg=t_b["text_main"], selectcolor=t_b["bg_surface_alt"],
                           command=lambda: actualizar_lista()).pack(side="left", padx=3)

        def _toggle_op_busq():
            if var_op_busq.get() and not getattr(self, "es_operario", False):
                items_busq_holder[0] = self.obtener_productos(incluir_servicios_operarios=True)
            else:
                self.productos_inventario = self.obtener_productos(incluir_servicios_operarios=False)
                items_busq_holder[0] = list(self.productos_inventario)
            actualizar_lista()

        if not getattr(self, "es_operario", False):
            tk.Checkbutton(
                f_tipo_m,
                text="Servicios de operarios",
                variable=var_op_busq,
                bg=t_b["bg_app"],
                activebackground=t_b["bg_app"],
                font=("Segoe UI", 9, "bold"),
                fg=t_b["text_main"],
                selectcolor=t_b["bg_surface_alt"],
                cursor="hand2",
                command=_toggle_op_busq,
            ).pack(side="left", padx=(10, 4))

        f_entry_m = tk.Frame(top_frame, bg=t_b["bg_app"])
        f_entry_m.pack(fill="x", pady=(0, 2))
        tk.Label(f_entry_m, text="🔍 Buscar Producto:", bg=t_b["bg_app"], fg=t_b["text_main"], 
                font=("Segoe UI", 11, "bold")).pack(side="left", padx=(0, 10))
        
        filtro = tk.StringVar()
        entry = tk.Entry(f_entry_m, textvariable=filtro, font=("Segoe UI", 10), bd=1, relief="solid", 
                         bg=t_b["input_bg"], fg=t_b["input_fg"], insertbackground=t_b["input_insert"])
        entry.pack(side="left", fill="x", expand=True)
        entry.focus()

        # 2. Footer de acciones (Sticky abajo)
        footer_b = tk.Frame(ventana, bg=t_b["bg_app"])
        footer_b.pack(side="bottom", fill="x", padx=15, pady=10)

        btn_sel = crear_boton(footer_b, "Seleccionar Producto (Enter)", command=lambda: seleccionar(), tipo="success", icono="✨", tam_fuente=10)
        btn_sel.pack(side="right", padx=5)

        btn_cerrar = crear_boton(footer_b, "Cancelar", command=ventana.destroy, tipo="secondary", icono="❌", tam_fuente=10)
        btn_cerrar.pack(side="right", padx=5)

        # 3. Lista de productos con scrollbars (Expandible)
        list_container = tk.Frame(ventana, bg=t_b["bg_surface"], bd=1, relief="solid")
        list_container.pack(side="top", fill="both", expand=True, padx=15, pady=(4, 6))

        cols = ("Código", "Nombre", "Stock", "Precio")
        lista = ttk.Treeview(list_container, columns=cols, show="headings")
        anchos_busq = {"Código": 110, "Nombre": 340, "Stock": 90, "Precio": 130}
        for col in cols:
            lista.heading(col, text=col)
            lista.column(col, width=anchos_busq.get(col, 120), anchor="center")

        scroll_y = ttk.Scrollbar(list_container, orient="vertical", command=lista.yview)
        scroll_x = ttk.Scrollbar(list_container, orient="horizontal", command=lista.xview)
        lista.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)

        lista.grid(row=0, column=0, sticky="nsew")
        scroll_y.grid(row=0, column=1, sticky="ns")
        scroll_x.grid(row=1, column=0, sticky="ew")
        list_container.grid_rowconfigure(0, weight=1)
        list_container.grid_columnconfigure(0, weight=1)

        def actualizar_lista():
            lista.delete(*lista.get_children())
            filtro_texto = filtro.get().lower().strip()
            t_sel = tipo_busq.get().strip()
            incluir_op_b = bool(var_op_busq.get()) and (not getattr(self, "es_operario", False))
            fuente_b = items_busq_holder[0] if incluir_op_b else self.productos_inventario

            for p in fuente_b:
                if (not getattr(self, "es_operario", False)) and (not incluir_op_b) and self._es_servicio_privado_operario(p):
                    continue
                if t_sel != "Todos" and p[4] != t_sel:
                    continue
                op_nom_b = str(p[16] or "").strip() if len(p) > 16 else ""
                nom_b = f"{p[1]} [Op: {op_nom_b}]" if op_nom_b and (not getattr(self, "es_operario", False)) else p[1]
                if not filtro_texto or filtro_texto in f"{p[0]} {p[1]} {op_nom_b}".lower():
                    es_var = p[8] if len(p) > 8 else False
                    precio_str = "Variable" if es_var else self.formato_peso(p[3])
                    stock_str = "—" if p[4] == "Servicio" else str(p[2])
                    lista.insert("", tk.END, text=str(p[0]), values=(p[0], nom_b, stock_str, precio_str))

        def seleccionar():
            item = lista.focus()
            if not item:
                sel = lista.selection()
                if sel:
                    item = sel[0]
            if item:
                valores = lista.item(item)["values"]
                codigo = lista.item(item, "text") or valores[0]
                nombre = valores[1]

                prod_encontrado = None
                for p in items_busq_holder[0] + self.productos_inventario:
                    if str(p[0]) == str(codigo) or str(p[0]).zfill(5) == str(codigo).zfill(5):
                        prod_encontrado = p
                        break

                if prod_encontrado and len(prod_encontrado) > 16 and prod_encontrado[16]:
                    if not hasattr(self, "_servicios_operarios_extra_cache"):
                        self._servicios_operarios_extra_cache = {}
                    self._servicios_operarios_extra_cache[str(prod_encontrado[0]).strip().upper()] = prod_encontrado
                    nombre = prod_encontrado[1]

                tipo_prod = prod_encontrado[4] if prod_encontrado else "Fisico"
                es_var = prod_encontrado[8] if (prod_encontrado and len(prod_encontrado) > 8) else False
                precio_base = prod_encontrado[3] if prod_encontrado else self.limpiar_precio(valores[3])
                stock = float(prod_encontrado[2]) if prod_encontrado else (0.0 if valores[2] == "—" else float(valores[2]))
                
                if stock > 0 or tipo_prod == "Servicio":
                    if es_var:
                        precio_ingresado = self.solicitar_precio_variable(nombre, precio_base, parent=ventana)
                        if precio_ingresado is None:
                            return
                        precio = precio_ingresado
                    else:
                        precio = precio_base

                    self.agregar_producto(codigo, nombre, precio)
                    ventana.destroy()
                else:
                    messagebox.showwarning("Sin stock", "Producto sin stock disponible", parent=ventana)
            else:
                messagebox.showinfo("Aviso", "Seleccione un producto de la tabla.", parent=ventana)

        actualizar_lista()
        filtro.trace_add("write", lambda *args: actualizar_lista())
        
        lista.bind('<Double-1>', lambda e: seleccionar())
        ventana.bind('<Return>', lambda e: seleccionar())
        ventana.bind('<Escape>', lambda e: ventana.destroy())

    def agregar_producto(self, codigo, nombre, precio):
        """Agregar producto al carrito - Suma cantidades si ya existe, valida stock y mantiene foco en entry_codigo"""
        if not self.verificar_caja_abierta("agregar productos al carrito"):
            return
        # Verificar stock disponible - buscar por código exacto o con formato
        stock_disponible = 0
        stock_bodega = 0
        tipo_prod = "Fisico"
        for p in self.productos_inventario:
            if str(p[0]) == str(codigo) or str(p[0]).zfill(5) == str(codigo).zfill(5):
                stock_disponible = p[2]
                tipo_prod = p[4]
                if len(p) > 9:
                    stock_bodega = p[9]
                break
        
        print(f"DEBUG: Código {codigo}, Stock vitrina: {stock_disponible}, Stock bodega: {stock_bodega}, Tipo: {tipo_prod}")
        
        # BUSCAR SI YA EXISTE EN EL CARRITO CON EL MISMO PRECIO (respetando filas bloqueadas del operario)
        cantidad_actual = 0
        item_existente = None
        
        for item in self.tabla.get_children():
            if self.es_linea_operario_bloqueada(item):
                continue
            valores = self.tabla.item(item)["values"]
            item_cod = str(self.tabla.item(item, "text") or "").strip()
            if len(valores) >= 4:
                p_unit = self.limpiar_precio(valores[1])
                cod_str = str(codigo).strip()
                coincide_cod = (item_cod and cod_str and (item_cod.lower() == cod_str.lower() or item_cod.zfill(5) == cod_str.zfill(5)))
                coincide_nom = (str(valores[0]).strip().lower() == str(nombre).strip().lower())
                if (coincide_cod or coincide_nom) and abs(p_unit - precio) < 0.01:
                    cantidad_actual = int(float(valores[2]))
                    item_existente = item
                    print(f"DEBUG: Producto encontrado en carrito - Cantidad actual: {cantidad_actual}")
                    break

        # Verificar si se puede agregar una unidad más (solo si NO es servicio)
        if tipo_prod != "Servicio" and (cantidad_actual + 1 > stock_disponible):
            if stock_bodega > 0:
                messagebox.showwarning(
                    "Stock insuficiente en Vitrina", 
                    f"Artículo: {nombre}\n\n"
                    f"Disponible en Vitrina (mostrador): {stock_disponible}\n"
                    f"Disponible en Bodega: {stock_bodega}\n"
                    f"Ya tienes {cantidad_actual} en el carrito.\n\n"
                    f"💡 No hay suficiente mercancía en vitrina para esta venta.\n"
                    f"Por favor realice un traslado de Bodega a Vitrina desde el módulo de Inventario.",
                    parent=self.ventana
                )
            else:
                messagebox.showwarning(
                    "Stock insuficiente", 
                    f"Artículo: {nombre}\n\n"
                    f"Disponible en Vitrina: {stock_disponible}\n"
                    f"Disponible en Bodega: 0\n"
                    f"Ya tienes {cantidad_actual} en el carrito.\n\n"
                    f"El producto está completamente agotado.",
                    parent=self.ventana
                )
            self.codigo_entrada.set("")
            try:
                self.entry_codigo.focus_set()
            except Exception:
                pass
            return

        if item_existente:
            # ACTUALIZAR CANTIDAD EXISTENTE
            nueva_cantidad = cantidad_actual + 1
            nuevo_total = precio * nueva_cantidad
            
            # Actualizar la fila existente
            self.tabla.item(item_existente, values=(
                nombre, 
                self.formato_peso(precio), 
                nueva_cantidad, 
                self.formato_peso(nuevo_total)
            ))
            self.tabla.selection_set(item_existente)
            self.tabla.see(item_existente)
            
            # Sumar solo el precio unitario al total general
            self.total_general.set(self.total_general.get() + precio)
            
            print(f"DEBUG: Producto actualizado - Nueva cantidad: {nueva_cantidad}, Nuevo total item: {nuevo_total}")
        else:
            # Verificar que hay stock para agregar el primer producto
            if tipo_prod != "Servicio" and stock_disponible <= 0:
                if stock_bodega > 0:
                    messagebox.showwarning(
                        "Sin stock en Vitrina",
                        f"El producto '{nombre}' no tiene existencias en Vitrina.\n\n"
                        f"Existen {stock_bodega} unidades almacenadas en Bodega.\n"
                        f"Realice un traslado a vitrina para poder despacharlo.",
                        parent=self.ventana
                    )
                else:
                    messagebox.showwarning("Sin stock", f"El producto '{nombre}' no tiene stock disponible", parent=self.ventana)
                self.codigo_entrada.set("")
                try:
                    self.entry_codigo.focus_set()
                except Exception:
                    pass
                return
            
            # Agregar nuevo producto
            nuevo_item = self.tabla.insert("", tk.END, text=codigo, values=(nombre, self.formato_peso(precio), 1, 
                                                 self.formato_peso(precio)))
            self.tabla.selection_set(nuevo_item)
            self.tabla.see(nuevo_item)
            self.total_general.set(self.total_general.get() + precio)
            
            print(f"DEBUG: Nuevo producto agregado: {nombre}")
        
        self.actualizar_total()
        self.codigo_entrada.set("")
        try:
            self.entry_codigo.focus_set()
        except Exception:
            pass

    def buscar_producto_por_codigo(self, codigo):
        """
        Localiza un producto por código de barras exacto, SKU interno o formato numérico.
        1. Búsqueda directa en memoria (self.productos_inventario).
        2. Si no se encuentra, consulta central a inventario_manager / SQLite local.
        Retorna la tupla de datos del producto, ('INACTIVO', nombre) si está deshabilitado, o None si no existe.
        """
        cod_clean = str(codigo or "").strip()
        if not cod_clean:
            return None

        cod_lower = cod_clean.lower()
        cod_zfill = cod_clean.zfill(5)

        # 1. Búsqueda en caché local de memoria
        for p in self.productos_inventario:
            # p[10] = codigo_barras
            if len(p) > 10 and p[10]:
                cb = str(p[10]).strip()
                if cb and cb.lower() == cod_lower:
                    return p
            # p[0] = SKU interno
            sku = str(p[0]).strip()
            if sku.lower() == cod_lower or sku.zfill(5) == cod_zfill:
                return p

        # 2. Respaldo directo en inventario_manager (API / SQLite)
        try:
            try:
                from interface.inventario_manager import obtener_articulo_por_codigo
            except ImportError:
                from inventario_manager import obtener_articulo_por_codigo

            art = obtener_articulo_por_codigo(cod_clean, incluir_servicios_operarios=False)
            if art:
                estado = str(art.get("estado", "Activo") or "Activo").strip().lower()
                nom = str(art.get("nombre", cod_clean)).strip()
                if estado in ("inactivo", "desactivado", "bloqueado", "eliminado"):
                    return ("INACTIVO", nom)
                if (not getattr(self, "es_operario", False)) and self._es_servicio_privado_operario(art):
                    return None

                cod = str(art.get("codigo", "")).strip()
                tipo_p = str(art.get("tipo_producto", "Fisico")).strip()
                precio_v = float(art.get("precio", art.get("precio_venta", 0.0)) or 0.0)
                costo_u = float(art.get("costo", art.get("precio_costo", 0.0)) or 0.0)
                prov_id = art.get("proveedor_id")
                p_id = art.get("id")
                cb = str(art.get("codigo_barras") or "").strip()
                es_var = bool(art.get("precio_variable", 0))
                sv = float(art.get("stock_vitrina", art.get("stock", 0.0)) or 0.0)
                sb = float(art.get("stock_bodega", 0.0) or 0.0)
                sv_fmt = int(sv) if sv.is_integer() else sv
                op_id_a = art.get("creado_por_operario_id")
                op_nom_a = str(art.get("operario_nombre") or "").strip()
                es_priv_a = bool(art.get("solo_operarios") or art.get("es_servicio_operario") or (op_id_a is not None))

                if tipo_p == "Servicio":
                    nuevo_prod = (cod, nom, 9999, precio_v, "Servicio", prov_id, p_id, costo_u, es_var, 0.0, cb, "", "", "", "", op_id_a, op_nom_a, es_priv_a)
                else:
                    nuevo_prod = (cod, nom, sv_fmt, precio_v, "Fisico", prov_id, p_id, costo_u, es_var, sb, cb, "", "", "", "", None, "", False)

                self.productos_inventario.append(nuevo_prod)
                return nuevo_prod
        except Exception as e_lookup:
            print(f"DEBUG: Error consultando artículo '{cod_clean}': {e_lookup}")

        return None

    def escanear_codigo(self, codigo_directo=None):
        """
        Escanea un código interno o código de barras EAN/Code128 y agrega el producto.
        Soporta escaneo continuo desatendido, debounce de hardware y validación de stock.
        """
        if not self.verificar_caja_abierta("escanear o agregar productos"):
            self.codigo_entrada.set("")
            try:
                self.entry_codigo.focus_set()
            except Exception:
                pass
            return

        codigo = str(codigo_directo if codigo_directo is not None else self.codigo_entrada.get()).strip()
        if not codigo:
            try:
                self.entry_codigo.focus_set()
            except Exception:
                pass
            return

        # Debounce de rebote de hardware (< 220ms para el mismo código exacto)
        ahora = time.time()
        if codigo == getattr(self, "_ultimo_escaneo_codigo", "") and (ahora - getattr(self, "_ultimo_escaneo_tiempo", 0.0)) < 0.22:
            print(f"DEBUG: Doble lectura de hardware ignorada (< 220ms): {codigo}")
            self.codigo_entrada.set("")
            try:
                self.entry_codigo.focus_set()
            except Exception:
                pass
            return

        self._ultimo_escaneo_codigo = codigo
        self._ultimo_escaneo_tiempo = ahora

        producto = self.buscar_producto_por_codigo(codigo)

        if isinstance(producto, tuple) and len(producto) == 2 and producto[0] == "INACTIVO":
            messagebox.showwarning(
                "Producto Inactivo",
                f"El artículo '{producto[1]}' se encuentra inactivo y no puede ser vendido.",
                parent=self.ventana
            )
            self.codigo_entrada.set("")
            try:
                self.entry_codigo.focus_set()
            except Exception:
                pass
            return

        if not producto:
            messagebox.showwarning(
                "Código no registrado",
                f"El código '{codigo}' no corresponde a ningún producto o servicio registrado en el inventario.",
                parent=self.ventana
            )
            self.codigo_entrada.set("")
            try:
                self.entry_codigo.focus_set()
            except Exception:
                pass
            return

        # producto: (cod, nom, stock_vitrina, precio, tipo, prov_id, p_id, costo, es_var, stock_bodega, cod_barras)
        cod_prod = producto[0]
        nom_prod = producto[1]
        stock_disp = producto[2]
        precio_base = producto[3]
        tipo_prod = producto[4]
        es_var = bool(producto[8]) if len(producto) > 8 else False
        stock_bod = producto[9] if len(producto) > 9 else 0.0

        if tipo_prod != "Servicio" and stock_disp <= 0:
            if stock_bod > 0:
                messagebox.showwarning(
                    "Sin stock en Vitrina",
                    f"El producto '{nom_prod}' no tiene existencias en Vitrina (mostrador).\n\n"
                    f"Existen {stock_bod} unidades almacenadas en Bodega.\n"
                    f"Realice un traslado a vitrina para poder despacharlo.",
                    parent=self.ventana
                )
            else:
                messagebox.showwarning(
                    "Sin stock",
                    f"El producto '{nom_prod}' no tiene stock disponible.",
                    parent=self.ventana
                )
            self.codigo_entrada.set("")
            try:
                self.entry_codigo.focus_set()
            except Exception:
                pass
            return

        precio = precio_base
        if es_var:
            precio_ingresado = self.solicitar_precio_variable(nom_prod, precio_base, parent=self.ventana)
            if precio_ingresado is None:
                self.codigo_entrada.set("")
                try:
                    self.entry_codigo.focus_set()
                except Exception:
                    pass
                return
            precio = precio_ingresado

        # Agregar o incrementar cantidad en el carrito
        self.agregar_producto(cod_prod, nom_prod, precio)
        self.codigo_entrada.set("")
        try:
            self.entry_codigo.focus_set()
        except Exception:
            pass

    def eliminar_seleccionado(self):
        """Elimina el producto seleccionado del carrito (bloquea trabajos protegidos del operario en Caja)."""
        item = self.tabla.focus() or (self.tabla.selection()[0] if self.tabla.selection() else None)
        if item:
            if self.es_linea_operario_bloqueada(item):
                messagebox.showwarning(
                    "Línea Protegida del Operario",
                    "No puedes eliminar ni modificar los servicios enviados por el operario desde Caja.\n\n"
                    "Si hay algún error en el trabajo, utiliza el botón «↩️ Devolver al Operario».",
                    parent=self.ventana,
                )
                return
            valores = self.tabla.item(item)["values"]
            self.total_general.set(self.total_general.get() - self.limpiar_precio(valores[3]))
            self.tabla.delete(item)
            self.actualizar_total()

    def editar_item_carrito_click(self, event=None):
        """Permite modificar directamente la cantidad y el precio del producto seleccionado en el carrito."""
        sel = self.tabla.selection()
        if not sel and event and hasattr(event, "y"):
            row_id = self.tabla.identify_row(event.y)
            if row_id:
                sel = (row_id,)
                self.tabla.selection_set(row_id)
        if not sel:
            item_foc = self.tabla.focus()
            if item_foc:
                sel = (item_foc,)
                self.tabla.selection_set(item_foc)

        if not sel:
            hijos = self.tabla.get_children()
            if hijos:
                sel = (hijos[-1],)
                self.tabla.selection_set(hijos[-1])
                self.tabla.focus(hijos[-1])

        if not sel:
            messagebox.showinfo("Modificar Ítem", "Seleccione un producto en la tabla del carrito para modificar su cantidad o precio.", parent=self.ventana)
            return

        item_id = sel[0]
        if self.es_linea_operario_bloqueada(item_id):
            messagebox.showwarning(
                "Línea Protegida del Operario",
                "Desde Caja no se puede modificar el precio ni la cantidad de los servicios enviados por el operario.\n\n"
                "Para corregir precio, cantidad o descripción, usa el botón «↩️ Devolver al Operario».",
                parent=self.ventana,
            )
            return
        codigo = self.tabla.item(item_id, "text")
        valores = self.tabla.item(item_id, "values")
        if not valores or len(valores) < 4:
            return

        nombre = str(valores[0])
        precio_actual = self.limpiar_precio(valores[1])
        try:
            cant_actual = float(valores[2])
        except Exception:
            cant_actual = 1.0

        # Buscar información completa del producto en inventario
        prod_encontrado = None
        for p in self.productos_inventario:
            cod_p = str(p[0]).strip()
            cod_c = str(codigo).strip()
            if cod_p.lower() == cod_c.lower() or cod_p.zfill(5) == cod_c.zfill(5):
                prod_encontrado = p
                break

        tipo_prod = prod_encontrado[4] if prod_encontrado else "Fisico"
        stock_vitrina = float(prod_encontrado[2]) if prod_encontrado else 0.0
        stock_bodega = float(prod_encontrado[9]) if prod_encontrado else 0.0
        es_var = bool(prod_encontrado[8]) if (prod_encontrado and len(prod_encontrado) > 8) else False
        precio_maestro = float(prod_encontrado[3]) if prod_encontrado else precio_actual

        # Obtener unidad de medida
        unidad_medida = "Unidad"
        try:
            from interface.inventario_manager import obtener_articulo_por_codigo
        except ImportError:
            try:
                from inventario_manager import obtener_articulo_por_codigo
            except ImportError:
                obtener_articulo_por_codigo = None
        if callable(obtener_articulo_por_codigo):
            try:
                art_data = obtener_articulo_por_codigo(codigo)
                if art_data and art_data.get("unidad_medida"):
                    unidad_medida = art_data.get("unidad_medida")
            except Exception:
                pass

        es_unidad_discreta = unidad_medida in ("Unidad", "Caja", "Paquete", "Docena")

        # Modal de edición estilizado
        dialog = tk.Toplevel(self.ventana)
        dialog.title("✏️ Modificar Cantidad y Precio de Venta")
        t_d = aplicar_tema(dialog)
        dialog.configure(bg=t_d["bg_surface"])
        dialog.transient(self.ventana)
        dialog.grab_set()

        calcular_geometria_segura(dialog, 480, 380, 420, 320)
        dialog.resizable(False, False)

        f_header = tk.Frame(dialog, bg=t_d["bg_surface"], padx=20, pady=12)
        f_header.pack(fill="x")
        tk.Label(f_header, text="✏️ MODIFICAR ÍTEM EN CARRITO", font=("Segoe UI", 11, "bold"),
                 bg=t_d["bg_surface"], fg=t_d["bg_header"]).pack(anchor="w")
        tk.Label(f_header, text=f"Artículo: {nombre} ({codigo})", font=("Segoe UI", 10, "bold"),
                 bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(anchor="w", pady=(2, 0))
        stock_info_txt = f"Presentación: {unidad_medida} | Stock en Vitrina: {stock_vitrina:g} und" if tipo_prod != "Servicio" else f"Presentación: {unidad_medida} (Servicio)"
        tk.Label(f_header, text=stock_info_txt, font=("Segoe UI", 8),
                 bg=t_d["bg_surface"], fg=t_d["text_muted"]).pack(anchor="w")

        f_body = tk.Frame(dialog, bg=t_d["bg_surface"], padx=20, pady=5)
        f_body.pack(fill="both", expand=True)

        # 1. Campo Cantidad
        tk.Label(f_body, text=f"Cantidad ({unidad_medida}):", font=("Segoe UI", 9, "bold"),
                 bg=t_d["bg_surface"], fg=t_d["text_main"]).grid(row=0, column=0, sticky="w", pady=(8, 2))
        var_cant = tk.StringVar(value=str(int(cant_actual) if cant_actual.is_integer() else cant_actual))
        e_cant = tk.Entry(f_body, textvariable=var_cant, font=("Segoe UI", 11), width=15,
                          bg=t_d["input_bg"], fg=t_d["input_fg"], insertbackground=t_d["input_insert"])
        e_cant.grid(row=0, column=1, sticky="w", pady=(8, 2), padx=(10, 0))

        # 2. Campo Precio Unitario
        tk.Label(f_body, text="Precio Unitario ($ COP):", font=("Segoe UI", 9, "bold"),
                 bg=t_d["bg_surface"], fg=t_d["text_main"]).grid(row=1, column=0, sticky="w", pady=(10, 2))
        puede_editar_precio = bool(es_var or self.es_admin)

        e_precio = CurrencyEntry(
            f_body,
            initial_value=precio_actual,
            show_symbol=False,
            font=("Segoe UI", 11, "bold"),
            width=15,
            bg=t_d["input_bg"],
            fg=t_d["input_fg"],
            insertbackground=t_d["input_insert"]
        )
        e_precio.grid(row=1, column=1, sticky="w", pady=(10, 2), padx=(10, 0))

        if not puede_editar_precio:
            e_precio.config(state="disabled")
            tk.Label(f_body, text="🔒 Precio fijo (Requiere perfil Administrador para modificar)",
                     font=("Segoe UI", 8, "italic"), bg=t_d["bg_surface"], fg=t_d["text_muted"]).grid(row=2, column=0, columnspan=2, sticky="w", pady=(2, 6))
        else:
            hint_txt = "⚙️ Precio variable habilitado" if es_var else "👑 Modificación autorizada por Administrador"
            tk.Label(f_body, text=hint_txt, font=("Segoe UI", 8, "italic"),
                     bg=t_d["bg_surface"], fg="#10B981" if es_var else "#3B82F6").grid(row=2, column=0, columnspan=2, sticky="w", pady=(2, 6))

        # 3. Vista previa del Subtotal
        lbl_sub_prev = tk.Label(f_body, text=f"Nuevo Subtotal: {self.formato_peso(cant_actual * precio_actual)}",
                                font=("Segoe UI", 11, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"])
        lbl_sub_prev.grid(row=3, column=0, columnspan=2, sticky="w", pady=(12, 5))

        def _recalcular_preview(*a):
            try:
                c_val = float(var_cant.get().strip() or 0.0)
                p_val = float(e_precio.get_value())
                lbl_sub_prev.config(text=f"Nuevo Subtotal: {self.formato_peso(c_val * p_val)}")
            except Exception:
                lbl_sub_prev.config(text="Nuevo Subtotal: —")

        var_cant.trace_add("write", _recalcular_preview)
        e_precio.bind("<KeyRelease>", _recalcular_preview)

        def cerrar_dialogo():
            dialog.destroy()
            try:
                self.entry_codigo.focus_set()
            except Exception:
                pass

        def confirmar_cambios(event=None):
            try:
                c_val = float(var_cant.get().strip())
            except Exception:
                messagebox.showwarning("Cantidad Inválida", "Por favor ingrese una cantidad numérica válida.", parent=dialog)
                e_cant.focus_set()
                return

            if c_val <= 0:
                messagebox.showwarning("Cantidad Inválida", "La cantidad debe ser mayor a cero.", parent=dialog)
                e_cant.focus_set()
                return

            if es_unidad_discreta and not c_val.is_integer():
                messagebox.showwarning(
                    "Unidad No Fraccionable",
                    f"El artículo se despacha por '{unidad_medida}', por lo que no admite cantidades fraccionadas (decimales).",
                    parent=dialog
                )
                e_cant.focus_set()
                return

            if tipo_prod != "Servicio" and c_val > (stock_vitrina + 1e-6):
                msg_st = f"No hay suficiente stock en Vitrina para esta cantidad ({c_val:g} solicitados vs {stock_vitrina:g} disponibles)."
                if stock_bodega > 0:
                    msg_st += f"\n\nExisten {stock_bodega:g} unidades en Bodega. Realice un traslado si requiere más."
                messagebox.showwarning("Stock Insuficiente", msg_st, parent=dialog)
                return

            try:
                p_val = float(e_precio.get_value())
            except Exception:
                p_val = precio_actual

            if p_val <= 0:
                messagebox.showwarning("Precio Inválido", "El precio unitario debe ser mayor a 0.", parent=dialog)
                e_precio.focus_set()
                return

            # Aplicar a la fila del carrito
            cant_fmt = int(c_val) if c_val.is_integer() else round(c_val, 3)
            sub_nuevo = round(p_val * c_val, 2)
            self.tabla.item(item_id, values=(nombre, self.formato_peso(p_val), cant_fmt, self.formato_peso(sub_nuevo)))
            self.actualizar_total()
            cerrar_dialogo()

        f_footer = tk.Frame(dialog, bg=t_d["bg_surface_alt"], padx=15, pady=10, bd=1, relief="ridge")
        f_footer.pack(fill="x", side="bottom")

        def eliminar_item_actual():
            self.tabla.delete(item_id)
            self.actualizar_total()
            cerrar_dialogo()

        crear_boton(f_footer, "Quitar del Carrito", command=eliminar_item_actual, tipo="danger", icono="🗑️").pack(side="left", padx=5)
        crear_boton(f_footer, "Cancelar", command=cerrar_dialogo, tipo="secondary").pack(side="right", padx=5)
        crear_boton(f_footer, "Aplicar Cambios", command=confirmar_cambios, tipo="success", icono="✅").pack(side="right", padx=5)

        dialog.bind("<Return>", confirmar_cambios)
        dialog.bind("<Escape>", lambda e: cerrar_dialogo())
        dialog.protocol("WM_DELETE_WINDOW", cerrar_dialogo)

        try:
            dialog.lift()
            dialog.attributes("-topmost", True)
            dialog.after_idle(lambda: dialog.attributes("-topmost", False))
            dialog.focus_force()
            e_cant.focus_set()
            e_cant.select_range(0, tk.END)
        except Exception:
            pass

    def _obtener_texto_resumen_materiales(self) -> str:
        """Devuelve un texto descriptivo de los materiales actualmente cargados para la venta."""
        if not getattr(self, "materiales_cargados", None):
            return "⚪ Sin materiales cargados para este trabajo."
        items = self.materiales_cargados
        if len(items) == 1:
            it = items[0]
            cant_str = f"{it['cantidad']:g}" if isinstance(it['cantidad'], (int, float)) else str(it['cantidad'])
            return f"📦 1 material listo: {cant_str} {it.get('unidad', 'Unid.')} de {it.get('nombre', 'Material')}"
        resumenes = []
        for it in items[:3]:
            cant_str = f"{it['cantidad']:g}" if isinstance(it['cantidad'], (int, float)) else str(it['cantidad'])
            resumenes.append(f"{cant_str} {it.get('unidad', 'Unid.')} {it.get('nombre', '')}")
        txt = ", ".join(resumenes)
        if len(items) > 3:
            txt += f" y {len(items) - 3} más"
        return f"📦 {len(items)} materiales listos: {txt}"

    def abrir_modal_cargar_material(self, parent=None, on_confirm_callback=None):
        """
        Modal para cargar materiales del inventario individual del usuario activo a la venta actual.
        Valida stock disponible individual, bloquea excesos y prepara el descuento para cuando se confirme la venta.
        """
        modal_padre = parent or self.ventana
        usuario_responsable = getattr(self, "user_login", None) or getattr(self, "user_nombre", None) or getattr(self, "rol", None) or "Administrador"

        try:
            try:
                from materiales_manager import obtener_inventario_operario
            except ImportError:
                from interface.materiales_manager import obtener_inventario_operario
            inv_usuario = obtener_inventario_operario(usuario_responsable)
        except Exception as e:
            messagebox.showerror("Error", f"No se pudo consultar el inventario de materiales: {e}", parent=modal_padre)
            return

        dlg = tk.Toplevel(modal_padre)
        dlg.title(f"📦 Cargar Materiales — {usuario_responsable}")
        t_m = aplicar_tema(dlg)
        calcular_geometria_segura(dlg, 620, 560, 520, 440)
        dlg.configure(bg=t_m["bg_app"])
        dlg.transient(modal_padre)
        dlg.grab_set()

        # Header
        hdr = tk.Frame(dlg, bg=t_m["bg_header"], height=48)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        tk.Label(
            hdr,
            text=f"📦 CONSUMO DE MATERIALES EN TRABAJO / VENTA",
            font=("Segoe UI", 11, "bold"),
            bg=t_m["bg_header"],
            fg=t_m["text_header"]
        ).pack(side="left", padx=15, pady=10)

        # Info del trabajador
        f_info = tk.Frame(dlg, bg=t_m["bg_card"], bd=1, relief="solid", padx=12, pady=6)
        f_info.pack(fill="x", padx=15, pady=(8, 6))
        tk.Label(
            f_info,
            text=f"👤 Responsable: {usuario_responsable} | Rol: {getattr(self, 'rol', 'Operario')}",
            font=("Segoe UI", 9, "bold"),
            bg=t_m["bg_card"],
            fg=t_m["text_main"]
        ).pack(anchor="w")
        tk.Label(
            f_info,
            text="Los materiales seleccionados se descontarán exclusivamente de tu saldo individual al confirmar la venta.",
            font=("Segoe UI", 8, "italic"),
            bg=t_m["bg_card"],
            fg=t_m["text_muted"]
        ).pack(anchor="w")

        # Lista de trabajo temporal (clonada de self.materiales_cargados)
        materiales_temp = [dict(x) for x in getattr(self, "materiales_cargados", [])]

        # Contenedor central
        body = tk.Frame(dlg, bg=t_m["bg_surface"], padx=15, pady=10, bd=1, relief="solid")
        body.pack(fill="both", expand=True, padx=15, pady=(0, 6))

        # Mapa de materiales del usuario
        mapa_materiales = {row["producto_id"]: row for row in inv_usuario}

        if not inv_usuario:
            tk.Label(
                body,
                text=f"⚠️ No tienes materiales asignados actualmente en tu inventario individual.\n\n"
                     f"Para cargar materiales en ventas, un administrador debe realizar un\n"
                     f"traslado desde Bodega hacia tu usuario en el módulo de Inventario.",
                font=("Segoe UI", 10),
                bg=t_m["bg_surface"],
                fg=t_m["text_muted"],
                justify="center"
            ).pack(expand=True, pady=30)
        else:
            f_add = tk.Frame(body, bg=t_m["bg_surface"])
            f_add.pack(fill="x", pady=(0, 8))

            tk.Label(f_add, text="Material:", font=("Segoe UI", 9, "bold"), bg=t_m["bg_surface"], fg=t_m["text_main"]).grid(row=0, column=0, sticky="w", padx=4, pady=2)
            tk.Label(f_add, text="Cantidad:", font=("Segoe UI", 9, "bold"), bg=t_m["bg_surface"], fg=t_m["text_main"]).grid(row=0, column=1, sticky="w", padx=4, pady=2)

            combo_mat = ttk.Combobox(f_add, state="readonly", width=34, font=("Segoe UI", 9))
            combo_mat.grid(row=1, column=0, sticky="w", padx=4, pady=2)

            ent_cant = tk.Entry(f_add, width=10, font=("Segoe UI", 10, "bold"), justify="center",
                                bg=t_m["input_bg"], fg=t_m["input_fg"], insertbackground=t_m["input_insert"], relief="solid", bd=1)
            ent_cant.grid(row=1, column=1, sticky="w", padx=4, pady=2)
            ent_cant.insert(0, "1")

            # Opciones para combobox
            opciones_combo = []
            id_by_label = {}
            for row in inv_usuario:
                pid = row["producto_id"]
                disp = float(row["stock_disponible"] or 0.0)
                etq = f"{row['nombre_producto']} [{row['codigo_producto']}] — Disp: {disp:g} {row.get('unidad_medida', 'Unid')}"
                opciones_combo.append(etq)
                id_by_label[etq] = pid

            combo_mat["values"] = opciones_combo
            if opciones_combo:
                combo_mat.current(0)

            lbl_saldo_din = tk.Label(f_add, text="", font=("Segoe UI", 8, "bold"), bg=t_m["bg_surface"], fg="#059669")
            lbl_saldo_din.grid(row=2, column=0, columnspan=2, sticky="w", padx=4, pady=(2, 0))

            def _actualizar_disp_label(event=None):
                sel = combo_mat.get()
                pid = id_by_label.get(sel)
                if pid and pid in mapa_materiales:
                    r = mapa_materiales[pid]
                    ya_agregado = sum(x["cantidad"] for x in materiales_temp if x["producto_id"] == pid)
                    disp_real = float(r["stock_disponible"] or 0.0) - ya_agregado
                    lbl_saldo_din.config(
                        text=f"Saldo disponible para agregar: {disp_real:g} {r.get('unidad_medida', 'Unid.')} (Total en tu inventario: {float(r['stock_disponible']):g})",
                        fg="#059669" if disp_real > 0 else "#DC2626"
                    )

            combo_mat.bind("<<ComboboxSelected>>", _actualizar_disp_label)
            _actualizar_disp_label()

            def _agregar_material():
                sel = combo_mat.get()
                pid = id_by_label.get(sel)
                if not pid or pid not in mapa_materiales:
                    messagebox.showwarning("Atención", "Seleccione un material válido de la lista.", parent=dlg)
                    return
                r = mapa_materiales[pid]
                try:
                    cant = float(ent_cant.get().strip().replace(",", "."))
                    if cant <= 0:
                        raise ValueError()
                except ValueError:
                    messagebox.showwarning("Cantidad Inválida", "Ingrese una cantidad válida mayor a cero.", parent=dlg)
                    return

                ya_agregado = sum(x["cantidad"] for x in materiales_temp if x["producto_id"] == pid)
                disp_total = float(r["stock_disponible"] or 0.0)
                if (ya_agregado + cant) > disp_total:
                    restante = max(0.0, disp_total - ya_agregado)
                    messagebox.showerror(
                        "Saldo Insuficiente",
                        f"No puedes agregar {cant:g} {r.get('unidad_medida', 'Unidades')} de '{r['nombre_producto']}'.\n\n"
                        f"• Tu saldo actual disponible: {disp_total:g}\n"
                        f"• Ya agregados a esta venta: {ya_agregado:g}\n"
                        f"• Máximo restante que puedes usar: {restante:g}",
                        parent=dlg
                    )
                    return

                encontrado = False
                for item in materiales_temp:
                    if item["producto_id"] == pid:
                        item["cantidad"] += cant
                        encontrado = True
                        break
                if not encontrado:
                    materiales_temp.append({
                        "producto_id": pid,
                        "codigo": r["codigo_producto"],
                        "nombre": r["nombre_producto"],
                        "cantidad": cant,
                        "unidad": r.get("unidad_medida", "Unidad"),
                        "usuario_responsable": usuario_responsable
                    })

                ent_cant.delete(0, tk.END)
                ent_cant.insert(0, "1")
                _refrescar_tabla_temp()
                _actualizar_disp_label()

            btn_add = crear_boton(f_add, "➕ Agregar Material", command=_agregar_material, tipo="success", tam_fuente=9)
            btn_add.grid(row=1, column=2, sticky="w", padx=6, pady=2)

        # Tabla de materiales agregados a este trabajo
        tk.Label(body, text="📋 Materiales a descontar en esta venta:", font=("Segoe UI", 9, "bold"), bg=t_m["bg_surface"], fg=t_m["text_main"]).pack(anchor="w", pady=(6, 2))

        cols = ("codigo", "nombre", "cantidad", "unidad", "disp_inicial", "disp_final")
        tree_temp = ttk.Treeview(body, columns=cols, show="headings", height=5)
        tree_temp.heading("codigo", text="Código")
        tree_temp.heading("nombre", text="Material")
        tree_temp.heading("cantidad", text="Cant. a Usar")
        tree_temp.heading("unidad", text="Unidad")
        tree_temp.heading("disp_inicial", text="Saldo Actual")
        tree_temp.heading("disp_final", text="Saldo Tras Venta")

        tree_temp.column("codigo", width=80, anchor="center")
        tree_temp.column("nombre", width=190, anchor="w")
        tree_temp.column("cantidad", width=85, anchor="center")
        tree_temp.column("unidad", width=70, anchor="center")
        tree_temp.column("disp_inicial", width=85, anchor="center")
        tree_temp.column("disp_final", width=95, anchor="center")
        tree_temp.pack(fill="both", expand=True, pady=2)

        def _refrescar_tabla_temp():
            for it in tree_temp.get_children():
                tree_temp.delete(it)
            for idx, item in enumerate(materiales_temp):
                pid = item["producto_id"]
                r = mapa_materiales.get(pid, {})
                d_ini = float(r.get("stock_disponible", 0.0))
                c_usar = float(item["cantidad"])
                d_fin = max(0.0, d_ini - c_usar)
                tree_temp.insert("", "end", iid=str(idx), values=(
                    item["codigo"],
                    item["nombre"],
                    f"{c_usar:g}",
                    item.get("unidad", "Unid"),
                    f"{d_ini:g}",
                    f"{d_fin:g}"
                ))

        _refrescar_tabla_temp()

        def _quitar_seleccionado():
            sel = tree_temp.selection()
            if not sel:
                return
            idx = int(sel[0])
            if 0 <= idx < len(materiales_temp):
                materiales_temp.pop(idx)
                _refrescar_tabla_temp()
                if 'combo_mat' in locals():
                    _actualizar_disp_label()

        btn_quitar = crear_boton(body, "🗑️ Quitar Material Seleccionado", command=_quitar_seleccionado, tipo="danger", tam_fuente=8)
        btn_quitar.pack(anchor="w", pady=(4, 0))

        # Footer con Confirmar / Cancelar
        footer = tk.Frame(dlg, bg=t_m["bg_app"], padx=15, pady=10)
        footer.pack(fill="x", side="bottom")

        def _confirmar():
            self.materiales_cargados = list(materiales_temp)
            dlg.destroy()
            if callable(on_confirm_callback):
                on_confirm_callback()

        def _limpiar_sin_materiales():
            self.materiales_cargados = []
            dlg.destroy()
            if callable(on_confirm_callback):
                on_confirm_callback()

        crear_boton(footer, "Cancelar", dlg.destroy, tipo="secondary", tam_fuente=9).pack(side="right", padx=5)
        crear_boton(footer, "🧹 Sin Materiales", command=_limpiar_sin_materiales, tipo="warning", tam_fuente=9).pack(side="right", padx=5)
        btn_ok = crear_boton(footer, "✅ Confirmar Selección", command=_confirmar, tipo="success", tam_fuente=10, negrita=True)
        btn_ok.pack(side="right", padx=5)

    def pagar(self):
        """Abre la ventana para procesar el pago con layout responsive, clientes centrales y confirmación asíncrona idempotente."""
        if getattr(self, "_registrando_venta", False):
            return
        if not self.verificar_caja_abierta("procesar cobros o ventas"):
            return
        if self.total_general.get() <= 0 or len(self.tabla.get_children()) == 0:
            messagebox.showwarning("Carrito Vacío", "Agregue al menos un producto o servicio antes de cobrar.", parent=self.ventana)
            return

        self._exceso_credito_autorizado = False
        ventana = tk.Toplevel(self.ventana)
        ventana.title("💳 Procesar Pago - POS")
        t_p = aplicar_tema(ventana)
        calcular_geometria_segura(ventana, 540, 620, 440, 420)
        ventana.configure(bg=t_p["bg_app"])
        self._dialogo_pago_activo = True
        ventana.grab_set()

        # 1. HEADER (Fijo arriba)
        header_p = tk.Frame(ventana, bg=t_p["bg_header"])
        header_p.pack(side="top", fill="x")
        tk.Label(header_p, text="💖 PROCESAR COBRO", font=("Segoe UI", 14, "bold"), bg=t_p["bg_header"], fg=t_p["text_header"]).pack(pady=(10, 2))
        tk.Label(header_p, text=f"Total: {self.formato_peso(self.total_general.get())}", font=("Segoe UI", 16, "bold"), bg=t_p["bg_header"], fg="#FEF08A").pack(pady=(0, 10))

        # 2. FOOTER ACCIONES (Sticky abajo)
        footer_p = tk.Frame(ventana, bg=t_p["bg_app"])
        footer_p.pack(side="bottom", fill="x", padx=15, pady=12)

        clientes_fiado_map = {}
        total_val = int(round(self.total_general.get()))

        # Casilla de impresión eliminada según requerimiento: la confirmación se realiza mediante modal interactivo post-venta
        imprimir_ticket_var = tk.BooleanVar(value=False)

        def abrir_preview_recibo():
            if getattr(self, "_registrando_venta", False):
                return
            metodo = metodo_var.get()
            monto_ef = entry_efectivo.get_value() if metodo == "Efectivo" else (entry_mix_efectivo.get_value() if metodo == "Mixto" else (0 if metodo == "Fiado" else total_val))
            cid = None
            if metodo in ("Fiado", "Mixto"):
                m_fi = total_val if metodo == "Fiado" else float(entry_mix_fiado.get_value())
                if m_fi > 0:
                    sel = combo_clientes.get()
                    if not sel:
                        messagebox.showerror("Error", "Debe seleccionar un cliente registrado para la porción fiada antes de la vista previa.", parent=ventana)
                        return
                    cid = sel.split(" - ")[0].strip()
                    cli_info = clientes_fiado_map.get(cid)
                    if cli_info:
                        lim = float(cli_info.get("limite_credito") or 0.0)
                        saldo_act = float(cli_info.get("saldo_pendiente") or 0.0)
                        if lim > 0 and (saldo_act + m_fi > lim) and not self._exceso_credito_autorizado:
                            if not self.autorizar_exceso_credito_admin(
                                parent=ventana,
                                cliente_nombre=cli_info.get("nombre", "Cliente"),
                                lim=lim,
                                saldo=saldo_act,
                                total_val=m_fi,
                                exceso=(saldo_act + m_fi) - lim,
                            ):
                                return
                        doc_of = str(cli_info.get("documento") or "").strip()
                        if doc_of:
                            self.documento.set(doc_of)
                        self.cliente_id_seleccionado = int(cid) if cid.isdigit() else None
            self._abrir_dialogo_recibo(ventana, monto_ef, total_val, metodo, cid)

        def completar():
            if getattr(self, "_registrando_venta", False):
                return
            metodo = metodo_var.get()
            imprimir_ticket = bool(imprimir_ticket_var.get())
            texto_btn_prev = btn_confirmar.cget("text")
            try:
                if metodo == "Efectivo":
                    monto_ef = entry_efectivo.get_value()
                    if monto_ef < total_val:
                        messagebox.showwarning(
                            "Efectivo insuficiente",
                            f"El monto recibido (${monto_ef:,.0f}) es menor al total a pagar (${total_val:,.0f}).",
                            parent=ventana,
                        )
                        return
                    self.procesar_venta_completa(
                        recibido=monto_ef,
                        total=total_val,
                        metodo_pago="Efectivo",
                        id_cliente=self.cliente_id_seleccionado,
                        imprimir_recibo=imprimir_ticket,
                        dialogo_pago=ventana,
                        botones_modal=[btn_confirmar, btn_preview, btn_cancelar],
                        boton_principal_modal=btn_confirmar,
                        texto_original_modal=texto_btn_prev,
                    )
                elif metodo == "Transferencia":
                    self.procesar_venta_completa(
                        recibido=total_val,
                        total=total_val,
                        metodo_pago="Transferencia",
                        id_cliente=self.cliente_id_seleccionado,
                        imprimir_recibo=imprimir_ticket,
                        dialogo_pago=ventana,
                        botones_modal=[btn_confirmar, btn_preview, btn_cancelar],
                        boton_principal_modal=btn_confirmar,
                        texto_original_modal=texto_btn_prev,
                    )
                elif metodo == "Fiado":
                    seleccion = combo_clientes.get()
                    if not seleccion:
                        messagebox.showerror("Error", "Debe seleccionar un cliente registrado y autorizado para fiado.", parent=ventana)
                        return
                    cid_str = seleccion.split(" - ")[0].strip()
                    cli_info = clientes_fiado_map.get(cid_str)
                    if not cli_info:
                        messagebox.showerror("Error", f"No se pudo cargar la información central del cliente #{cid_str}.", parent=ventana)
                        return
                    if not cli_info.get("permite_fiado", True):
                        messagebox.showerror("Crédito no habilitado", f"El cliente '{cli_info.get('nombre')}' no tiene habilitado el permiso para comprar fiado.", parent=ventana)
                        return

                    # Validar Límite de Crédito
                    lim = float(cli_info.get("limite_credito") or 0.0)
                    saldo_act = float(cli_info.get("saldo_pendiente") or 0.0)
                    nuevo_saldo = saldo_act + total_val

                    if lim > 0 and (nuevo_saldo > lim) and not self._exceso_credito_autorizado:
                        exceso = nuevo_saldo - lim
                        if not self.autorizar_exceso_credito_admin(
                            parent=ventana,
                            cliente_nombre=cli_info.get("nombre", "Cliente"),
                            lim=lim,
                            saldo=saldo_act,
                            total_val=total_val,
                            exceso=exceso,
                        ):
                            return

                    # Auto-rellenar y vincular el documento e ID oficial del cliente seleccionado
                    doc_oficial = str(cli_info.get("documento") or "").strip()
                    if doc_oficial:
                        self.documento.set(doc_oficial)
                    self.cliente_id_seleccionado = int(cid_str) if cid_str.isdigit() else None

                    self.procesar_venta_completa(
                        recibido=0.0,
                        total=total_val,
                        metodo_pago="Fiado",
                        id_cliente=int(cid_str),
                        imprimir_recibo=imprimir_ticket,
                        nombre_cliente_display=cli_info.get("nombre") or doc_oficial,
                        dialogo_pago=ventana,
                        botones_modal=[btn_confirmar, btn_preview, btn_cancelar],
                        boton_principal_modal=btn_confirmar,
                        texto_original_modal=texto_btn_prev,
                    )
                elif metodo == "Mixto":
                    m_ef = float(entry_mix_efectivo.get_value())
                    m_tr = float(entry_mix_transf.get_value())
                    m_fi = float(entry_mix_fiado.get_value())

                    if m_ef < 0 or m_tr < 0 or m_fi < 0:
                        messagebox.showerror("Error", "Los montos de los métodos no pueden ser negativos.", parent=ventana)
                        return

                    suma_pagos = round(m_ef + m_tr + m_fi, 2)
                    if abs(suma_pagos - total_val) > 0.01:
                        messagebox.showwarning(
                            "Distribución Incompleta",
                            f"La suma de los métodos de pago (${suma_pagos:,.0f} COP) debe ser exactamente igual al total a pagar (${total_val:,.0f} COP).\n\n"
                            f"Diferencia actual: ${abs(total_val - suma_pagos):,.0f} COP.",
                            parent=ventana
                        )
                        return

                    cid_mix = None
                    cli_mix_nom = None
                    if m_fi > 0:
                        seleccion = combo_clientes.get()
                        if not seleccion:
                            messagebox.showerror("Cliente Requerido", "Para la porción fiada debe seleccionar un cliente registrado y autorizado.", parent=ventana)
                            return
                        cid_str = seleccion.split(" - ")[0].strip()
                        cli_info = clientes_fiado_map.get(cid_str)
                        if not cli_info:
                            messagebox.showerror("Error", f"No se pudo cargar la información central del cliente #{cid_str}.", parent=ventana)
                            return
                        if not cli_info.get("permite_fiado", True):
                            messagebox.showerror("Crédito no habilitado", f"El cliente '{cli_info.get('nombre')}' no tiene habilitado el permiso para comprar fiado.", parent=ventana)
                            return

                        lim = float(cli_info.get("limite_credito") or 0.0)
                        saldo_act = float(cli_info.get("saldo_pendiente") or 0.0)
                        nuevo_saldo = saldo_act + m_fi

                        if lim > 0 and (nuevo_saldo > lim) and not self._exceso_credito_autorizado:
                            exceso = nuevo_saldo - lim
                            if not self.autorizar_exceso_credito_admin(
                                parent=ventana,
                                cliente_nombre=cli_info.get("nombre", "Cliente"),
                                lim=lim,
                                saldo=saldo_act,
                                total_val=m_fi,
                                exceso=exceso,
                            ):
                                return

                        doc_oficial = str(cli_info.get("documento") or "").strip()
                        if doc_oficial:
                            self.documento.set(doc_oficial)
                        cid_mix = int(cid_str) if cid_str.isdigit() else None
                        self.cliente_id_seleccionado = cid_mix
                        cli_mix_nom = cli_info.get("nombre") or doc_oficial

                    rec_ef_mix = float(entry_mix_recibido.get_value()) if 'entry_mix_recibido' in locals() else m_ef
                    if rec_ef_mix < m_ef:
                        rec_ef_mix = m_ef
                    cambio_ef_mix = max(0.0, rec_ef_mix - m_ef)

                    pagos_list = []
                    if m_ef > 0:
                        pagos_list.append({"metodo": "Efectivo", "monto": m_ef, "recibido": rec_ef_mix, "cambio": cambio_ef_mix})
                    if m_tr > 0:
                        pagos_list.append({"metodo": "Transferencia", "monto": m_tr, "recibido": m_tr, "cambio": 0.0})
                    if m_fi > 0:
                        pagos_list.append({"metodo": "Fiado", "monto": m_fi, "recibido": 0.0, "cambio": 0.0})

                    self.procesar_venta_completa(
                        recibido=rec_ef_mix if m_ef > 0 else total_val,
                        total=total_val,
                        metodo_pago="Mixto",
                        pagos=pagos_list,
                        id_cliente=cid_mix,
                        imprimir_recibo=imprimir_ticket,
                        nombre_cliente_display=cli_mix_nom,
                        dialogo_pago=ventana,
                        botones_modal=[btn_confirmar, btn_preview, btn_cancelar],
                        boton_principal_modal=btn_confirmar,
                        texto_original_modal=texto_btn_prev,
                    )
            except (tk.TclError, ValueError) as err:
                messagebox.showerror("Error", f"Error en los datos ingresados: {err}", parent=ventana)

        btn_confirmar = crear_boton(footer_p, "Confirmar Venta", command=completar, tipo="success", icono="✅", tam_fuente=11)
        btn_confirmar.pack(side="right", padx=5)

        btn_preview = crear_boton(footer_p, "Vista Previa", command=abrir_preview_recibo, tipo="info", icono="🧾", tam_fuente=10)
        btn_preview.pack(side="right", padx=5)

        def _cerrar_pago():
            if not getattr(self, "_registrando_venta", False):
                self._dialogo_pago_activo = False
                ventana.destroy()
                try:
                    self.entry_codigo.focus_set()
                except Exception:
                    pass

        btn_cancelar = crear_boton(
            footer_p,
            "Cancelar",
            command=_cerrar_pago,
            tipo="secondary",
            icono="❌",
            tam_fuente=10,
        )
        btn_cancelar.pack(side="right", padx=5)

        # 3. CUERPO CENTRAL (Selección de método y campos)
        body_p = tk.Frame(ventana, bg=t_p["bg_app"])
        body_p.pack(side="top", fill="both", expand=True, padx=20, pady=10)

        # Card interactiva: Cargar Material para este trabajo
        card_mat = tk.Frame(body_p, bg=t_p["bg_card"], bd=1, relief="solid", padx=12, pady=8)
        card_mat.pack(fill="x", pady=(0, 10))

        lbl_mat_tit = tk.Label(
            card_mat,
            text="📦 ¿Vas a cargar algún material para este trabajo?",
            font=("Segoe UI", 10, "bold"),
            bg=t_p["bg_card"],
            fg=t_p["text_main"]
        )
        lbl_mat_tit.pack(anchor="w")

        lbl_mat_res = tk.Label(
            card_mat,
            text=self._obtener_texto_resumen_materiales(),
            font=("Segoe UI", 9),
            bg=t_p["bg_card"],
            fg="#059669" if self.materiales_cargados else t_p["text_muted"]
        )
        lbl_mat_res.pack(anchor="w", pady=(2, 6))

        f_mat_actions = tk.Frame(card_mat, bg=t_p["bg_card"])
        f_mat_actions.pack(fill="x")

        def _actualizar_resumen_mat():
            lbl_mat_res.config(
                text=self._obtener_texto_resumen_materiales(),
                fg="#059669" if self.materiales_cargados else t_p["text_muted"]
            )

        def _click_si_mat():
            self.abrir_modal_cargar_material(parent=ventana, on_confirm_callback=_actualizar_resumen_mat)

        def _click_no_mat():
            self.materiales_cargados = []
            _actualizar_resumen_mat()

        crear_boton(f_mat_actions, "📦 Sí, Cargar Material", command=_click_si_mat, tipo="info", tam_fuente=9).pack(side="left", padx=(0, 6))
        crear_boton(f_mat_actions, "➡️ No, Sin Materiales", command=_click_no_mat, tipo="secondary", tam_fuente=9).pack(side="left")

        metodo_var = tk.StringVar(value="Efectivo")

        tk.Label(body_p, text="Seleccione Método de Pago:", font=("Segoe UI", 11, "bold"), bg=t_p["bg_app"], fg=t_p["text_main"]).pack(anchor="w", pady=(0, 5))

        frame_metodos = tk.Frame(body_p, bg=t_p["bg_app"])
        frame_metodos.pack(fill="x", pady=5)

        tk.Radiobutton(frame_metodos, text="💵 Efectivo", variable=metodo_var, value="Efectivo",
                       bg=t_p["bg_app"], fg=t_p["text_main"], selectcolor=t_p["bg_surface_alt"], activebackground=t_p["bg_app"], activeforeground=t_p["text_main"], font=("Segoe UI", 11)).pack(anchor="w", pady=2)
        tk.Radiobutton(frame_metodos, text="💳 Transferencia", variable=metodo_var, value="Transferencia",
                       bg=t_p["bg_app"], fg=t_p["text_main"], selectcolor=t_p["bg_surface_alt"], activebackground=t_p["bg_app"], activeforeground=t_p["text_main"], font=("Segoe UI", 11)).pack(anchor="w", pady=2)
        tk.Radiobutton(frame_metodos, text="📝 Fiado (Crédito)", variable=metodo_var, value="Fiado",
                       bg=t_p["bg_app"], fg=t_p["text_main"], selectcolor=t_p["bg_surface_alt"], activebackground=t_p["bg_app"], activeforeground=t_p["text_main"], font=("Segoe UI", 11)).pack(anchor="w", pady=2)
        tk.Radiobutton(frame_metodos, text="🔀 Pago combinado / Pago mixto", variable=metodo_var, value="Mixto",
                       bg=t_p["bg_app"], fg=t_p["text_main"], selectcolor=t_p["bg_surface_alt"], activebackground=t_p["bg_app"], activeforeground=t_p["text_main"], font=("Segoe UI", 11)).pack(anchor="w", pady=2)

        frame_dinamico = tk.Frame(body_p, bg=t_p["bg_surface"], bd=1, relief="solid", padx=10, pady=10)
        frame_dinamico.pack(fill="both", expand=True, pady=10)

        # Efectivo widgets
        lbl_efectivo = tk.Label(frame_dinamico, text="💵 Efectivo recibido:", font=("Segoe UI", 11, "bold"), bg=t_p["bg_surface"], fg=t_p["text_main"])
        lbl_cambio = tk.Label(frame_dinamico, text="💰 Cambio: $ 0 COP", font=("Segoe UI", 12, "bold"), bg=t_p["bg_surface"], fg="#059669")

        def al_cambiar_efectivo(val_recibido):
            cambio = max(0, val_recibido - total_val)
            lbl_cambio.config(text=f"💰 Cambio: {formatear_cop(cambio)} COP")

        entry_efectivo = CurrencyEntry(
            frame_dinamico,
            initial_value=0,
            show_symbol=True,
            on_change=al_cambiar_efectivo,
            font=("Segoe UI", 13, "bold"),
            width=18,
            bg=t_p["input_bg"],
            fg=t_p["input_fg"],
            insertbackground=t_p["input_insert"],
            relief="solid",
            bd=1
        )
        entry_efectivo.bind("<Return>", lambda e: completar())

        # Fiado widgets & Card de Límites de Crédito
        lbl_fiado = tk.Label(frame_dinamico, text="Cliente Autorizado para Fiado (Servidor Central):", font=("Segoe UI", 10, "bold"), bg=t_p["bg_surface"], fg=t_p["text_main"])
        combo_clientes = ttk.Combobox(frame_dinamico, state="readonly", width=36, font=("Segoe UI", 10))

        card_credito = tk.Frame(frame_dinamico, bg=t_p["bg_card"], bd=1, relief="solid", padx=12, pady=8)
        lbl_cc_cli = tk.Label(card_credito, text="Cliente: —", font=("Segoe UI", 9, "bold"), bg=t_p["bg_card"], fg=t_p["text_main"])
        lbl_cc_cli.pack(anchor="w", pady=1)
        lbl_cc_limites = tk.Label(card_credito, text="Límite: $0 | Saldo actual: $0", font=("Segoe UI", 9), bg=t_p["bg_card"], fg=t_p["text_muted"])
        lbl_cc_limites.pack(anchor="w", pady=1)
        lbl_cc_cupo = tk.Label(card_credito, text="Cupo Disponible: $0", font=("Segoe UI", 10, "bold"), bg=t_p["bg_card"], fg=t_p["btn_success_bg"])
        lbl_cc_cupo.pack(anchor="w", pady=1)
        lbl_cc_alerta = tk.Label(card_credito, text="", font=("Segoe UI", 9, "bold"), bg=t_p["bg_card"], fg=t_p["btn_danger_bg"], wraplength=380, justify="left")
        lbl_cc_alerta.pack(anchor="w", pady=2)

        def al_seleccionar_cliente(event=None):
            sel = combo_clientes.get()
            if not sel:
                return
            cid_str = sel.split(" - ")[0].strip()
            c_info = clientes_fiado_map.get(cid_str)
            if not c_info:
                return

            self._exceso_credito_autorizado = False
            self.cliente_id_seleccionado = int(cid_str) if cid_str.isdigit() else None
            doc = str(c_info.get("documento") or "").strip()
            if doc:
                self.documento.set(doc)

            lim = float(c_info.get("limite_credito") or 0.0)
            saldo = float(c_info.get("saldo_pendiente") or 0.0)
            cupo = max(0.0, lim - saldo) if lim > 0 else float("inf")
            cupo_str = f"${cupo:,.0f} COP" if lim > 0 else "Sin Límite Asignado"

            lbl_cc_cli.config(text=f"👤 {c_info.get('nombre')} | Doc: {doc or '—'} | Tel: {c_info.get('telefono') or '—'}")
            lbl_cc_limites.config(text=f"Límite Total: ${lim:,.0f} COP | Saldo Pendiente: ${saldo:,.0f} COP")
            
            # Monto evaluado para crédito (total venta si es Fiado, o monto_fiado si es Mixto)
            monto_evaluar = total_val
            if metodo_var.get() == "Mixto" and 'entry_mix_fiado' in locals():
                try:
                    monto_evaluar = float(entry_mix_fiado.get_value())
                except Exception:
                    monto_evaluar = total_val

            lbl_cc_cupo.config(
                text=f"Cupo Disponible: {cupo_str}",
                fg=t_p["btn_success_bg"] if (lim == 0 or cupo >= monto_evaluar) else t_p["btn_danger_bg"],
            )

            if lim > 0 and (saldo + monto_evaluar > lim):
                exceso = (saldo + monto_evaluar) - lim
                lbl_cc_alerta.config(text=f"⚠️ VENTA SUPERA EL LÍMITE POR ${exceso:,.0f} COP", fg="#DC2626")
                btn_confirmar.config(text="⚠️ Autorizar y Confirmar")
            else:
                lbl_cc_alerta.config(text="✅ Cupo disponible para procesar la venta", fg="#059669")
                btn_confirmar.config(text="✅ Confirmar Venta")

        combo_clientes.bind("<<ComboboxSelected>>", al_seleccionar_cliente)

        # Widgets de Pago Mixto
        frame_mixto = tk.Frame(frame_dinamico, bg=t_p["bg_surface"])
        
        lbl_mix_info = tk.Label(frame_mixto, text=f"Distribución del Total a Pagar ({self.formato_peso(total_val)}):",
                                font=("Segoe UI", 10, "bold"), bg=t_p["bg_surface"], fg=t_p["text_main"])
        lbl_mix_info.pack(anchor="w", pady=(2, 6))

        f_mix_inputs = tk.Frame(frame_mixto, bg=t_p["bg_surface"])
        f_mix_inputs.pack(fill="x", pady=2)

        def _on_mix_change(val=None):
            try:
                ef = float(entry_mix_efectivo.get_value())
                if 'entry_mix_recibido' in locals():
                    try:
                        if float(entry_mix_recibido.get_value()) < ef:
                            entry_mix_recibido.set_value(ef)
                    except Exception:
                        pass
                tr = float(entry_mix_transf.get_value())
                fi = float(entry_mix_fiado.get_value())
                suma = round(ef + tr + fi, 2)
                lbl_mix_sum.config(text=f"Cubierto: ${suma:,.0f} COP de ${total_val:,.0f} COP")

                if abs(suma - total_val) < 0.01:
                    lbl_mix_status.config(text="✅ Total cubierto al 100%", fg="#059669")
                    btn_confirmar.config(text="✅ Confirmar Venta")
                elif suma < total_val:
                    dif = total_val - suma
                    lbl_mix_status.config(text=f"⚠️ Faltan ${dif:,.0f} COP por distribuir", fg="#DC2626")
                else:
                    dif = suma - total_val
                    lbl_mix_status.config(text=f"⚠️ Exceso de ${dif:,.0f} COP", fg="#DC2626")

                if fi > 0:
                    lbl_fiado.pack(in_=frame_mixto, pady=(6, 2))
                    combo_clientes.pack(in_=frame_mixto, pady=(2, 4))
                    card_credito.pack(in_=frame_mixto, fill="x", pady=4)
                    _cargar_clientes_fiado()
                    al_seleccionar_cliente()
                else:
                    lbl_fiado.pack_forget()
                    combo_clientes.pack_forget()
                    card_credito.pack_forget()
            except Exception:
                pass

        # Fila Efectivo
        tk.Label(f_mix_inputs, text="💵 Efectivo:", font=("Segoe UI", 9, "bold"), bg=t_p["bg_surface"], fg=t_p["text_main"]).grid(row=0, column=0, sticky="w", pady=3)
        entry_mix_efectivo = CurrencyEntry(
            f_mix_inputs, initial_value=0, show_symbol=True, on_change=_on_mix_change,
            font=("Segoe UI", 10, "bold"), width=14, bg=t_p["input_bg"], fg=t_p["input_fg"],
            insertbackground=t_p["input_insert"], relief="solid", bd=1
        )
        entry_mix_efectivo.grid(row=0, column=1, sticky="w", padx=(10, 0), pady=3)

        tk.Label(f_mix_inputs, text="Recibido:", font=("Segoe UI", 8, "bold"), bg=t_p["bg_surface"], fg=t_p["text_secondary"]).grid(row=0, column=2, sticky="w", padx=(10, 0), pady=3)
        entry_mix_recibido = CurrencyEntry(
            f_mix_inputs, initial_value=0, show_symbol=True,
            font=("Segoe UI", 10, "bold"), width=14, bg=t_p["input_bg"], fg=t_p["input_fg"],
            insertbackground=t_p["input_insert"], relief="solid", bd=1
        )
        entry_mix_recibido.grid(row=0, column=3, sticky="w", padx=(6, 0), pady=3)

        # Fila Transferencia
        tk.Label(f_mix_inputs, text="💳 Transferencia:", font=("Segoe UI", 9, "bold"), bg=t_p["bg_surface"], fg=t_p["text_main"]).grid(row=1, column=0, sticky="w", pady=3)
        entry_mix_transf = CurrencyEntry(
            f_mix_inputs, initial_value=0, show_symbol=True, on_change=_on_mix_change,
            font=("Segoe UI", 10, "bold"), width=16, bg=t_p["input_bg"], fg=t_p["input_fg"],
            insertbackground=t_p["input_insert"], relief="solid", bd=1
        )
        entry_mix_transf.grid(row=1, column=1, sticky="w", padx=(10, 0), pady=3)

        # Fila Fiado
        tk.Label(f_mix_inputs, text="📝 Fiado (Crédito):", font=("Segoe UI", 9, "bold"), bg=t_p["bg_surface"], fg=t_p["text_main"]).grid(row=2, column=0, sticky="w", pady=3)
        entry_mix_fiado = CurrencyEntry(
            f_mix_inputs, initial_value=0, show_symbol=True, on_change=_on_mix_change,
            font=("Segoe UI", 10, "bold"), width=16, bg=t_p["input_bg"], fg=t_p["input_fg"],
            insertbackground=t_p["input_insert"], relief="solid", bd=1
        )
        entry_mix_fiado.grid(row=2, column=1, sticky="w", padx=(10, 0), pady=3)

        lbl_mix_sum = tk.Label(frame_mixto, text=f"Cubierto: $0 COP de ${total_val:,.0f} COP", font=("Segoe UI", 10, "bold"), bg=t_p["bg_surface"], fg=t_p["text_main"])
        lbl_mix_sum.pack(anchor="w", pady=(4, 2))

        lbl_mix_status = tk.Label(frame_mixto, text=f"⚠️ Faltan ${total_val:,.0f} COP por distribuir", font=("Segoe UI", 10, "bold"), bg=t_p["bg_surface"], fg="#DC2626")
        lbl_mix_status.pack(anchor="w", pady=(0, 4))

        def _cargar_clientes_fiado():
            if clientes_fiado_map:
                return
            valores_fiado = []
            doc_previo = self.documento.get().strip()
            idx_preseleccion = 0

            # Consultar Servidor Central (/clientes)
            try:
                resp = api.get("/clientes") if api else None
                if resp and resp.status_code == 200:
                    clientes_api = resp.json()
                    for c in clientes_api:
                        est = str(c.get("estado", "Activo") or "Activo").lower()
                        permite = c.get("permite_fiado") in (True, 1, "1", "true", "True", "t", "T")
                        if est != "inactivo" and permite:
                            cid = str(c.get("id"))
                            doc = str(c.get("documento") or c.get("cedula") or "").strip()
                            nom = str(c.get("nombre") or "").strip()
                            lim = float(c.get("limite_credito") or 0.0)
                            sal = float(c.get("deuda_total") or c.get("saldo_pendiente") or 0.0)
                            tel = str(c.get("telefono") or "").strip()
                            clientes_fiado_map[cid] = {
                                "id": cid,
                                "nombre": nom,
                                "documento": doc,
                                "limite_credito": lim,
                                "saldo_pendiente": sal,
                                "telefono": tel,
                                "permite_fiado": permite,
                            }
                            etiqueta = f"{cid} - {nom} ({doc or 'Sin Doc'})"
                            if (doc_previo and doc == doc_previo) or (
                                self.cliente_id_seleccionado and str(self.cliente_id_seleccionado) == cid
                            ):
                                idx_preseleccion = len(valores_fiado)
                            valores_fiado.append(etiqueta)
            except Exception as e_api:
                print(f"Error consultando clientes Fiado en servidor central: {e_api}")

            if not valores_fiado:
                try:
                    from interface.database_manager import conectar_db
                    c_loc = conectar_db()
                    cur_loc = c_loc.cursor()
                    cur_loc.execute("SELECT id, cedula, nombre, limite_credito, saldo_pendiente, telefono FROM clientes WHERE permite_fiado = 1 AND estado != 'Inactivo'")
                    for r in cur_loc.fetchall():
                        cid = str(r[0])
                        doc = str(r[1] or "")
                        nom = str(r[2] or "")
                        lim = float(r[3] or 0.0)
                        sal = float(r[4] or 0.0)
                        tel = str(r[5] or "")
                        clientes_fiado_map[cid] = {"id": cid, "nombre": nom, "documento": doc, "limite_credito": lim, "saldo_pendiente": sal, "telefono": tel, "permite_fiado": True}
                        valores_fiado.append(f"{cid} - {nom} ({doc or 'Sin Doc'})")
                    c_loc.close()
                except Exception:
                    pass

            combo_clientes["values"] = valores_fiado
            if valores_fiado:
                combo_clientes.current(idx_preseleccion)
                al_seleccionar_cliente()
            else:
                lbl_cc_cli.config(text="No hay clientes habilitados para fiado.")
                lbl_cc_limites.config(text="Cree o autorice clientes con crédito en el módulo Clientes y Fiado.")
                lbl_cc_cupo.config(text="")
                lbl_cc_alerta.config(text="")

        def actualizar_vista(*args):
            if getattr(self, "_registrando_venta", False):
                return
            for w in frame_dinamico.winfo_children():
                w.pack_forget()

            metodo = metodo_var.get()
            btn_confirmar.config(text="✅ Confirmar Venta")
            if metodo == "Efectivo":
                lbl_efectivo.pack(pady=(4, 2))
                entry_efectivo.pack(pady=4)
                lbl_cambio.pack(pady=(4, 2))
                entry_efectivo.focus()
            elif metodo == "Fiado":
                lbl_fiado.pack(in_=frame_dinamico, pady=(4, 2))
                combo_clientes.pack(in_=frame_dinamico, pady=(2, 6))
                card_credito.pack(in_=frame_dinamico, fill="x", pady=6)
                _cargar_clientes_fiado()
                al_seleccionar_cliente()
            elif metodo == "Transferencia":
                tk.Label(
                    frame_dinamico,
                    text="📱 Pago inmediato por Transferencia\n(Nequi, Daviplata, Bancolombia)",
                    font=("Segoe UI", 10, "italic"),
                    bg="#FFE4E1",
                    fg="#2D3436",
                ).pack(pady=15)
            elif metodo == "Mixto":
                frame_mixto.pack(fill="both", expand=True)
                entry_mix_efectivo.set_value(total_val)
                entry_mix_transf.set_value(0)
                entry_mix_fiado.set_value(0)
                _on_mix_change()

        metodo_var.trace_add("write", actualizar_vista)
        actualizar_vista()
        ventana.bind("<Escape>", lambda e: _cerrar_pago())
        ventana.protocol("WM_DELETE_WINDOW", _cerrar_pago)

    def autorizar_exceso_credito_admin(self, parent, cliente_nombre, lim, saldo, total_val, exceso) -> bool:
        """
        Permite validar excepciones de crédito cuando una venta fiada supera el cupo asignado
        autenticando contra el Servidor Central (`/auth/login`) sin sobrescribir la sesión activa.
        """
        es_admin_actual = getattr(self, "es_admin", False) or (getattr(self, "rol", "") or "").lower() in ("administrador", "admin", "gerente")
        if es_admin_actual:
            autorizado = messagebox.askyesno(
                "⚠️ Límite de Crédito Excedido — Autorización Administrador",
                f"El cliente '{cliente_nombre}' ha excedido su límite de crédito:\n\n"
                f"• Límite total asignado: ${lim:,.0f} COP\n"
                f"• Saldo pendiente actual: ${saldo:,.0f} COP\n"
                f"• Valor de esta venta: ${total_val:,.0f} COP\n"
                f"• Nuevo saldo proyectado: ${saldo + total_val:,.0f} COP\n"
                f"• Exceso sobre el límite: ${exceso:,.0f} COP\n\n"
                f"Como Administrador del sistema, ¿desea autorizar excepcionalmente esta venta a crédito?",
                parent=parent,
            )
            if autorizado:
                self._exceso_credito_autorizado = True
            return bool(autorizado)

        from tkinter import simpledialog
        usuario_adm = simpledialog.askstring(
            "Autorización Administrador Requerida",
            f"⚠️ La venta supera el cupo de crédito por ${exceso:,.0f} COP.\n\n"
            f"Ingrese el usuario Administrador del servidor central:",
            initialvalue="admin",
            parent=parent,
        )
        if not usuario_adm:
            return False
        pwd = simpledialog.askstring(
            "Autorización Administrador Requerida",
            f"Ingrese la contraseña del Administrador '{usuario_adm.strip()}':",
            show="*",
            parent=parent,
        )
        if not pwd:
            return False
        try:
            resp_auth = httpx.post(
                f"{api.base_url}/auth/login",
                data={"username": usuario_adm.strip(), "password": pwd},
                timeout=6.0,
            )
            if resp_auth.status_code == 200:
                datos_auth = resp_auth.json()
                rol_auth = str((datos_auth.get("usuario") or {}).get("rol") or "").strip().lower()
                if rol_auth in ("administrador", "admin", "gerente"):
                    self._exceso_credito_autorizado = True
                    messagebox.showinfo("Autorizado", "Excepción de crédito autorizada en el servidor central.", parent=parent)
                    return True
                messagebox.showerror("Autorización Denegada", "El usuario ingresado no posee rol de Administrador.", parent=parent)
                return False
        except Exception as e:
            messagebox.showerror("Error de Red", f"No se pudo verificar credenciales con el servidor central:\n{e}", parent=parent)
            return False
        messagebox.showerror("Autorización Denegada", "Credenciales de Administrador incorrectas.", parent=parent)
        return False

    def _abrir_dialogo_recibo(self, parent, recibido, total, metodo_pago, id_cliente):
        """Confirma impresión y muestra el comprobante completo (con logo, 58mm/80mm/A4 y PDF) antes del registro."""
        try:
            from receipt_manager import mostrar_dialogo_factura
        except ImportError:
            from interface.receipt_manager import mostrar_dialogo_factura

        business_mgr.recargar()
        items_preview = []
        for item_id in self.tabla.get_children():
            codigo = self.tabla.item(item_id, "text")
            valores = self.tabla.item(item_id, "values")
            precio_u = self.limpiar_precio(valores[1])
            cant = int(float(valores[2]))
            items_preview.append({
                "codigo": str(codigo),
                "nombre": str(valores[0]),
                "cantidad": cant,
                "unidad": "Und",
                "precio_unitario": precio_u,
                "descuento": 0.0,
                "subtotal": precio_u * cant,
            })

        cliente_txt = self.documento.get().strip() or "Consumidor Final"
        vendedor_txt = self.user_nombre or self.rol or "Usuario"
        es_fiado = str(metodo_pago).lower() in ("fiado", "crédito", "credito")

        datos_preview = {
            "factura": self.factura_num,
            "fecha": datetime.now().strftime("%Y-%m-%d"),
            "hora": datetime.now().strftime("%H:%M:%S"),
            "cliente": cliente_txt,
            "vendedor": vendedor_txt,
            "items": items_preview,
            "total": float(total),
            "metodo_pago": metodo_pago,
            "recibido": float(recibido),
            "cambio": max(0.0, float(recibido) - float(total)) if not es_fiado else 0.0,
            "saldo_pendiente": float(total) if es_fiado else 0.0,
            "snapshot_negocio": business_mgr.obtener_snapshot_factura(),
        }

        def al_confirmar(imprimir=False, formato_seleccionado=None, dialog_ref=None, on_error_restore=None):
            self.procesar_venta_completa(
                recibido,
                total,
                metodo_pago,
                id_cliente=id_cliente,
                imprimir_recibo=imprimir,
                formato_impresion=formato_seleccionado,
                dialogo_pago=parent,
                dialogo_recibo=dialog_ref,
                on_error_restore=on_error_restore,
            )

        mostrar_dialogo_factura(
            parent,
            datos_preview,
            modo_confirmacion_venta=True,
            on_confirmar_venta=al_confirmar,
        )

    def _mostrar_vista_previa_recibo(self, parent):
        """Compatibilidad para llamadas antiguas al botón de vista previa."""
        self._abrir_dialogo_recibo(parent, self.total_general.get(), self.total_general.get(), "Efectivo", None)

    def procesar_venta_completa(
        self,
        recibido,
        total,
        metodo_pago="Efectivo",
        id_cliente=None,
        imprimir_recibo=False,
        formato_impresion=None,
        nombre_cliente_display=None,
        dialogo_pago=None,
        dialogo_recibo=None,
        botones_modal=None,
        boton_principal_modal=None,
        texto_original_modal="Confirmar Venta",
        on_error_restore=None,
        ejecutar_sincrono=False,
        pagos=None,
    ):
        """
        Procesa la venta exclusivamente contra la API Central de forma asíncrona, no bloqueante e idempotente.
        - Deshabilita inmediatamente el botón y muestra 'Registrando venta...'
        - Impide dobles clics y envíos duplicados mediante bloqueo en memoria + `idempotency_key` único
        - Recupera automáticamente la venta mediante `/ventas/por-idempotencia/{key}` ante micro-cortes de red
        - Nunca registra copias paralelas ni falsos positivos en SQLite local
        """
        if getattr(self, "_registrando_venta", False):
            return None
        if not self.verificar_caja_abierta("registrar o procesar la venta"):
            if callable(on_error_restore):
                on_error_restore()
            return None

        parent_err = (
            dialogo_recibo
            if (dialogo_recibo is not None and getattr(dialogo_recibo, "winfo_exists", lambda: False)())
            else (
                dialogo_pago
                if (dialogo_pago is not None and getattr(dialogo_pago, "winfo_exists", lambda: False)())
                else self.ventana
            )
        )

        try:
            business_mgr.recargar()
            snapshot_actual = business_mgr.obtener_snapshot_factura()
            detalles_payload = []

            for i in self.tabla.get_children():
                codigo = self.tabla.item(i, "text")
                valores = self.tabla.item(i, "values")
                nombre = valores[0]
                precio_limpio = self.limpiar_precio(valores[1])
                c_raw = float(valores[2])
                cantidad = int(c_raw) if c_raw.is_integer() else round(c_raw, 3)
                subtotal = round(precio_limpio * cantidad, 2)

                tipo_item = "Producto"
                item_id = None
                costo = 0.0
                precio_catalogo = precio_limpio
                prov_id = None

                catalogo_busqueda = list(self.productos_inventario) + list(getattr(self, "_servicios_operarios_extra_cache", {}).values())
                for p in catalogo_busqueda:
                    cod_p = str(p[0]).strip()
                    cod_c = str(codigo).strip()
                    nom_p = str(p[1]).strip().lower()
                    nom_c = str(nombre).strip().lower()
                    if cod_p.lower() == cod_c.lower() or cod_p.zfill(5) == cod_c.zfill(5) or (nom_p and nom_p == nom_c):
                        tipo_item = "Servicio" if p[4] == "Servicio" else "Producto"
                        item_id = p[6]
                        costo = p[7]
                        precio_catalogo = float(p[3]) if p[3] is not None else precio_limpio
                        prov_id = p[5]
                        if tipo_item == "Servicio" and prov_id and (costo is None or float(costo or 0) <= 0):
                            costo = precio_limpio
                        break

                if not prov_id:
                    try:
                        from interface.database_manager import conectar_db
                        conn_chk = conectar_db()
                        c_chk = conn_chk.cursor()
                        c_chk.execute("SELECT proveedor_id, costo FROM productos WHERE codigo = ? OR LOWER(nombre) = LOWER(?)", (str(codigo), str(nombre)))
                        r_chk = c_chk.fetchone()
                        if r_chk and r_chk[0]:
                            prov_id = int(r_chk[0])
                            if costo is None or float(costo or 0) <= 0:
                                costo = float(r_chk[1] or 0.0)
                        conn_chk.close()
                    except Exception:
                        pass

                if not item_id and not getattr(self, "orden_id_activa", None):
                    if callable(on_error_restore):
                        on_error_restore()
                    messagebox.showerror(
                        "Error",
                        f"No se pudo identificar en el catálogo central el producto o servicio con código '{codigo}'.",
                        parent=parent_err,
                    )
                    return None

                detalles_payload.append({
                    "tipo_item": tipo_item,
                    "item_id": item_id,
                    "item_codigo": str(codigo),
                    "item_nombre": nombre,
                    "precio_original": precio_catalogo,
                    "precio_vendido": precio_limpio,
                    "cantidad": cantidad,
                    "descuento": 0.0,
                    "subtotal": subtotal,
                    "costo_unitario": costo,
                    "proveedor_id": prov_id,
                })

            if not detalles_payload and not getattr(self, "orden_id_activa", None):
                if callable(on_error_restore):
                    on_error_restore()
                messagebox.showwarning("Carrito Vacío", "Agregue al menos un artículo antes de registrar la venta.", parent=parent_err)
                return None

            doc_cli = self.documento.get().strip()
            # NUNCA convertir la cédula/documento en `cliente_id`: usar únicamente el ID real de la tabla `clientes`
            cliente_id_val = None
            if id_cliente is not None and str(id_cliente).strip().isdigit():
                cliente_id_val = int(str(id_cliente).strip())
            elif getattr(self, "cliente_id_seleccionado", None) and str(self.cliente_id_seleccionado).strip().isdigit():
                cliente_id_val = int(str(self.cliente_id_seleccionado).strip())

            if str(metodo_pago) == "Fiado" and not cliente_id_val and (not doc_cli or doc_cli == "Consumidor Final"):
                if callable(on_error_restore):
                    on_error_restore()
                messagebox.showerror(
                    "Cliente Requerido",
                    "Para registrar una venta FIADA debe seleccionar un cliente válido del servidor central.",
                    parent=parent_err,
                )
                return None

            if str(metodo_pago) == "Fiado":
                recibido_payload = 0.0
                cambio_payload = 0.0
            elif str(metodo_pago) == "Mixto":
                ef_pago = next((p for p in (pagos or []) if str(p.get("metodo", "")).strip().lower() in ("efectivo", "cash")), None)
                if ef_pago:
                    rec_ef_val = float(ef_pago.get("recibido", ef_pago.get("monto", 0.0)) or 0.0)
                    mon_ef_val = float(ef_pago.get("monto", 0.0) or 0.0)
                    recibido_payload = rec_ef_val
                    cambio_payload = max(0.0, rec_ef_val - mon_ef_val)
                else:
                    recibido_payload = float(total)
                    cambio_payload = 0.0
            else:
                recibido_payload = float(recibido)
                cambio_payload = max(0.0, float(recibido) - float(total))
            orden_id_actual = getattr(self, "orden_id_activa", None)
            detalles_adicionales_orden = []
            if orden_id_actual:
                detalles_adicionales_orden, orig_faltantes = calcular_detalles_adicionales_orden(
                    detalles_payload,
                    getattr(self, "_orden_detalles_originales", []),
                )
                if orig_faltantes:
                    if callable(on_error_restore):
                        on_error_restore()
                    messagebox.showwarning(
                        "Trabajo del Operario Requerido",
                        "No debes eliminar los servicios originales enviados por el operario.\n\n"
                        "Si deseas complementar la orden, agrega los productos o servicios adicionales junto a los ítems originales.",
                        parent=parent_err,
                    )
                    return None
                for det_add in detalles_adicionales_orden:
                    if not det_add.get("item_id"):
                        if callable(on_error_restore):
                            on_error_restore()
                        messagebox.showerror(
                            "Artículo no identificado",
                            f"No se pudo identificar en el catálogo central el artículo adicional '{det_add.get('item_nombre') or det_add.get('item_codigo')}'.",
                            parent=parent_err,
                        )
                        return None

            autorizado_exceso = bool(getattr(self, "_exceso_credito_autorizado", False))
            operario_nombre = getattr(self, "user_login", None) or getattr(self, "user_nombre", None) or getattr(self, "rol", None) or "Administrador"

            fingerprint = self._calcular_fingerprint_carrito(metodo_pago, total, cliente_id_val, doc_cli)
            idem_key = self._obtener_idempotency_key_venta(fingerprint)

            # Bloqueo inmediato de interfaz y feedback visual 'Registrando venta...'
            self._registrando_venta = True
            _op_crit_vta = f"venta_{idem_key}"
            try:
                from session_manager import session_mgr as _sm_vta
            except ImportError:
                from interface.session_manager import session_mgr as _sm_vta
            try:
                from interface.diagnostico_estabilidad import monitor_estabilidad as _mon_vta
            except ImportError:
                from diagnostico_estabilidad import monitor_estabilidad as _mon_vta  # type: ignore
            _sm_vta.registrar_operacion_critica(_op_crit_vta)
            _mon_vta_id = _mon_vta.iniciar_operacion("Ventas", "registrar_venta", f"total={total}")
            try:
                if hasattr(self, "btn_accion_principal") and self.btn_accion_principal and self.btn_accion_principal.winfo_exists():
                    self.btn_accion_principal.config(state="disabled", text="⏳ Registrando venta...")
                for b in botones_modal or []:
                    if b is not None and b.winfo_exists():
                        b.config(state="disabled")
                if boton_principal_modal is not None and boton_principal_modal.winfo_exists():
                    boton_principal_modal.config(state="disabled", text="⏳ Registrando venta...")
                self.ventana.update_idletasks()
            except Exception:
                pass

            def _restaurar_ui_error():
                _sm_vta.finalizar_operacion_critica(_op_crit_vta)
                _mon_vta.finalizar_operacion(_mon_vta_id, ok=False)
                self._registrando_venta = False
                self._restaurar_boton_principal_pos()
                try:
                    for b in botones_modal or []:
                        if b is not None and b.winfo_exists():
                            b.config(state="normal")
                    if boton_principal_modal is not None and boton_principal_modal.winfo_exists():
                        boton_principal_modal.config(state="normal", text=texto_original_modal)
                except Exception:
                    pass
                if callable(on_error_restore):
                    try:
                        on_error_restore()
                    except Exception:
                        pass

            def _ejecutar_peticion_http():
                term_id = api.sincronizar_terminal_id() or api.terminal_id or 1
                pagos_a_enviar = pagos if (pagos and len(pagos) > 0) else [
                    {
                        "metodo": metodo_pago,
                        "monto": total,
                        "recibido": recibido_payload,
                        "cambio": cambio_payload,
                    }
                ]
                if orden_id_actual:
                    cobro_payload = {
                        "idempotency_key": idem_key,
                        "pagos": pagos_a_enviar,
                        "detalles_adicionales": detalles_adicionales_orden,
                        "terminal_id": term_id,
                        "cliente_id": cliente_id_val,
                        "cliente_documento": doc_cli if doc_cli else None,
                        "autorizado_exceso_credito": autorizado_exceso,
                        "snapshot_negocio": snapshot_actual,
                    }
                    resp_http = api.post(f"/ventas/{orden_id_actual}/autorizar-pago", json=cobro_payload, timeout=12.0)
                else:
                    payload = {
                        "idempotency_key": idem_key,
                        "cliente_id": cliente_id_val,
                        "cliente_documento": doc_cli if doc_cli else None,
                        "terminal_id": term_id,
                        "subtotal": total,
                        "descuento": 0.0,
                        "total": total,
                        "pagos": pagos_a_enviar,
                        "detalles": detalles_payload,
                        "autorizado_exceso_credito": autorizado_exceso,
                        "snapshot_negocio": snapshot_actual,
                    }
                    if getattr(self, "fecha_operacion_atrasada", None):
                        payload["fecha"] = self.fecha_operacion_atrasada
                        payload["hora"] = getattr(self, "hora_operacion_atrasada", None) or "12:00:00"
                        payload["es_venta_atrasada"] = True
                        payload["motivo_modificacion_fecha"] = getattr(self, "motivo_venta_atrasada", None) or "Venta atrasada manual"
                    resp_http = api.post("/ventas", json=payload, timeout=12.0)

                # Recuperación segura ante desconexión o timeout después de haber enviado la solicitud
                if getattr(resp_http, "is_network_error", False):
                    time.sleep(0.8)
                    if api.esta_disponible(forzar=True):
                        resp_verif = api.get(f"/ventas/por-idempotencia/{idem_key}", timeout=6.0)
                        if resp_verif.status_code == 200:
                            return resp_verif
                return resp_http

            def _finalizar_en_ui(resp, exc_bg=None):
                _sm_vta.finalizar_operacion_critica(_op_crit_vta)
                _mon_vta.finalizar_operacion(
                    _mon_vta_id,
                    ok=(exc_bg is None and resp is not None and resp.status_code in (200, 201)),
                    detalle=str(exc_bg) if exc_bg is not None else "",
                )
                if exc_bg is not None:
                    _restaurar_ui_error()
                    registrar_evento_tecnico(
                        modulo="ventas.registro",
                        operacion="_finalizar_en_ui",
                        mensaje=str(exc_bg),
                        error=exc_bg,
                    )
                    msg_claro = formatear_error_venta_usuario(exc_bg)
                    messagebox.showerror(
                        "No se pudo completar la venta",
                        f"{msg_claro}\n\nLa venta no se registró. Intenta nuevamente.",
                        parent=parent_err,
                        contexto="ventas.registro",
                    )
                    return None

                if resp is not None and resp.status_code in (200, 201):
                    venta_respuesta = resp.json()
                    id_central = venta_respuesta.get("id")
                    numero_factura = venta_respuesta.get("numero") or self.factura_num
                    doc_final = venta_respuesta.get("cliente_documento") or doc_cli or "Consumidor Final"
                    cli_nombre_final = (
                        venta_respuesta.get("cliente_nombre")
                        or nombre_cliente_display
                        or doc_final
                    )

                    # Cerrar modales de confirmación/pago primero
                    for dlg_w in (dialogo_recibo, dialogo_pago):
                        if dlg_w is not None:
                            try:
                                if dlg_w.winfo_exists():
                                    dlg_w.destroy()
                            except Exception:
                                pass

                    self._dialogo_pago_activo = False
                    self._registrando_venta = False
                    self._venta_idempotency_key = None
                    self._venta_fingerprint = None
                    self._exceso_credito_autorizado = False
                    self.cliente_id_seleccionado = None
                    self._restaurar_boton_principal_pos()

                    materiales_a_descontar = list(getattr(self, "materiales_cargados", []))

                    if orden_id_actual:
                        self.cancelar_orden_activa()
                    else:
                        self.limpiar_formulario()

                    # Descuento atómico de materiales asociados a la venta
                    if materiales_a_descontar:
                        try:
                            try:
                                from materiales_manager import descontar_materiales_venta
                            except ImportError:
                                from interface.materiales_manager import descontar_materiales_venta
                            descontar_materiales_venta(
                                venta_id=id_central,
                                numero_factura=numero_factura,
                                usuario_operario=operario_nombre,
                                items_materiales=materiales_a_descontar,
                                observaciones="Consumo directo en venta POS"
                            )
                        except Exception as e_mat_desc:
                            print(f"Aviso descontando materiales en venta #{id_central}: {e_mat_desc}")

                    operario_nombre_venta = str(venta_respuesta.get("operario_nombre") or operario_nombre)
                    detalles_sqlite = venta_respuesta.get("detalles") or detalles_payload

                    # Persistencia local en SQLite para Registro de Ventas, auditoría permanente y modo offline
                    try:
                        guardar_venta_sqlite(
                            doc_cliente=doc_final,
                            total=total,
                            metodo_pago=metodo_pago,
                            detalles=detalles_sqlite,
                            operario_nombre=operario_nombre_venta,
                            cliente_id=cliente_id_val,
                            recibido=recibido_payload,
                            cambio=cambio_payload,
                            numero_factura=numero_factura,
                            snapshot_negocio=snapshot_actual,
                            pagos=pagos,
                            fecha=getattr(self, "fecha_operacion_atrasada", None),
                            hora=getattr(self, "hora_operacion_atrasada", None),
                            es_venta_atrasada=bool(getattr(self, "fecha_operacion_atrasada", None)),
                            motivo_modificacion_fecha=getattr(self, "motivo_venta_atrasada", None),
                        )
                    except Exception as e_sq:
                        print(f"Aviso en persistencia local SQLite de venta #{id_central}: {e_sq}")

                    # Actualizar catálogo, existencias, caja e indicadores desde el servidor central
                    self.productos_inventario = self.obtener_productos()
                    self.actualizar_catalogo_live()
                    self.actualizar_estado_caja()
                    self.actualizar_indicadores_empleado_pos()
                    if getattr(self, "puede_procesar_venta", False):
                        self.actualizar_ventas_operarios()

                    msg_asistencia = self.confirmar_asistencia_y_recaudo_vendedor(
                        operario_nombre_venta,
                        total,
                        detalles_sqlite,
                        id_venta=id_central,
                        metodo_pago=metodo_pago,
                        usuario_id_srv=venta_respuesta.get("usuario_id"),
                    )

                    datos_venta = {
                        "id_venta": id_central,
                        "factura": numero_factura,
                        "fecha": venta_respuesta.get("fecha") or datetime.now().strftime("%Y-%m-%d"),
                        "hora": venta_respuesta.get("hora") or datetime.now().strftime("%H:%M:%S"),
                        "cliente": cli_nombre_final,
                        "cliente_documento": doc_final if doc_final != "Consumidor Final" else "",
                        "productos": [(d["item_nombre"], d["precio_vendido"], d["cantidad"]) for d in detalles_payload],
                        "items": detalles_payload,
                        "total": total,
                        "metodo_pago": metodo_pago,
                        "pagos": pagos,
                        "recibido": recibido_payload,
                        "cambio": cambio_payload,
                        "saldo_pendiente": round(
                            sum(
                                float(p.get("monto") or 0.0)
                                for p in (pagos or [])
                                if str(p.get("metodo") or "").strip().lower() == "fiado"
                            ),
                            2,
                        )
                        if pagos
                        else (float(total) if str(metodo_pago) == "Fiado" else 0.0),
                        "vendedor": operario_nombre,
                        "snapshot_negocio": snapshot_actual,
                    }

                    if self.printer_manager:
                        self.printer_manager.ultima_factura = datos_venta

                    if imprimir_recibo:
                        def _hilo_imprimir_directo(dv_copy=dict(datos_venta), fmt_copy=formato_impresion):
                            try:
                                try:
                                    from interface.receipt_manager import imprimir_factura_unificada
                                except ImportError:
                                    from receipt_manager import imprimir_factura_unificada
                                cfg_over = {"abrir_cajon": False}
                                if fmt_copy:
                                    cfg_over["formato_papel"] = fmt_copy
                                imp_ok, err_imp = imprimir_factura_unificada(dv_copy, config_override=cfg_over)
                                if not imp_ok and err_imp:
                                    registrar_evento_tecnico(
                                        modulo="ventas.impresora",
                                        operacion="imprimir_factura_directa",
                                        mensaje=str(err_imp),
                                        nivel="WARNING",
                                    )
                            except Exception as e_imp:
                                registrar_evento_tecnico(
                                    modulo="ventas.impresora",
                                    operacion="imprimir_factura_directa",
                                    mensaje=str(e_imp),
                                    error=e_imp,
                                    nivel="WARNING",
                                )

                        threading.Thread(target=_hilo_imprimir_directo, daemon=True, name="VmPOS-PrintTicket").start()
                        # Apertura automática y recordatorio de cambio tras impresión directa
                        self.ventana.after(60, lambda: self._procesar_fin_venta_gaveta_y_cambio(datos_venta))
                    else:
                        # Modal interactivo post-venta: ¿Deseas imprimir la factura de esta venta?
                        self.ventana.after(60, lambda: self._dialogo_confirmar_impresion(datos_venta, formato_papel=formato_impresion))

                    return venta_respuesta

                # Caso de error real del servidor o pérdida de red
                _restaurar_ui_error()
                status_code, raw_err = _extraer_error_respuesta_venta(resp)
                if status_code is None or status_code >= 500:
                    registrar_evento_tecnico(
                        modulo="ventas.registro",
                        operacion="registrar_venta_api",
                        mensaje=str(raw_err),
                        status_code=status_code,
                    )
                msg_claro = formatear_error_venta_usuario(raw_err, status_code=status_code)
                messagebox.showerror(
                    "No se pudo completar la venta",
                    f"{msg_claro}\n\nLa venta no se registró.",
                    parent=parent_err,
                    contexto="ventas.registro",
                )
                return None

            if ejecutar_sincrono:
                try:
                    r_sync = _ejecutar_peticion_http()
                    return _finalizar_en_ui(r_sync, None)
                except Exception as exc_s:
                    return _finalizar_en_ui(None, exc_s)

            def _worker():
                try:
                    r_bg = _ejecutar_peticion_http()
                    self._ui_dispatcher.publicar(lambda r=r_bg: _finalizar_en_ui(r, None))
                except Exception as exc_b:
                    _sm_vta.finalizar_operacion_critica(_op_crit_vta)
                    _mon_vta.finalizar_operacion(_mon_vta_id, ok=False, detalle=str(exc_b))
                    self._registrando_venta = False
                    self._ui_dispatcher.publicar(lambda _e=exc_b: _finalizar_en_ui(None, _e))

            threading.Thread(target=_worker, daemon=True, name="VmPOS-RegVenta").start()
            return None
        except Exception as e:
            self._registrando_venta = False
            self._restaurar_boton_principal_pos()
            if callable(on_error_restore):
                on_error_restore()
            registrar_evento_tecnico(
                modulo="ventas.registro",
                operacion="preparar_venta",
                mensaje=str(e),
                error=e,
            )
            msg_claro = formatear_error_venta_usuario(e)
            messagebox.showerror(
                "No se pudo completar la venta",
                f"{msg_claro}\n\nLa venta no se registró.",
                parent=parent_err,
                contexto="ventas.registro",
            )
            return None

    def _dialogo_confirmar_impresion(self, datos_venta, formato_papel=None):
        """
        Ventana emergente interactiva post-venta que pregunta de forma clara:
        '¿Deseas imprimir la factura de esta venta?'
        - Botón [ ✅ SÍ, IMPRIMIR ]: enfocado por defecto, activable con ENTER
        - Botón [ ❌ NO, GRACIAS ]: activable con ESC
        - La venta ya está 100% guardada y la gaveta abierta previamente si hubo efectivo
        - Evita doble apertura de gaveta al imprimir
        """
        dlg = tk.Toplevel(self.ventana)
        dlg.title("🖨️ ¿Imprimir Factura?")
        t_d = aplicar_tema(dlg)
        calcular_geometria_segura(dlg, 460, 270, 400, 230)
        dlg.configure(bg=t_d["bg_surface"])
        dlg.transient(self.ventana)
        dlg.grab_set()

        hdr = tk.Frame(dlg, bg=t_d["primary"], height=46)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        tk.Label(hdr, text="🖨️ CONFIRMACIÓN DE IMPRESIÓN", font=("Segoe UI", 11, "bold"), bg=t_d["primary"], fg="white").pack(pady=10)

        body = tk.Frame(dlg, bg=t_d["bg_surface"], padx=20, pady=16)
        body.pack(fill="both", expand=True)

        num_fac = datos_venta.get("numero_factura", "") or f"Venta #{datos_venta.get('id', '')}"
        tot_val = datos_venta.get("total", 0.0)
        metodo = datos_venta.get("metodo_pago", "")

        tk.Label(
            body,
            text="¿Deseas imprimir la factura de esta venta?",
            font=("Segoe UI", 12, "bold"),
            bg=t_d["bg_surface"],
            fg=t_d["text_main"],
            justify="center"
        ).pack(pady=(4, 6))

        tk.Label(
            body,
            text=f"🧾 {num_fac}   |   💳 {metodo}   |   💰 {self.formato_peso(tot_val)}",
            font=("Segoe UI", 10),
            bg=t_d["bg_surface"],
            fg=t_d["text_secondary"],
            justify="center"
        ).pack(pady=(0, 10))

        btn_box = tk.Frame(dlg, bg=t_d["bg_surface"], padx=20, pady=14)
        btn_box.pack(fill="x", side="bottom")

        def accion_imprimir(event=None):
            dlg.destroy()

            def _worker_imp(dv_copy=dict(datos_venta), fmt_copy=formato_papel):
                try:
                    try:
                        from interface.receipt_manager import imprimir_factura_unificada
                    except ImportError:
                        from receipt_manager import imprimir_factura_unificada
                    cfg_over = {"abrir_cajon": False}
                    if fmt_copy:
                        cfg_over["formato_papel"] = fmt_copy
                    imp_ok, err = imprimir_factura_unificada(dv_copy, config_override=cfg_over)
                    if not imp_ok and err:
                        registrar_evento_tecnico(
                            modulo="ventas.impresora",
                            operacion="imprimir_factura_pos_venta",
                            mensaje=str(err),
                            nivel="WARNING",
                        )

                        def _avisar_imp():
                            if self.ventana.winfo_exists():
                                messagebox.showwarning(
                                    "No encontramos la impresora",
                                    "La venta quedó guardada, pero no se pudo imprimir el comprobante.\n\n"
                                    "Verifica que la impresora esté encendida y correctamente conectada al equipo.",
                                    parent=self.ventana,
                                )

                        self._ui_dispatcher.publicar(_avisar_imp)
                except Exception as e_pr:
                    print(f"Aviso imprimiendo factura pos-venta: {e_pr}")

            threading.Thread(target=_worker_imp, daemon=True, name="VmPOS-PrintPost").start()
            # Apertura automática y modal dar cambio tras responder que SÍ
            self.ventana.after(40, lambda: self._procesar_fin_venta_gaveta_y_cambio(datos_venta))

        def accion_no_imprimir(event=None):
            dlg.destroy()
            # Apertura automática y modal dar cambio tras responder que NO
            self.ventana.after(40, lambda: self._procesar_fin_venta_gaveta_y_cambio(datos_venta))

        btn_no = crear_boton(
            btn_box,
            "❌ No, Gracias (Esc)",
            accion_no_imprimir,
            tipo="secondary",
            tam_fuente=10
        )
        btn_no.pack(side="left", padx=(0, 8), fill="x", expand=True)

        btn_si = crear_boton(
            btn_box,
            "✅ Sí, Imprimir (Enter)",
            accion_imprimir,
            tipo="success",
            tam_fuente=10,
            negrita=True
        )
        btn_si.pack(side="right", padx=(8, 0), fill="x", expand=True)

        dlg.bind("<Return>", lambda e: accion_imprimir())
        dlg.bind("<KP_Enter>", lambda e: accion_imprimir())
        dlg.bind("<Escape>", lambda e: accion_no_imprimir())
        dlg.protocol("WM_DELETE_WINDOW", accion_no_imprimir)

        btn_si.focus_set()

    def _procesar_fin_venta_gaveta_y_cambio(self, datos_venta):
        """
        Regla de finalización de venta POS:
        1. Evalúa si el método de pago incluye efectivo (Efectivo o Mixto).
        2. Si incluye efectivo:
           - Envía la señal de apertura física del cajón monedero automáticamente (SIN pedir PIN).
           - Muestra un popup modal centrado: '¡RECUERDA DAR CAMBIO!' solo si hay cambio a entregar (> 0).
           - Si el pago fue exacto o sin cambio, no muestra recordatorio incorrecto.
        3. Al cerrarse, enfoca inmediatamente la entrada del lector de código para la próxima venta.
        """
        if not datos_venta or not isinstance(datos_venta, dict):
            return

        id_venta_act = datos_venta.get("id_venta") or datos_venta.get("id") or datos_venta.get("factura")
        metodo = datos_venta.get("metodo_pago", "")
        pagos = datos_venta.get("pagos")

        incluye_efectivo = False
        try:
            try:
                from interface.receipt_manager import venta_incluye_efectivo, pulsar_apertura_cajon
            except ImportError:
                from receipt_manager import venta_incluye_efectivo, pulsar_apertura_cajon

            incluye_efectivo = venta_incluye_efectivo(metodo, pagos=pagos)
        except Exception as e_ev:
            print(f"Aviso evaluando efectivo para apertura: {e_ev}")
            incluye_efectivo = str(metodo).strip().lower() in ("efectivo", "cash")

        if not incluye_efectivo:
            try:
                self.entry_codigo.focus_set()
            except Exception:
                pass
            return

        # 1. Enviar pulso de apertura física de cajón monedero automáticamente (SIN pedir PIN)
        # Protección idempotente contra envíos duplicados en la misma venta
        if id_venta_act and getattr(self, "_ultimo_cajon_pulsado_id", None) != id_venta_act:
            self._ultimo_cajon_pulsado_id = id_venta_act
            try:
                threading.Thread(target=pulsar_apertura_cajon, daemon=True).start()
            except Exception as e_c:
                print(f"Aviso abriendo gaveta automática post-venta: {e_c}")

        # 2. Obtener datos reales de cambio y montos
        cambio_val = float(datos_venta.get("cambio", 0.0) or 0.0)
        recibido_val = float(datos_venta.get("recibido", 0.0) or 0.0)
        total_val = float(datos_venta.get("total", 0.0) or 0.0)

        # Si es pago mixto, calcular el cambio según el efectivo recibido y la porción en efectivo
        if str(metodo).strip().lower() in ("mixto", "combinado") and pagos:
            for p in pagos:
                if isinstance(p, dict):
                    m_p = str(p.get("metodo", p.get("metodo_pago", ""))).strip().lower()
                    if m_p in ("efectivo", "cash"):
                        rec_ef = float(p.get("recibido", 0.0) or 0.0)
                        mon_ef = float(p.get("monto", 0.0) or 0.0)
                        if rec_ef > mon_ef:
                            cambio_val = round(rec_ef - mon_ef, 2)
                            recibido_val = rec_ef
                            total_val = mon_ef

        # Si no existe cambio a entregar (cambio <= 0), no mostrar recordatorio incorrecto
        if cambio_val <= 0:
            try:
                self.entry_codigo.focus_set()
            except Exception:
                pass
            return

        # 3. Mostrar modal centrado "¡RECUERDA DAR CAMBIO!"
        dlg_cambio = tk.Toplevel(self.ventana)
        dlg_cambio.title("💵 ¡RECUERDA DAR CAMBIO!")
        t_c = aplicar_tema(dlg_cambio)
        calcular_geometria_segura(dlg_cambio, 480, 310, 420, 270)
        dlg_cambio.configure(bg=t_c["bg_app"])
        dlg_cambio.transient(self.ventana)

        # En Windows: forzar elevación y foco visible en primer plano
        dlg_cambio.lift()
        dlg_cambio.attributes("-topmost", True)
        dlg_cambio.after(120, lambda: dlg_cambio.attributes("-topmost", False) if dlg_cambio.winfo_exists() else None)
        dlg_cambio.grab_set()

        hdr = tk.Frame(dlg_cambio, bg="#059669", height=50)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        tk.Label(
            hdr,
            text="💵 ¡RECUERDA DAR CAMBIO!",
            font=("Segoe UI", 13, "bold"),
            bg="#059669",
            fg="white"
        ).pack(pady=12)

        body = tk.Frame(dlg_cambio, bg=t_c["bg_surface"], padx=20, pady=18, bd=1, relief="solid")
        body.pack(fill="both", expand=True, padx=14, pady=(10, 8))

        tk.Label(
            body,
            text="CAMBIO A ENTREGAR:",
            font=("Segoe UI", 11, "bold"),
            bg=t_c["bg_surface"],
            fg=t_c["text_secondary"]
        ).pack(pady=(4, 6))

        # Dígitos grandes legibles
        txt_cambio = f"$ {cambio_val:,.0f} COP"
        lbl_monto = tk.Label(
            body,
            text=txt_cambio,
            font=("Segoe UI", 26, "bold"),
            bg=t_c["bg_surface"],
            fg="#059669"
        )
        lbl_monto.pack(pady=(2, 10))

        # Información complementaria de la transacción
        if recibido_val > 0:
            tk.Label(
                body,
                text=f"Total Venta: {self.formato_peso(total_val)}   |   Recibido: {self.formato_peso(recibido_val)}",
                font=("Segoe UI", 10),
                bg=t_c["bg_surface"],
                fg=t_c["text_main"]
            ).pack(pady=(0, 4))

        btn_box = tk.Frame(dlg_cambio, bg=t_c["bg_app"], padx=14, pady=10)
        btn_box.pack(fill="x", side="bottom")

        def _cerrar_cambio(event=None):
            try:
                dlg_cambio.destroy()
            except Exception:
                pass
            try:
                self.entry_codigo.focus_set()
            except Exception:
                pass

        btn_ok = crear_boton(
            btn_box,
            "✅ Aceptar (Enter)",
            _cerrar_cambio,
            tipo="success",
            tam_fuente=11,
            negrita=True
        )
        btn_ok.pack(fill="x", ipady=4)

        dlg_cambio.bind("<Return>", _cerrar_cambio)
        dlg_cambio.bind("<KP_Enter>", _cerrar_cambio)
        dlg_cambio.bind("<Escape>", _cerrar_cambio)
        dlg_cambio.protocol("WM_DELETE_WINDOW", _cerrar_cambio)

        btn_ok.focus_set()

    def confirmar_asistencia_y_recaudo_vendedor(
        self,
        operario_nombre,
        total_venta,
        detalles_payload,
        id_venta=None,
        metodo_pago="Efectivo",
        usuario_id_srv=None,
    ):
        """
        Confirma la asistencia del vendedor al procesar una venta y verifica los devengos
        procesados por nomina_manager (sin duplicar si ya fueron generados en guardar_venta_sqlite).
        """
        hoy_str = datetime.now().strftime("%Y-%m-%d")
        resultado_msg = None
        
        try:
            try:
                from interface.nomina_manager import procesar_venta_nomina_y_comisiones
            except ImportError:
                from nomina_manager import procesar_venta_nomina_y_comisiones

            uid = (
                int(usuario_id_srv)
                if usuario_id_srv is not None and str(usuario_id_srv).isdigit()
                else (int(self.user_id) if getattr(self, 'user_id', None) and str(self.user_id).isdigit() else None)
            )
            # procesar_venta_nomina_y_comisiones es idempotente gracias a codigo_unico (SAL- y COM-)
            if id_venta:
                res_nom = procesar_venta_nomina_y_comisiones(
                    id_venta=id_venta,
                    operario_nombre=operario_nombre,
                    usuario_id=uid,
                    total_venta=total_venta,
                    metodo_pago=metodo_pago,
                    detalles_venta=detalles_payload,
                    fecha_venta=hoy_str
                )
            else:
                res_nom = {}

            uid_api_asist = (
                int(usuario_id_srv)
                if usuario_id_srv is not None and str(usuario_id_srv).isdigit()
                else (res_nom.get("usuario_id") or uid)
            )
            if uid_api_asist:
                try:
                    api.post("/nomina/asistencia", json={"usuario_id": uid_api_asist, "fecha": hoy_str, "estado": "Presente"})
                except Exception as e_api:
                    print("DEBUG: Sincronización API asistencia diferida:", e_api)

            partes_msg = []
            if res_nom.get("asistencia_confirmada") or res_nom.get("salario_generado", 0) > 0:
                sal_m = float(res_nom.get("salario_generado", 0.0))
                if sal_m > 0:
                    partes_msg.append(f"📅 ¡Asistencia confirmada! Salario diario generado: {self.formato_peso(sal_m)}")
                else:
                    partes_msg.append(f"📅 ¡Asistencia de hoy CONFIRMADA con esta venta!")
            if float(res_nom.get("comision_generada", 0.0)) > 0:
                com_m = float(res_nom.get("comision_generada", 0.0))
                partes_msg.append(f"💰 Comisión generada: {self.formato_peso(com_m)}")

            if partes_msg:
                resultado_msg = "\n".join(partes_msg)
        except Exception as e:
            print("Aviso al confirmar asistencia por venta:", e)
            
        return resultado_msg

    def limpiar_formulario(self):
        """Limpia el formulario para una nueva venta"""
        if getattr(self, "_registrando_venta", False):
            return
        self.documento.set("")
        self.codigo_entrada.set("")
        self.total_general.set(0.0)
        self.factura_num = datetime.now().strftime("%Y%m%d%H%M%S")
        self.orden_id_activa = None
        self.orden_numero_activa = None
        self._orden_activa_data = None
        self._orden_detalles_originales = []
        self._items_bloqueados_operario = set()
        self.orden_devuelta_id_activa = None
        self.orden_devuelta_data = None
        self._restaurar_boton_principal_pos()
        self.cliente_id_seleccionado = None
        self._exceso_credito_autorizado = False
        self._venta_idempotency_key = None
        self._venta_fingerprint = None
        self.materiales_cargados = []
        self._restablecer_fecha_hoy()
        if hasattr(self, 'banner_frame'):
            self.banner_frame.pack_forget()
        for item in self.tabla.get_children():
            self.tabla.delete(item)
        self.actualizar_total()
        self.lbl_factura.config(text=f"🧾 Factura: {self.factura_num}")
        if hasattr(self, 'var_turno_especial'):
            self.var_turno_especial.set(False)
        self.actualizar_estado_caja()
        self.actualizar_indicadores_empleado_pos()
        try:
            self.entry_codigo.focus_set()
        except Exception:
            pass

def iniciar_ventas(parent=None, user_id="", rol="", parent_pid="", usuario_nombre=""):
    """
    Punto de entrada in-process para el módulo de ventas de VmPOS.
    Permite abrir la ventana como Toplevel (sin relanzar login ni abrir subprocesos pesados)
    o como Tk independiente, soportando múltiples ventanas independientes de Ventas.
    """
    if parent:
        ventana = tk.Toplevel(parent)
    else:
        ventana = tk.Tk()

    app = App(ventana, user_id=user_id, rol=rol, parent_pid=parent_pid, usuario_nombre=usuario_nombre)

    try:
        num_win = session_mgr.registrar_ventana_ventas(ventana, app=app)
        if num_win > 1:
            titulo_act = ventana.title()
            if "Ventana #" not in titulo_act:
                ventana.title(f"{titulo_act} — Ventana #{num_win}")
    except Exception:
        pass

    def _limpiar_recursos_ventas():
        for t_attr in ("_timer_operarios", "_timer_hora_id", "_timer_devueltas", "_scanner_no_enter_timer"):
            t_id = getattr(app, t_attr, None)
            if t_id:
                try:
                    if ventana.winfo_exists():
                        ventana.after_cancel(t_id)
                except Exception:
                    pass
                setattr(app, t_attr, None)
        cat_inst = getattr(app, "ventana_catalogo_instancia", None)
        if cat_inst is not None and getattr(cat_inst, "_debounce_id", None):
            try:
                if getattr(cat_inst, "top", None) and cat_inst.top.winfo_exists():
                    cat_inst.top.after_cancel(cat_inst._debounce_id)
            except Exception:
                pass
            cat_inst._debounce_id = None
        try:
            if getattr(app, "_ui_dispatcher", None) is not None:
                app._ui_dispatcher.detener()
        except Exception:
            pass
        for pop_attr in ("ventana_catalogo_instancia", "ventana_operarios_instancia", "ventana_devueltas_instancia"):
            pop_obj = getattr(app, pop_attr, None)
            if pop_obj is not None and getattr(pop_obj, "top", None):
                try:
                    if pop_obj.top.winfo_exists():
                        pop_obj.top.destroy()
                except Exception:
                    pass

    def _al_cerrar():
        if getattr(app, "_registrando_venta", False):
            messagebox.showwarning(
                "Venta en curso",
                "Se está procesando una venta en este momento.\n\nEspera a que finalice antes de cerrar esta ventana.",
                parent=ventana,
            )
            return
        try:
            if hasattr(app, "tabla") and app.tabla and len(app.tabla.get_children()) > 0:
                if not messagebox.askyesno(
                    "Venta en curso",
                    "Tienes artículos en curso en esta ventana sin cobrar.\n\n¿Deseas cerrarla de todas formas?",
                    parent=ventana,
                ):
                    return
        except Exception:
            pass
        _limpiar_recursos_ventas()
        try:
            session_mgr.desregistrar_ventana_ventas(ventana)
        except Exception:
            pass
        try:
            if ventana.winfo_exists():
                ventana.destroy()
        except Exception:
            pass

    ventana.protocol("WM_DELETE_WINDOW", _al_cerrar)
    ventana.bind("<Destroy>", lambda e: _limpiar_recursos_ventas() if getattr(e, "widget", None) is ventana else None, add="+")

    if not parent:
        ventana.mainloop()
    return app

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description="Módulo de Ventas VmPOS")
    parser.add_argument("--user_id", default="")
    parser.add_argument("--rol", default="")
    parser.add_argument("--parent_pid", default="")
    parser.add_argument("--usuario", default="")
    if "-h" in sys.argv or "--help" in sys.argv:
        parser.print_help()
        sys.exit(0)
    args, _ = parser.parse_known_args()

    iniciar_ventas(user_id=args.user_id, rol=args.rol, parent_pid=args.parent_pid, usuario_nombre=args.usuario)
# Exportar alias VentaPOS para interoperabilidad completa
VentaPOS = App
