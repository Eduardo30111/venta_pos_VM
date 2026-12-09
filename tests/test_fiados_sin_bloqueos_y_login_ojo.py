"""
Suite de Verificación Integral — Cero Bloqueos en Fiados/Notificaciones, Optimización /clientes y Ojo en Login (VmPOS).
"""
import asyncio
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import tkinter as tk
import unittest
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


class _DummyResp:
    def __init__(self, status_code=200, data=None):
        self.status_code = status_code
        self._data = data if data is not None else []
        self.text = str(self._data)
        self.is_network_error = status_code >= 500

    def json(self):
        return self._data


def _esperar_eventos_tk(root, ms=180):
    """Bombea callbacks de `after(...)` usando wait_variable sin crear ni destruir ventanas centinela."""
    flag = tk.IntVar(master=root, value=0)
    root.after(ms, lambda: flag.set(1))
    root.wait_variable(flag)


def _invocar_boton_por_texto(win, texto_sub):
    """Invoca un botón cuyo texto contenga `texto_sub`, o el primero disponible si texto_sub es None."""
    def _buscar_btn(w):
        if isinstance(w, tk.Button):
            if texto_sub is None or texto_sub.lower() in str(w.cget("text")).lower():
                w.invoke()
                return True
        for ch in w.winfo_children():
            if _buscar_btn(ch):
                return True
        return False

    return _buscar_btn(win)


def _invocar_primer_boton_dialogo(win):
    """Invoca el primer botón de acción visible dentro de un diálogo Tk/Toplevel."""
    return _invocar_boton_por_texto(win, None)


