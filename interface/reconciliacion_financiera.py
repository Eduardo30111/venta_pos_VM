#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Herramienta Segura de Auditoría y Reconciliación Financiera — VmPOS
-------------------------------------------------------------------
Detecta y repara de manera no destructiva, idempotente y auditable:
1. Pagos de nómina históricos sin vínculo en gastos / movimientos_financieros / movimientos_caja.
2. Pagos a proveedores sin movimiento financiero asociado.
3. Gastos pagados sin movimiento financiero asociado.
4. Egresos en movimientos_financieros (GASTO_PAGADO) sin gasto de origen.
5. Posibles registros duplicados (solo reporte para revisión; nunca borra historial).

Reglas innegociables:
- Respaldo automático verificable ANTES de escribir un solo byte.
- Nunca borra ni altera montos ni fechas históricas.
- Claves de idempotencia deterministas (RECON-...) para impedir duplicaciones.
- Auditoría completa en `auditoria_reconciliacion_financiera`.
"""

import os
import json
import shutil
import sqlite3
from datetime import datetime
from typing import Dict, Any, List, Optional

try:
    from interface.config import DATABASE_DIR, DB_VENTAS_PATH, DB_USUARIOS_PATH
    from interface.database_manager import conectar_db, inicializar_base_datos
    from interface.usuarios_db import conectar_usuarios_db, obtener_usuario_por_credenciales
except ImportError:
    from config import DATABASE_DIR, DB_VENTAS_PATH, DB_USUARIOS_PATH
    from database_manager import conectar_db, inicializar_base_datos
    from usuarios_db import conectar_usuarios_db, obtener_usuario_por_credenciales


def _crear_respaldo_verificado() -> str:
    """Crea copia de seguridad verificable de las bases SQLite activas antes de cualquier reparación."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    bk_dir = os.path.join(base_dir, "backups", f"reconciliacion_{ts}")
    os.makedirs(bk_dir, exist_ok=True)

    rutas = [
        os.environ.get("VMPOS_DB_VENTAS") or DB_VENTAS_PATH,
        os.environ.get("VMPOS_DB_USUARIOS") or DB_USUARIOS_PATH,
        os.path.join(DATABASE_DIR, "vmpos_server.db"),
    ]
    copiados = []
    for r in rutas:
        if r and os.path.isfile(r):
            dest = os.path.join(bk_dir, os.path.basename(r))
            shutil.copy2(r, dest)
            if os.path.isfile(dest) and os.path.getsize(dest) == os.path.getsize(r):
                copiados.append(os.path.basename(r))

    with open(os.path.join(bk_dir, "manifest_reconciliacion.json"), "w", encoding="utf-8") as fp:
        json.dump(
            {"fecha": datetime.now().isoformat(), "archivos_respaldados": copiados},
            fp,
            indent=2,
            ensure_ascii=False,
        )
    return bk_dir


def _validar_admin(password_admin: str) -> tuple:
    """Valida que la contraseña corresponda a un Administrador activo en usuarios.db."""
    if not password_admin or not str(password_admin).strip():
        return False, "Debe ingresar la contraseña de un Administrador."
    conn_u = conectar_usuarios_db()
    if not conn_u:
        return False, "No se pudo conectar a usuarios.db para verificar credenciales."
    try:
        conn_u.row_factory = sqlite3.Row
        cur = conn_u.cursor()
        cur.execute("SELECT usuario FROM usuarios WHERE LOWER(rol) = 'administrador' AND COALESCE(estado, 'Activo') = 'Activo'")
        admins = [r["usuario"] for r in cur.fetchall()]
    finally:
        conn_u.close()

    for adm_user in admins:
        u_ok = obtener_usuario_por_credenciales(adm_user, str(password_admin).strip())
        if u_ok:
            return True, f"{u_ok.get('nombre') or ''} {u_ok.get('apellidos') or ''}".strip() or adm_user
    return False, "Acceso denegado: la contraseña de Administrador ingresada es incorrecta."


