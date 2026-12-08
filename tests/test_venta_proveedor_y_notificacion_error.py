"""
Pruebas de regresión:
1. Venta de producto físico asociado a proveedor en consignación/comisión
   (verifica corrección de `NameError: name 'detalle' is not defined` -> `det`).
2. Manejo de excepciones internas en VentaService sin filtrar errores crudos de Python.
3. Formateador `formatear_error_venta_usuario` en `interface/ventas_menu.py` para mostrar
   mensajes claros, concretos y no técnicos al cajero/administrador.
"""

import asyncio
import os
import shutil
import tempfile
import unittest
from datetime import datetime
from unittest.mock import MagicMock

from fastapi import HTTPException
from sqlalchemy.future import select


class TestVentaProductoProveedorYNotificacionError(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="vmpos_vta_prov_")
        self.server_db_path = os.path.join(self.tmpdir, "vmpos_server_test.db")
        self.local_db_path = os.path.join(self.tmpdir, "ventas_local_test.db")
        self.local_usr_path = os.path.join(self.tmpdir, "usuarios_local_test.db")

        self._prev_db_url = os.environ.get("VMPOS_DATABASE_URL")
        self._prev_db_ventas = os.environ.get("VMPOS_DB_VENTAS")
        self._prev_db_usuarios = os.environ.get("VMPOS_DB_USUARIOS")

        os.environ["VMPOS_DATABASE_URL"] = f"sqlite+aiosqlite:///{self.server_db_path}"
        os.environ["VMPOS_DB_VENTAS"] = self.local_db_path
        os.environ["VMPOS_DB_USUARIOS"] = self.local_usr_path
        os.environ["VMPOS_ADMIN_USER"] = "admin_prov_vta"
        os.environ["VMPOS_ADMIN_PASSWORD"] = "AdminProv2026!#"

        from server import database as db_mod
        from server.config import settings

        self._orig_settings_url = settings.DATABASE_URL
        settings.DATABASE_URL = f"sqlite+aiosqlite:///{self.server_db_path}"
        db_mod.engine = db_mod._crear_engine(settings.DATABASE_URL)
        db_mod.SessionLocal.configure(bind=db_mod.engine)
        self.db_mod = db_mod

        from fastapi.testclient import TestClient
        from server.main import app

        self.client = TestClient(app)
        self.client.__enter__()

        from server.middleware.auth import hash_password
        from server.models.usuario import Usuario
        from server.models.proveedor import Proveedor

        async def _seed():
            async with db_mod.SessionLocal() as db:
                res = await db.execute(select(Usuario).where(Usuario.usuario == "admin_prov_vta"))
                if not res.scalars().first():
                    db.add(
                        Usuario(
                            nombre="Admin",
                            apellidos="Pruebas",
                            usuario="admin_prov_vta",
                            password_hash=hash_password("AdminProv2026!#"),
                            rol="Administrador",
                            tipo_remuneracion="Fija",
                            salario_diario=0.0,
                            porcentaje_comision=0.0,
                            estado="Activo",
                            requiere_cambio_password=False,
                        )
                    )
                prov = Proveedor(
                    nombre="Distribuidora Aliada Test",
                    documento_nit="900123456-7",
                    estado="Activo",
                )
                db.add(prov)
                await db.commit()
                await db.refresh(prov)
                return prov.id

        self.prov_id = asyncio.run(_seed())

        r_log = self.client.post(
            "/auth/login",
            json={"usuario": "admin_prov_vta", "password": "AdminProv2026!#", "terminal_id": 1},
        )
        self.assertEqual(r_log.status_code, 200, r_log.text)
        self.headers = {"Authorization": f"Bearer {r_log.json()['access_token']}"}

        # Abrir sesión de caja
        self.client.post(
            "/caja/abrir",
            json={"monto_inicial": 50000.0, "terminal_id": 1},
            headers=self.headers,
        )

    def tearDown(self):
        try:
            self.client.__exit__(None, None, None)
        except Exception:
            pass
        try:
            asyncio.run(self.db_mod.engine.dispose())
        except Exception:
            pass

        from server.config import settings

        settings.DATABASE_URL = self._orig_settings_url
        self.db_mod.engine = self.db_mod._crear_engine(self._orig_settings_url)
        self.db_mod.SessionLocal.configure(bind=self.db_mod.engine)

        for key, prev in (
            ("VMPOS_DATABASE_URL", self._prev_db_url),
            ("VMPOS_DB_VENTAS", self._prev_db_ventas),
            ("VMPOS_DB_USUARIOS", self._prev_db_usuarios),
        ):
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev

        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_venta_producto_fisico_con_proveedor_consignacion_exitosa(self):
        """
        Regresión para NameError ('detalle' vs 'det'):
        Vender un producto físico con proveedor_id, costo=0 y comisión 20%
        debe completarse con 200 OK, fijar costo_unitario en DetalleVenta
        y crear CuentaPorPagar + actualizar saldo del proveedor.
        """
        r_prod = self.client.post(
            "/inventario/articulo",
            json={
                "codigo": "CONS-001",
                "nombre": "Crema Facial Consignación",
                "tipo_producto": "Fisico",
                "categoria": "Cuidado",
                "unidad_medida": "Unidad",
                "precio": 50000.0,
                "costo": 0.0,
                "stock_bodega": 0.0,
                "stock_vitrina": 10.0,
                "proveedor_id": self.prov_id,
                "porcentaje_comision": 20.0,
            },
            headers=self.headers,
        )
        self.assertIn(r_prod.status_code, (200, 201), r_prod.text)
        prod = r_prod.json()

        payload_venta = {
            "cliente_documento": "Consumidor Final",
            "cliente_nombre": "Consumidor Final",
            "subtotal": 100000.0,
            "descuento_total": 0.0,
            "total": 100000.0,
            "metodo_pago_principal": "Efectivo",
            "recibido": 100000.0,
            "cambio": 0.0,
            "idempotency_key": f"prov-prod-test-{datetime.now().timestamp()}",
            "detalles": [
                {
                    "tipo_item": "Producto",
                    "item_id": prod["id"],
                    "item_codigo": prod["codigo"],
                    "item_nombre": prod["nombre"],
                    "precio_original": 50000.0,
                    "precio_vendido": 50000.0,
                    "cantidad": 2.0,
                    "descuento": 0.0,
                    "subtotal": 100000.0,
                    "costo_unitario": 0.0,
                }
            ],
            "pagos": [{"metodo": "Efectivo", "monto": 100000.0}],
        }

        r_vta = self.client.post("/ventas", json=payload_venta, headers=self.headers)
        self.assertEqual(r_vta.status_code, 200, f"Falló venta con proveedor: {r_vta.text}")
        venta_data = r_vta.json()
        venta_id = venta_data["id"]

        from server.models.venta import DetalleVenta
        from server.models.finanzas import CuentaPorPagar
        from server.models.proveedor import Proveedor

        async def _verificar_bd():
            async with self.db_mod.SessionLocal() as db:
                res_det = await db.execute(select(DetalleVenta).where(DetalleVenta.venta_id == venta_id))
                det = res_det.scalars().first()
                res_cxp = await db.execute(select(CuentaPorPagar).where(CuentaPorPagar.venta_id == venta_id))
                cxp = res_cxp.scalars().first()
                res_prov = await db.execute(select(Proveedor).where(Proveedor.id == self.prov_id))
                prov = res_prov.scalars().first()
                return det, cxp, prov

        det, cxp, prov = asyncio.run(_verificar_bd())
        self.assertIsNotNone(det)
        # 100,000 - 20% = 80,000 total CxP -> 40,000 costo unitario
        self.assertAlmostEqual(float(det.costo_unitario), 40000.0, places=2)
        self.assertIsNotNone(cxp)
        self.assertEqual(cxp.proveedor_id, self.prov_id)
        self.assertAlmostEqual(float(cxp.monto), 80000.0, places=2)
        self.assertAlmostEqual(float(cxp.monto_comision), 20000.0, places=2)
        self.assertAlmostEqual(float(prov.saldo_acumulado), 80000.0, places=2)

    def test_formatear_error_venta_usuario_mensajes_concretos_no_tecnicos(self):
        """Verifica traducción clara de errores técnicos y conservación de motivos concretos."""
        from interface.ventas_menu import formatear_error_venta_usuario

        # 1. Error técnico crudo de Python o SQL -> mensaje amigable sin detalles internos
        msg_py = formatear_error_venta_usuario("name 'detalle' is not defined", status_code=400)
        self.assertNotIn("detalle", msg_py.lower())
        self.assertNotIn("is not defined", msg_py.lower())
        self.assertIn("problema interno", msg_py.lower())

        msg_sql = formatear_error_venta_usuario("sqlite3.OperationalError: database is locked", status_code=500)
        self.assertNotIn("sqlite3", msg_sql.lower())
        self.assertNotIn("operationalerror", msg_sql.lower())

        # 2. Error de conexión o red (incluyendo URL en texto crudo) -> sin URL y claro
        msg_red = formatear_error_venta_usuario(
            "ConnectError: All connection attempts failed to http://192.168.20.46:8000/ventas"
        )
        self.assertNotIn("http://", msg_red)
        self.assertNotIn("192.168.20.46", msg_red)
        self.assertIn("conexión", msg_red.lower())

        # 3. Sesión expirada (401)
        msg_401 = formatear_error_venta_usuario("Could not validate credentials", status_code=401)
        self.assertIn("sesión", msg_401.lower())

        # 4. Errores de validación Pydantic (422) como lista -> claro, sin JSON crudo
        msg_422 = formatear_error_venta_usuario(
            [{"loc": ["body", "pagos", 0, "monto"], "msg": "Input should be a valid number"}],
            status_code=422,
        )
        self.assertNotIn("loc", msg_422)
        self.assertIn("monto del pago", msg_422.lower())

        # 5. Errores concretos del negocio -> se conservan exactos para guiar al cajero
        err_stock = "Stock insuficiente en vitrina para 'Camisa Roja'. Disponible: 1, solicitado: 3."
        self.assertEqual(formatear_error_venta_usuario(err_stock, status_code=400), err_stock)

        err_cred = "Límite de crédito excedido para 'Juan Pérez'. Saldo actual: $50,000."
        self.assertEqual(formatear_error_venta_usuario(err_cred, status_code=400), err_cred)

        # 6. Respuesta HTTP simulada con detail técnico y status 500
        resp_mock = MagicMock()
        resp_mock.status_code = 500
        resp_mock.json.return_value = {"detail": "KeyError: 'id'"}
        resp_mock.text = "Internal Server Error"
        msg_resp = formatear_error_venta_usuario(resp_mock)
        self.assertNotIn("KeyError", msg_resp)
        self.assertIn("problema interno", msg_resp.lower())

    def test_migracion_cuentas_por_pagar_legacy_sin_saldo_pendiente_permite_venta(self):
        """Verifica que asegurar_migraciones_sqlite agregue columnas faltantes y haga backfill seguro."""
        import sqlite3

        legacy_db = os.path.join(self.tmpdir, "legacy_cxp_test.db")
        conn = sqlite3.connect(legacy_db)
        conn.execute(
            """
            CREATE TABLE cuentas_por_pagar (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                proveedor_id INTEGER NOT NULL,
                venta_id INTEGER,
                concepto VARCHAR NOT NULL,
                monto FLOAT NOT NULL,
                monto_pagado FLOAT DEFAULT 0.0,
                estado VARCHAR DEFAULT 'Pendiente'
            );
            """
        )
        conn.execute(
            "INSERT INTO cuentas_por_pagar (proveedor_id, venta_id, concepto, monto, monto_pagado, estado) "
            "VALUES (1, 10, 'Consignación legacy', 50000.0, 15000.0, 'Pendiente');"
        )
        conn.execute(
            """
            CREATE TABLE inventario_operarios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_nombre TEXT NOT NULL,
                producto_id INTEGER NOT NULL,
                codigo_producto TEXT NOT NULL,
                nombre_producto TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE presentaciones_producto (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                producto_id INTEGER NOT NULL,
                codigo_producto TEXT NOT NULL,
                nombre_presentacion TEXT NOT NULL
            );
            """
        )
        conn.commit()
        conn.close()

        self.db_mod.asegurar_migraciones_sqlite(f"sqlite:///{legacy_db}")

        conn = sqlite3.connect(legacy_db)
        cols_cxp = {r[1] for r in conn.execute("PRAGMA table_info(cuentas_por_pagar);").fetchall()}
        cols_inv = {r[1] for r in conn.execute("PRAGMA table_info(inventario_operarios);").fetchall()}
        cols_pres = {r[1] for r in conn.execute("PRAGMA table_info(presentaciones_producto);").fetchall()}
        saldo_backfill = conn.execute("SELECT saldo_pendiente FROM cuentas_por_pagar WHERE id = 1;").fetchone()[0]
        conn.close()

        self.assertIn("saldo_pendiente", cols_cxp)
        self.assertIn("numero_venta", cols_cxp)
        self.assertIn("created_at", cols_cxp)
        self.assertIn("created_at", cols_inv)
        self.assertIn("created_at", cols_pres)
        self.assertAlmostEqual(float(saldo_backfill), 35000.0, places=2)


if __name__ == "__main__":
    unittest.main()
