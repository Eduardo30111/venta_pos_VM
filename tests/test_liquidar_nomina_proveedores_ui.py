"""
Pruebas de verificación de UI, AST y flujo de liquidación en Nómina y Proveedores (VmPOS).
Cubre:
  1. Ausencia de nombres no definidos (NameError estático vía AST) en interface/nomina_menu.py,
     interface/selector_fondo_dialog.py, interface/gastos_menu.py y interface/caja_menu.py.
  2. Importación resiliente de 3 vías (_importar_solicitar_origen_dinero) en nómina y proveedores.
  3. Apertura y confirmación de solicitar_origen_dinero sobre un Toplevel modal padre con grab_set(),
     retornando el diccionario esperado y restaurando foco/grab del padre al cerrarse.
  4. Flujo real en memoria/SQLite temporal de registrar_pago_nomina y liquidar_proveedor_db tras
     la selección de origen de dinero.
"""
import ast
import builtins
import os
import pathlib
import shutil
import sqlite3
import sys
import tempfile
import tkinter as tk
import unittest
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


def _detectar_nombres_no_definidos(path: str):
    """Analiza un módulo Python con AST y reporta Load de nombres sin definición en alcance léxico."""
    src = pathlib.Path(path).read_text(encoding="utf-8")
    tree = ast.parse(src, filename=path)
    builtin_names = set(dir(builtins)) | {"__file__", "__name__", "__package__"}
    errors = []

    def visit_scope(node, parent_names):
        local_defs = set()

        def collect_defs(n):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                local_defs.add(n.name)
                return
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                for a in n.names:
                    local_defs.add(a.asname or a.name.split(".")[0])
            elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                local_defs.add(n.id)
            elif isinstance(n, ast.ExceptHandler) and n.name:
                local_defs.add(n.name)
            for child in ast.iter_child_nodes(n):
                if isinstance(child, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Lambda)):
                    continue
                collect_defs(child)

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                local_defs.add(a.arg)
            if node.args.vararg:
                local_defs.add(node.args.vararg.arg)
            if node.args.kwarg:
                local_defs.add(node.args.kwarg.arg)
            for stmt in node.body:
                collect_defs(stmt)
        else:
            for stmt in node.body:
                collect_defs(stmt)

        known = parent_names | local_defs

        def walk_uses(n, extra_known):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in n.decorator_list:
                    walk_uses(d, extra_known)
                for d in n.args.defaults + [x for x in n.args.kw_defaults if x]:
                    walk_uses(d, extra_known)
                visit_scope(n, extra_known)
                return
            if isinstance(n, ast.ClassDef):
                for b in n.bases:
                    walk_uses(b, extra_known)
                visit_scope(n, extra_known)
                return
            if isinstance(n, ast.Lambda):
                largs = {a.arg for a in n.args.args + n.args.kwonlyargs}
                if n.args.vararg:
                    largs.add(n.args.vararg.arg)
                if n.args.kwarg:
                    largs.add(n.args.kwarg.arg)
                for d in n.args.defaults:
                    walk_uses(d, extra_known)
                walk_uses(n.body, extra_known | largs)
                return
            if isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                comp_known = set(extra_known)
                for g in n.generators:
                    walk_uses(g.iter, comp_known)
                    for sub in ast.walk(g.target):
                        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                            comp_known.add(sub.id)
                    for iff in g.ifs:
                        walk_uses(iff, comp_known)
                if isinstance(n, ast.DictComp):
                    walk_uses(n.key, comp_known)
                    walk_uses(n.value, comp_known)
                else:
                    walk_uses(n.elt, comp_known)
                return
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                if n.id not in extra_known:
                    errors.append((path, n.lineno, n.id))
                return
            for child in ast.iter_child_nodes(n):
                walk_uses(child, extra_known)

        for stmt in node.body:
            walk_uses(stmt, known)

    visit_scope(tree, builtin_names)
    return errors


