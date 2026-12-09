"""
Suite de Pruebas Obligatorias — Control de Fondos y Origen del Dinero (VmPOS v4.1.7)

Cubre los 10 casos obligatorios definidos en la especificación:
  Caso 1: Pago desde fondo operativo (Caja $17k, Fondo Op. $200k, Banco $100k -> pagar $30k -> Fondo $170k)
  Caso 2: Pago desde caja física (Caja $50k -> gasto $20k -> Caja $30k, otros sin cambios)
  Caso 3: Pago desde banco (Banco $300k -> proveedor $80k -> Banco $220k, otros sin cambios + multibanco)
  Caso 4: Saldo insuficiente (Fondo $10k -> intentar pagar $15k -> rechazado + excepción admin auditada)
  Caso 5: Traslado de caja al fondo operativo (Caja $100k, Fondo $50k -> trasladar $40k -> $60k / $90k, neutro P&G)
  Caso 6: Obligación pendiente de nómina (no descuenta ningún fondo + pago posterior desde fondo)
  Caso 7: Doble confirmación (idempotencia estricta, 1 solo pago y 1 solo descuento)
  Caso 8: Cierre de caja ($250k contado: $20k cambio sig. turno + $180k fondo op. + $50k retiro)
  Caso 9: Reverso de pago autorizado (contra-asiento inmutable, restituye fondo exacto, trazabilidad)
  Caso 10: Compatibilidad, sincronización offline, filtros de historial y paridad SQLite/PostgreSQL
"""
import os
import sys
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


