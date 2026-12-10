import os
import logging
import sqlite3
from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

logger = logging.getLogger("vmpos.server")

from .routers import (
    auth,
    usuarios,
    terminales,
    productos,
    servicios,
    proveedores,
    categorias,
    clientes,
    ventas,
    nomina,
    gastos,
    reportes,
    auditoria,
    turnos,
    configuracion,
    inventario_central,
    caja,
    fondos,
    contabilidad,
)
from . import database as db_mod
from .database import Base, get_db
from .config import settings
from .routers.configuracion import obtener_o_crear_config_negocio
from .services.migracion_historica import sincronizar_y_auditar_datos_historicos

app = FastAPI(title=settings.APP_NAME, version=settings.APP_VERSION)

# Configuración CORS estricta y segura para LAN y loopback (elimina wildcard inseguro con credenciales)
_allowed_origins = [
    "http://localhost",
    "http://localhost:8000",
    "http://127.0.0.1",
    "http://127.0.0.1:8000",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(1[6-9]|2[0-9]|3[0-1])\.\d+\.\d+)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(usuarios.router)
app.include_router(terminales.router)
app.include_router(productos.router)
app.include_router(servicios.router)
app.include_router(inventario_central.router)
app.include_router(proveedores.router)
app.include_router(categorias.router)
app.include_router(clientes.router)
app.include_router(ventas.router)
app.include_router(caja.router)
app.include_router(fondos.router)
app.include_router(contabilidad.router)
app.include_router(nomina.router)
app.include_router(gastos.router)
app.include_router(reportes.router)
app.include_router(auditoria.router)
app.include_router(turnos.router)
app.include_router(configuracion.router)
app.include_router(configuracion.router, prefix="/api")


async def _sincronizar_usuarios_locales():
    """Sincroniza usuarios existentes en usuarios.db del servidor hacia la tabla central Usuario sin borrar nada."""
    try:
        from interface.config import DB_USUARIOS_PATH
    except Exception:
        _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        DB_USUARIOS_PATH = os.path.join(_root, "database", "usuarios.db")

    if not os.path.exists(DB_USUARIOS_PATH):
        return

    try:
        from .models.usuario import Usuario
        from .middleware.auth import hash_password

        conn = sqlite3.connect(DB_USUARIOS_PATH, timeout=15)
        try:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("PRAGMA busy_timeout=15000;")
            cur.execute("SELECT * FROM usuarios")
            filas = cur.fetchall()
        finally:
            conn.close()

        for r in filas:
            d = dict(r)
            uname = str(d.get("usuario") or "").strip()
            if not uname:
                continue
            try:
                async with db_mod.SessionLocal() as sync_session:
                    existente = await sync_session.execute(select(Usuario).where(Usuario.usuario == uname))
                    if existente.scalars().first():
                        continue

                    raw_doc = str(d.get("documento") or "").strip()
                    if not raw_doc or raw_doc in ("000000000", "None", "null"):
                        doc_val = None
                    else:
                        dup_doc = await sync_session.execute(select(Usuario).where(Usuario.documento == raw_doc))
                        doc_val = None if dup_doc.scalars().first() else raw_doc

                    raw_pwd = str(d.get("password") or d.get("clave") or "")
                    if not raw_pwd:
                        continue
                    pwd_hash = raw_pwd if raw_pwd.startswith("$2") else hash_password(raw_pwd)
                    req_change = bool(d.get("requiere_cambio_password") or raw_pwd == "admin123")
                    nuevo = Usuario(
                        nombre=str(d.get("nombre") or uname),
                        apellidos=str(d.get("apellidos") or ""),
                        documento=doc_val,
                        usuario=uname,
                        password_hash=pwd_hash,
                        rol=str(d.get("rol") or "Operario"),
                        tipo_remuneracion=str(d.get("tipo_remuneracion") or "Fija"),
                        salario_diario=float(d.get("salario_diario") or 0.0),
                        porcentaje_comision=float(d.get("porcentaje_comision") or 0.0),
                        estado=str(d.get("estado") or "Activo"),
                        requiere_cambio_password=req_change,
                    )
                    sync_session.add(nuevo)
                    await sync_session.commit()
            except Exception as row_err:
                print(f"Aviso sincronizando usuario local '{uname}': {row_err}")
    except Exception as e:
        print(f"Aviso sincronizando usuarios locales en startup: {e}")


async def _reparar_tablas_bigint_sqlite():
    """
    En SQLite, una columna creada previamente como `BIGINT PRIMARY KEY` no autoincrementa ROWID.
    Si detecta `BIGINT` en `audit_log` o `eventos_turno`, la reconstruye como `INTEGER PRIMARY KEY`
    conservando todos los registros existentes.
    """
    if "sqlite" not in str(db_mod.engine.url):
        return
    for tabla in ("audit_log", "eventos_turno"):
        try:
            async with db_mod.engine.begin() as conn:
                info = (await conn.execute(text(f"PRAGMA table_info({tabla})"))).fetchall()
                if not info:
                    continue
                col_id = next((c for c in info if c[1] == "id"), None)
                if col_id and "BIGINT" in str(col_id[2] or "").upper():
                    cnt = (await conn.execute(text(f"SELECT COUNT(*) FROM {tabla}"))).scalar() or 0
                    if cnt == 0:
                        await conn.execute(text(f"DROP TABLE {tabla}"))
        except Exception as exc:
            print(f"Aviso revisando PK SQLite en {tabla}: {exc}")


