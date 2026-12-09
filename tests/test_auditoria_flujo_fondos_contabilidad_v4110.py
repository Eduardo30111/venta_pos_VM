#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Suite de Auditoría Crítica del Flujo de Dinero en Contabilidad — VmPOS v4.1.10

Ejecuta las 7 pruebas obligatorias del requerimiento + validaciones adicionales de concurrencia,
idempotencia, cliente offline/online, reversos y conciliación segura:
  - Prueba 1: Traslado entre fondos ($100k -> $30k a ganancias -> $70k / $30k, total $100k).
  - Prueba 2: Evitar duplicación en Asignar (origen obligatorio, descuenta origen, impide asignar sin saldo).
  - Prueba 3: Liquidación al dueño desde Caja física ($100k -> $40k -> $60k; total $60k; historial intacto; P&G = $0).
  - Prueba 4: Liquidación al dueño desde Fondo de ganancias operativas ($100k -> $40k -> $60k; Caja/Banco intactos).
  - Prueba 5: Liquidación al dueño desde Bancos ($100k -> $40k -> $60k; Caja/Ganancias intactos; arqueo banco exacto).
  - Prueba 6: Operación duplicada (doble clic, reintentos, concurrencia simultánea y respuesta HTTP en fondos_manager).
  - Prueba 7: Conciliación histórica, detección de asignaciones sin origen / traslados incompletos, ajuste con respaldo y reversos.
