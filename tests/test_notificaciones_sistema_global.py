"""
Suite de Pruebas Obligatorias — Sistema Centralizado de Notificaciones de VmPOS

Valida:
  1. Separación estricta Nivel 1 (mensajes al cliente) vs Nivel 2 (logs técnicos rotativos).
  2. Cobertura de los 12 escenarios obligatorios:
     (1) Configuración del negocio, (2) Configuración de impresoras, (3) Guardado de productos,
     (4) Registro de ventas, (5) Pagos de proveedores, (6) Liquidaciones de nómina,
     (7) Cierre de caja, (8) Problemas de conexión, (9) Errores de permisos,
     (10) Errores de base de datos, (11) Fallos de impresión, (12) Sincronización entre equipos.
  3. Redacción de contraseñas, tokens, PINs y hashes en logs técnicos.
  4. Adaptador compatible `messagebox` (showinfo/showwarning/showerror/askyesno/askretrycancel).
  5. Auditoría AST de los 20 módulos UI en `interface/` verificando uso del sistema centralizado
     y ausencia de rutas internas (`business_config.json`, `printer_config.json`, `/Users/...`).
"""

import ast
import glob
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


class TestSistemaNotificacionesGlobal(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="vmpos_notif_test_")
        self._prev_logs = os.environ.get("VMPOS_LOGS_DIR")
        self._prev_headless = os.environ.get("VMPOS_HEADLESS_NOTIFICATIONS")
        os.environ["VMPOS_LOGS_DIR"] = self.tmpdir
        os.environ["VMPOS_HEADLESS_NOTIFICATIONS"] = "1"

        from interface import notificaciones

        self.notif = notificaciones

    def tearDown(self):
        if self._prev_logs is None:
            os.environ.pop("VMPOS_LOGS_DIR", None)
        else:
            os.environ["VMPOS_LOGS_DIR"] = self._prev_logs

        if self._prev_headless is None:
            os.environ.pop("VMPOS_HEADLESS_NOTIFICATIONS", None)
        else:
            os.environ["VMPOS_HEADLESS_NOTIFICATIONS"] = self._prev_headless

        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _assert_sin_tecnicismos(self, texto: str):
        for prohibido in (
            "/users/",
            "c:\\",
            "business_config.json",
            "printer_config.json",
            "network_config.json",
            "vmpos_server.db",
            "traceback",
            "filenotfounderror",
            "permissionerror",
            "attributeerror",
            "operationalerror",
            "integrityerror",
            "http 500",
            "http 404",
            "internal server error",
            "select * from",
            "insert into",
            "http://",
        ):
            self.assertNotIn(prohibido, texto.lower(), f"Se filtró texto técnico '{prohibido}' en: {texto}")

    def test_12_escenarios_obligatorios_nivel1_claro_y_nivel2_en_logs(self):
        """Valida los 12 escenarios obligatorios sin exponer rutas/excepciones al cliente."""
        # 1. Guardado de configuración del negocio -> mensaje limpio sin rutas ni archivos JSON
        msg_conf = self.notif.sanitizar_mensaje_usuario(
            "¡La identidad se guardó!\n• Negocio: /Users/eduardo/config/business_config.json\n"
            "• Impresora: C:\\ProgramData\\VmPOS\\config\\printer_config.json"
        )
        self._assert_sin_tecnicismos(msg_conf)

        # 2 y 11. Configuración de impresoras y fallo de impresora desconectada / ESC-POS / Win32Raw
        tit_imp, msg_imp, inst_imp = self.notif.traducir_error_usuario(
            RuntimeError("usb.core.USBError: [Errno 19] No such device"),
            contexto="impresora.prueba",
        )
        self.assertIn("impresora", tit_imp.lower())
        self._assert_sin_tecnicismos(f"{tit_imp} {msg_imp} {inst_imp}")

        # 3. Guardado de productos y stock insuficiente
        tit_inv, msg_inv, _ = self.notif.traducir_error_usuario(
            "Stock insuficiente en vitrina para 'Camisa Lino'. Disponible: 2, solicitado: 5.",
            contexto="inventario.articulo",
        )
        self.assertEqual(tit_inv, "Stock insuficiente")
        self.assertIn("Camisa Lino", msg_inv)
        self._assert_sin_tecnicismos(msg_inv)

        # 4. Registro de ventas (error técnico Python ocultado al cliente pero registrado en log)
        capturados = []
        with patch.object(self.notif.DialogoNotificacion, "mostrar", lambda self_dlg: capturados.append(self_dlg) or "ok"):
            try:
                raise KeyError("detalle")
            except Exception as exc_vta:
                ref_vta = self.notif.mostrar_error(
                    "Error al registrar venta",
                    "KeyError: 'detalle'",
                    error=exc_vta,
                    contexto="ventas.registro",
                    operacion="registrar_venta",
                )
        self.assertTrue(ref_vta.startswith("ERR-"))
        self.assertEqual(len(capturados), 1)
        dlg_vta = capturados[0]
        self._assert_sin_tecnicismos(f"{dlg_vta.titulo} {dlg_vta.mensaje} {dlg_vta.instruccion}")
        self.assertEqual(dlg_vta.codigo_referencia, ref_vta)

        # 5. Pagos de proveedores con dinero insuficiente en fondo
        tit_din, msg_din, inst_din = self.notif.traducir_error_usuario(
            "Saldo insuficiente en Caja Física para pagar $120,000 COP.",
            contexto="proveedor.pago",
        )
        self.assertEqual(tit_din, "Dinero insuficiente")
        self.assertIn("120,000", msg_din)
        self.assertIn("otra fuente", inst_din.lower())

        # 6 y 7. Liquidaciones de nómina y cierre de caja ante fallo interno HTTP 500
        tit_nom, msg_nom, _ = self.notif.traducir_error_usuario("Internal Server Error", status_code=500, contexto="nomina.liquidacion")
        self.assertIn("nómina", tit_nom.lower())
        self._assert_sin_tecnicismos(msg_nom)

        tit_caj, msg_caj, _ = self.notif.traducir_error_usuario("AttributeError: 'NoneType' object has no attribute 'id'", contexto="caja.cierre")
        self.assertIn("caja", tit_caj.lower())
        self._assert_sin_tecnicismos(msg_caj)

        # 8 y 12. Problemas de conexión / sincronización entre equipos
        tit_red, msg_red, _ = self.notif.traducir_error_usuario(
            "ConnectError: All connection attempts failed to http://192.168.20.46:8000/api/health",
            contexto="red.sincronizacion",
        )
        self.assertEqual(tit_red, "No hay conexión con el servidor")
        self._assert_sin_tecnicismos(f"{tit_red} {msg_red}")

        # 9. Errores de permisos (403 y 401)
        tit_403, msg_403, _ = self.notif.traducir_error_usuario("Forbidden", status_code=403)
        self.assertEqual(tit_403, "Permiso insuficiente")
        self.assertIn("permiso", msg_403.lower())

        tit_401, msg_401, _ = self.notif.traducir_error_usuario("Could not validate credentials", status_code=401)
        self.assertIn("sesión", tit_401.lower())

        # 10. Errores de base de datos (SQLite locked / OperationalError / IntegrityError)
        tit_lock, msg_lock, _ = self.notif.traducir_error_usuario("sqlite3.OperationalError: database is locked")
        self._assert_sin_tecnicismos(f"{tit_lock} {msg_lock}")

        tit_sql, msg_sql, _ = self.notif.traducir_error_usuario(
            "sqlite3.IntegrityError: NOT NULL constraint failed: INSERT INTO ventas VALUES (1)"
        )
        self._assert_sin_tecnicismos(f"{tit_sql} {msg_sql}")

        # Nivel 2: verificar que el log técnico sí guardó archivo, función, línea, ref_id y traza
        ruta_log = self.notif.obtener_ruta_log_tecnico()
        self.assertTrue(os.path.exists(ruta_log))
        with open(ruta_log, "r", encoding="utf-8") as fh:
            contenido_log = fh.read()
        self.assertIn(ref_vta, contenido_log)
        self.assertIn("KeyError", contenido_log)
        self.assertIn("ventas.registro", contenido_log)
        self.assertIn("Traceback", contenido_log)

    def test_redaccion_datos_sensibles_en_logs(self):
        """Nunca deben quedar contraseñas, tokens, PINs ni hashes bcrypt en vmpos_tecnico.log."""
        ref = self.notif.registrar_evento_tecnico(
            modulo="auth.test",
            operacion="login",
            mensaje="Fallo login con Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig y password='MiClaveSecreta123'",
            detalles_extra={"pin": "9876", "hash": "$2b$12$KIX9z0abcdefghijklmno1234567890ABCDEFG"},
        )
        with open(self.notif.obtener_ruta_log_tecnico(), "r", encoding="utf-8") as fh:
            log_txt = fh.read()

        self.assertIn(ref, log_txt)
        self.assertNotIn("MiClaveSecreta123", log_txt)
        self.assertNotIn("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9", log_txt)
        self.assertNotIn("9876", log_txt)
        self.assertNotIn("KIX9z0abcdefghijklmno1234567890ABCDEFG", log_txt)
        self.assertIn("[REDACTADO]", log_txt)

    def test_adaptador_messagebox_y_modos_visuales(self):
        """Valida showinfo/showwarning/showerror/askyesno/askretrycancel e inferencia visual."""
        dialogos = []
        with patch.object(self.notif.DialogoNotificacion, "mostrar", lambda d: dialogos.append(d) or d.boton_defecto):
            self.notif.messagebox.showinfo("Configuración Guardada", "Todo guardado en /Users/demo/config/business_config.json")
            self.notif.messagebox.showwarning("Atención", "Revisa /Users/demo/printer_config.json antes de imprimir")
            self.notif.messagebox.showerror("Error", "FileNotFoundError: /Users/demo/ventas.db")
            res_conf = self.notif.messagebox.askyesno("Confirmar", "¿Deseas continuar?")
            res_reint = self.notif.messagebox.askretrycancel("No pudimos guardar", "Verifica los datos e intenta de nuevo.")

        self.assertEqual(len(dialogos), 5)
        self.assertEqual(dialogos[0].tipo, "success")
        self._assert_sin_tecnicismos(dialogos[0].mensaje)
        self.assertEqual(dialogos[1].tipo, "warning")
        self._assert_sin_tecnicismos(dialogos[1].mensaje)
        self.assertEqual(dialogos[2].tipo, "error")
        self.assertTrue(dialogos[2].codigo_referencia.startswith("ERR-"))
        self._assert_sin_tecnicismos(dialogos[2].mensaje)
        self.assertEqual(dialogos[3].tipo, "confirm")
        self.assertTrue(res_conf)
        self.assertTrue(res_reint)

    def test_dialogo_renderiza_claro_y_oscuro_si_hay_display(self):
        """Si hay display gráfico disponible, construye realmente los widgets en claro y oscuro."""
        try:
            import tkinter as tk
            from interface.theme_manager import theme_mgr
        except Exception:
            self.skipTest("Tkinter no disponible en este entorno")

        try:
            root = tk.Tk()
            root.withdraw()
        except Exception:
            self.skipTest("Sin display gráfico disponible en este entorno")

        prev_headless = os.environ.pop("VMPOS_HEADLESS_NOTIFICATIONS", None)
        orig_modo = theme_mgr.modo_preferido
        try:
            for modo in ("claro", "oscuro"):
                theme_mgr.modo_preferido = modo
                for tipo in ("success", "warning", "error", "info", "confirm"):
                    dlg = self.notif.DialogoNotificacion(
                        parent=root,
                        tipo=tipo,
                        titulo=f"Prueba {tipo}",
                        mensaje="Mensaje de validación comercial claro.",
                        instruccion="Instrucción de prueba.",
                        codigo_referencia="ERR-20261208-ABC123" if tipo == "error" else "",
                    )
                    # Programar cierre inmediato tras abrirse
                    root.after(25, lambda d=dlg: d.win and d.win.winfo_exists() and d.win.destroy())
                    dlg.mostrar()
        finally:
            theme_mgr.modo_preferido = orig_modo
            if prev_headless is not None:
                os.environ["VMPOS_HEADLESS_NOTIFICATIONS"] = prev_headless
            try:
                root.destroy()
            except Exception:
                pass

    def test_auditoria_ast_todos_modulos_ui_conectados_sin_rutas_en_config(self):
        """
        Verifica mediante análisis AST que:
        - Ningún módulo activo en `interface/` importa `messagebox` directamente de `tkinter`.
        - `interface/configuracion_menu.py` no muestra CONFIG_FILE ni PRINTER_CONFIG_FILE en UI.
        """
        archivos_ui = sorted(glob.glob(os.path.join(ROOT_DIR, "interface", "*.py")))
        self.assertGreaterEqual(len(archivos_ui), 20)

        for ruta in archivos_ui:
            nombre = os.path.basename(ruta)
            if nombre == "notificaciones.py":
                continue
            with open(ruta, "r", encoding="utf-8") as fh:
                codigo = fh.read()
            tree = ast.parse(codigo, filename=ruta)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "tkinter":
                    for alias in node.names:
                        self.assertNotEqual(
                            alias.name,
                            "messagebox",
                            f"{nombre} aún importa `messagebox` directo de tkinter; debe usar `interface.notificaciones`.",
                        )
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotEqual(
                            alias.name,
                            "tkinter.messagebox",
                            f"{nombre} aún importa `tkinter.messagebox` directo.",
                        )

        with open(os.path.join(ROOT_DIR, "interface", "configuracion_menu.py"), "r", encoding="utf-8") as fh:
            cfg_src = fh.read()
        self.assertNotIn("{CONFIG_FILE}", cfg_src)
        self.assertNotIn("{PRINTER_CONFIG_FILE}", cfg_src)


if __name__ == "__main__":
    unittest.main()