@app.on_event("startup")
async def startup():
    from . import models  # noqa: F401
    from .database import asegurar_migraciones_sqlite, MigrationError, _is_benign_ddl_error

    try:
        asegurar_migraciones_sqlite(settings.DATABASE_URL)
        try:
            from interface.config import DB_VENTAS_PATH as _v_db
        except Exception:
            _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            _v_db = os.path.join(_root, "database", "ventas.db")
        if _v_db and os.path.exists(_v_db):
            asegurar_migraciones_sqlite(f"sqlite:///{_v_db}")
    except MigrationError:
        logger.critical("Error fatal en migraciones iniciales SQLite; deteniendo arranque del servidor.")
        raise
    except Exception as e_mig:
        logger.critical("Error inesperado asegurando migraciones iniciales SQLite: %s", e_mig)
        raise MigrationError(f"Error crítico en migraciones iniciales: {e_mig}") from e_mig

    try:
        async with db_mod.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    except Exception as pg_err:
        if "sqlite" in str(db_mod.engine.url):
            logger.critical("Error crítico inicializando SQLite central: %s", pg_err)
            raise
        logger.warning(
            "Aviso conectando motor primario (%s): %s. Activando motor central SQLite/WAL...",
            settings.DATABASE_URL,
            pg_err,
        )
        db_mod.activar_fallback_sqlite()
        await _reparar_tablas_bigint_sqlite()
        async with db_mod.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    await _reparar_tablas_bigint_sqlite()

    _is_sqlite = "sqlite" in str(db_mod.engine.url).lower()
    _bool_false = "0" if _is_sqlite else "FALSE"
    _bool_true = "1" if _is_sqlite else "TRUE"
    _pk_auto = "INTEGER PRIMARY KEY AUTOINCREMENT" if _is_sqlite else "SERIAL PRIMARY KEY"

    # Migraciones incrementales compatibles con SQLite y PostgreSQL
    migraciones_sql = [
        # Usuarios, nómina y turnos
        "ALTER TABLE usuarios ADD COLUMN solicitud_liquidacion TIMESTAMP;",
        f"ALTER TABLE usuarios ADD COLUMN requiere_cambio_password BOOLEAN DEFAULT {_bool_false};",
        "ALTER TABLE asistencias ADD COLUMN liquidacion_id INTEGER;",
        "ALTER TABLE liquidaciones ADD COLUMN metodo_pago VARCHAR DEFAULT 'Efectivo';",
        "ALTER TABLE cola_turno ADD COLUMN turno_retorno_posicion INTEGER;",
        "ALTER TABLE cola_turno ADD COLUMN turnos_pendientes INTEGER NOT NULL DEFAULT 0;",
        # Productos
        "ALTER TABLE productos ADD COLUMN categoria_id INTEGER;",
        "ALTER TABLE productos ADD COLUMN categoria VARCHAR DEFAULT 'General';",
        "ALTER TABLE productos ADD COLUMN marca VARCHAR DEFAULT '';",
        "ALTER TABLE productos ADD COLUMN unidad_medida VARCHAR DEFAULT 'Unidad';",
        "ALTER TABLE productos ADD COLUMN precio_costo FLOAT DEFAULT 0.0;",
        "ALTER TABLE productos ADD COLUMN costo FLOAT DEFAULT 0.0;",
        "ALTER TABLE productos ADD COLUMN precio_venta FLOAT DEFAULT 0.0;",
        "ALTER TABLE productos ADD COLUMN precio FLOAT DEFAULT 0.0;",
        "ALTER TABLE productos ADD COLUMN tipo_producto VARCHAR DEFAULT 'Producto';",
        "ALTER TABLE productos ADD COLUMN stock_bodega FLOAT DEFAULT 0.0;",
        "ALTER TABLE productos ADD COLUMN stock_vitrina FLOAT DEFAULT 0.0;",
        "ALTER TABLE productos ADD COLUMN stock_minimo_bodega FLOAT DEFAULT 5.0;",
        "ALTER TABLE productos ADD COLUMN stock_minimo_vitrina FLOAT DEFAULT 2.0;",
        "ALTER TABLE productos ADD COLUMN stock_minimo FLOAT DEFAULT 0.0;",
        "ALTER TABLE productos ADD COLUMN imagen_url VARCHAR DEFAULT '';",
        f"ALTER TABLE productos ADD COLUMN precio_variable BOOLEAN DEFAULT {_bool_false};",
        "ALTER TABLE productos ADD COLUMN porcentaje_comision FLOAT DEFAULT 0.0;",
        "ALTER TABLE productos ADD COLUMN fecha_creacion VARCHAR;",
        "ALTER TABLE productos ADD COLUMN fecha_modificacion VARCHAR;",
        "ALTER TABLE productos ADD COLUMN created_at TIMESTAMP;",
        "ALTER TABLE productos ADD COLUMN updated_at TIMESTAMP;",
        # Servicios
        f"ALTER TABLE servicios ADD COLUMN precio_variable BOOLEAN DEFAULT {_bool_false};",
        f"ALTER TABLE servicios ADD COLUMN solo_operarios BOOLEAN NOT NULL DEFAULT {_bool_false};",
        "ALTER TABLE servicios ADD COLUMN creado_por_operario_id INTEGER;",
        "ALTER TABLE servicios ADD COLUMN categoria VARCHAR DEFAULT 'Servicios';",
        "ALTER TABLE servicios ADD COLUMN marca VARCHAR DEFAULT '';",
        "ALTER TABLE servicios ADD COLUMN codigo_barras VARCHAR;",
        "ALTER TABLE servicios ADD COLUMN unidad_medida VARCHAR DEFAULT 'Servicio';",
        # Movimientos de inventario (Kárdex)
        "ALTER TABLE movimientos_inventario ADD COLUMN fecha VARCHAR;",
        "ALTER TABLE movimientos_inventario ADD COLUMN hora VARCHAR;",
        "ALTER TABLE movimientos_inventario ADD COLUMN codigo_producto VARCHAR;",
        "ALTER TABLE movimientos_inventario ADD COLUMN nombre_producto VARCHAR;",
        "ALTER TABLE movimientos_inventario ADD COLUMN tipo VARCHAR;",
        "ALTER TABLE movimientos_inventario ADD COLUMN tipo_movimiento VARCHAR;",
        "ALTER TABLE movimientos_inventario ADD COLUMN unidad_medida VARCHAR DEFAULT 'Unidad';",
        "ALTER TABLE movimientos_inventario ADD COLUMN ubicacion_origen VARCHAR DEFAULT '';",
        "ALTER TABLE movimientos_inventario ADD COLUMN ubicacion_destino VARCHAR DEFAULT '';",
        "ALTER TABLE movimientos_inventario ADD COLUMN stock_anterior FLOAT DEFAULT 0.0;",
        "ALTER TABLE movimientos_inventario ADD COLUMN stock_nuevo FLOAT DEFAULT 0.0;",
        "ALTER TABLE movimientos_inventario ADD COLUMN stock_origen_ant FLOAT DEFAULT 0.0;",
        "ALTER TABLE movimientos_inventario ADD COLUMN stock_origen_des FLOAT DEFAULT 0.0;",
        "ALTER TABLE movimientos_inventario ADD COLUMN stock_destino_ant FLOAT DEFAULT 0.0;",
        "ALTER TABLE movimientos_inventario ADD COLUMN stock_destino_des FLOAT DEFAULT 0.0;",
        "ALTER TABLE movimientos_inventario ADD COLUMN costo_unitario FLOAT DEFAULT 0.0;",
        "ALTER TABLE movimientos_inventario ADD COLUMN valor_total FLOAT DEFAULT 0.0;",
        "ALTER TABLE movimientos_inventario ADD COLUMN referencia VARCHAR;",
        "ALTER TABLE movimientos_inventario ADD COLUMN usuario_id INTEGER;",
        "ALTER TABLE movimientos_inventario ADD COLUMN usuario_nombre VARCHAR DEFAULT '';",
        "ALTER TABLE movimientos_inventario ADD COLUMN usuario VARCHAR DEFAULT 'Administrador';",
        "ALTER TABLE movimientos_inventario ADD COLUMN terminal_id INTEGER;",
        "ALTER TABLE movimientos_inventario ADD COLUMN observacion VARCHAR;",
        "ALTER TABLE movimientos_inventario ADD COLUMN observaciones VARCHAR;",
        "ALTER TABLE movimientos_inventario ADD COLUMN estado VARCHAR DEFAULT 'Completado';",
        "ALTER TABLE movimientos_inventario ADD COLUMN created_at TIMESTAMP;",
        # Compras y Traslados
        "ALTER TABLE compras_inventario ADD COLUMN created_at TIMESTAMP;",
        "ALTER TABLE compras_inventario ADD COLUMN observaciones VARCHAR;",
        "ALTER TABLE traslados_inventario ADD COLUMN created_at TIMESTAMP;",
        "ALTER TABLE traslados_inventario ADD COLUMN observaciones VARCHAR;",
        # Ventas y Detalles
        "ALTER TABLE ventas ADD COLUMN idempotency_key VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN fecha VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN hora VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN sesion_caja_id INTEGER;",
        "ALTER TABLE ventas ADD COLUMN cliente_documento VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN operario_nombre VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN metodo_pago_principal VARCHAR DEFAULT 'Efectivo';",
        "ALTER TABLE ventas ADD COLUMN recibido FLOAT DEFAULT 0.0;",
        "ALTER TABLE ventas ADD COLUMN cambio FLOAT DEFAULT 0.0;",
        "ALTER TABLE ventas ADD COLUMN saldo_pendiente FLOAT DEFAULT 0.0;",
        "ALTER TABLE ventas ADD COLUMN motivo_anulacion VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN anulada_por VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN anulada_at VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN modificado_por VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN fecha_modificacion VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN cobrado_por_id INTEGER;",
        "ALTER TABLE ventas ADD COLUMN cobrado_por_nombre VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN total_original_orden FLOAT;",
        "ALTER TABLE ventas ADD COLUMN cobro_idempotency_key VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN devuelta_por_id INTEGER;",
        "ALTER TABLE ventas ADD COLUMN devuelta_por_nombre VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN motivo_devolucion_operario TEXT;",
        "ALTER TABLE ventas ADD COLUMN fecha_devolucion_operario VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN fecha_reenvio_caja VARCHAR;",
        "ALTER TABLE ventas ADD COLUMN veces_devuelta INTEGER DEFAULT 0;",
        "ALTER TABLE ventas ADD COLUMN snapshot_negocio JSON;",
        "ALTER TABLE detalles_venta ADD COLUMN costo_unitario FLOAT DEFAULT 0.0;",
        "ALTER TABLE detalles_venta ADD COLUMN origen_linea VARCHAR DEFAULT 'VENTA';",
        "ALTER TABLE detalles_venta ADD COLUMN responsable_usuario_id INTEGER;",
        "ALTER TABLE detalles_venta ADD COLUMN responsable_nombre VARCHAR;",
        # Finanzas, Fiados, Abonos, CXP y Gastos
        "ALTER TABLE cuentas_por_cobrar ADD COLUMN fecha VARCHAR;",
        "ALTER TABLE cuentas_por_cobrar ADD COLUMN hora VARCHAR;",
        "ALTER TABLE abonos ADD COLUMN idempotency_key VARCHAR;",
        "ALTER TABLE abonos ADD COLUMN fecha VARCHAR;",
        "ALTER TABLE abonos ADD COLUMN hora VARCHAR;",
        "ALTER TABLE movimientos_cliente ADD COLUMN fecha VARCHAR;",
        "ALTER TABLE movimientos_cliente ADD COLUMN hora VARCHAR;",
        "ALTER TABLE cuentas_por_pagar ADD COLUMN numero_venta VARCHAR;",
        "ALTER TABLE cuentas_por_pagar ADD COLUMN codigo_servicio VARCHAR;",
        "ALTER TABLE cuentas_por_pagar ADD COLUMN nombre_servicio VARCHAR;",
        "ALTER TABLE cuentas_por_pagar ADD COLUMN precio_venta FLOAT DEFAULT 0.0;",
        "ALTER TABLE cuentas_por_pagar ADD COLUMN porcentaje_comision FLOAT DEFAULT 0.0;",
        "ALTER TABLE cuentas_por_pagar ADD COLUMN monto_comision FLOAT DEFAULT 0.0;",
        "ALTER TABLE cuentas_por_pagar ADD COLUMN monto_pagado FLOAT DEFAULT 0.0;",
        "ALTER TABLE cuentas_por_pagar ADD COLUMN saldo_pendiente FLOAT DEFAULT 0.0;",
        "ALTER TABLE cuentas_por_pagar ADD COLUMN fecha VARCHAR;",
        "ALTER TABLE cuentas_por_pagar ADD COLUMN hora VARCHAR;",
        "ALTER TABLE cuentas_por_pagar ADD COLUMN usuario VARCHAR;",
        "ALTER TABLE gastos ADD COLUMN metodo_pago VARCHAR DEFAULT 'Efectivo';",
        "ALTER TABLE gastos ADD COLUMN clasificacion VARCHAR DEFAULT 'Operativo diario';",
        "ALTER TABLE gastos ADD COLUMN descripcion VARCHAR DEFAULT '';",
        "ALTER TABLE gastos ADD COLUMN fecha VARCHAR;",
        "ALTER TABLE gastos ADD COLUMN hora VARCHAR;",
        "ALTER TABLE gastos ADD COLUMN fecha_vencimiento VARCHAR;",
        "ALTER TABLE gastos ADD COLUMN fecha_pago VARCHAR;",
        "ALTER TABLE gastos ADD COLUMN frecuencia VARCHAR DEFAULT 'Único';",
        "ALTER TABLE gastos ADD COLUMN estado VARCHAR DEFAULT 'Pagado';",
        "ALTER TABLE gastos ADD COLUMN proveedor VARCHAR DEFAULT '';",
        "ALTER TABLE gastos ADD COLUMN comprobante VARCHAR DEFAULT '';",
        f"ALTER TABLE gastos ADD COLUMN es_recurrente BOOLEAN DEFAULT {_bool_false};",
        "ALTER TABLE gastos ADD COLUMN recurrencia_id INTEGER;",
        "ALTER TABLE gastos ADD COLUMN sesion_caja_id INTEGER;",
        "ALTER TABLE gastos ADD COLUMN usuario_nombre VARCHAR;",
        # Sesiones de caja y Arqueo
        "ALTER TABLE sesiones_caja ADD COLUMN arqueo_apertura_json TEXT;",
        "ALTER TABLE sesiones_caja ADD COLUMN arqueo_cierre_json TEXT;",
        "ALTER TABLE sesiones_caja ADD COLUMN monto_transferencias_esperado FLOAT DEFAULT 0.0;",
        "ALTER TABLE sesiones_caja ADD COLUMN monto_transferencias_verificado FLOAT DEFAULT 0.0;",
        "ALTER TABLE sesiones_caja ADD COLUMN diferencia_banco FLOAT DEFAULT 0.0;",
        "ALTER TABLE sesiones_caja ADD COLUMN estado_banco VARCHAR DEFAULT 'Pendiente';",
        "ALTER TABLE sesiones_caja ADD COLUMN terminal_id INTEGER;",
        "ALTER TABLE sesiones_caja ADD COLUMN terminal_nombre VARCHAR;",
        "ALTER TABLE sesiones_caja ADD COLUMN observaciones VARCHAR;",
        "ALTER TABLE sesiones_caja ADD COLUMN fecha_cierre VARCHAR;",
        "ALTER TABLE sesiones_caja ADD COLUMN hora_cierre VARCHAR;",
        "ALTER TABLE sesiones_caja ADD COLUMN usuario_cierre VARCHAR;",
        "ALTER TABLE sesiones_caja ADD COLUMN monto_esperado_efectivo FLOAT DEFAULT 0.0;",
        "ALTER TABLE sesiones_caja ADD COLUMN monto_real_contado FLOAT DEFAULT 0.0;",
        "ALTER TABLE sesiones_caja ADD COLUMN diferencia FLOAT DEFAULT 0.0;",
        "ALTER TABLE sesiones_caja ADD COLUMN created_at TIMESTAMP;",
        # Proveedores
        "ALTER TABLE proveedores ADD COLUMN documento_nit VARCHAR DEFAULT '';",
        "ALTER TABLE proveedores ADD COLUMN email VARCHAR DEFAULT '';",
        "ALTER TABLE proveedores ADD COLUMN direccion VARCHAR DEFAULT '';",
        "ALTER TABLE proveedores ADD COLUMN contacto VARCHAR DEFAULT '';",
        "ALTER TABLE proveedores ADD COLUMN estado VARCHAR DEFAULT 'Activo';",
        "ALTER TABLE proveedores ADD COLUMN saldo_acumulado FLOAT DEFAULT 0.0;",
        "ALTER TABLE proveedores ADD COLUMN total_ventas FLOAT DEFAULT 0.0;",
        "ALTER TABLE proveedores ADD COLUMN total_comisiones FLOAT DEFAULT 0.0;",
        "ALTER TABLE proveedores ADD COLUMN total_pagado FLOAT DEFAULT 0.0;",
        # Índices únicos de idempotencia
        "ALTER TABLE compras_inventario ADD COLUMN idempotency_key VARCHAR;",
        "ALTER TABLE gastos ADD COLUMN idempotency_key VARCHAR;",
        "ALTER TABLE liquidaciones_proveedores ADD COLUMN idempotency_key VARCHAR;",
        "ALTER TABLE liquidaciones ADD COLUMN idempotency_key VARCHAR;",
        "ALTER TABLE movimientos_inventario ADD COLUMN idempotency_key VARCHAR;",
        "ALTER TABLE traslados_inventario ADD COLUMN idempotency_key VARCHAR;",
        "ALTER TABLE movimientos_caja ADD COLUMN idempotency_key VARCHAR;",
        "ALTER TABLE movimientos_financieros ADD COLUMN idempotency_key VARCHAR;",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_ventas_idempotency_key ON ventas(idempotency_key);",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_ventas_cobro_idempotency_key ON ventas(cobro_idempotency_key);",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_abonos_idempotency_key ON abonos(idempotency_key);",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_compras_idempotency_key ON compras_inventario(idempotency_key);",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_gastos_idempotency_key ON gastos(idempotency_key);",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_liq_prov_idempotency_key ON liquidaciones_proveedores(idempotency_key);",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_liq_nom_idempotency_key ON liquidaciones(idempotency_key);",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_mov_inv_idempotency_key ON movimientos_inventario(idempotency_key);",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_traslados_idempotency_key ON traslados_inventario(idempotency_key);",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_mov_caja_idempotency_key ON movimientos_caja(idempotency_key);",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_mov_fin_idempotency_key ON movimientos_financieros(idempotency_key);",
        # Materiales y Presentaciones en Productos
        f"ALTER TABLE productos ADD COLUMN es_material BOOLEAN DEFAULT {_bool_false};",
        "ALTER TABLE productos ADD COLUMN presentacion_defecto VARCHAR DEFAULT 'Paquete';",
        "ALTER TABLE productos ADD COLUMN factor_conversion_defecto FLOAT DEFAULT 1.0;",
        "ALTER TABLE productos ADD COLUMN unidad_consumo_defecto VARCHAR DEFAULT 'Unidad';",
        # Tablas de Materiales, Operarios y Consumos
        f"""CREATE TABLE IF NOT EXISTS inventario_operarios (
            id {_pk_auto},
            usuario_id INTEGER,
            usuario_nombre VARCHAR NOT NULL,
            rol VARCHAR DEFAULT 'Operario',
            producto_id INTEGER NOT NULL,
            codigo_producto VARCHAR NOT NULL,
            nombre_producto VARCHAR NOT NULL,
            unidad_medida VARCHAR DEFAULT 'Unidad',
            stock_disponible FLOAT DEFAULT 0.0,
            total_recibido FLOAT DEFAULT 0.0,
            total_consumido FLOAT DEFAULT 0.0,
            total_desperdiciado FLOAT DEFAULT 0.0,
            total_devuelto FLOAT DEFAULT 0.0,
            ultimo_movimiento VARCHAR,
            fecha_actualizacion VARCHAR,
            created_at TIMESTAMP,
            UNIQUE(usuario_nombre, producto_id)
        );""",
        "ALTER TABLE inventario_operarios ADD COLUMN created_at TIMESTAMP;",
        f"""CREATE TABLE IF NOT EXISTS presentaciones_producto (
            id {_pk_auto},
            producto_id INTEGER NOT NULL,
            codigo_producto VARCHAR NOT NULL,
            nombre_presentacion VARCHAR NOT NULL,
            unidad_compra VARCHAR DEFAULT 'Paquete',
            cantidad_unidades_base FLOAT DEFAULT 1.0,
            unidad_consumo VARCHAR DEFAULT 'Unidad',
            costo_defecto FLOAT DEFAULT 0.0,
            codigo_barras VARCHAR DEFAULT '',
            activo INTEGER DEFAULT 1,
            fecha_creacion VARCHAR,
            created_at TIMESTAMP
        );""",
        "ALTER TABLE presentaciones_producto ADD COLUMN created_at TIMESTAMP;",
        f"""CREATE TABLE IF NOT EXISTS consumos_materiales_venta (
            id {_pk_auto},
            venta_id INTEGER NOT NULL,
            numero_factura VARCHAR DEFAULT '',
            usuario_responsable VARCHAR NOT NULL,
            producto_id INTEGER NOT NULL,
            codigo_producto VARCHAR NOT NULL,
            nombre_producto VARCHAR NOT NULL,
            cantidad_consumida FLOAT NOT NULL,
            unidad_medida VARCHAR DEFAULT 'Unidad',
            saldo_anterior FLOAT DEFAULT 0.0,
            saldo_restante FLOAT DEFAULT 0.0,
            costo_unitario FLOAT DEFAULT 0.0,
            costo_total FLOAT DEFAULT 0.0,
            fecha VARCHAR NOT NULL,
            hora VARCHAR NOT NULL,
            estado VARCHAR DEFAULT 'Aplicado',
            observaciones VARCHAR DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );""",
        # Integración financiera unificada, paridad PostgreSQL/SQLite y reconciliación contable
        "ALTER TABLE movimientos_financieros ADD COLUMN fecha_registro VARCHAR;",
        "ALTER TABLE movimientos_financieros ADD COLUMN categoria VARCHAR;",
        "ALTER TABLE movimientos_financieros ADD COLUMN naturaleza VARCHAR;",
        "ALTER TABLE movimientos_financieros ADD COLUMN origen_modulo VARCHAR;",
        "ALTER TABLE movimientos_financieros ADD COLUMN destino_cuenta VARCHAR;",
        "ALTER TABLE movimientos_financieros ADD COLUMN entidad_origen_id VARCHAR;",
        "ALTER TABLE movimientos_financieros ADD COLUMN tercero_nombre VARCHAR;",
        "ALTER TABLE movimientos_financieros ADD COLUMN saldo_anterior FLOAT;",
        "ALTER TABLE movimientos_financieros ADD COLUMN saldo_posterior FLOAT;",
        "ALTER TABLE movimientos_financieros ADD COLUMN autorizado_por VARCHAR;",
        "ALTER TABLE movimientos_financieros ADD COLUMN reverso_de_id INTEGER;",
        "ALTER TABLE sesiones_caja ADD COLUMN monto_trasladado_fondo FLOAT DEFAULT 0.0;",
        "ALTER TABLE sesiones_caja ADD COLUMN monto_retirado_cierre FLOAT DEFAULT 0.0;",
        "ALTER TABLE sesiones_caja ADD COLUMN destino_retiro_cierre VARCHAR;",
        "ALTER TABLE sesiones_caja ADD COLUMN monto_reservado_cambio FLOAT DEFAULT 0.0;",
        "ALTER TABLE gastos ADD COLUMN origen_modulo VARCHAR DEFAULT 'GASTOS';",
        "ALTER TABLE gastos ADD COLUMN origen_fondo VARCHAR;",
        "ALTER TABLE gastos ADD COLUMN autorizado_por VARCHAR;",
        "ALTER TABLE gastos ADD COLUMN fecha_registro VARCHAR;",
        "ALTER TABLE liquidaciones ADD COLUMN tipo_operacion VARCHAR DEFAULT 'LIQUIDACION_TOTAL';",
        "ALTER TABLE liquidaciones ADD COLUMN codigo_pago VARCHAR;",
        "ALTER TABLE liquidaciones ADD COLUMN fecha_movimiento VARCHAR;",
        "ALTER TABLE liquidaciones ADD COLUMN hora_movimiento VARCHAR;",
        "ALTER TABLE liquidaciones ADD COLUMN cuenta_afectada VARCHAR;",
        "ALTER TABLE liquidaciones ADD COLUMN origen_fondo VARCHAR DEFAULT 'CAJA_FISICA';",
        "ALTER TABLE liquidaciones ADD COLUMN autorizado_por VARCHAR;",
        "ALTER TABLE liquidaciones ADD COLUMN sesion_caja_id INTEGER;",
        "ALTER TABLE liquidaciones ADD COLUMN gasto_id INTEGER;",
        "ALTER TABLE liquidaciones ADD COLUMN movimiento_financiero_id INTEGER;",
        "ALTER TABLE liquidaciones ADD COLUMN movimiento_caja_id INTEGER;",
        "ALTER TABLE compras_inventario ADD COLUMN tipo_pago VARCHAR DEFAULT 'Contado';",
        "ALTER TABLE compras_inventario ADD COLUMN metodo_pago VARCHAR DEFAULT 'Efectivo';",
        f"ALTER TABLE compras_inventario ADD COLUMN generar_cuenta_por_pagar BOOLEAN DEFAULT {_bool_false};",
        "ALTER TABLE compras_inventario ADD COLUMN sesion_caja_id INTEGER;",
        "ALTER TABLE liquidaciones_proveedores ADD COLUMN dinero_de_mas FLOAT DEFAULT 0.0;",
        "ALTER TABLE liquidaciones_proveedores ADD COLUMN monto_ajustado FLOAT DEFAULT 0.0;",
        "ALTER TABLE liquidaciones_proveedores ADD COLUMN fecha_registro VARCHAR;",
        "ALTER TABLE liquidaciones_proveedores ADD COLUMN origen_fondo VARCHAR DEFAULT 'CAJA_FISICA';",
        "ALTER TABLE liquidaciones_proveedores ADD COLUMN autorizado_por VARCHAR;",
        f"""CREATE TABLE IF NOT EXISTS fondos_financieros (
            id {_pk_auto},
            codigo VARCHAR UNIQUE NOT NULL,
            nombre VARCHAR NOT NULL,
            tipo_fondo VARCHAR NOT NULL,
            saldo_actual FLOAT NOT NULL DEFAULT 0.0,
            numero_cuenta VARCHAR,
            entidad_bancaria VARCHAR,
            es_principal BOOLEAN DEFAULT {_bool_true},
            activo BOOLEAN DEFAULT {_bool_true},
            descripcion VARCHAR,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );""",
        f"""CREATE TABLE IF NOT EXISTS movimientos_fondos (
            id {_pk_auto},
            codigo_movimiento VARCHAR UNIQUE NOT NULL,
            fecha VARCHAR NOT NULL,
            hora VARCHAR NOT NULL,
            fecha_registro VARCHAR,
            tipo_movimiento VARCHAR NOT NULL,
            fondo_id INTEGER NOT NULL,
            fondo_codigo VARCHAR NOT NULL,
            fondo_destino_codigo VARCHAR,
            direccion VARCHAR NOT NULL,
            monto FLOAT NOT NULL DEFAULT 0.0,
            saldo_anterior FLOAT NOT NULL DEFAULT 0.0,
            saldo_posterior FLOAT NOT NULL DEFAULT 0.0,
            concepto VARCHAR NOT NULL,
            motivo VARCHAR,
            referencia_documento VARCHAR,
            modulo_origen VARCHAR NOT NULL,
            entidad_origen_id VARCHAR,
            usuario VARCHAR NOT NULL,
            autorizado_por VARCHAR,
            estado VARCHAR DEFAULT 'Aplicado',
            reverso_de_id INTEGER,
            estado_sincronizacion VARCHAR DEFAULT 'SINCRONIZADO',
            idempotency_key VARCHAR UNIQUE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );""",
        f"""CREATE TABLE IF NOT EXISTS ajustes_liquidaciones_proveedores (
            id {_pk_auto},
            numero_ajuste VARCHAR UNIQUE NOT NULL,
            liquidacion_id INTEGER NOT NULL,
            numero_recibo VARCHAR NOT NULL,
            proveedor_id INTEGER NOT NULL,
            proveedor_nombre VARCHAR NOT NULL,
            monto_ajuste FLOAT NOT NULL,
            fecha_movimiento VARCHAR NOT NULL,
            hora_movimiento VARCHAR NOT NULL,
            fecha_registro VARCHAR NOT NULL,
            usuario VARCHAR NOT NULL,
            motivo VARCHAR NOT NULL,
            estado VARCHAR DEFAULT 'Aplicado',
            idempotency_key VARCHAR UNIQUE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );""",
        f"""CREATE TABLE IF NOT EXISTS auditoria_liquidaciones (
            id {_pk_auto},
            liquidacion_id INTEGER NOT NULL,
            numero_recibo VARCHAR NOT NULL,
            proveedor_id INTEGER NOT NULL,
            proveedor_nombre VARCHAR NOT NULL,
            accion VARCHAR NOT NULL,
            fecha_anterior VARCHAR,
            fecha_nueva VARCHAR,
            monto FLOAT,
            usuario VARCHAR NOT NULL,
            motivo VARCHAR NOT NULL,
            fecha_registro VARCHAR NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );""",
        f"""CREATE TABLE IF NOT EXISTS ajustes_saldos_proveedores (
            id {_pk_auto},
            numero_ajuste VARCHAR UNIQUE NOT NULL,
            proveedor_id INTEGER NOT NULL,
            proveedor_nombre VARCHAR NOT NULL,
            tipo_ajuste VARCHAR NOT NULL,
            saldo_anterior FLOAT NOT NULL,
            monto_ajustado FLOAT NOT NULL,
            saldo_nuevo FLOAT NOT NULL,
            motivo VARCHAR NOT NULL,
            usuario VARCHAR NOT NULL,
            fecha VARCHAR NOT NULL,
            hora VARCHAR NOT NULL,
            fecha_registro VARCHAR NOT NULL,
            estado VARCHAR DEFAULT 'Aplicado',
            idempotency_key VARCHAR UNIQUE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );""",
        f"""CREATE TABLE IF NOT EXISTS auditoria_reconciliacion_financiera (
            id {_pk_auto},
            fecha_ejecucion VARCHAR NOT NULL,
            usuario VARCHAR NOT NULL,
            motivo VARCHAR NOT NULL,
            tipo_hallazgo VARCHAR NOT NULL,
            modulo_origen VARCHAR NOT NULL,
            referencia_origen VARCHAR,
            monto FLOAT DEFAULT 0.0,
            accion_tomada VARCHAR NOT NULL,
            backup_path VARCHAR,
            detalles_json VARCHAR,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );""",
    ]
    for stmt in migraciones_sql:
        try:
            async with db_mod.engine.begin() as conn:
                await conn.execute(text(stmt))
        except Exception as e_stmt:
            if not _is_benign_ddl_error(e_stmt):
                logger.critical("Error fatal irrecuperable en DDL de arranque (%s): %s", stmt[:60], e_stmt)
                raise MigrationError(f"Error fatal de base de datos durante arranque ({stmt[:60]}): {e_stmt}") from e_stmt

    try:
        async with db_mod.engine.begin() as conn:
            await conn.execute(
                text(
                    """
                    DELETE FROM cola_turno
                    WHERE usuario_id IN (
                        SELECT id FROM usuarios WHERE LOWER(rol) <> 'operario'
                    );
                    """
                )
            )
    except Exception as e_cola:
        logger.warning("Aviso limpiando usuarios no-operarios de cola_turno: %s", e_cola)

    from .models.terminal import Terminal
    from .models.usuario import Usuario
    from .middleware.auth import hash_password, validar_password_fuerte_servidor

    async with db_mod.SessionLocal() as session:
        result = await session.execute(select(Terminal).where(Terminal.nombre == "CAJA-01"))
        if not result.scalars().first():
            session.add(Terminal(nombre="CAJA-01", descripcion="Caja Principal (Servidor)"))
            session.add(Terminal(nombre="CAJA-02", descripcion="Caja Secundaria"))
            await session.commit()

    await _sincronizar_usuarios_locales()

    # Política de seguridad estricta: NUNCA sembrar contraseñas universales (admin/admin123).
    # En instalaciones limpias sin administrador, solo se crea si VMPOS_ADMIN_PASSWORD
    # se define explícitamente en el entorno con clave fuerte; de lo contrario, el sistema
    # espera activación de un solo uso mediante POST /auth/bootstrap-admin.
    async with db_mod.SessionLocal() as session:
        from sqlalchemy import func as _sqlfunc
        admin_res = await session.execute(
            select(Usuario).where(_sqlfunc.lower(Usuario.rol).in_(("administrador", "admin")))
        )
        if not admin_res.scalars().first():
            env_pwd = (os.environ.get("VMPOS_ADMIN_PASSWORD") or "").strip()
            env_usr = (os.environ.get("VMPOS_ADMIN_USER") or "admin").strip() or "admin"
            if env_pwd:
                ok_pwd, msg_pwd = validar_password_fuerte_servidor(env_pwd)
                if not ok_pwd:
                    logger.critical("VMPOS_ADMIN_PASSWORD rechazada por política de seguridad: %s", msg_pwd)
                    raise RuntimeError(f"VMPOS_ADMIN_PASSWORD insegura: {msg_pwd}")
                session.add(
                    Usuario(
                        nombre="Administrador",
                        apellidos="Principal",
                        documento=None,
                        usuario=env_usr,
                        password_hash=hash_password(env_pwd),
                        rol="Administrador",
                        tipo_remuneracion="Fija",
                        estado="Activo",
                        requiere_cambio_password=False,
                    )
                )
                await session.commit()
                logger.info("Administrador inicial '%s' aprovisionado mediante VMPOS_ADMIN_PASSWORD.", env_usr)
            else:
                logger.info(
                    "Sistema sin administrador inicial. Esperando activación segura vía POST /auth/bootstrap-admin."
                )

    async with db_mod.SessionLocal() as cfg_session:
        await obtener_o_crear_config_negocio(cfg_session)

    # Sincronización aditiva de catálogo y auditoría forense reversible de datos históricos
    await sincronizar_y_auditar_datos_historicos()