"""

import asyncio
import concurrent.futures
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


class TestAuditoriaFlujoFondosV4110(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="vmpos_audit_v4110_")
        self.db_path = os.path.join(self.tmpdir, "vmpos_audit.db")
        self.hoy = datetime.now().strftime("%Y-%m-%d")

        os.environ["VMPOS_DATABASE_URL"] = f"sqlite+aiosqlite:///{self.db_path}"
        os.environ["VMPOS_ADMIN_USER"] = "admin_audit_4110"
        os.environ["VMPOS_ADMIN_PASSWORD"] = "AdminAudit2026!#"

        from server import database as db_mod
        from server.config import settings

        settings.DATABASE_URL = f"sqlite+aiosqlite:///{self.db_path}"
        db_mod.engine = db_mod._crear_engine(settings.DATABASE_URL)
        db_mod.SessionLocal.configure(bind=db_mod.engine)

        from fastapi.testclient import TestClient
        from server.main import app

        self.app = app
        self.client = TestClient(app)
        self.client.__enter__()

        from server.models.usuario import Usuario
        from server.middleware.auth import hash_password
        from sqlalchemy.future import select

        async def _seed():
            async with db_mod.SessionLocal() as db:
                if not (await db.execute(select(Usuario).where(Usuario.usuario == "admin_audit_4110"))).scalars().first():
                    db.add(
                        Usuario(
                            nombre="Admin",
                            apellidos="Contabilidad",
                            usuario="admin_audit_4110",
                            password_hash=hash_password("AdminAudit2026!#"),
                            rol="Administrador",
                            estado="Activo",
                            requiere_cambio_password=False,
                        )
                    )
                if not (await db.execute(select(Usuario).where(Usuario.usuario == "cajero_4110"))).scalars().first():
                    db.add(
                        Usuario(
                            nombre="Cajero",
                            apellidos="Prueba",
                            usuario="cajero_4110",
                            password_hash=hash_password("CajeroAudit2026!#"),
                            rol="Vendedor",
                            estado="Activo",
                            requiere_cambio_password=False,
                        )
                    )
                await db.commit()

        asyncio.run(_seed())

        r_log = self.client.post(
            "/auth/login",
            json={"usuario": "admin_audit_4110", "password": "AdminAudit2026!#", "terminal_id": 1},
        )
        self.assertEqual(r_log.status_code, 200, r_log.text)
        self.headers = {"Authorization": f"Bearer {r_log.json()['access_token']}"}

        r_caj = self.client.post(
            "/auth/login",
            json={"usuario": "cajero_4110", "password": "CajeroAudit2026!#", "terminal_id": 1},
        )
        self.assertEqual(r_caj.status_code, 200, r_caj.text)
        self.headers_cajero = {"Authorization": f"Bearer {r_caj.json()['access_token']}"}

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

    def _abrir_caja(self, monto: float):
        r = self.client.post("/caja/abrir", json={"monto_inicial": monto, "terminal_id": 1}, headers=self.headers)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _sembrar_fondo_externo(self, codigo: str, monto: float, motivo: str = "Capital inicial prueba"):
        r = self.client.post(
            "/fondos/aporte-capital",
            json={"codigo_fondo": codigo, "monto": monto, "motivo": motivo},
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    # ------------------------------------------------------------------
    # PRUEBA 1: Traslado entre fondos
    # ------------------------------------------------------------------
    def test_01_traslado_conserva_total_disponible(self):
        self._abrir_caja(100000.0)
        s0 = self._saldos()
        self.assertAlmostEqual(s0["caja_fisica"], 100000.0, places=2)
        self.assertAlmostEqual(s0["fondo_ganancias_operativas"], 0.0, places=2)
        self.assertAlmostEqual(s0["total_fondos_disponibles"], 100000.0, places=2)

        r_tr = self.client.post(
            "/fondos/trasladar",
            json={
                "fondo_origen": "CAJA_FISICA",
                "fondo_destino": "FONDO_GANANCIAS",
                "monto": 30000.0,
                "motivo": "Reserva de ganancias del día",
            },
            headers=self.headers,
        )
        self.assertEqual(r_tr.status_code, 200, r_tr.text)
        d = r_tr.json()
        self.assertAlmostEqual(d["saldo_origen_anterior"], 100000.0, places=2)
        self.assertAlmostEqual(d["saldo_origen_posterior"], 70000.0, places=2)
        self.assertAlmostEqual(d["saldo_destino_anterior"], 0.0, places=2)
        self.assertAlmostEqual(d["saldo_destino_posterior"], 30000.0, places=2)

        s1 = self._saldos()
        self.assertAlmostEqual(s1["caja_fisica"], 70000.0, places=2)
        self.assertAlmostEqual(s1["fondo_ganancias_operativas"], 30000.0, places=2)
        self.assertAlmostEqual(s1["total_fondos_disponibles"], 100000.0, places=2)

        # Segundo ejemplo: 100k Caja, 30k Ganancias, 50k Bancos -> trasladar 20k Caja a Ganancias
        self._sembrar_fondo_externo("BANCO_TRANSFERENCIA", 50000.0, "Saldo bancario inicial")
        r_aj = self.client.post(
            "/fondos/aporte-capital",
            json={"codigo_fondo": "CAJA_FISICA", "monto": 30000.0, "motivo": "Capital adicional caja"},
            headers=self.headers,
        )
        self.assertEqual(r_aj.status_code, 200)
        r_tr2 = self.client.post(
            "/fondos/trasladar",
            json={
                "fondo_origen": "CAJA_FISICA",
                "fondo_destino": "FONDO_GANANCIAS",
                "monto": 20000.0,
                "motivo": "Segundo traslado operativo",
            },
            headers=self.headers,
        )
        self.assertEqual(r_tr2.status_code, 200, r_tr2.text)
        s2 = self._saldos()
        self.assertAlmostEqual(s2["caja_fisica"], 80000.0, places=2)
        self.assertAlmostEqual(s2["fondo_ganancias_operativas"], 50000.0, places=2)
        self.assertAlmostEqual(s2["banco_disponible"], 50000.0, places=2)
        self.assertAlmostEqual(s2["total_fondos_disponibles"], 180000.0, places=2)

        # El traslado NO debe figurar como ingreso ni gasto en el P&G
        met = self.client.get("/contabilidad/metricas", headers=self.headers).json()
        self.assertAlmostEqual(float(met["kpis"]["A_ventas_netas"]), 0.0, places=2)
        self.assertAlmostEqual(float(met["kpis"]["D_gastos_operativos"]), 0.0, places=2)
        self.assertAlmostEqual(float(met["flujo_fondos_periodo"]["dinero_trasladado_entre_fondos"]), 50000.0, places=2)

    # ------------------------------------------------------------------
    # PRUEBA 2: Evitar duplicación en Asignar
    # ------------------------------------------------------------------
    def test_02_asignar_evita_duplicacion_y_exige_origen_con_saldo(self):
        self._abrir_caja(100000.0)

        # Rechazar asignación sin cuenta de origen (causa raíz original de la duplicación)
        r_sin_origen = self.client.post(
            "/fondos/asignar",
            json={"codigo_fondo": "FONDO_GANANCIAS", "monto": 30000.0, "motivo": "Intento sin origen"},
            headers=self.headers,
        )
        self.assertEqual(r_sin_origen.status_code, 400, r_sin_origen.text)

        # Asignar $30.000 desde CAJA_FISICA hacia FONDO_GANANCIAS
        r_ok = self.client.post(
            "/fondos/asignar",
            json={
                "fondo_origen": "CAJA_FISICA",
                "fondo_destino": "FONDO_GANANCIAS",
                "monto": 30000.0,
                "motivo": "Asignación de ganancias operativas desde caja",
            },
            headers=self.headers,
        )
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        res = r_ok.json()
        self.assertAlmostEqual(res["saldo_origen_anterior"], 100000.0, places=2)
        self.assertAlmostEqual(res["saldo_origen_posterior"], 70000.0, places=2)
        self.assertAlmostEqual(res["saldo_destino_anterior"], 0.0, places=2)
        self.assertAlmostEqual(res["saldo_destino_posterior"], 30000.0, places=2)

        s1 = self._saldos()
        self.assertAlmostEqual(s1["caja_fisica"], 70000.0, places=2)
        self.assertAlmostEqual(s1["fondo_ganancias_operativas"], 30000.0, places=2)
        self.assertAlmostEqual(s1["total_fondos_disponibles"], 100000.0, places=2)

        # Consumir/retirar los $70.000 restantes de Caja para que quede en $0 e intentar volver a asignar $30.000 desde Caja
        self.assertEqual(
            self.client.post(
                "/fondos/liquidar-dueno",
                json={"origen_fondo": "CAJA_FISICA", "monto": 70000.0, "concepto": "Retiro total caja"},
                headers=self.headers,
            ).status_code,
            200,
        )
        self.assertAlmostEqual(self._saldos()["caja_fisica"], 0.0, places=2)

        r_dup = self.client.post(
            "/fondos/asignar",
            json={
                "fondo_origen": "CAJA_FISICA",
                "fondo_destino": "FONDO_GANANCIAS",
                "monto": 30000.0,
                "motivo": "Intento de reasignar saldo inexistente",
            },
            headers=self.headers,
        )
        self.assertEqual(r_dup.status_code, 400, r_dup.text)
        # Valores <= 0 o mismo origen=destino rechazados
        self.assertEqual(
            self.client.post(
                "/fondos/asignar",
                json={"fondo_origen": "FONDO_GANANCIAS", "fondo_destino": "CAJA_FISICA", "monto": 0.0, "motivo": "Cero"},
                headers=self.headers,
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/fondos/asignar",
                json={"fondo_origen": "FONDO_GANANCIAS", "fondo_destino": "FONDO_GANANCIAS", "monto": 1000.0, "motivo": "Mismo fondo"},
                headers=self.headers,
            ).status_code,
            400,
        )
        # Vendedor/Cajero sin rol Admin no puede ejecutar asignación ni liquidación
        self.assertEqual(
            self.client.post(
                "/fondos/asignar",
                json={"fondo_origen": "FONDO_GANANCIAS", "fondo_destino": "CAJA_FISICA", "monto": 1000.0, "motivo": "No admin"},
                headers=self.headers_cajero,
            ).status_code,
            403,
        )

    # ------------------------------------------------------------------
    # PRUEBA 3: Liquidación al dueño desde Caja física
    # ------------------------------------------------------------------
    def test_03_liquidacion_dueno_desde_caja(self):
        self._abrir_caja(100000.0)
        r = self.client.post(
            "/fondos/liquidar-dueno",
            json={
                "origen_fondo": "CAJA_FISICA",
                "monto": 40000.0,
                "destinatario": "Dueño",
                "concepto": "Entrega semanal propietario",
            },
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertAlmostEqual(d["saldo_anterior"], 100000.0, places=2)
        self.assertAlmostEqual(d["saldo_posterior"], 60000.0, places=2)

        s = self._saldos()
        self.assertAlmostEqual(s["caja_fisica"], 60000.0, places=2)
        self.assertAlmostEqual(s["total_fondos_disponibles"], 60000.0, places=2)

        # Verificar informe contable conserva liquidación de $40.000 separada de gastos operativos P&G
        met = self.client.get("/contabilidad/metricas", headers=self.headers).json()
        self.assertAlmostEqual(float(met["kpis"]["D_gastos_operativos"]), 0.0, places=2)
        ff = met["flujo_fondos_periodo"]
        self.assertAlmostEqual(float(ff["dinero_liquidado_dueno"]), 40000.0, places=2)
        self.assertAlmostEqual(float(ff["liquidado_desde_caja"]), 40000.0, places=2)
        self.assertEqual(len(ff["historico_liquidaciones"]), 1)

    # ------------------------------------------------------------------
    # PRUEBA 4: Liquidación al dueño desde Fondo de ganancias operativas
    # ------------------------------------------------------------------
    def test_04_liquidacion_dueno_desde_ganancias(self):
        self._abrir_caja(25000.0)
        self._sembrar_fondo_externo("FONDO_GANANCIAS", 100000.0, "Ganancias acumuladas iniciales")
        self._sembrar_fondo_externo("BANCO_TRANSFERENCIA", 50000.0, "Banco inicial")

        r = self.client.post(
            "/fondos/liquidar-dueno",
            json={
                "origen_fondo": "FONDO_GANANCIAS",
                "monto": 40000.0,
                "concepto": "Retiro de utilidades al dueño",
            },
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        s = self._saldos()
        self.assertAlmostEqual(s["fondo_ganancias_operativas"], 60000.0, places=2)
        self.assertAlmostEqual(s["caja_fisica"], 25000.0, places=2)
        self.assertAlmostEqual(s["banco_disponible"], 50000.0, places=2)
        self.assertAlmostEqual(s["total_fondos_disponibles"], 135000.0, places=2)

        # No permitir liquidar más del saldo disponible en ganancias ($60.000)
        r_over = self.client.post(
            "/fondos/liquidar-dueno",
            json={"origen_fondo": "FONDO_GANANCIAS", "monto": 70000.0, "concepto": "Exceso"},
            headers=self.headers,
        )
        self.assertEqual(r_over.status_code, 400)

    # ------------------------------------------------------------------
    # PRUEBA 5: Liquidación al dueño desde Bancos y transferencias
    # ------------------------------------------------------------------
    def test_05_liquidacion_dueno_desde_bancos(self):
        ses = self._abrir_caja(20000.0)
        self._sembrar_fondo_externo("FONDO_GANANCIAS", 30000.0, "Ganancias")
        self._sembrar_fondo_externo("BANCO_TRANSFERENCIA", 100000.0, "Banco inicial")

        r = self.client.post(
            "/fondos/liquidar-dueno",
            json={
                "origen_fondo": "BANCO_TRANSFERENCIA",
                "monto": 40000.0,
                "concepto": "Transferencia de utilidades al dueño",
                "sesion_id": ses["sesion_id"],
            },
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        s = self._saldos()
        self.assertAlmostEqual(s["banco_disponible"], 60000.0, places=2)
        self.assertAlmostEqual(s["caja_fisica"], 20000.0, places=2)
        self.assertAlmostEqual(s["fondo_ganancias_operativas"], 30000.0, places=2)

        # Verificar consistencia con arqueo de sesión y métricas bancarias contables
        r_arq = self.client.get(f"/caja/sesiones/{ses['sesion_id']}/arqueo", headers=self.headers)
        self.assertEqual(r_arq.status_code, 200, r_arq.text)
        arq = r_arq.json()
        self.assertAlmostEqual(float(arq["transferencias_esperadas"]), 60000.0, places=2)
        met = self.client.get("/contabilidad/metricas", headers=self.headers).json()
        self.assertAlmostEqual(float(met["kpis"]["I_dinero_en_bancos"]), 60000.0, places=2)
        self.assertAlmostEqual(float(met["flujo_fondos_periodo"]["liquidado_desde_bancos"]), 40000.0, places=2)

    # ------------------------------------------------------------------
    # PRUEBA 6: Idempotencia (doble clic/reintentos), concurrencia y fondos_manager
    # ------------------------------------------------------------------
    def test_06_idempotencia_concurrencia_y_cliente_fondos_manager(self):
        self._abrir_caja(100000.0)

        # 1. Doble clic / reintento en Asignar con mismo idempotency_key
        for _ in range(3):
            r = self.client.post(
                "/fondos/asignar",
                json={
                    "fondo_origen": "CAJA_FISICA",
                    "fondo_destino": "FONDO_GANANCIAS",
                    "monto": 25000.0,
                    "motivo": "Asignación con reintento",
                    "idempotency_key": "IDEM-ASIG-DUP-01",
                },
                headers=self.headers,
            )
            self.assertEqual(r.status_code, 200, r.text)

        s = self._saldos()
        self.assertAlmostEqual(s["caja_fisica"], 75000.0, places=2)
        self.assertAlmostEqual(s["fondo_ganancias_operativas"], 25000.0, places=2)

        # 2. Doble clic / reintento en Liquidar al dueño con mismo idempotency_key
        for _ in range(3):
            r_l = self.client.post(
                "/fondos/liquidar-dueno",
                json={
                    "origen_fondo": "FONDO_GANANCIAS",
                    "monto": 10000.0,
                    "concepto": "Liquidación idempotente",
                    "idempotency_key": "IDEM-LIQ-DUP-01",
                },
                headers=self.headers,
            )
            self.assertEqual(r_l.status_code, 200, r_l.text)

        s2 = self._saldos()
        self.assertAlmostEqual(s2["fondo_ganancias_operativas"], 15000.0, places=2)

        # 3. Verificar que interface/fondos_manager lee httpx.Response correctamente (no cae a fallback al responder 200/400)
        from interface import fondos_manager as fm

        class _ApiBridge:
            token = self.headers["Authorization"].replace("Bearer ", "")

            def get(_, ep, params=None):
                return self.client.get(ep, params=params, headers=self.headers)

            def post(_, ep, json=None):
                return self.client.post(ep, json=json, headers=self.headers)

        orig_api = fm.api
        try:
            fm.api = _ApiBridge()
            sal_fm = fm.obtener_saldos_fondos()
            self.assertAlmostEqual(float(sal_fm["caja_fisica"]), 75000.0, places=2)
            self.assertAlmostEqual(float(sal_fm["fondo_ganancias_operativas"]), 15000.0, places=2)

            # Error 400 del servidor debe propagar RuntimeError (no caer al fallback local SQLite)
            with self.assertRaises(RuntimeError):
                fm.asignar_fondos("CAJA_FISICA", "FONDO_GANANCIAS", 500000.0, "Intento excedido")

            # Operación exitosa online via fondos_manager
            res_liq = fm.liquidar_al_dueno("FONDO_GANANCIAS", 5000.0, "Liquidación desde manager", idempotency_key="FM-LIQ-01")
            self.assertFalse(res_liq.get("offline", False))
            self.assertAlmostEqual(float(res_liq["saldos"]["fondo_ganancias_operativas"]), 10000.0, places=2)
        finally:
            fm.api = orig_api

        # 4. Concurrencia simultánea intentando vaciar los $75.000 de caja con 5 peticiones de $30.000
        def _concurrent_asig(idx: int):
            return self.client.post(
                "/fondos/asignar",
                json={
                    "fondo_origen": "CAJA_FISICA",
                    "fondo_destino": "FONDO_GANANCIAS",
                    "monto": 30000.0,
                    "motivo": f"Concurrencia {idx}",
                    "idempotency_key": f"CONC-ASIG-{idx}",
                },
                headers=self.headers,
            ).status_code

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
            statuses = list(ex.map(_concurrent_asig, range(5)))
        self.assertEqual(statuses.count(200), 2)
        self.assertEqual(statuses.count(400), 3)
        s_conc = self._saldos()
        self.assertAlmostEqual(s_conc["caja_fisica"], 15000.0, places=2)
        self.assertAlmostEqual(s_conc["fondo_ganancias_operativas"], 70000.0, places=2)
        self.assertAlmostEqual(s_conc["total_fondos_disponibles"], 85000.0, places=2)

    # ------------------------------------------------------------------
    # PRUEBA 7: Conciliación histórica, reversos y ajuste auditado con respaldo
    # ------------------------------------------------------------------
    def test_07_conciliacion_reversos_y_ajuste_auditado(self):
        self._abrir_caja(100000.0)

        # Inyectar un movimiento histórico legacy 'ASIGNACION_FONDO' sin origen para probar detección
        from server import database as db_mod
        from server.models.caja import FondoFinanciero, MovimientoFondo
        from sqlalchemy.future import select

        async def _inyectar_anomalia_legacy():
            async with db_mod.SessionLocal() as db:
                fg = (await db.execute(select(FondoFinanciero).where(FondoFinanciero.codigo == "FONDO_GANANCIAS"))).scalars().first()
                fg.saldo_actual = round(float(fg.saldo_actual or 0.0) + 30000.0, 2)
                db.add(
                    MovimientoFondo(
                        codigo_movimiento="MFND-LEG-001",
                        fecha=self.hoy,
                        hora="10:00:00",
                        fecha_registro=f"{self.hoy} 10:00:00",
                        tipo_movimiento="ASIGNACION_FONDO",
                        fondo_id=fg.id,
                        fondo_codigo="FONDO_GANANCIAS",
                        direccion="ENTRADA",
                        monto=30000.0,
                        saldo_anterior=0.0,
                        saldo_posterior=30000.0,
                        concepto="Asignación histórica sin origen descontado",
                        motivo="Asignación modelo anterior",
                        referencia_documento="ASIG-LEG-001",
                        modulo_origen="FONDOS",
                        usuario="AdminLegacy",
                        estado="Aplicado",
                    )
                )
                await db.commit()

        asyncio.run(_inyectar_anomalia_legacy())

        r_conc = self.client.get("/fondos/conciliacion", headers=self.headers)
        self.assertEqual(r_conc.status_code, 200, r_conc.text)
        rep = r_conc.json()
        self.assertEqual(rep["estado_general"], "REQUIERE_REVISION")
        tipos_an = {a["tipo"] for a in rep["anomalias"]}
        self.assertIn("ASIGNACION_SIN_ORIGEN", tipos_an)
        self.assertAlmostEqual(float(rep["resumen_origenes"]["asignaciones_legacy_sin_origen"]), 30000.0, places=2)

        # Aplicar corrección auditada (ej. retirar los $30k duplicados en FONDO_GANANCIAS con evidencia MFND-LEG-001)
        r_aj = self.client.post(
            "/fondos/conciliacion/corregir",
            json={
                "codigo_fondo": "FONDO_GANANCIAS",
                "direccion": "SALIDA",
                "monto": 30000.0,
                "evidencia_referencia": "MFND-LEG-001",
                "motivo": "Corrección de asignación legacy sin cuenta de origen comprobada",
            },
            headers=self.headers,
        )
        self.assertEqual(r_aj.status_code, 200, r_aj.text)
        aj_d = r_aj.json()
        self.assertTrue(aj_d.get("backup_path"))
        self.assertTrue(os.path.isdir(aj_d["backup_path"]))
        shutil.rmtree(aj_d["backup_path"], ignore_errors=True)
        self.assertAlmostEqual(aj_d["saldos"]["fondo_ganancias_operativas"], 0.0, places=2)

        # Verificar reverso pareado de un traslado y reverso compensatorio de liquidación al dueño
        r_tr = self.client.post(
            "/fondos/trasladar",
            json={"fondo_origen": "CAJA_FISICA", "fondo_destino": "FONDO_GANANCIAS", "monto": 25000.0, "motivo": "Para revertir"},
            headers=self.headers,
        )
        self.assertEqual(r_tr.status_code, 200)
        sal_id = r_tr.json()["salida_id"]
        r_rev_tr = self.client.post(
            f"/fondos/movimientos/{sal_id}/revertir",
            json={"motivo": "Reverso completo de traslado errado"},
            headers=self.headers,
        )
        self.assertEqual(r_rev_tr.status_code, 200, r_rev_tr.text)
        self.assertTrue(r_rev_tr.json()["pareado"])
        s_post_rev = self._saldos()
        self.assertAlmostEqual(s_post_rev["caja_fisica"], 100000.0, places=2)
        self.assertAlmostEqual(s_post_rev["fondo_ganancias_operativas"], 0.0, places=2)

        # Liquidar $15.000 desde caja y luego revertirlo compensatoriamente sin borrar el original
        r_lq = self.client.post(
            "/fondos/liquidar-dueno",
            json={"origen_fondo": "CAJA_FISICA", "monto": 15000.0, "concepto": "Liquidación a revertir"},
            headers=self.headers,
        )
        self.assertEqual(r_lq.status_code, 200)
        mov_lq_id = r_lq.json()["movimiento_id"]
        self.assertAlmostEqual(self._saldos()["caja_fisica"], 85000.0, places=2)

        r_rev_lq = self.client.post(
            f"/fondos/movimientos/{mov_lq_id}/revertir",
            json={"motivo": "Devolución al fondo por error de liquidación"},
            headers=self.headers,
        )
        self.assertEqual(r_rev_lq.status_code, 200, r_rev_lq.text)
        self.assertAlmostEqual(self._saldos()["caja_fisica"], 100000.0, places=2)

        movs = self.client.get("/fondos/movimientos", headers=self.headers).json()
        self.assertIn("REVERSO_LIQUIDACION_DUENO", {m["tipo_movimiento"] for m in movs})


if __name__ == "__main__":
    unittest.main()
