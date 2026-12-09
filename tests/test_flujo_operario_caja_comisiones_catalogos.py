#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Suite Integral del Flujo Operario -> Caja, Comisiones, Catálogos Privados,
Inventario, Materiales y Contabilidad — VmPOS (18 casos obligatorios).
"""

import asyncio
import importlib.util
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from httpx import AsyncClient, ASGITransport
from sqlalchemy.future import select

from server.main import app
from server.database import SessionLocal
from server.middleware.auth import hash_password
from server.models.usuario import Usuario
from server.models.producto import Producto
from server.models.servicio import Servicio
from server.models.venta import Venta, DetalleVenta, Pago
from server.models.nomina import Comision, Liquidacion
from server.models.caja import MovimientoFinanciero
from tests.test_helpers import init_isolated_test_db, cleanup_isolated_test_db

ROOT_DIR = Path(__file__).resolve().parent.parent


class TestFlujoOperarioCajaComisionesCatalogos(unittest.TestCase):
    test_db = os.path.join(tempfile.gettempdir(), f"test_operario_caja_full_{os.getpid()}.db")

    @classmethod
    def setUpClass(cls):
        asyncio.run(init_isolated_test_db(cls.test_db))
        cls.transport = ASGITransport(app=app)
        cls.state = {}
        asyncio.run(cls._seed_escenario_inicial())

    @classmethod
    async def _seed_escenario_inicial(cls):
        async with SessionLocal() as db:
            usuarios_seed = [
                Usuario(
                    id=10,
                    usuario="juan_op",
                    password_hash=hash_password("OperarioJuan2026*"),
                    nombre="Juan",
                    apellidos="Impresor",
                    rol="Operario",
                    estado="Activo",
                    tipo_remuneracion="Porcentual",
                    salario_diario=0.0,
                    porcentaje_comision=10.0,
                ),
                Usuario(
                    id=11,
                    usuario="pedro_op",
                    password_hash=hash_password("OperarioPedro2026*"),
                    nombre="Pedro",
                    apellidos="Copias",
                    rol="Operario",
                    estado="Activo",
                    tipo_remuneracion="Porcentual",
                    salario_diario=0.0,
                    porcentaje_comision=15.0,
                ),
                Usuario(
                    id=12,
                    usuario="maria_cajera",
                    password_hash=hash_password("CajeraMaria2026*"),
                    nombre="María",
                    apellidos="Cajera",
                    rol="Vendedor",
                    estado="Activo",
                    tipo_remuneracion="Fija",
                    salario_diario=40000.0,
                    porcentaje_comision=0.0,
                ),
                Usuario(
                    id=13,
                    usuario="laura_cajera",
                    password_hash=hash_password("CajeraLaura2026*"),
                    nombre="Laura",
                    apellidos="Vendedora",
                    rol="Cajero",
                    estado="Activo",
                    tipo_remuneracion="Fija",
                    salario_diario=40000.0,
                    porcentaje_comision=0.0,
                ),
            ]
            for u in usuarios_seed:
                res = await db.execute(select(Usuario).where(Usuario.id == u.id))
                if not res.scalars().first():
                    db.add(u)

            productos_seed = [
                Producto(
                    id=201,
                    codigo="P-GAS-01",
                    nombre="Gaseosa Postobón 400ml",
                    categoria="Bebidas",
                    precio_costo=1800.0,
                    precio_venta=3000.0,
                    stock=50.0,
                    stock_bodega=30.0,
                    stock_vitrina=20.0,
                    stock_minimo=5.0,
                    unidad_medida="Unidad",
                    estado="Activo",
                ),
                Producto(
                    id=202,
                    codigo="P-LIB-01",
                    nombre="Libreta Argollada",
                    categoria="Papelería",
                    precio_costo=1000.0,
                    precio_venta=2000.0,
                    stock=40.0,
                    stock_bodega=20.0,
                    stock_vitrina=20.0,
                    stock_minimo=5.0,
                    unidad_medida="Unidad",
                    estado="Activo",
                ),
            ]
            for p in productos_seed:
                res = await db.execute(select(Producto).where(Producto.codigo == p.codigo))
                if not res.scalars().first():
                    db.add(p)

            res_s = await db.execute(select(Servicio).where(Servicio.codigo == "S-SHARED-01"))
            if not res_s.scalars().first():
                db.add(
                    Servicio(
                        id=301,
                        codigo="S-SHARED-01",
                        nombre="Anillado Comercial",
                        descripcion="Servicio compartido de mostrador",
                        categoria="Papelería",
                        precio_venta=4000.0,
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
        resp = await client.post("/auth/login", json={"usuario": usuario, "password": password, "terminal_id": 1})
        self.assertEqual(resp.status_code, 200, f"Login falló para {usuario}: {resp.text}")
        token = resp.json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def test_01_a_16_flujo_completo_operario_caja_comisiones_catalogos(self):
        """
        Ejecuta ordenadamente los casos 1 al 16 sobre un flujo real completo:
        catálogo privado, aislamiento cruzado, orden Pendiente_Caja, recálculo en caja con productos
        físicos, rechazo estricto por descuadre, cobro exitoso, comisión 10% solo sobre servicio de Juan,
        idempotencia, liquidación, anulación, inventario, materiales y contabilidad.
        """
        async def run():
            async with AsyncClient(transport=self.transport, base_url="http://test") as client:
                h_admin = await self._login(client, "admin", "123456")
                h_juan = await self._login(client, "juan_op", "OperarioJuan2026*")
                h_pedro = await self._login(client, "pedro_op", "OperarioPedro2026*")
                h_maria = await self._login(client, "maria_cajera", "CajeraMaria2026*")

                # 1. Un operario (Juan) crea su propio servicio privado ($5.000)
                r_srv = await client.post(
                    "/servicios",
                    headers=h_juan,
                    json={
                        "nombre": "Impresión Lona Juan",
                        "descripcion": "Impresión gran formato",
                        "categoria": "Diseño e Impresión",
                        "precio_venta": 5000.0,
                        "tipo_servicio": "Interno",
                        "genera_comision": True,
                        "precio_variable": False,
                    },
                )
                self.assertIn(r_srv.status_code, (200, 201), r_srv.text)
                srv_juan = r_srv.json()
                self.assertEqual(srv_juan["creado_por_operario_id"], 10)
                self.assertTrue(srv_juan["solo_operarios"])

                # Editar servicio propio de Juan y luego restaurar $5.000 (verifica corrección precio_venta en PUT)
                r_edit = await client.put(
                    f"/servicios/{srv_juan['id']}",
                    headers=h_juan,
                    json={"nombre": "Impresión Lona Juan", "precio_venta": 5500.0},
                )
                self.assertEqual(r_edit.status_code, 200, r_edit.text)
                self.assertEqual(float(r_edit.json()["precio_venta"]), 5500.0)

                r_edit2 = await client.put(
                    f"/servicios/{srv_juan['id']}",
                    headers=h_juan,
                    json={"nombre": "Impresión a Color", "precio_venta": 5000.0},
                )
                self.assertEqual(r_edit2.status_code, 200, r_edit2.text)

                # 2. Otro operario (Pedro) no ve ni puede modificar el catálogo privado de Juan
                r_cat_pedro = await client.get("/inventario/catalogo", headers=h_pedro)
                self.assertEqual(r_cat_pedro.status_code, 200)
                cods_pedro = {x["codigo"] for x in r_cat_pedro.json()}
                self.assertNotIn(srv_juan["codigo"], cods_pedro)
                self.assertNotIn("P-GAS-01", cods_pedro)  # Operario no carga físicos a su catálogo privado

                r_forbidden_get = await client.get(f"/servicios/{srv_juan['id']}", headers=h_pedro)
                self.assertEqual(r_forbidden_get.status_code, 403)
                r_forbidden_put = await client.put(
                    f"/servicios/{srv_juan['id']}",
                    headers=h_pedro,
                    json={"precio_venta": 100.0},
                )
                self.assertEqual(r_forbidden_put.status_code, 403)
                r_forbidden_del = await client.delete(f"/servicios/{srv_juan['id']}", headers=h_pedro)
                self.assertEqual(r_forbidden_del.status_code, 403)

                # Catálogo de la cajera (María): ve productos físicos y servicio compartido, NO el privado de Juan
                r_cat_maria = await client.get("/inventario/catalogo", headers=h_maria)
                self.assertEqual(r_cat_maria.status_code, 200)
                cods_maria = {x["codigo"] for x in r_cat_maria.json()}
                self.assertIn("P-GAS-01", cods_maria)
                self.assertIn("P-LIB-01", cods_maria)
                self.assertIn("S-SHARED-01", cods_maria)
                self.assertNotIn(srv_juan["codigo"], cods_maria)

                # 3. Juan registra su servicio ($5.000) y lo envía a caja (Pendiente_Caja)
                r_orden = await client.post(
                    "/ventas",
                    headers=h_juan,
                    json={
                        "idempotency_key": "orden-juan-impresion-001",
                        "terminal_id": 1,
                        "estado": "Pendiente_Caja",
                        "subtotal": 5000.0,
                        "descuento": 0.0,
                        "total": 5000.0,
                        "pagos": [],
                        "detalles": [
                            {
                                "tipo_item": "Servicio",
                                "item_id": srv_juan["id"],
                                "item_codigo": srv_juan["codigo"],
                                "item_nombre": "Impresión a Color",
                                "precio_original": 5000.0,
                                "precio_vendido": 5000.0,
                                "cantidad": 1,
                                "descuento": 0.0,
                                "subtotal": 5000.0,
                                "costo_unitario": 0.0,
                            }
                        ],
                    },
                )
                self.assertIn(r_orden.status_code, (200, 201), r_orden.text)
                orden_juan = r_orden.json()
                orden_id = orden_juan["id"]
                self.assertEqual(orden_juan["estado"], "Pendiente_Caja")

                # 12 (parte A). Orden Pendiente_Caja NO genera comisión pendiente cobrable ni pagada
                r_cta_pend = await client.get("/nomina/mi-cuenta", headers=h_juan)
                self.assertEqual(r_cta_pend.status_code, 200, r_cta_pend.text)
                cta_pend = r_cta_pend.json()
                self.assertEqual(cta_pend["comision_pendiente"], 0.0)
                self.assertEqual(cta_pend["comision_pagada"], 0.0)
                self.assertEqual(cta_pend["comision_en_espera_caja"], 500.0)

                # 4. La cajera (María) recibe la orden pendiente y valida RBAC de operario en cobro
                r_pend_maria = await client.get("/ventas/pendientes-caja", headers=h_maria)
                self.assertEqual(r_pend_maria.status_code, 200, r_pend_maria.text)
                self.assertTrue(any(o["id"] == orden_id for o in r_pend_maria.json()))

                # Operario NO puede autorizar pago en caja
                r_op_cobra = await client.post(
                    f"/ventas/{orden_id}/autorizar-pago",
                    headers=h_juan,
                    json={"pagos": [{"metodo": "Efectivo", "monto": 5000.0}], "detalles_adicionales": []},
                )
                self.assertEqual(r_op_cobra.status_code, 403)

                # 5. Validar cálculo de detalles adicionales en helper UI y envío con Gaseosa + Libreta
                from interface.ventas_menu import calcular_detalles_adicionales_orden

                carrito_ui = list(orden_juan["detalles"]) + [
                    {
                        "tipo_item": "Producto",
                        "item_id": 201,
                        "item_codigo": "P-GAS-01",
                        "item_nombre": "Gaseosa Postobón 400ml",
                        "precio_original": 3000.0,
                        "precio_vendido": 3000.0,
                        "cantidad": 1,
                        "descuento": 0.0,
                        "subtotal": 3000.0,
                    },
                    {
                        "tipo_item": "Producto",
                        "item_id": 202,
                        "item_codigo": "P-LIB-01",
                        "item_nombre": "Libreta Argollada",
                        "precio_original": 2000.0,
                        "precio_vendido": 2000.0,
                        "cantidad": 1,
                        "descuento": 0.0,
                        "subtotal": 2000.0,
                    },
                ]
                extras_ui, faltantes_ui = calcular_detalles_adicionales_orden(carrito_ui, orden_juan["detalles"])
                self.assertEqual(faltantes_ui, [])
                self.assertEqual(len(extras_ui), 2)

                # 6. Validación financiera estricta: pago inconsistente ($5.000 vs orden ampliada a $10.000) debe RECHAZAR
                r_mismatch = await client.post(
                    f"/ventas/{orden_id}/autorizar-pago",
                    headers=h_maria,
                    json={
                        "idempotency_key": "cobro-maria-bad-001",
                        "terminal_id": 1,
                        "detalles_adicionales": extras_ui,
                        "pagos": [{"metodo": "Efectivo", "monto": 5000.0, "recibido": 5000.0, "cambio": 0.0}],
                    },
                )
                self.assertEqual(r_mismatch.status_code, 400)
                self.assertIn("10,000", r_mismatch.text)

                # Verificar rollback limpio tras fallo financiero (sigue Pendiente_Caja y sin rebajar vitrina)
                async with SessionLocal() as db:
                    v_chk = (await db.execute(select(Venta).where(Venta.id == orden_id))).scalars().first()
                    p_gas_chk = (await db.execute(select(Producto).where(Producto.codigo == "P-GAS-01"))).scalars().first()
                    self.assertEqual(v_chk.estado, "Pendiente_Caja")
                    self.assertEqual(float(v_chk.total), 5000.0)
                    self.assertEqual(float(p_gas_chk.stock_vitrina), 20.0)

                # 7. Cobro completo por $10.000 sin error de diferencia de valores
                r_cobro = await client.post(
                    f"/ventas/{orden_id}/autorizar-pago",
                    headers=h_maria,
                    json={
                        "idempotency_key": "cobro-maria-ok-001",
                        "terminal_id": 1,
                        "detalles_adicionales": extras_ui,
                        "pagos": [{"metodo": "Efectivo", "monto": 10000.0, "recibido": 10000.0, "cambio": 0.0}],
                    },
                )
                self.assertEqual(r_cobro.status_code, 200, r_cobro.text)
                venta_final = r_cobro.json()
                self.assertEqual(venta_final["estado"], "Completada")
                self.assertEqual(float(venta_final["total_original_orden"]), 5000.0)
                self.assertEqual(float(venta_final["total"]), 10000.0)
                self.assertEqual(venta_final["usuario_id"], 10)  # Responsable original: Juan
                self.assertEqual(venta_final["cobrado_por_id"], 12)  # Cobrado en caja por María
                self.assertEqual(len(venta_final["detalles"]), 3)

                origenes = {d["item_codigo"]: d["origen_linea"] for d in venta_final["detalles"]}
                self.assertEqual(origenes[srv_juan["codigo"]], "OPERARIO")
                self.assertEqual(origenes["P-GAS-01"], "CAJA")
                self.assertEqual(origenes["P-LIB-01"], "CAJA")

                # 11. Idempotencia: reintentar cobro con la misma clave o sobre orden ya completada NO duplica venta/comisión
                r_idem = await client.post(
                    f"/ventas/{orden_id}/autorizar-pago",
                    headers=h_maria,
                    json={
                        "idempotency_key": "cobro-maria-ok-001",
                        "terminal_id": 1,
                        "detalles_adicionales": extras_ui,
                        "pagos": [{"metodo": "Efectivo", "monto": 10000.0, "recibido": 10000.0, "cambio": 0.0}],
                    },
                )
                self.assertEqual(r_idem.status_code, 200, r_idem.text)
                self.assertEqual(r_idem.json()["id"], orden_id)

                r_dup_2 = await client.post(
                    f"/ventas/{orden_id}/autorizar-pago",
                    headers=h_maria,
                    json={
                        "idempotency_key": "cobro-maria-ok-otro-intento",
                        "terminal_id": 1,
                        "detalles_adicionales": [],
                        "pagos": [{"metodo": "Efectivo", "monto": 10000.0}],
                    },
                )
                self.assertEqual(r_dup_2.status_code, 200)
                self.assertEqual(r_dup_2.json()["id"], orden_id)
                self.assertEqual(len(r_dup_2.json()["pagos"]), 1)

                # 8, 9, 10 & 14. Verificar comisión 10% ($500) solo sobre servicio de Juan,
                # existencia en BD única, mi-cuenta, mi-recaudo e inventario descontado únicamente en físicos
                async with SessionLocal() as db:
                    ventas_all = (await db.execute(select(Venta).where(Venta.id == orden_id))).scalars().all()
                    self.assertEqual(len(ventas_all), 1)

                    coms = (await db.execute(select(Comision).where(Comision.venta_id == orden_id))).scalars().all()
                    self.assertEqual(len(coms), 1)
                    self.assertEqual(coms[0].usuario_id, 10)
                    self.assertEqual(float(coms[0].porcentaje), 10.0)
                    self.assertEqual(float(coms[0].valor_servicio), 5000.0)
                    self.assertEqual(float(coms[0].utilidad), 5000.0)
                    self.assertEqual(float(coms[0].monto_comision), 500.0)
                    self.assertEqual(coms[0].estado, "Pendiente")

                    p_gas = (await db.execute(select(Producto).where(Producto.codigo == "P-GAS-01"))).scalars().first()
                    p_lib = (await db.execute(select(Producto).where(Producto.codigo == "P-LIB-01"))).scalars().first()
                    self.assertEqual(float(p_gas.stock_vitrina), 19.0)
                    self.assertEqual(float(p_lib.stock_vitrina), 19.0)

                    movs_fin = (
                        await db.execute(
                            select(MovimientoFinanciero).where(
                                MovimientoFinanciero.entidad_origen_id == str(orden_id),
                                MovimientoFinanciero.origen_modulo == "VENTAS",
                            )
                        )
                    ).scalars().all()
                    pagos_bd = (await db.execute(select(Pago).where(Pago.venta_id == orden_id))).scalars().all()
                    self.assertEqual(len(pagos_bd), 1)
                    self.assertEqual(float(pagos_bd[0].monto), 10000.0)
                    if movs_fin:
                        self.assertEqual(float(sum(float(m.monto) for m in movs_fin)), 10000.0)

                r_cta_juan = await client.get("/nomina/mi-cuenta", headers=h_juan)
                self.assertEqual(r_cta_juan.status_code, 200, r_cta_juan.text)
                cta_j = r_cta_juan.json()
                self.assertEqual(float(cta_j["porcentaje_comision"]), 10.0)
                self.assertEqual(float(cta_j["total_vendido"]), 5000.0)
                self.assertEqual(float(cta_j["comision_generada"]), 500.0)
                self.assertEqual(float(cta_j["comision_pendiente"]), 500.0)
                self.assertEqual(float(cta_j["comision_pagada"]), 0.0)
                self.assertEqual(float(cta_j["comision_en_espera_caja"]), 0.0)
                self.assertEqual(len(cta_j["historial"]), 1)
                self.assertEqual(cta_j["historial"][0]["item_nombre"], "Impresión a Color")

                r_rec_juan = await client.get("/nomina/mi-recaudo", headers=h_juan)
                self.assertEqual(r_rec_juan.status_code, 200, r_rec_juan.text)
                self.assertEqual(float(r_rec_juan.json()["comision_pendiente"]), 500.0)

                # María NO puede consultar la cuenta privada de Juan
                r_maria_espia = await client.get("/nomina/empleados/10/cuenta", headers=h_maria)
                self.assertEqual(r_maria_espia.status_code, 403)

                # 9 (verificación Control de Usuarios). Actualizar % de Juan a 12% sin enviar tipo_remuneracion
                r_upd_pct = await client.put(
                    "/usuarios/10",
                    headers=h_admin,
                    json={"porcentaje_comision": 12.0},
                )
                self.assertEqual(r_upd_pct.status_code, 200, r_upd_pct.text)
                self.assertEqual(float(r_upd_pct.json()["porcentaje_comision"]), 12.0)

                # Restaurar a 10%
                r_upd_pct2 = await client.put(
                    "/usuarios/10",
                    headers=h_admin,
                    json={"porcentaje_comision": 10.0},
                )
                self.assertEqual(r_upd_pct2.status_code, 200)

                # 12 (parte B) & 16. Liquidación de la comisión ($500) pasa a Liquidada, descuenta caja y NO genera otra comisión
                r_liq = await client.post(
                    "/nomina/liquidaciones",
                    headers=h_admin,
                    json={
                        "usuario_id": 10,
                        "usuario_nombre": "juan_op",
                        "metodo_pago": "Efectivo",
                        "observaciones": "Pago comisión impresión Juan",
                        "idempotency_key": "liq-juan-com-001",
                    },
                )
                self.assertEqual(r_liq.status_code, 200, r_liq.text)
                self.assertEqual(float(r_liq.json()["total_comisiones"]), 500.0)
                self.assertEqual(float(r_liq.json()["total_liquidado"]), 500.0)

                # Segundo intento de liquidar no debe generar comisión nueva ni pagar otra vez
                r_liq2 = await client.post(
                    "/nomina/liquidaciones",
                    headers=h_admin,
                    json={
                        "usuario_id": 10,
                        "usuario_nombre": "juan_op",
                        "metodo_pago": "Efectivo",
                        "idempotency_key": "liq-juan-com-002",
                    },
                )
                self.assertEqual(r_liq2.status_code, 400)

                r_cta_juan_post = await client.get("/nomina/mi-cuenta", headers=h_juan)
                self.assertEqual(r_cta_juan_post.status_code, 200)
                self.assertEqual(float(r_cta_juan_post.json()["comision_pendiente"]), 0.0)
                self.assertEqual(float(r_cta_juan_post.json()["comision_pagada"]), 500.0)

                # 13. Anulación de una segunda orden/venta NO conserva comisión efectiva y desactivar servicio con historial lo preserva
                r_ord2 = await client.post(
                    "/ventas",
                    headers=h_juan,
                    json={
                        "idempotency_key": "orden-juan-anular-002",
                        "terminal_id": 1,
                        "estado": "Pendiente_Caja",
                        "subtotal": 5000.0,
                        "descuento": 0.0,
                        "total": 5000.0,
                        "pagos": [],
                        "detalles": [
                            {
                                "tipo_item": "Servicio",
                                "item_id": srv_juan["id"],
                                "item_codigo": srv_juan["codigo"],
                                "item_nombre": "Impresión a Color",
                                "precio_original": 5000.0,
                                "precio_vendido": 5000.0,
                                "cantidad": 1,
                                "descuento": 0.0,
                                "subtotal": 5000.0,
                                "costo_unitario": 0.0,
                            }
                        ],
                    },
                )
                self.assertIn(r_ord2.status_code, (200, 201), r_ord2.text)
                ord2_id = r_ord2.json()["id"]

                r_cob2 = await client.post(
                    f"/ventas/{ord2_id}/autorizar-pago",
                    headers=h_maria,
                    json={
                        "idempotency_key": "cobro-ord2-ok",
                        "terminal_id": 1,
                        "detalles_adicionales": [],
                        "pagos": [{"metodo": "Efectivo", "monto": 5000.0, "recibido": 5000.0, "cambio": 0.0}],
                    },
                )
                self.assertEqual(r_cob2.status_code, 200)

                r_anula = await client.post(f"/ventas/{ord2_id}/anular", headers=h_admin)
                self.assertEqual(r_anula.status_code, 200, r_anula.text)

                async with SessionLocal() as db:
                    com2 = (await db.execute(select(Comision).where(Comision.venta_id == ord2_id))).scalars().first()
                    self.assertEqual(com2.estado, "Anulada")

                r_cta_tras_anula = await client.get("/nomina/mi-cuenta", headers=h_juan)
                self.assertEqual(float(r_cta_tras_anula.json()["comision_pendiente"]), 0.0)
                self.assertEqual(float(r_cta_tras_anula.json()["comision_pagada"]), 500.0)

                # Desactivar servicio de Juan que ya tiene historial de venta -> pasa a Inactivo sin borrar historial
                r_del_hist = await client.delete(f"/servicios/{srv_juan['id']}", headers=h_juan)
                self.assertIn(r_del_hist.status_code, (200, 204), r_del_hist.text)
                async with SessionLocal() as db:
                    s_chk = (await db.execute(select(Servicio).where(Servicio.id == srv_juan["id"]))).scalars().first()
                    self.assertIsNotNone(s_chk)
                    self.assertEqual(s_chk.estado, "Inactivo")

                # 17. Escenario multi-operario (Pedro 15%) y segunda cajera (Laura)
                r_srv_pedro = await client.post(
                    "/servicios",
                    headers=h_pedro,
                    json={
                        "nombre": "Planos Plotter Pedro",
                        "categoria": "Plotter",
                        "precio_venta": 20000.0,
                        "tipo_servicio": "Interno",
                        "genera_comision": True,
                    },
                )
                self.assertIn(r_srv_pedro.status_code, (200, 201), r_srv_pedro.text)
                srv_p = r_srv_pedro.json()

                h_laura = await self._login(client, "laura_cajera", "CajeraLaura2026*")
                r_ord_p = await client.post(
                    "/ventas",
                    headers=h_pedro,
                    json={
                        "idempotency_key": "orden-pedro-001",
                        "terminal_id": 1,
                        "estado": "Pendiente_Caja",
                        "subtotal": 20000.0,
                        "descuento": 0.0,
                        "total": 20000.0,
                        "pagos": [],
                        "detalles": [
                            {
                                "tipo_item": "Servicio",
                                "item_id": srv_p["id"],
                                "item_codigo": srv_p["codigo"],
                                "item_nombre": srv_p["nombre"],
                                "precio_original": 20000.0,
                                "precio_vendido": 20000.0,
                                "cantidad": 1,
                                "descuento": 0.0,
                                "subtotal": 20000.0,
                                "costo_unitario": 0.0,
                            }
                        ],
                    },
                )
                self.assertIn(r_ord_p.status_code, (200, 201), r_ord_p.text)
                ord_p_id = r_ord_p.json()["id"]

                r_cob_laura = await client.post(
                    f"/ventas/{ord_p_id}/autorizar-pago",
                    headers=h_laura,
                    json={
                        "idempotency_key": "cobro-laura-pedro-001",
                        "terminal_id": 1,
                        "detalles_adicionales": [
                            {
                                "tipo_item": "Producto",
                                "item_id": 201,
                                "item_codigo": "P-GAS-01",
                                "item_nombre": "Gaseosa Postobón 400ml",
                                "precio_original": 3000.0,
                                "precio_vendido": 3000.0,
                                "cantidad": 1,
                                "descuento": 0.0,
                                "subtotal": 3000.0,
                            }
                        ],
                        "pagos": [{"metodo": "Efectivo", "monto": 23000.0, "recibido": 25000.0, "cambio": 2000.0}],
                    },
                )
                self.assertEqual(r_cob_laura.status_code, 200, r_cob_laura.text)

                r_cta_pedro = await client.get("/nomina/mi-cuenta", headers=h_pedro)
                self.assertEqual(r_cta_pedro.status_code, 200)
                self.assertEqual(float(r_cta_pedro.json()["comision_pendiente"]), 3000.0)  # 15% de $20.000
                self.assertEqual(float(r_cta_pedro.json()["total_vendido"]), 20000.0)

        asyncio.run(run())

    def test_15_descuento_materiales_servicio_en_operario(self):
        """15. Verifica que los materiales consumidos por un servicio se descuenten e idempotentemente."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_local = os.path.join(tmpdir, "ventas_mat.db")
            old_env = os.environ.get("VMPOS_DB_PATH")
            os.environ["VMPOS_DB_PATH"] = db_local
            try:
                conn = sqlite3.connect(db_local)
                conn.executescript(
                    """
                    CREATE TABLE productos (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        codigo TEXT,
                        nombre TEXT,
                        costo REAL DEFAULT 0.0,
                        stock REAL DEFAULT 0.0,
                        stock_bodega REAL DEFAULT 0.0
                    );
                    CREATE TABLE inventario_operarios (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        usuario_id INTEGER,
                        usuario_nombre TEXT,
                        producto_id INTEGER,
                        codigo_producto TEXT,
                        nombre_producto TEXT,
                        unidad_medida TEXT DEFAULT 'Hoja',
                        unidad_base TEXT DEFAULT 'Hoja',
                        capacidad_por_unidad REAL DEFAULT 1.0,
                        stock_disponible REAL DEFAULT 0.0,
                        total_consumido REAL DEFAULT 0.0,
                        ultimo_movimiento TEXT,
                        fecha_actualizacion TEXT,
                        updated_at TEXT
                    );
                    CREATE TABLE consumos_materiales_venta (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        venta_id INTEGER,
                        numero_factura TEXT,
                        usuario_responsable TEXT,
                        producto_id INTEGER,
                        codigo_producto TEXT,
                        nombre_producto TEXT,
                        cantidad_consumida REAL,
                        unidad_medida TEXT,
                        saldo_anterior REAL,
                        saldo_restante REAL,
                        costo_unitario REAL,
                        costo_total REAL,
                        fecha TEXT,
                        hora TEXT,
                        estado TEXT,
                        observaciones TEXT
                    );
                    CREATE TABLE movimientos_inventario (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        fecha TEXT,
                        hora TEXT,
                        producto_id INTEGER,
                        codigo_producto TEXT,
                        nombre_producto TEXT,
                        tipo_movimiento TEXT,
                        cantidad REAL,
                        unidad_medida TEXT,
                        ubicacion_origen TEXT,
                        ubicacion_destino TEXT,
                        stock_origen_ant REAL,
                        stock_origen_des REAL,
                        stock_destino_ant REAL,
                        stock_destino_des REAL,
                        costo_unitario REAL,
                        valor_total REAL,
                        referencia TEXT,
                        usuario TEXT,
                        observaciones TEXT,
                        estado TEXT
                    );
                    INSERT INTO productos (id, codigo, nombre, costo, stock, stock_bodega)
                    VALUES (50, 'MAT-01', 'Pliego Bond', 250.0, 100.0, 100.0);
                    INSERT INTO inventario_operarios (usuario_id, usuario_nombre, producto_id, codigo_producto, nombre_producto, unidad_medida, stock_disponible, total_consumido)
                    VALUES (10, 'juan_op', 50, 'MAT-01', 'Pliego Bond', 'Hoja', 20.0, 0.0);
                    """
                )
                conn.commit()
                from interface.materiales_manager import descontar_materiales_venta

                res1 = descontar_materiales_venta(
                    venta_id=777,
                    numero_factura="FAC-777",
                    usuario_operario="juan_op",
                    items_materiales=[{"producto_id": 50, "codigo": "MAT-01", "nombre": "Pliego Bond", "cantidad": 4.0, "unidad": "Hoja"}],
                    conn=conn,
                    observaciones="Servicio de impresión",
                )
                self.assertTrue(res1.get("ok"))

                # Segunda llamada con misma venta_id debe ser idempotente (sin doble descuento)
                res2 = descontar_materiales_venta(
                    venta_id=777,
                    numero_factura="FAC-777",
                    usuario_operario="juan_op",
                    items_materiales=[{"producto_id": 50, "codigo": "MAT-01", "nombre": "Pliego Bond", "cantidad": 4.0, "unidad": "Hoja"}],
                    conn=conn,
                )
                self.assertTrue(res2.get("ok"))

                saldo = conn.execute("SELECT stock_disponible, total_consumido FROM inventario_operarios WHERE producto_id = 50").fetchone()
                self.assertEqual(float(saldo[0]), 16.0)
                self.assertEqual(float(saldo[1]), 4.0)
                conn.close()
            finally:
                if old_env is None:
                    os.environ.pop("VMPOS_DB_PATH", None)
                else:
                    os.environ["VMPOS_DB_PATH"] = old_env

    def test_18_compilacion_multiplataforma_y_helper_ui(self):
        """18. Verifica compilación limpia de módulos modificados y detección de ítems faltantes en UI."""
        modulos = [
            "server/models/venta.py",
            "server/schemas/venta.py",
            "server/database.py",
            "server/main.py",
            "server/services/venta_service.py",
            "server/routers/ventas.py",
            "server/routers/usuarios.py",
            "server/routers/nomina.py",
            "server/routers/servicios.py",
            "server/routers/inventario_central.py",
            "interface/ventas_menu.py",
            "interface/nomina_manager.py",
            "interface/menu_inicio.py",
            "interface/usuarios_menu.py",
        ]
        for rel in modulos:
            src = (ROOT_DIR / rel).read_text(encoding="utf-8")
            compile(src, str(ROOT_DIR / rel), "exec")

        from interface.ventas_menu import calcular_detalles_adicionales_orden

        extras, falt = calcular_detalles_adicionales_orden(
            detalles_carrito=[{"item_codigo": "P-GAS-01", "item_nombre": "Gaseosa", "precio_vendido": 3000.0, "cantidad": 1}],
            detalles_originales=[{"item_codigo": "S-001", "item_nombre": "Impresión", "precio_vendido": 5000.0, "cantidad": 1}],
        )
        self.assertEqual(len(extras), 1)
        self.assertEqual(len(falt), 1)
        self.assertIsNotNone(importlib.util.find_spec("interface.nomina_manager"))


if __name__ == "__main__":
    unittest.main()
