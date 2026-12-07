"""
Suite de Pruebas Integrales — Historial de Ventas por Producto en Gestión de Inventarios -> Catálogos

Valida exhaustivamente los 9 casos obligatorios de la especificación:
  1. Consultar el historial de un producto con ventas (columnas completas, descuentos, pago mixto).
  2. Consultar un producto sin ventas (respuesta vacía y mensaje claro al usuario).
  3. Consultar un solo día (respetando la fecha efectiva de la venta, no created_at/fecha_registro).
  4. Consultar un rango de fechas (incluyendo formato DD/MM/YYYY y rechazo de rangos invertidos).
  5. Consultar un producto cuya factura contiene varios artículos (aislamiento estricto por producto y tipo).
  6. Verificar cantidades, descuentos y totales del período (unidades, dinero, transacciones únicas).
  7. Verificar devoluciones, anulaciones y órdenes pendientes (anuladas excluidas de totales e identificadas).
  8. Verificar que los datos no se dupliquen (paridad API + espejo local SQLite + modo offline + garantía de solo lectura).
  9. Comprobar funcionamiento de la ventana emergente y botón «Historial de venta» en Tkinter (macOS/Windows + auditoría AST).
"""

import ast
import asyncio
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


class TestHistorialVentasProductoCatalogo(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="vmpos_hist_prod_test_")
        self.server_db_path = os.path.join(self.tmpdir, "vmpos_server_test.db")
        self.local_db_path = os.path.join(self.tmpdir, "ventas_local_test.db")
        self.local_usr_path = os.path.join(self.tmpdir, "usuarios_local_test.db")
        self.hoy = datetime.now().strftime("%Y-%m-%d")

        self._prev_db_url = os.environ.get("VMPOS_DATABASE_URL")
        self._prev_db_ventas = os.environ.get("VMPOS_DB_VENTAS")
        self._prev_db_usuarios = os.environ.get("VMPOS_DB_USUARIOS")

        os.environ["VMPOS_DATABASE_URL"] = f"sqlite+aiosqlite:///{self.server_db_path}"
        os.environ["VMPOS_DB_VENTAS"] = self.local_db_path
        os.environ["VMPOS_DB_USUARIOS"] = self.local_usr_path
        os.environ["VMPOS_ADMIN_USER"] = "admin_hist"
        os.environ["VMPOS_ADMIN_PASSWORD"] = "AdminHist2026!#"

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
        from sqlalchemy.future import select

        async def _seed_admin():
            async with db_mod.SessionLocal() as db:
                res = await db.execute(select(Usuario).where(Usuario.usuario == "admin_hist"))
                if not res.scalars().first():
                    db.add(
                        Usuario(
                            nombre="Carlos",
                            apellidos="Administrador",
                            usuario="admin_hist",
                            password_hash=hash_password("AdminHist2026!#"),
                            rol="Administrador",
                            tipo_remuneracion="Fija",
                            salario_diario=0.0,
                            porcentaje_comision=0.0,
                            estado="Activo",
                            requiere_cambio_password=False,
                        )
                    )
                    await db.commit()

        asyncio.run(_seed_admin())

        r_log = self.client.post(
            "/auth/login",
            json={"usuario": "admin_hist", "password": "AdminHist2026!#", "terminal_id": 1},
        )
        self.assertEqual(r_log.status_code, 200, r_log.text)
        self.token = r_log.json()["access_token"]
        self.headers = {"Authorization": f"Bearer {self.token}"}

        # Crear segundo vendedor para verificar columna Vendedor responsable
        r_vend = self.client.post(
            "/usuarios",
            json={
                "nombre": "Andrea",
                "apellidos": "Gómez",
                "usuario": "andrea_vta",
                "password": "UserHist2026!#",
                "rol": "Operario",
                "tipo_remuneracion": "Fija",
                "salario_diario": 40000.0,
                "porcentaje_comision": 0.0,
                "estado": "Activo",
            },
            headers=self.headers,
        )
        self.assertIn(r_vend.status_code, (200, 201), r_vend.text)
        r_log_v = self.client.post(
            "/auth/login",
            json={"usuario": "andrea_vta", "password": "UserHist2026!#", "terminal_id": 1},
        )
        self.assertEqual(r_log_v.status_code, 200, r_log_v.text)
        self.headers_vendedor = {"Authorization": f"Bearer {r_log_v.json()['access_token']}"}

        # Abrir sesión de caja para ventas en efectivo
        self.client.post(
            "/caja/abrir",
            json={"monto_inicial": 100000.0, "terminal_id": 1},
            headers=self.headers,
        )

        # Sembrar productos y servicio en Catálogo
        r_p1 = self.client.post(
            "/inventario/articulo",
            json={
                "codigo": "00001",
                "nombre": "Shampoo Keratina 500ml",
                "tipo_producto": "Fisico",
                "categoria": "Capilar",
                "unidad_medida": "Unidad",
                "precio": 25000.0,
                "costo": 12000.0,
                "stock_bodega": 10.0,
                "stock_vitrina": 40.0,
            },
            headers=self.headers,
        )
        self.assertIn(r_p1.status_code, (200, 201), r_p1.text)
        self.prod_a = r_p1.json()

        r_p2 = self.client.post(
            "/inventario/articulo",
            json={
                "codigo": "00002",
                "nombre": "Mascarilla Hidratante",
                "tipo_producto": "Fisico",
                "categoria": "Capilar",
                "unidad_medida": "Unidad",
                "precio": 18000.0,
                "costo": 8000.0,
                "stock_bodega": 5.0,
                "stock_vitrina": 30.0,
            },
            headers=self.headers,
        )
        self.assertIn(r_p2.status_code, (200, 201), r_p2.text)
        self.prod_b = r_p2.json()

        r_p3 = self.client.post(
            "/inventario/articulo",
            json={
                "codigo": "00099",
                "nombre": "Aceite Argán Sin Ventas",
                "tipo_producto": "Fisico",
                "categoria": "Tratamientos",
                "unidad_medida": "Unidad",
                "precio": 35000.0,
                "costo": 16000.0,
                "stock_bodega": 8.0,
                "stock_vitrina": 12.0,
            },
            headers=self.headers,
        )
        self.assertIn(r_p3.status_code, (200, 201), r_p3.text)
        self.prod_sin_ventas = r_p3.json()

        r_s1 = self.client.post(
            "/inventario/articulo",
            json={
                "codigo": "S00001",
                "nombre": "Corte y Cepillado",
                "tipo_producto": "Servicio",
                "categoria": "Peluquería",
                "unidad_medida": "Servicio",
                "precio": 30000.0,
                "costo": 0.0,
            },
            headers=self.headers,
        )
        self.assertIn(r_s1.status_code, (200, 201), r_s1.text)
        self.serv_1 = r_s1.json()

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

        if self._prev_db_url is None:
            os.environ.pop("VMPOS_DATABASE_URL", None)
        else:
            os.environ["VMPOS_DATABASE_URL"] = self._prev_db_url

        if self._prev_db_ventas is None:
            os.environ.pop("VMPOS_DB_VENTAS", None)
        else:
            os.environ["VMPOS_DB_VENTAS"] = self._prev_db_ventas

        if self._prev_db_usuarios is None:
            os.environ.pop("VMPOS_DB_USUARIOS", None)
        else:
            os.environ["VMPOS_DB_USUARIOS"] = self._prev_db_usuarios

        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _crear_venta(
        self,
        detalles,
        pagos,
        fecha=None,
        hora=None,
        descuento=0.0,
        headers=None,
        estado="Completada",
    ):
        subtotal = round(sum(float(d["subtotal"]) for d in detalles), 2)
        total = round(subtotal - float(descuento or 0.0), 2)
        payload = {
            "terminal_id": 1,
            "subtotal": subtotal,
            "descuento": descuento,
            "total": total,
            "estado": estado,
            "pagos": pagos,
            "detalles": detalles,
        }
        if fecha:
            payload["fecha"] = fecha
            payload["es_venta_atrasada"] = (fecha != self.hoy)
        if hora:
            payload["hora"] = hora
        r = self.client.post("/ventas", json=payload, headers=headers or self.headers)
        self.assertIn(r.status_code, (200, 201), r.text)
        return r.json()

    def test_01_producto_con_ventas_descuento_y_pago_mixto(self):
        """Caso 1 y 6: Historial de producto con ventas, descuento en línea, pago mixto y totales exactos."""
        # Venta 1 hoy: 2 unidades a $25,000 con descuento de $3,000 -> total línea $47,000 (Efectivo, Andrea)
        v1 = self._crear_venta(
            detalles=[
                {
                    "tipo_item": "Producto",
                    "item_id": self.prod_a["id"],
                    "item_codigo": "00001",
                    "item_nombre": self.prod_a["nombre"],
                    "precio_original": 25000.0,
                    "precio_vendido": 25000.0,
                    "cantidad": 2.0,
                    "descuento": 3000.0,
                    "subtotal": 47000.0,
                    "costo_unitario": 12000.0,
                }
            ],
            pagos=[{"metodo": "Efectivo", "monto": 47000.0, "recibido": 50000.0, "cambio": 3000.0}],
            fecha=self.hoy,
            hora="09:15:00",
            headers=self.headers_vendedor,
        )

        # Venta 2 hoy: 3 unidades a $25,000 sin descuento -> $75,000 (Mixto Efectivo + Transferencia, Carlos Admin)
        v2 = self._crear_venta(
            detalles=[
                {
                    "tipo_item": "Producto",
                    "item_id": self.prod_a["id"],
                    "item_codigo": "00001",
                    "item_nombre": self.prod_a["nombre"],
                    "precio_original": 25000.0,
                    "precio_vendido": 25000.0,
                    "cantidad": 3.0,
                    "descuento": 0.0,
                    "subtotal": 75000.0,
                    "costo_unitario": 12000.0,
                }
            ],
            pagos=[
                {"metodo": "Efectivo", "monto": 25000.0, "recibido": 25000.0, "cambio": 0.0},
                {"metodo": "Transferencia", "monto": 50000.0, "recibido": 50000.0, "cambio": 0.0},
            ],
            fecha=self.hoy,
            hora="11:40:00",
            headers=self.headers,
        )

        r = self.client.get(
            "/inventario/historial-ventas-producto",
            params={"codigo": "00001", "fecha_inicio": self.hoy, "fecha_fin": self.hoy},
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()

        # Identificación del producto desde BD
        self.assertEqual(data["producto"]["codigo"], "00001")
        self.assertEqual(data["producto"]["nombre"], "Shampoo Keratina 500ml")
        self.assertEqual(data["producto"]["categoria"], "Capilar")

        # Filas y columnas
        ventas = data["ventas"]
        self.assertEqual(len(ventas), 2)
        por_fac = {x["numero_factura"]: x for x in ventas}

        fila1 = por_fac[v1["numero"]]
        self.assertEqual(fila1["fecha"], self.hoy)
        self.assertEqual(fila1["hora"], "09:15:00")
        self.assertEqual(fila1["cantidad"], 2.0)
        self.assertEqual(fila1["precio_unitario"], 25000.0)
        self.assertEqual(fila1["descuento"], 3000.0)
        self.assertEqual(fila1["total_vendido"], 47000.0)
        self.assertEqual(fila1["metodo_pago"], "Efectivo")
        self.assertIn("Andrea", fila1["vendedor"])

        fila2 = por_fac[v2["numero"]]
        self.assertEqual(fila2["cantidad"], 3.0)
        self.assertEqual(fila2["descuento"], 0.0)
        self.assertEqual(fila2["total_vendido"], 75000.0)
        self.assertIn("Mixto", fila2["metodo_pago"])
        self.assertIn("Efectivo", fila2["metodo_pago"])
        self.assertIn("Transferencia", fila2["metodo_pago"])
        self.assertIn("Administrador", fila2["vendedor"])

        # Totales del período
        tot = data["totales"]
        self.assertAlmostEqual(tot["cantidad_total"], 5.0)
        self.assertAlmostEqual(tot["total_vendido"], 122000.0)
        self.assertEqual(tot["total_transacciones"], 2)

    def test_02_producto_sin_ventas(self):
        """Caso 2: Consultar producto existente sin ventas registradas retorna totales en cero sin error."""
        r = self.client.get(
            "/inventario/historial-ventas-producto",
            params={"codigo": "00099", "fecha_inicio": self.hoy, "fecha_fin": self.hoy},
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        self.assertEqual(data["producto"]["codigo"], "00099")
        self.assertEqual(data["producto"]["nombre"], "Aceite Argán Sin Ventas")
        self.assertEqual(data["producto"]["categoria"], "Tratamientos")
        self.assertEqual(data["ventas"], [])
        self.assertEqual(data["totales"]["cantidad_total"], 0.0)
        self.assertEqual(data["totales"]["total_vendido"], 0.0)
        self.assertEqual(data["totales"]["total_transacciones"], 0)

    def test_03_dia_unico_y_rango_fechas_respetando_fecha_real_de_venta(self):
        """Casos 3 y 4: Filtro de un solo día y rango de fechas respetando fecha efectiva de venta (no created_at)."""
        # Las 3 ventas se crean HOY en created_at, pero tienen fechas operativas reales distintas:
        self._crear_venta(
            detalles=[
                {
                    "tipo_item": "Producto",
                    "item_id": self.prod_a["id"],
                    "item_codigo": "00001",
                    "item_nombre": self.prod_a["nombre"],
                    "precio_original": 25000.0,
                    "precio_vendido": 25000.0,
                    "cantidad": 1.0,
                    "descuento": 0.0,
                    "subtotal": 25000.0,
                    "costo_unitario": 12000.0,
                }
            ],
            pagos=[{"metodo": "Efectivo", "monto": 25000.0, "recibido": 25000.0, "cambio": 0.0}],
            fecha="2026-11-10",
            hora="10:00:00",
        )
        v_dia_15 = self._crear_venta(
            detalles=[
                {
                    "tipo_item": "Producto",
                    "item_id": self.prod_a["id"],
                    "item_codigo": "00001",
                    "item_nombre": self.prod_a["nombre"],
                    "precio_original": 25000.0,
                    "precio_vendido": 25000.0,
                    "cantidad": 4.0,
                    "descuento": 0.0,
                    "subtotal": 100000.0,
                    "costo_unitario": 12000.0,
                }
            ],
            pagos=[{"metodo": "Transferencia", "monto": 100000.0, "recibido": 100000.0, "cambio": 0.0}],
            fecha="2026-11-15",
            hora="14:30:00",
        )
        self._crear_venta(
            detalles=[
                {
                    "tipo_item": "Producto",
                    "item_id": self.prod_a["id"],
                    "item_codigo": "00001",
                    "item_nombre": self.prod_a["nombre"],
                    "precio_original": 25000.0,
                    "precio_vendido": 25000.0,
                    "cantidad": 2.0,
                    "descuento": 0.0,
                    "subtotal": 50000.0,
                    "costo_unitario": 12000.0,
                }
            ],
            pagos=[{"metodo": "Efectivo", "monto": 50000.0, "recibido": 50000.0, "cambio": 0.0}],
            fecha="2026-11-20",
            hora="16:45:00",
        )

        # A) Consultar HOY: ninguna de esas ventas atrasadas debe filtrarse erróneamente por created_at == hoy
        r_hoy = self.client.get(
            "/inventario/historial-ventas-producto",
            params={"codigo": "00001", "fecha_inicio": self.hoy, "fecha_fin": self.hoy},
            headers=self.headers,
        )
        self.assertEqual(r_hoy.status_code, 200)
        self.assertEqual(r_hoy.json()["ventas"], [])

        # B) Consultar un solo día específico (misma fecha inicio y fin: 2026-11-15)
        r_un_dia = self.client.get(
            "/inventario/historial-ventas-producto",
            params={"codigo": "00001", "fecha_inicio": "2026-11-15", "fecha_fin": "2026-11-15"},
            headers=self.headers,
        )
        self.assertEqual(r_un_dia.status_code, 200)
        d_dia = r_un_dia.json()
        self.assertEqual(len(d_dia["ventas"]), 1)
        self.assertEqual(d_dia["ventas"][0]["numero_factura"], v_dia_15["numero"])
        self.assertAlmostEqual(d_dia["totales"]["cantidad_total"], 4.0)
        self.assertAlmostEqual(d_dia["totales"]["total_vendido"], 100000.0)
        self.assertEqual(d_dia["totales"]["total_transacciones"], 1)

        # C) Consultar rango de fechas (12/11/2026 al 22/11/2026 usando formato DD/MM/YYYY) -> incluye días 15 y 20 (6 und, $150k)
        r_rango = self.client.get(
            "/inventario/historial-ventas-producto",
            params={"codigo": "00001", "fecha_inicio": "12/11/2026", "fecha_fin": "22/11/2026"},
            headers=self.headers,
        )
        self.assertEqual(r_rango.status_code, 200)
        d_rng = r_rango.json()
        self.assertEqual(len(d_rng["ventas"]), 2)
        self.assertAlmostEqual(d_rng["totales"]["cantidad_total"], 6.0)
        self.assertAlmostEqual(d_rng["totales"]["total_vendido"], 150000.0)
        self.assertEqual(d_rng["totales"]["total_transacciones"], 2)

        # D) Validar rechazo de rango invertido (fecha_inicio > fecha_fin)
        r_inv = self.client.get(
            "/inventario/historial-ventas-producto",
            params={"codigo": "00001", "fecha_inicio": "2026-11-25", "fecha_fin": "2026-11-10"},
            headers=self.headers,
        )
        self.assertEqual(r_inv.status_code, 400)

    def test_04_factura_con_varios_articulos_aislamiento_estricto(self):
        """Caso 5: Factura multi-artículo muestra únicamente las líneas y montos del producto seleccionado."""
        # Factura combinada con Producto A ($50,000), Producto B ($54,000) y Servicio S00001 ($30,000) -> Total factura $134,000
        # Nótese además que Producto A tiene id=1 en `productos` y Servicio S00001 tiene id=1 en `servicios`!
        v_multi = self._crear_venta(
            detalles=[
                {
                    "tipo_item": "Producto",
                    "item_id": self.prod_a["id"],
                    "item_codigo": "00001",
                    "item_nombre": self.prod_a["nombre"],
                    "precio_original": 25000.0,
                    "precio_vendido": 25000.0,
                    "cantidad": 2.0,
                    "descuento": 0.0,
                    "subtotal": 50000.0,
                    "costo_unitario": 12000.0,
                },
                {
                    "tipo_item": "Producto",
                    "item_id": self.prod_b["id"],
                    "item_codigo": "00002",
                    "item_nombre": self.prod_b["nombre"],
                    "precio_original": 18000.0,
                    "precio_vendido": 18000.0,
                    "cantidad": 3.0,
                    "descuento": 0.0,
                    "subtotal": 54000.0,
                    "costo_unitario": 8000.0,
                },
                {
                    "tipo_item": "Servicio",
                    "item_id": self.serv_1["id"],
                    "item_codigo": "S00001",
                    "item_nombre": self.serv_1["nombre"],
                    "precio_original": 30000.0,
                    "precio_vendido": 30000.0,
                    "cantidad": 1.0,
                    "descuento": 0.0,
                    "subtotal": 30000.0,
                    "costo_unitario": 0.0,
                },
            ],
            pagos=[{"metodo": "Efectivo", "monto": 134000.0, "recibido": 134000.0, "cambio": 0.0}],
            fecha=self.hoy,
        )

        # Consultar Producto A (00001): SOLO debe aparecer la línea de 2 und ($50,000), nunca $134,000 ni el Servicio id=1
        r_a = self.client.get(
            "/inventario/historial-ventas-producto",
            params={"codigo": "00001", "producto_id": self.prod_a["id"], "tipo_producto": "Fisico"},
            headers=self.headers,
        )
        self.assertEqual(r_a.status_code, 200)
        da = r_a.json()
        self.assertEqual(len(da["ventas"]), 1)
        self.assertEqual(da["ventas"][0]["numero_factura"], v_multi["numero"])
        self.assertAlmostEqual(da["ventas"][0]["cantidad"], 2.0)
        self.assertAlmostEqual(da["ventas"][0]["total_vendido"], 50000.0)
        self.assertAlmostEqual(da["totales"]["cantidad_total"], 2.0)
        self.assertAlmostEqual(da["totales"]["total_vendido"], 50000.0)
        self.assertEqual(da["totales"]["total_transacciones"], 1)

        # Consultar Servicio S00001: SOLO debe aparecer 1 servicio ($30,000), sin mezclarse con Producto id=1
        r_s = self.client.get(
            "/inventario/historial-ventas-producto",
            params={"codigo": "S00001", "producto_id": self.serv_1["id"], "tipo_producto": "Servicio"},
            headers=self.headers,
        )
        self.assertEqual(r_s.status_code, 200)
        ds = r_s.json()
        self.assertEqual(len(ds["ventas"]), 1)
        self.assertAlmostEqual(ds["totales"]["cantidad_total"], 1.0)
        self.assertAlmostEqual(ds["totales"]["total_vendido"], 30000.0)

    def test_05_anulaciones_devoluciones_y_ordenes_pendientes(self):
        """Caso 7: Ventas anuladas excluidas de totales efectivos e identificables; devoluciones parciales neteadas."""
        # 1. Venta efectiva (5 und -> $125,000)
        v_ok = self._crear_venta(
            detalles=[
                {
                    "tipo_item": "Producto",
                    "item_id": self.prod_a["id"],
                    "item_codigo": "00001",
                    "item_nombre": self.prod_a["nombre"],
                    "precio_original": 25000.0,
                    "precio_vendido": 25000.0,
                    "cantidad": 5.0,
                    "descuento": 0.0,
                    "subtotal": 125000.0,
                    "costo_unitario": 12000.0,
                }
            ],
            pagos=[{"metodo": "Efectivo", "monto": 125000.0, "recibido": 125000.0, "cambio": 0.0}],
            fecha=self.hoy,
        )

        # 2. Venta que luego se ANULA (3 und -> $75,000; genera además DEVOLUCION_VENTA 'ANULACION-...' en Kárdex)
        v_anul = self._crear_venta(
            detalles=[
                {
                    "tipo_item": "Producto",
                    "item_id": self.prod_a["id"],
                    "item_codigo": "00001",
                    "item_nombre": self.prod_a["nombre"],
                    "precio_original": 25000.0,
                    "precio_vendido": 25000.0,
                    "cantidad": 3.0,
                    "descuento": 0.0,
                    "subtotal": 75000.0,
                    "costo_unitario": 12000.0,
                }
            ],
            pagos=[{"metodo": "Efectivo", "monto": 75000.0, "recibido": 75000.0, "cambio": 0.0}],
            fecha=self.hoy,
        )
        r_anular = self.client.post(
            f"/ventas/{v_anul['id']}/anular",
            json={"motivo": "Error en digitación del cliente", "terminal_id": 1},
            headers=self.headers,
        )
        self.assertEqual(r_anular.status_code, 200, r_anular.text)

        # 3. Orden en cola sin cobrar (Pendiente_Caja): NO debe aparecer como venta
        self._crear_venta(
            detalles=[
                {
                    "tipo_item": "Producto",
                    "item_id": self.prod_a["id"],
                    "item_codigo": "00001",
                    "item_nombre": self.prod_a["nombre"],
                    "precio_original": 25000.0,
                    "precio_vendido": 25000.0,
                    "cantidad": 2.0,
                    "descuento": 0.0,
                    "subtotal": 50000.0,
                    "costo_unitario": 12000.0,
                }
            ],
            pagos=[],
            fecha=self.hoy,
            estado="Pendiente_Caja",
        )

        # 4. Devolución independiente de 1 unidad en Kárdex (no proveniente de ANULACION-* ni EDIT-REV-*)
        from server.models.inventario import MovimientoInventario

        async def _insertar_devolucion_parcial():
            async with self.db_mod.SessionLocal() as db:
                db.add(
                    MovimientoInventario(
                        fecha=self.hoy,
                        hora="17:20:00",
                        producto_id=self.prod_a["id"],
                        codigo_producto="00001",
                        nombre_producto=self.prod_a["nombre"],
                        tipo="DEVOLUCION_VENTA",
                        cantidad=1.0,
                        unidad_medida="Unidad",
                        ubicacion_origen="CLIENTE",
                        ubicacion_destino="VITRINA",
                        stock_anterior=42.0,
                        stock_nuevo=43.0,
                        costo_unitario=12000.0,
                        valor_total=12000.0,
                        referencia=f"DEV-PARCIAL-{v_ok['numero']}",
                        usuario_nombre="Carlos Administrador",
                        observacion="Devolución parcial de 1 unidad por empaque",
                        estado="Completado",
                    )
                )
                await db.commit()

        asyncio.run(_insertar_devolucion_parcial())

        r = self.client.get(
            "/inventario/historial-ventas-producto",
            params={"codigo": "00001", "fecha_inicio": self.hoy, "fecha_fin": self.hoy},
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()

        # Deben aparecer exactamente 3 filas: v_ok (Completada), v_anul (Anulada), y DEV-PARCIAL (Devolución)
        # (NI la orden Pendiente_Caja, NI un duplicado por el movimiento ANULACION-V-...)
        self.assertEqual(len(data["ventas"]), 3)
        tipos = {x["numero_factura"]: (x["tipo_operacion"], x["estado"], x["es_efectiva"]) for x in data["ventas"]}
        self.assertEqual(tipos[v_ok["numero"]], ("VENTA", "Completada", True))
        self.assertEqual(tipos[v_anul["numero"]], ("ANULADA", "Anulada", False))
        self.assertEqual(tipos[f"DEV-PARCIAL-{v_ok['numero']}"], ("DEVOLUCION", "Devolución", True))

        # Totales netos efectivos: 5 vendidas - 1 devuelta = 4 unidades ($125,000 - $25,000 = $100,000), 1 transacción efectiva, 1 anulada excluida
        tot = data["totales"]
        self.assertAlmostEqual(tot["cantidad_total"], 4.0)
        self.assertAlmostEqual(tot["total_vendido"], 100000.0)
        self.assertEqual(tot["total_transacciones"], 1)
        self.assertEqual(tot["transacciones_anuladas"], 1)

    def test_06_no_duplicacion_sincronizacion_fallback_sqlite_y_solo_lectura(self):
        """Caso 8 y Protección del Sistema: Sin duplicados con espejo SQLite, fallback offline y 100% solo lectura."""
        from interface.database_manager import inicializar_base_datos
        from interface.inventario_manager import obtener_historial_ventas_producto
        from interface.ventas_menu import guardar_venta_sqlite

        inicializar_base_datos(self.local_db_path)
        conn_loc = sqlite3.connect(self.local_db_path)
        conn_loc.execute(
            """
            INSERT INTO productos (codigo, nombre, categoria, unidad_medida, precio, costo, stock, stock_bodega, stock_vitrina, tipo_producto, estado)
            VALUES ('00001', 'Shampoo Keratina 500ml', 'Capilar', 'Unidad', 25000.0, 12000.0, 50, 10, 40, 'Fisico', 'Activo')
            """
        )
        conn_loc.commit()

        # Registrar venta en servidor central Y en espejo local SQLite (tal como hace ventas_menu.py)
        v_srv = self._crear_venta(
            detalles=[
                {
                    "tipo_item": "Producto",
                    "item_id": self.prod_a["id"],
                    "item_codigo": "00001",
                    "item_nombre": self.prod_a["nombre"],
                    "precio_original": 25000.0,
                    "precio_vendido": 25000.0,
                    "cantidad": 2.0,
                    "descuento": 0.0,
                    "subtotal": 50000.0,
                    "costo_unitario": 12000.0,
                }
            ],
            pagos=[{"metodo": "Efectivo", "monto": 50000.0, "recibido": 50000.0, "cambio": 0.0}],
            fecha=self.hoy,
            hora="13:10:00",
        )
        guardar_venta_sqlite(
            doc_cliente="Consumidor Final",
            total=50000.0,
            metodo_pago="Efectivo",
            detalles=[
                {
                    "item_codigo": "00001",
                    "item_nombre": "Shampoo Keratina 500ml",
                    "precio_vendido": 25000.0,
                    "cantidad": 2,
                    "subtotal": 50000.0,
                }
            ],
            operario_nombre="Carlos Administrador",
            numero_factura=v_srv["numero"],
            fecha=self.hoy,
            hora="13:10:00",
        )

        # Snapshot de existencias y movimientos ANTES de consultar
        r_cat_antes = self.client.get("/inventario/articulo/00001", headers=self.headers).json()
        r_kdx_antes = self.client.get("/inventario/kardex", params={"filtro_codigo": "00001"}, headers=self.headers).json()

        # A) Con API activa: obtener_historial_ventas_producto NO debe duplicar la venta entre servidor y espejo local
        def _fake_api_get(path, params=None, timeout=None):
            return self.client.get(path, params=params, headers=self.headers)

        with patch("interface.inventario_manager.api.get", side_effect=_fake_api_get):
            res_online = obtener_historial_ventas_producto(
                codigo="00001",
                fecha_inicio=self.hoy,
                fecha_fin=self.hoy,
            )
        self.assertEqual(len(res_online["ventas"]), 1)
        self.assertAlmostEqual(res_online["totales"]["cantidad_total"], 2.0)
        self.assertAlmostEqual(res_online["totales"]["total_vendido"], 50000.0)
        self.assertEqual(res_online["totales"]["total_transacciones"], 1)

        # B) Modo Offline / SQLite local (`ventas.db` con tabla `detalle_ventas`): paridad exacta sin duplicados
        res_offline = obtener_historial_ventas_producto(
            codigo="00001",
            fecha_inicio=self.hoy,
            fecha_fin=self.hoy,
            conn=conn_loc,
        )
        conn_loc.close()
        self.assertEqual(len(res_offline["ventas"]), 1)
        self.assertEqual(res_offline["ventas"][0]["numero_factura"], v_srv["numero"])
        self.assertAlmostEqual(res_offline["totales"]["cantidad_total"], 2.0)
        self.assertAlmostEqual(res_offline["totales"]["total_vendido"], 50000.0)
        self.assertEqual(res_offline["totales"]["total_transacciones"], 1)

        # C) Verificar garantía de SOLO LECTURA: stock y kárdex intactos
        r_cat_despues = self.client.get("/inventario/articulo/00001", headers=self.headers).json()
        r_kdx_despues = self.client.get("/inventario/kardex", params={"filtro_codigo": "00001"}, headers=self.headers).json()
        self.assertEqual(r_cat_antes["stock"], r_cat_despues["stock"])
        self.assertEqual(r_cat_antes["stock_bodega"], r_cat_despues["stock_bodega"])
        self.assertEqual(r_cat_antes["stock_vitrina"], r_cat_despues["stock_vitrina"])
        self.assertEqual(len(r_kdx_antes), len(r_kdx_despues))

    def test_08_descuento_de_factura_y_transacciones_unicas(self):
        """Caso 6 extendido: Descuento global de factura prorrateado y conteo único de factura con múltiples líneas."""
        # Factura con 2 líneas del mismo producto 00001 (1 und $25k + 1 und $25k = $50k) + producto 00002 ($50k -> no, 2x$18k=$36k, hagamos 00002 a $50k precio vendido)
        # Subtotal factura = $100,000, Descuento global = $10,000 (10%) -> Total factura = $90,000
        v_desc = self._crear_venta(
            detalles=[
                {
                    "tipo_item": "Producto",
                    "item_id": self.prod_a["id"],
                    "item_codigo": "00001",
                    "item_nombre": self.prod_a["nombre"],
                    "precio_original": 25000.0,
                    "precio_vendido": 25000.0,
                    "cantidad": 1.0,
                    "descuento": 0.0,
                    "subtotal": 25000.0,
                    "costo_unitario": 12000.0,
                },
                {
                    "tipo_item": "Producto",
                    "item_id": self.prod_a["id"],
                    "item_codigo": "00001",
                    "item_nombre": self.prod_a["nombre"],
                    "precio_original": 25000.0,
                    "precio_vendido": 25000.0,
                    "cantidad": 1.0,
                    "descuento": 0.0,
                    "subtotal": 25000.0,
                    "costo_unitario": 12000.0,
                },
                {
                    "tipo_item": "Producto",
                    "item_id": self.prod_b["id"],
                    "item_codigo": "00002",
                    "item_nombre": self.prod_b["nombre"],
                    "precio_original": 18000.0,
                    "precio_vendido": 25000.0,
                    "cantidad": 2.0,
                    "descuento": 0.0,
                    "subtotal": 50000.0,
                    "costo_unitario": 8000.0,
                },
            ],
            pagos=[{"metodo": "Efectivo", "monto": 90000.0, "recibido": 90000.0, "cambio": 0.0}],
            descuento=10000.0,
            fecha=self.hoy,
        )

        r = self.client.get(
            "/inventario/historial-ventas-producto",
            params={"codigo": "00001", "fecha_inicio": self.hoy, "fecha_fin": self.hoy},
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        # 2 líneas de detalle de 00001 en la misma factura v_desc
        self.assertEqual(len(data["ventas"]), 2)
        for fila in data["ventas"]:
            self.assertEqual(fila["numero_factura"], v_desc["numero"])
            self.assertAlmostEqual(fila["descuento"], 2500.0)
            self.assertAlmostEqual(fila["total_vendido"], 22500.0)

        # Totales de 00001: 2 unidades, $45,000 netos, 1 sola transacción (factura única)
        self.assertAlmostEqual(data["totales"]["cantidad_total"], 2.0)
        self.assertAlmostEqual(data["totales"]["total_vendido"], 45000.0)
        self.assertEqual(data["totales"]["total_transacciones"], 1)

    def test_07_ventana_emergente_tkinter_y_auditoria_ast_multiplataforma(self):
        """Caso 9: Verificación real de modal Tkinter, filtros por defecto/rango/limpiar y auditoría AST de widgets."""
        # 1. Auditoría AST en interface/ para asegurar que NINGÚN constructor de widget reciba tuplas en padx/pady
        widgets_tk = {
            "Frame", "Label", "Button", "Entry", "Canvas", "Text", "Checkbutton",
            "Radiobutton", "Toplevel", "LabelFrame", "Spinbox", "Listbox", "Scrollbar",
        }
        errores_ast = []
        interface_dir = os.path.join(ROOT_DIR, "interface")
        for fname in os.listdir(interface_dir):
            if not fname.endswith(".py"):
                continue
            fpath = os.path.join(interface_dir, fname)
            with open(fpath, "r", encoding="utf-8") as fh:
                source = fh.read()
            tree = ast.parse(source, filename=fpath)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fn = node.func.attr if isinstance(node.func, ast.Attribute) else (
                        node.func.id if isinstance(node.func, ast.Name) else ""
                    )
                    if fn in widgets_tk:
                        for kw in node.keywords:
                            if kw.arg in ("padx", "pady") and isinstance(kw.value, (ast.Tuple, ast.List)):
                                errores_ast.append(f"{fname}:{node.lineno} {fn}({kw.arg}=tuple)")
        self.assertEqual(errores_ast, [], f"Constructores Tkinter inválidos detectados: {errores_ast}")

        # 2. Verificar presencia del botón «Historial de venta» en Catálogos
        with open(os.path.join(interface_dir, "inventario_menu.py"), "r", encoding="utf-8") as fh:
            menu_src = fh.read()
        self.assertIn('"Historial de venta"', menu_src)
        self.assertIn("abrir_historial_ventas_seleccionado", menu_src)

        # 3. Prueba funcional en vivo del modal Tkinter (si hay display / Tcl disponible)
        import tkinter as tk
        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError:
            # Entorno CI headless puro sin servidor gráfico
            return

        try:
            # Registrar una venta ayer y otra hoy
            self._crear_venta(
                detalles=[
                    {
                        "tipo_item": "Producto",
                        "item_id": self.prod_a["id"],
                        "item_codigo": "00001",
                        "item_nombre": self.prod_a["nombre"],
                        "precio_original": 25000.0,
                        "precio_vendido": 25000.0,
                        "cantidad": 2.0,
                        "descuento": 0.0,
                        "subtotal": 50000.0,
                        "costo_unitario": 12000.0,
                    }
                ],
                pagos=[{"metodo": "Efectivo", "monto": 50000.0, "recibido": 50000.0, "cambio": 0.0}],
                fecha=self.hoy,
            )
            self._crear_venta(
                detalles=[
                    {
                        "tipo_item": "Producto",
                        "item_id": self.prod_a["id"],
                        "item_codigo": "00001",
                        "item_nombre": self.prod_a["nombre"],
                        "precio_original": 25000.0,
                        "precio_vendido": 25000.0,
                        "cantidad": 3.0,
                        "descuento": 0.0,
                        "subtotal": 75000.0,
                        "costo_unitario": 12000.0,
                    }
                ],
                pagos=[{"metodo": "Transferencia", "monto": 75000.0, "recibido": 75000.0, "cambio": 0.0}],
                fecha="2026-11-05",
            )

            from interface.inventario_menu import abrir_modal_historial_ventas_producto

            def _fake_api_get(path, params=None, timeout=None):
                return self.client.get(path, params=params, headers=self.headers)

            with patch("interface.inventario_manager.api.get", side_effect=_fake_api_get):
                # A) Al abrir muestra por defecto las ventas del día actual (2 und, $50,000, 1 transacción)
                modal = abrir_modal_historial_ventas_producto(root, codigo="00001")
                refs = modal._hist_refs
                self.assertEqual(refs["var_fecha_ini"].get(), self.hoy)
                self.assertEqual(refs["var_fecha_fin"].get(), self.hoy)
                self.assertIn("00001", refs["lbl_prod_cod"].cget("text"))
                self.assertIn("Shampoo Keratina 500ml", refs["lbl_prod_nom"].cget("text"))
                self.assertIn("Capilar", refs["lbl_prod_cat"].cget("text"))
                self.assertEqual(refs["lbl_tot_unidades"].cget("text"), "2 Unidad")
                self.assertEqual(refs["lbl_tot_dinero"].cget("text"), "$50,000 COP")
                self.assertEqual(refs["lbl_tot_transacciones"].cget("text"), "1")

                # B) Limpiar filtros muestra todas las fechas (5 und, $125,000, 2 transacciones)
                refs["limpiar_filtros_fecha"]()
                self.assertEqual(refs["var_fecha_ini"].get(), "")
                self.assertEqual(refs["var_fecha_fin"].get(), "")
                self.assertEqual(refs["lbl_tot_unidades"].cget("text"), "5 Unidad")
                self.assertEqual(refs["lbl_tot_dinero"].cget("text"), "$125,000 COP")
                self.assertEqual(refs["lbl_tot_transacciones"].cget("text"), "2")
                modal.destroy()

                # C) Producto sin ventas muestra mensaje claro de ausencia de ventas
                modal_vacio = abrir_modal_historial_ventas_producto(root, codigo="00099")
                refs_v = modal_vacio._hist_refs
                self.assertIn("No existen ventas registradas", refs_v["lbl_aviso_vacio"].cget("text"))
                self.assertEqual(refs_v["lbl_tot_transacciones"].cget("text"), "0")
                modal_vacio.destroy()
                del refs, refs_v, modal, modal_vacio
                import gc
                gc.collect()
        finally:
            try:
                root.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
