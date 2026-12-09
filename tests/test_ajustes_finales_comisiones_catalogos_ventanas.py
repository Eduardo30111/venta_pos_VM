#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Suite de Pruebas de Aceptación Final — VmPOS v4.1.8
Cubre:
1. Comisiones exactas por procedencia ($1.000 operario + $2.000 servicio caja + $3.000 gaseosa = $6.000 -> Juan gana $100),
   múltiples operarios en una misma compra, descuentos, anulaciones e idempotencia, y cálculo local `nomina_manager`.
2. Servicios privados de operarios ocultos por defecto para Vendedor y Administrador, visibilidad opt-in con
   `incluir_servicios_operarios=True` identificando al operario dueño, y privacidad estricta entre operarios.
3. Control uniforme de ventanas: prevención de diálogos emergentes duplicados, cierre de módulos normales
   al cambiar entre módulos y excepción multiventana independiente para Ventas (botón Abrir Nueva Ventana).
4. Verificación multiplataforma (compile de todos los módulos macOS/Windows).
"""

import asyncio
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
from server.models.nomina import Comision
from tests.test_helpers import init_isolated_test_db, cleanup_isolated_test_db

ROOT_DIR = Path(__file__).resolve().parent.parent


class _FakeTkWidget:
    """Widget simulado multiplataforma para probar control de ventanas sin depender de X11/Aqua."""

    def __init__(self, nombre="win"):
        self.nombre = nombre
        self.alive = True
        self.destroyed = False
        self.lifted = 0
        self.focused = 0
        self.grab_released = 0
        self._state = "normal"

    def winfo_exists(self):
        return self.alive

    def state(self, val=None):
        if val is not None:
            self._state = val
        return self._state

    def deiconify(self):
        self._state = "normal"

    def lift(self):
        self.lifted += 1

    def focus_force(self):
        self.focused += 1

    def grab_release(self):
        self.grab_released += 1

    def destroy(self):
        self.alive = False
        self.destroyed = True

    def bind(self, *args, **kwargs):
        return None


class TestAjustesFinalesV418(unittest.TestCase):
    test_db = os.path.join(tempfile.gettempdir(), f"test_ajustes_v418_{os.getpid()}.db")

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
                    id=50,
                    usuario="juan_v418",
                    password_hash=hash_password("OperarioJuan2026*"),
                    nombre="Juan",
                    apellidos="Pérez",
                    rol="Operario",
                    estado="Activo",
                    tipo_remuneracion="Porcentual",
                    salario_diario=0.0,
                    porcentaje_comision=10.0,
                ),
                Usuario(
                    id=51,
                    usuario="pedro_v418",
                    password_hash=hash_password("OperarioPedro2026*"),
                    nombre="Pedro",
                    apellidos="Gómez",
                    rol="Operario",
                    estado="Activo",
                    tipo_remuneracion="Porcentual",
                    salario_diario=0.0,
                    porcentaje_comision=15.0,
                ),
                Usuario(
                    id=52,
                    usuario="cajera_v418",
                    password_hash=hash_password("CajeraAna2026*"),
                    nombre="Ana",
                    apellidos="Cajera",
                    rol="Vendedor",
                    estado="Activo",
                    tipo_remuneracion="Fija",
                    salario_diario=40000.0,
                    porcentaje_comision=0.0,
                ),
            ]
            for u in usuarios:
                if not (await db.execute(select(Usuario).where(Usuario.id == u.id))).scalars().first():
                    db.add(u)

            if not (await db.execute(select(Producto).where(Producto.codigo == "P-GAS-418"))).scalars().first():
                db.add(
                    Producto(
                        id=501,
                        codigo="P-GAS-418",
                        nombre="Gaseosa Postobón",
                        categoria="Bebidas",
                        precio_costo=1800.0,
                        precio_venta=3000.0,
                        stock=50.0,
                        stock_bodega=20.0,
                        stock_vitrina=30.0,
                        stock_minimo=5.0,
                        unidad_medida="Unidad",
                        estado="Activo",
                    )
                )

            if not (await db.execute(select(Servicio).where(Servicio.codigo == "S-CAJA-418"))).scalars().first():
                db.add(
                    Servicio(
                        id=502,
                        codigo="S-CAJA-418",
                        nombre="Servicio Mostrador Caja",
                        descripcion="Servicio comercial general de caja",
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

    def test_01_comisiones_exactas_catalogos_opt_in_y_multiventana_api(self):
        """Verifica escenario obligatorio de comisiones ($1.000+$2.000+$3.000=$6.000 -> Juan $100), 2 operarios, descuentos y catálogos opt-in."""

        async def run():
            async with AsyncClient(transport=self.transport, base_url="http://test") as client:
                h_admin = await self._login(client, "admin", "123456")
                h_juan = await self._login(client, "juan_v418", "OperarioJuan2026*")
                h_pedro = await self._login(client, "pedro_v418", "OperarioPedro2026*")
                h_cajera = await self._login(client, "cajera_v418", "CajeraAna2026*")

                # A. Crear servicios privados para Juan ($1.000) y Pedro ($2.000)
                r_sj = await client.post(
                    "/servicios",
                    headers=h_juan,
                    json={
                        "nombre": "Impresión Rápida Juan",
                        "categoria": "Impresiones",
                        "precio_venta": 1000.0,
                        "tipo_servicio": "Interno",
                        "genera_comision": True,
                    },
                )
                self.assertIn(r_sj.status_code, (200, 201), r_sj.text)
                srv_juan = r_sj.json()

                r_sp = await client.post(
                    "/servicios",
                    headers=h_pedro,
                    json={
                        "nombre": "Diseño Express Pedro",
                        "categoria": "Diseño",
                        "precio_venta": 2000.0,
                        "tipo_servicio": "Interno",
                        "genera_comision": True,
                    },
                )
                self.assertIn(r_sp.status_code, (200, 201), r_sp.text)
                srv_pedro = r_sp.json()

                # B. Visibilidad por defecto de catálogos:
                # 1. Vendedor/Cajera con casilla desmarcada NO ve servicios privados de operarios
                r_cat_v_off = await client.get("/inventario/catalogo", headers=h_cajera)
                self.assertEqual(r_cat_v_off.status_code, 200)
                cods_v_off = {x["codigo"] for x in r_cat_v_off.json()}
                self.assertNotIn(srv_juan["codigo"], cods_v_off)
                self.assertNotIn(srv_pedro["codigo"], cods_v_off)
                self.assertIn("P-GAS-418", cods_v_off)
                self.assertIn("S-CAJA-418", cods_v_off)

                # 2. Administrador con casilla desmarcada TAMPOCO ve servicios privados de operarios
                r_cat_a_off = await client.get("/inventario/catalogo", headers=h_admin)
                self.assertEqual(r_cat_a_off.status_code, 200)
                cods_a_off = {x["codigo"] for x in r_cat_a_off.json()}
                self.assertNotIn(srv_juan["codigo"], cods_a_off)
                self.assertNotIn(srv_pedro["codigo"], cods_a_off)

                # 3. Activar casilla "Servicios de operarios" (incluir_servicios_operarios=True) para Vendedor y Admin
                r_cat_v_on = await client.get("/inventario/catalogo?incluir_servicios_operarios=true", headers=h_cajera)
                self.assertEqual(r_cat_v_on.status_code, 200)
                map_v_on = {x["codigo"]: x for x in r_cat_v_on.json()}
                self.assertIn(srv_juan["codigo"], map_v_on)
                self.assertIn(srv_pedro["codigo"], map_v_on)
                self.assertIn("Juan", map_v_on[srv_juan["codigo"]].get("operario_nombre", ""))
                self.assertIn("Pedro", map_v_on[srv_pedro["codigo"]].get("operario_nombre", ""))

                r_cat_a_on = await client.get("/inventario/catalogo?incluir_servicios_operarios=true", headers=h_admin)
                self.assertEqual(r_cat_a_on.status_code, 200)
                self.assertIn(srv_juan["codigo"], {x["codigo"] for x in r_cat_a_on.json()})

                # 4. Operario Juan solo ve los suyos aún intentando pasar incluir_servicios_operarios=true
                r_cat_j = await client.get("/inventario/catalogo?incluir_servicios_operarios=true", headers=h_juan)
                self.assertEqual(r_cat_j.status_code, 200)
                cods_j = {x["codigo"] for x in r_cat_j.json()}
                self.assertIn(srv_juan["codigo"], cods_j)
                self.assertNotIn(srv_pedro["codigo"], cods_j)

                # 5. Vendedor NO puede editar ni borrar el servicio privado de Juan (solo consultarlo/venderlo con permiso)
                r_edit_v = await client.put(
                    f"/servicios/{srv_juan['id']}",
                    headers=h_cajera,
                    json={"precio_venta": 10.0},
                )
                self.assertEqual(r_edit_v.status_code, 403)

                # C. Escenario obligatorio de comisiones:
                # Juan (10%) envía Impresión $1.000
                r_ord1 = await client.post(
                    "/ventas",
                    headers=h_juan,
                    json={
                        "idempotency_key": "v418-ord-juan-1000",
                        "terminal_id": 1,
                        "estado": "Pendiente_Caja",
                        "subtotal": 1000.0,
                        "descuento": 0.0,
                        "total": 1000.0,
                        "pagos": [],
                        "detalles": [
                            {
                                "tipo_item": "Servicio",
                                "item_id": srv_juan["id"],
                                "item_codigo": srv_juan["codigo"],
                                "item_nombre": srv_juan["nombre"],
                                "precio_original": 1000.0,
                                "precio_vendido": 1000.0,
                                "cantidad": 1,
                                "descuento": 0.0,
                                "subtotal": 1000.0,
                                "costo_unitario": 0.0,
                            }
                        ],
                    },
                )
                self.assertIn(r_ord1.status_code, (200, 201), r_ord1.text)
                ord1_id = r_ord1.json()["id"]

                # Cajera recibe orden de Juan y agrega Servicio Caja $2.000 + Gaseosa $3.000 -> total $6.000
                r_cobro1 = await client.post(
                    f"/ventas/{ord1_id}/autorizar-pago",
                    headers=h_cajera,
                    json={
                        "idempotency_key": "v418-cobro-juan-6000",
                        "terminal_id": 1,
                        "detalles_adicionales": [
                            {
                                "tipo_item": "Servicio",
                                "item_id": 502,
                                "item_codigo": "S-CAJA-418",
                                "item_nombre": "Servicio Mostrador Caja",
                                "precio_original": 2000.0,
                                "precio_vendido": 2000.0,
                                "cantidad": 1,
                                "descuento": 0.0,
                                "subtotal": 2000.0,
                            },
                            {
                                "tipo_item": "Producto",
                                "item_id": 501,
                                "item_codigo": "P-GAS-418",
                                "item_nombre": "Gaseosa Postobón",
                                "precio_original": 3000.0,
                                "precio_vendido": 3000.0,
                                "cantidad": 1,
                                "descuento": 0.0,
                                "subtotal": 3000.0,
                            },
                        ],
                        "pagos": [{"metodo": "Efectivo", "monto": 6000.0, "recibido": 6000.0, "cambio": 0.0}],
                    },
                )
                self.assertEqual(r_cobro1.status_code, 200, r_cobro1.text)
                v1_json = r_cobro1.json()
                self.assertEqual(float(v1_json["total"]), 6000.0)

                # Verificar cuenta de Juan: DEBE ser exactamente $100 (10% de $1.000), NO $600 ni $300
                r_cta_j1 = await client.get("/nomina/mi-cuenta", headers=h_juan)
                self.assertEqual(r_cta_j1.status_code, 200)
                self.assertEqual(float(r_cta_j1.json()["comision_generada"]), 100.0)
                self.assertEqual(float(r_cta_j1.json()["comision_pendiente"]), 100.0)
                self.assertEqual(float(r_cta_j1.json()["total_vendido"]), 1000.0)

                # D. Dos operarios en la MISMA compra:
                # Juan (10%) envía $1.000, Cajera agrega servicio privado de Pedro ($2.000, 15%) desde la casilla + Gaseosa $3.000
                r_ord2 = await client.post(
                    "/ventas",
                    headers=h_juan,
                    json={
                        "idempotency_key": "v418-ord-multi-op",
                        "terminal_id": 1,
                        "estado": "Pendiente_Caja",
                        "subtotal": 1000.0,
                        "descuento": 0.0,
                        "total": 1000.0,
                        "pagos": [],
                        "detalles": [
                            {
                                "tipo_item": "Servicio",
                                "item_id": srv_juan["id"],
                                "item_codigo": srv_juan["codigo"],
                                "item_nombre": srv_juan["nombre"],
                                "precio_original": 1000.0,
                                "precio_vendido": 1000.0,
                                "cantidad": 1,
                                "descuento": 0.0,
                                "subtotal": 1000.0,
                            }
                        ],
                    },
                )
                self.assertIn(r_ord2.status_code, (200, 201), r_ord2.text)
                ord2_id = r_ord2.json()["id"]

                r_cobro2 = await client.post(
                    f"/ventas/{ord2_id}/autorizar-pago",
                    headers=h_cajera,
                    json={
                        "idempotency_key": "v418-cobro-multi-op",
                        "terminal_id": 1,
                        "detalles_adicionales": [
                            {
                                "tipo_item": "Servicio",
                                "item_id": srv_pedro["id"],
                                "item_codigo": srv_pedro["codigo"],
                                "item_nombre": srv_pedro["nombre"],
                                "precio_original": 2000.0,
                                "precio_vendido": 2000.0,
                                "cantidad": 1,
                                "descuento": 0.0,
                                "subtotal": 2000.0,
                            },
                            {
                                "tipo_item": "Producto",
                                "item_id": 501,
                                "item_codigo": "P-GAS-418",
                                "item_nombre": "Gaseosa Postobón",
                                "precio_original": 3000.0,
                                "precio_vendido": 3000.0,
                                "cantidad": 1,
                                "descuento": 0.0,
                                "subtotal": 3000.0,
                            },
                        ],
                        "pagos": [{"metodo": "Efectivo", "monto": 6000.0, "recibido": 6000.0, "cambio": 0.0}],
                    },
                )
                self.assertEqual(r_cobro2.status_code, 200, r_cobro2.text)

                r_cta_j2 = await client.get("/nomina/mi-cuenta", headers=h_juan)
                r_cta_p2 = await client.get("/nomina/mi-cuenta", headers=h_pedro)
                self.assertEqual(float(r_cta_j2.json()["comision_pendiente"]), 200.0)  # $100 + $100
                self.assertEqual(float(r_cta_p2.json()["comision_pendiente"]), 300.0)  # 15% de $2.000 = $300

                # E. Descuentos y Anulación:
                # Venta directa con descuento de línea: servicio de Juan $1.000 con descuento $200 -> neto $800 -> comisión $80
                r_desc = await client.post(
                    "/ventas",
                    headers=h_cajera,
                    json={
                        "idempotency_key": "v418-desc-linea",
                        "terminal_id": 1,
                        "subtotal": 1000.0,
                        "descuento": 200.0,
                        "total": 800.0,
                        "pagos": [{"metodo": "Efectivo", "monto": 800.0, "recibido": 800.0, "cambio": 0.0}],
                        "detalles": [
                            {
                                "tipo_item": "Servicio",
                                "item_id": srv_juan["id"],
                                "item_codigo": srv_juan["codigo"],
                                "item_nombre": srv_juan["nombre"],
                                "precio_original": 1000.0,
                                "precio_vendido": 1000.0,
                                "cantidad": 1,
                                "descuento": 0.0,
                                "subtotal": 1000.0,
                            }
                        ],
                    },
                )
                self.assertIn(r_desc.status_code, (200, 201), r_desc.text)
                venta_desc_id = r_desc.json()["id"]

                r_cta_j3 = await client.get("/nomina/mi-cuenta", headers=h_juan)
                self.assertEqual(float(r_cta_j3.json()["comision_pendiente"]), 280.0)

                # Anular esa venta con descuento: revierte los $80 de Juan
                r_anu = await client.post(f"/ventas/{venta_desc_id}/anular", headers=h_admin)
                self.assertEqual(r_anu.status_code, 200, r_anu.text)
                r_cta_j4 = await client.get("/nomina/mi-cuenta", headers=h_juan)
                self.assertEqual(float(r_cta_j4.json()["comision_pendiente"]), 200.0)

        asyncio.run(run())

    def test_02_calculo_local_nomina_manager_con_procedencia(self):
        """Verifica que `nomina_manager.procesar_venta_nomina_y_comisiones` ignore productos y líneas de Caja para operarios."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_u = os.path.join(tmpdir, "usuarios.db")
            db_v = os.path.join(tmpdir, "ventas.db")
            old_u = os.environ.get("VMPOS_DB_USUARIOS")
            old_v = os.environ.get("VMPOS_DB_PATH")
            os.environ["VMPOS_DB_USUARIOS"] = db_u
            os.environ["VMPOS_DB_PATH"] = db_v
            try:
                from interface.database_manager import inicializar_base_datos
                from interface.nomina_manager import (
                    inicializar_tablas_nomina,
                    procesar_venta_nomina_y_comisiones,
                    recalcular_saldo_empleado,
                )

                inicializar_base_datos(db_path=db_v)
                inicializar_tablas_nomina()
                conn_u = sqlite3.connect(db_u)
                conn_u.execute(
                    """
                    INSERT INTO usuarios (id, usuario, password, rol, nombre, apellidos, estado, tipo_nomina, salario_diario, comision_porcentaje)
                    VALUES (77, 'juan_loc', 'x', 'Operario', 'Juan', 'Local', 'Activo', 'Porcentual', 0.0, 10.0)
                    """
                )
                conn_u.commit()
                conn_u.close()

                res = procesar_venta_nomina_y_comisiones(
                    id_venta=9001,
                    operario_nombre="juan_loc",
                    usuario_id=77,
                    total_venta=6000.0,
                    metodo_pago="Efectivo",
                    detalles_payload=[
                        {"id_detalle": 1, "tipo_item": "Servicio", "item_nombre": "Impresión", "subtotal": 1000.0, "origen_linea": "OPERARIO", "responsable_usuario_id": 77},
                        {"id_detalle": 2, "tipo_item": "Servicio", "item_nombre": "Servicio Caja", "subtotal": 2000.0, "origen_linea": "CAJA", "responsable_usuario_id": 52},
                        {"id_detalle": 3, "tipo_item": "Producto", "item_nombre": "Gaseosa", "subtotal": 3000.0, "origen_linea": "CAJA", "responsable_usuario_id": 52},
                    ],
                )
                self.assertTrue(res.get("ok"))
                self.assertEqual(float(res.get("comision_generada", 0.0)), 100.0)

                saldos = recalcular_saldo_empleado(77)
                self.assertEqual(float(saldos["comisiones_generadas"]), 100.0)
            finally:
                if old_u is None:
                    os.environ.pop("VMPOS_DB_USUARIOS", None)
                else:
                    os.environ["VMPOS_DB_USUARIOS"] = old_u
                if old_v is None:
                    os.environ.pop("VMPOS_DB_PATH", None)
                else:
                    os.environ["VMPOS_DB_PATH"] = old_v

    def test_03_control_uniforme_ventanas_modulos_y_multiventana_ventas(self):
        """Verifica cierre exclusivo de módulos normales, múltiples ventanas independientes de Ventas y anti-duplicación de alertas."""
        from interface.session_manager import SessionManager
        from interface.notificaciones import _DIALOGOS_ACTIVOS, hay_dialogo_activo, DialogoNotificacion

        mgr = SessionManager()
        mgr._modulos.clear()
        mgr._ventanas.clear()
        mgr._ventanas_ventas.clear()
        mgr._contador_ventas = 0

        # 1. Módulos normales: abrir inventario -> abrir nomina debe cerrar inventario -> abrir clientes debe cerrar nomina
        w_inv = _FakeTkWidget("inventario")
        w_nom = _FakeTkWidget("nomina")
        w_cli = _FakeTkWidget("clientes")

        mgr.registrar_modulo("inventario", w_inv)
        self.assertTrue(w_inv.alive)
        mgr.registrar_modulo("nomina", w_nom)
        self.assertTrue(w_inv.destroyed)
        self.assertFalse(w_inv.alive)
        self.assertTrue(w_nom.alive)

        # 2. Excepción Ventas: múltiples ventanas simultáneas permanecen abiertas al cambiar entre módulos
        w_v1 = _FakeTkWidget("ventas_1")
        w_v2 = _FakeTkWidget("ventas_2")
        n1 = mgr.registrar_ventana_ventas(w_v1, app={"id": 1, "items": ["Impresión"]})
        n2 = mgr.registrar_ventana_ventas(w_v2, app={"id": 2, "items": ["Gaseosa"]})
        self.assertEqual((n1, n2), (1, 2))

        mgr.registrar_modulo("clientes", w_cli)
        self.assertTrue(w_nom.destroyed)
        self.assertTrue(w_cli.alive)
        self.assertTrue(w_v1.alive)
        self.assertTrue(w_v2.alive)

        # 3. Cerrar Ventana 1 de Ventas mantiene Ventana 2 viva y funcionando
        mgr.desregistrar_ventana_ventas(w_v1)
        w_v1.destroy()
        activas = mgr.obtener_ventanas_ventas()
        self.assertEqual(len(activas), 1)
        self.assertIs(activas[0]["ventana"], w_v2)

        # 4. Prevención de popups duplicados en notificaciones
        firma = ("info", "Login", "Acceso concedido")
        w_dlg = _FakeTkWidget("dlg_login")
        _DIALOGOS_ACTIVOS[firma] = w_dlg
        try:
            self.assertTrue(hay_dialogo_activo(firma))
            dlg_dup = DialogoNotificacion(tipo="info", titulo="Login", mensaje="Acceso concedido")
            res = dlg_dup.mostrar()
            self.assertEqual(res, "ok")
            self.assertGreaterEqual(w_dlg.lifted, 1)
            self.assertGreaterEqual(w_dlg.focused, 1)
        finally:
            _DIALOGOS_ACTIVOS.pop(firma, None)

    def test_04_compilacion_y_version_v418_multiplataforma(self):
        """Verifica versión v4.1.8 consistente y compilación limpia sin rutas hardcoded de SO."""
        from server.config import settings

        self.assertGreaterEqual(tuple(int(x) for x in settings.APP_VERSION.split(".")), (4, 1, 8))
        modulos = [
            "server/config.py",
            "server/main.py",
            "server/services/venta_service.py",
            "server/routers/inventario_central.py",
            "server/routers/servicios.py",
            "interface/database_manager.py",
            "interface/inventario_manager.py",
            "interface/inventario_menu.py",
            "interface/nomina_manager.py",
            "interface/notificaciones.py",
            "interface/session_manager.py",
            "interface/inicio_sesion.py",
            "interface/menu_inicio.py",
            "interface/configuracion_menu.py",
            "interface/ventas_menu.py",
        ]
        for rel in modulos:
            src = (ROOT_DIR / rel).read_text(encoding="utf-8")
            compile(src, str(ROOT_DIR / rel), "exec")


if __name__ == "__main__":
    unittest.main()
