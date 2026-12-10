#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Archivo: database_manager.py
Manejador centralizado de la base de datos de VmPOS.
Reemplaza todas las definiciones locales de bases de datos para evitar inconsistencias.
"""

import sqlite3
import os
import sys
import logging

logger = logging.getLogger("vmpos.database_manager")

# Importar rutas de config.py
try:
    from interface.config import DB_VENTAS_PATH, DB_USUARIOS_PATH
except ImportError:
    try:
        from config import DB_VENTAS_PATH, DB_USUARIOS_PATH
    except ImportError:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from config import DB_VENTAS_PATH, DB_USUARIOS_PATH

def _safe_alter_column(cursor, sql: str, desc: str = ""):
    try:
        cursor.execute(sql)
    except sqlite3.OperationalError as e:
        msg = str(e).lower()
        if "duplicate column" in msg or "already exists" in msg:
            return
        logger.critical("Error fatal en migración DDL SQLite (%s): %s", desc or sql[:50], e)
        raise RuntimeError(f"Fallo crítico en migración DDL SQLite ({desc}): {e}") from e
    except Exception as e:
        logger.critical("Error DDL inesperado en SQLite (%s): %s", desc or sql[:50], e)
        raise RuntimeError(f"Error DDL inesperado en SQLite ({desc}): {e}") from e

def _safe_update(cursor, sql: str, desc: str = ""):
    try:
        cursor.execute(sql)
    except Exception as e:
        logger.critical("Error fatal en UPDATE de migración SQLite (%s): %s", desc or sql[:50], e)
        raise RuntimeError(f"Fallo crítico en UPDATE SQLite ({desc}): {e}") from e

def conectar_db(db_path=None, reintentos: int = 3):
    """
    Establece conexión optimizada y resiliente con la base de datos especificada.
    Configura WAL (Write-Ahead Logging), busy_timeout de 30s y sincronización NORMAL
    con reintentos automáticos para máxima estabilidad y prevención de bloqueos 'database is locked'.
    """
    import time
    if db_path is None:
        db_path = os.environ.get("VMPOS_DB_VENTAS") or DB_VENTAS_PATH

    ultimo_error = None
    for intento in range(max(1, reintentos)):
        conn = None
        try:
            conn = sqlite3.connect(db_path, timeout=30.0)
            # Optimizaciones de rendimiento de SQLite y alta concurrencia (busy_timeout primero)
            conn.execute("PRAGMA busy_timeout = 30000")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA foreign_keys = ON")
            return conn
        except sqlite3.OperationalError as e_op:
            ultimo_error = e_op
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            if "locked" in str(e_op).lower() and intento < reintentos - 1:
                time.sleep(0.05 * (intento + 1))
                continue
            logger.warning("Aviso operacional SQLite en %s (intento %s/%s): %s", db_path, intento + 1, reintentos, e_op)
        except Exception as e:
            ultimo_error = e
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            logger.error("Error conectando a la base de datos %s: %s", db_path, e)
            break

    print(f"Error conectando a la base de datos {db_path}: {ultimo_error}")
    return None

def inicializar_base_datos(db_path=None):
    """
    Crea o verifica que todas las tablas de la base de datos de ventas.db existan
    con el esquema correcto y unificado.
    """
    if db_path is None:
        db_path = os.environ.get("VMPOS_DB_VENTAS") or DB_VENTAS_PATH
    conn = conectar_db(db_path)
    if not conn:
        print("❌ Error al inicializar base de datos: No se pudo conectar.")
        return False
        
    try:
        cursor = conn.cursor()
        
        # 1. Tabla de Productos
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS productos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                codigo TEXT UNIQUE NOT NULL,
                nombre TEXT NOT NULL,
                precio REAL NOT NULL,
                costo REAL DEFAULT 0,
                stock INTEGER DEFAULT 0
            )
        """)
        
        # 2. Tabla de Ventas
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS ventas (
                id_venta INTEGER PRIMARY KEY AUTOINCREMENT,
                fecha_venta TEXT NOT NULL,
                hora_venta TEXT NOT NULL,
                documento_cliente TEXT NOT NULL,
                total_venta REAL NOT NULL
            )
        """)
        
        # 3. Tabla de Detalle Ventas
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS detalle_ventas (
                id_detalle INTEGER PRIMARY KEY AUTOINCREMENT,
                id_venta INTEGER NOT NULL,
                codigo_producto TEXT NOT NULL,
                nombre_producto TEXT NOT NULL,
                precio_unitario REAL NOT NULL,
                cantidad INTEGER NOT NULL,
                subtotal REAL NOT NULL,
                costo_unitario REAL DEFAULT 0.0,
                origen_linea TEXT DEFAULT 'VENTA',
                responsable_usuario_id INTEGER DEFAULT NULL,
                responsable_nombre TEXT DEFAULT NULL,
                FOREIGN KEY (id_venta) REFERENCES ventas (id_venta)
            )
        """)
        try:
            cursor.execute("PRAGMA table_info(detalle_ventas)")
            det_cols = {c[1] for c in cursor.fetchall()}
            for col_sql in (
                ("origen_linea", "TEXT DEFAULT 'VENTA'"),
                ("responsable_usuario_id", "INTEGER DEFAULT NULL"),
                ("responsable_nombre", "TEXT DEFAULT NULL"),
            ):
                if col_sql[0] not in det_cols:
                    cursor.execute(f"ALTER TABLE detalle_ventas ADD COLUMN {col_sql[0]} {col_sql[1]}")
        except Exception:
            pass
        
        # 4. Tabla de Clientes
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS clientes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cedula TEXT UNIQUE NOT NULL,
                nombre TEXT NOT NULL,
                email TEXT,
                telefono TEXT,
                fecha_registro TEXT NOT NULL
            )
        """)
        
        # 5. Tabla de Gastos
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS gastos (
                id_gasto INTEGER PRIMARY KEY AUTOINCREMENT,
                concepto TEXT NOT NULL,
                valor REAL NOT NULL,
                fecha TEXT NOT NULL,
                hora TEXT NOT NULL,
                fecha_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # 6. Tabla de Reportes
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS reportes (
                id_reporte INTEGER PRIMARY KEY AUTOINCREMENT,
                tipo TEXT NOT NULL,
                fecha_inicio TEXT NOT NULL,
                fecha_fin TEXT NOT NULL,
                resumen TEXT,
                ruta_pdf TEXT
            )
        """)

        # 7. Tabla de Proveedores
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS proveedores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nombre TEXT NOT NULL,
                telefono TEXT,
                saldo_acumulado REAL DEFAULT 0.0
            )
        """)

        # 8. Tabla de Historial de Liquidaciones (Nómina)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS historial_liquidaciones (
                id_liquidacion INTEGER PRIMARY KEY AUTOINCREMENT,
                tipo TEXT NOT NULL,          -- 'Empleado' o 'Proveedor'
                persona_id INTEGER NOT NULL, -- ID del usuario o del proveedor
                nombre_persona TEXT NOT NULL,
                monto REAL NOT NULL,
                fecha TEXT NOT NULL,
                mes_anio TEXT NOT NULL
            )
        """)

        # 9. Tabla de Sesiones de Caja (Turnos de Caja / Arqueo)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sesiones_caja (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fecha_apertura TEXT NOT NULL,
                hora_apertura TEXT NOT NULL,
                usuario_apertura TEXT NOT NULL,
                monto_inicial REAL NOT NULL DEFAULT 0.0,
                estado TEXT NOT NULL DEFAULT 'Abierta',
                fecha_cierre TEXT,
                hora_cierre TEXT,
                usuario_cierre TEXT,
                monto_esperado_efectivo REAL DEFAULT 0.0,
                monto_real_contado REAL DEFAULT 0.0,
                diferencia REAL DEFAULT 0.0,
                observaciones TEXT
            )
        """)

        # 10. Tabla de Movimientos de Caja (Libro Mayor de Efectivo)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS movimientos_caja (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sesion_caja_id INTEGER NOT NULL,
                fecha TEXT NOT NULL,
                hora TEXT NOT NULL,
                tipo TEXT NOT NULL, -- 'APERTURA', 'VENTA_EFECTIVO', 'ABONO_EFECTIVO', 'EGRESO', 'RETIRO', 'AJUSTE', 'DEVOLUCION_VENTA', 'CIERRE'
                monto REAL NOT NULL,
                usuario TEXT NOT NULL,
                terminal TEXT DEFAULT 'Terminal-1',
                referencia_id TEXT,
                descripcion TEXT,
                FOREIGN KEY (sesion_caja_id) REFERENCES sesiones_caja (id)
            )
        """)

        # 11. Tabla de Auditoría de Ventas (Trazabilidad 100% de Ediciones y Anulaciones)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS auditoria_ventas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                id_venta INTEGER NOT NULL,
                numero_venta TEXT,
                accion TEXT NOT NULL, -- 'CREACION', 'MODIFICACION', 'ANULACION'
                usuario TEXT NOT NULL,
                fecha TEXT NOT NULL,
                hora TEXT NOT NULL,
                terminal TEXT DEFAULT 'Terminal-1',
                motivo TEXT NOT NULL,
                valor_anterior REAL,
                valor_nuevo REAL,
                detalles_json TEXT,
                FOREIGN KEY (id_venta) REFERENCES ventas (id_venta)
            )
        """)

        conn.commit()

        # Migraciones (agregar columnas si no existen)
        _safe_alter_column(cursor, "ALTER TABLE ventas ADD COLUMN metodo_pago TEXT DEFAULT 'Efectivo'", "ventas.metodo_pago")
        _safe_alter_column(cursor, "ALTER TABLE ventas ADD COLUMN operario TEXT DEFAULT 'Administrador'", "ventas.operario")

        # 12. Tabla de Gastos Recurrentes / Programados
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS gastos_recurrentes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                concepto TEXT NOT NULL,
                categoria TEXT NOT NULL DEFAULT 'Fijo periódico',
                clasificacion TEXT NOT NULL DEFAULT 'Fijo periódico',
                descripcion TEXT DEFAULT '',
                valor REAL NOT NULL,
                frecuencia TEXT NOT NULL DEFAULT 'Mensual', -- 'Diaria', 'Semanal', 'Quincenal', 'Mensual', 'Anual'
                dia_corte INTEGER DEFAULT 1,
                proveedor TEXT DEFAULT '',
                metodo_pago_defecto TEXT DEFAULT 'Efectivo',
                activo INTEGER DEFAULT 1,
                ultimo_periodo_generado TEXT DEFAULT NULL,
                fecha_creacion TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # 13. Tabla de Pagos de Ventas (Múltiples medios de pago)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS pagos_venta (
                id_pago INTEGER PRIMARY KEY AUTOINCREMENT,
                id_venta INTEGER NOT NULL,
                metodo_pago TEXT NOT NULL,
                monto REAL NOT NULL,
                referencia TEXT DEFAULT '',
                fecha TEXT NOT NULL,
                hora TEXT NOT NULL,
                FOREIGN KEY (id_venta) REFERENCES ventas (id_venta) ON DELETE CASCADE
            )
        """)

        # 14. Tabla Canónica de Movimientos Financieros (Libro Mayor Central Multicuenta)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS movimientos_financieros (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fecha TEXT NOT NULL,
                hora TEXT NOT NULL,
                tipo TEXT NOT NULL,
                concepto TEXT NOT NULL,
                monto REAL NOT NULL,
                metodo_pago TEXT NOT NULL,
                cuenta_afectada TEXT NOT NULL,
                usuario TEXT NOT NULL DEFAULT 'Administrador',
                referencia_origen TEXT DEFAULT '',
                sesion_caja_id INTEGER DEFAULT NULL,
                estado TEXT NOT NULL DEFAULT 'Activo',
                observaciones TEXT DEFAULT '',
                FOREIGN KEY (sesion_caja_id) REFERENCES sesiones_caja (id)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_mov_fin_fecha ON movimientos_financieros(fecha)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_mov_fin_tipo ON movimientos_financieros(tipo)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_mov_fin_cuenta ON movimientos_financieros(cuenta_afectada)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_mov_fin_sesion ON movimientos_financieros(sesion_caja_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_mov_fin_ref ON movimientos_financieros(referencia_origen)")

        _safe_alter_column(cursor, "ALTER TABLE ventas ADD COLUMN estado TEXT DEFAULT 'Completada'", "ventas.estado")
        _safe_alter_column(cursor, "ALTER TABLE ventas ADD COLUMN motivo_anulacion TEXT", "ventas.motivo_anulacion")
        _safe_alter_column(cursor, "ALTER TABLE ventas ADD COLUMN anulado_por TEXT", "ventas.anulado_por")
        _safe_alter_column(cursor, "ALTER TABLE ventas ADD COLUMN fecha_anulacion TEXT", "ventas.fecha_anulacion")
        _safe_alter_column(cursor, "ALTER TABLE ventas ADD COLUMN modificado_por TEXT", "ventas.modificado_por")
        _safe_alter_column(cursor, "ALTER TABLE ventas ADD COLUMN fecha_modificacion TEXT", "ventas.fecha_modificacion")
        _safe_alter_column(cursor, "ALTER TABLE ventas ADD COLUMN sesion_caja_id INTEGER DEFAULT NULL", "ventas.sesion_caja_id")
        _safe_alter_column(cursor, "ALTER TABLE clientes ADD COLUMN permite_fiado INTEGER DEFAULT 0", "clientes.permite_fiado")
        _safe_alter_column(cursor, "ALTER TABLE clientes ADD COLUMN saldo_pendiente REAL DEFAULT 0.0", "clientes.saldo_pendiente")

        for col_cli in [
            "limite_credito REAL DEFAULT 0.0",
            "estado TEXT DEFAULT 'Activo'",
            "direccion TEXT DEFAULT ''"
        ]:
            _safe_alter_column(cursor, f"ALTER TABLE clientes ADD COLUMN {col_cli}", f"clientes.{col_cli.split()[0]}")

        for col_vta in [
            "cliente_id INTEGER DEFAULT NULL",
            "saldo_pendiente REAL DEFAULT 0.0",
            "fecha_registro TEXT DEFAULT NULL",
            "es_venta_atrasada INTEGER DEFAULT 0",
            "motivo_modificacion_fecha TEXT DEFAULT NULL"
        ]:
            _safe_alter_column(cursor, f"ALTER TABLE ventas ADD COLUMN {col_vta}", f"ventas.{col_vta.split()[0]}")

        _safe_alter_column(cursor, "ALTER TABLE productos ADD COLUMN tipo_producto TEXT DEFAULT 'Fisico'", "productos.tipo_producto")
        _safe_alter_column(cursor, "ALTER TABLE productos ADD COLUMN descripcion TEXT DEFAULT ''", "productos.descripcion")
        _safe_alter_column(cursor, "ALTER TABLE productos ADD COLUMN proveedor_id INTEGER DEFAULT NULL", "productos.proveedor_id")
        _safe_alter_column(cursor, "ALTER TABLE gastos ADD COLUMN metodo_pago TEXT DEFAULT 'Efectivo'", "gastos.metodo_pago")

        # Migraciones contables profesionales:
        # A. Costo histórico unitario en detalle_ventas
        _safe_alter_column(cursor, "ALTER TABLE detalle_ventas ADD COLUMN costo_unitario REAL DEFAULT 0.0", "detalle_ventas.costo_unitario")
        _safe_update(cursor, """
            UPDATE detalle_ventas 
            SET costo_unitario = (
                SELECT COALESCE(p.costo, 0.0) 
                FROM productos p 
                WHERE p.codigo = detalle_ventas.codigo_producto
            )
            WHERE costo_unitario IS NULL OR costo_unitario = 0.0
        """, "detalle_ventas backfill costo_unitario")

        # B. Clasificación y estados contables en gastos
        for col_def in [
            "categoria TEXT DEFAULT 'Operativo diario'",
            "clasificacion TEXT DEFAULT 'Operativo diario'",
            "descripcion TEXT DEFAULT ''",
            "fecha_vencimiento TEXT DEFAULT NULL",
            "fecha_pago TEXT DEFAULT NULL",
            "frecuencia TEXT DEFAULT 'Único'",
            "estado TEXT DEFAULT 'Pagado'",
            "usuario TEXT DEFAULT 'Administrador'",
            "proveedor TEXT DEFAULT ''",
            "comprobante TEXT DEFAULT ''",
            "observaciones TEXT DEFAULT ''",
            "es_recurrente INTEGER DEFAULT 0",
            "recurrencia_id INTEGER DEFAULT NULL"
        ]:
            _safe_alter_column(cursor, f"ALTER TABLE gastos ADD COLUMN {col_def}", f"gastos.{col_def.split()[0]}")

        _safe_update(cursor, "UPDATE gastos SET fecha_pago = fecha WHERE fecha_pago IS NULL AND estado = 'Pagado'", "gastos backfill fecha_pago")

        # C. Conciliación bancaria y Arqueo de Apertura en sesiones_caja
        for col_def in [
            "monto_transferencias_esperado REAL DEFAULT 0.0",
            "monto_transferencias_verificado REAL DEFAULT 0.0",
            "diferencia_banco REAL DEFAULT 0.0",
            "estado_banco TEXT DEFAULT 'Pendiente'",
            "arqueo_apertura_json TEXT",
            "arqueo_cierre_json TEXT"
        ]:
            _safe_alter_column(cursor, f"ALTER TABLE sesiones_caja ADD COLUMN {col_def}", f"sesiones_caja.{col_def.split()[0]}")

        # D. Inventario Profesional: Bodega, Vitrina, Categorías y Atributos en productos
        for col_def in [
            "stock_bodega REAL DEFAULT 0.0",
            "stock_vitrina REAL DEFAULT 0.0",
            "stock_minimo_bodega REAL DEFAULT 5.0",
            "stock_minimo_vitrina REAL DEFAULT 3.0",
            "categoria TEXT DEFAULT 'General'",
            "marca TEXT DEFAULT ''",
            "codigo_barras TEXT DEFAULT ''",
            "unidad_medida TEXT DEFAULT 'Unidad'",
            "estado TEXT DEFAULT 'Activo'",
            "fecha_creacion TEXT DEFAULT NULL",
            "fecha_modificacion TEXT DEFAULT NULL"
        ]:
            _safe_alter_column(cursor, f"ALTER TABLE productos ADD COLUMN {col_def}", f"productos.{col_def.split()[0]}")

        # Migración inicial de existencias preexistentes a Bodega si ambas ubicaciones están en cero
        _safe_update(cursor, """
            UPDATE productos 
            SET stock_bodega = stock 
            WHERE (stock_bodega IS NULL OR stock_bodega = 0.0) 
              AND (stock_vitrina IS NULL OR stock_vitrina = 0.0) 
              AND stock > 0
        """, "productos backfill stock_bodega")
        _safe_update(cursor, """
            UPDATE productos 
            SET stock = COALESCE(stock_bodega, 0.0) + COALESCE(stock_vitrina, 0.0)
        """, "productos backfill stock total")

        # 15. Tabla de Movimientos de Inventario (Kárdex Inmutable)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS movimientos_inventario (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fecha TEXT NOT NULL,
                hora TEXT NOT NULL,
                producto_id INTEGER NOT NULL,
                codigo_producto TEXT NOT NULL,
                nombre_producto TEXT NOT NULL,
                tipo_movimiento TEXT NOT NULL, -- ENTRADA_COMPRA, TRASLADO_BODEGA_A_VITRINA, TRASLADO_VITRINA_A_BODEGA, VENTA, DEVOLUCION_VENTA, AJUSTE_POSITIVO, AJUSTE_NEGATIVO, CONSUMO_MATERIAL, ANULACION
                cantidad REAL NOT NULL,
                unidad_medida TEXT NOT NULL DEFAULT 'Unidad',
                ubicacion_origen TEXT NOT NULL,  -- BODEGA, VITRINA, PROVEEDOR, NINGUNA
                ubicacion_destino TEXT NOT NULL, -- VITRINA, BODEGA, CLIENTE, NINGUNA
                stock_origen_ant REAL DEFAULT 0.0,
                stock_origen_des REAL DEFAULT 0.0,
                stock_destino_ant REAL DEFAULT 0.0,
                stock_destino_des REAL DEFAULT 0.0,
                costo_unitario REAL DEFAULT 0.0,
                valor_total REAL DEFAULT 0.0,
                referencia TEXT DEFAULT '',     -- TR-00001, VENTA-12, CMP-00001, AJ-01
                usuario TEXT NOT NULL DEFAULT 'Administrador',
                observaciones TEXT DEFAULT '',
                estado TEXT NOT NULL DEFAULT 'Completado',
                FOREIGN KEY (producto_id) REFERENCES productos (id)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_movinv_prod ON movimientos_inventario(codigo_producto)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_movinv_fecha ON movimientos_inventario(fecha)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_movinv_tipo ON movimientos_inventario(tipo_movimiento)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_movinv_ref ON movimientos_inventario(referencia)")

        # 16. Tabla de Traslados de Inventario
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS traslados_inventario (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                numero_traslado TEXT UNIQUE NOT NULL,
                fecha TEXT NOT NULL,
                hora TEXT NOT NULL,
                producto_id INTEGER NOT NULL,
                codigo_producto TEXT NOT NULL,
                nombre_producto TEXT NOT NULL,
                ubicacion_origen TEXT NOT NULL,
                ubicacion_destino TEXT NOT NULL,
                cantidad REAL NOT NULL,
                usuario TEXT NOT NULL DEFAULT 'Administrador',
                estado TEXT NOT NULL DEFAULT 'Completado',
                observaciones TEXT DEFAULT '',
                FOREIGN KEY (producto_id) REFERENCES productos (id)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_traslado_num ON traslados_inventario(numero_traslado)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_traslado_fecha ON traslados_inventario(fecha)")

        # 17. Tabla de Compras / Entradas de Mercancía (Inversión en Activo)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS compras_inventario (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                numero_compra TEXT UNIQUE NOT NULL,
                fecha TEXT NOT NULL,
                hora TEXT NOT NULL,
                proveedor_id INTEGER,
                proveedor_nombre TEXT NOT NULL,
                documento_referencia TEXT DEFAULT '',
                ubicacion_destino TEXT NOT NULL DEFAULT 'BODEGA',
                total_compra REAL NOT NULL DEFAULT 0.0,
                usuario TEXT NOT NULL DEFAULT 'Administrador',
                observaciones TEXT DEFAULT '',
                estado TEXT NOT NULL DEFAULT 'Recibida',
                FOREIGN KEY (proveedor_id) REFERENCES proveedores (id)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_compra_num ON compras_inventario(numero_compra)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_compra_fecha ON compras_inventario(fecha)")

        # 18. Tabla de Detalle de Compras (con Factor de Conversión de Unidades)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS detalle_compras (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                compra_id INTEGER NOT NULL,
                producto_id INTEGER NOT NULL,
                codigo_producto TEXT NOT NULL,
                nombre_producto TEXT NOT NULL,
                unidad_compra TEXT NOT NULL,
                factor_conversion REAL NOT NULL DEFAULT 1.0,
                cantidad_comprada REAL NOT NULL,
                cantidad_unidades REAL NOT NULL,
                costo_unidad_compra REAL NOT NULL,
                costo_unitario_convertido REAL NOT NULL,
                subtotal REAL NOT NULL,
                FOREIGN KEY (compra_id) REFERENCES compras_inventario (id) ON DELETE CASCADE,
                FOREIGN KEY (producto_id) REFERENCES productos (id)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_detcompra_compra ON detalle_compras(compra_id)")

        # 19. Migraciones de Servicios de Proveedores y Precios Varios en productos
        for col_def in [
            "precio_variable INTEGER DEFAULT 0",
            "porcentaje_comision REAL DEFAULT 0.0"
        ]:
            _safe_alter_column(cursor, f"ALTER TABLE productos ADD COLUMN {col_def}", f"productos.{col_def.split()[0]}")

        # 20. Migraciones de Proveedores (NIT, acumulados, estado y métricas)
        for col_def in [
            "total_ventas REAL DEFAULT 0.0",
            "total_comisiones REAL DEFAULT 0.0",
            "total_pagado REAL DEFAULT 0.0",
            "documento_nit TEXT DEFAULT ''",
            "estado TEXT DEFAULT 'Activo'",
            "email TEXT DEFAULT ''",
            "direccion TEXT DEFAULT ''",
            "contacto TEXT DEFAULT ''"
        ]:
            _safe_alter_column(cursor, f"ALTER TABLE proveedores ADD COLUMN {col_def}", f"proveedores.{col_def.split()[0]}")

        # 21. Tabla de Cuentas por Pagar a Proveedores (Servicios asociados)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS cuentas_por_pagar_proveedores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                proveedor_id INTEGER NOT NULL,
                proveedor_nombre TEXT NOT NULL,
                id_venta INTEGER NOT NULL,
                numero_venta TEXT,
                codigo_servicio TEXT NOT NULL,
                nombre_servicio TEXT NOT NULL,
                precio_venta REAL NOT NULL,
                porcentaje_comision REAL NOT NULL DEFAULT 0.0,
                monto_comision REAL NOT NULL DEFAULT 0.0,
                monto_por_pagar REAL NOT NULL,
                monto_pagado REAL NOT NULL DEFAULT 0.0,
                saldo_pendiente REAL NOT NULL,
                estado TEXT NOT NULL DEFAULT 'Pendiente', -- 'Pendiente', 'Pagada', 'Abonada', 'Anulada'
                fecha TEXT NOT NULL,
                hora TEXT NOT NULL,
                usuario TEXT NOT NULL DEFAULT 'Administrador',
                FOREIGN KEY (proveedor_id) REFERENCES proveedores (id),
                FOREIGN KEY (id_venta) REFERENCES ventas (id_venta)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cxp_prov_id ON cuentas_por_pagar_proveedores(proveedor_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cxp_estado ON cuentas_por_pagar_proveedores(estado)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cxp_venta ON cuentas_por_pagar_proveedores(id_venta)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cxp_fecha ON cuentas_por_pagar_proveedores(fecha)")

        # 22. Tabla de Liquidaciones y Pagos a Proveedores
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS liquidaciones_proveedores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                numero_recibo TEXT UNIQUE NOT NULL,
                proveedor_id INTEGER NOT NULL,
                proveedor_nombre TEXT NOT NULL,
                monto_liquidado REAL NOT NULL,
                saldo_anterior REAL NOT NULL,
                saldo_restante REAL NOT NULL,
                tipo_pago TEXT NOT NULL DEFAULT 'Total', -- 'Total' o 'Abono Parcial'
                metodo_pago TEXT NOT NULL DEFAULT 'Efectivo', -- 'Efectivo', 'Transferencia'
                referencia TEXT DEFAULT '',
                fecha TEXT NOT NULL,
                hora TEXT NOT NULL,
                mes_anio TEXT NOT NULL,
                usuario TEXT NOT NULL DEFAULT 'Administrador',
                observaciones TEXT DEFAULT '',
                estado TEXT NOT NULL DEFAULT 'Aplicada', -- 'Aplicada', 'Revertida'
                FOREIGN KEY (proveedor_id) REFERENCES proveedores (id)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_liq_prov_id ON liquidaciones_proveedores(proveedor_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_liq_prov_fecha ON liquidaciones_proveedores(fecha)")

        # 22.B Idempotencia Global en SQLite Local (Deduplicación atómica garantizada)
        for tabla_idem in [
            "ventas", "compras_inventario", "gastos", "liquidaciones_proveedores",
            "movimientos_inventario", "traslados_inventario", "pagos_venta", "historial_liquidaciones",
            "movimientos_caja", "movimientos_financieros"
        ]:
            _safe_alter_column(cursor, f"ALTER TABLE {tabla_idem} ADD COLUMN idempotency_key TEXT", f"{tabla_idem}.idempotency_key")
            _safe_alter_column(
                cursor,
                f"CREATE UNIQUE INDEX IF NOT EXISTS uq_{tabla_idem}_idempotency_key ON {tabla_idem}(idempotency_key)",
                f"uq_{tabla_idem}_idempotency_key",
            )

        # 22.C Campos de trazabilidad de fechas y ajustes para liquidaciones de proveedores
        _safe_alter_column(cursor, "ALTER TABLE liquidaciones_proveedores ADD COLUMN fecha_registro TEXT", "liquidaciones_proveedores.fecha_registro")
        _safe_alter_column(cursor, "ALTER TABLE liquidaciones_proveedores ADD COLUMN dinero_de_mas REAL DEFAULT 0.0", "liquidaciones_proveedores.dinero_de_mas")
        _safe_alter_column(cursor, "ALTER TABLE liquidaciones_proveedores ADD COLUMN monto_ajustado REAL DEFAULT 0.0", "liquidaciones_proveedores.monto_ajustado")
        _safe_alter_column(cursor, "ALTER TABLE liquidaciones_proveedores ADD COLUMN created_at TEXT", "liquidaciones_proveedores.created_at")

        # 22.D Tabla de Ajustes de Dinero de Más para Liquidaciones de Proveedores
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS ajustes_liquidaciones_proveedores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                numero_ajuste TEXT UNIQUE NOT NULL,
                liquidacion_id INTEGER NOT NULL,
                numero_recibo TEXT NOT NULL,
                proveedor_id INTEGER NOT NULL,
                proveedor_nombre TEXT NOT NULL,
                monto_ajuste REAL NOT NULL,
                fecha_movimiento TEXT NOT NULL,
                hora_movimiento TEXT NOT NULL,
                fecha_registro TEXT NOT NULL,
                usuario TEXT NOT NULL,
                motivo TEXT NOT NULL,
                estado TEXT NOT NULL DEFAULT 'Aplicado',
                idempotency_key TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (liquidacion_id) REFERENCES liquidaciones_proveedores(id),
                FOREIGN KEY (proveedor_id) REFERENCES proveedores(id)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_aj_liq_id ON ajustes_liquidaciones_proveedores(liquidacion_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_aj_liq_fecha ON ajustes_liquidaciones_proveedores(fecha_movimiento)")

        # 22.E Tabla de Auditoría de Liquidaciones (Cambios de fecha, ajustes y reversiones)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS auditoria_liquidaciones (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                liquidacion_id INTEGER NOT NULL,
                numero_recibo TEXT NOT NULL,
                proveedor_id INTEGER NOT NULL,
                proveedor_nombre TEXT NOT NULL,
                accion TEXT NOT NULL,
                fecha_anterior TEXT,
                fecha_nueva TEXT,
                monto REAL,
                usuario TEXT NOT NULL,
                motivo TEXT NOT NULL,
                fecha_registro TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_aud_liq_id ON auditoria_liquidaciones(liquidacion_id)")

        # 22.F Tabla de Ajustes Administrativos de Saldos de Proveedores
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS ajustes_saldos_proveedores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                numero_ajuste TEXT UNIQUE NOT NULL,
                proveedor_id INTEGER NOT NULL,
                proveedor_nombre TEXT NOT NULL,
                tipo_ajuste TEXT NOT NULL,
                saldo_anterior REAL NOT NULL,
                monto_ajuste REAL NOT NULL,
                saldo_final REAL NOT NULL,
                motivo TEXT NOT NULL,
                usuario TEXT NOT NULL,
                fecha TEXT NOT NULL,
                hora TEXT NOT NULL,
                estado TEXT NOT NULL DEFAULT 'Aplicado',
                idempotency_key TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (proveedor_id) REFERENCES proveedores (id)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_aj_saldos_prov_id ON ajustes_saldos_proveedores(proveedor_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_aj_saldos_prov_fecha ON ajustes_saldos_proveedores(fecha)")

        # 23. Tabla de Cola de Sincronización Offline Persistente
        cursor.execute("""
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
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cola_sync_estado ON cola_sincronizacion(estado_sync)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cola_sync_fecha ON cola_sincronizacion(fecha_hora)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cola_sync_tipo ON cola_sincronizacion(tipo_operacion)")

        # 24. Tabla de Inventario Individual de Operarios y Administrador (Materiales e Insumos)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS inventario_operarios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER,
                usuario_nombre TEXT NOT NULL,
                rol TEXT NOT NULL DEFAULT 'Operario',
                producto_id INTEGER NOT NULL,
                codigo_producto TEXT NOT NULL,
                nombre_producto TEXT NOT NULL,
                unidad_medida TEXT NOT NULL DEFAULT 'Unidad',
                stock_disponible REAL NOT NULL DEFAULT 0.0,
                total_recibido REAL NOT NULL DEFAULT 0.0,
                total_consumido REAL NOT NULL DEFAULT 0.0,
                total_desperdiciado REAL NOT NULL DEFAULT 0.0,
                total_devuelto REAL NOT NULL DEFAULT 0.0,
                ultimo_movimiento TEXT,
                fecha_actualizacion TEXT,
                UNIQUE(usuario_nombre, producto_id)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_inv_op_user ON inventario_operarios(usuario_nombre)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_inv_op_prod ON inventario_operarios(producto_id)")

        # 25. Tabla de Presentaciones de Compra y Factores de Conversión a Unidades Base
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS presentaciones_producto (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                producto_id INTEGER NOT NULL,
                codigo_producto TEXT NOT NULL,
                nombre_presentacion TEXT NOT NULL,
                unidad_compra TEXT NOT NULL DEFAULT 'Paquete',
                cantidad_unidades_base REAL NOT NULL DEFAULT 1.0,
                unidad_consumo TEXT NOT NULL DEFAULT 'Unidad',
                costo_defecto REAL DEFAULT 0.0,
                codigo_barras TEXT DEFAULT '',
                activo INTEGER NOT NULL DEFAULT 1,
                fecha_creacion TEXT,
                FOREIGN KEY (producto_id) REFERENCES productos (id)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_pres_prod ON presentaciones_producto(producto_id)")

        # 26. Tabla de Consumo de Materiales en Ventas y Trabajos
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS consumos_materiales_venta (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                venta_id INTEGER NOT NULL,
                numero_factura TEXT DEFAULT '',
                usuario_responsable TEXT NOT NULL,
                producto_id INTEGER NOT NULL,
                codigo_producto TEXT NOT NULL,
                nombre_producto TEXT NOT NULL,
                cantidad_consumida REAL NOT NULL,
                unidad_medida TEXT NOT NULL DEFAULT 'Unidad',
                saldo_anterior REAL NOT NULL DEFAULT 0.0,
                saldo_restante REAL NOT NULL DEFAULT 0.0,
                costo_unitario REAL DEFAULT 0.0,
                costo_total REAL DEFAULT 0.0,
                fecha TEXT NOT NULL,
                hora TEXT NOT NULL,
                estado TEXT NOT NULL DEFAULT 'Aplicado',
                observaciones TEXT DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cons_venta ON consumos_materiales_venta(venta_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cons_usuario ON consumos_materiales_venta(usuario_responsable)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cons_prod ON consumos_materiales_venta(producto_id)")

        # 27. Migraciones para Clasificación de Materiales en Productos
        for col_def in [
            "es_material INTEGER DEFAULT 0",
            "presentacion_defecto TEXT DEFAULT 'Paquete'",
            "factor_conversion_defecto REAL DEFAULT 1.0",
            "unidad_consumo_defecto TEXT DEFAULT 'Unidad'"
        ]:
            _safe_alter_column(cursor, f"ALTER TABLE productos ADD COLUMN {col_def}", f"productos.{col_def.split()[0]}")

        # 28. Migraciones de Integración Financiera Única (movimientos_financieros, gastos, compras_inventario, auditoria_reconciliacion)
        for col_def in [
            "fecha_registro TEXT",
            "categoria TEXT",
            "naturaleza TEXT",
            "origen_modulo TEXT",
            "destino_cuenta TEXT",
            "entidad_origen_id TEXT",
            "tercero_nombre TEXT",
        ]:
            _safe_alter_column(cursor, f"ALTER TABLE movimientos_financieros ADD COLUMN {col_def}", f"movimientos_financieros.{col_def.split()[0]}")

        for col_def in [
            "tipo TEXT DEFAULT 'Manual'",
            "sesion_caja_id INTEGER",
            "referencia_id TEXT",
            "usuario_id INTEGER",
            "origen_modulo TEXT DEFAULT 'GASTOS'",
        ]:
            _safe_alter_column(cursor, f"ALTER TABLE gastos ADD COLUMN {col_def}", f"gastos.{col_def.split()[0]}")

        for col_def in [
            "tipo_pago TEXT DEFAULT 'Contado'",
            "metodo_pago TEXT DEFAULT 'Efectivo'",
            "generar_cuenta_por_pagar INTEGER DEFAULT 0",
            "sesion_caja_id INTEGER",
        ]:
            _safe_alter_column(cursor, f"ALTER TABLE compras_inventario ADD COLUMN {col_def}", f"compras_inventario.{col_def.split()[0]}")

        cursor.execute("""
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
        cursor.execute("""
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
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_mov_fondos_fecha ON movimientos_fondos(fecha)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_mov_fondos_codigo ON movimientos_fondos(fondo_codigo)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_mov_fondos_tipo ON movimientos_fondos(tipo_movimiento)")

        for col_def in (
            "saldo_anterior REAL",
            "saldo_posterior REAL",
            "autorizado_por TEXT",
            "reverso_de_id INTEGER",
        ):
            _safe_alter_column(cursor, f"ALTER TABLE movimientos_financieros ADD COLUMN {col_def}", f"movimientos_financieros.{col_def.split()[0]}")
        for col_def in (
            "monto_trasladado_fondo REAL DEFAULT 0.0",
            "monto_retirado_cierre REAL DEFAULT 0.0",
            "destino_retiro_cierre TEXT",
            "monto_reservado_cambio REAL DEFAULT 0.0",
        ):
            _safe_alter_column(cursor, f"ALTER TABLE sesiones_caja ADD COLUMN {col_def}", f"sesiones_caja.{col_def.split()[0]}")
        for col_def in (
            "origen_fondo TEXT",
            "autorizado_por TEXT",
        ):
            _safe_alter_column(cursor, f"ALTER TABLE gastos ADD COLUMN {col_def}", f"gastos.{col_def.split()[0]}")
        for col_def in (
            "origen_fondo TEXT DEFAULT 'CAJA_FISICA'",
            "autorizado_por TEXT",
        ):
            _safe_alter_column(cursor, f"ALTER TABLE liquidaciones_proveedores ADD COLUMN {col_def}", f"liquidaciones_proveedores.{col_def.split()[0]}")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS auditoria_reconciliacion_financiera (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fecha_ejecucion TEXT NOT NULL,
                usuario TEXT NOT NULL,
                motivo TEXT NOT NULL,
                tipo_hallazgo TEXT NOT NULL,
                modulo_origen TEXT NOT NULL,
                referencia_origen TEXT,
                monto REAL DEFAULT 0.0,
                accion_tomada TEXT NOT NULL,
                backup_path TEXT,
                detalles_json TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_aud_recon_fecha ON auditoria_reconciliacion_financiera(fecha_ejecucion)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_mf_origen ON movimientos_financieros(origen_modulo)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_mf_cat ON movimientos_financieros(categoria)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_gastos_tipo ON gastos(tipo)")

        # Índices de aceleración de consultas frecuentes (Ventas, Detalles, Productos y Clientes)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_ventas_fecha_estado ON ventas(fecha_venta, estado)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_ventas_fecha ON ventas(fecha_venta)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_ventas_cliente_id ON ventas(cliente_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_ventas_doc_cliente ON ventas(documento_cliente)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_detalle_id_venta ON detalle_ventas(id_venta)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_detalle_codigo ON detalle_ventas(codigo_producto)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_productos_codigo ON productos(codigo)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_clientes_cedula ON clientes(cedula)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_pagos_venta_id ON pagos_venta(id_venta)")

        conn.commit()
        conn.close()
        conn = None

        # Migración y sincronización exhaustiva de columnas para compatibilidad absoluta
        try:
            from server.database import asegurar_migraciones_sqlite
        except ImportError:
            asegurar_migraciones_sqlite = None

        if asegurar_migraciones_sqlite is not None:
            asegurar_migraciones_sqlite(f"sqlite:///{os.path.abspath(db_path)}")

        print("✅ Base de datos ventas.db inicializada correctamente.")
        return True
    except Exception as e:
        logger.critical("Error fatal al crear/migrar tablas en %s: %s", db_path, e)
        raise RuntimeError(f"Error fatal inicializando base de datos ({db_path}): {e}") from e
    finally:
        if conn is not None:
            conn.close()

if __name__ == "__main__":
    inicializar_base_datos()
