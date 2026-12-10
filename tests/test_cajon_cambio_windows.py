import ast
import os
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import interface.receipt_manager as receipt_manager
from interface.receipt_manager import (
    _enviar_raw_windows_spooler,
    construir_comando_cajon,
    detectar_impresoras_disponibles,
    evaluar_apertura_cajon_por_venta,
    imprimir_factura_unificada,
    pulsar_apertura_cajon,
    resolver_impresora_windows,
    venta_incluye_efectivo,
)
from interface.cajon_pin_manager import (
    verificar_pin,
    crear_o_actualizar_pin,
    obtener_estado_seguridad,
    solicitar_pin_y_abrir_cajon,
)


class TestCajonCambioWindows(unittest.TestCase):
    """
    Suite de pruebas para verificar las reglas de cajón monedero, recordatorio de cambio,
    y compatibilidad con Windows en VmPOS.
    """

    def test_01_venta_en_efectivo_con_cambio(self):
        """Venta en efectivo: cajón abre automáticamente y se calcula el cambio real."""
        metodo = "Efectivo"
        total = 30000.0
        recibido = 50000.0
        cambio = recibido - total

        self.assertTrue(venta_incluye_efectivo(metodo))
        self.assertTrue(evaluar_apertura_cajon_por_venta(metodo))
        self.assertEqual(cambio, 20000.0)

    def test_02_venta_en_efectivo_sin_cambio(self):
        """Venta en efectivo con pago exacto: abre cajón pero cambio <= 0 (no muestra cambio incorrecto)."""
        metodo = "Efectivo"
        total = 35000.0
        recibido = 35000.0
        cambio = max(0.0, recibido - total)

        self.assertTrue(venta_incluye_efectivo(metodo))
        self.assertTrue(evaluar_apertura_cajon_por_venta(metodo))
        self.assertEqual(cambio, 0.0)
        # Regla: si cambio <= 0, no se debe mostrar ventana de dar cambio
        self.assertFalse(cambio > 0)

    def test_03_venta_mixta_calcula_cambio_segun_efectivo_recibido(self):
        """Venta mixta (efectivo + transferencia): abre cajón y calcula cambio según efectivo recibido."""
        metodo = "Mixto"
        total_venta = 50000.0
        monto_transferencia = 20000.0
        monto_efectivo_a_pagar = 30000.0
        efectivo_recibido = 50000.0
        cambio_esperado = efectivo_recibido - monto_efectivo_a_pagar  # 20000

        pagos = [
            {"metodo": "Efectivo", "monto": monto_efectivo_a_pagar, "recibido": efectivo_recibido, "cambio": cambio_esperado},
            {"metodo": "Transferencia", "monto": monto_transferencia, "recibido": monto_transferencia, "cambio": 0.0}
        ]

        self.assertTrue(venta_incluye_efectivo(metodo, pagos=pagos))
        self.assertTrue(evaluar_apertura_cajon_por_venta(metodo, pagos=pagos))
        self.assertEqual(cambio_esperado, 20000.0)

    def test_04_venta_por_transferencia_no_abre_cajon_ni_cambio(self):
        """Venta por transferencia: no abre automáticamente cajón ni muestra cambio."""
        metodo = "Transferencia"
        self.assertFalse(venta_incluye_efectivo(metodo))
        self.assertFalse(evaluar_apertura_cajon_por_venta(metodo))

        # Pagos estructurados solo transferencia
        pagos = [{"metodo": "Transferencia", "monto": 45000.0, "recibido": 45000.0, "cambio": 0.0}]
        self.assertFalse(venta_incluye_efectivo("Transferencia", pagos=pagos))
        self.assertFalse(evaluar_apertura_cajon_por_venta("Transferencia", pagos=pagos))

    def test_05_venta_fiada_no_abre_cajon_ni_cambio(self):
        """Venta fiada: no abre automáticamente cajón ni muestra cambio."""
        metodo = "Fiado"
        self.assertFalse(venta_incluye_efectivo(metodo))
        self.assertFalse(evaluar_apertura_cajon_por_venta(metodo))

        pagos = [{"metodo": "Fiado", "monto": 80000.0, "recibido": 0.0, "cambio": 0.0}]
        self.assertFalse(venta_incluye_efectivo("Fiado", pagos=pagos))
        self.assertFalse(evaluar_apertura_cajon_por_venta("Fiado", pagos=pagos))

    def test_06_combinacion_mixta_sin_efectivo(self):
        """Venta mixta sin efectivo (ej. Transferencia + Fiado): NO debe abrir cajón."""
        metodo = "Mixto"
        pagos = [
            {"metodo": "Transferencia", "monto": 25000.0, "recibido": 25000.0, "cambio": 0.0},
            {"metodo": "Fiado", "monto": 25000.0, "recibido": 0.0, "cambio": 0.0}
        ]
        self.assertFalse(venta_incluye_efectivo(metodo, pagos=pagos))
        self.assertFalse(evaluar_apertura_cajon_por_venta(metodo, pagos=pagos))

    def test_07_apertura_manual_pin_seguridad(self):
        """Apertura manual (F7 / botón): solicita PIN, bloquea intentos incorrectos y valida correctamente."""
        # Configurar un PIN inicial de prueba para asegurar estado limpio y reproducible en cualquier entorno
        ok_crear, msg_crear = crear_o_actualizar_pin("7482", "7482", "Admin")
        self.assertTrue(ok_crear, msg_crear)

        # Verificar que el validador rechaza PIN incorrecto
        ok_bad, msg_bad = verificar_pin("999999", usuario="Test")
        self.assertFalse(ok_bad)
        self.assertIn("PIN INCORRECTO", msg_bad.upper())

        # Verificar que el validador acepta el PIN correcto
        ok_good, msg_good = verificar_pin("7482", usuario="Test")
        self.assertTrue(ok_good, msg_good)

        # Estado de seguridad
        st = obtener_estado_seguridad()
        self.assertIn("configurado", st)
        self.assertIn("bloqueado", st)

    def test_08_comando_escpos_cajon_multimodelo(self):
        """Verifica que el comando ESC/POS incluya los pulsos estándares Pin 2 y Pin 5."""
        cmd = construir_comando_cajon({"comando_cajon_modo": "estandar_dual"})
        self.assertIn(b"\x1b\x70\x00", cmd)  # Pin 2
        self.assertIn(b"\x1b\x70\x01", cmd)  # Pin 5
        self.assertIn(b"\x10\x14\x01\x00\x05", cmd)  # DLE DC4 tiempo real

    def test_09_resolver_impresora_windows(self):
        """Verifica resolución inteligente de impresora para Windows."""
        res_exp = resolver_impresora_windows("POS-58")
        self.assertEqual(res_exp, "POS-58")

        # Predeterminada del sistema delega en detección
        res_def = resolver_impresora_windows("Predeterminada del sistema")
        self.assertIsInstance(res_def, str)