class TestControlFondosOrigenDinero(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="vmpos_fondos_test_")
        self.db_path = os.path.join(self.tmpdir, "vmpos_fondos.db")
        self.hoy = datetime.now().strftime("%Y-%m-%d")

        os.environ["VMPOS_DATABASE_URL"] = f"sqlite+aiosqlite:///{self.db_path}"
        os.environ["VMPOS_ADMIN_USER"] = "admin_fnd"
        os.environ["VMPOS_ADMIN_PASSWORD"] = "AdminFnd2026!#"

        from server import database as db_mod
        from server.config import settings
        settings.DATABASE_URL = f"sqlite+aiosqlite:///{self.db_path}"
        db_mod.engine = db_mod._crear_engine(settings.DATABASE_URL)
        db_mod.SessionLocal.configure(bind=db_mod.engine)

        from fastapi.testclient import TestClient
        from server.main import app

        self.client = TestClient(app)
        self.client.__enter__()

        # Sembrar admin aislado en la BD temporal
        import asyncio
        from server.models.usuario import Usuario
        from server.middleware.auth import hash_password
        from sqlalchemy.future import select

        async def _seed_admin():
            async with db_mod.SessionLocal() as db:
                res = await db.execute(select(Usuario).where(Usuario.usuario == "admin_fnd"))
                if not res.scalars().first():
                    db.add(
                        Usuario(
                            nombre="Admin",
                            apellidos="Fondos",
                            usuario="admin_fnd",
                            password_hash=hash_password("AdminFnd2026!#"),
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

        # Login admin
        r_log = self.client.post(
            "/auth/login",
            json={"usuario": "admin_fnd", "password": "AdminFnd2026!#", "terminal_id": 1},
        )
        self.assertEqual(r_log.status_code, 200, r_log.text)
        self.headers = {"Authorization": f"Bearer {r_log.json()['access_token']}"}

        # Crear empleado de prueba
        r_emp = self.client.post(
            "/usuarios",
            json={
                "nombre": "Laura",
                "apellidos": "Estilista",
                "usuario": "laura_fnd",
                "password": "UserFnd2026!#",
                "rol": "Operario",
                "tipo_remuneracion": "Fija",
                "salario_diario": 50000.0,
                "porcentaje_comision": 0.0,
            },
            headers=self.headers,
        )
        self.assertIn(r_emp.status_code, (200, 201), r_emp.text)
        self.emp_id = r_emp.json()["id"]

        # Crear proveedor y una cuenta por pagar de $120.000 vía compra a crédito
        r_prov = self.client.post(
            "/proveedores",
            json={"nombre": "Distribuidora Belleza SA", "documento_nit": "900888777", "telefono": "3001112233"},
            headers=self.headers,
        )
        self.assertIn(r_prov.status_code, (200, 201), r_prov.text)
        self.prov_id = r_prov.json()["id"]

        r_prod = self.client.post(
            "/productos",
            json={
                "codigo": "SHAMP-01",
                "nombre": "Shampoo Profesional",
                "precio_venta": 30000.0,
                "precio_costo": 15000.0,
                "proveedor_id": self.prov_id,
                "stock": 10.0,
                "stock_bodega": 0.0,
                "stock_vitrina": 10.0,
            },
            headers=self.headers,
        )
        self.assertIn(r_prod.status_code, (200, 201), r_prod.text)

        r_cmp = self.client.post(
            "/inventario/compras",
            json={
                "proveedor_id": self.prov_id,
                "proveedor_nombre": "Distribuidora Belleza SA",
                "doc_referencia": "FAC-PROV-001",
                "tipo_pago": "Credito",
                "generar_cuenta_por_pagar": True,
                "items": [
                    {
                        "codigo": "SHAMP-01",
                        "unidad_compra": "Unidad",
                        "factor_conversion": 1.0,
                        "cantidad_comprada": 8.0,
                        "costo_unidad_compra": 15000.0,
                    }
                ],
            },
            headers=self.headers,
        )
        self.assertIn(r_cmp.status_code, (200, 201), r_cmp.text)

    def tearDown(self):
        try:
            self.client.__exit__(None, None, None)
        except Exception:
            pass
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _saldos(self):
        r = self.client.get("/fondos/saldos", headers=self.headers)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _abrir_caja(self, monto_inicial: float) -> int:
        r = self.client.post(
            "/caja/abrir",
            json={"monto_inicial": monto_inicial, "terminal_id": 1},
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["sesion_id"]

    def _asignar(self, codigo_fondo: str, monto: float, motivo: str = "Saldo inicial prueba"):
        r = self.client.post(
            "/fondos/aporte-capital",
            json={"codigo_fondo": codigo_fondo, "monto": monto, "motivo": motivo},
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    # ------------------------------------------------------------------
    # CASO 1: Pago desde fondo operativo
    # ------------------------------------------------------------------
    def test_caso_01_pago_desde_fondo_operativo(self):
        self._abrir_caja(17000.0)
        self._asignar("FONDO_GANANCIAS", 200000.0, "Reserva inicial ganancias operativas")
        self._asignar("BANCO_TRANSFERENCIA", 100000.0, "Saldo inicial cuenta bancaria")

        s0 = self._saldos()
        self.assertAlmostEqual(s0["caja_fisica"], 17000.0, places=2)
        self.assertAlmostEqual(s0["fondo_ganancias_operativas"], 200000.0, places=2)
        self.assertAlmostEqual(s0["banco_disponible"], 100000.0, places=2)

        # Pagar trabajador $30.000 desde FONDO_GANANCIAS
        r = self.client.post(
            "/nomina/liquidaciones",
            json={
                "usuario_id": self.emp_id,
                "usuario_nombre": "Laura Estilista",
                "tipo_operacion": "PAGO_PARCIAL",
                "monto_personalizado": 30000.0,
                "origen_fondo": "FONDO_GANANCIAS",
                "fecha_movimiento": self.hoy,
                "observaciones": "Pago desde fondo operativo",
                "idempotency_key": "CASO1-NOM-30K",
            },
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["origen_fondo"], "FONDO_GANANCIAS")

        s1 = self._saldos()
        self.assertAlmostEqual(s1["caja_fisica"], 17000.0, places=2)
        self.assertAlmostEqual(s1["fondo_ganancias_operativas"], 170000.0, places=2)
        self.assertAlmostEqual(s1["banco_disponible"], 100000.0, places=2)

        # Confirmar que una venta en efectivo NO incrementa automáticamente FONDO_GANANCIAS
        r_v = self.client.post(
            "/ventas",
            json={
                "items": [{"codigo": "SHAMP-01", "nombre": "Shampoo Profesional", "tipo": "Producto", "cantidad": 1, "precio_unitario": 30000.0}],
                "pagos": [{"metodo": "Efectivo", "monto": 30000.0}],
                "subtotal": 30000.0,
                "total": 30000.0,
                "terminal_id": 1,
                "idempotency_key": "CASO1-VENTA-30K",
            },
            headers=self.headers,
        )
        self.assertIn(r_v.status_code, (200, 201), r_v.text)
        s2 = self._saldos()
        self.assertAlmostEqual(s2["caja_fisica"], 47000.0, places=2)
        self.assertAlmostEqual(s2["fondo_ganancias_operativas"], 170000.0, places=2)  # JAMÁS crece por ventas

    # ------------------------------------------------------------------
    # CASO 2: Pago desde caja física
    # ------------------------------------------------------------------
    def test_caso_02_pago_desde_caja_fisica(self):
        self._abrir_caja(50000.0)
        self._asignar("FONDO_GANANCIAS", 80000.0, "Reserva fondo op")
        self._asignar("BANCO_TRANSFERENCIA", 120000.0, "Saldo banco")

        r = self.client.post(
            "/gastos",
            json={
                "concepto": "Compra implementos aseo",
                "categoria": "Operativo diario",
                "valor": 20000.0,
                "estado": "Pagado",
                "origen_fondo": "CAJA_FISICA",
                "metodo_pago": "Efectivo",
                "idempotency_key": "CASO2-GASTO-20K",
            },
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)

        s = self._saldos()
        self.assertAlmostEqual(s["caja_fisica"], 30000.0, places=2)
        self.assertAlmostEqual(s["fondo_ganancias_operativas"], 80000.0, places=2)
        self.assertAlmostEqual(s["banco_disponible"], 120000.0, places=2)

    # ------------------------------------------------------------------
    # CASO 3: Pago desde banco (y soporte multibanco)
    # ------------------------------------------------------------------
    def test_caso_03_pago_desde_banco(self):
        self._abrir_caja(25000.0)
        self._asignar("FONDO_GANANCIAS", 60000.0, "Reserva fondo")
        self._asignar("BANCO_TRANSFERENCIA", 300000.0, "Saldo bancario")

        r = self.client.post(
            f"/proveedores/{self.prov_id}/liquidar",
            json={
                "monto": 80000.0,
                "origen_fondo": "BANCO_TRANSFERENCIA",
                "metodo_pago": "Transferencia",
                "referencia": "TRF-88001",
                "observaciones": "Abono proveedor desde banco",
                "idempotency_key": "CASO3-PROV-80K",
            },
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)

        s = self._saldos()
        self.assertAlmostEqual(s["banco_disponible"], 220000.0, places=2)
        self.assertAlmostEqual(s["caja_fisica"], 25000.0, places=2)
        self.assertAlmostEqual(s["fondo_ganancias_operativas"], 60000.0, places=2)

        # Verificar cuenta bancaria adicional independiente (Sección 2C)
        r_cta = self.client.post(
            "/fondos/cuentas-bancarias",
            json={"nombre": "Nequi Negocio", "entidad_bancaria": "Nequi", "numero_cuenta": "3001234567", "saldo_inicial": 50000.0},
            headers=self.headers,
        )
        self.assertEqual(r_cta.status_code, 200, r_cta.text)
        cod_nequi = r_cta.json()["codigo"]
        r_g = self.client.post(
            "/gastos",
            json={"concepto": "Domicilio Nequi", "categoria": "Transporte", "valor": 10000.0, "estado": "Pagado", "origen_fondo": cod_nequi},
            headers=self.headers,
        )
        self.assertEqual(r_g.status_code, 200, r_g.text)
        s_multi = self._saldos()
        self.assertAlmostEqual(s_multi["banco_principal"], 220000.0, places=2)
        self.assertAlmostEqual(s_multi["banco_disponible"], 260000.0, places=2)  # 220k + 40k Nequi

    # ------------------------------------------------------------------
    # CASO 4: Saldo insuficiente (rechazo estricto + excepción admin auditada)
    # ------------------------------------------------------------------
    def test_caso_04_saldo_insuficiente(self):
        self._abrir_caja(5000.0)
        self._asignar("FONDO_GANANCIAS", 10000.0, "Saldo pequeño fondo op")

        r = self.client.post(
            "/gastos",
            json={
                "concepto": "Gasto mayor al saldo",
                "categoria": "Operativo diario",
                "valor": 15000.0,
                "estado": "Pagado",
                "origen_fondo": "FONDO_GANANCIAS",
                "idempotency_key": "CASO4-RECHAZO",
            },
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 400, r.text)
        det = r.json()["detail"]
        self.assertIn("Saldo insuficiente", det)
        self.assertIn("10,000", det)
        self.assertIn("15,000", det)

        # Ningún saldo cambió
        s = self._saldos()
        self.assertAlmostEqual(s["fondo_ganancias_operativas"], 10000.0, places=2)
        self.assertAlmostEqual(s["caja_fisica"], 5000.0, places=2)

        # Excepción administrativa sin motivo suficiente -> rechazada
        r_bad_exc = self.client.post(
            "/gastos",
            json={
                "concepto": "Emergencia sin motivo",
                "categoria": "Extraordinario",
                "valor": 15000.0,
                "estado": "Pagado",
                "origen_fondo": "FONDO_GANANCIAS",
                "excepcion_saldo_negativo": True,
                "motivo_excepcion": "no",
            },
            headers=self.headers,
        )
        self.assertEqual(r_bad_exc.status_code, 400, r_bad_exc.text)

        # Excepción administrativa autorizada con motivo detallado -> permitida y auditada
        r_ok_exc = self.client.post(
            "/gastos",
            json={
                "concepto": "Emergencia eléctrica autorizada",
                "categoria": "Extraordinario",
                "valor": 15000.0,
                "estado": "Pagado",
                "origen_fondo": "FONDO_GANANCIAS",
                "excepcion_saldo_negativo": True,
                "motivo_excepcion": "Autorizado por gerencia para reparación eléctrica urgente",
            },
            headers=self.headers,
        )
        self.assertEqual(r_ok_exc.status_code, 200, r_ok_exc.text)
        self.assertAlmostEqual(self._saldos()["fondo_ganancias_operativas"], -5000.0, places=2)

    # ------------------------------------------------------------------
    # CASO 5: Traslado de caja al fondo operativo (neutro en P&G)
    # ------------------------------------------------------------------
    def test_caso_05_traslado_caja_a_fondo_operativo(self):
        self._abrir_caja(100000.0)
        self._asignar("FONDO_GANANCIAS", 50000.0, "Base inicial fondo op")

        met_antes = self.client.get("/contabilidad/metricas", headers=self.headers).json()
        ut_antes = float(met_antes["kpis"]["E_utilidad_operacional_neta"])
        ing_antes = float(met_antes["kpis"]["A_ventas_netas"])
        gas_antes = float(met_antes["kpis"]["D_gastos_operativos"])

        r = self.client.post(
            "/fondos/trasladar",
            json={
                "fondo_origen": "CAJA_FISICA",
                "fondo_destino": "FONDO_GANANCIAS",
                "monto": 40000.0,
                "concepto": "Separación de efectivo hacia fondo operativo",
                "motivo": "Reserva para pago de nómina semanal",
                "idempotency_key": "CASO5-TR-40K",
            },
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)

        s = self._saldos()
        self.assertAlmostEqual(s["caja_fisica"], 60000.0, places=2)
        self.assertAlmostEqual(s["fondo_ganancias_operativas"], 90000.0, places=2)

        # Verificar neutralidad contable en P&G (NI ingreso NI gasto)
        met_desp = self.client.get("/contabilidad/metricas", headers=self.headers).json()
        self.assertAlmostEqual(float(met_desp["kpis"]["E_utilidad_operacional_neta"]), ut_antes, places=2)
        self.assertAlmostEqual(float(met_desp["kpis"]["A_ventas_netas"]), ing_antes, places=2)
        self.assertAlmostEqual(float(met_desp["kpis"]["D_gastos_operativos"]), gas_antes, places=2)

        # Traslado que genere saldo negativo -> estrictamente rechazado
        r_neg = self.client.post(
            "/fondos/trasladar",
            json={"fondo_origen": "CAJA_FISICA", "fondo_destino": "BANCO_TRANSFERENCIA", "monto": 99999.0, "motivo": "Exceso"},
            headers=self.headers,
        )
        self.assertEqual(r_neg.status_code, 400, r_neg.text)

    # ------------------------------------------------------------------
    # CASO 6: Obligación pendiente de nómina (no descuenta ningún fondo)
    # ------------------------------------------------------------------
    def test_caso_06_obligacion_pendiente_nomina(self):
        self._abrir_caja(40000.0)
        self._asignar("FONDO_GANANCIAS", 100000.0, "Fondo op")
        self._asignar("BANCO_TRANSFERENCIA", 80000.0, "Banco")

        movs_antes = self.client.get("/fondos/movimientos", headers=self.headers).json()

        r = self.client.post(
            "/nomina/liquidaciones",
            json={
                "usuario_id": self.emp_id,
                "usuario_nombre": "Laura Estilista",
                "tipo_operacion": "LIQUIDACION_TOTAL",
                "monto_personalizado": 45000.0,
                "estado_pago": "Pendiente",
                "fecha_movimiento": self.hoy,
                "observaciones": "Liquidación pendiente de pago",
                "idempotency_key": "CASO6-NOM-PEND",
            },
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        liq_id = r.json()["id"]
        self.assertEqual(r.json()["estado"], "Pendiente")

        # Ningún fondo se modificó ni hubo salida de dinero
        s = self._saldos()
        self.assertAlmostEqual(s["caja_fisica"], 40000.0, places=2)
        self.assertAlmostEqual(s["fondo_ganancias_operativas"], 100000.0, places=2)
        self.assertAlmostEqual(s["banco_disponible"], 80000.0, places=2)
        movs_desp = self.client.get("/fondos/movimientos", headers=self.headers).json()
        self.assertEqual(len(movs_desp), len(movs_antes))

        # Al pagarla posteriormente desde FONDO_GANANCIAS, descuenta 1 sola vez de FONDO_GANANCIAS
        r_pag = self.client.post(
            f"/nomina/liquidaciones/{liq_id}/pagar",
            json={"origen_fondo": "FONDO_GANANCIAS"},
            headers=self.headers,
        )
        self.assertEqual(r_pag.status_code, 200, r_pag.text)
        s2 = self._saldos()
        self.assertAlmostEqual(s2["caja_fisica"], 40000.0, places=2)
        self.assertAlmostEqual(s2["fondo_ganancias_operativas"], 55000.0, places=2)
        self.assertAlmostEqual(s2["banco_disponible"], 80000.0, places=2)

    # ------------------------------------------------------------------
    # CASO 7: Doble confirmación (idempotencia estricta)
    # ------------------------------------------------------------------
    def test_caso_07_doble_confirmacion_idempotente(self):
        self._asignar("FONDO_GANANCIAS", 100000.0, "Reserva para prueba idempotencia")

        payload = {
            "usuario_id": self.emp_id,
            "usuario_nombre": "Laura Estilista",
            "tipo_operacion": "PAGO_PARCIAL",
            "monto_personalizado": 25000.0,
            "origen_fondo": "FONDO_GANANCIAS",
            "fecha_movimiento": self.hoy,
            "idempotency_key": "CASO7-DOBLE-CLIC-001",
        }
        r1 = self.client.post("/nomina/liquidaciones", json=payload, headers=self.headers)
        r2 = self.client.post("/nomina/liquidaciones", json=payload, headers=self.headers)
        self.assertEqual(r1.status_code, 200, r1.text)
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertEqual(r1.json()["id"], r2.json()["id"])
        self.assertTrue(r2.json().get("repetido"))

        # Solo se descontó UNA vez ($100.000 - $25.000 = $75.000)
        self.assertAlmostEqual(self._saldos()["fondo_ganancias_operativas"], 75000.0, places=2)

    # ------------------------------------------------------------------
    # CASO 8: Cierre de caja con reserva de cambio, traslado y retiro
    # ------------------------------------------------------------------
    def test_caso_08_cierre_de_caja_distribucion_exacta(self):
        ses_id = self._abrir_caja(50000.0)
        # Registrar ventas en efectivo por $200.000 -> esperado en gaveta $250.000
        r_v = self.client.post(
            "/ventas",
            json={
                "items": [{"codigo": "SHAMP-01", "nombre": "Shampoo Profesional", "tipo": "Producto", "cantidad": 5, "precio_unitario": 40000.0}],
                "pagos": [{"metodo": "Efectivo", "monto": 200000.0}],
                "subtotal": 200000.0,
                "total": 200000.0,
                "terminal_id": 1,
                "idempotency_key": "CASO8-VENTA-200K",
            },
            headers=self.headers,
        )
        self.assertIn(r_v.status_code, (200, 201), r_v.text)

        met_antes = self.client.get("/contabilidad/metricas", headers=self.headers).json()
        ventas_antes = float(met_antes["kpis"]["A_ventas_netas"])

        # Distribución inválida (suma != contado) -> rechazada
        r_bad = self.client.post(
            f"/caja/sesiones/{ses_id}/cerrar",
            json={
                "monto_real_contado": 250000.0,
                "monto_reservado_cambio": 50000.0,
                "monto_trasladado_fondo": 180000.0,
                "monto_retirado_cierre": 50000.0,
                "destino_retiro_cierre": "Retiro propietario",
            },
            headers=self.headers,
        )
        self.assertEqual(r_bad.status_code, 400, r_bad.text)

        # Distribución exacta del ejemplo: $250k = $20k cambio + $180k fondo operativo + $50k retiro
        r_c = self.client.post(
            f"/caja/sesiones/{ses_id}/cerrar",
            json={
                "monto_real_contado": 250000.0,
                "monto_reservado_cambio": 20000.0,
                "monto_trasladado_fondo": 180000.0,
                "monto_retirado_cierre": 50000.0,
                "destino_retiro_cierre": "Retiro propietario",
                "observaciones": "Cierre cuadrado con distribución",
            },
            headers=self.headers,
        )
        self.assertEqual(r_c.status_code, 200, r_c.text)
        data_c = r_c.json()
        self.assertAlmostEqual(data_c["diferencia"], 0.0, places=2)
        self.assertAlmostEqual(data_c["monto_reservado_cambio"], 20000.0, places=2)
        self.assertAlmostEqual(data_c["monto_trasladado_fondo"], 180000.0, places=2)
        self.assertAlmostEqual(data_c["monto_retirado_cierre"], 50000.0, places=2)

        s = self._saldos()
        self.assertAlmostEqual(s["caja_fisica"], 20000.0, places=2)
        self.assertAlmostEqual(s["fondo_ganancias_operativas"], 180000.0, places=2)

        # El siguiente turno sugiere exactamente $20.000 como base de cambio
        r_ub = self.client.get("/fondos/ultima-base-cambio", headers=self.headers)
        self.assertEqual(r_ub.status_code, 200, r_ub.text)
        self.assertAlmostEqual(r_ub.json()["monto_reservado_cambio"], 20000.0, places=2)

        # No se duplicaron ingresos contables
        met_desp = self.client.get("/contabilidad/metricas", headers=self.headers).json()
        self.assertAlmostEqual(float(met_desp["kpis"]["A_ventas_netas"]), ventas_antes, places=2)

    # ------------------------------------------------------------------
    # CASO 9: Reverso de pago autorizado (inmutable y restituye fondo exacto)
    # ------------------------------------------------------------------
    def test_caso_09_reverso_de_pago_autorizado(self):
        self._asignar("FONDO_GANANCIAS", 150000.0, "Reserva para reverso")

        # Registrar pago de nómina por $35.000 desde FONDO_GANANCIAS -> queda $115.000
        r_p = self.client.post(
            "/nomina/liquidaciones",
            json={
                "usuario_id": self.emp_id,
                "usuario_nombre": "Laura Estilista",
                "tipo_operacion": "PAGO_PARCIAL",
                "monto_personalizado": 35000.0,
                "origen_fondo": "FONDO_GANANCIAS",
                "fecha_movimiento": self.hoy,
                "idempotency_key": "CASO9-NOM-35K",
            },
            headers=self.headers,
        )
        self.assertEqual(r_p.status_code, 200, r_p.text)
        liq_id = r_p.json()["id"]
        self.assertAlmostEqual(self._saldos()["fondo_ganancias_operativas"], 115000.0, places=2)

        # Revertir con procedimiento autorizado
        r_rev = self.client.post(
            f"/nomina/liquidaciones/{liq_id}/revertir",
            json={"motivo": "Error en valor digitado de liquidación"},
            headers=self.headers,
        )
        self.assertEqual(r_rev.status_code, 200, r_rev.text)
        self.assertEqual(r_rev.json()["estado"], "Anulado")
        self.assertTrue(r_rev.json()["autorizado_por"])

        # Saldo restituido exactamente a $150.000
        self.assertAlmostEqual(self._saldos()["fondo_ganancias_operativas"], 150000.0, places=2)

        # Verificar inmutabilidad: existe tanto el original ('Revertido') como el reverso ('REVERSO_PAGO')
        movs = self.client.get("/fondos/movimientos", params={"fondo_codigo": "FONDO_GANANCIAS"}, headers=self.headers).json()
        tipos = [m["tipo_movimiento"] for m in movs]
        estados = {m["tipo_movimiento"]: m["estado"] for m in movs}
        self.assertIn("REVERSO_PAGO", tipos)
        self.assertIn("PAGO_NOMINA", tipos)
        self.assertEqual(estados["PAGO_NOMINA"], "Revertido")
        rev_row = next(m for m in movs if m["tipo_movimiento"] == "REVERSO_PAGO")
        self.assertTrue(rev_row["reverso_de_id"])
        self.assertTrue(rev_row["autorizado_por"])

    # ------------------------------------------------------------------
    # CASO 10: Compatibilidad, filtros de historial, SQLite/PG y offline
    # ------------------------------------------------------------------
    def test_caso_10_compatibilidad_filtros_y_sincronizacion_offline(self):
        self._abrir_caja(80000.0)
        self._asignar("FONDO_GANANCIAS", 120000.0, "Reserva fondo")
        self._asignar("BANCO_TRANSFERENCIA", 90000.0, "Saldo banco")
        self.client.post(
            "/fondos/trasladar",
            json={"fondo_origen": "CAJA_FISICA", "fondo_destino": "FONDO_GANANCIAS", "monto": 20000.0, "motivo": "Traslado prueba 10"},
            headers=self.headers,
        )

        # 1. Verificar Contabilidad entrega disponibilidad_fondos separada de utilidad neta
        met = self.client.get("/contabilidad/metricas", headers=self.headers).json()
        disp = met["disponibilidad_fondos"]
        self.assertAlmostEqual(disp["caja_fisica"], 60000.0, places=2)
        self.assertAlmostEqual(disp["fondo_ganancias_operativas"], 140000.0, places=2)
        self.assertAlmostEqual(disp["banco_disponible"], 90000.0, places=2)
        self.assertAlmostEqual(disp["total_fondos_disponibles"], 290000.0, places=2)
        self.assertAlmostEqual(float(met["kpis"]["E_utilidad_operacional_neta"]), 0.0, places=2)

        # 2. Filtros del historial de movimientos
        m_fnd = self.client.get(
            "/fondos/movimientos",
            params={"fondo_codigo": "FONDO_GANANCIAS", "tipo_movimiento": "TRASLADO_ENTRADA"},
            headers=self.headers,
        ).json()
        self.assertEqual(len(m_fnd), 1)
        self.assertAlmostEqual(m_fnd[0]["monto"], 20000.0, places=2)

        # 3. Verificar operación local SQLite offline en fondos_manager (sin alterar servidor)
        loc_db = os.path.join(self.tmpdir, "local_ventas.db")
        from interface import fondos_manager as fm
        orig_db = fm.DB_VENTAS_PATH
        orig_api = fm.api
        try:
            fm.DB_VENTAS_PATH = loc_db
            fm.api = None
            conn = sqlite3.connect(loc_db)
            fm._asegurar_tablas_fondos_local(conn)
            fm.aplicar_movimiento_fondo_local(
                conn, "CAJA_FISICA", "ENTRADA", 100000.0, "ASIGNACION_FONDO", "Base offline", "FONDOS"
            )
            conn.commit()
            conn.close()

            res_tr = fm.trasladar_entre_fondos(
                "CAJA_FISICA", "FONDO_GANANCIAS", 35000.0, concepto="Traslado offline", motivo="Prueba offline"
            )
            self.assertTrue(res_tr["ok"])
            self.assertTrue(res_tr["offline"])
            s_loc = fm.obtener_saldos_fondos()
            self.assertAlmostEqual(s_loc["caja_fisica"], 65000.0, places=2)
            self.assertAlmostEqual(s_loc["fondo_ganancias_operativas"], 35000.0, places=2)
        finally:
            fm.DB_VENTAS_PATH = orig_db
            fm.api = orig_api

        # 4. Verificar sintaxis DDL PostgreSQL/SQLite en server/main.py (no destructivo)
        with open(os.path.join(ROOT_DIR, "server", "main.py"), encoding="utf-8") as f_m:
            main_src = f_m.read()
        self.assertIn("CREATE TABLE IF NOT EXISTS fondos_financieros", main_src)
        self.assertIn("CREATE TABLE IF NOT EXISTS movimientos_fondos", main_src)
        self.assertIn("monto_reservado_cambio", main_src)


if __name__ == "__main__":
    unittest.main()
