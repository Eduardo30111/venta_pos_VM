#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Archivo: inventario_manager.py
Gestor integral de lógica de negocio para Inventario en VmPOS (Cliente-Servidor Centralizado).
Todas las operaciones comerciales consultan y persisten en la API central FastAPI (/inventario),
garantizando una única fuente oficial de verdad entre todas las terminales Mac y Windows.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional
import os
import sys
import sqlite3
import uuid

try:
    from client.api_client import api
except ImportError:
    _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _root not in sys.path:
        sys.path.insert(0, _root)
    from client.api_client import api

# ==============================================================================
# 1. UNIDADES DE MEDIDA Y MATRIZ DE CONVERSIÓN
# ==============================================================================

UNIDADES_DISCRETAS = {"Unidad", "Caja", "Paquete", "Docena", "Servicio"}
UNIDADES_FRACCIONABLES = {"Kilogramo", "Gramo", "Litro", "Mililitro", "Metro", "Hora", "Minuto"}
TODAS_LAS_UNIDADES = [
    "Unidad", "Caja", "Paquete", "Docena",
    "Kilogramo", "Gramo", "Litro", "Mililitro", "Metro",
    "Hora", "Minuto", "Servicio",
]

CATEGORIAS_UNIDAD = {
    "Unidad": "CONTEO",
    "Caja": "CONTEO",
    "Paquete": "CONTEO",
    "Docena": "CONTEO",
    "Kilogramo": "MASA",
    "Gramo": "MASA",
    "Litro": "VOLUMEN",
    "Mililitro": "VOLUMEN",
    "Metro": "LONGITUD",
    "Hora": "TIEMPO",
    "Minuto": "TIEMPO",
    "Servicio": "SERVICIO",
}


def validar_compatibilidad_unidades(unidad_origen, unidad_destino):
    cat_orig = CATEGORIAS_UNIDAD.get(unidad_origen, "OTRO")
    cat_dest = CATEGORIAS_UNIDAD.get(unidad_destino, "OTRO")
    if cat_orig == "SERVICIO" or cat_dest == "SERVICIO":
        return cat_orig == cat_dest
    return cat_orig == cat_dest


def es_cantidad_valida(unidad, cantidad):
    try:
        cant_flt = float(cantidad)
        if cant_flt <= 0:
            return False, "La cantidad debe ser mayor a cero."
        if unidad in UNIDADES_DISCRETAS:
            if not cant_flt.is_integer():
                return False, f"La unidad '{unidad}' es discreta y no admite fracciones decimales."
        return True, ""
    except (ValueError, TypeError):
        return False, "Cantidad numérica inválida."


def _extraer_error_api(resp) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            det = data.get("detail")
            if isinstance(det, list) and det:
                msgs = [str(d.get("msg") or d) for d in det]
                return "; ".join(msgs)
            if det:
                return str(det)
    except Exception:
        pass
    return getattr(resp, "text", None) or f"Error de comunicación con el servidor central (HTTP {resp.status_code})"


def _asegurar_respuesta_ok(resp) -> Any:
    if resp.status_code in (200, 201):
        return resp.json()
    raise ValueError(_extraer_error_api(resp))


# ==============================================================================
# 2. CATÁLOGO UNIFICADO DE ARTÍCULOS (PRODUCTOS FÍSICOS Y SERVICIOS)
# ==============================================================================

# Caché en memoria de último catálogo comercial conocido para supervivencia a caídas de red o desconexiones
_MEMORIA_CATALOGO_CACHE: List[Dict[str, Any]] = []


def limpiar_cache_catalogo():
    """Limpia explícitamente la caché en memoria del catálogo."""
    global _MEMORIA_CATALOGO_CACHE
    _MEMORIA_CATALOGO_CACHE = []


def _es_item_privado_operario(it: Dict[str, Any]) -> bool:
    if not isinstance(it, dict):
        return False
    return bool(
        it.get("solo_operarios")
        or it.get("es_servicio_operario")
        or it.get("creado_por_operario_id") is not None
        or str(it.get("operario_nombre") or "").strip()
    )


def _obtener_catalogo_sqlite_fallback(
    tipo=None,
    conn=None,
    incluir_servicios_operarios: bool = False,
) -> List[Dict[str, Any]]:
    cerrar = False
    if conn is None:
        try:
            from interface.database_manager import conectar_db
        except ImportError:
            from database_manager import conectar_db
        conn = conectar_db()
        cerrar = True
    items = []
    try:
        cur = conn.cursor()
        cur.execute("PRAGMA table_info(productos)")
        col_names = {r[1] for r in cur.fetchall()}
        col_precio = "p.precio" if "precio" in col_names else ("p.precio_venta" if "precio_venta" in col_names else "0.0")
        col_costo = "p.costo" if "costo" in col_names else ("p.precio_costo" if "precio_costo" in col_names else "0.0")

        if not tipo or tipo in ("Todos", "Fisico", "Producto"):
            sql_p = f"""
                SELECT p.id, p.codigo, p.nombre, p.categoria, p.unidad_medida,
                       {col_precio}, {col_costo}, p.stock, p.stock_bodega, p.stock_vitrina,
                       p.stock_minimo_bodega, p.stock_minimo_vitrina, p.proveedor_id,
                       p.estado, p.codigo_barras, p.descripcion, prov.nombre as prov_nombre
                FROM productos p
                LEFT JOIN proveedores prov ON p.proveedor_id = prov.id
                WHERE LOWER(COALESCE(p.estado, 'Activo')) != 'eliminado'
            """
            cur.execute(sql_p)
            for r in cur.fetchall():
                sb = float(r[8] or 0.0)
                sv = float(r[9] or 0.0)
                st = float(r[7] or 0.0)
                if sb == 0.0 and sv == 0.0 and st > 0.0:
                    sv = st
                else:
                    st = round(sb + sv, 4)
                items.append({
                    "id": r[0],
                    "codigo": r[1] or "",
                    "nombre": r[2] or "",
                    "tipo_producto": "Fisico",
                    "categoria": r[3] or "General",
                    "unidad_medida": r[4] or "Unidad",
                    "precio": float(r[5] or 0.0),
                    "precio_venta": float(r[5] or 0.0),
                    "costo": float(r[6] or 0.0),
                    "precio_costo": float(r[6] or 0.0),
                    "stock": st,
                    "stock_total": st,
                    "stock_bodega": sb,
                    "stock_vitrina": sv,
                    "stock_minimo_bodega": float(r[10] if r[10] is not None else 5.0),
                    "stock_minimo_vitrina": float(r[11] if r[11] is not None else 3.0),
                    "proveedor_id": r[12],
                    "proveedor_nombre": r[16] or None,
                    "estado": r[13] or "Activo",
                    "codigo_barras": r[14] or "",
                    "descripcion": r[15] or "",
                })

        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='servicios'")
        if cur.fetchone() and (not tipo or tipo in ("Todos", "Servicio")):
            cur.execute("PRAGMA table_info(servicios)")
            s_cols = {r[1] for r in cur.fetchall()}
            s_precio = "s.precio" if "precio" in s_cols else ("s.precio_venta" if "precio_venta" in s_cols else "0.0")
            s_costo = "s.costo" if "costo" in s_cols else ("s.costo_proveedor" if "costo_proveedor" in s_cols else "0.0")
            s_solo_op_col = "s.solo_operarios" if "solo_operarios" in s_cols else "0"
            s_creado_op_col = "s.creado_por_operario_id" if "creado_por_operario_id" in s_cols else "NULL"
            conds_srv = ["LOWER(COALESCE(s.estado, 'Activo')) != 'eliminado'"]
            if not incluir_servicios_operarios:
                if "solo_operarios" in s_cols:
                    conds_srv.append("COALESCE(s.solo_operarios, 0) = 0")
                if "creado_por_operario_id" in s_cols:
                    conds_srv.append("s.creado_por_operario_id IS NULL")
            where_priv = " WHERE " + " AND ".join(conds_srv)

            sql_s = f"""
                SELECT s.id, s.codigo, s.nombre, s.categoria, s.unidad_medida,
                       {s_precio}, {s_costo}, s.proveedor_id,
                       s.estado, s.codigo_barras, s.descripcion, prov.nombre as prov_nombre,
                       {s_solo_op_col} as solo_op, {s_creado_op_col} as creado_op_id
                FROM servicios s
                LEFT JOIN proveedores prov ON s.proveedor_id = prov.id{where_priv}
            """
            cur.execute(sql_s)
            for r in cur.fetchall():
                solo_op_val = bool(r[12]) if r[12] is not None else False
                creado_op_val = r[13]
                es_priv_srv = solo_op_val or (creado_op_val is not None)
                items.append({
                    "id": r[0],
                    "codigo": r[1] or "",
                    "nombre": r[2] or "",
                    "tipo_producto": "Servicio",
                    "categoria": r[3] or "Servicios",
                    "unidad_medida": r[4] or "Servicio",
                    "precio": float(r[5] or 0.0),
                    "precio_venta": float(r[5] or 0.0),
                    "costo": float(r[6] or 0.0),
                    "precio_costo": float(r[6] or 0.0),
                    "stock": 0.0,
                    "stock_total": 0.0,
                    "stock_bodega": 0.0,
                    "stock_vitrina": 0.0,
                    "stock_minimo_bodega": 0.0,
                    "stock_minimo_vitrina": 0.0,
                    "proveedor_id": r[7],
                    "proveedor_nombre": r[11] or None,
                    "estado": r[8] or "Activo",
                    "codigo_barras": r[9] or "",
                    "descripcion": r[10] or "",
                    "solo_operarios": solo_op_val,
                    "creado_por_operario_id": creado_op_val,
                    "es_servicio_operario": es_priv_srv,
                })
    except Exception as ex:
        print(f"Advertencia en catálogo SQLite local: {ex}")
    finally:
        if cerrar and conn:
            conn.close()
    return items


