#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Test de verificación de flujo completo:
1. Entrada / Compra de mercancía (ej. 15 paquetes x 500 unidades = 7.500 unidades).
2. Reflejo inmediato en existencias de Bodega / Vitrina.
3. Ajuste de conteo físico en Bodega.
4. Traslado de Bodega a inventario individual de trabajador.
5. Verificación de integridad en Kárdex (movimientos_inventario) sin errores 500 ni OperationalError.
"""

import asyncio
import os
import sqlite3
import unittest
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from sqlalchemy.future import select

from server.database import Base, asegurar_migraciones_sqlite
from server.models.producto import Producto
from server.models.inventario import MovimientoInventario, CompraInventario, DetalleCompra
from server.models.usuario import Usuario
from server.models.proveedor import Proveedor
from server.routers.inventario_central import (
    registrar_compra_endpoint,
    registrar_ajuste_endpoint,
    crear_articulo_endpoint,
    ejecutar_traslado_endpoint,
)
from server.schemas.inventario import (
    CompraCreate,
    ItemCompraCreate,
    AjusteInventarioCreate,
    ArticuloCatalogoCreate,
    TrasladoCreate,
)
from interface.materiales_manager import trasladar_bodega_a_operario


class TestCompraAjusteStockFlow(unittest.TestCase):
    def setUp(self):
        self.db_path = "/tmp/test_compra_ajuste_flow.db"
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

        # Crear esquema base
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            CREATE TABLE productos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                codigo TEXT UNIQUE,
                nombre TEXT,
                descripcion TEXT,
                categoria_id INTEGER,
                categoria TEXT DEFAULT 'General',
                marca TEXT DEFAULT '',
                unidad_medida TEXT DEFAULT 'Unidad',
                precio_costo REAL DEFAULT 0.0,
                costo REAL DEFAULT 0.0,
                precio_venta REAL DEFAULT 0.0,
                precio REAL DEFAULT 0.0,
                tipo_producto TEXT DEFAULT 'Producto',
                stock REAL DEFAULT 0.0,
                stock_minimo REAL DEFAULT 0.0,
                stock_bodega REAL DEFAULT 0.0,
                stock_vitrina REAL DEFAULT 0.0,
                stock_minimo_bodega REAL DEFAULT 5.0,
                stock_minimo_vitrina REAL DEFAULT 3.0,
                proveedor_id INTEGER,
                codigo_barras TEXT DEFAULT '',
                imagen_url TEXT DEFAULT '',
                precio_variable INTEGER DEFAULT 0,
                porcentaje_comision REAL DEFAULT 0.0,
                es_material INTEGER DEFAULT 1,
                presentacion_defecto TEXT DEFAULT 'Paquete',
                factor_conversion_defecto REAL DEFAULT 500.0,
                unidad_consumo_defecto TEXT DEFAULT 'Unidad',
                estado TEXT DEFAULT 'Activo',
                created_at TIMESTAMP,
                updated_at TIMESTAMP
            );
        """)
        conn.execute("""
            CREATE TABLE proveedores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nombre TEXT NOT NULL,
                telefono TEXT DEFAULT '',
                saldo_acumulado REAL DEFAULT 0.0,
                documento_nit TEXT DEFAULT '',
                email TEXT DEFAULT '',
                direccion TEXT DEFAULT '',
                contacto TEXT DEFAULT '',
                estado TEXT DEFAULT 'Activo',
                total_ventas REAL DEFAULT 0.0,
                total_comisiones REAL DEFAULT 0.0,
                total_pagado REAL DEFAULT 0.0
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS usuarios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario TEXT UNIQUE NOT NULL,
                clave TEXT NOT NULL,
                rol TEXT NOT NULL DEFAULT 'Administrador',
                nombre TEXT DEFAULT 'Admin',
                apellidos TEXT DEFAULT 'Sistema',
                documento TEXT DEFAULT '00000',
                estado TEXT DEFAULT 'Activo'
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER,
                usuario_nombre TEXT,
                terminal_id INTEGER,
                terminal_nombre TEXT,
                accion TEXT,
                modulo TEXT,
                tabla_afectada TEXT,
                registro_id TEXT,
                valor_anterior TEXT,
                valor_nuevo TEXT,
                descripcion TEXT,
                ip_address TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        conn.execute("INSERT INTO usuarios (id, usuario, clave, rol, nombre) VALUES (1, 'admin', 'pass', 'Administrador', 'Admin');")
        conn.execute("INSERT INTO proveedores (id, nombre) VALUES (1, 'omara');")
        conn.execute("""
            INSERT INTO productos (id, codigo, nombre, es_material, unidad_medida, stock_bodega, stock_vitrina, stock, precio_costo, costo)
            VALUES (1, '00001', 'Rexma Carta', 1, 'Unidad', 0.0, 0.0, 0.0, 30.0, 30.0);
        """)
        conn.commit()
        conn.close()

        # Ejecutar migración completa
        asegurar_migraciones_sqlite(f"sqlite:///{self.db_path}")

    def tearDown(self):
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_compra_7500_unidades_ajuste_y_traslado(self):
        async def _run():
            url = f"sqlite+aiosqlite:///{self.db_path}"
            engine = create_async_engine(url)
            Session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

            async with Session() as db:
                user = Usuario(id=1, usuario="admin", rol="Administrador", nombre="Admin")

                # 1. Registrar Compra de 15 Paquetes x 500 unidades = 7.500 unidades ingresando a BODEGA
                req_compra = CompraCreate(
                    proveedor_id=1,
                    proveedor_nombre="omara",
                    doc_referencia="FAC-REXMA-01",
                    ubicacion_destino="BODEGA",
                    usuario="admin",
                    observaciones="Compra 15 paquetes Rexma Carta",
                    items=[
                        ItemCompraCreate(
                            producto_id=1,
                            codigo="00001",
                            unidad_compra="Paquete",
                            factor_conversion=500.0,
                            cantidad_comprada=15.0,
                            costo_unidad_compra=15000.0,
                            subtotal=225000.0
                        )
                    ]
                )
                res_cp = await registrar_compra_endpoint(req_compra, db=db, current_user=user)
                self.assertEqual(res_cp["total"], 225000.0)
                self.assertIn("numero_compra", res_cp)

                # 2. Verificar que el producto quedó con 7.500 unidades en BODEGA
                prod = (await db.execute(select(Producto).where(Producto.codigo == "00001"))).scalars().first()
                self.assertIsNotNone(prod)
                self.assertEqual(prod.stock_bodega, 7500.0)
                self.assertEqual(prod.stock, 7500.0)
                self.assertEqual(prod.precio_costo, 30.0)

                # 3. Aplicar Ajuste de Conteo Físico en BODEGA a 1.500 unidades
                req_aj = AjusteInventarioCreate(
                    codigo_o_id="00001",
                    ubicacion="BODEGA",
                    conteo_fisico=1500.0,
                    usuario="admin",
                    motivo="Ajuste a 1.500 unidades reales"
                )
                res_aj = await registrar_ajuste_endpoint(req_aj, db=db, current_user=user)
                self.assertEqual(res_aj["stock_nuevo"], 1500.0)
                self.assertEqual(res_aj["diferencia"], -6000.0)
                self.assertEqual(res_aj["tipo_ajuste"], "AJUSTE_NEGATIVO")

                # Verificar stock actualizado
                await db.refresh(prod)
                self.assertEqual(prod.stock_bodega, 1500.0)
                self.assertEqual(prod.stock, 1500.0)

                # 4. Verificar que en MovimientoInventario se guardaron ambos registros
                res_movs = (await db.execute(select(MovimientoInventario).where(MovimientoInventario.codigo_producto == "00001"))).scalars().all()
                self.assertEqual(len(res_movs), 2)
                self.assertEqual(res_movs[0].tipo, "ENTRADA_COMPRA")
                self.assertEqual(res_movs[0].tipo_movimiento, "ENTRADA_COMPRA")
                self.assertEqual(res_movs[0].cantidad, 7500.0)

                self.assertEqual(res_movs[1].tipo, "AJUSTE_NEGATIVO")
                self.assertEqual(res_movs[1].tipo_movimiento, "AJUSTE_NEGATIVO")
                self.assertEqual(res_movs[1].cantidad, 6000.0)

            await engine.dispose()

        asyncio.run(_run())

        # 5. Probar Traslado de Bodega a Trabajador usando SQLite directo
        import interface.materiales_manager as mm
        orig_conectar = mm.conectar_db
        mm.conectar_db = lambda: sqlite3.connect(self.db_path)

        try:
            res_traslado = trasladar_bodega_a_operario(
                producto_id=1,
                usuario_destino="admin",
                cantidad_unidades=100.0,
                usuario_responsable="admin",
                observaciones="Entrega para produccion"
            )
            self.assertTrue(res_traslado["ok"])
            self.assertEqual(res_traslado["saldo_bodega_restante"], 1400.0)
            self.assertEqual(res_traslado["saldo_operario_nuevo"], 100.0)

            # Verificar en base de datos
            c = sqlite3.connect(self.db_path)
            cur = c.cursor()
            cur.execute("SELECT stock_bodega, stock FROM productos WHERE id = 1")
            sb, st = cur.fetchone()
            self.assertEqual(sb, 1400.0)
            self.assertEqual(st, 1400.0)

            cur.execute("SELECT stock_disponible, total_recibido FROM inventario_operarios WHERE usuario_nombre = 'admin' AND producto_id = 1")
            s_op, tot_rec = cur.fetchone()
            self.assertEqual(s_op, 100.0)
            self.assertEqual(tot_rec, 100.0)
            c.close()
        finally:
            mm.conectar_db = orig_conectar

    def test_ajuste_y_movimientos_con_terminal_not_null(self):
        """Regresión: ajuste, alta y traslado persisten terminal_id/usuario_id NOT NULL sin IntegrityError."""
        strict_db = "/tmp/test_mov_inv_not_null.db"
        if os.path.exists(strict_db):
            os.remove(strict_db)

        conn = sqlite3.connect(strict_db)
        conn.executescript("""
            CREATE TABLE terminales (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nombre TEXT UNIQUE NOT NULL,
                descripcion TEXT,
                estado TEXT DEFAULT 'Activo'
            );
            CREATE TABLE categorias (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nombre TEXT UNIQUE NOT NULL,
                tipo TEXT DEFAULT 'Ambos',
                estado TEXT DEFAULT 'Activo'
            );
            CREATE TABLE proveedores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nombre TEXT NOT NULL
            );
            CREATE TABLE usuarios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                rol TEXT NOT NULL DEFAULT 'Administrador',
                nombre TEXT DEFAULT 'Admin',
                apellidos TEXT DEFAULT 'Principal',
                estado TEXT DEFAULT 'Activo'
            );
            CREATE TABLE productos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                codigo TEXT UNIQUE,
                nombre TEXT,
                descripcion TEXT,
                categoria_id INTEGER,
                categoria TEXT DEFAULT 'General',
                marca TEXT DEFAULT '',
                unidad_medida TEXT DEFAULT 'Unidad',
                precio_costo REAL DEFAULT 0.0,
                costo REAL DEFAULT 0.0,
                precio_venta REAL DEFAULT 0.0,
                precio REAL DEFAULT 0.0,
                tipo_producto TEXT DEFAULT 'Producto',
                stock REAL DEFAULT 0.0,
                stock_minimo REAL DEFAULT 0.0,
                stock_bodega REAL DEFAULT 0.0,
                stock_vitrina REAL DEFAULT 0.0,
                stock_minimo_bodega REAL DEFAULT 5.0,
                stock_minimo_vitrina REAL DEFAULT 3.0,
                proveedor_id INTEGER,
                codigo_barras TEXT DEFAULT '',
                imagen_url TEXT DEFAULT '',
                precio_variable INTEGER DEFAULT 0,
                porcentaje_comision REAL DEFAULT 0.0,
                es_material INTEGER DEFAULT 0,
                presentacion_defecto TEXT DEFAULT 'Paquete',
                factor_conversion_defecto REAL DEFAULT 1.0,
                unidad_consumo_defecto TEXT DEFAULT 'Unidad',
                estado TEXT DEFAULT 'Activo',
                created_at TIMESTAMP,
                updated_at TIMESTAMP
            );
            CREATE TABLE servicios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                codigo TEXT UNIQUE NOT NULL,
                nombre TEXT NOT NULL
            );
            CREATE TABLE movimientos_inventario (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                producto_id INTEGER NOT NULL,
                tipo VARCHAR NOT NULL,
                cantidad FLOAT NOT NULL,
                stock_anterior FLOAT NOT NULL,
                stock_nuevo FLOAT NOT NULL,
                referencia VARCHAR,
                usuario_id INTEGER NOT NULL,
                terminal_id INTEGER NOT NULL,
                observacion VARCHAR,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                fecha VARCHAR,
                hora VARCHAR,
                codigo_producto VARCHAR,
                nombre_producto VARCHAR,
                unidad_medida VARCHAR DEFAULT 'Unidad',
                ubicacion_origen VARCHAR DEFAULT '',
                ubicacion_destino VARCHAR DEFAULT '',
                stock_origen_ant FLOAT DEFAULT 0.0,
                stock_origen_des FLOAT DEFAULT 0.0,
                stock_destino_ant FLOAT DEFAULT 0.0,
                stock_destino_des FLOAT DEFAULT 0.0,
                costo_unitario FLOAT DEFAULT 0.0,
                valor_total FLOAT DEFAULT 0.0,
                usuario_nombre VARCHAR DEFAULT '',
                estado VARCHAR DEFAULT 'Completado',
                tipo_movimiento TEXT,
                usuario TEXT DEFAULT 'Administrador',
                observaciones TEXT DEFAULT '',
                idempotency_key TEXT UNIQUE,
                FOREIGN KEY(producto_id) REFERENCES productos(id),
                FOREIGN KEY(usuario_id) REFERENCES usuarios(id),
                FOREIGN KEY(terminal_id) REFERENCES terminales(id)
            );
            CREATE TABLE traslados_inventario (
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
                usuario TEXT NOT NULL,
                estado TEXT DEFAULT 'Completado',
                observaciones TEXT,
                idempotency_key TEXT UNIQUE,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                usuario_nombre TEXT,
                terminal_id INTEGER,
                terminal_nombre TEXT,
                accion TEXT,
                modulo TEXT,
                tabla_afectada TEXT,
                registro_id TEXT,
                valor_anterior TEXT,
                valor_nuevo TEXT,
                descripcion TEXT,
                ip_address TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO terminales (id, nombre, descripcion) VALUES (1, 'CAJA-01', 'Principal');
            INSERT INTO usuarios (id, usuario, password_hash, rol, nombre, apellidos)
            VALUES (1, 'admin', 'hash', 'Administrador', 'Admin', 'Principal');
        """)
        conn.commit()
        conn.close()

        async def _run_strict():
            url = f"sqlite+aiosqlite:///{strict_db}"
            engine = create_async_engine(url)
            Session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            async with Session() as db:
                user = Usuario(id=1, usuario="admin", rol="Administrador", nombre="Admin", apellidos="Principal")
                res_cat = await crear_articulo_endpoint(
                    ArticuloCatalogoCreate(
                        codigo="00010",
                        nombre="Producto Estricto",
                        tipo_producto="Fisico",
                        precio=10000.0,
                        costo=5000.0,
                        stock_bodega=10.0,
                        stock_vitrina=0.0,
                    ),
                    db=db,
                    current_user=user,
                )
                self.assertEqual(res_cat["codigo"], "00010")

                res_aj = await registrar_ajuste_endpoint(
                    AjusteInventarioCreate(
                        codigo_o_id="00010",
                        ubicacion="BODEGA",
                        conteo_fisico=19.0,
                        usuario="Admin Principal",
                        motivo="Conteo físico",
                    ),
                    db=db,
                    current_user=user,
                )
                self.assertEqual(res_aj["stock_nuevo"], 19.0)
                self.assertEqual(res_aj["tipo_ajuste"], "AJUSTE_POSITIVO")

                res_tr = await ejecutar_traslado_endpoint(
                    TrasladoCreate(
                        codigo_o_id="00010",
                        origen="BODEGA",
                        destino="VITRINA",
                        cantidad=4.0,
                        observaciones="Reposición vitrina",
                    ),
                    db=db,
                    current_user=user,
                )
                self.assertEqual(res_tr["stock_bodega"], 15.0)
                self.assertEqual(res_tr["stock_vitrina"], 4.0)

                movs = (await db.execute(select(MovimientoInventario).where(MovimientoInventario.codigo_producto == "00010"))).scalars().all()
                self.assertEqual(len(movs), 3)
                for m in movs:
                    self.assertIsNotNone(m.terminal_id)
                    self.assertGreaterEqual(m.terminal_id, 1)
                    self.assertIsNotNone(m.usuario_id)
                    self.assertGreaterEqual(m.usuario_id, 1)
            await engine.dispose()

        try:
            asyncio.run(_run_strict())
        finally:
            if os.path.exists(strict_db):
                os.remove(strict_db)


if __name__ == "__main__":
    unittest.main()