@app.get("/api/health")
@app.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)):
    try:
        await db.execute(text("SELECT 1"))
        cfg = await obtener_o_crear_config_negocio(db)
    except Exception as exc:
        logger.error("Fallo en health check de base de datos: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="Base de datos del servidor temporalmente no disponible.",
        )
    modo_db = "postgresql" if "postgresql" in settings.DATABASE_URL else "sqlite"
    return {
        "status": "ok",
        "app": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "database": "connected",
        "modo_db": modo_db,
        "nombre_negocio": cfg.nombre_negocio,
        "tiene_logo": bool(cfg.logo_base64),
        "logo_hash": cfg.logo_hash or "",
        "config_updated_at": cfg.updated_at.isoformat() if cfg.updated_at else "",
    }


@app.get("/")
async def root():
    return {"app": settings.APP_NAME, "version": settings.APP_VERSION, "status": "ok"}


from fastapi.responses import FileResponse, HTMLResponse


@app.get("/descargar", response_class=HTMLResponse)
async def pagina_descargas():
    html_content = """
    <!DOCTYPE html>
    <html lang="es">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Centro de Descargas VmPOS</title>
        <style>
            body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background: #0F172A; color: #F8FAFC; text-align: center; padding: 40px 20px; }
            .card { background: #1E293B; border-radius: 12px; max-width: 550px; margin: 0 auto; padding: 30px; box-shadow: 0 10px 25px rgba(0,0,0,0.5); border: 1px solid #334155; }
            h1 { color: #38BDF8; margin-bottom: 8px; font-size: 24px; }
            p { color: #94A3B8; margin-bottom: 25px; font-size: 14px; }
            .btn { display: block; background: #0284C7; color: white; text-decoration: none; padding: 14px 20px; border-radius: 8px; margin: 12px 0; font-weight: bold; font-size: 15px; transition: background 0.2s; }
            .btn:hover { background: #0369A1; }
            .btn-sec { background: #334155; color: #E2E8F0; }
            .btn-sec:hover { background: #475569; }
            .badge { font-size: 12px; background: rgba(255,255,255,0.2); padding: 2px 8px; border-radius: 10px; margin-left: 6px; }
        </style>
    </head>
    <body>
        <div class="card">
            <h1>🚀 Descargas VmPOS (v4.1.13)</h1>
            <p>Selecciona tu sistema operativo para descargar el instalador directo.</p>
            <a class="btn" href="/descargar/windows">🪟 Descargar Instalador Windows (.exe) <span class="badge">Oficial</span></a>
            <a class="btn btn-sec" href="/descargar/windows-portable">📦 Descargar Windows Portátil (.zip) <span class="badge">Portable</span></a>
            <a class="btn" style="background:#0F766E;" href="/descargar/mac">🍏 Descargar Instalador macOS (.dmg) <span class="badge">Universal</span></a>
        </div>
    </body>
    </html>
    """
    return HTMLResponse(content=html_content)