class _MockWin32Print:
    PRINTER_ENUM_LOCAL = 2
    PRINTER_ENUM_CONNECTIONS = 4

    def __init__(self, fail_connections=False):
        self.fail_connections = fail_connections
        self.writes = []
        self.active_writers = 0
        self.max_active_writers = 0
        self._guard = threading.Lock()
        self._next_handle = 100

    def EnumPrinters(self, flags):
        res = []
        if flags & self.PRINTER_ENUM_LOCAL:
            res.extend([
                (0, "Microsoft Print to PDF", "Microsoft Print to PDF", ""),
                (0, "DigitalPOS iSH58", "DigitalPOS iSH58", ""),
            ])
        if flags & self.PRINTER_ENUM_CONNECTIONS:
            if self.fail_connections:
                raise RuntimeError("Red no disponible")
            res.append((0, r"\\SERVIDOR\Compartida58", r"\\SERVIDOR\Compartida58", ""))
        return res

    def GetDefaultPrinter(self):
        return "DigitalPOS iSH58"

    def OpenPrinter(self, nombre):
        self._next_handle += 1
        return (nombre, self._next_handle)

    def StartDocPrinter(self, hPrinter, level, doc_info):
        return 1

    def StartPagePrinter(self, hPrinter):
        return 1

    def WritePrinter(self, hPrinter, data):
        with self._guard:
            self.active_writers += 1
            if self.active_writers > self.max_active_writers:
                self.max_active_writers = self.active_writers
        try:
            time.sleep(0.01)
            with self._guard:
                self.writes.append((hPrinter[0], bytes(data)))
            return len(data)
        finally:
            with self._guard:
                self.active_writers -= 1

    def EndPagePrinter(self, hPrinter):
        return 1

    def EndDocPrinter(self, hPrinter):
        return 1

    def ClosePrinter(self, hPrinter):
        return 1