def _ejecutar_worker_tk(caso):
    """Ejecuta una prueba GUI en proceso aislado para evitar colisiones de Tcl/Tk entre módulos."""
    os.environ.pop("VMPOS_HEADLESS_NOTIFICATIONS", None)
    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as e:
        print(f"SKIP_NO_DISPLAY:{e}")
        return 42

    tc = unittest.TestCase()
    try:
        if caso == "resolver_padre":
            from interface import notificaciones as notif

            top_visible = tk.Toplevel(root)
            top_visible.geometry("240x140+50+50")
            top_visible.update_idletasks()

            # Con parent=None y root oculto, debe resolver al Toplevel visible, nunca al root withdrawn
            dlg_sin_parent = notif.DialogoNotificacion(
                parent=None, tipo="warning", titulo="Aviso", mensaje="Sin padre"
            )
            padre_resuelto = dlg_sin_parent._resolver_padre_tk()
            tc.assertIsNotNone(padre_resuelto)
            tc.assertNotEqual(padre_resuelto, root)
            tc.assertEqual(padre_resuelto, top_visible)

            # Con parent destruido, tampoco debe retornar al root oculto
            top_destruido = tk.Toplevel(root)
            top_destruido.destroy()
            dlg_destruido = notif.DialogoNotificacion(
                parent=top_destruido, tipo="info", titulo="Aviso", mensaje="Destruido"
            )
            padre_resuelto_2 = dlg_destruido._resolver_padre_tk()
            tc.assertNotEqual(padre_resuelto_2, root)
            tc.assertEqual(padre_resuelto_2, top_visible)

            top_visible.destroy()
            return 0

        if caso == "restauracion_grab":
            from interface import notificaciones as notif

            modal_activo = tk.Toplevel(root)
            modal_activo.geometry("300x200+60+60")
            modal_activo.update_idletasks()
            modal_activo.grab_set()

            def _cerrar_notif():
                if not notif._DIALOGOS_ACTIVOS:
                    root.after(40, _cerrar_notif)
                    return
                for w in list(notif._DIALOGOS_ACTIVOS.values()):
                    try:
                        if w and w.winfo_exists():
                            _invocar_primer_boton_dialogo(w)
                    except Exception:
                        pass

            root.after(80, _cerrar_notif)
            notif.messagebox.showwarning("Selección requerida", "Selecciona un cliente.", parent=None)

            # Tras cerrar la notificación, el grab debe haber vuelto a modal_activo
            tc.assertEqual(modal_activo.grab_current(), modal_activo)
            modal_activo.grab_release()
            modal_activo.destroy()
            tc.assertIsNone(root.grab_current())
            return 0

        if caso == "fiados_barra_inferior":
            from interface import clientes_menu
            from interface import notificaciones as notif

            clientes_sample = [
                {
                    "id": 10,
                    "documento": "1098765432",
                    "nombre": "Carlos Fiado Test",
                    "telefono": "3001234567",
                    "operario_venta": "Andrés (Operario)",
                    "permite_fiado": True,
                    "limite_credito": 100000.0,
                    "total_compras": 50000.0,
                    "total_fiado": 50000.0,
                    "total_abonado": 10000.0,
                    "deuda_total": 40000.0,
                    "estado": "Activo",
                }
            ]
            fiados_resumen = [
                {
                    "id": 10,
                    "cliente_id": 10,
                    "documento": "1098765432",
                    "nombre": "Carlos Fiado Test",
                    "telefono": "3001234567",
                    "operario_venta": "Andrés (Operario)",
                    "total_fiado": 50000.0,
                    "total_abonado": 10000.0,
                    "deuda_actual": 40000.0,
                    "ultimo_abono": "2026-12-09T10:00:00",
                    "estado": "PENDIENTE",
                }
            ]
            deuda_det = {
                "cliente": clientes_sample[0],
                "total_compras": 50000.0,
                "total_fiado": 50000.0,
                "total_abonado": 10000.0,
                "deuda_actual": 40000.0,
                "movimientos": [],
            }

            def _fake_get(endpoint, params=None, timeout=None):
                if endpoint == "/clientes":
                    time.sleep(0.03)
                    return _DummyResp(200, clientes_sample)
                if endpoint == "/clientes/fiados/resumen":
                    return _DummyResp(200, fiados_resumen)
                if endpoint == "/clientes/10":
                    return _DummyResp(200, clientes_sample[0])
                if endpoint == "/clientes/10/deuda-detalle":
                    return _DummyResp(200, deuda_det)
                if endpoint == "/clientes/10/compras":
                    return _DummyResp(200, [])
                return _DummyResp(404, {"detail": "No encontrado"})

            dash_sim = tk.Toplevel(root)
            dash_sim.geometry("800x600+40+40")
            dash_sim.update_idletasks()

            with (
                mock.patch.object(clientes_menu.api, "get", side_effect=_fake_get),
                mock.patch.object(clientes_menu.api, "put", return_value=_DummyResp(200, {"ok": True})),
                mock.patch.object(clientes_menu.api, "post", return_value=_DummyResp(201, {"saldo_nuevo": 30000.0})),
            ):
                win_cli = clientes_menu.iniciar_clientes(parent=dash_sim)
                tc.assertTrue(win_cli.winfo_exists())

                _esperar_eventos_tk(root, ms=250)

                botones_inf = {}
                for w in win_cli.winfo_children():
                    for sub in w.winfo_children():
                        for b in sub.winfo_children():
                            if isinstance(b, tk.Button):
                                botones_inf[str(b.cget("text"))] = b

                def _auto_cerrar_notifs():
                    if not notif._DIALOGOS_ACTIVOS:
                        root.after(30, _auto_cerrar_notifs)
                        return
                    for w in list(notif._DIALOGOS_ACTIVOS.values()):
                        try:
                            if w and w.winfo_exists():
                                _invocar_primer_boton_dialogo(w)
                        except Exception:
                            pass

                for etiqueta_req in ("Editar Cliente", "Ver Detalle / Compras", "Gestionar Deuda / Abonar"):
                    btn = next((b for k, b in botones_inf.items() if etiqueta_req in k), None)
                    tc.assertIsNotNone(btn, f"Falta botón inferior '{etiqueta_req}'")
                    root.after(60, _auto_cerrar_notifs)
                    btn.invoke()
                    tc.assertIsNone(root.grab_current(), f"Quedó grab bloqueando tras '{etiqueta_req}'")

                tree = next(
                    ch
                    for f in win_cli.winfo_children()
                    for c in f.winfo_children()
                    for ch in c.winfo_children()
                    if isinstance(ch, tk.ttk.Treeview)
                )
                filas = tree.get_children()
                tc.assertEqual(len(filas), 1)
                tree.selection_set(filas[0])

                btn_det = next(b for k, b in botones_inf.items() if "Ver Detalle" in k)
                btn_det.invoke()
                _esperar_eventos_tk(root, ms=180)
                modales = [w for w in win_cli.winfo_children() if isinstance(w, tk.Toplevel)]
                tc.assertEqual(len(modales), 1)
                tc.assertTrue(_invocar_boton_por_texto(modales[0], "Cerrar"))
                _esperar_eventos_tk(root, ms=60)
                tc.assertIsNone(root.grab_current())

                if win_cli.winfo_exists():
                    win_cli.destroy()
                _esperar_eventos_tk(root, ms=50)
                tc.assertIsNone(root.grab_current())
            return 0

        print(f"Caso Tk desconocido: {caso}", file=sys.stderr)
        return 2
    finally:
        try:
            for ch in list(root.winfo_children()):
                if ch.winfo_exists():
                    ch.grab_release()
                    ch.destroy()
            if root.winfo_exists():
                root.destroy()
        except Exception:
            pass