@app.get("/descargar/windows")
async def descargar_windows():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for f_nom in ("VmPOS_Setup_v4.1.13.exe", "VmPOS_Setup_v4.1.12.exe", "VmPOS_Setup_v4.1.11.exe", "VmPOS_Setup_v4.1.10.exe", "VmPOS_Setup_v4.1.9.exe", "VmPOS_Setup_v4.1.8.exe", "VmPOS_Setup_v4.1.7.exe", "VmPOS_Setup_v4.1.6.exe", "VmPOS_Setup_v4.1.5.exe", "VmPOS_Setup_v4.1.4.exe", "VmPOS_Setup_v4.1.3.exe", "VmPOS_Setup_v4.1.2.exe", "VmPOS_Setup_v4.1.0.exe"):
        path = os.path.join(root, "dist", f_nom)
        if os.path.exists(path):
            return FileResponse(path, filename=f_nom, media_type="application/vnd.microsoft.portable-executable")
    raise HTTPException(status_code=404, detail="Instalador de Windows no encontrado")


@app.get("/descargar/windows-portable")
async def descargar_windows_portable():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "dist", "VmPOS_Windows_Portable.zip")
    if os.path.exists(path):
        return FileResponse(path, filename="VmPOS_Windows_Portable.zip", media_type="application/zip")
    raise HTTPException(status_code=404, detail="Paquete Windows portátil no encontrado")


@app.get("/descargar/mac")
async def descargar_mac():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "dist", "VmPOS_macOS_Instalador.dmg")
    if os.path.exists(path):
        return FileResponse(path, filename="VmPOS_macOS_Instalador.dmg", media_type="application/x-apple-diskimage")
    raise HTTPException(status_code=404, detail="Instalador macOS no encontrado")