def _asegurar_tabla_auditoria(conn: sqlite3.Connection):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS auditoria_reconciliacion_financiera (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fecha_ejecucion TEXT NOT NULL,
            usuario TEXT NOT NULL,
            motivo TEXT NOT NULL,
            tipo_hallazgo TEXT NOT NULL,
            modulo_origen TEXT NOT NULL,
            referencia_origen TEXT,
            monto REAL DEFAULT 0.0,
            accion_tomada TEXT NOT NULL,
            backup_path TEXT,
            detalles_json TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)


def analizar_inconsistencias_financieras(
    conn_ventas: Optional[sqlite3.Connection] = None,
    conn_usuarios: Optional[sqlite3.Connection] = None,
) -> Dict[str, Any]:
    """
    Auditoría 100% SOLO LECTURA de inconsistencias entre Nómina, Proveedores, Gastos,
    Movimientos Financieros y Caja. No modifica ningún registro.
    """
    cerrar_v = conn_ventas is None
    cerrar_u = conn_usuarios is None
    if conn_ventas is None:
        conn_ventas = conectar_db()
    if conn_usuarios is None:
        conn_usuarios = conectar_usuarios_db()

    hallazgos: List[Dict[str, Any]] = []
    resumen = {
        "nomina_sin_gasto": 0,
        "nomina_sin_mf": 0,
        "nomina_efectivo_sin_caja": 0,
        "proveedor_sin_mf": 0,
        "gasto_pagado_sin_mf": 0,
        "mf_gasto_sin_origen": 0,
        "duplicados_detectados": 0,
    }

    if not conn_ventas:
        return {"ok": False, "mensaje": "No se pudo conectar a ventas.db", "hallazgos": [], "resumen": resumen}

    try:
        conn_ventas.row_factory = sqlite3.Row
        cur_v = conn_ventas.cursor()

        # Cargar tablas existentes en ventas.db
        cur_v.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tablas_v = {r[0] for r in cur_v.fetchall()}

        # Indexar gastos y movimientos financieros existentes
        gastos_by_comp = set()
        gastos_by_id = set()
        gastos_rows = []
        if "gastos" in tablas_v:
            cur_v.execute("SELECT * FROM gastos WHERE COALESCE(estado, 'Pagado') != 'Anulado'")
            gastos_rows = [dict(r) for r in cur_v.fetchall()]
            for g in gastos_rows:
                gid = g.get("id_gasto") or g.get("id")
                if gid is not None:
                    gastos_by_id.add(str(gid))
                comp = str(g.get("comprobante") or "").strip()
                if comp:
                    gastos_by_comp.add(comp)

        mf_by_ref = set()
        mf_rows = []
        if "movimientos_financieros" in tablas_v:
            cur_v.execute("SELECT * FROM movimientos_financieros WHERE COALESCE(estado, 'Activo') != 'Anulado'")
            mf_rows = [dict(r) for r in cur_v.fetchall()]
            for mf in mf_rows:
                ref = str(mf.get("referencia_origen") or "").strip()
                if ref:
                    mf_by_ref.add(ref)

        mc_by_ref = set()
        if "movimientos_caja" in tablas_v:
            cur_v.execute("SELECT referencia_id FROM movimientos_caja WHERE referencia_id IS NOT NULL")
            for r in cur_v.fetchall():
                ref_c = str(r[0] or "").strip()
                if ref_c:
                    mc_by_ref.add(ref_c)

        # 1. Auditar pagos de nómina en usuarios.db (nomina_pagos)
        if conn_usuarios:
            conn_usuarios.row_factory = sqlite3.Row
            cur_u = conn_usuarios.cursor()
            cur_u.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='nomina_pagos'")
            if cur_u.fetchone():
                cur_u.execute("SELECT * FROM nomina_pagos WHERE COALESCE(estado, 'Completado') != 'Anulado' ORDER BY fecha_pago DESC, id DESC")
                for np_row in cur_u.fetchall():
                    np = dict(np_row)
                    cod = str(np.get("codigo_pago") or f"PAG-NOM-{np['id']}").strip()
                    monto = float(np.get("monto_pagado") or 0.0)
                    f_p = str(np.get("fecha_pago") or "")[:10]
                    met = str(np.get("metodo_pago") or "Efectivo")
                    emp = str(np.get("usuario_nombre") or f"Empleado #{np.get('usuario_id')}")
                    if monto <= 0:
                        continue

                    if cod not in gastos_by_comp and not np.get("gasto_id"):
                        resumen["nomina_sin_gasto"] += 1
                        hallazgos.append({
                            "tipo": "NOMINA_SIN_GASTO",
                            "reparable": True,
                            "modulo": "NOMINA",
                            "referencia": cod,
                            "fecha": f_p,
                            "tercero": emp,
                            "monto": monto,
                            "metodo_pago": met,
                            "descripcion": f"Pago de nómina {cod} ({emp}) sin registro vinculado en Control de Gastos.",
                            "datos": np,
                        })

                    if cod not in mf_by_ref and not np.get("movimiento_financiero_id"):
                        resumen["nomina_sin_mf"] += 1
                        hallazgos.append({
                            "tipo": "NOMINA_SIN_MF",
                            "reparable": True,
                            "modulo": "NOMINA",
                            "referencia": cod,
                            "fecha": f_p,
                            "tercero": emp,
                            "monto": monto,
                            "metodo_pago": met,
                            "descripcion": f"Pago de nómina {cod} ({emp}) sin registro en movimientos_financieros.",
                            "datos": np,
                        })

                    if met.strip().lower() == "efectivo" and cod not in mc_by_ref and not np.get("movimiento_caja_id"):
                        resumen["nomina_efectivo_sin_caja"] += 1
                        hallazgos.append({
                            "tipo": "NOMINA_EFECTIVO_SIN_CAJA",
                            "reparable": True,
                            "modulo": "NOMINA",
                            "referencia": cod,
                            "fecha": f_p,
                            "tercero": emp,
                            "monto": monto,
                            "metodo_pago": met,
                            "descripcion": f"Pago de nómina en Efectivo {cod} ({emp}) sin salida registrada en movimientos_caja.",
                            "datos": np,
                        })

        # 2. Auditar liquidaciones a proveedores sin movimiento financiero
        if "liquidaciones_proveedores" in tablas_v:
            cur_v.execute("SELECT * FROM liquidaciones_proveedores WHERE COALESCE(estado, 'Aplicada') != 'Revertida'")
            for lp_row in cur_v.fetchall():
                lp = dict(lp_row)
                rec = str(lp.get("numero_recibo") or lp.get("numero_liquidacion") or f"LP-{lp['id']:04d}").strip()
                monto_lp = float(lp.get("monto_ajustado") or lp.get("monto_liquidado") or lp.get("monto_pagado") or 0.0)
                if monto_lp <= 0:
                    continue
                if rec not in mf_by_ref:
                    resumen["proveedor_sin_mf"] += 1
                    hallazgos.append({
                        "tipo": "PROVEEDOR_SIN_MF",
                        "reparable": True,
                        "modulo": "PROVEEDORES",
                        "referencia": rec,
                        "fecha": str(lp.get("fecha") or "")[:10],
                        "tercero": str(lp.get("proveedor_nombre") or "Proveedor"),
                        "monto": monto_lp,
                        "metodo_pago": str(lp.get("metodo_pago") or "Efectivo"),
                        "descripcion": f"Liquidación a proveedor {rec} ({lp.get('proveedor_nombre')}) sin movimiento financiero vinculado.",
                        "datos": lp,
                    })

        # 3. Auditar gastos pagados sin movimiento financiero
        for g in gastos_rows:
            est = str(g.get("estado") or "Pagado")
            tipo_g = str(g.get("tipo") or "Manual")
            if est != "Pagado" or tipo_g in ("Liquidacion_Nomina", "Proveedor", "Pago_Proveedor"):
                continue
            gid = g.get("id_gasto") or g.get("id")
            val_g = float(g.get("valor") or 0.0)
            if val_g <= 0:
                continue
            ref_g = f"GASTO-{gid}"
            if ref_g not in mf_by_ref and str(gid) not in mf_by_ref:
                resumen["gasto_pagado_sin_mf"] += 1
                hallazgos.append({
                    "tipo": "GASTO_PAGADO_SIN_MF",
                    "reparable": True,
                    "modulo": "GASTOS",
                    "referencia": ref_g,
                    "fecha": str(g.get("fecha_pago") or g.get("fecha") or "")[:10],
                    "tercero": str(g.get("proveedor") or g.get("concepto") or ""),
                    "monto": val_g,
                    "metodo_pago": str(g.get("metodo_pago") or "Efectivo"),
                    "descripcion": f"Gasto pagado #{gid} ({g.get('concepto')}) sin registro en movimientos_financieros.",
                    "datos": g,
                })

        # 4. Auditar movimientos financieros GASTO_PAGADO sin gasto de origen
        for mf in mf_rows:
            if str(mf.get("tipo") or "") != "GASTO_PAGADO":
                continue
            ref_m = str(mf.get("referencia_origen") or "").strip()
            val_m = float(mf.get("monto") or 0.0)
            if val_m <= 0:
                continue
            gid_cand = ref_m.replace("GASTO-", "") if ref_m.startswith("GASTO-") else ref_m
            if gid_cand not in gastos_by_id and ref_m not in gastos_by_comp:
                resumen["mf_gasto_sin_origen"] += 1
                hallazgos.append({
                    "tipo": "MF_GASTO_SIN_ORIGEN",
                    "reparable": True,
                    "modulo": "CAJA",
                    "referencia": ref_m or f"MF-{mf['id']}",
                    "fecha": str(mf.get("fecha") or "")[:10],
                    "tercero": str(mf.get("usuario") or ""),
                    "monto": val_m,
                    "metodo_pago": str(mf.get("metodo_pago") or "Efectivo"),
                    "descripcion": f"Movimiento financiero #{mf['id']} ({mf.get('concepto')}) sin gasto origen en Control de Gastos.",
                    "datos": mf,
                })

        # 5. Detección de posibles duplicados en movimientos_financieros (SOLO REPORTE, nunca borrado automático)
        firmas_mf: Dict[tuple, List[int]] = {}
        for mf in mf_rows:
            ref_m = str(mf.get("referencia_origen") or "").strip()
            if not ref_m or ref_m in ("OPERACION_MANUAL", "INGRESO_MANUAL"):
                continue
            k = (str(mf.get("fecha") or "")[:10], str(mf.get("tipo") or ""), round(float(mf.get("monto") or 0.0), 2), ref_m)
            firmas_mf.setdefault(k, []).append(mf["id"])
        for k, ids in firmas_mf.items():
            if len(ids) > 1:
                resumen["duplicados_detectados"] += 1
                hallazgos.append({
                    "tipo": "DUPLICADO_DETECTADO",
                    "reparable": False,
                    "modulo": "TESORERIA",
                    "referencia": k[3],
                    "fecha": k[0],
                    "tercero": k[1],
                    "monto": k[2],
                    "metodo_pago": "-",
                    "descripcion": f"Posible duplicado en movimientos_financieros (IDs {ids}) para {k[1]} ref {k[3]} por ${k[2]:,.0f}. Requiere revisión manual.",
                    "datos": {"ids": ids, "firma": list(k)},
                })

        return {
            "ok": True,
            "total_hallazgos": len(hallazgos),
            "reparables": sum(1 for h in hallazgos if h["reparable"]),
            "resumen": resumen,
            "hallazgos": hallazgos,
        }
    finally:
        if cerrar_v and conn_ventas:
            conn_ventas.close()
        if cerrar_u and conn_usuarios:
            conn_usuarios.close()