def obtener_catalogo(
    filtro=None,
    categoria=None,
    tipo=None,
    solo_activos=False,
    estado=None,
    proveedor_id=None,
    proveedor=None,
    disponibilidad=None,
    incluir_servicios_operarios: bool = False,
    excluir_privados_operarios: Optional[bool] = None,
    conn=None
) -> List[Dict[str, Any]]:
    from interface.table_filter_sorter import normalizar_texto, coincide_busqueda

    params: Dict[str, Any] = {
        "solo_activos": bool(solo_activos),
        "incluir_servicios_operarios": bool(incluir_servicios_operarios),
    }
    if filtro:
        params["filtro"] = str(filtro).strip()
    if categoria and categoria != "Todas":
        params["categoria"] = str(categoria).strip()
    if tipo and tipo != "Todos":
        params["tipo"] = str(tipo).strip()
    if estado and estado != "Todos":
        params["estado"] = str(estado).strip()
    if proveedor_id is not None:
        params["proveedor_id"] = int(proveedor_id)
    if proveedor and proveedor != "Todos":
        params["proveedor"] = str(proveedor).strip()

    global _MEMORIA_CATALOGO_CACHE
    data = None
    try:
        resp = api.get("/inventario/catalogo", params=params, timeout=3.5)
        if resp.status_code == 200:
            res_json = resp.json()
            if isinstance(res_json, list):
                data = res_json
                if res_json and not incluir_servicios_operarios:
                    _MEMORIA_CATALOGO_CACHE = [
                        it for it in res_json
                        if not _es_item_privado_operario(it)
                        and str(it.get("estado", "Activo") or "Activo").strip().lower() != "eliminado"
                    ]
    except Exception:
        pass

    if data is None:
        data = _obtener_catalogo_sqlite_fallback(
            tipo=tipo,
            conn=conn,
            incluir_servicios_operarios=bool(incluir_servicios_operarios),
        )
        if data and not incluir_servicios_operarios:
            _MEMORIA_CATALOGO_CACHE = [
                it for it in data
                if not _es_item_privado_operario(it)
                and str(it.get("estado", "Activo") or "Activo").strip().lower() != "eliminado"
            ]
        elif _MEMORIA_CATALOGO_CACHE and not incluir_servicios_operarios:
            # Resiliencia: si la API y SQLite fallaron o retornaron vacío, recurrir a la memoria previa
            data = list(_MEMORIA_CATALOGO_CACHE)

    # Filtrado minucioso en memoria para asegurar consistencia multi-criterio y búsqueda con tildes
    resultado = []
    cat_q = normalizar_texto(categoria) if (categoria and categoria != "Todas") else None
    prov_q = normalizar_texto(proveedor) if (proveedor and proveedor != "Todos") else None
    est_q = normalizar_texto(estado) if (estado and estado != "Todos") else None
    debe_ocultar_privados = (excluir_privados_operarios is True) and (not incluir_servicios_operarios)

    for it in data:
        # 0. Excluir servicios privados si la casilla está desmarcada y el solicitante no es operario
        if debe_ocultar_privados and _es_item_privado_operario(it):
            continue

        # 1. Filtro Tipo
        t_it = it.get("tipo_producto", "Fisico")
        if tipo and tipo != "Todos" and t_it != tipo:
            continue

        # 2. Filtro Categoría
        if cat_q and normalizar_texto(it.get("categoria")) != cat_q:
            continue

        # 3. Filtro Proveedor
        if proveedor_id is not None and it.get("proveedor_id") != int(proveedor_id):
            continue
        if prov_q and normalizar_texto(it.get("proveedor_nombre")) != prov_q:
            continue

        # 4. Filtro Estado (nunca mostrar Eliminado salvo consulta explícita)
        it_est = str(it.get("estado", "Activo") or "Activo")
        if it_est.strip().lower() == "eliminado" and est_q != "eliminado":
            continue
        if solo_activos and it_est != "Activo":
            continue
        if est_q and normalizar_texto(it_est) != est_q:
            continue

        # 5. Filtro Disponibilidad
        if disponibilidad and disponibilidad != "Todos":
            st_val = float(it.get("stock", 0.0) or 0.0)
            es_serv = (t_it == "Servicio")
            if disponibilidad in ("En Stock (>0)", "En Stock", "Con Saldo (>0)"):
                if es_serv or st_val <= 0:
                    continue
            elif disponibilidad in ("Agotado (0)", "Agotado"):
                if es_serv or st_val > 0:
                    continue
            elif disponibilidad in ("Bajo Stock (≤ Mínimo)", "Bajo Stock"):
                sm_b = float(it.get("stock_minimo_bodega") or 5.0)
                sm_v = float(it.get("stock_minimo_vitrina") or 3.0)
                sm_tot = max(sm_b, sm_v)
                if es_serv or st_val <= 0 or st_val > sm_tot:
                    continue

        # 6. Búsqueda por texto (Nombre, SKU, Código de barras, Categoría, Proveedor, Descripción)
        if filtro and str(filtro).strip():
            campos_busqueda = [
                it.get("codigo"),
                it.get("nombre"),
                it.get("codigo_barras"),
                it.get("categoria"),
                it.get("proveedor_nombre"),
                it.get("operario_nombre"),
                it.get("descripcion"),
                it.get("marca"),
            ]
            if not coincide_busqueda(campos_busqueda, str(filtro)):
                continue

        resultado.append(it)

    return resultado


def obtener_articulo_por_codigo(
    codigo,
    conn=None,
    incluir_servicios_operarios: bool = False,
) -> Optional[Dict[str, Any]]:
    cod_clean = str(codigo or "").strip()
    if not cod_clean:
        return None
    if api is not None:
        try:
            resp = api.get(
                f"/inventario/articulo/{cod_clean}",
                params={"incluir_servicios_operarios": bool(incluir_servicios_operarios)},
                timeout=2.0,
            )
            if resp.status_code == 200:
                return resp.json()
        except Exception:
            pass
    cerrar = False
    if conn is None:
        try:
            from interface.database_manager import conectar_db
        except ImportError:
            from database_manager import conectar_db
        conn = conectar_db()
        cerrar = True
    try:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM productos WHERE (codigo = ? OR codigo = ? OR codigo_barras = ?) AND LOWER(COALESCE(estado, 'Activo')) != 'eliminado'",
            (cod_clean, cod_clean.zfill(5), cod_clean),
        )
        r = cur.fetchone()
        if r:
            return dict(r)
    except Exception:
        pass
    finally:
        if cerrar and conn:
            conn.close()
    return None


def sugerir_proximo_codigo(tipo="Fisico", conn=None) -> str:
    import re
    try:
        from interface.business_manager import business_mgr
    except ImportError:
        try:
            from business_manager import business_mgr
        except ImportError:
            business_mgr = None

    auto_gen = business_mgr.obtener("sku_auto_generar", True) if business_mgr else True
    if not auto_gen:
        return ""

    pref = str(business_mgr.obtener("sku_prefijo", "") if business_mgr else "")
    sep = str(business_mgr.obtener("sku_separador", "") if business_mgr else "")
    try:
        cant_dig = int(business_mgr.obtener("sku_digitos", 5) if business_mgr else 5)
    except Exception:
        cant_dig = 5
    try:
        num_ini = int(business_mgr.obtener("sku_numero_inicial", 1) if business_mgr else 1)
    except Exception:
        num_ini = 1

    es_servicio = (str(tipo or "").strip().lower() == "servicio")
    if es_servicio and not pref:
        pref = "S"

    params = {
        "tipo": str(tipo or "Fisico"),
        "prefijo": pref,
        "separador": sep,
        "digitos": cant_dig,
        "numero_inicial": num_ini
    }

    try:
        resp = api.get("/inventario/sugerir-codigo", params=params, timeout=3.0)
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict) and data.get("codigo"):
                return str(data["codigo"])
    except Exception:
        pass

    # Fallback local a SQLite
    codigos = set()
    cerrar_conn = False
    if conn is None:
        try:
            from interface.database_manager import conectar_db
        except ImportError:
            from database_manager import conectar_db
        conn = conectar_db()
        cerrar_conn = True

    if conn:
        try:
            cur = conn.cursor()
            cur.execute("SELECT codigo FROM productos WHERE codigo IS NOT NULL AND codigo != ''")
            for r in cur.fetchall():
                codigos.add(str(r[0]).strip())
            try:
                cur.execute("SELECT codigo FROM servicios WHERE codigo IS NOT NULL AND codigo != ''")
                for r in cur.fetchall():
                    codigos.add(str(r[0]).strip())
            except Exception:
                pass
        except Exception:
            pass
        finally:
            if cerrar_conn:
                conn.close()

    prefix_full = f"{pref}{sep}".upper()
    max_num = max(1, num_ini) - 1

    for c_str in codigos:
        c_upper = c_str.upper()
        if prefix_full:
            if c_upper.startswith(prefix_full):
                num_part = c_upper[len(prefix_full):]
                m = re.match(r"^(\d+)", num_part)
                if m:
                    max_num = max(max_num, int(m.group(1)))
        else:
            m = re.match(r"^(\d+)$", c_str)
            if m:
                max_num = max(max_num, int(m.group(1)))

    siguiente = max_num + 1
    while True:
        candidato = f"{pref}{sep}{siguiente:0{cant_dig}d}"
        if candidato not in codigos:
            break
        siguiente += 1

    return candidato