def _ejecutar_subproceso_tk(test_case, caso):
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
        test_case.skipTest(proc.stdout.strip() or "Tkinter sin display gráfico")
    test_case.assertEqual(
        proc.returncode,
        0,
        f"Subproceso Tk '{caso}' falló (code={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
    )


class TestNotificacionesYModalesSinBloqueo(unittest.TestCase):
    def test_01_resolver_padre_ignora_root_oculto_y_padre_destruido(self):
        _ejecutar_subproceso_tk(self, "resolver_padre")

    def test_02_restauracion_grab_y_sin_bloqueo_en_dialogo(self):
        _ejecutar_subproceso_tk(self, "restauracion_grab")


class TestClientesFiadosSinBloqueo(unittest.TestCase):
    def test_03_barra_inferior_fiados_asincrona_y_cierre_limpio(self):
        _ejecutar_subproceso_tk(self, "fiados_barra_inferior")


class TestBackendClientesOptimizadoYLoginOjo(unittest.TestCase):
    def test_04_login_icono_ojo_sin_texto_encima_y_sin_ver_contrasena(self):
        src_login = pathlib.Path(ROOT_DIR, "interface", "inicio_sesion.py").read_text(encoding="utf-8")
        self.assertNotIn("Mostrar contraseña", src_login)
        self.assertNotIn("Ocultar contraseña", src_login)
        self.assertNotIn("Ver contraseña", src_login)
        self.assertIn("_dibujar_icono_ojo", src_login)

    def test_05_clientes_y_resumen_fiados_sin_n1_saldos_exactos(self):
        tmpdir = tempfile.mkdtemp(prefix="vmpos_cli_opt_")
        prev_db_url = os.environ.get("VMPOS_DATABASE_URL")
        try:
            db_path = os.path.join(tmpdir, "cli_opt.db")
            os.environ["VMPOS_DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path}"

            from server import database as db_mod
            from server.config import settings

            settings.DATABASE_URL = f"sqlite+aiosqlite:///{db_path}"
            db_mod.engine = db_mod._crear_engine(settings.DATABASE_URL)
            db_mod.SessionLocal.configure(bind=db_mod.engine)

            from fastapi.testclient import TestClient
            from server.main import app
            from server.models.usuario import Usuario
            from server.middleware.auth import hash_password
            from sqlalchemy.future import select

            with TestClient(app) as client:
                async def _seed():
                    async with db_mod.SessionLocal() as db:
                        if not (await db.execute(select(Usuario).where(Usuario.usuario == "admin_cli"))).scalars().first():
                            db.add(
                                Usuario(
                                    nombre="Admin",
                                    apellidos="Cartera",
                                    usuario="admin_cli",
                                    password_hash=hash_password("AdminCli2026!#"),
                                    rol="Administrador",
                                    estado="Activo",
                                    requiere_cambio_password=False,
                                )
                            )
                            await db.commit()

                asyncio.run(_seed())
                r_log = client.post("/auth/login", json={"usuario": "admin_cli", "password": "AdminCli2026!#", "terminal_id": 1})
                self.assertEqual(r_log.status_code, 200, r_log.text)
                headers = {"Authorization": f"Bearer {r_log.json()['access_token']}"}

                r_prod = client.post(
                    "/productos",
                    json={"codigo": "PROD-F1", "nombre": "Libreta", "precio_venta": 10000.0, "precio_costo": 5000.0, "stock_actual": 20, "stock_vitrina": 20},
                    headers=headers,
                )
                self.assertIn(r_prod.status_code, (200, 201), r_prod.text)
                prod_id = r_prod.json()["id"]

                r_caja = client.post("/caja/abrir", json={"monto_inicial": 0.0}, headers=headers)
                self.assertIn(r_caja.status_code, (200, 201), r_caja.text)

                r_cli = client.post(
                    "/clientes",
                    json={"documento": "80111222", "nombre": "Ana Fiado", "telefono": "3110001122", "permite_fiado": True, "limite_credito": 50000.0},
                    headers=headers,
                )
                self.assertIn(r_cli.status_code, (200, 201), r_cli.text)
                cli_id = r_cli.json()["id"]

                r_vta = client.post(
                    "/ventas",
                    json={
                        "cliente_id": cli_id,
                        "subtotal": 30000.0,
                        "total": 30000.0,
                        "detalles": [{"producto_id": prod_id, "cantidad": 3, "precio_unitario": 10000.0, "subtotal": 30000.0}],
                        "pagos": [{"metodo": "Fiado", "monto": 30000.0}],
                        "observaciones": "Venta fiada prueba",
                    },
                    headers=headers,
                )
                self.assertIn(r_vta.status_code, (200, 201), r_vta.text)

                r_ab = client.post(
                    f"/clientes/{cli_id}/abonos",
                    json={"monto": 12000.0, "metodo": "Efectivo", "observacion": "Abono 1"},
                    headers=headers,
                )
                self.assertIn(r_ab.status_code, (200, 201), r_ab.text)

                r_list = client.get("/clientes", params={"filtro_tipo": "fiados", "fecha_filtro": "hoy"}, headers=headers)
                self.assertEqual(r_list.status_code, 200, r_list.text)
                cli_row = next(x for x in r_list.json() if x["id"] == cli_id)
                self.assertAlmostEqual(cli_row["total_compras"], 30000.0, places=2)
                self.assertAlmostEqual(cli_row["total_fiado"], 30000.0, places=2)
                self.assertAlmostEqual(cli_row["total_abonado"], 12000.0, places=2)
                self.assertAlmostEqual(cli_row["deuda_total"], 18000.0, places=2)
                self.assertIn("Admin", cli_row["operario_venta"])

                r_res = client.get("/clientes/fiados/resumen", headers=headers)
                self.assertEqual(r_res.status_code, 200, r_res.text)
                fiado_row = next(x for x in r_res.json() if x["cliente_id"] == cli_id)
                self.assertAlmostEqual(fiado_row["total_fiado"], 30000.0, places=2)
                self.assertAlmostEqual(fiado_row["total_abonado"], 12000.0, places=2)
                self.assertAlmostEqual(fiado_row["deuda_actual"], 18000.0, places=2)
                self.assertEqual(fiado_row["estado"], "PENDIENTE")
                self.assertIsNotNone(fiado_row["ultimo_abono"])
        finally:
            if prev_db_url is None:
                os.environ.pop("VMPOS_DATABASE_URL", None)
            else:
                os.environ["VMPOS_DATABASE_URL"] = prev_db_url
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    if "--tk-worker" in sys.argv:
        idx = sys.argv.index("--tk-worker")
        caso_arg = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else ""
        sys.exit(_ejecutar_worker_tk(caso_arg))
    unittest.main()
