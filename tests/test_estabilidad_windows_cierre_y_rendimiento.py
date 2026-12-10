"""
Suite de Pruebas Integrales — Estabilidad, Cierre Seguro, Cero Fugas,
Watchdog UI y Empaquetado v4.1.13 (Windows / macOS) para VmPOS.
"""

import ast
import asyncio
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


def _ejecutar_tk_worker(caso):
    """Ejecuta pruebas Tkinter en un subproceso limpio para evitar colisiones Tcl/Tk multi-suite."""
    os.environ["VMPOS_TEST_MODE"] = "1"
    os.environ.pop("VMPOS_HEADLESS_NOTIFICATIONS", None)
    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as e:
        print(f"SKIP_NO_DISPLAY:{e}")
        return 42

    tc = unittest.TestCase()
    try:
        if caso == "cancelar_timers_aislados":
            from interface.session_manager import session_mgr

            win_a = tk.Toplevel(root)
            win_b = tk.Toplevel(root)
            llamadas_b = [0]

            t_a = win_a.after(500, lambda: None)
            t_b = win_b.after(120, lambda: llamadas_b.__setitem__(0, llamadas_b[0] + 1))
            session_mgr.registrar_timer(win_a, t_a)
            session_mgr.registrar_timer(win_b, t_b)

            # Cancelar solo timers de win_a NO debe cancelar win_b
            session_mgr.cancelar_timers(win_a)
            tc.assertIn(id(win_b), session_mgr._timers)

            # Esperar a que t_b dispare normalmente
            flag = tk.IntVar(master=root, value=0)
            root.after(220, lambda: flag.set(1))
            root.wait_variable(flag)
            tc.assertGreaterEqual(llamadas_b[0], 1, "cancelar_timers(win_a) mató el timer de win_b")

            # Verificar poda cuando un widget es destruido
            win_a.destroy()
            session_mgr.registrar_timer(win_b, win_b.after(500, lambda: None))
            tc.assertNotIn(id(win_a), session_mgr._timers)
            session_mgr.cancelar_timers(win_b)
            win_b.destroy()
            return 0

        if caso == "watchdog_y_dispatcher":
            from interface.diagnostico_estabilidad import (
                WatchdogUI,
                UIQueueDispatcher,
                monitor_estabilidad,
            )

            top = tk.Toplevel(root)
            dispatcher = UIQueueDispatcher(top, intervalo_ms=20)
            aplicado = []
            flag = tk.IntVar(master=root, value=0)

            def _worker():
                dispatcher.publicar(lambda: (aplicado.append("ok"), flag.set(1)))

            threading.Thread(target=_worker, daemon=True).start()
            root.after(1500, lambda: flag.set(-1))
            root.wait_variable(flag)
            tc.assertEqual(aplicado, ["ok"])
            dispatcher.detener()

            # Simular bloqueo UI en WatchdogUI: sin bombear eventos durante >1.0s con umbral 1.0s
            wd = WatchdogUI(intervalo_latido_ms=300, umbral_bloqueo_seg=1.0, cooldown_log_seg=1.0)
            monitor_estabilidad.registrar_modulo_activo("PruebaWatchdog")
            ruta_log = monitor_estabilidad.ruta_log
            wd.iniciar(top)
            detectado = False
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                time.sleep(0.25)
                if os.path.exists(ruta_log):
                    contenido = pathlib.Path(ruta_log).read_text(encoding="utf-8", errors="replace")
                    if "BLOQUEO_UI_DETECTADO" in contenido and "PruebaWatchdog" in contenido:
                        detectado = True
                        break
            wd.detener()

            tc.assertTrue(os.path.exists(ruta_log), f"Falta {ruta_log}")
            contenido = pathlib.Path(ruta_log).read_text(encoding="utf-8", errors="replace")
            tc.assertTrue(detectado, f"No se detectó BLOQUEO_UI_DETECTADO a tiempo en {ruta_log}:\n{contenido}")
            tc.assertIn("BLOQUEO_UI_DETECTADO", contenido)
            tc.assertIn("PruebaWatchdog", contenido)
            top.destroy()
            return 0

        if caso == "dashboard_estres_focus_y_cierre":
            from interface.menu_inicio import VmPOSDashboard
            from interface.business_manager import business_mgr
            from interface.session_manager import session_mgr

            class _FakeResp:
                status_code = 200

                def __init__(self, data=None):
                    self._data = data or {}
                    self.text = ""

                def json(self):
                    return self._data

            dash = None
            with (
                mock.patch("client.api_client.api.get", return_value=_FakeResp({"items": []})),
                mock.patch("client.api_client.api.post", return_value=_FakeResp({})),
                mock.patch("client.api_client.api.logout", return_value=None),
                mock.patch("interface.network_manager.detener_servidor_segundo_plano", return_value=True) as mock_stop_srv,
            ):
                dash = VmPOSDashboard(
                    usuario="admin_estres",
                    datos_usuario={"id": 1, "usuario": "admin_estres", "rol": "Administrador"},
                    parent=root,
                )
                dash.withdraw()
                listeners_antes = len(business_mgr._listeners)

                # Simular 30 cambios de foco (<FocusIn>) y forzar refreshes sin multiplicar loops
                dash._ultimo_focus_ts = 0.0
                for idx in range(30):
                    dash._ultimo_focus_ts = 0.0
                    dash._on_focus_in(type("Ev", (), {"widget": dash})())
                    if idx < 3:
                        dash._toggle_tema()

                tc.assertLessEqual(
                    len(dash._dash_timers),
                    10,
                    f"Se multiplicaron los timers del Dashboard: {dash._dash_timers}",
                )

                # Verificar que Cerrar Sesión limpie listener de business_mgr (sin fuga en logout/login)
                dash._limpiar_recursos_dashboard()
                session_mgr.cerrar_sesion(root_window=dash, lanzar_login=True, login_window=root)
                tc.assertLess(len(business_mgr._listeners), listeners_antes)

                # Abrir segunda sesión y cerrar definitivamente (lanzar_login=False)
                dash2 = VmPOSDashboard(
                    usuario="admin_estres",
                    datos_usuario={"id": 1, "usuario": "admin_estres", "rol": "Administrador"},
                    parent=root,
                )
                dash2.withdraw()
                dash2._limpiar_recursos_dashboard()
                session_mgr.cerrar_sesion(root_window=dash2, lanzar_login=False, login_window=root)
                tc.assertGreaterEqual(mock_stop_srv.call_count, 1)
            return 0

        return 2
    finally:
        try:
            if root.winfo_exists():
                for ch in list(root.winfo_children()):
                    try:
                        if ch.winfo_exists():
                            ch.grab_release()
                            ch.destroy()
                    except Exception:
                        pass
                root.destroy()
        except Exception:
            pass