def ejecutar_reconciliacion_segura(
    usuario: str,
    motivo: str,
    password_admin: Optional[str] = None,
    verificar_admin: bool = True,
    crear_respaldo: bool = True,
    conn_ventas: Optional[sqlite3.Connection] = None,
    conn_usuarios: Optional[sqlite3.Connection] = None,
) -> Dict[str, Any]:
    """
    Ejecuta la reparación segura e idempotente de registros contables faltantes:
    1. Valida credencial de Administrador y motivo obligatorio.
    2. Crea respaldo verificable antes de escribir.
    3. Inserta ÚNICAMENTE los vínculos contables faltantes con claves `RECON-...`.
    4. Registra auditoría completa en `auditoria_reconciliacion_financiera`.
    """
    motivo_clean = str(motivo or "").strip()
    if len(motivo_clean) < 5:
        return {"ok": False, "exito": False, "mensaje": "Debe indicar un motivo detallado de al menos 5 caracteres."}

    u_autorizado = str(usuario or "Administrador").strip()
    if verificar_admin:
        ok_adm, msg_adm = _validar_admin(password_admin or "")
        if not ok_adm:
            return {"ok": False, "exito": False, "mensaje": msg_adm}
        u_autorizado = msg_adm

    analisis = analizar_inconsistencias_financieras(conn_ventas=conn_ventas, conn_usuarios=conn_usuarios)
    if not analisis.get("ok"):
        return {"ok": False, "exito": False, "mensaje": analisis.get("mensaje", "Error analizando bases de datos.")}

    reparables = [h for h in analisis.get("hallazgos", []) if h.get("reparable")]
    if not reparables:
        return {
            "ok": True,
            "exito": True,
            "reparados": 0,
            "backup_path": None,
            "mensaje": "No se encontraron registros contables faltantes. La contabilidad está conciliada.",
        }

    backup_path = _crear_respaldo_verificado() if crear_respaldo else "OMITIDO_PRUEBA"

    cerrar_v = conn_ventas is None
    cerrar_u = conn_usuarios is None
    if conn_ventas is None:
        conn_ventas = conectar_db()
    if conn_usuarios is None:
        conn_usuarios = conectar_usuarios_db()

    ahora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    reparados = 0

    try:
        _asegurar_tabla_auditoria(conn_ventas)
        cur_v = conn_ventas.cursor()
        cur_v.execute("PRAGMA table_info(gastos)")
        cols_g = {c[1] for c in cur_v.fetchall()}
        cur_v.execute("PRAGMA table_info(movimientos_financieros)")
        cols_mf = {c[1] for c in cur_v.fetchall()}

        for h in reparables:
            tipo_h = h["tipo"]
            ref_h = h["referencia"]
            monto_h = float(h["monto"])
            fecha_h = h["fecha"] or datetime.now().strftime("%Y-%m-%d")
            met_h = h["metodo_pago"] or "Efectivo"
            cta_h = "BANCO_TRANSFERENCIA" if "transf" in met_h.lower() else ("OTRA_CUENTA" if "otra" in met_h.lower() else "CAJA_FISICA")
            d = h.get("datos") or {}
            accion_txt = ""

            if tipo_h == "NOMINA_SIN_GASTO":
                idem = f"RECON-GASTO-NOM-{d.get('id', ref_h)}"
                g_cols = [
                    "concepto", "valor", "fecha", "hora", "metodo_pago", "categoria",
                    "clasificacion", "descripcion", "fecha_pago", "estado", "usuario",
                    "proveedor", "comprobante", "observaciones", "idempotency_key"
                ]
                g_vals = [
                    f"Pago Nómina ({d.get('tipo_operacion', 'LIQUIDACION')}) - {h['tercero']}",
                    monto_h, fecha_h, str(d.get("hora_pago") or "12:00:00"), met_h, "Nomina",
                    "Gasto de Personal", f"Reconciliado desde nomina_pagos #{d.get('id')}",
                    f"{fecha_h} {d.get('hora_pago') or '12:00:00'}", "Pagado",
                    str(d.get("responsable") or u_autorizado), h["tercero"], ref_h,
                    f"Reconciliación contable: {motivo_clean}", idem
                ]
                if "tipo" in cols_g:
                    g_cols.append("tipo")
                    g_vals.append("Liquidacion_Nomina")
                if "origen_modulo" in cols_g:
                    g_cols.append("origen_modulo")
                    g_vals.append("NOMINA")
                cur_v.execute(
                    f"INSERT OR IGNORE INTO gastos ({', '.join(g_cols)}) VALUES ({', '.join(['?']*len(g_cols))})",
                    g_vals,
                )
                if cur_v.rowcount > 0:
                    reparados += 1
                    accion_txt = f"Creado vínculo en gastos ({idem})"
                    if conn_usuarios and d.get("id"):
                        conn_usuarios.execute("UPDATE nomina_pagos SET gasto_id = ? WHERE id = ?", (cur_v.lastrowid, d["id"]))

            elif tipo_h == "NOMINA_SIN_MF":
                idem = f"RECON-MF-NOM-{d.get('id', ref_h)}"
                mf_cols = [
                    "fecha", "hora", "tipo", "concepto", "monto", "metodo_pago",
                    "cuenta_afectada", "usuario", "referencia_origen", "estado",
                    "observaciones", "idempotency_key"
                ]
                mf_vals = [
                    fecha_h, str(d.get("hora_pago") or "12:00:00"), "PAGO_NOMINA",
                    f"Pago de nómina {ref_h} - {h['tercero']}", monto_h, met_h, cta_h,
                    str(d.get("responsable") or u_autorizado), ref_h, "Activo",
                    f"Reconciliación contable: {motivo_clean}", idem
                ]
                for ec, ev in [("categoria", "Nomina"), ("naturaleza", "EGRESO"), ("origen_modulo", "NOMINA"), ("tercero_nombre", h["tercero"])]:
                    if ec in cols_mf:
                        mf_cols.append(ec)
                        mf_vals.append(ev)
                cur_v.execute(
                    f"INSERT OR IGNORE INTO movimientos_financieros ({', '.join(mf_cols)}) VALUES ({', '.join(['?']*len(mf_cols))})",
                    mf_vals,
                )
                if cur_v.rowcount > 0:
                    reparados += 1
                    accion_txt = f"Creado vínculo en movimientos_financieros ({idem})"
                    if conn_usuarios and d.get("id"):
                        conn_usuarios.execute("UPDATE nomina_pagos SET movimiento_financiero_id = ? WHERE id = ?", (cur_v.lastrowid, d["id"]))

            elif tipo_h == "PROVEEDOR_SIN_MF":
                idem = f"RECON-MF-PROV-{d.get('id', ref_h)}"
                mf_cols = [
                    "fecha", "hora", "tipo", "concepto", "monto", "metodo_pago",
                    "cuenta_afectada", "usuario", "referencia_origen", "estado",
                    "observaciones", "idempotency_key"
                ]
                mf_vals = [
                    fecha_h, str(d.get("hora") or "12:00:00"), "PAGO_PROVEEDOR",
                    f"Pago a proveedor {h['tercero']} ({ref_h})", monto_h, met_h, cta_h,
                    str(d.get("usuario") or u_autorizado), ref_h, "Activo",
                    f"Reconciliación contable: {motivo_clean}", idem
                ]
                for ec, ev in [("categoria", "Proveedores"), ("naturaleza", "EGRESO"), ("origen_modulo", "PROVEEDORES"), ("tercero_nombre", h["tercero"])]:
                    if ec in cols_mf:
                        mf_cols.append(ec)
                        mf_vals.append(ev)
                cur_v.execute(
                    f"INSERT OR IGNORE INTO movimientos_financieros ({', '.join(mf_cols)}) VALUES ({', '.join(['?']*len(mf_cols))})",
                    mf_vals,
                )
                if cur_v.rowcount > 0:
                    reparados += 1
                    accion_txt = f"Creado movimiento financiero de proveedor ({idem})"

            elif tipo_h == "GASTO_PAGADO_SIN_MF":
                gid = d.get("id_gasto") or d.get("id")
                idem = f"RECON-MF-GASTO-{gid}"
                mf_cols = [
                    "fecha", "hora", "tipo", "concepto", "monto", "metodo_pago",
                    "cuenta_afectada", "usuario", "referencia_origen", "estado",
                    "observaciones", "idempotency_key"
                ]
                mf_vals = [
                    fecha_h, str(d.get("hora") or "12:00:00"), "GASTO_PAGADO",
                    f"Gasto #{gid}: {d.get('concepto')}", monto_h, met_h, cta_h,
                    str(d.get("usuario") or u_autorizado), f"GASTO-{gid}", "Activo",
                    f"Reconciliación contable: {motivo_clean}", idem
                ]
                for ec, ev in [("categoria", str(d.get("categoria") or "Operativo diario")), ("naturaleza", "EGRESO"), ("origen_modulo", "GASTOS")]:
                    if ec in cols_mf:
                        mf_cols.append(ec)
                        mf_vals.append(ev)
                cur_v.execute(
                    f"INSERT OR IGNORE INTO movimientos_financieros ({', '.join(mf_cols)}) VALUES ({', '.join(['?']*len(mf_cols))})",
                    mf_vals,
                )
                if cur_v.rowcount > 0:
                    reparados += 1
                    accion_txt = f"Creado movimiento financiero para gasto #{gid} ({idem})"

            elif tipo_h == "MF_GASTO_SIN_ORIGEN":
                idem = f"RECON-GASTO-MF-{d.get('id', ref_h)}"
                g_cols = [
                    "concepto", "valor", "fecha", "hora", "metodo_pago", "categoria",
                    "clasificacion", "descripcion", "fecha_pago", "estado", "usuario",
                    "proveedor", "comprobante", "observaciones", "idempotency_key"
                ]
                g_vals = [
                    str(d.get("concepto") or f"Egreso de Caja {ref_h}"),
                    monto_h, fecha_h, str(d.get("hora") or "12:00:00"), met_h, "Operativo diario",
                    "Operativo diario", f"Reconciliado desde movimientos_financieros #{d.get('id')}",
                    f"{fecha_h} {d.get('hora') or '12:00:00'}", "Pagado",
                    str(d.get("usuario") or u_autorizado), "", ref_h,
                    f"Reconciliación contable: {motivo_clean}", idem
                ]
                if "tipo" in cols_g:
                    g_cols.append("tipo")
                    g_vals.append("Manual")
                if "origen_modulo" in cols_g:
                    g_cols.append("origen_modulo")
                    g_vals.append("CAJA")
                cur_v.execute(
                    f"INSERT OR IGNORE INTO gastos ({', '.join(g_cols)}) VALUES ({', '.join(['?']*len(g_cols))})",
                    g_vals,
                )
                if cur_v.rowcount > 0:
                    reparados += 1
                    accion_txt = f"Creado gasto origen para MF #{d.get('id')} ({idem})"

            if accion_txt:
                cur_v.execute("""
                    INSERT INTO auditoria_reconciliacion_financiera (
                        fecha_ejecucion, usuario, motivo, tipo_hallazgo, modulo_origen,
                        referencia_origen, monto, accion_tomada, backup_path, detalles_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    ahora_str, u_autorizado, motivo_clean, tipo_h, h["modulo"],
                    ref_h, monto_h, accion_txt, backup_path,
                    json.dumps({"fecha": fecha_h, "tercero": h["tercero"], "metodo": met_h}, ensure_ascii=False),
                ))

        conn_ventas.commit()
        if conn_usuarios:
            conn_usuarios.commit()

        return {
            "ok": True,
            "exito": True,
            "reparados": reparados,
            "backup_path": backup_path,
            "mensaje": f"Reconciliación completada con éxito. {reparados} vínculo(s) contable(s) reparado(s) con respaldo en: {backup_path}",
        }
    except Exception as e:
        if conn_ventas:
            conn_ventas.rollback()
        if conn_usuarios:
            conn_usuarios.rollback()
        return {"ok": False, "exito": False, "mensaje": f"Error durante la reconciliación (cambios revertidos): {e}"}
    finally:
        if cerrar_v and conn_ventas:
            conn_ventas.close()
        if cerrar_u and conn_usuarios:
            conn_usuarios.close()


def abrir_dialogo_reconciliacion(parent, on_complete=None):
    """Interfaz segura (vista previa + respaldo + confirmación admin) para reconciliar registros históricos."""
    import tkinter as tk
    from tkinter import ttk
    try:
        from interface.notificaciones import messagebox
    except ImportError:
        from notificaciones import messagebox
    try:
        from interface.theme_manager import aplicar_tema, calcular_geometria_segura, crear_boton
    except ImportError:
        from theme_manager import aplicar_tema, calcular_geometria_segura, crear_boton

    dlg = tk.Toplevel(parent)
    dlg.title("🔍 Auditoría y Reconciliación Contable Segura")
    t = aplicar_tema(dlg)
    calcular_geometria_segura(dlg, 920, 620, min_w=820, min_h=540, modal_padre=parent)
    dlg.configure(bg=t["bg_app"])
    dlg.transient(parent)
    dlg.grab_set()

    hdr = tk.Frame(dlg, bg=t["primary"], padx=18, pady=12)
    hdr.pack(fill="x")
    tk.Label(hdr, text="🔍 AUDITORÍA Y RECONCILIACIÓN CONTABLE SEGURA", font=("Segoe UI", 12, "bold"), bg=t["primary"], fg="white").pack(anchor="w")
    tk.Label(
        hdr,
        text="Detecta pagos de nómina, proveedores o gastos sin vínculo contable. Crea respaldo automático antes de reparar y nunca borra historial.",
        font=("Segoe UI", 9), bg=t["primary"], fg="#E0E7FF"
    ).pack(anchor="w", pady=(2, 0))

    body = tk.Frame(dlg, bg=t["bg_app"], padx=16, pady=12)
    body.pack(fill="both", expand=True)

    lbl_resumen = tk.Label(body, text="Analizando registros...", font=("Segoe UI", 10, "bold"), bg=t["bg_app"], fg=t["text_primary"])
    lbl_resumen.pack(anchor="w", pady=(0, 8))

    cols = ("Tipo", "Módulo", "Fecha", "Referencia", "Tercero", "Monto", "Detalle")
    tree = ttk.Treeview(body, columns=cols, show="headings", height=12)
    widths = [150, 85, 85, 130, 130, 95, 220]
    for c, w in zip(cols, widths):
        tree.heading(c, text=c)
        tree.column(c, width=w, anchor="e" if c == "Monto" else "w")
    tree.pack(fill="both", expand=True, pady=(0, 10))

    f_auth = tk.Frame(body, bg=t["bg_surface"], padx=14, pady=10, relief="solid", bd=1)
    f_auth.pack(fill="x", pady=(0, 8))

    tk.Label(f_auth, text="Motivo de la reconciliación (obligatorio):", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_primary"]).grid(row=0, column=0, sticky="w", pady=3)
    e_motivo = ttk.Entry(f_auth, width=48, font=("Segoe UI", 9))
    e_motivo.insert(0, "Reconciliación contable de pagos históricos")
    e_motivo.grid(row=0, column=1, sticky="w", padx=8, pady=3)

    tk.Label(f_auth, text="Contraseña de Administrador *:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_primary"]).grid(row=1, column=0, sticky="w", pady=3)
    e_pwd = ttk.Entry(f_auth, width=30, show="*", font=("Segoe UI", 9))
    e_pwd.grid(row=1, column=1, sticky="w", padx=8, pady=3)

    def _cargar_analisis():
        tree.delete(*tree.get_children())
        res = analizar_inconsistencias_financieras()
        halls = res.get("hallazgos", [])
        reps = res.get("reparables", 0)
        lbl_resumen.config(
            text=f"Hallazgos detectados: {len(halls)} ({reps} reparables automáticamente | {len(halls) - reps} solo informativos)"
        )
        for h in halls:
            tree.insert("", "end", values=(
                h["tipo"], h["modulo"], h["fecha"], h["referencia"], h["tercero"],
                f"${float(h['monto']):,.0f}", h["descripcion"]
            ))

    def _aplicar():
        mot = e_motivo.get().strip()
        pwd = e_pwd.get().strip()
        if not messagebox.askyesno(
            "Confirmar Reconciliación Segura",
            "Se creará una copia de seguridad automática de las bases de datos activas y se repararán únicamente los vínculos contables faltantes.\n\n¿Desea continuar?",
            parent=dlg,
        ):
            return
        res = ejecutar_reconciliacion_segura(usuario="Administrador", motivo=mot, password_admin=pwd, verificar_admin=True)
        if res.get("ok"):
            messagebox.showinfo("✅ Reconciliación Exitosa", res.get("mensaje"), parent=dlg)
            _cargar_analisis()
            if callable(on_complete):
                on_complete()
        else:
            messagebox.showerror("Error", res.get("mensaje"), parent=dlg)

    f_btns = tk.Frame(dlg, bg=t["bg_surface"], padx=16, pady=10)
    f_btns.pack(fill="x", side="bottom")
    crear_boton(f_btns, text="🔄 Volver a Analizar", command=_cargar_analisis, bg=t["bg_app"], fg=t["text_primary"]).pack(side="left")
    crear_boton(f_btns, text="Cerrar", command=dlg.destroy, bg=t["bg_app"], fg=t["text_primary"]).pack(side="right", padx=6)
    crear_boton(f_btns, text="🛡️ Respaldar y Reparar Vínculos Faltantes", command=_aplicar, bg="#059669", fg="white", font=("Segoe UI", 9, "bold")).pack(side="right", padx=6)

    _cargar_analisis()