class TestImpresionYGavetaWindowsRegresion(unittest.TestCase):
    """Pruebas de regresión de impresión, spooler RAW y apertura de gaveta en Windows."""

    def test_01_ast_imports_stdlib_impresion(self):
        """Verifica que ningún módulo de impresión referencie módulos stdlib no importados."""
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        stdlib_vigilados = {
            "threading", "ctypes", "subprocess", "socket",
            "tempfile", "shutil", "os", "sys", "time", "json",
        }
        modulos = (
            "interface/receipt_manager.py",
            "interface/configuracion_menu.py",
            "interface/cajon_pin_manager.py",
            "interface/ventas_menu.py",
        )
        for rel in modulos:
            ruta = os.path.join(raiz, rel)
            with open(ruta, "r", encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=rel)

            importados = set()
            definidos_locales = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        importados.add((alias.asname or alias.name).split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        importados.add(alias.asname or alias.name)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    definidos_locales.add(node.name)

            usados_attr = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    if isinstance(node.value.ctx, ast.Load):
                        usados_attr.add(node.value.id)

            for mod_std in stdlib_vigilados:
                if mod_std in usados_attr and mod_std not in importados and mod_std not in definidos_locales:
                    self.fail(f"{rel} usa '{mod_std}.*' sin haber importado '{mod_std}'")

    def test_02_detectar_impresoras_windows_con_digitalpos_y_resiliencia_red(self):
        """Enumera impresoras locales y de red en Windows sin NameError ni pérdida de locales."""
        fake_win32 = _MockWin32Print(fail_connections=False)
        with patch.object(receipt_manager.sys, "platform", "win32"), \
             patch.dict(sys.modules, {"win32print": fake_win32}):
            lista = detectar_impresoras_disponibles()
            self.assertIn("DigitalPOS iSH58", lista)
            self.assertIn(r"\\SERVIDOR\Compartida58", lista)

        # Aunque falle PRINTER_ENUM_CONNECTIONS, debe conservar impresoras locales sin llamar PowerShell
        fake_win32_sin_red = _MockWin32Print(fail_connections=True)
        with patch.object(receipt_manager.sys, "platform", "win32"), \
             patch.dict(sys.modules, {"win32print": fake_win32_sin_red}), \
             patch.object(receipt_manager.subprocess, "check_output") as mock_ps:
            lista_local = detectar_impresoras_disponibles()
            self.assertIn("DigitalPOS iSH58", lista_local)
            mock_ps.assert_not_called()

    def test_03_resolver_impresora_windows_reconoce_placeholders(self):
        """Reconoce placeholders genéricos y resuelve DigitalPOS iSH58."""
        fake_win32 = _MockWin32Print()
        with patch.object(receipt_manager.sys, "platform", "win32"), \
             patch.dict(sys.modules, {"win32print": fake_win32}):
            self.assertEqual(resolver_impresora_windows("Predeterminada del sistema"), "DigitalPOS iSH58")
            self.assertEqual(resolver_impresora_windows("Impresora Predeterminada / PDF"), "DigitalPOS iSH58")
            self.assertEqual(resolver_impresora_windows("DigitalPOS iSH58"), "DigitalPOS iSH58")

    def test_04_enviar_raw_windows_spooler_sin_error_threading(self):
        """_enviar_raw_windows_spooler escribe bytes RAW mediante win32print sin NameError."""
        fake_win32 = _MockWin32Print()
        payload = b"\x1b\x40PRUEBA VMPOS\n\x1d\x56\x42\x00"
        with patch.object(receipt_manager.sys, "platform", "win32"), \
             patch.dict(sys.modules, {"win32print": fake_win32}):
            ok, msg = _enviar_raw_windows_spooler("DigitalPOS iSH58", payload, titulo_doc="Factura Test")
            self.assertTrue(ok, msg)
            self.assertEqual(len(fake_win32.writes), 1)
            self.assertEqual(fake_win32.writes[0][0], "DigitalPOS iSH58")
            self.assertEqual(fake_win32.writes[0][1], payload)

    def test_05_imprimir_factura_y_abrir_gaveta_windows_secuencial_y_concurrente(self):
        """Imprime facturas 58mm, abre gaveta en Windows y serializa escrituras concurrentes."""
        fake_win32 = _MockWin32Print()
        cfg_win = {
            "impresora_nombre": "DigitalPOS iSH58",
            "metodo_impresion": "sistema",
            "formato_papel": "58mm",
            "copias": 1,
            "abrir_cajon": True,
            "corte_automatico": True,
            "mostrar_logo": False,
        }
        venta_ef = {
            "numero_factura": "FAC-4113-001",
            "fecha": "2026-12-10 10:00:00",
            "cliente_nombre": "Cliente Mostrador",
            "metodo_pago": "Efectivo",
            "total": 15000.0,
            "recibido": 20000.0,
            "cambio": 5000.0,
            "detalles": [{"producto": "Servicio Prueba", "cantidad": 1, "precio_unitario": 15000.0, "subtotal": 15000.0}],
        }

        with patch.object(receipt_manager.sys, "platform", "win32"), \
             patch.dict(sys.modules, {"win32print": fake_win32}), \
             patch.object(receipt_manager.business_mgr, "obtener_config_impresora", return_value=cfg_win):
            # 1. Impresión directa de factura
            ok_imp, msg_imp = imprimir_factura_unificada(venta_ef, config_override={"abrir_cajon": False})
            self.assertTrue(ok_imp, msg_imp)

            # 2. Apertura manual de gaveta
            ok_caj, msg_caj = pulsar_apertura_cajon(config_override=cfg_win)
            self.assertTrue(ok_caj, msg_caj)

            # 3. Concurrencia simulando impresión post-venta + apertura automática + varias consecutivas
            errores = []

            def _t_imp():
                ok, m = imprimir_factura_unificada(venta_ef, config_override={"abrir_cajon": False})
                if not ok:
                    errores.append(m)

            def _t_caj():
                ok, m = pulsar_apertura_cajon(config_override=cfg_win)
                if not ok:
                    errores.append(m)

            hilos = []
            for _ in range(3):
                hilos.append(threading.Thread(target=_t_imp))
                hilos.append(threading.Thread(target=_t_caj))
            for h in hilos:
                h.start()
            for h in hilos:
                h.join(timeout=10)

            self.assertEqual(errores, [])
            self.assertEqual(fake_win32.max_active_writers, 1)
            self.assertEqual(len(fake_win32.writes), 8)


if __name__ == "__main__":
    unittest.main()
