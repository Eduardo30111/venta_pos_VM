#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Suite Integral de Pruebas Contables y Financieras — VmPOS
Cubre los 10 escenarios obligatorios de la Auditoría Contable Integral:
  1. Nómina en efectivo ($60.000)
  2. Nómina por transferencia ($40.000)
  3. Gasto pendiente ($30.000)
  4. Pago posterior del gasto pendiente ($30.000)
  5. Compra de inventario a crédito + Pago a proveedor (sin doble conteo en P&G)
  6. Venta fiada ($50.000) + Abono ($20.000) (abono separado de ventas)
  7. Retiro de caja ($25.000) + Transferencia interna Caja -> Banco
  8. Cierre semanal / ecuación Saldo Inicial + Entradas - Salidas = Saldo Final Esperado
  9. Sincronización offline/reconexión + Reconciliación segura idempotente
 10. Compatibilidad multiplataforma, migraciones y reglas RBAC/Mixta
"""

import asyncio
import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient


class TestAuditoriaContableIntegral(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.mkdtemp(prefix="vmpos_audit_fin_")
        cls.srv_db_path = os.path.join(cls.tmp_dir, "vmpos_server_test.db")
        cls.ventas_db_path = os.path.join(cls.tmp_dir, "ventas_local_test.db")
        cls.usuarios_db_path = os.path.join(cls.tmp_dir, "usuarios_local_test.db")

        os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{cls.srv_db_path}"
        os.environ["VMPOS_DB_VENTAS"] = cls.ventas_db_path
        os.environ["VMPOS_DB_USUARIOS"] = cls.usuarios_db_path

        # Reconfigurar engine del servidor contra la BD temporal aislada
        import server.database as db_mod
        from server.config import settings
        settings.DATABASE_URL = os.environ["DATABASE_URL"]
        db_mod.engine = db_mod._crear_engine(settings.DATABASE_URL)
        db_mod.SessionLocal.configure(bind=db_mod.engine)
        from server.main import app

        cls.client = TestClient(app)
        cls.client.__enter__()

        # Crear administrador inicial y autenticar
        cls._crear_admin_y_login()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.client.__exit__(None, None, None)
        except Exception:
            pass
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    @classmethod
    def _crear_admin_y_login(cls):
        import server.database as db_mod
        from server.models.usuario import Usuario
        from server.middleware.auth import hash_password
        from sqlalchemy.future import select

        async def _seed():
            async with db_mod.SessionLocal() as db:
                res = await db.execute(select(Usuario).where(Usuario.usuario == "admin_audit"))
                u = res.scalars().first()
                if not u:
                    u = Usuario(
                        nombre="Admin",
                        apellidos="Auditoria",
                        usuario="admin_audit",
                        password_hash=hash_password("AdminAudit2026*"),
                        rol="Administrador",
                        tipo_remuneracion="Fija",
                        salario_diario=0.0,
                        porcentaje_comision=0.0,
                        estado="Activo",
                        requiere_cambio_password=False,
                    )
                    db.add(u)
                    await db.commit()

        asyncio.run(_seed())
        resp = cls.client.post(
            "/auth/login",
            json={"usuario": "admin_audit", "password": "AdminAudit2026*", "terminal_id": 1},
        )
        assert resp.status_code == 200, f"Login falló: {resp.text}"
        cls.token = resp.json()["access_token"]
        cls.headers = {"Authorization": f"Bearer {cls.token}"}
        cls.hoy = datetime.now().strftime("%Y-%m-%d")

        # Abrir sesión de caja con base inicial de $200.000
        r_ap = cls.client.post(
            "/caja/abrir",
            json={"monto_inicial": 200000.0, "terminal_nombre": "CAJA-AUDIT"},
            headers=cls.headers,
        )
        assert r_ap.status_code in (200, 201), f"Abrir caja falló: {r_ap.text}"
        cls.sesion_id = r_ap.json()["sesion"]["id"]

        # Crear trabajador de prueba con remuneración Mixta (verifica fix Mixta también)
        r_emp = cls.client.post(
            "/usuarios",
            json={
                "nombre": "Carlos",
                "apellidos": "Operario",
                "usuario": "carlos_op",
                "password": "CarlosOp2026*",
                "rol": "Operario",
                "tipo_remuneracion": "Mixta",
                "salario_diario": 50000.0,
                "porcentaje_comision": 10.0,
                "estado": "Activo",
            },
            headers=cls.headers,
        )
        assert r_emp.status_code in (200, 201), f"Crear empleado Mixta falló: {r_emp.text}"
        cls.emp_data = r_emp.json()
        cls.emp_id = cls.emp_data["id"]

    def _get_arqueo(self):
        r = self.client.get(f"/caja/sesiones/{self.sesion_id}/arqueo", headers=self.headers)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _get_metricas(self):
        r = self.client.get(
            "/contabilidad/metricas",
            params={"fecha_inicio": self.hoy, "fecha_fin": self.hoy},
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    # ------------------------------------------------------------------
    # PRUEBA 1: Nómina en efectivo ($60.000)
    # ------------------------------------------------------------------
    def test_01_nomina_en_efectivo_60000(self):
        arq_antes = self._get_arqueo()
        ef_antes = float(arq_antes["efectivo_esperado"])

        idem = "TEST-NOM-EF-60000"
        payload = {
            "usuario_id": self.emp_id,
            "usuario_nombre": "Carlos Operario",
            "tipo_operacion": "LIQUIDACION_TOTAL",
            "monto_personalizado": 60000.0,
            "salario_pagado": 60000.0,
            "metodo_pago": "Efectivo",
            "fecha_movimiento": self.hoy,
            "observaciones": "Pago nómina efectivo prueba 1",
            "sesion_caja_id": self.sesion_id,
            "idempotency_key": idem,
        }
        r1 = self.client.post("/nomina/liquidaciones", json=payload, headers=self.headers)
        self.assertEqual(r1.status_code, 200, r1.text)
        liq = r1.json()
        self.assertAlmostEqual(float(liq["total_liquidado"]), 60000.0, places=2)

        # Reintento idempotente: NO debe duplicar salida de caja ni gasto
        r2 = self.client.post("/nomina/liquidaciones", json=payload, headers=self.headers)
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertTrue(r2.json().get("repetido"))

        # 1. Caja disminuyó EXACTAMENTE $60.000 una sola vez
        arq_desp = self._get_arqueo()
        self.assertAlmostEqual(float(arq_desp["efectivo_esperado"]), ef_antes - 60000.0, places=2)

        # 2. Control de Gastos muestra el pago automáticamente
        r_g = self.client.get("/gastos", params={"categoria": "Nomina"}, headers=self.headers)
        self.assertEqual(r_g.status_code, 200)
        g_nom = [g for g in r_g.json() if float(g["valor"]) == 60000.0 and g.get("tipo") == "Liquidacion_Nomina"]
        self.assertEqual(len(g_nom), 1, "Debe existir exactamente 1 registro en Control de Gastos para la nómina")

        # 3. Contabilidad reconoce el gasto de personal (y NO lo duplica en gastos operativos)
        met = self._get_metricas()
        self.assertGreaterEqual(float(met["nomina"]["pagos_nomina_realizados"]), 60000.0)
        self.assertGreaterEqual(float(met["nomina"]["pagos_efectivo"]), 60000.0)
        self.assertGreaterEqual(float(met["comisiones_nomina"]), 60000.0)
        self.assertEqual(float(met["gastos"]["total"]), 0.0, "La nómina NO debe duplicarse dentro de gastos operativos")

    # ------------------------------------------------------------------
    # PRUEBA 2: Nómina por transferencia ($40.000)
    # ------------------------------------------------------------------
    def test_02_nomina_por_transferencia_40000(self):
        # Fondear cuenta bancaria con saldo real disponible antes de pagar por transferencia
        r_fnd = self.client.post(
            "/fondos/aporte-capital",
            json={"codigo_fondo": "BANCO_TRANSFERENCIA", "monto": 200000.0, "motivo": "Saldo inicial bancario prueba 2"},
            headers=self.headers,
        )
        self.assertEqual(r_fnd.status_code, 200, r_fnd.text)
        arq_antes = self._get_arqueo()
        ef_antes = float(arq_antes["efectivo_esperado"])
        bc_antes = float(arq_antes["transferencias_esperadas"])

        payload = {
            "usuario_id": self.emp_id,
            "usuario_nombre": "Carlos Operario",
            "tipo_operacion": "PAGO_PARCIAL",
            "monto_personalizado": 40000.0,
            "metodo_pago": "Transferencia",
            "fecha_movimiento": self.hoy,
            "observaciones": "Pago nómina transferencia prueba 2",
            "sesion_caja_id": self.sesion_id,
            "idempotency_key": "TEST-NOM-TR-40000",
        }
        r = self.client.post("/nomina/liquidaciones", json=payload, headers=self.headers)
        self.assertEqual(r.status_code, 200, r.text)

        arq_desp = self._get_arqueo()
        # Caja física NO cambia
        self.assertAlmostEqual(float(arq_desp["efectivo_esperado"]), ef_antes, places=2)
        # Banco disminuye exactamente $40.000
        self.assertAlmostEqual(float(arq_desp["transferencias_esperadas"]), bc_antes - 40000.0, places=2)

        met = self._get_metricas()
        self.assertAlmostEqual(float(met["nomina"]["pagos_transferencia"]), 40000.0, places=2)
        self.assertAlmostEqual(float(met["nomina"]["pagos_nomina_realizados"]), 100000.0, places=2)

    # ------------------------------------------------------------------
    # PRUEBA 3 y 4: Gasto pendiente ($30.000) y pago posterior desde caja
    # ------------------------------------------------------------------
    def test_03_y_04_gasto_pendiente_y_pago_posterior_30000(self):
        arq_antes = self._get_arqueo()
        ef_antes = float(arq_antes["efectivo_esperado"])
        bc_antes = float(arq_antes["transferencias_esperadas"])

        # PRUEBA 3: Registrar gasto de $30.000 PENDIENTE
        r_g = self.client.post(
            "/gastos",
            json={
                "concepto": "Factura Energía Eléctrica",
                "valor": 30000.0,
                "categoria": "Servicios",
                "clasificacion": "Fijo periódico",
                "metodo_pago": "Efectivo",
                "estado": "Pendiente",
                "fecha": self.hoy,
                "fecha_vencimiento": self.hoy,
                "observaciones": "Pendiente de pago",
                "idempotency_key": "TEST-GASTO-PEND-30000",
            },
            headers=self.headers,
        )
        self.assertEqual(r_g.status_code, 200, r_g.text)
        gasto_id = r_g.json()["id"]
        self.assertEqual(r_g.json()["estado"], "Pendiente")
        self.assertEqual(r_g.json()["observacion"], "Pendiente de pago")

        # Caja y Banco NO cambian al registrar gasto pendiente
        arq_pend = self._get_arqueo()
        self.assertAlmostEqual(float(arq_pend["efectivo_esperado"]), ef_antes, places=2)
        self.assertAlmostEqual(float(arq_pend["transferencias_esperadas"]), bc_antes, places=2)

        # Contabilidad reconoce el gasto (base devengo) y muestra obligación pendiente
        met_pend = self._get_metricas()
        self.assertAlmostEqual(float(met_pend["gastos"]["total"]), 30000.0, places=2)
        self.assertAlmostEqual(float(met_pend["gastos"]["pendientes"]), 30000.0, places=2)
        self.assertGreaterEqual(float(met_pend["dinero_disponible"]["obligaciones_pendientes"]), 30000.0)

        # Verificar que PUT /gastos/{id} NO permite cambiar Pendiente->Pagado saltándose la caja
        r_put_bad = self.client.put(
            f"/gastos/{gasto_id}",
            json={"estado": "Pagado"},
            headers=self.headers,
        )
        self.assertEqual(r_put_bad.status_code, 400)

        # PRUEBA 4: Pagar los $30.000 posteriormente desde Caja
        r_pag = self.client.post(
            f"/gastos/{gasto_id}/pagar",
            json={"metodo_pago": "Efectivo", "comprobante": "REC-ENE-01"},
            headers=self.headers,
        )
        self.assertEqual(r_pag.status_code, 200, r_pag.text)

        # Caja disminuye $30.000
        arq_pag = self._get_arqueo()
        self.assertAlmostEqual(float(arq_pag["efectivo_esperado"]), ef_antes - 30000.0, places=2)

        # Contabilidad mantiene total_gastos en $30.000 (NO se contabiliza dos veces!) y pendientes en $0
        met_pag = self._get_metricas()
        self.assertAlmostEqual(float(met_pag["gastos"]["total"]), 30000.0, places=2)
        self.assertAlmostEqual(float(met_pag["gastos"]["pagados"]), 30000.0, places=2)
        self.assertAlmostEqual(float(met_pag["gastos"]["pendientes"]), 0.0, places=2)

    # ------------------------------------------------------------------
    # PRUEBA 5: Compra de inventario a crédito + Pago a proveedor (cero doble conteo)
    # ------------------------------------------------------------------
    def test_05_compra_inventario_y_pago_proveedor(self):
        # 1. Crear proveedor y producto físico
        r_prov = self.client.post(
            "/proveedores",
            json={"nombre": "Distribuidora Mayorista Audit", "nit": "900888777", "telefono": "3001112222"},
            headers=self.headers,
        )
        self.assertIn(r_prov.status_code, (200, 201), r_prov.text)
        prov_id = r_prov.json()["id"]

        r_prod = self.client.post(
            "/productos",
            json={
                "codigo": "PROD-AUD-01",
                "nombre": "Shampoo Profesional Audit",
                "precio_costo": 10000.0,
                "precio_venta": 25000.0,
                "stock": 0,
                "proveedor_id": prov_id,
                "estado": "Activo",
            },
            headers=self.headers,
        )
        self.assertIn(r_prod.status_code, (200, 201), r_prod.text)
        prod_id = r_prod.json()["id"]

        arq_antes = self._get_arqueo()
        met_antes = self._get_metricas()
        gastos_op_antes = float(met_antes["gastos"]["total"])

        # 2. Registrar compra de 5 unidades x $10.000 = $50.000 a CRÉDITO
        r_cmp = self.client.post(
            "/inventario/compras",
            json={
                "proveedor_id": prov_id,
                "proveedor_nombre": "Distribuidora Mayorista Audit",
                "doc_referencia": "FAC-PROV-500",
                "ubicacion_destino": "VITRINA",
                "tipo_pago": "Credito",
                "generar_cuenta_por_pagar": True,
                "items": [
                    {
                        "producto_id": prod_id,
                        "codigo": "PROD-AUD-01",
                        "nombre": "Shampoo Profesional Audit",
                        "cantidad_comprada": 5,
                        "factor_conversion": 1,
                        "costo_unidad_compra": 10000.0,
                    }
                ],
                "idempotency_key": "TEST-CMP-CRED-50000",
            },
            headers=self.headers,
        )
        self.assertEqual(r_cmp.status_code, 200, r_cmp.text)
        self.assertIsNotNone(r_cmp.json().get("cxp_id"))

        # Caja y Banco NO cambian al comprar a crédito, y gastos operativos NO aumentan
        arq_post_cmp = self._get_arqueo()
        self.assertAlmostEqual(float(arq_post_cmp["efectivo_esperado"]), float(arq_antes["efectivo_esperado"]), places=2)
        met_post_cmp = self._get_metricas()
        self.assertAlmostEqual(float(met_post_cmp["gastos"]["total"]), gastos_op_antes, places=2)

        # 3. Pagar la obligación de $50.000 al proveedor desde Caja (Efectivo)
        r_liq = self.client.post(
            f"/proveedores/{prov_id}/liquidar",
            json={
                "monto": 50000.0,
                "metodo_pago": "Efectivo",
                "referencia": "EGR-PROV-500",
                "observaciones": "Pago factura compra mercancía",
                "idempotency_key": "TEST-LIQ-PROV-50000",
            },
            headers=self.headers,
        )
        self.assertEqual(r_liq.status_code, 200, r_liq.text)
        self.assertAlmostEqual(float(r_liq.json()["saldo_restante"]), 0.0, places=2)

        # Caja disminuyó $50.000
        arq_post_liq = self._get_arqueo()
        self.assertAlmostEqual(
            float(arq_post_liq["efectivo_esperado"]),
            float(arq_antes["efectivo_esperado"]) - 50000.0,
            places=2,
        )

        # P&G gastos operativos SIGUE igual (NO se duplica costo de mercancía como gasto operativo!)
        met_post_liq = self._get_metricas()
        self.assertAlmostEqual(float(met_post_liq["gastos"]["total"]), gastos_op_antes, places=2)
        self.assertAlmostEqual(float(met_post_liq["proveedores"]["pagos_realizados"]), 50000.0, places=2)
        self.assertAlmostEqual(float(met_post_liq["proveedores"]["obligaciones_pendientes"]), 0.0, places=2)

    # ------------------------------------------------------------------
    # PRUEBA 6: Venta a crédito ($50.000) y Abono posterior ($20.000)
    # ------------------------------------------------------------------
    def test_06_fiado_50000_y_abono_20000(self):
        # Crear cliente y producto propio para vender fiado
        r_cli = self.client.post(
            "/clientes",
            json={"nombre": "Laura", "apellidos": "Fiado", "cedula": "1099887766", "telefono": "3005554444"},
            headers=self.headers,
        )
        self.assertIn(r_cli.status_code, (200, 201), r_cli.text)
        cli_id = r_cli.json()["id"]

        r_prod = self.client.post(
            "/productos",
            json={
                "codigo": "PROD-FIA-01",
                "nombre": "Kit Belleza Audit",
                "precio_costo": 20000.0,
                "precio_venta": 50000.0,
                "stock": 10,
                "stock_vitrina": 10,
                "estado": "Activo",
            },
            headers=self.headers,
        )
        self.assertIn(r_prod.status_code, (200, 201), r_prod.text)
        prod_id = r_prod.json()["id"]

        arq_antes = self._get_arqueo()
        met_antes = self._get_metricas()
        ventas_antes = float(met_antes["resumen_ventas"]["ventas_netas"])

        # 1. Venta a crédito por $50.000
        r_v = self.client.post(
            "/ventas",
            json={
                "cliente_id": cli_id,
                "sesion_caja_id": self.sesion_id,
                "subtotal": 50000.0,
                "total": 50000.0,
                "metodo_pago_principal": "Fiado",
                "detalles": [
                    {
                        "tipo_item": "Producto",
                        "item_id": prod_id,
                        "item_codigo": "PROD-FIA-01",
                        "item_nombre": "Kit Belleza Audit",
                        "cantidad": 1,
                        "precio_unitario": 50000.0,
                        "precio_vendido": 50000.0,
                        "costo_unitario": 20000.0,
                    }
                ],
                "pagos": [{"metodo": "Fiado", "monto": 50000.0}],
                "idempotency_key": "TEST-VTA-FIA-50000",
            },
            headers=self.headers,
        )
        self.assertIn(r_v.status_code, (200, 201), r_v.text)

        # Fiado NO entra a caja física todavía
        arq_f = self._get_arqueo()
        self.assertAlmostEqual(float(arq_f["efectivo_esperado"]), float(arq_antes["efectivo_esperado"]), places=2)

        # 2. Abono de $20.000 en efectivo
        r_ab = self.client.post(
            f"/clientes/{cli_id}/abonos",
            json={
                "monto": 20000.0,
                "metodo": "Efectivo",
                "observacion": "Abono parcial cartera",
                "idempotency_key": "TEST-ABO-EF-20000",
            },
            headers=self.headers,
        )
        self.assertEqual(r_ab.status_code, 200, r_ab.text)

        # Caja aumentó exactamente $20.000
        arq_ab = self._get_arqueo()
        self.assertAlmostEqual(float(arq_ab["efectivo_esperado"]), float(arq_antes["efectivo_esperado"]) + 20000.0, places=2)

        # Ventas netas aumentó SOLO $50.000 (el abono NO se suma como venta nueva!), cartera queda en $30.000
        met_ab = self._get_metricas()
        self.assertAlmostEqual(float(met_ab["resumen_ventas"]["ventas_netas"]), ventas_antes + 50000.0, places=2)
        self.assertAlmostEqual(float(met_ab["kpis"]["H_cuentas_por_cobrar"]), 30000.0, places=2)
        self.assertAlmostEqual(float(met_ab["caja_fisica"]["abonos_cartera"]), 20000.0, places=2)

    # ------------------------------------------------------------------
    # PRUEBA 7: Retiro de caja ($25.000) + Transferencia Interna Caja -> Banco
    # ------------------------------------------------------------------
    def test_07_retiro_caja_25000_y_transferencia_interna(self):
        arq_antes = self._get_arqueo()
        met_antes = self._get_metricas()
        gastos_antes = float(met_antes["gastos"]["total"])

        # Retiro de $25.000
        r_ret = self.client.post(
            "/caja/movimientos-financieros",
            json={
                "tipo": "RETIRO_CAJA",
                "concepto": "Retiro socio a caja fuerte",
                "monto": 25000.0,
                "metodo_pago": "Efectivo",
                "cuenta_afectada": "CAJA_FISICA",
                "usuario": "Admin Auditoria",
                "referencia_origen": "RET-001",
                "sesion_id": self.sesion_id,
                "observaciones": "Destino: Caja fuerte oficina",
                "sincronizar_caja": True,
                "idempotency_key": "TEST-RET-25000",
            },
            headers=self.headers,
        )
        self.assertEqual(r_ret.status_code, 200, r_ret.text)

        arq_ret = self._get_arqueo()
        self.assertAlmostEqual(float(arq_ret["efectivo_esperado"]), float(arq_antes["efectivo_esperado"]) - 25000.0, places=2)
        self.assertAlmostEqual(float(arq_ret["retiros"]), float(arq_antes["retiros"]) + 25000.0, places=2)

        # Retiro NO se registra como gasto operativo
        met_ret = self._get_metricas()
        self.assertAlmostEqual(float(met_ret["gastos"]["total"]), gastos_antes, places=2)

        # Transferencia interna Caja -> Banco ($10.000): resta caja, suma banco, CERO impacto en P&G
        r_tr = self.client.post(
            "/caja/transferencia-interna",
            json={
                "monto": 10000.0,
                "cuenta_origen": "CAJA_FISICA",
                "cuenta_destino": "BANCO_TRANSFERENCIA",
                "concepto": "Consignación bancaria diaria",
                "sesion_id": self.sesion_id,
                "idempotency_key": "TEST-TR-INT-10000",
            },
            headers=self.headers,
        )
        self.assertEqual(r_tr.status_code, 200, r_tr.text)

        arq_tr = self._get_arqueo()
        self.assertAlmostEqual(float(arq_tr["efectivo_esperado"]), float(arq_ret["efectivo_esperado"]) - 10000.0, places=2)
        self.assertAlmostEqual(float(arq_tr["transferencias_esperadas"]), float(arq_ret["transferencias_esperadas"]) + 10000.0, places=2)
        met_tr = self._get_metricas()
        self.assertAlmostEqual(float(met_tr["gastos"]["total"]), gastos_antes, places=2)

    # ------------------------------------------------------------------
    # PRUEBA 8: Cierre de período / ecuación fundamental de tesorería y arqueo
    # ------------------------------------------------------------------
    def test_08_cierre_y_ecuacion_tesoreria(self):
        arq = self._get_arqueo()
        base = float(arq["monto_inicial"])
        entradas = float(arq["entradas_efectivo"])
        salidas = float(arq["salidas_efectivo"])
        esperado = float(arq["efectivo_esperado"])

        # Ecuación fundamental: Saldo inicial + entradas - salidas = saldo final esperado
        self.assertAlmostEqual(base + entradas - salidas, esperado, places=2)

        # Verificar consistencia con resumen_19_indicadores de Contabilidad
        met = self._get_metricas()
        r19 = met["resumen_19_indicadores"]
        self.assertAlmostEqual(float(r19["1_saldo_inicial"]), base, places=2)
        self.assertAlmostEqual(float(r19["16_efectivo_final_esperado"]), esperado, places=2)

        # Cierre con diferencia de arqueo de -$5.000 (faltante) -> NO debe modificar el saldo esperado
        contado_real = esperado - 5000.0
        r_c = self.client.post(
            f"/caja/sesiones/{self.sesion_id}/cerrar",
            json={
                "monto_real_contado": contado_real,
                "monto_transferencias_verificado": float(arq["transferencias_esperadas"]),
                "observaciones": "Arqueo prueba 8 con faltante controlado",
            },
            headers=self.headers,
        )
        self.assertEqual(r_c.status_code, 200, r_c.text)
        cierre = r_c.json()
        self.assertAlmostEqual(float(cierre["efectivo_esperado"]), esperado, places=2)
        self.assertAlmostEqual(float(cierre["monto_real_contado"]), contado_real, places=2)
        self.assertAlmostEqual(float(cierre["diferencia"]), -5000.0, places=2)
        self.assertEqual(cierre["tipo_diferencia"], "Faltante")

    # ------------------------------------------------------------------
    # PRUEBA 9: Sincronización offline/reconexión + Reconciliación Segura
    # ------------------------------------------------------------------
    def test_09_sincronizacion_offline_y_reconciliacion_segura(self):
        from interface.database_manager import inicializar_base_datos, conectar_db
        from interface.usuarios_db import conectar_usuarios_db, crear_tablas_iniciales
        from interface.nomina_manager import inicializar_tablas_nomina, registrar_pago_nomina
        from interface.reconciliacion_financiera import (
            analizar_inconsistencias_financieras,
            ejecutar_reconciliacion_segura,
        )
        from interface.sync_manager import sync_mgr

        inicializar_base_datos()
        crear_tablas_iniciales()
        inicializar_tablas_nomina()

        # Sembrar admin y empleado en usuarios.db local
        conn_u = conectar_usuarios_db()
        cur_u = conn_u.cursor()
        adm_hash = hashlib.sha256("ReconPass2026*".encode("utf-8")).hexdigest()
        cur_u.execute("DELETE FROM usuarios WHERE usuario IN ('admin_recon', 'trabajador_local')")
        cur_u.execute(
            "INSERT INTO usuarios (usuario, nombre, apellidos, password, rol, estado) VALUES ('admin_recon', 'Admin', 'Local', ?, 'Administrador', 'Activo')",
            (adm_hash,),
        )
        cur_u.execute(
            "INSERT INTO usuarios (usuario, nombre, apellidos, password, rol, estado, tipo_nomina, salario_diario) VALUES ('trabajador_local', 'Pedro', 'Local', ?, 'Operario', 'Activo', 'Fija', 60000.0)",
            (adm_hash,),
        )
        emp_loc_id = cur_u.lastrowid
        conn_u.commit()
        conn_u.close()

        # Simular pago de nómina offline (sin servidor): debe quedar en nomina_pagos, gastos, movimientos_financieros y cola_sincronizacion
        sync_mgr._pausar_auto_disparo = True
        res_p = registrar_pago_nomina(
            usuario_id=emp_loc_id,
            monto_pagado=60000.0,
            metodo_pago="Efectivo",
            tipo_operacion="LIQUIDACION_TOTAL",
            responsable="Admin Local",
            observaciones="Pago offline prueba 9",
            idempotency_key="TEST-OFFLINE-NOM-60000",
            sincronizar_servidor=True,
        )
        self.assertTrue(res_p.get("ok"), res_p)
        self.assertEqual(res_p.get("sync_estado"), "PENDIENTE")
        self.assertIsNotNone(res_p.get("gasto_id"))
        self.assertIsNotNone(res_p.get("movimiento_financiero_id"))

        # Verificar que quedó en cola_sincronizacion con estado PENDIENTE
        pend_cola = sync_mgr.obtener_items_pendientes()
        self.assertTrue(any(p["id"] == "TEST-OFFLINE-NOM-60000" for p in pend_cola), "Debe estar encolado como PENDIENTE en cola_sincronizacion")

        # Verificar que el reintento con la misma idempotency_key NO duplica el pago
        res_p2 = registrar_pago_nomina(
            usuario_id=emp_loc_id,
            monto_pagado=60000.0,
            metodo_pago="Efectivo",
            idempotency_key="TEST-OFFLINE-NOM-60000",
            sincronizar_servidor=False,
        )
        self.assertTrue(res_p2.get("repetido"))

        # Simular pago histórico huérfano en nomina_pagos (sin gasto ni MF) para probar Reconciliación Segura
        conn_u2 = conectar_usuarios_db()
        conn_u2.execute("""
            INSERT INTO nomina_pagos (
                codigo_pago, usuario_id, usuario_nombre, rol, fecha_pago, hora_pago, periodo,
                tipo_operacion, monto_pagado, metodo_pago, cuenta_afectada, responsable, estado
            ) VALUES ('HIST-NOM-78000', ?, 'Pedro Local', 'Operario', ?, '10:00:00', ?, 'LIQUIDACION_TOTAL', 78000.0, 'Efectivo', 'CAJA_FISICA', 'Admin Local', 'Completado')
        """, (emp_loc_id, self.hoy, self.hoy[:7]))
        conn_u2.commit()
        conn_u2.close()

        # 1. Análisis solo lectura debe detectar NOMINA_SIN_GASTO y NOMINA_SIN_MF
        diag = analizar_inconsistencias_financieras()
        tipos_det = {h["tipo"] for h in diag["hallazgos"] if h["referencia"] == "HIST-NOM-78000"}
        self.assertIn("NOMINA_SIN_GASTO", tipos_det)
        self.assertIn("NOMINA_SIN_MF", tipos_det)

        # 2. Reparación con contraseña incorrecta debe ser rechazada
        r_bad = ejecutar_reconciliacion_segura("Admin", "Reconciliacion prueba", password_admin="MalaClave", verificar_admin=True, crear_respaldo=False)
        self.assertFalse(r_bad["ok"])

        # 3. Reparación autorizada con respaldo automático
        r_ok = ejecutar_reconciliacion_segura("Admin", "Reconciliacion pagos historicos 78000", password_admin="ReconPass2026*", verificar_admin=True, crear_respaldo=True)
        self.assertTrue(r_ok["ok"], r_ok)
        self.assertGreaterEqual(r_ok["reparados"], 2)
        self.assertTrue(os.path.isdir(r_ok["backup_path"]))

        # 4. Segunda ejecución es 100% idempotente (0 reparaciones adicionales, cero duplicados)
        r_ok2 = ejecutar_reconciliacion_segura("Admin", "Verificacion idempotencia", password_admin="ReconPass2026*", verificar_admin=True, crear_respaldo=False)
        self.assertTrue(r_ok2["ok"])
        self.assertEqual(r_ok2["reparados"], 0)

        # Limpiar respaldo temporal creado en el directorio del proyecto durante la prueba
        if r_ok.get("backup_path") and os.path.isdir(r_ok["backup_path"]):
            shutil.rmtree(r_ok["backup_path"], ignore_errors=True)

    # ------------------------------------------------------------------
    # PRUEBA 10: Compatibilidad, Mixta, Asistencia Vendedor (sin 403) y Migraciones
    # ------------------------------------------------------------------
    def test_10_compatibilidad_mixta_y_asistencia_vendedor(self):
        # Verificar que el empleado Mixta conservó salario_diario y porcentaje_comision (bug previo wiped to 0)
        self.assertAlmostEqual(float(self.emp_data["salario_diario"]), 50000.0, places=2)
        self.assertAlmostEqual(float(self.emp_data["porcentaje_comision"]), 10.0, places=2)

        # Verificar que un empleado no-admin puede registrar su propia asistencia sin 403 Forbidden
        r_login_op = self.client.post(
            "/auth/login",
            json={"usuario": "carlos_op", "password": "CarlosOp2026*", "terminal_id": 1},
        )
        self.assertEqual(r_login_op.status_code, 200, r_login_op.text)
        op_headers = {"Authorization": f"Bearer {r_login_op.json()['access_token']}"}
        r_asist = self.client.post(
            "/nomina/asistencia",
            json={"usuario_id": self.emp_id, "fecha": self.hoy, "estado": "Presente"},
            headers=op_headers,
        )
        self.assertEqual(r_asist.status_code, 200, r_asist.text)

        # Verificar que la tabla auditoria_reconciliacion_financiera y columnas unificadas existen en SQLite
        conn_s = sqlite3.connect(self.srv_db_path)
        cur_s = conn_s.cursor()
        cur_s.execute("PRAGMA table_info(movimientos_financieros)")
        cols_mf = {c[1] for c in cur_s.fetchall()}
        for req_col in ("fecha_registro", "categoria", "naturaleza", "origen_modulo", "entidad_origen_id", "tercero_nombre", "idempotency_key"):
            self.assertIn(req_col, cols_mf, f"Falta columna {req_col} en movimientos_financieros")
        conn_s.close()


if __name__ == "__main__":
    unittest.main()
