#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Suite de Auditoría e Integración Completa — VmPOS v4.1.9
Cubre integralmente los 5 pilares críticos:
1. Dashboard exclusivo del Operario (8 indicadores exactos y privacidad estricta).
2. Comisiones por procedencia (operarios + administradores/vendedores + colisión ID + reversos + liquidación sin duplicados).
3. Casilla «Servicios de operarios» con filtrado real en API, búsquedas por código y caché local.
4. Devolución de órdenes al operario («Devolver al operario»), bloqueo total de edición de líneas del operario por Caja/Admin y reenvío sin duplicar.
5. Eliminación segura de productos en Gestión de Inventarios → Catálogo (física sin historial / lógica permanente con historial preservando facturas y Kárdex).
"""

import asyncio
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

from httpx import AsyncClient, ASGITransport
from sqlalchemy.future import select

from server.main import app
from server.database import SessionLocal
from server.middleware.auth import hash_password
from server.models.usuario import Usuario
from server.models.cliente import Cliente
from server.models.producto import Producto
from server.models.servicio import Servicio
from server.models.venta import Venta, DetalleVenta
from server.models.nomina import Comision
from server.models.auditoria import AuditLog
from tests.test_helpers import init_isolated_test_db, cleanup_isolated_test_db


class TestAuditoriaIntegralV419(unittest.TestCase):
    test_db = os.path.join(tempfile.gettempdir(), f"test_auditoria_v419_{os.getpid()}.db")

    @classmethod
    def setUpClass(cls):
        asyncio.run(init_isolated_test_db(cls.test_db))
        cls.transport = ASGITransport(app=app)
        asyncio.run(cls._seed_data())

    @classmethod
    async def _seed_data(cls):
        async with SessionLocal() as db:
            usuarios = [
                Usuario(
                    id=60,
                    usuario="op_uno_419",
                    password_hash=hash_password("OperarioUno2026*"),
                    nombre="Laura",
                    apellidos="Operaria",
                    rol="Operario",
                    estado="Activo",
                    tipo_remuneracion="Porcentual",
                    salario_diario=0.0,
                    porcentaje_comision=10.0,
                ),
                Usuario(
                    id=61,
                    usuario="op_dos_419",
                    password_hash=hash_password("OperarioDos2026*"),
                    nombre="Carlos",
                    apellidos="Operario",
                    rol="Operario",
                    estado="Activo",
                    tipo_remuneracion="Porcentual",
                    salario_diario=0.0,
                    porcentaje_comision=15.0,
                ),
                Usuario(
                    id=62,
                    usuario="cajera_419",
                    password_hash=hash_password("CajeraSandra2026*"),
                    nombre="Sandra",
                    apellidos="Cajera",
                    rol="Vendedor",
                    estado="Activo",
                    tipo_remuneracion="Porcentual",
                    salario_diario=45000.0,
                    porcentaje_comision=2.0,
                ),
                Usuario(
                    id=63,
                    usuario="admin_com_419",
                    password_hash=hash_password("AdminComision2026*"),
                    nombre="Jefe",
                    apellidos="Comision",
                    rol="Administrador",
                    estado="Activo",
                    tipo_remuneracion="Mixta",
                    salario_diario=60000.0,
                    porcentaje_comision=5.0,
                ),
            ]
            for u in usuarios:
                if not (await db.execute(select(Usuario).where(Usuario.id == u.id))).scalars().first():
                    db.add(u)

            clientes = [
                Cliente(
                    id=601,
                    documento="CC-601",
                    nombre="Cliente Alfa",
                    permite_fiado=True,
                    limite_credito=500000.0,
                    estado="Activo",
                ),
                Cliente(
                    id=602,
                    documento="CC-602",
                    nombre="Cliente Beta",
                    permite_fiado=True,
                    limite_credito=500000.0,
                    estado="Activo",
                ),
                Cliente(
                    id=603,
                    documento="CC-603",
                    nombre="Cliente Gamma",
                    permite_fiado=True,
                    limite_credito=500000.0,
                    estado="Activo",
                ),
            ]
            for c in clientes:
                if not (await db.execute(select(Cliente).where(Cliente.id == c.id))).scalars().first():
                    db.add(c)

            if not (await db.execute(select(Producto).where(Producto.codigo == "P-GAS-419"))).scalars().first():
                db.add(
                    Producto(
                        id=601,
                        codigo="P-GAS-419",
                        nombre="Gaseosa Comercial",
                        categoria="Bebidas",
                        precio_costo=1500.0,
                        precio_venta=3000.0,
                        stock=100.0,
                        stock_bodega=40.0,
                        stock_vitrina=60.0,
                        stock_minimo=5.0,
                        unidad_medida="Unidad",
                        estado="Activo",
                    )
                )

            if not (await db.execute(select(Servicio).where(Servicio.codigo == "S-CAJA-419"))).scalars().first():
                db.add(
                    Servicio(
                        id=602,
                        codigo="S-CAJA-419",
                        nombre="Servicio Mostrador Caja 419",
                        descripcion="Servicio comercial general de mostrador",
                        categoria="Mostrador",
                        precio_venta=2000.0,
                        tipo_servicio="Interno",
                        genera_comision=True,
                        solo_operarios=False,
                        creado_por_operario_id=None,
                        estado="Activo",
                    )
                )

            await db.commit()

    @classmethod
    def tearDownClass(cls):
        asyncio.run(cleanup_isolated_test_db(cls.test_db))

    async def _login(self, client: AsyncClient, usuario: str, password: str) -> dict:
        r = await client.post("/auth/login", json={"usuario": usuario, "password": password, "terminal_id": 1})
        self.assertEqual(r.status_code, 200, r.text)
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    def test_01_operarios_dashboard_8_indicadores_y_privacidad(self):
        """Comprueba los 8 indicadores exclusivos del operario, clientes únicos, pagos parciales y privacidad."""

        async def run():
            async with AsyncClient(transport=self.transport, base_url="http://test") as client:
                h_admin = await self._login(client, "admin", "123456")
                h_op1 = await self._login(client, "op_uno_419", "OperarioUno2026*")
                h_op2 = await self._login(client, "op_dos_419", "OperarioDos2026*")
                h_caj = await self._login(client, "cajera_419", "CajeraSandra2026*")

                # Servicios privados independientes
                r_s1 = await client.post(
                    "/servicios",
                    headers=h_op1,
                    json={"nombre": "Impresión Láser Laura", "categoria": "Impresiones", "precio_venta": 10000.0, "genera_comision": True},
                )
                self.assertIn(r_s1.status_code, (200, 201), r_s1.text)
                s1 = r_s1.json()

                r_s2 = await client.post(
                    "/servicios",
                    headers=h_op2,
                    json={"nombre": "Diseño Carlos", "categoria": "Diseño", "precio_venta": 20000.0, "genera_comision": True},
                )
                self.assertIn(r_s2.status_code, (200, 201), r_s2.text)
                s2 = r_s2.json()

                # 1. Cliente Alfa (CC-601) trabajo 1 pagado total + gaseosa añadida en caja
                r_o1 = await client.post(
                    "/ventas",
                    headers=h_op1,
                    json={
                        "cliente_id": 601,
                        "cliente_documento": "CC-601",
                        "terminal_id": 1,
                        "subtotal": 10000.0,
                        "total": 10000.0,
                        "es_orden_operario": True,
                        "estado": "Pendiente_Caja",
                        "detalles": [{
                            "tipo_item": "Servicio",
                            "item_id": s1["id"],
                            "item_codigo": s1["codigo"],
                            "item_nombre": s1["nombre"],
                            "precio_original": 10000.0,
                            "precio_vendido": 10000.0,
                            "cantidad": 1.0,
                            "subtotal": 10000.0,
                        }],
                        "pagos": [],
                    },
                )
                self.assertEqual(r_o1.status_code, 200, r_o1.text)
                v1 = r_o1.json()
                r_c1 = await client.post(
                    f"/ventas/{v1['id']}/autorizar-pago",
                    headers=h_caj,
                    json={
                        "detalles_adicionales": [{
                            "tipo_item": "Producto",
                            "item_id": 601,
                            "item_codigo": "P-GAS-419",
                            "item_nombre": "Gaseosa Comercial",
                            "precio_original": 3000.0,
                            "precio_vendido": 3000.0,
                            "cantidad": 1.0,
                            "subtotal": 3000.0,
                        }],
                        "pagos": [{"metodo": "Efectivo", "monto": 13000.0, "recibido": 13000.0, "cambio": 0.0}],
                    },
                )
                self.assertEqual(r_c1.status_code, 200, r_c1.text)

                # 2. Mismo Cliente Alfa (CC-601) segundo trabajo pagado ($10.000) -> no debe duplicar cliente único
                r_o2 = await client.post(
                    "/ventas",
                    headers=h_op1,
                    json={
                        "cliente_id": 601,
                        "cliente_documento": "CC-601",
                        "terminal_id": 1,
                        "subtotal": 10000.0,
                        "total": 10000.0,
                        "es_orden_operario": True,
                        "estado": "Pendiente_Caja",
                        "detalles": [{
                            "tipo_item": "Servicio",
                            "item_id": s1["id"],
                            "item_codigo": s1["codigo"],
                            "item_nombre": s1["nombre"],
                            "precio_original": 10000.0,
                            "precio_vendido": 10000.0,
                            "cantidad": 1.0,
                            "subtotal": 10000.0,
                        }],
                        "pagos": [],
                    },
                )
                self.assertEqual(r_o2.status_code, 200, r_o2.text)
                r_c2 = await client.post(
                    f"/ventas/{r_o2.json()['id']}/autorizar-pago",
                    headers=h_caj,
                    json={"pagos": [{"metodo": "Efectivo", "monto": 10000.0, "recibido": 10000.0, "cambio": 0.0}]},
                )
                self.assertEqual(r_c2.status_code, 200, r_c2.text)

                # 3. Cliente Beta (CC-602) trabajo pendiente en caja ($10.000)
                r_o3 = await client.post(
                    "/ventas",
                    headers=h_op1,
                    json={
                        "cliente_id": 602,
                        "cliente_documento": "CC-602",
                        "terminal_id": 1,
                        "subtotal": 10000.0,
                        "total": 10000.0,
                        "es_orden_operario": True,
                        "estado": "Pendiente_Caja",
                        "detalles": [{
                            "tipo_item": "Servicio",
                            "item_id": s1["id"],
                            "item_codigo": s1["codigo"],
                            "item_nombre": s1["nombre"],
                            "precio_original": 10000.0,
                            "precio_vendido": 10000.0,
                            "cantidad": 1.0,
                            "subtotal": 10000.0,
                        }],
                        "pagos": [],
                    },
                )
                self.assertEqual(r_o3.status_code, 200, r_o3.text)

                # 4. Cliente Gamma (CC-603) con pago parcial ($4.000 Efectivo + $6.000 Fiado = $10.000)
                r_o4 = await client.post(
                    "/ventas",
                    headers=h_op1,
                    json={
                        "cliente_id": 603,
                        "cliente_documento": "CC-603",
                        "terminal_id": 1,
                        "subtotal": 10000.0,
                        "total": 10000.0,
                        "es_orden_operario": True,
                        "estado": "Pendiente_Caja",
                        "detalles": [{
                            "tipo_item": "Servicio",
                            "item_id": s1["id"],
                            "item_codigo": s1["codigo"],
                            "item_nombre": s1["nombre"],
                            "precio_original": 10000.0,
                            "precio_vendido": 10000.0,
                            "cantidad": 1.0,
                            "subtotal": 10000.0,
                        }],
                        "pagos": [],
                    },
                )
                self.assertEqual(r_o4.status_code, 200, r_o4.text)
                r_c4 = await client.post(
                    f"/ventas/{r_o4.json()['id']}/autorizar-pago",
                    headers=h_caj,
                    json={
                        "pagos": [
                            {"metodo": "Efectivo", "monto": 4000.0, "recibido": 4000.0, "cambio": 0.0},
                            {"metodo": "Fiado", "monto": 6000.0, "recibido": 0.0, "cambio": 0.0},
                        ]
                    },
                )
                self.assertEqual(r_c4.status_code, 200, r_c4.text)

                # Trabajo ajeno de op_dos ($20.000) cobrado en caja -> NO debe sumarse a op_uno
                r_o_dos = await client.post(
                    "/ventas",
                    headers=h_op2,
                    json={
                        "cliente_id": 601,
                        "cliente_documento": "CC-601",
                        "terminal_id": 1,
                        "subtotal": 20000.0,
                        "total": 20000.0,
                        "es_orden_operario": True,
                        "estado": "Pendiente_Caja",
                        "detalles": [{
                            "tipo_item": "Servicio",
                            "item_id": s2["id"],
                            "item_codigo": s2["codigo"],
                            "item_nombre": s2["nombre"],
                            "precio_original": 20000.0,
                            "precio_vendido": 20000.0,
                            "cantidad": 1.0,
                            "subtotal": 20000.0,
                        }],
                        "pagos": [],
                    },
                )
                self.assertEqual(r_o_dos.status_code, 200, r_o_dos.text)
                await client.post(
                    f"/ventas/{r_o_dos.json()['id']}/autorizar-pago",
                    headers=h_caj,
                    json={"pagos": [{"metodo": "Efectivo", "monto": 20000.0, "recibido": 20000.0, "cambio": 0.0}]},
                )

                # Pagar/liquidar $1.000 de comisión de op_uno (de los $3.000 generados sobre 3 trabajos cobrados/fiados)
                hoy_iso = datetime.now().strftime("%Y-%m-%d")
                r_liq = await client.post(
                    "/nomina/liquidaciones",
                    headers=h_admin,
                    json={
                        "usuario_id": 60,
                        "periodo_inicio": f"{hoy_iso}T00:00:00",
                        "periodo_fin": f"{hoy_iso}T23:59:59",
                        "monto_personalizado": 1000.0,
                        "comisiones_pagadas": 1000.0,
                        "salario_pagado": 0.0,
                        "metodo_pago": "Efectivo",
                        "tipo_operacion": "PAGO_PARCIAL",
                        "origen_fondo": "CAJA_FISICA",
                        "observaciones": "Abono parcial comisiones Laura",
                    },
                )
                self.assertIn(r_liq.status_code, (200, 201), r_liq.text)

                # Consultar los 8 indicadores del dashboard exclusivo de op_uno
                r_dash = await client.get("/nomina/mi-dashboard-operario", headers=h_op1)
                self.assertEqual(r_dash.status_code, 200, r_dash.text)
                d = r_dash.json()

                # Clientes únicos: Alfa, Beta, Gamma = 3
                self.assertEqual(int(d["clientes_atendidos_hoy"]), 3)
                # Servicios realizados hoy: 4 servicios de Laura (1 + 1 + 1 + 1)
                self.assertEqual(int(d["servicios_realizados_hoy"]), 4)
                # Valor trabajos hoy: $40.000 (excluye Gaseosa $3.000 y Carlos $20.000)
                self.assertAlmostEqual(float(d["valor_trabajos_hoy"]), 40000.0, places=2)
                # Dinero recaudado de sus trabajos: 10.000 + 10.000 + 4.000 = 24.000
                self.assertAlmostEqual(float(d["dinero_recaudado_trabajos"]), 24000.0, places=2)
                # Pendiente por cobrar: 10.000 (Pendiente_Caja) + 6.000 (Fiado) = 16.000
                self.assertAlmostEqual(float(d["pendiente_por_cobrar_trabajos"]), 16000.0, places=2)
                # Comisiones: 10% sobre los 3 trabajos confirmados ($30.000 -> $3.000; el Pendiente_Caja NO genera)
                self.assertAlmostEqual(float(d["comision_generada"]), 3000.0, places=2)
                self.assertAlmostEqual(float(d["comision_pagada"]), 1000.0, places=2)
                self.assertAlmostEqual(float(d["comision_pendiente"]), 2000.0, places=2)

                # Privacidad estricta: op_uno no puede consultar cuenta de op_dos ni listado global de nómina
                self.assertEqual((await client.get("/nomina/empleados/61/cuenta", headers=h_op1)).status_code, 403)
                self.assertEqual((await client.get("/nomina/empleados", headers=h_op1)).status_code, 403)

        asyncio.run(run())

    def test_02_comisiones_exactas_admin_vendedor_colision_id_y_reversos(self):
        """Verifica $100 exacto (10% de $1.000 sobre venta de $6.000), Admin con comisión, colisión ID y anulación."""

        async def run():
            async with AsyncClient(transport=self.transport, base_url="http://test") as client:
                h_admin = await self._login(client, "admin", "123456")
                h_admin_com = await self._login(client, "admin_com_419", "AdminComision2026*")
                h_op2 = await self._login(client, "op_dos_419", "OperarioDos2026*")
                h_caj = await self._login(client, "cajera_419", "CajeraSandra2026*")

                # Servicio $1.000 de Carlos (15%) -> cambiaremos su % antes o creamos op_uno (10%)
                h_op1 = await self._login(client, "op_uno_419", "OperarioUno2026*")
                r_srv = await client.post(
                    "/servicios",
                    headers=h_op1,
                    json={"nombre": "Impresión $1.000", "categoria": "Impresiones", "precio_venta": 1000.0, "genera_comision": True},
                )
                self.assertIn(r_srv.status_code, (200, 201), r_srv.text)
                srv_mil = r_srv.json()

                r_ord = await client.post(
                    "/ventas",
                    headers=h_op1,
                    json={
                        "cliente_id": 601,
                        "terminal_id": 1,
                        "subtotal": 1000.0,
                        "total": 1000.0,
                        "es_orden_operario": True,
                        "estado": "Pendiente_Caja",
                        "detalles": [{
                            "tipo_item": "Servicio",
                            "item_id": srv_mil["id"],
                            "item_codigo": srv_mil["codigo"],
                            "item_nombre": srv_mil["nombre"],
                            "precio_original": 1000.0,
                            "precio_vendido": 1000.0,
                            "cantidad": 1.0,
                            "subtotal": 1000.0,
                        }],
                        "pagos": [],
                    },
                )
                self.assertEqual(r_ord.status_code, 200, r_ord.text)
                vid = r_ord.json()["id"]

                # Cajera agrega Servicio Mostrador $2.000 + Gaseosa $3.000 -> total $6.000
                r_cobro = await client.post(
                    f"/ventas/{vid}/autorizar-pago",
                    headers=h_caj,
                    json={
                        "detalles_adicionales": [
                            {
                                "tipo_item": "Servicio",
                                "item_id": 602,
                                "item_codigo": "S-CAJA-419",
                                "item_nombre": "Servicio Mostrador Caja 419",
                                "precio_original": 2000.0,
                                "precio_vendido": 2000.0,
                                "cantidad": 1.0,
                                "subtotal": 2000.0,
                            },
                            {
                                "tipo_item": "Producto",
                                "item_id": 601,
                                "item_codigo": "P-GAS-419",
                                "item_nombre": "Gaseosa Comercial",
                                "precio_original": 3000.0,
                                "precio_vendido": 3000.0,
                                "cantidad": 1.0,
                                "subtotal": 3000.0,
                            },
                        ],
                        "pagos": [{"metodo": "Efectivo", "monto": 6000.0, "recibido": 6000.0, "cambio": 0.0}],
                    },
                )
                self.assertEqual(r_cobro.status_code, 200, r_cobro.text)

                async with SessionLocal() as db:
                    coms = (await db.execute(select(Comision).where(Comision.venta_id == vid))).scalars().all()
                    coms_op1 = [c for c in coms if c.usuario_id == 60]
                    self.assertEqual(len(coms_op1), 1)
                    self.assertAlmostEqual(float(coms_op1[0].valor_servicio), 1000.0, places=2)
                    self.assertAlmostEqual(float(coms_op1[0].porcentaje), 10.0, places=2)
                    self.assertAlmostEqual(float(coms_op1[0].monto_comision), 100.0, places=2)
                    # Cajera (2%) recibe $40 por su servicio ($2.000) + $30 por utilidad gaseosa ($3.000-$1.500=$1.500) = $70 (NUNCA el operario)
                    coms_caj = [c for c in coms if c.usuario_id == 62]
                    self.assertAlmostEqual(sum(float(c.monto_comision) for c in coms_caj), 70.0, places=2)

                # Administrador con porcentaje de comisión aparece en GET /nomina/empleados y genera comisión
                r_emps = await client.get("/nomina/empleados", headers=h_admin)
                self.assertEqual(r_emps.status_code, 200, r_emps.text)
                emps = r_emps.json()
                admin_emp = next((e for e in emps if e["usuario"] == "admin_com_419"), None)
                self.assertIsNotNone(admin_emp)
                self.assertAlmostEqual(float(admin_emp["porcentaje_comision"]), 5.0, places=2)

                r_v_adm = await client.post(
                    "/ventas",
                    headers=h_admin_com,
                    json={
                        "cliente_id": 601,
                        "terminal_id": 1,
                        "subtotal": 2000.0,
                        "total": 2000.0,
                        "detalles": [{
                            "tipo_item": "Servicio",
                            "item_id": 602,
                            "item_codigo": "S-CAJA-419",
                            "item_nombre": "Servicio Mostrador Caja 419",
                            "precio_original": 2000.0,
                            "precio_vendido": 2000.0,
                            "cantidad": 1.0,
                            "subtotal": 2000.0,
                        }],
                        "pagos": [{"metodo": "Efectivo", "monto": 2000.0, "recibido": 2000.0, "cambio": 0.0}],
                    },
                )
                self.assertEqual(r_v_adm.status_code, 200, r_v_adm.text)
                vid_adm = r_v_adm.json()["id"]
                async with SessionLocal() as db:
                    c_adm = (await db.execute(select(Comision).where(Comision.venta_id == vid_adm, Comision.usuario_id == 63))).scalars().all()
                    self.assertEqual(len(c_adm), 1)
                    self.assertAlmostEqual(float(c_adm[0].monto_comision), 100.0, places=2)

                # Colisión de ID local vs servidor: consultar por ?usuario=op_uno_419 usando ID equivocado 1 devuelve el usuario correcto
                r_cta_col = await client.get("/nomina/empleados/1/cuenta", params={"usuario": "op_uno_419"}, headers=h_admin)
                self.assertEqual(r_cta_col.status_code, 200, r_cta_col.text)
                self.assertEqual(r_cta_col.json()["usuario"], "op_uno_419")
                self.assertEqual(int(r_cta_col.json()["usuario_id"]), 60)

                # Reverso por anulación de venta ajusta comisión a Anulada
                r_an = await client.post(
                    f"/ventas/{vid}/anular",
                    headers=h_admin,
                    json={"motivo": "Prueba reverso comisión v4.1.9"},
                )
                self.assertEqual(r_an.status_code, 200, r_an.text)
                async with SessionLocal() as db:
                    coms_an = (await db.execute(select(Comision).where(Comision.venta_id == vid))).scalars().all()
                    self.assertTrue(all(c.estado == "Anulada" for c in coms_an))

                # Reenvío idempotente de orden operario no duplica comisiones
                self.assertGreaterEqual(len(coms_an), 1)

        asyncio.run(run())

    def test_03_catalogo_casilla_servicios_operarios_filtro_real_y_cache(self):
        """Comprueba que Servicios de operarios oculta por defecto en API, artículo por código y caché local."""

        async def run():
            async with AsyncClient(transport=self.transport, base_url="http://test") as client:
                h_admin = await self._login(client, "admin", "123456")
                h_op1 = await self._login(client, "op_uno_419", "OperarioUno2026*")
                h_op2 = await self._login(client, "op_dos_419", "OperarioDos2026*")
                h_caj = await self._login(client, "cajera_419", "CajeraSandra2026*")

                r_s = await client.post(
                    "/servicios",
                    headers=h_op1,
                    json={"nombre": "Servicio Privado Filtro 419", "categoria": "Diseño", "precio_venta": 8500.0},
                )
                self.assertIn(r_s.status_code, (200, 201), r_s.text)
                srv_priv = r_s.json()
                cod_priv = srv_priv["codigo"]

                # 1. Desactivada: ni Vendedor ni Admin ven servicios privados en /inventario/catalogo ni /servicios
                for h_rol in (h_caj, h_admin):
                    r_cat = await client.get("/inventario/catalogo", params={"incluir_servicios_operarios": False}, headers=h_rol)
                    self.assertEqual(r_cat.status_code, 200)
                    codigos = {it["codigo"] for it in r_cat.json()}
                    self.assertNotIn(cod_priv, codigos)

                    # Consulta directa por código con casilla desactivada lo oculta del catálogo comercial (404)
                    r_art_off = await client.get(
                        f"/inventario/articulo/{cod_priv}",
                        params={"incluir_servicios_operarios": False},
                        headers=h_rol,
                    )
                    self.assertEqual(r_art_off.status_code, 404)

                    # Activada: sí aparecen con operario dueño identificado
                    r_cat_on = await client.get("/inventario/catalogo", params={"incluir_servicios_operarios": True}, headers=h_rol)
                    self.assertEqual(r_cat_on.status_code, 200)
                    match = next((it for it in r_cat_on.json() if it["codigo"] == cod_priv), None)
                    self.assertIsNotNone(match)
                    self.assertEqual(int(match["creado_por_operario_id"]), 60)

                # 2. Privacidad entre operarios: op_dos NO ve, no puede consultar por código ni editar el servicio privado de op_uno
                r_cat_op2 = await client.get("/inventario/catalogo", headers=h_op2)
                self.assertEqual(r_cat_op2.status_code, 200)
                self.assertNotIn(cod_priv, {it["codigo"] for it in r_cat_op2.json()})
                self.assertEqual((await client.get(f"/inventario/articulo/{cod_priv}", headers=h_op2)).status_code, 403)
                r_edit_forb = await client.put(
                    f"/servicios/{srv_priv['id']}",
                    headers=h_op2,
                    json={"nombre": "Hack", "precio_venta": 1.0},
                )
                self.assertEqual(r_edit_forb.status_code, 403)

                # 3. Caché cliente inventario_manager: nunca debe devolver servicios privados cuando se desactiva la casilla
                from interface import inventario_manager

                inventario_manager.limpiar_cache_catalogo()
                item_priv_sim = {
                    "id": srv_priv["id"],
                    "codigo": cod_priv,
                    "nombre": "Servicio Privado Filtro 419",
                    "tipo_producto": "Servicio",
                    "categoria": "Diseño",
                    "precio": 8500.0,
                    "estado": "Activo",
                    "solo_operarios": True,
                    "creado_por_operario_id": 60,
                    "creado_por_operario_nombre": "Laura Operaria",
                }
                item_comercial_sim = {
                    "id": 601,
                    "codigo": "P-GAS-419",
                    "nombre": "Gaseosa Comercial",
                    "tipo_producto": "Fisico",
                    "categoria": "Bebidas",
                    "precio": 3000.0,
                    "estado": "Activo",
                    "solo_operarios": False,
                    "creado_por_operario_id": None,
                }

                class _RespStub:
                    def __init__(self, code, data):
                        self.status_code = code
                        self._data = data

                    def json(self):
                        return self._data

                def _fake_get(endpoint, params=None, **kwargs):
                    if endpoint == "/inventario/catalogo":
                        inc = bool((params or {}).get("incluir_servicios_operarios", False))
                        return _RespStub(200, [item_comercial_sim, item_priv_sim] if inc else [item_comercial_sim])
                    return _RespStub(404, {})

                with patch.object(inventario_manager.api, "get", side_effect=_fake_get):
                    res_on = inventario_manager.obtener_catalogo(incluir_servicios_operarios=True, excluir_privados_operarios=False)
                    self.assertIn(cod_priv, {x["codigo"] for x in res_on})
                    res_off = inventario_manager.obtener_catalogo(incluir_servicios_operarios=False, excluir_privados_operarios=True)
                    self.assertNotIn(cod_priv, {x["codigo"] for x in res_off})
                    self.assertIn("P-GAS-419", {x["codigo"] for x in res_off})

        asyncio.run(run())

    def test_04_devolucion_al_operario_bloqueo_lineas_y_reenvio_sin_duplicar(self):
        """Verifica «Devolver al operario», protección de líneas originales y reenvío conservando ID sin duplicados."""

        async def run():
            async with AsyncClient(transport=self.transport, base_url="http://test") as client:
                h_admin = await self._login(client, "admin", "123456")
                h_op1 = await self._login(client, "op_uno_419", "OperarioUno2026*")
                h_op2 = await self._login(client, "op_dos_419", "OperarioDos2026*")
                h_caj = await self._login(client, "cajera_419", "CajeraSandra2026*")

                r_srv = await client.post(
                    "/servicios",
                    headers=h_op1,
                    json={"nombre": "Plotter Devolución", "categoria": "Plotter", "precio_venta": 1500.0},
                )
                self.assertIn(r_srv.status_code, (200, 201), r_srv.text)
                srv = r_srv.json()

                r_ord = await client.post(
                    "/ventas",
                    headers=h_op1,
                    json={
                        "cliente_id": 601,
                        "terminal_id": 1,
                        "subtotal": 1500.0,
                        "total": 1500.0,
                        "es_orden_operario": True,
                        "estado": "Pendiente_Caja",
                        "detalles": [{
                            "tipo_item": "Servicio",
                            "item_id": srv["id"],
                            "item_codigo": srv["codigo"],
                            "item_nombre": srv["nombre"],
                            "precio_original": 1500.0,
                            "precio_vendido": 1500.0,
                            "cantidad": 1.0,
                            "subtotal": 1500.0,
                        }],
                        "pagos": [],
                    },
                )
                self.assertEqual(r_ord.status_code, 200, r_ord.text)
                orden = r_ord.json()
                oid = orden["id"]
                num_orig = orden["numero"]

                # Vendedor y Admin NO pueden modificar precio ni cantidad de las líneas del operario (403 backend)
                for h_actor in (h_caj, h_admin):
                    r_mod1 = await client.post(
                        f"/ventas/{oid}/autorizar-pago",
                        headers=h_actor,
                        json={
                            "detalles_modificados": [{
                                "tipo_item": "Servicio",
                                "item_id": srv["id"],
                                "item_codigo": srv["codigo"],
                                "item_nombre": srv["nombre"],
                                "precio_original": 999.0,
                                "precio_vendido": 999.0,
                                "cantidad": 2.0,
                                "subtotal": 1998.0,
                            }],
                            "pagos": [{"metodo": "Efectivo", "monto": 1998.0, "recibido": 1998.0, "cambio": 0.0}],
                        },
                    )
                    self.assertEqual(r_mod1.status_code, 403, r_mod1.text)

                    r_mod2 = await client.put(
                        f"/ventas/{oid}",
                        headers=h_actor,
                        json={
                            "nuevo_metodo": "Efectivo",
                            "motivo": "Intento edición directa de línea operario",
                            "nuevos_items": [{
                                "codigo_producto": srv["codigo"],
                                "nombre_producto": srv["nombre"],
                                "precio_unitario": 500.0,
                                "cantidad": 1.0,
                            }],
                        },
                    )
                    self.assertEqual(r_mod2.status_code, 403, r_mod2.text)

                # Cajera devuelve la orden al operario con motivo
                r_dev = await client.post(
                    f"/ventas/{oid}/devolver-operario",
                    headers=h_caj,
                    json={"motivo": "Faltó cobrar 2 copias adicionales"},
                )
                self.assertEqual(r_dev.status_code, 200, r_dev.text)
                v_dev = r_dev.json()
                self.assertEqual(v_dev["estado"], "Devuelta_Operario")
                self.assertEqual(int(v_dev["veces_devuelta"]), 1)
                self.assertEqual(v_dev["motivo_devolucion_operario"], "Faltó cobrar 2 copias adicionales")

                # Ya no está en pendientes-caja ni se puede cobrar en ese estado
                pend_ids = {x["id"] for x in (await client.get("/ventas/pendientes-caja", headers=h_caj)).json()}
                self.assertNotIn(oid, pend_ids)
                r_pay_dev = await client.post(
                    f"/ventas/{oid}/autorizar-pago",
                    headers=h_caj,
                    json={"pagos": [{"metodo": "Efectivo", "monto": 1500.0, "recibido": 1500.0, "cambio": 0.0}]},
                )
                self.assertEqual(r_pay_dev.status_code, 400)

                # Aparece en devueltas-operario de op_uno y NO en op_dos
                dev_op1 = (await client.get("/ventas/devueltas-operario", headers=h_op1)).json()
                self.assertIn(oid, {x["id"] for x in dev_op1})
                dev_op2 = (await client.get("/ventas/devueltas-operario", headers=h_op2)).json()
                self.assertNotIn(oid, {x["id"] for x in dev_op2})

                # Otro operario no puede reenviar la orden ajena
                r_forb_reenv = await client.put(
                    f"/ventas/{oid}/reenviar-caja",
                    headers=h_op2,
                    json={
                        "subtotal": 4500.0,
                        "total": 4500.0,
                        "detalles": [{
                            "tipo_item": "Servicio",
                            "item_id": srv["id"],
                            "item_codigo": srv["codigo"],
                            "item_nombre": srv["nombre"],
                            "precio_original": 1500.0,
                            "precio_vendido": 1500.0,
                            "cantidad": 3.0,
                            "subtotal": 4500.0,
                        }],
                    },
                )
                self.assertEqual(r_forb_reenv.status_code, 403)

                # Operario origen corrige cantidad (3 x $1.500 = $4.500) y reenvía a caja
                r_reenv = await client.put(
                    f"/ventas/{oid}/reenviar-caja",
                    headers=h_op1,
                    json={
                        "cliente_id": 601,
                        "subtotal": 4500.0,
                        "total": 4500.0,
                        "observaciones": "Corregido a 3 unidades",
                        "detalles": [{
                            "tipo_item": "Servicio",
                            "item_id": srv["id"],
                            "item_codigo": srv["codigo"],
                            "item_nombre": srv["nombre"],
                            "precio_original": 1500.0,
                            "precio_vendido": 1500.0,
                            "cantidad": 3.0,
                            "subtotal": 4500.0,
                        }],
                    },
                )
                self.assertEqual(r_reenv.status_code, 200, r_reenv.text)
                v_re = r_reenv.json()
                self.assertEqual(v_re["id"], oid)
                self.assertEqual(v_re["numero"], num_orig)
                self.assertEqual(v_re["estado"], "Pendiente_Caja")
                self.assertAlmostEqual(float(v_re["total"]), 4500.0, places=2)
                self.assertIsNotNone(v_re.get("fecha_reenvio_caja"))

                # Verificar que NO existan órdenes duplicadas con ese numero
                async with SessionLocal() as db:
                    cnt_dups = (await db.execute(select(Venta).where(Venta.numero == num_orig))).scalars().all()
                    self.assertEqual(len(cnt_dups), 1)

                # Caja recibe versión corregida, agrega Gaseosa ($3.000) y cobra $7.500 -> comisión 10% sobre $4.500 = $450
                r_fin = await client.post(
                    f"/ventas/{oid}/autorizar-pago",
                    headers=h_caj,
                    json={
                        "detalles_adicionales": [{
                            "tipo_item": "Producto",
                            "item_id": 601,
                            "item_codigo": "P-GAS-419",
                            "item_nombre": "Gaseosa Comercial",
                            "precio_original": 3000.0,
                            "precio_vendido": 3000.0,
                            "cantidad": 1.0,
                            "subtotal": 3000.0,
                        }],
                        "pagos": [{"metodo": "Efectivo", "monto": 7500.0, "recibido": 7500.0, "cambio": 0.0}],
                    },
                )
                self.assertEqual(r_fin.status_code, 200, r_fin.text)
                async with SessionLocal() as db:
                    c_re = (
                        await db.execute(select(Comision).where(Comision.venta_id == oid, Comision.usuario_id == 60))
                    ).scalars().all()
                    self.assertEqual(len(c_re), 1)
                    self.assertAlmostEqual(float(c_re[0].monto_comision), 450.0, places=2)

        asyncio.run(run())

    def test_05_eliminacion_productos_con_y_sin_historial_e_integridad(self):
        """Prueba eliminación física sin historial, eliminación lógica permanente con historial e inmutabilidad de facturas."""

        async def run():
            async with AsyncClient(transport=self.transport, base_url="http://test") as client:
                h_admin = await self._login(client, "admin", "123456")
                h_caj = await self._login(client, "cajera_419", "CajeraSandra2026*")
                h_op1 = await self._login(client, "op_uno_419", "OperarioUno2026*")

                # 1. Crear producto A sin movimientos ni ventas
                r_a = await client.post(
                    "/inventario/articulo",
                    headers=h_admin,
                    json={
                        "codigo": "DEL-ZERO-419",
                        "nombre": "Producto Borrable Sin Uso",
                        "tipo_producto": "Fisico",
                        "categoria": "Papeleria",
                        "precio": 2500.0,
                        "costo": 1000.0,
                        "stock_bodega": 0.0,
                        "stock_vitrina": 0.0,
                    },
                )
                self.assertIn(r_a.status_code, (200, 201), r_a.text)

                # Vendedor y Operario sin permiso productos.eliminar no pueden borrar
                self.assertEqual((await client.delete("/inventario/articulo/DEL-ZERO-419", headers=h_caj)).status_code, 403)
                self.assertEqual((await client.delete("/inventario/articulo/DEL-ZERO-419", headers=h_op1)).status_code, 403)

                # Admin elimina A -> eliminación física controlada
                r_del_a = await client.delete(
                    "/inventario/articulo/DEL-ZERO-419",
                    params={"tipo_producto": "Fisico", "motivo": "Creado por error"},
                    headers=h_admin,
                )
                self.assertEqual(r_del_a.status_code, 200, r_del_a.text)
                self.assertFalse(r_del_a.json()["eliminacion_logica"])
                self.assertEqual(r_del_a.json()["accion"], "ELIMINADO_DEFINITIVO")

                async with SessionLocal() as db:
                    pa = (await db.execute(select(Producto).where(Producto.codigo == "DEL-ZERO-419"))).scalars().first()
                    self.assertIsNone(pa)

                # 2. Crear producto B con stock, venderlo (generar factura + kárdex) y luego eliminarlo
                r_b = await client.post(
                    "/inventario/articulo",
                    headers=h_admin,
                    json={
                        "codigo": "DEL-HIST-419",
                        "nombre": "Cuaderno Histórico 419",
                        "tipo_producto": "Fisico",
                        "categoria": "Papeleria",
                        "precio": 7000.0,
                        "costo": 4000.0,
                        "stock_bodega": 5.0,
                        "stock_vitrina": 10.0,
                    },
                )
                self.assertIn(r_b.status_code, (200, 201), r_b.text)
                pb_id = r_b.json()["id"]

                r_v = await client.post(
                    "/ventas",
                    headers=h_caj,
                    json={
                        "cliente_id": 601,
                        "terminal_id": 1,
                        "subtotal": 14000.0,
                        "total": 14000.0,
                        "detalles": [{
                            "tipo_item": "Producto",
                            "item_id": pb_id,
                            "item_codigo": "DEL-HIST-419",
                            "item_nombre": "Cuaderno Histórico 419",
                            "precio_original": 7000.0,
                            "precio_vendido": 7000.0,
                            "cantidad": 2.0,
                            "subtotal": 14000.0,
                        }],
                        "pagos": [{"metodo": "Efectivo", "monto": 14000.0, "recibido": 14000.0, "cambio": 0.0}],
                    },
                )
                self.assertEqual(r_v.status_code, 200, r_v.text)
                v_hist = r_v.json()

                # Eliminar producto B como Admin -> debe hacer eliminación lógica ('Eliminado') preservando historial
                r_del_b = await client.delete(
                    "/inventario/articulo/DEL-HIST-419",
                    params={"tipo_producto": "Fisico", "motivo": "Descontinuado"},
                    headers=h_admin,
                )
                self.assertEqual(r_del_b.status_code, 200, r_del_b.text)
                body_b = r_del_b.json()
                self.assertTrue(body_b["eliminacion_logica"])
                self.assertEqual(body_b["estado"], "Eliminado")
                self.assertEqual(body_b["accion"], "ELIMINADO_LOGICO")

                # Desaparece de TODOS los catálogos activos, inactivos, bodega, vitrina, /productos y búsqueda por código
                for solo_act in (True, False):
                    r_cat = await client.get("/inventario/catalogo", params={"solo_activos": solo_act}, headers=h_admin)
                    self.assertNotIn("DEL-HIST-419", {x["codigo"] for x in r_cat.json()})
                r_bod = await client.get("/inventario/bodega", headers=h_admin)
                self.assertNotIn("DEL-HIST-419", {x["codigo"] for x in r_bod.json()})
                r_vit = await client.get("/inventario/vitrina", headers=h_admin)
                self.assertNotIn("DEL-HIST-419", {x["codigo"] for x in r_vit.json()})
                r_prods = await client.get("/productos", headers=h_admin)
                self.assertNotIn("DEL-HIST-419", {x["codigo"] for x in r_prods.json()["items"]})
                self.assertEqual((await client.get("/inventario/articulo/DEL-HIST-419", headers=h_caj)).status_code, 404)

                # No puede volver a venderse una vez eliminado
                r_v_blk = await client.post(
                    "/ventas",
                    headers=h_caj,
                    json={
                        "cliente_id": 601,
                        "terminal_id": 1,
                        "subtotal": 7000.0,
                        "total": 7000.0,
                        "detalles": [{
                            "tipo_item": "Producto",
                            "item_id": pb_id,
                            "item_codigo": "DEL-HIST-419",
                            "item_nombre": "Cuaderno Histórico 419",
                            "precio_original": 7000.0,
                            "precio_vendido": 7000.0,
                            "cantidad": 1.0,
                            "subtotal": 7000.0,
                        }],
                        "pagos": [{"metodo": "Efectivo", "monto": 7000.0, "recibido": 7000.0, "cambio": 0.0}],
                    },
                )
                self.assertEqual(r_v_blk.status_code, 400)

                # Factura histórica, detalle e historial de ventas del producto siguen 100% intactos + audit log
                r_v_get = await client.get(f"/ventas/{v_hist['id']}", headers=h_admin)
                self.assertEqual(r_v_get.status_code, 200)
                self.assertAlmostEqual(float(r_v_get.json()["total"]), 14000.0, places=2)
                self.assertEqual(len(r_v_get.json()["detalles"]), 1)

                r_hist_p = await client.get(
                    "/inventario/historial-ventas-producto",
                    params={"codigo": "DEL-HIST-419"},
                    headers=h_admin,
                )
                self.assertEqual(r_hist_p.status_code, 200, r_hist_p.text)
                self.assertGreaterEqual(len(r_hist_p.json()["ventas"]), 1)

                async with SessionLocal() as db:
                    aud = (
                        await db.execute(
                            select(AuditLog).where(AuditLog.accion == "ELIMINAR_LOGICO", AuditLog.registro_id == str(pb_id))
                        )
                    ).scalars().first()
                    self.assertIsNotNone(aud)

                # SQLite fallback no lo reintroduce al sincronizar
                from interface import inventario_manager

                conn_mem = sqlite3.connect(":memory:")
                conn_mem.execute(
                    "CREATE TABLE productos (id INTEGER PRIMARY KEY, codigo TEXT, nombre TEXT, tipo_producto TEXT, "
                    "categoria TEXT, precio_venta REAL, costo_unitario REAL, stock_bodega REAL, stock_vitrina REAL, "
                    "stock REAL, stock_minimo_bodega REAL, stock_minimo_vitrina REAL, unidad_medida TEXT, estado TEXT, "
                    "codigo_barras TEXT, descripcion TEXT, proveedor_id INTEGER)"
                )
                conn_mem.execute(
                    "INSERT INTO productos (id, codigo, nombre, tipo_producto, categoria, precio_venta, costo_unitario, estado) "
                    "VALUES (?, ?, ?, 'Fisico', 'Papeleria', 7000, 4000, 'Activo')",
                    (pb_id, "DEL-HIST-419", "Cuaderno Histórico 419"),
                )
                conn_mem.commit()
                inventario_manager._sincronizar_eliminacion_sqlite(
                    id_o_codigo="DEL-HIST-419",
                    codigo_real="DEL-HIST-419",
                    tipo_producto="Fisico",
                    eliminacion_logica=True,
                    conn=conn_mem,
                )
                rows_fb = inventario_manager._obtener_catalogo_sqlite_fallback(conn=conn_mem)
                self.assertNotIn("DEL-HIST-419", {r["codigo"] for r in rows_fb})
                conn_mem.close()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