def _correr_worker(tc, caso):
    env = os.environ.copy()
    env.pop("VMPOS_HEADLESS_NOTIFICATIONS", None)
    proc = subprocess.run(
        [sys.executable, os.path.abspath(__file__), "--tk-worker", caso],
        capture_output=True,
        text=True,
        timeout=25,
        env=env,
    )
    if proc.returncode == 42:
        tc.skipTest(proc.stdout.strip() or "Sin display gráfico")
    tc.assertEqual(
        proc.returncode,
        0,
        f"Worker '{caso}' falló (code={proc.returncode})\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
    )


class TestEstabilidadCierreYRendimiento(unittest.TestCase):
    def test_01_diagnostico_monitor_redaccion_y_watchdog(self):
        from interface.diagnostico_estabilidad import redactar_sensible, monitor_estabilidad

        raw = "Bearer abc.def.ghi password='MiClave123!' token=XYZ_999 pin=4321 $2b$12$abcdefghijklmnopqrstuv /Users/eduardosanchez/file"
        red = redactar_sensible(raw)
        self.assertNotIn("MiClave123!", red)
        self.assertNotIn("abc.def.ghi", red)
        self.assertNotIn("XYZ_999", red)
        self.assertNotIn("4321", red)
        self.assertNotIn("$2b$12$abcdefghijklmnopqrstuv", red)
        self.assertNotIn("eduardosanchez", red)

        monitor_estabilidad.registrar_modulo_activo("Contabilidad")
        op_id = monitor_estabilidad.iniciar_operacion("Contabilidad", "cierre_test", detalle="pin=9999")
        snap = monitor_estabilidad.capturar_estado_diagnostico(motivo="PRUEBA_UNIT", loggear=True)
        monitor_estabilidad.finalizar_operacion(op_id, ok=True)

        self.assertEqual(snap["modulo_activo"], "Contabilidad")
        self.assertGreaterEqual(snap["metricas"]["hilos_activos"], 1)
        self.assertTrue(len(snap["operaciones_en_curso"]) >= 1)
        self.assertTrue(any(o["operacion"] == "cierre_test" for o in snap["operaciones_en_curso"]))

        _correr_worker(self, "watchdog_y_dispatcher")

    def test_02_session_manager_timers_y_cierre_sin_huerfanos(self):
        _correr_worker(self, "cancelar_timers_aislados")

        from interface.session_manager import session_mgr
        from interface.sync_manager import sync_mgr

        # Operación crítica protege contra cierres prematuros
        session_mgr.registrar_operacion_critica("venta_test_critica")
        self.assertTrue(session_mgr.hay_operaciones_criticas_activas())
        session_mgr.finalizar_operacion_critica("venta_test_critica")
        self.assertFalse(session_mgr.hay_operaciones_criticas_activas())

        # Subproceso hijo real + demonio sync deben terminar limpios al cerrar sesión definitiva
        proc_dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        session_mgr.registrar_subproceso(proc_dummy, nombre="DummyTest")
        sync_mgr.iniciar_demonio_sincronizacion(intervalo_segundos=30)
        self.assertTrue(sync_mgr._daemon_thread is not None and sync_mgr._daemon_thread.is_alive())

        with (
            mock.patch("client.api_client.api.logout", return_value=None),
            mock.patch("interface.network_manager.detener_servidor_segundo_plano", return_value=True) as mock_det_srv,
        ):
            session_mgr.cerrar_sesion(root_window=None, lanzar_login=False, login_window=None)

        self.assertIsNotNone(proc_dummy.poll(), "El subproceso hijo quedó huérfano tras cerrar_sesion")
        self.assertIsNone(sync_mgr._daemon_thread)
        self.assertFalse(sync_mgr._daemon_iniciado)
        self.assertGreaterEqual(mock_det_srv.call_count, 1)

    def test_03_auditoria_ast_sin_bind_all_create_no_window_y_lambda_exc(self):
        # 1. ventas_menu.py no debe usar bind_all('<Key>')
        src_ventas = pathlib.Path(ROOT_DIR, "interface", "ventas_menu.py").read_text(encoding="utf-8")
        tree_v = ast.parse(src_ventas)
        llamadas_bind_all = [
            node.lineno
            for node in ast.walk(tree_v)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "bind_all"
        ]
        self.assertEqual(llamadas_bind_all, [], f"ventas_menu.py aún tiene bind_all en líneas: {llamadas_bind_all}")

        # 2. network_manager.py no debe llamar ipconfig con shell=True
        src_net = pathlib.Path(ROOT_DIR, "interface", "network_manager.py").read_text(encoding="utf-8")
        self.assertNotIn('subprocess.check_output("ipconfig"', src_net)
        self.assertIn("CREATE_NO_WINDOW", src_net)

        # 3. receipt_manager.py, pantalla_carga.py y menu_inicio.py deben proteger subprocesos en Windows
        for rel in ("interface/receipt_manager.py", "interface/pantalla_carga.py", "interface/menu_inicio.py"):
            txt = pathlib.Path(ROOT_DIR, rel).read_text(encoding="utf-8")
            self.assertIn("0x08000000", txt, f"{rel} no contiene creationflags=0x08000000")

        # 4. theme_manager.py debe cerrar winreg.OpenKey mediante with
        src_theme = pathlib.Path(ROOT_DIR, "interface", "theme_manager.py").read_text(encoding="utf-8")
        self.assertIn("with winreg.OpenKey(", src_theme)

        # 5. Lambdas de excepción en hilos en ventas_menu y clientes_menu deben capturar valor por defecto
        src_cli = pathlib.Path(ROOT_DIR, "interface", "clientes_menu.py").read_text(encoding="utf-8")
        self.assertIn("lambda _e=exc_ab:", src_cli)
        self.assertIn("lambda _e=exc_w:", src_ventas)
        self.assertIn("lambda _e=exc_b:", src_ventas)
        self.assertNotIn("lambda: _finalizar_abono_ui(None, exc_ab)", src_cli)
        self.assertNotIn("lambda: _finalizar_orden(None, exc_w)", src_ventas)
        self.assertNotIn("lambda: _finalizar_en_ui(None, exc_b)", src_ventas)

    def test_04_caches_red_api_lazy_lock_y_backup_conciliacion(self):
        from interface import network_manager as nm
        from client.api_client import APIClient
        from server.async_lock import LazyAsyncLock
        from server.services.fondos_service import FondosService

        # Caché 60s de obtener_ips_locales evita llamadas repetidas al SO
        with nm._LOCK_CACHE_IPS:
            nm._CACHE_IPS_LOCALES["ts"] = 0.0
            nm._CACHE_IPS_LOCALES["ips"] = []
        ips1 = nm.obtener_ips_locales()
        self.assertTrue(len(ips1) >= 1)
        with mock.patch("socket.socket", side_effect=AssertionError("No debió abrir socket con caché caliente")):
            ips2 = nm.obtener_ips_locales()
        self.assertEqual(ips1, ips2)

        # Caché TTL 2.5s de api.esta_disponible() cuando es True o False
        cli = APIClient()
        with mock.patch.object(cli, "_get_http_client") as mock_hc:
            mock_hc.return_value.get.return_value = mock.Mock(
                status_code=200,
                json=lambda: {"status": "ok", "database": "connected"},
            )
            self.assertTrue(cli.esta_disponible(forzar=True))
            calls_1 = mock_hc.return_value.get.call_count
            self.assertTrue(cli.esta_disponible(forzar=False))
            self.assertEqual(mock_hc.return_value.get.call_count, calls_1, "No usó caché TTL cuando servidor estaba activo")
        cli.cerrar()

        # LazyAsyncLock poda loops cerrados
        lock_mgr = LazyAsyncLock()
        loop1 = asyncio.new_event_loop()
        loop2 = asyncio.new_event_loop()
        try:
            async def _acq():
                async with lock_mgr:
                    return True
            self.assertTrue(loop1.run_until_complete(_acq()))
        finally:
            loop1.close()
        try:
            async def _acq2():
                async with lock_mgr:
                    return True
            self.assertTrue(loop2.run_until_complete(_acq2()))
            self.assertNotIn(id(loop1), lock_mgr._locks)
            self.assertIn(id(loop2), lock_mgr._locks)
        finally:
            loop2.close()

        # _respaldar_bd_conciliacion cierra descriptores limpiamente
        bk_dir = FondosService._respaldar_bd_conciliacion()
        self.assertTrue(os.path.isdir(bk_dir))
        shutil.rmtree(bk_dir, ignore_errors=True)

    def test_05_dashboard_estres_focus_y_cierre_limpio(self):
        _correr_worker(self, "dashboard_estres_focus_y_cierre")

    def test_06_version_4113_sincronizada_en_codigo_y_empaquetado(self):
        from server.config import settings

        self.assertEqual(settings.APP_VERSION, "4.1.13")
        for rel in (
            "packaging/installer_windows.iss",
            "packaging/build_windows.py",
            ".github/workflows/build_installers.yml",
            "server/main.py",
            "interface/inicio_sesion.py",
            "interface/configuracion_menu.py",
        ):
            txt = pathlib.Path(ROOT_DIR, rel).read_text(encoding="utf-8")
            self.assertIn("4.1.13", txt, f"{rel} no contiene la versión 4.1.13")


if __name__ == "__main__":
    if "--tk-worker" in sys.argv:
        idx = sys.argv.index("--tk-worker")
        caso_arg = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else ""
        sys.exit(_ejecutar_tk_worker(caso_arg))
    unittest.main()