def upsert_articulo_sqlite(datos: Dict[str, Any], conn=None):
    """Persiste y sincroniza inmediatamente el artículo en la base de datos SQLite local."""
    cerrar = False
    if conn is None:
        try:
            from interface.database_manager import conectar_db
        except ImportError:
            from database_manager import conectar_db
        conn = conectar_db()
        cerrar = True
    try:
        cur = conn.cursor()
        cod = str(datos.get("codigo", "")).strip()
        nom = str(datos.get("nombre", "")).strip()
        t_prod = str(datos.get("tipo_producto", "Fisico")).strip()
        pre = float(datos.get("precio", 0.0) or 0.0)
        cos = float(datos.get("costo", 0.0) or 0.0)
        cat = str(datos.get("categoria", "General") or "General").strip()
        mar = str(datos.get("marca", "") or "").strip()
        bar = str(datos.get("codigo_barras", "") or "").strip()
        uni = str(datos.get("unidad_medida", "Unidad") or "Unidad").strip()
        des = str(datos.get("descripcion", "") or "").strip()
        
        raw_prov = datos.get("proveedor_id")
        prov_id = None
        if raw_prov is not None:
            s_prov = str(raw_prov).split("-")[0].strip()
            if s_prov.isdigit() and int(s_prov) > 0:
                prov_id = int(s_prov)

        est = str(datos.get("estado", "Activo") or "Activo").strip()
        p_var = 1 if datos.get("precio_variable") else 0
        p_com = float(datos.get("porcentaje_comision", 0.0) or 0.0)
        s_b = float(datos.get("stock_bodega", 0.0) or 0.0)
        s_v = float(datos.get("stock_vitrina", 0.0) or 0.0)
        s_tot = s_b + s_v
        sm_b = float(datos.get("stock_minimo_bodega", 5.0) or 5.0)
        sm_v = float(datos.get("stock_minimo_vitrina", 3.0) or 3.0)
        ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        cur.execute("SELECT id FROM productos WHERE codigo = ?", (cod,))
        r = cur.fetchone()
        if r:
            cur.execute("""
                UPDATE productos SET
                    nombre = ?, tipo_producto = ?, precio = ?, costo = ?,
                    categoria = ?, marca = ?, codigo_barras = ?, unidad_medida = ?,
                    descripcion = ?, proveedor_id = ?, estado = ?, precio_variable = ?,
                    porcentaje_comision = ?, stock_bodega = ?, stock_vitrina = ?,
                    stock = ?, stock_minimo_bodega = ?, stock_minimo_vitrina = ?,
                    fecha_modificacion = ?
                WHERE id = ?
            """, (nom, t_prod, pre, cos, cat, mar, bar, uni, des, prov_id, est, p_var, p_com, s_b, s_v, s_tot, sm_b, sm_v, ahora, r[0]))
        else:
            cur.execute("""
                INSERT INTO productos (
                    codigo, nombre, tipo_producto, precio, costo,
                    categoria, marca, codigo_barras, unidad_medida,
                    descripcion, proveedor_id, estado, precio_variable,
                    porcentaje_comision, stock_bodega, stock_vitrina,
                    stock, stock_minimo_bodega, stock_minimo_vitrina,
                    fecha_creacion, fecha_modificacion
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (cod, nom, t_prod, pre, cos, cat, mar, bar, uni, des, prov_id, est, p_var, p_com, s_b, s_v, s_tot, sm_b, sm_v, ahora, ahora))
        if cerrar:
            conn.commit()
        return True
    except Exception as e_upsert:
        print(f"Aviso al upsert de artículo en SQLite local: {e_upsert}")
        return False
    finally:
        if cerrar and conn:
            conn.close()


def crear_articulo(datos: Dict[str, Any], usuario="Administrador", conn=None) -> Dict[str, Any]:
    payload = {
        "codigo": str(datos.get("codigo", "")).strip(),
        "nombre": str(datos.get("nombre", "")).strip(),
        "tipo_producto": str(datos.get("tipo_producto", "Fisico")).strip(),
        "precio": float(datos.get("precio", 0.0) or 0.0),
        "costo": float(datos.get("costo", 0.0) or 0.0),
        "categoria": str(datos.get("categoria", "General") or "General").strip(),
        "marca": str(datos.get("marca", "") or "").strip(),
        "codigo_barras": str(datos.get("codigo_barras", "") or "").strip(),
        "unidad_medida": str(datos.get("unidad_medida", "Unidad") or "Unidad").strip(),
        "descripcion": str(datos.get("descripcion", "") or "").strip(),
        "proveedor_id": datos.get("proveedor_id"),
        "estado": str(datos.get("estado", "Activo") or "Activo").strip(),
        "precio_variable": bool(datos.get("precio_variable")),
        "porcentaje_comision": float(datos.get("porcentaje_comision", 0.0) or 0.0),
        "stock_bodega": float(datos.get("stock_bodega", 0.0) or 0.0),
        "stock_vitrina": float(datos.get("stock_vitrina", 0.0) or 0.0),
        "stock_minimo_bodega": float(datos.get("stock_minimo_bodega", 5.0) or 5.0),
        "stock_minimo_vitrina": float(datos.get("stock_minimo_vitrina", 3.0) or 3.0),
    }

    # Sincronizar en base de datos SQLite local para garantizar persistencia inmediata
    upsert_articulo_sqlite(payload, conn=conn)

    resp_data = None
    try:
        resp = api.post("/inventario/articulo", json=payload)
        resp_data = _asegurar_respuesta_ok(resp)
    except Exception as e_api:
        print(f"Aviso registrando artículo en servidor central: {e_api}")
        if not resp_data:
            resp_data = {"codigo": payload["codigo"], "nombre": payload["nombre"], "tipo_producto": payload["tipo_producto"], "local": True}
    return resp_data


def actualizar_articulo(id_o_codigo, datos: Dict[str, Any], conn=None) -> bool:
    payload = dict(datos)
    if "precio_variable" in payload and payload["precio_variable"] is not None:
        payload["precio_variable"] = bool(payload["precio_variable"])
    if "codigo" not in payload:
        payload["codigo"] = str(id_o_codigo)

    # Sincronizar en base de datos SQLite local
    upsert_articulo_sqlite(payload, conn=conn)

    try:
        resp = api.put(f"/inventario/articulo/{id_o_codigo}", json=payload)
        _asegurar_respuesta_ok(resp)
    except Exception as e_api:
        print(f"Aviso actualizando artículo en servidor central: {e_api}")
    return True


def cambiar_estado_articulo(id_o_codigo, nuevo_estado, conn=None, tipo_producto: Optional[str] = None) -> bool:
    params: Dict[str, Any] = {"estado": str(nuevo_estado)}
    if tipo_producto:
        params["tipo_producto"] = str(tipo_producto)
    resp = api.patch(f"/inventario/articulo/{id_o_codigo}/estado", params=params)
    _asegurar_respuesta_ok(resp)
    limpiar_cache_catalogo()
    return True


def _sincronizar_eliminacion_sqlite(
    id_o_codigo: Any,
    codigo_real: Optional[str],
    tipo_producto: str,
    eliminacion_logica: bool,
    conn=None,
) -> None:
    """Refleja la eliminación lógica o física en SQLite local sin afectar tablas históricas."""
    from interface.database_manager import conectar_db
    c_local = conn or conectar_db()
    try:
        cur = c_local.cursor()
        tabla = "servicios" if str(tipo_producto or "").strip().lower() == "servicio" else "productos"
        cods = {str(id_o_codigo or "").strip()}
        if codigo_real:
            cods.add(str(codigo_real).strip())
        cods = {c for c in cods if c}
        if not cods:
            return

        placeholders = ",".join(["?"] * len(cods))
        params_cod = list(cods)

        if not eliminacion_logica and tabla == "productos":
            # Verificación adicional local antes de borrar físicamente de SQLite
            tiene_local = False
            for q_chk in (
                f"SELECT 1 FROM movimientos_inventario WHERE codigo_producto IN ({placeholders}) LIMIT 1",
                f"SELECT 1 FROM detalles_venta WHERE codigo_producto IN ({placeholders}) LIMIT 1",
            ):
                try:
                    cur.execute(q_chk, params_cod)
                    if cur.fetchone():
                        tiene_local = True
                        break
                except Exception:
                    pass
            if not tiene_local:
                cur.execute(f"DELETE FROM productos WHERE codigo IN ({placeholders})", params_cod)
                c_local.commit()
                return
        elif not eliminacion_logica and tabla == "servicios":
            cur.execute(f"DELETE FROM servicios WHERE codigo IN ({placeholders})", params_cod)
            c_local.commit()
            return

        cur.execute(f"UPDATE {tabla} SET estado = 'Eliminado' WHERE codigo IN ({placeholders})", params_cod)
        c_local.commit()
    except Exception:
        pass
    finally:
        if conn is None:
            try:
                c_local.close()
            except Exception:
                pass


def eliminar_articulo(
    id_o_codigo: Any,
    tipo_producto: Optional[str] = None,
    motivo: str = "",
    conn=None,
) -> Dict[str, Any]:
    """
    Retira un producto o servicio del catálogo activo con preservación histórica en servidor y caché local.
    """
    params: Dict[str, Any] = {}
    if tipo_producto:
        params["tipo_producto"] = str(tipo_producto).strip()
    if motivo and str(motivo).strip():
        params["motivo"] = str(motivo).strip()

    resp = api.delete(f"/inventario/articulo/{id_o_codigo}", params=params, timeout=6.0)
    data = _asegurar_respuesta_ok(resp)
    limpiar_cache_catalogo()

    res_dict = data if isinstance(data, dict) else {"ok": True, "eliminacion_logica": True}
    _sincronizar_eliminacion_sqlite(
        id_o_codigo=id_o_codigo,
        codigo_real=res_dict.get("codigo"),
        tipo_producto=res_dict.get("tipo_producto") or tipo_producto or "Fisico",
        eliminacion_logica=bool(res_dict.get("eliminacion_logica", True)),
        conn=conn,
    )
    return res_dict


# ==============================================================================
# 3. GESTIÓN DE EXISTENCIAS POR UBICACIÓN (BODEGA Y VITRINA)
# ==============================================================================

def obtener_existencias_bodega(filtro=None, categoria=None, alerta=None, conn=None) -> List[Dict[str, Any]]:
    from interface.table_filter_sorter import normalizar_texto, coincide_busqueda
    params: Dict[str, Any] = {}
    if filtro:
        params["filtro"] = str(filtro).strip()
    if categoria and categoria != "Todas":
        params["categoria"] = str(categoria).strip()
    data = None
    try:
        resp = api.get("/inventario/bodega", params=params, timeout=3.5)
        if resp.status_code == 200:
            res_json = resp.json()
            if isinstance(res_json, list):
                data = res_json
    except Exception:
        pass

    if data is None:
        cat_items = _obtener_catalogo_sqlite_fallback(tipo="Fisico", conn=conn)
        data = []
        for d in cat_items:
            sb = float(d["stock_bodega"])
            sm = float(d["stock_minimo_bodega"])
            costo = float(d["costo"])
            item = {
                "id": d["id"],
                "codigo": d["codigo"],
                "nombre": d["nombre"],
                "categoria": d["categoria"],
                "unidad_medida": d["unidad_medida"],
                "stock_bodega": sb,
                "stock_minimo_bodega": sm,
                "costo": costo,
                "valor_total_bodega": round(sb * costo, 2),
                "proveedor_nombre": d["proveedor_nombre"],
                "estado": d["estado"],
            }
            if sb <= 0:
                item["alerta_bodega"] = "Agotado en Bodega"
                item["badge_color"] = "#EF4444"
            elif sb <= sm:
                item["alerta_bodega"] = "Stock Bajo Bodega"
                item["badge_color"] = "#F59E0B"
            else:
                item["alerta_bodega"] = "Normal"
                item["badge_color"] = "#10B981"
            data.append(item)

    resultado = []
    cat_q = normalizar_texto(categoria) if (categoria and categoria != "Todas") else None
    for it in data:
        if cat_q and normalizar_texto(it.get("categoria")) != cat_q:
            continue
        if alerta and alerta != "Todos":
            alt_it = it.get("alerta_bodega", "")
            if alerta == "Normal" and alt_it != "Normal":
                continue
            elif alerta in ("Bajo Stock (Alerta)", "Bajo Stock") and "Bajo" not in alt_it:
                continue
            elif alerta in ("Agotado (0)", "Agotado") and "Agotado" not in alt_it:
                continue
        if filtro and str(filtro).strip():
            campos = [it.get("codigo"), it.get("nombre"), it.get("categoria"), it.get("proveedor_nombre")]
            if not coincide_busqueda(campos, str(filtro)):
                continue
        resultado.append(it)
    return resultado


def obtener_existencias_vitrina(filtro=None, categoria=None, alerta=None, conn=None) -> List[Dict[str, Any]]:
    from interface.table_filter_sorter import normalizar_texto, coincide_busqueda
    params: Dict[str, Any] = {}
    if filtro:
        params["filtro"] = str(filtro).strip()
    if categoria and categoria != "Todas":
        params["categoria"] = str(categoria).strip()
    data = None
    try:
        resp = api.get("/inventario/vitrina", params=params, timeout=3.5)
        if resp.status_code == 200:
            res_json = resp.json()
            if isinstance(res_json, list):
                data = res_json
    except Exception:
        pass

    if data is None:
        cat_items = _obtener_catalogo_sqlite_fallback(tipo="Fisico", conn=conn)
        data = []
        for d in cat_items:
            sv = float(d["stock_vitrina"])
            sm = float(d["stock_minimo_vitrina"])
            sb = float(d["stock_bodega"])
            precio = float(d["precio"])
            costo = float(d["costo"])
            item = {
                "id": d["id"],
                "codigo": d["codigo"],
                "nombre": d["nombre"],
                "categoria": d["categoria"],
                "unidad_medida": d["unidad_medida"],
                "stock_vitrina": sv,
                "stock_minimo_vitrina": sm,
                "stock_bodega": sb,
                "precio": precio,
                "costo": costo,
                "valor_venta_vitrina": round(sv * precio, 2),
                "estado": d["estado"],
            }
            if sv <= 0:
                if sb > 0:
                    item["alerta_vitrina"] = "Agotado (Hay en Bodega)"
                    item["badge_color"] = "#3B82F6"
                else:
                    item["alerta_vitrina"] = "Agotado Global"
                    item["badge_color"] = "#EF4444"
            elif sv <= sm:
                item["alerta_vitrina"] = "Reponer Vitrina"
                item["badge_color"] = "#F59E0B"
            else:
                item["alerta_vitrina"] = "Disponible"
                item["badge_color"] = "#10B981"
            data.append(item)

    resultado = []
    cat_q = normalizar_texto(categoria) if (categoria and categoria != "Todas") else None
    for it in data:
        if cat_q and normalizar_texto(it.get("categoria")) != cat_q:
            continue
        if alerta and alerta != "Todos":
            alt_it = it.get("alerta_vitrina", "")
            if alerta == "Disponible" and alt_it != "Disponible":
                continue
            elif alerta in ("Reponer Vitrina", "Bajo Stock (Alerta)", "Bajo Stock") and "Reponer" not in alt_it:
                continue
            elif alerta in ("Agotado (0)", "Agotado") and "Agotado" not in alt_it:
                continue
        if filtro and str(filtro).strip():
            campos = [it.get("codigo"), it.get("nombre"), it.get("categoria")]
            if not coincide_busqueda(campos, str(filtro)):
                continue
        resultado.append(it)
    return resultado


# ==============================================================================
# 4. TRASLADOS ATÓMICOS ENTRE BODEGA Y VITRINA
# ==============================================================================

def ejecutar_traslado(
    codigo_o_id,
    origen,
    destino,
    cantidad,
    usuario="Administrador",
    observaciones="",
    conn=None,
) -> Dict[str, Any]:
    payload = {
        "codigo_o_id": str(codigo_o_id),
        "origen": str(origen).strip().upper(),
        "destino": str(destino).strip().upper(),
        "cantidad": float(cantidad),
        "usuario": str(usuario or "Administrador"),
        "observaciones": str(observaciones or ""),
    }
    resp = api.post("/inventario/traslados", json=payload)
    return _asegurar_respuesta_ok(resp)


# ==============================================================================
# 5. ENTRADAS DE MERCANCÍA Y COMPRAS
# ==============================================================================

def _sincronizar_compra_local_sqlite(
    compra_id: Optional[int],
    numero_compra: str,
    proveedor_id: Optional[int],
    proveedor_nombre: str,
    doc_referencia: str,
    ubicacion_destino: str,
    usuario: str,
    observaciones: str,
    items: List[Dict[str, Any]],
    conn: Optional[sqlite3.Connection] = None,
    idempotency_key: Optional[str] = None,
):
    debo_cerrar = False
    if conn is None:
        try:
            from interface.database_manager import conectar_db
        except ImportError:
            from database_manager import conectar_db
        conn = conectar_db()
        debo_cerrar = True
    if not conn:
        return

    try:
        cur = conn.cursor()

        # Idempotencia estricta en SQLite local
        cur.execute("PRAGMA table_info(compras_inventario)")
        cols_c = [c[1] for c in cur.fetchall()]
        if idempotency_key and "idempotency_key" in cols_c:
            cur.execute("SELECT id, numero_compra, total_compra FROM compras_inventario WHERE idempotency_key = ?", (idempotency_key,))
            c_ex = cur.fetchone()
            if c_ex:
                return {"numero_compra": c_ex[1], "compra_id": c_ex[0], "total": float(c_ex[2] or 0.0), "repetido": True}

        ahora = datetime.now()
        f_str = ahora.strftime("%Y-%m-%d")
        h_str = ahora.strftime("%H:%M:%S")
        ubic = (ubicacion_destino or "BODEGA").strip().upper()
        if ubic not in ("BODEGA", "VITRINA"):
            ubic = "BODEGA"

        # Cabecera de compra con idempotency_key si existe la columna
        if "idempotency_key" in cols_c:
            cur.execute("""
                INSERT OR REPLACE INTO compras_inventario (
                    numero_compra, fecha, hora, proveedor_id, proveedor_nombre,
                    documento_referencia, ubicacion_destino, total_compra, usuario,
                    observaciones, estado, idempotency_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Recibida', ?)
            """, (
                numero_compra, f_str, h_str, proveedor_id, proveedor_nombre or "Sin Proveedor",
                doc_referencia or "", ubic, 0.0, usuario or "Administrador",
                observaciones or "", idempotency_key
            ))
        else:
            cur.execute("""
                INSERT OR REPLACE INTO compras_inventario (
                    numero_compra, fecha, hora, proveedor_id, proveedor_nombre,
                    documento_referencia, ubicacion_destino, total_compra, usuario,
                    observaciones, estado
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Recibida')
            """, (
                numero_compra, f_str, h_str, proveedor_id, proveedor_nombre or "Sin Proveedor",
                doc_referencia or "", ubic, 0.0, usuario or "Administrador",
                observaciones or ""
            ))
        cid = cur.lastrowid or compra_id

        total_compra = 0.0
        for it in items or []:
            cod = str(it.get("codigo") or it.get("codigo_producto") or "").strip()
            cant_comp = float(it.get("cantidad_comprada") or 0.0)
            factor = float(it.get("factor_conversion") or 1.0)
            if factor <= 0:
                factor = 1.0
            unid_reales = round(cant_comp * factor, 4)
            costo_empaque = float(it.get("costo_unidad_compra") or 0.0)
            costo_unit = round(costo_empaque / factor, 4) if factor > 0 else costo_empaque
            subtot = round(cant_comp * costo_empaque, 2)
            total_compra += subtot

            cur.execute("SELECT id, codigo, nombre, unidad_medida, stock_bodega, stock_vitrina, stock, costo FROM productos WHERE codigo = ? OR id = ?", (cod, it.get("producto_id") or 0))
            row_p = cur.fetchone()
            if row_p:
                pid, p_cod, p_nom, p_unid, sb_ant, sv_ant, st_ant, c_ant = row_p
                sb_ant = float(sb_ant or 0.0)
                sv_ant = float(sv_ant or 0.0)
                st_ant = float(st_ant or (sb_ant + sv_ant))

                if ubic == "BODEGA":
                    sb_des = sb_ant + unid_reales
                    sv_des = sv_ant
                else:
                    sb_des = sb_ant
                    sv_des = sv_ant + unid_reales
                st_des = sb_des + sv_des

                cur.execute("""
                    UPDATE productos SET
                        stock_bodega = ?,
                        stock_vitrina = ?,
                        stock = ?,
                        costo = CASE WHEN ? > 0 THEN ? ELSE costo END,
                        precio_costo = CASE WHEN ? > 0 THEN ? ELSE precio_costo END
                    WHERE id = ?
                """, (sb_des, sv_des, st_des, costo_unit, costo_unit, costo_unit, costo_unit, pid))

                cur.execute("""
                    INSERT INTO detalle_compras (
                        compra_id, producto_id, codigo_producto, nombre_producto,
                        unidad_compra, factor_conversion, cantidad_comprada, cantidad_unidades,
                        costo_unidad_compra, costo_unitario_convertido, subtotal
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    cid, pid, p_cod, p_nom, it.get("unidad_compra") or "Paquete",
                    factor, cant_comp, unid_reales, costo_empaque, costo_unit, subtot
                ))

                cur.execute("""
                    INSERT INTO movimientos_inventario (
                        fecha, hora, producto_id, codigo_producto, nombre_producto,
                        tipo_movimiento, tipo, cantidad, unidad_medida,
                        ubicacion_origen, ubicacion_destino,
                        stock_origen_ant, stock_origen_des,
                        stock_destino_ant, stock_destino_des,
                        stock_anterior, stock_nuevo,
                        costo_unitario, valor_total, referencia,
                        usuario, usuario_nombre, observacion, observaciones, estado
                    ) VALUES (
                        ?, ?, ?, ?, ?,
                        'COMPRA', 'COMPRA', ?, ?,
                        'PROVEEDOR', ?,
                        0.0, 0.0,
                        ?, ?,
                        ?, ?,
                        ?, ?, ?,
                        ?, ?, ?, ?, 'Completado'
                    )
                """, (
                    f_str, h_str, pid, p_cod, p_nom,
                    unid_reales, p_unid or "Unidad",
                    ubic,
                    sb_ant if ubic == "BODEGA" else sv_ant,
                    sb_des if ubic == "BODEGA" else sv_des,
                    st_ant, st_des,
                    costo_unit, subtot, numero_compra,
                    usuario, usuario, f"Entrada compra {numero_compra}", f"Entrada compra {numero_compra}"
                ))

        cur.execute("UPDATE compras_inventario SET total_compra = ? WHERE id = ? OR numero_compra = ?", (total_compra, cid, numero_compra))
        conn.commit()
        return {"numero_compra": numero_compra, "compra_id": cid, "total": total_compra}
    except Exception as e_c_sync:
        print(f"Aviso sincronizando compra localmente: {e_c_sync}")
        return {"numero_compra": numero_compra, "compra_id": compra_id or 0, "total": 0.0}
    finally:
        if debo_cerrar:
            conn.close()


def _sincronizar_ajuste_local_sqlite(
    codigo_o_id: Any,
    ubicacion: str,
    conteo_fisico: float,
    usuario: str = "Administrador",
    motivo: str = "Conteo físico",
    conn: Optional[sqlite3.Connection] = None,
    idempotency_key: Optional[str] = None
):
    debo_cerrar = False
    if conn is None:
        try:
            from interface.database_manager import conectar_db
        except ImportError:
            from database_manager import conectar_db
        conn = conectar_db()
        debo_cerrar = True
    if not conn:
        return

    try:
        cur = conn.cursor()
        if idempotency_key:
            cur.execute("SELECT nombre_producto, ubicacion_destino, stock_anterior, stock_nuevo, cantidad, tipo FROM movimientos_inventario WHERE idempotency_key = ?", (idempotency_key,))
            prev = cur.fetchone()
            if prev:
                return {
                    "producto": prev[0],
                    "ubicacion": prev[1],
                    "stock_anterior": prev[2],
                    "stock_nuevo": prev[3],
                    "diferencia": prev[4] if prev[5] == "AJUSTE_POSITIVO" else -prev[4],
                    "tipo_ajuste": prev[5],
                    "repetido": True,
                }

        ahora = datetime.now()
        f_str = ahora.strftime("%Y-%m-%d")
        h_str = ahora.strftime("%H:%M:%S")
        ubic = (ubicacion or "BODEGA").strip().upper()
        if ubic not in ("BODEGA", "VITRINA"):
            ubic = "BODEGA"

        cur.execute("SELECT id, codigo, nombre, unidad_medida, stock_bodega, stock_vitrina, stock, costo FROM productos WHERE codigo = ? OR id = ?", (str(codigo_o_id), int(codigo_o_id) if str(codigo_o_id).isdigit() else -1))
        row = cur.fetchone()
        if row:
            pid, cod, nom, unid, sb, sv, st, costo = row
            sb = float(sb or 0.0)
            sv = float(sv or 0.0)
            st = float(st or (sb + sv))
            costo = float(costo or 0.0)

            if ubic == "BODEGA":
                s_ant = sb
                s_des = float(conteo_fisico)
                sb_des = s_des
                sv_des = sv
            else:
                s_ant = sv
                s_des = float(conteo_fisico)
                sb_des = sb
                sv_des = s_des
            st_des = sb_des + sv_des
            dif = round(s_des - s_ant, 4)

            cur.execute("""
                UPDATE productos SET
                    stock_bodega = ?,
                    stock_vitrina = ?,
                    stock = ?
                WHERE id = ?
            """, (sb_des, sv_des, st_des, pid))

            cur.execute("""
                INSERT INTO movimientos_inventario (
                    fecha, hora, producto_id, codigo_producto, nombre_producto,
                    tipo_movimiento, tipo, cantidad, unidad_medida,
                    ubicacion_origen, ubicacion_destino,
                    stock_origen_ant, stock_origen_des,
                    stock_destino_ant, stock_destino_des,
                    stock_anterior, stock_nuevo,
                    costo_unitario, valor_total, referencia,
                    usuario, usuario_nombre, observacion, observaciones, estado,
                    idempotency_key
                ) VALUES (
                    ?, ?, ?, ?, ?,
                    'AJUSTE_CONTEO', 'AJUSTE_CONTEO', ?, ?,
                    ?, ?,
                    ?, ?,
                    ?, ?,
                    ?, ?,
                    ?, ?, 'AJUSTE-FISICO',
                    ?, ?, ?, ?, 'Completado',
                    ?
                )
            """, (
                f_str, h_str, pid, cod, nom,
                abs(dif), unid or "Unidad",
                ubic, ubic,
                s_ant, s_des,
                s_ant, s_des,
                st, st_des,
                costo, round(abs(dif) * costo, 2),
                usuario, usuario, motivo, motivo,
                idempotency_key
            ))
            conn.commit()
            return {
                "producto": nom,
                "ubicacion": ubic,
                "stock_anterior": s_ant,
                "stock_nuevo": s_des,
                "diferencia": dif,
                "tipo_ajuste": "AJUSTE_POSITIVO" if dif > 0 else "AJUSTE_NEGATIVO"
            }
        return {"mensaje": "Artículo no encontrado en base local"}
    except Exception as e_a_sync:
        print(f"Aviso sincronizando ajuste localmente: {e_a_sync}")
        return {"mensaje": f"Error local: {e_a_sync}"}
    finally:
        if debo_cerrar:
            conn.close()


def registrar_compra_entrada(
    proveedor_id,
    proveedor_nombre,
    doc_referencia,
    items,
    ubicacion_destino="BODEGA",
    usuario="Administrador",
    observaciones="",
    conn=None,
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    idem_key = str(idempotency_key or f"cmp-{uuid.uuid4()}")
    payload = {
        "proveedor_id": proveedor_id,
        "proveedor_nombre": str(proveedor_nombre or "Sin Proveedor"),
        "doc_referencia": str(doc_referencia or ""),
        "ubicacion_destino": str(ubicacion_destino or "BODEGA").upper(),
        "usuario": str(usuario or "Administrador"),
        "observaciones": str(observaciones or ""),
        "items": items or [],
        "idempotency_key": idem_key,
    }
    res = None
    es_error_red = False
    try:
        if api and api.esta_disponible():
            resp = api.post("/inventario/compras", json=payload)
            if resp.status_code in (200, 201):
                res = resp.json()
            elif getattr(resp, "is_network_error", False) or resp.status_code in (502, 503, 504):
                es_error_red = True
            else:
                # Error de validación de negocio (400, 422, etc.)
                raise ValueError(_extraer_error_api(resp))
        else:
            es_error_red = True
    except ValueError:
        raise
    except Exception as e_api:
        es_error_red = True
        print(f"Aviso comunicando compra al servidor central: {e_api}")

    if res:
        try:
            _sincronizar_compra_local_sqlite(
                compra_id=res.get("compra_id"),
                numero_compra=res.get("numero_compra", "COMPRA-NUEVA"),
                proveedor_id=proveedor_id,
                proveedor_nombre=proveedor_nombre,
                doc_referencia=doc_referencia,
                ubicacion_destino=ubicacion_destino,
                usuario=usuario,
                observaciones=observaciones,
                items=items,
                conn=conn,
                idempotency_key=idem_key
            )
        except Exception as e_s:
            print(f"Aviso sincronizando compra local: {e_s}")
        return res

    # Modo Offline-First: persistencia local inmediata y encolado transparente
    num_compra_local = f"CMP-LOCAL-{int(datetime.now().timestamp() * 1000) % 1000000:06d}"
    res_local = _sincronizar_compra_local_sqlite(
        compra_id=None,
        numero_compra=num_compra_local,
        proveedor_id=proveedor_id,
        proveedor_nombre=proveedor_nombre,
        doc_referencia=doc_referencia,
        ubicacion_destino=ubicacion_destino,
        usuario=usuario,
        observaciones=observaciones,
        items=items,
        conn=conn,
        idempotency_key=idem_key
    )
    try:
        from interface.sync_manager import SyncManager, OP_MOV_INVENTARIO
        SyncManager().encolar_operacion(
            tipo_operacion=OP_MOV_INVENTARIO,
            payload={"subtipo": "COMPRA_ENTRADA", **payload, "numero_compra": num_compra_local},
            usuario=usuario,
            conn=conn
        )
    except Exception as e_q:
        print(f"Aviso encolando compra en cola_sincronizacion: {e_q}")
    return res_local


def obtener_detalle_compra(compra_id, conn=None) -> Optional[Dict[str, Any]]:
    resp = api.get(f"/inventario/compras/{int(compra_id)}")
    if resp.status_code == 200:
        return resp.json()
    return None


def editar_compra(
    compra_id,
    proveedor_id,
    proveedor_nombre,
    doc_referencia,
    items,
    ubicacion_destino="BODEGA",
    usuario="Administrador",
    observaciones="",
    conn=None,
) -> Dict[str, Any]:
    payload = {
        "proveedor_id": proveedor_id,
        "proveedor_nombre": str(proveedor_nombre or "Sin Proveedor"),
        "doc_referencia": str(doc_referencia or ""),
        "ubicacion_destino": str(ubicacion_destino or "BODEGA").upper(),
        "usuario": str(usuario or "Administrador"),
        "observaciones": str(observaciones or ""),
        "items": items or [],
    }
    resp = api.put(f"/inventario/compras/{int(compra_id)}", json=payload)
    return _asegurar_respuesta_ok(resp)


def eliminar_compra(compra_id, usuario="Administrador", conn=None) -> Dict[str, Any]:
    resp = api.delete(f"/inventario/compras/{int(compra_id)}", params={"usuario": str(usuario or "Administrador")})
    return _asegurar_respuesta_ok(resp)


# ==============================================================================
# 6. AJUSTES DE INVENTARIO POR CONTEO FÍSICO
# ==============================================================================

def registrar_ajuste_inventario(
    codigo_o_id,
    ubicacion,
    conteo_fisico,
    usuario="Administrador",
    motivo="Conteo físico",
    conn=None,
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    idem_key = str(idempotency_key or f"ajuste-{uuid.uuid4()}")
    payload = {
        "codigo_o_id": str(codigo_o_id),
        "ubicacion": str(ubicacion).strip().upper(),
        "conteo_fisico": float(conteo_fisico),
        "usuario": str(usuario or "Administrador"),
        "motivo": str(motivo or "Conteo físico"),
        "idempotency_key": idem_key,
    }
    res = None
    es_error_red = False
    try:
        if api and api.esta_disponible():
            resp = api.post("/inventario/ajustes", json=payload)
            if resp.status_code in (200, 201):
                res = resp.json()
            elif getattr(resp, "is_network_error", False) or resp.status_code in (502, 503, 504):
                es_error_red = True
            else:
                raise ValueError(_extraer_error_api(resp))
        else:
            es_error_red = True
    except ValueError:
        raise
    except Exception as e_api:
        es_error_red = True
        print(f"Aviso comunicando ajuste al servidor central: {e_api}")

    if res:
        try:
            _sincronizar_ajuste_local_sqlite(
                codigo_o_id=codigo_o_id,
                ubicacion=ubicacion,
                conteo_fisico=conteo_fisico,
                usuario=usuario,
                motivo=motivo,
                conn=conn,
                idempotency_key=idem_key
            )
        except Exception as e_s:
            print(f"Aviso sincronizando ajuste local: {e_s}")
        return res

    # Modo Offline-First: ajuste local inmediato y encolado en cola_sincronizacion
    res_local = _sincronizar_ajuste_local_sqlite(
        codigo_o_id=codigo_o_id,
        ubicacion=ubicacion,
        conteo_fisico=conteo_fisico,
        usuario=usuario,
        motivo=motivo,
        conn=conn,
        idempotency_key=idem_key
    )
    try:
        from interface.sync_manager import SyncManager, OP_MOV_INVENTARIO
        SyncManager().encolar_operacion(
            tipo_operacion=OP_MOV_INVENTARIO,
            payload={"subtipo": "AJUSTE_CONTEO", **payload},
            usuario=usuario,
            conn=conn
        )
    except Exception as e_q:
        print(f"Aviso encolando ajuste en cola_sincronizacion: {e_q}")
    return res_local


# ==============================================================================
# 7. HISTORIAL KÁRDEX COMPLETO Y TRAZABILIDAD
# ==============================================================================

def obtener_kardex(
    filtro_codigo=None,
    tipo_movimiento=None,
    fecha_inicio=None,
    fecha_fin=None,
    limit=200,
    conn=None,
) -> List[Dict[str, Any]]:
    params: Dict[str, Any] = {"limit": int(limit or 200)}
    if filtro_codigo:
        params["filtro_codigo"] = str(filtro_codigo).strip()
    if tipo_movimiento and tipo_movimiento != "Todos":
        params["tipo_movimiento"] = str(tipo_movimiento).strip()
    if fecha_inicio:
        params["fecha_inicio"] = str(fecha_inicio).strip()
    if fecha_fin:
        params["fecha_fin"] = str(fecha_fin).strip()
    resp = api.get("/inventario/kardex", params=params)
    if resp.status_code == 200:
        data = resp.json()
        return data if isinstance(data, list) else []
    return []


def obtener_historial_traslados(limit=100, conn=None) -> List[Dict[str, Any]]:
    resp = api.get("/inventario/traslados", params={"limit": int(limit or 100)})
    if resp.status_code == 200:
        data = resp.json()
        return data if isinstance(data, list) else []
    return []


def obtener_historial_compras(limit=100, conn=None) -> List[Dict[str, Any]]:
    resp = api.get("/inventario/compras", params={"limit": int(limit or 100)})
    if resp.status_code == 200:
        data = resp.json()
        return data if isinstance(data, list) else []
    return []


# ==============================================================================
# 8. ALERTAS E INDICADORES EN TIEMPO REAL
# ==============================================================================

def obtener_alertas_inventario(conn=None) -> Dict[str, Any]:
    resp = api.get("/inventario/alertas")
    if resp.status_code == 200:
        return resp.json()
    return {
        "bajo_vitrina": [],
        "bajo_bodega": [],
        "agotados_globales": [],
        "total_alertas": 0,
    }


def obtener_resumen_indicadores(conn=None) -> Dict[str, Any]:
    resp = api.get("/inventario/resumen-indicadores")
    if resp.status_code == 200:
        return resp.json()
    return {
        "total_articulos": 0,
        "total_fisicos": 0,
        "total_servicios": 0,
        "unidades_bodega": 0.0,
        "unidades_vitrina": 0.0,
        "unidades_totales": 0.0,
        "valor_bodega_costo": 0.0,
        "valor_vitrina_costo": 0.0,
        "valor_vitrina_venta": 0.0,
        "valor_inventario_total": 0.0,
        "alertas_bajo_vitrina": 0,
        "alertas_bajo_bodega": 0,
        "alertas_agotados": 0,
        "total_alertas": 0,
    }


# ==============================================================================
# 9. HISTORIAL DE VENTAS POR PRODUCTO EN CATÁLOGO (SOLO LECTURA)
# ==============================================================================

def _normalizar_fecha_historial(fecha_raw: Optional[str], campo: str = "fecha") -> Optional[str]:
    if fecha_raw is None:
        return None
    txt = str(fecha_raw).strip()
    if not txt:
        return None
    norm = txt
    if "/" in txt:
        partes = txt.split("/")
        if len(partes) == 3 and len(partes[2]) == 4:
            norm = f"{partes[2]}-{partes[1].zfill(2)}-{partes[0].zfill(2)}"
        elif len(partes) == 3 and len(partes[0]) == 4:
            norm = f"{partes[0]}-{partes[1].zfill(2)}-{partes[2].zfill(2)}"
    elif "-" in txt:
        partes = txt.split("-")
        if len(partes) == 3:
            if len(partes[0]) == 4:
                norm = f"{partes[0]}-{partes[1].zfill(2)}-{partes[2].zfill(2)}"
            elif len(partes[2]) == 4:
                norm = f"{partes[2]}-{partes[1].zfill(2)}-{partes[0].zfill(2)}"
    norm = norm[:10]
    try:
        datetime.strptime(norm, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"Formato inválido en {campo}: '{fecha_raw}'. Use AAAA-MM-DD o DD/MM/AAAA.")
    return norm


def _obtener_historial_ventas_producto_sqlite(
    codigo: Optional[str] = None,
    producto_id: Optional[int] = None,
    tipo_producto: Optional[str] = None,
    fecha_inicio: Optional[str] = None,
    fecha_fin: Optional[str] = None,
    conn=None,
) -> Dict[str, Any]:
    cod_clean = str(codigo or "").strip()
    tipo_req = str(tipo_producto or "").strip().lower()

    if not cod_clean and not producto_id:
        raise ValueError("Debe indicar el código o identificador del producto a consultar.")

    f_ini = _normalizar_fecha_historial(fecha_inicio, "fecha inicial")
    f_fin = _normalizar_fecha_historial(fecha_fin, "fecha final")
    if f_ini and f_fin and f_ini > f_fin:
        raise ValueError("La fecha inicial no puede ser mayor que la fecha final.")

    cerrar = False
    if conn is None:
        try:
            from interface.database_manager import conectar_db
        except ImportError:
            from database_manager import conectar_db
        conn = conectar_db()
        cerrar = True

    if conn is None:
        raise RuntimeError("No se pudo establecer conexión con la base de datos local.")

    try:
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tablas = {r[0] for r in cur.fetchall()}

        # 1. Resolver producto o servicio desde la base de datos local
        art_info = None
        if "servicios" in tablas and (tipo_req == "servicio" or not tipo_req):
            cur.execute("PRAGMA table_info(servicios)")
            s_cols = {r[1] for r in cur.fetchall()}
            col_sp = "precio" if "precio" in s_cols else ("precio_venta" if "precio_venta" in s_cols else "0.0")
            col_sc = "categoria" if "categoria" in s_cols else "'Servicios'"
            col_su = "unidad_medida" if "unidad_medida" in s_cols else "'Servicio'"
            if tipo_req == "servicio":
                if producto_id:
                    cur.execute(
                        f"SELECT id, codigo, nombre, {col_sc}, {col_su}, {col_sp} FROM servicios WHERE id = ?",
                        (int(producto_id),),
                    )
                    row_s = cur.fetchone()
                    if row_s:
                        art_info = {
                            "id": row_s[0],
                            "codigo": str(row_s[1] or cod_clean),
                            "nombre": str(row_s[2] or ""),
                            "categoria": str(row_s[3] or "Servicios"),
                            "tipo_producto": "Servicio",
                            "unidad_medida": str(row_s[4] or "Servicio"),
                            "precio_actual": float(row_s[5] or 0.0),
                        }
                if not art_info and cod_clean:
                    cur.execute(
                        f"SELECT id, codigo, nombre, {col_sc}, {col_su}, {col_sp} FROM servicios WHERE codigo = ?",
                        (cod_clean,),
                    )
                    row_s = cur.fetchone()
                    if row_s:
                        art_info = {
                            "id": row_s[0],
                            "codigo": str(row_s[1] or cod_clean),
                            "nombre": str(row_s[2] or ""),
                            "categoria": str(row_s[3] or "Servicios"),
                            "tipo_producto": "Servicio",
                            "unidad_medida": str(row_s[4] or "Servicio"),
                            "precio_actual": float(row_s[5] or 0.0),
                        }

        if not art_info and "productos" in tablas:
            cur.execute("PRAGMA table_info(productos)")
            p_cols = {r[1] for r in cur.fetchall()}
            col_pp = "precio" if "precio" in p_cols else ("precio_venta" if "precio_venta" in p_cols else "0.0")
            col_pc = "categoria" if "categoria" in p_cols else "'General'"
            col_pu = "unidad_medida" if "unidad_medida" in p_cols else "'Unidad'"
            col_pt = "tipo_producto" if "tipo_producto" in p_cols else "'Fisico'"

            row_p = None
            if cod_clean:
                cod_z = cod_clean.zfill(5) if cod_clean.isdigit() else cod_clean
                cur.execute(
                    f"SELECT id, codigo, nombre, {col_pc}, {col_pu}, {col_pp}, {col_pt} FROM productos WHERE codigo IN (?, ?)",
                    (cod_clean, cod_z),
                )
                row_p = cur.fetchone()
            if not row_p and producto_id and tipo_req != "servicio":
                cur.execute(
                    f"SELECT id, codigo, nombre, {col_pc}, {col_pu}, {col_pp}, {col_pt} FROM productos WHERE id = ?",
                    (int(producto_id),),
                )
                row_p = cur.fetchone()

            if row_p:
                t_raw = str(row_p[6] or "Fisico").strip()
                t_norm = "Servicio" if t_raw.lower() == "servicio" else "Fisico"
                art_info = {
                    "id": row_p[0],
                    "codigo": str(row_p[1] or cod_clean),
                    "nombre": str(row_p[2] or ""),
                    "categoria": str(row_p[3] or ("Servicios" if t_norm == "Servicio" else "General")),
                    "tipo_producto": t_norm,
                    "unidad_medida": str(row_p[4] or ("Servicio" if t_norm == "Servicio" else "Unidad")),
                    "precio_actual": float(row_p[5] or 0.0),
                }

        if not art_info and "servicios" in tablas and cod_clean:
            cur.execute("PRAGMA table_info(servicios)")
            s_cols = {r[1] for r in cur.fetchall()}
            col_sp = "precio" if "precio" in s_cols else ("precio_venta" if "precio_venta" in s_cols else "0.0")
            col_sc = "categoria" if "categoria" in s_cols else "'Servicios'"
            col_su = "unidad_medida" if "unidad_medida" in s_cols else "'Servicio'"
            cur.execute(
                f"SELECT id, codigo, nombre, {col_sc}, {col_su}, {col_sp} FROM servicios WHERE codigo = ?",
                (cod_clean,),
            )
            row_s = cur.fetchone()
            if row_s:
                art_info = {
                    "id": row_s[0],
                    "codigo": str(row_s[1] or cod_clean),
                    "nombre": str(row_s[2] or ""),
                    "categoria": str(row_s[3] or "Servicios"),
                    "tipo_producto": "Servicio",
                    "unidad_medida": str(row_s[4] or "Servicio"),
                    "precio_actual": float(row_s[5] or 0.0),
                }

        if not art_info:
            raise ValueError(f"El artículo '{cod_clean or producto_id}' no existe en el catálogo de la base de datos.")

        art_id = art_info["id"]
        art_cod = art_info["codigo"]
        art_tipo = art_info["tipo_producto"]
        art_unid = art_info["unidad_medida"]
        art_precio = art_info["precio_actual"]

        cods_equiv = {art_cod}
        if cod_clean:
            cods_equiv.add(cod_clean)
        if art_cod.isdigit():
            cods_equiv.add(art_cod.zfill(5))
            cods_equiv.add(str(int(art_cod)))
        cods_list = list(cods_equiv)

        registros: List[Dict[str, Any]] = []
        unidades_efectivas = 0.0
        dinero_efectivo = 0.0
        ventas_efectivas_ids = set()
        transacciones_anuladas = set()
        seen_det_ids = set()

        estados_anulados = {"anulada", "anulado", "cancelada", "cancelado"}
        estados_devolucion = {"devuelta", "devuelto", "devolucion", "devolución", "reversada", "reversado"}

        # 2. Detectar esquema de ventas y detalles (esquema servidor `detalles_venta` vs esquema local `detalle_ventas`)
        usa_esquema_servidor = "detalles_venta" in tablas and "ventas" in tablas
        usa_esquema_local = "detalle_ventas" in tablas and "ventas" in tablas

        cur.execute("PRAGMA table_info(ventas)")
        v_cols = {r[1] for r in cur.fetchall()} if "ventas" in tablas else set()

        if usa_esquema_servidor and "id" in v_cols:
            f_expr = "SUBSTR(COALESCE(NULLIF(TRIM(v.fecha), ''), CAST(v.created_at AS TEXT), ''), 1, 10)"
            h_expr = "COALESCE(NULLIF(TRIM(v.hora), ''), SUBSTR(CAST(v.created_at AS TEXT), 12, 8), '')"
            num_expr = "COALESCE(NULLIF(TRIM(v.numero), ''), '')"
            op_expr = "COALESCE(NULLIF(TRIM(v.operario_nombre), ''), 'Administrador')"
            met_expr = "COALESCE(NULLIF(TRIM(v.metodo_pago_principal), ''), 'Efectivo')"
            est_expr = "COALESCE(NULLIF(TRIM(v.estado), ''), 'Completada')"
            desc_v_expr = "COALESCE(v.descuento, 0.0)" if "descuento" in v_cols else "0.0"
            sub_v_expr = "COALESCE(v.subtotal, 0.0)" if "subtotal" in v_cols else "0.0"
            tot_v_expr = "COALESCE(v.total, 0.0)" if "total" in v_cols else "0.0"
            mot_expr = "COALESCE(v.motivo_anulacion, '')" if "motivo_anulacion" in v_cols else "''"

            ph = ",".join("?" for _ in cods_list)
            params_q: List[Any] = []
            if art_tipo == "Servicio":
                where_it = f"(LOWER(COALESCE(dv.tipo_item, '')) = 'servicio' AND (dv.item_id = ? OR dv.item_codigo IN ({ph})))"
                params_q.extend([art_id] + cods_list)
            else:
                where_it = f"(LOWER(COALESCE(dv.tipo_item, 'producto')) IN ('producto', 'fisico', 'productos', '') AND (dv.item_id = ? OR dv.item_codigo IN ({ph})))"
                params_q.extend([art_id] + cods_list)

            where_clauses = [where_it, f"LOWER({est_expr}) != 'pendiente_caja'"]
            if f_ini:
                where_clauses.append(f"{f_expr} >= ?")
                params_q.append(f_ini)
            if f_fin:
                where_clauses.append(f"{f_expr} <= ?")
                params_q.append(f_fin)

            sql_q = f"""
                SELECT dv.id, v.id, {f_expr} as f_ef, {h_expr} as h_ef, {num_expr} as num_fac,
                       dv.cantidad, COALESCE(dv.precio_vendido, dv.precio_original, 0.0),
                       COALESCE(dv.descuento, 0.0), COALESCE(dv.subtotal, 0.0),
                       {met_expr}, {op_expr}, {est_expr}, {desc_v_expr}, {sub_v_expr}, {tot_v_expr}, {mot_expr}
                FROM detalles_venta dv
                JOIN ventas v ON dv.venta_id = v.id
                WHERE {' AND '.join(where_clauses)}
                ORDER BY f_ef DESC, h_ef DESC, v.id DESC, dv.id ASC
            """
            cur.execute(sql_q, params_q)
            raw_rows = cur.fetchall()

            pagos_map: Dict[int, List[str]] = {}
            if "pagos" in tablas and raw_rows:
                v_ids = list({r[1] for r in raw_rows})
                ph_v = ",".join("?" for _ in v_ids)
                cur.execute(f"SELECT venta_id, metodo FROM pagos WHERE venta_id IN ({ph_v}) ORDER BY id ASC", v_ids)
                for vid_p, met_p in cur.fetchall():
                    m_s = str(met_p or "").strip()
                    if m_s and m_s not in pagos_map.setdefault(vid_p, []):
                        pagos_map[vid_p].append(m_s)

        elif usa_esquema_local:
            cur.execute("PRAGMA table_info(detalle_ventas)")
            d_cols = {r[1] for r in cur.fetchall()}

            pk_v = "id_venta" if "id_venta" in v_cols else "id"
            pk_d = "id_detalle" if "id_detalle" in d_cols else "id"
            fk_d = "id_venta" if "id_venta" in d_cols else "venta_id"

            f_cands = [f"NULLIF(TRIM(v.{c}), '')" for c in ("fecha_venta", "fecha", "fecha_registro") if c in v_cols]
            f_expr = f"SUBSTR(COALESCE({', '.join(f_cands)}, ''), 1, 10)" if f_cands else "''"
            h_cands = [f"NULLIF(TRIM(v.{c}), '')" for c in ("hora_venta", "hora") if c in v_cols]
            h_expr = f"COALESCE({', '.join(h_cands)}, '')" if h_cands else "''"
            num_cands = [f"NULLIF(TRIM(v.{c}), '')" for c in ("numero_factura", "numero") if c in v_cols]
            num_expr = f"COALESCE({', '.join(num_cands)}, '')" if num_cands else "''"
            op_cands = [f"NULLIF(TRIM(v.{c}), '')" for c in ("operario", "operario_nombre") if c in v_cols]
            op_expr = f"COALESCE({', '.join(op_cands)}, 'Administrador')" if op_cands else "'Administrador'"
            met_cands = [f"NULLIF(TRIM(v.{c}), '')" for c in ("metodo_pago", "metodo_pago_principal") if c in v_cols]
            met_expr = f"COALESCE({', '.join(met_cands)}, 'Efectivo')" if met_cands else "'Efectivo'"
            est_expr = "COALESCE(NULLIF(TRIM(v.estado), ''), 'Completada')" if "estado" in v_cols else "'Completada'"
            desc_v_expr = "COALESCE(v.descuento_total, 0.0)" if "descuento_total" in v_cols else ("COALESCE(v.descuento, 0.0)" if "descuento" in v_cols else "0.0")
            tot_col = "total_venta" if "total_venta" in v_cols else ("total" if "total" in v_cols else None)
            tot_v_expr = f"COALESCE(v.{tot_col}, 0.0)" if tot_col else "0.0"
            sub_v_expr = "COALESCE(v.subtotal, 0.0)" if "subtotal" in v_cols else f"({tot_v_expr} + {desc_v_expr})"
            mot_expr = "COALESCE(v.motivo_anulacion, '')" if "motivo_anulacion" in v_cols else "''"

            cod_d_col = "codigo_producto" if "codigo_producto" in d_cols else "item_codigo"
            pu_d_col = "precio_unitario" if "precio_unitario" in d_cols else "precio_vendido"
            desc_d_expr = "COALESCE(dv.descuento, 0.0)" if "descuento" in d_cols else "0.0"

            ph = ",".join("?" for _ in cods_list)
            params_q = list(cods_list)
            where_clauses = [f"dv.{cod_d_col} IN ({ph})", f"LOWER({est_expr}) != 'pendiente_caja'"]
            if f_ini:
                where_clauses.append(f"{f_expr} >= ?")
                params_q.append(f_ini)
            if f_fin:
                where_clauses.append(f"{f_expr} <= ?")
                params_q.append(f_fin)

            sql_q = f"""
                SELECT dv.{pk_d}, v.{pk_v}, {f_expr} as f_ef, {h_expr} as h_ef, {num_expr} as num_fac,
                       dv.cantidad, COALESCE(dv.{pu_d_col}, 0.0),
                       {desc_d_expr}, COALESCE(dv.subtotal, 0.0),
                       {met_expr}, {op_expr}, {est_expr}, {desc_v_expr}, {sub_v_expr}, {tot_v_expr}, {mot_expr}
                FROM detalle_ventas dv
                JOIN ventas v ON dv.{fk_d} = v.{pk_v}
                WHERE {' AND '.join(where_clauses)}
                ORDER BY f_ef DESC, h_ef DESC, v.{pk_v} DESC, dv.{pk_d} ASC
            """
            cur.execute(sql_q, params_q)
            raw_rows = cur.fetchall()

            pagos_map = {}
            if "pagos_venta" in tablas and raw_rows:
                v_ids = list({r[1] for r in raw_rows})
                ph_v = ",".join("?" for _ in v_ids)
                cur.execute(
                    f"SELECT id_venta, metodo_pago FROM pagos_venta WHERE id_venta IN ({ph_v}) ORDER BY id_pago ASC",
                    v_ids,
                )
                for vid_p, met_p in cur.fetchall():
                    m_s = str(met_p or "").strip()
                    if m_s and m_s not in pagos_map.setdefault(vid_p, []):
                        pagos_map[vid_p].append(m_s)
        else:
            raw_rows = []
            pagos_map = {}

        for row in raw_rows:
            (
                det_id, vid, f_ef, h_ef, num_fac_raw,
                cant_raw, pu_raw, desc_d_raw, sub_d_raw,
                met_raw, op_raw, est_raw, desc_v_raw, sub_v_raw, tot_v_raw, mot_raw
            ) = row
            if det_id in seen_det_ids:
                continue
            seen_det_ids.add(det_id)

            num_fac = str(num_fac_raw or "").strip() or f"V-{int(vid):06d}"
            metodos_p = pagos_map.get(vid, [])
            if len(metodos_p) > 1:
                metodo_display = f"Mixto ({' + '.join(metodos_p)})"
            elif len(metodos_p) == 1:
                metodo_display = metodos_p[0]
            else:
                metodo_display = str(met_raw or "Efectivo").strip() or "Efectivo"

            cant = float(cant_raw or 0.0)
            precio_unit = round(float(pu_raw or 0.0), 2)
            sub_raw = round(float(sub_d_raw or 0.0), 2)
            desc_det = round(float(desc_d_raw or 0.0), 2)
            desc_v = round(float(desc_v_raw or 0.0), 2)
            sub_v = round(float(sub_v_raw or 0.0), 2)
            tot_v = round(float(tot_v_raw or 0.0), 2)
            bruto_linea = round(precio_unit * abs(cant), 2)

            if desc_det > 0:
                descuento_linea = desc_det
                if abs((bruto_linea - descuento_linea) - abs(sub_raw)) <= 0.05:
                    total_linea = abs(sub_raw)
                elif abs(bruto_linea - abs(sub_raw)) <= 0.05:
                    total_linea = max(0.0, round(abs(sub_raw) - descuento_linea, 2))
                else:
                    total_linea = abs(sub_raw)
            elif desc_v > 0 and sub_v > 0 and abs(sub_raw) > 0:
                prop = min(1.0, abs(sub_raw) / sub_v)
                descuento_linea = round(desc_v * prop, 2)
                if abs(sub_v - desc_v - tot_v) <= 0.05 and abs(bruto_linea - abs(sub_raw)) <= 0.05:
                    total_linea = max(0.0, round(abs(sub_raw) - descuento_linea, 2))
                else:
                    total_linea = abs(sub_raw)
            else:
                descuento_linea = 0.0
                total_linea = abs(sub_raw)

            est_clean = str(est_raw or "Completada").strip()
            est_low = est_clean.lower()
            es_anulada = est_low in estados_anulados
            es_dev_estado = est_low in estados_devolucion
            es_dev_linea = cant < 0 or sub_raw < 0

            if es_anulada:
                tipo_op = "ANULADA"
                estado_display = "Anulada"
                es_efectiva = False
                transacciones_anuladas.add(vid)
                cant_out = abs(cant)
                tot_out = total_linea
            elif es_dev_estado:
                tipo_op = "DEVOLUCION"
                estado_display = "Devuelta"
                es_efectiva = False
                transacciones_anuladas.add(vid)
                cant_out = -abs(cant)
                tot_out = -total_linea
            elif es_dev_linea:
                tipo_op = "DEVOLUCION"
                estado_display = "Devolución"
                es_efectiva = True
                cant_out = -abs(cant)
                tot_out = -total_linea
                unidades_efectivas = round(unidades_efectivas + cant_out, 4)
                dinero_efectivo = round(dinero_efectivo + tot_out, 2)
            else:
                tipo_op = "VENTA"
                estado_display = est_clean
                es_efectiva = True
                cant_out = cant
                tot_out = total_linea
                unidades_efectivas = round(unidades_efectivas + cant_out, 4)
                dinero_efectivo = round(dinero_efectivo + tot_out, 2)
                ventas_efectivas_ids.add(vid)

            registros.append(
                {
                    "detalle_id": det_id,
                    "venta_id": vid,
                    "fecha": str(f_ef or ""),
                    "hora": str(h_ef or ""),
                    "numero_factura": num_fac,
                    "cantidad": cant_out,
                    "unidad_medida": art_unid,
                    "precio_unitario": precio_unit,
                    "descuento": descuento_linea,
                    "total_vendido": tot_out,
                    "metodo_pago": metodo_display,
                    "vendedor": str(op_raw or "Administrador").strip() or "Administrador",
                    "estado": estado_display,
                    "tipo_operacion": tipo_op,
                    "es_efectiva": es_efectiva,
                    "motivo_anulacion": str(mot_raw or ""),
                }
            )

        # 3. Devoluciones independientes en Kárdex (excluyendo ANULACION-* y EDIT-REV-*)
        if art_tipo == "Fisico" and "movimientos_inventario" in tablas:
            cur.execute("PRAGMA table_info(movimientos_inventario)")
            m_cols = {r[1] for r in cur.fetchall()}
            t_cands = [c for c in ("tipo", "tipo_movimiento") if c in m_cols]
            t_expr = f"UPPER(COALESCE({', '.join(t_cands)}, ''))" if t_cands else "''"
            u_cands = [f"NULLIF(TRIM({c}), '')" for c in ("usuario_nombre", "usuario") if c in m_cols]
            u_expr = f"COALESCE({', '.join(u_cands)}, 'Administrador')" if u_cands else "'Administrador'"
            o_cands = [f"NULLIF(TRIM({c}), '')" for c in ("observacion", "observaciones") if c in m_cols]
            o_expr = f"COALESCE({', '.join(o_cands)}, '')" if o_cands else "''"
            fm_expr = "SUBSTR(COALESCE(NULLIF(TRIM(fecha), ''), ''), 1, 10)"

            ph = ",".join("?" for _ in cods_list)
            params_m: List[Any] = [art_id] + cods_list
            w_m = [f"(producto_id = ? OR codigo_producto IN ({ph}))", f"{t_expr} = 'DEVOLUCION_VENTA'"]
            if f_ini:
                w_m.append(f"{fm_expr} >= ?")
                params_m.append(f_ini)
            if f_fin:
                w_m.append(f"{fm_expr} <= ?")
                params_m.append(f_fin)

            cur.execute(
                f"""
                SELECT id, {fm_expr} as f_m, COALESCE(hora, ''), cantidad, COALESCE(unidad_medida, ''),
                       COALESCE(costo_unitario, 0.0), COALESCE(referencia, ''), {u_expr}, {o_expr}
                FROM movimientos_inventario
                WHERE {' AND '.join(w_m)}
                ORDER BY f_m DESC, id DESC
                """,
                params_m,
            )
            devs_rows = cur.fetchall()
            for mid, f_m, h_m, c_dev_raw, u_m, cu_m, ref_m, usu_m, obs_m in devs_rows:
                ref_up = str(ref_m or "").strip().upper()
                obs_up = str(obs_m or "").strip().upper()
                if (
                    ref_up.startswith("ANULACION-")
                    or ref_up.startswith("EDIT-REV-")
                    or "ANULACIÓN DE VENTA" in obs_up
                    or "ANULACION DE VENTA" in obs_up
                    or "REVERSO POR EDICIÓN" in obs_up
                    or "REVERSO POR EDICION" in obs_up
                ):
                    continue
                cant_dev = abs(float(c_dev_raw or 0.0))
                if cant_dev <= 0:
                    continue
                pu_match = None
                for reg_prev in registros:
                    fac_prev = str(reg_prev.get("numero_factura") or "").upper()
                    if fac_prev and fac_prev in ref_up:
                        pu_match = float(reg_prev.get("precio_unitario") or 0.0)
                        break
                pu_dev = round(float(pu_match if pu_match is not None else (art_precio or cu_m or 0.0)), 2)
                val_dev = round(pu_dev * cant_dev, 2)
                unidades_efectivas = round(unidades_efectivas - cant_dev, 4)
                dinero_efectivo = round(dinero_efectivo - val_dev, 2)

                registros.append(
                    {
                        "detalle_id": f"DEV-{mid}",
                        "venta_id": None,
                        "fecha": str(f_m or ""),
                        "hora": str(h_m or ""),
                        "numero_factura": str(ref_m or "").strip() or f"DEV-{int(mid):05d}",
                        "cantidad": -cant_dev,
                        "unidad_medida": str(u_m or art_unid),
                        "precio_unitario": pu_dev,
                        "descuento": 0.0,
                        "total_vendido": -val_dev,
                        "metodo_pago": "Devolución",
                        "vendedor": str(usu_m or "Administrador"),
                        "estado": "Devolución",
                        "tipo_operacion": "DEVOLUCION",
                        "es_efectiva": True,
                        "motivo_anulacion": str(obs_m or ""),
                    }
                )
            if devs_rows:
                registros.sort(
                    key=lambda r: (r.get("fecha") or "", r.get("hora") or "", str(r.get("numero_factura") or "")),
                    reverse=True,
                )

        return {
            "producto": art_info,
            "filtros": {
                "fecha_inicio": f_ini or "",
                "fecha_fin": f_fin or "",
            },
            "ventas": registros,
            "totales": {
                "cantidad_total": round(unidades_efectivas, 4),
                "total_vendido": round(dinero_efectivo, 2),
                "total_transacciones": len(ventas_efectivas_ids),
                "transacciones_anuladas": len(transacciones_anuladas),
                "total_registros": len(registros),
            },
        }
    finally:
        if cerrar and conn:
            conn.close()


def obtener_historial_ventas_producto(
    codigo: Optional[str] = None,
    producto_id: Optional[int] = None,
    tipo_producto: Optional[str] = None,
    fecha_inicio: Optional[str] = None,
    fecha_fin: Optional[str] = None,
    conn=None,
) -> Dict[str, Any]:
    """
    Consulta de solo lectura del historial de ventas de un producto del catálogo.
    - Si se pasa `conn` explícita, consulta directamente dicha base de datos SQLite.
    - En operación normal, consulta la API central FastAPI (/inventario/historial-ventas-producto)
      como fuente única de verdad (evitando duplicados con el espejo local).
    - Si el servidor central no está disponible (modo offline), recurre automáticamente a SQLite local.
    """
    f_ini = _normalizar_fecha_historial(fecha_inicio, "fecha inicial")
    f_fin = _normalizar_fecha_historial(fecha_fin, "fecha final")
    if f_ini and f_fin and f_ini > f_fin:
        raise ValueError("La fecha inicial no puede ser mayor que la fecha final.")

    if conn is not None:
        return _obtener_historial_ventas_producto_sqlite(
            codigo=codigo,
            producto_id=producto_id,
            tipo_producto=tipo_producto,
            fecha_inicio=f_ini,
            fecha_fin=f_fin,
            conn=conn,
        )

    params: Dict[str, Any] = {}
    if codigo is not None and str(codigo).strip():
        params["codigo"] = str(codigo).strip()
    if producto_id is not None:
        params["producto_id"] = int(producto_id)
    if tipo_producto is not None and str(tipo_producto).strip():
        params["tipo_producto"] = str(tipo_producto).strip()
    if f_ini:
        params["fecha_inicio"] = f_ini
    if f_fin:
        params["fecha_fin"] = f_fin

    try:
        if api is not None:
            resp = api.get("/inventario/historial-ventas-producto", params=params, timeout=5.0)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and "ventas" in data and "totales" in data:
                    return data
            elif resp.status_code in (400, 422):
                raise ValueError(_extraer_error_api(resp))
            elif resp.status_code == 404:
                # Si el artículo es puramente offline local aún no sincronizado, intentar fallback SQLite
                try:
                    return _obtener_historial_ventas_producto_sqlite(
                        codigo=codigo,
                        producto_id=producto_id,
                        tipo_producto=tipo_producto,
                        fecha_inicio=f_ini,
                        fecha_fin=f_fin,
                    )
                except Exception:
                    raise ValueError(_extraer_error_api(resp))
    except ValueError:
        raise
    except Exception:
        pass

    return _obtener_historial_ventas_producto_sqlite(
        codigo=codigo,
        producto_id=producto_id,
        tipo_producto=tipo_producto,
        fecha_inicio=f_ini,
        fecha_fin=f_fin,
    )