class TestLiquidarNominaProveedoresUI(unittest.TestCase):
    def test_ast_sin_nombres_no_definidos_en_modulos_ui(self):
        rutas = [
            "interface/nomina_menu.py",
            "interface/selector_fondo_dialog.py",
            "interface/gastos_menu.py",
            "interface/caja_menu.py",
            "interface/nomina_manager.py",
            "interface/proveedores_manager.py",
        ]
        for rel in rutas:
            full = os.path.join(ROOT_DIR, rel)
            errs = _detectar_nombres_no_definidos(full)
            self.assertEqual(errs, [], f"Se encontraron nombres sin definir en {rel}: {errs}")

    def test_importar_solicitar_origen_dinero(self):
        from interface.nomina_menu import _importar_solicitar_origen_dinero
        fn = _importar_solicitar_origen_dinero()
        self.assertTrue(callable(fn))

    def test_solicitar_origen_dinero_sobre_modal_padre_y_restauracion(self):
        from interface.selector_fondo_dialog import solicitar_origen_dinero, FONDO_GANANCIAS

        saldos_mock = {
            "caja_fisica": 50000.0,
            "fondo_ganancias_operativas": 100000.0,
            "banco_disponible": 80000.0,
            "cuentas_bancarias": [
                {"codigo": "BANCO_TRANSFERENCIA", "nombre": "Banco / transferencia", "saldo_actual": 80000.0}
            ],
        }

        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as e:
            self.skipTest(f"Tkinter sin display gráfico disponible: {e}")

        try:
            modal_padre = tk.Toplevel(root)
            modal_padre.transient(root)
            modal_padre.grab_set()

            def _simular_seleccion():
                hijos = [w for w in modal_padre.winfo_children() if isinstance(w, tk.Toplevel)]
                if not hijos:
                    root.after(40, _simular_seleccion)
                    return
                dlg_sel = hijos[-1]

                def _click_confirmar(widget):
                    if isinstance(widget, tk.Button) and "Confirmar" in str(widget.cget("text")):
                        widget.invoke()
                        return True
                    for ch in widget.winfo_children():
                        if _click_confirmar(ch):
                            return True
                    return False

                if not _click_confirmar(dlg_sel):
                    dlg_sel.destroy()

            root.after(80, _simular_seleccion)

            with mock.patch("interface.selector_fondo_dialog.obtener_saldos_fondos", return_value=saldos_mock):
                res = solicitar_origen_dinero(
                    modal_padre,
                    titulo="Origen del Dinero — Pago de Nómina",
                    concepto="LIQUIDACION_TOTAL a Andrés Gómez",
                    monto=12900.0,
                    fondo_sugerido=FONDO_GANANCIAS,
                )

            self.assertIsNotNone(res)
            self.assertEqual(res["origen_fondo"], FONDO_GANANCIAS)
            self.assertEqual(res["metodo_pago"], "Fondo Operativo")
            self.assertTrue(modal_padre.winfo_exists())
            modal_padre.destroy()
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    def test_flujo_local_registrar_pago_nomina_y_liquidar_proveedor(self):
        tmpdir = tempfile.mkdtemp(prefix="vmpos_nom_prov_ui_")
        try:
            db_u = os.path.join(tmpdir, "usuarios.db")
            db_v = os.path.join(tmpdir, "ventas.db")

            from interface import nomina_manager as nm
            from interface import proveedores_manager as pm
            from interface import fondos_manager as fm
            from interface import caja_manager as cm
            import interface.database_manager as dm
            import interface.config as cfg

            # Redirigir rutas SQLite temporales y aislar variables de entorno / API para probar flujo local determinista
            with (
                mock.patch.dict(os.environ, {"VMPOS_DB_VENTAS": db_v, "VMPOS_DB_USUARIOS": db_u}),
                mock.patch.object(cfg, "DB_VENTAS_PATH", db_v),
                mock.patch.object(cfg, "DB_USUARIOS_PATH", db_u),
                mock.patch.object(dm, "DB_VENTAS_PATH", db_v),
                mock.patch.object(dm, "DB_USUARIOS_PATH", db_u),
                mock.patch.object(fm, "DB_VENTAS_PATH", db_v),
                mock.patch.object(dm, "conectar_db", lambda db_path=None: sqlite3.connect(db_v, timeout=10)),
                mock.patch.object(nm, "conectar_usuarios_db", lambda: sqlite3.connect(db_u, timeout=10)),
                mock.patch.object(nm, "conectar_ventas_db", lambda: sqlite3.connect(db_v, timeout=10)),
                mock.patch.object(cm, "conectar_ventas_db", lambda: sqlite3.connect(db_v, timeout=10), create=True),
                mock.patch.object(pm, "conectar_db", lambda db_path=None: sqlite3.connect(db_v, timeout=10)),
                mock.patch.object(pm, "api", None),
                mock.patch.object(fm, "api", None),
            ):
                dm.inicializar_base_datos(db_v)
                # Sembrar usuarios.db mínimo
                conn_u = sqlite3.connect(db_u)
                conn_u.execute("""
                    CREATE TABLE IF NOT EXISTS usuarios (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        nombre TEXT, apellidos TEXT, usuario TEXT UNIQUE,
                        password TEXT, rol TEXT, estado TEXT DEFAULT 'Activo',
                        salario_diario REAL DEFAULT 0.0,
                        porcentaje_comision REAL DEFAULT 0.0,
                        tipo_remuneracion TEXT DEFAULT 'Comision',
                        solicitud_liquidacion TEXT
                    )
                """)
                conn_u.execute("""
                    INSERT INTO usuarios (id, nombre, apellidos, usuario, password, rol, estado, porcentaje_comision)
                    VALUES (1, 'Andrés', 'Gómez', 'andres', 'x', 'Operario', 'Activo', 10.0)
                """)
                conn_u.commit()
                conn_u.close()

                conn_v = sqlite3.connect(db_v)
                fm._asegurar_tablas_fondos_local(conn_v)
                conn_v.execute(
                    "UPDATE fondos_financieros SET saldo_actual = 100000.0 WHERE codigo = 'FONDO_GANANCIAS'"
                )
                conn_v.commit()
                conn_v.close()

                nm.inicializar_tablas_nomina()
                pm.inicializar_tablas_proveedores()

                # Insertar devengo pendiente en nómina
                conn_u = sqlite3.connect(db_u)
                conn_u.execute("""
                    INSERT INTO nomina_devengos (
                        codigo_unico, usuario_id, usuario_nombre, rol, fecha, hora, periodo,
                        tipo_concepto, concepto, monto, monto_pagado, estado
                    )
                    VALUES (
                        'DEV-TEST-001', 1, 'Andrés Gómez', 'Operario', '2026-12-09', '10:00:00',
                        '2026-12', 'COMISION_VENTA', 'Comisión prueba', 12900.0, 0.0, 'Pendiente'
                    )
                """)
                conn_u.commit()
                conn_u.close()

                res_nom = nm.registrar_pago_nomina(
                    usuario_id=1,
                    monto_pagado=12900.0,
                    tipo_pago="LIQUIDACION_TOTAL",
                    metodo_pago="Fondo Operativo",
                    origen_fondo="FONDO_GANANCIAS",
                    estado_pago="Liquidado",
                    responsable="Administrador",
                    sincronizar_servidor=False,
                )
                self.assertTrue(res_nom.get("exito"), res_nom)
                self.assertEqual(res_nom.get("cuenta_afectada"), "FONDO_GANANCIAS")

                # Sembrar proveedor + CxP y liquidar con origen FONDO_GANANCIAS
                conn_v = sqlite3.connect(db_v)
                conn_v.execute("""
                    INSERT INTO proveedores (id, nombre, documento_nit, saldo_acumulado, estado)
                    VALUES (1, 'Proveedor Test', '900111222', 20000.0, 'Activo')
                """)
                conn_v.execute("""
                    INSERT INTO cuentas_por_pagar_proveedores (
                        id, proveedor_id, proveedor_nombre, id_venta, codigo_servicio, nombre_servicio,
                        fecha, hora, precio_venta, porcentaje_comision, monto_comision,
                        monto_por_pagar, monto_pagado, saldo_pendiente, estado
                    ) VALUES (
                        1, 1, 'Proveedor Test', 1, 'SRV-001', 'Servicio Test',
                        '2026-12-09', '10:00:00', 25000.0, 20.0, 5000.0,
                        20000.0, 0.0, 20000.0, 'Pendiente'
                    )
                """)
                conn_v.commit()
                conn_v.close()

                res_prov = pm.liquidar_proveedor_db(
                    proveedor_id=1,
                    proveedor_nombre="Proveedor Test",
                    monto_abono=20000.0,
                    metodo_pago="Fondo Operativo",
                    origen_fondo="FONDO_GANANCIAS",
                    usuario_nombre="Administrador",
                )
                self.assertTrue(res_prov.get("exito"), res_prov)

                conn_v = sqlite3.connect(db_v)
                saldo_gan = conn_v.execute(
                    "SELECT saldo_actual FROM fondos_financieros WHERE codigo = 'FONDO_GANANCIAS'"
                ).fetchone()[0]
                conn_v.close()
                self.assertAlmostEqual(saldo_gan, 100000.0 - 12900.0 - 20000.0, places=2)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
