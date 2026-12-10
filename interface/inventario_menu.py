#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Archivo: inventario_menu.py
Módulo de Gestión Profesional de Inventario de VmPOS.
Organizado en 6 secciones principales:
1. Catálogo de Artículos (Fuente única para Físicos y Servicios)
2. Bodega (Almacenamiento, valorización a costo y compras)
3. Vitrina (Punto de venta mostrador y alertas de reposición)
4. Traslados entre Ubicaciones (Proceso atómico Bodega <-> Vitrina)
5. Entradas y Compras (Recepción formal con conversión de unidades)
6. Movimientos e Historial (Kárdex completo inmutable)
"""

import tkinter as tk
from tkinter import ttk
try:
    from notificaciones import messagebox, mostrar_error
except ImportError:
    from interface.notificaciones import messagebox, mostrar_error
from datetime import datetime
import sys
import os

try:
    from theme_manager import (
        theme_mgr, aplicar_tema, calcular_geometria_segura,
        crear_boton, ScrollableContainer, calcular_color_texto_optimo,
        iniciar_observador_tema
    )
except ImportError:
    from interface.theme_manager import (
        theme_mgr, aplicar_tema, calcular_geometria_segura,
        crear_boton, ScrollableContainer, calcular_color_texto_optimo,
        iniciar_observador_tema
    )

try:
    from session_manager import session_mgr
except ImportError:
    from interface.session_manager import session_mgr

try:
    from components.currency_entry import CurrencyEntry, formatear_cop
except ImportError:
    from interface.components.currency_entry import CurrencyEntry, formatear_cop

try:
    from business_manager import business_mgr
except ImportError:
    from interface.business_manager import business_mgr

try:
    from interface.inventario_manager import (
        obtener_catalogo, obtener_articulo_por_codigo, sugerir_proximo_codigo,
        crear_articulo, actualizar_articulo, cambiar_estado_articulo, eliminar_articulo,
        obtener_existencias_bodega, obtener_existencias_vitrina,
        ejecutar_traslado, registrar_compra_entrada, registrar_ajuste_inventario,
        obtener_kardex, obtener_historial_traslados, obtener_historial_compras,
        obtener_detalle_compra, editar_compra, eliminar_compra,
        obtener_alertas_inventario, obtener_resumen_indicadores,
        obtener_historial_ventas_producto,
        TODAS_LAS_UNIDADES, UNIDADES_DISCRETAS
    )
    from interface.database_manager import conectar_db
except ImportError:
    from inventario_manager import (
        obtener_catalogo, obtener_articulo_por_codigo, sugerir_proximo_codigo,
        crear_articulo, actualizar_articulo, cambiar_estado_articulo, eliminar_articulo,
        obtener_existencias_bodega, obtener_existencias_vitrina,
        ejecutar_traslado, registrar_compra_entrada, registrar_ajuste_inventario,
        obtener_kardex, obtener_historial_traslados, obtener_historial_compras,
        obtener_detalle_compra, editar_compra, eliminar_compra,
        obtener_alertas_inventario, obtener_resumen_indicadores,
        obtener_historial_ventas_producto,
        TODAS_LAS_UNIDADES, UNIDADES_DISCRETAS
    )
    from database_manager import conectar_db

try:
    from table_filter_sorter import (
        TreeviewSortManager, normalizar_texto, coincide_busqueda, insertar_estado_vacio
    )
except ImportError:
    from interface.table_filter_sorter import (
        TreeviewSortManager, normalizar_texto, coincide_busqueda, insertar_estado_vacio
    )

# 💵 Formateadores
def formato_peso(valor):
    if valor is None or valor == "":
        return "$0 COP"
    try:
        val_float = float(valor)
        return f"${val_float:,.0f} COP"
    except Exception:
        return "$0 COP"

def formato_cant(val, unidad=""):
    try:
        f = float(val)
        txt = f"{int(f)}" if f.is_integer() else f"{f:,.2f}"
        return f"{txt} {unidad}".strip()
    except Exception:
        return f"{val} {unidad}".strip()

def obtener_proveedores_locales():
    """Consulta proveedores desde el servidor central con respaldo en SQLite local."""
    try:
        from client.api_client import api
        resp = api.get("/proveedores")
        if resp.status_code == 200:
            items = resp.json()
            if isinstance(items, list) and items:
                return [(p["id"], p["nombre"]) for p in items if p.get("estado", "Activo") != "Inactivo"]
    except Exception:
        pass

    try:
        from interface.database_manager import conectar_db
        conn = conectar_db()
        cur = conn.cursor()
        cur.execute("SELECT id, nombre FROM proveedores ORDER BY nombre ASC")
        rows = cur.fetchall()
        conn.close()
        if rows:
            return [(r[0], r[1]) for r in rows]
    except Exception:
        pass
    return []

def obtener_categorias_locales():
    """Consulta categorías registradas desde el servidor central y SQLite local."""
    cats = set()
    try:
        from client.api_client import api
        resp = api.get("/categorias")
        if resp.status_code == 200:
            items = resp.json()
            if isinstance(items, list):
                for c in items:
                    nom = c.get("nombre") if isinstance(c, dict) else str(c)
                    if nom and str(nom).strip():
                        cats.add(str(nom).strip())
    except Exception:
        pass

    try:
        from interface.database_manager import conectar_db
        conn = conectar_db()
        cur = conn.cursor()
        try:
            cur.execute("SELECT DISTINCT categoria FROM productos WHERE categoria IS NOT NULL AND TRIM(categoria) != ''")
            for r in cur.fetchall():
                if r[0]:
                    cats.add(str(r[0]).strip())
        except Exception:
            pass
        try:
            cur.execute("SELECT DISTINCT categoria FROM servicios WHERE categoria IS NOT NULL AND TRIM(categoria) != ''")
            for r in cur.fetchall():
                if r[0]:
                    cats.add(str(r[0]).strip())
        except Exception:
            pass
        try:
            cur.execute("SELECT nombre FROM categorias WHERE estado != 'Inactivo'")
            for r in cur.fetchall():
                if r[0]:
                    cats.add(str(r[0]).strip())
        except Exception:
            pass
        conn.close()
    except Exception:
        pass

    return sorted(list(cats), key=lambda x: normalizar_texto(x))

def modal_crear_proveedor_rapido(parent_win, combo_widget=None, var_widget=None):
    """Crea un proveedor rápidamente desde un modal."""
    modal = tk.Toplevel(parent_win)
    modal.title("Nuevo Proveedor")
    t = aplicar_tema(modal)
    calcular_geometria_segura(modal, 420, 260, 360, 220)
    modal.configure(bg=t["bg_surface"])
    modal.transient(parent_win)
    modal.grab_set()

    body = tk.Frame(modal, bg=t["bg_surface"], padx=20, pady=15)
    body.pack(fill="both", expand=True)

    tk.Label(body, text="Nombre del Proveedor:", font=("Segoe UI", 10, "bold"),
             bg=t["bg_surface"], fg=t["text_main"]).pack(anchor="w", pady=(0, 2))
    e_nom = tk.Entry(body, font=("Segoe UI", 10), bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"])
    e_nom.pack(fill="x", pady=(0, 6))
    e_nom.focus_set()

    tk.Label(body, text="NIT / Documento:", font=("Segoe UI", 9, "bold"),
             bg=t["bg_surface"], fg=t["text_main"]).pack(anchor="w", pady=(0, 2))
    e_nit = tk.Entry(body, font=("Segoe UI", 10), bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"])
    e_nit.pack(fill="x", pady=(0, 6))

    tk.Label(body, text="Teléfono / Contacto:", font=("Segoe UI", 9, "bold"),
             bg=t["bg_surface"], fg=t["text_main"]).pack(anchor="w", pady=(0, 2))
    e_tel = tk.Entry(body, font=("Segoe UI", 10), bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"])
    e_tel.pack(fill="x", pady=(0, 12))

    def guardar():
        nom = e_nom.get().strip()
        nit = e_nit.get().strip()
        tel = e_tel.get().strip()
        if not nom:
            messagebox.showwarning("Aviso", "El nombre del proveedor es obligatorio.", parent=modal)
            return
        try:
            from client.api_client import api
            resp = api.post("/proveedores", json={"nombre": nom, "documento_nit": nit, "telefono": tel})
            if resp.status_code in (200, 201):
                creado_p = resp.json()
                nuevo_id = creado_p.get("id")
                messagebox.showinfo("Éxito", f"Proveedor '{nom}' creado exitosamente.", parent=modal)
                if combo_widget and var_widget:
                    provs = obtener_proveedores_locales()
                    cur_vals = list(combo_widget.cget("values") or [])
                    lista = [f"{p[0]} - {p[1]}" for p in provs]
                    if "Ninguno" in cur_vals:
                        lista = ["Ninguno"] + lista
                    combo_widget["values"] = lista
                    var_widget.set(f"{nuevo_id} - {nom}")
                modal.destroy()
            else:
                det = resp.json().get("detail", resp.text) if resp.text else f"HTTP {resp.status_code}"
                messagebox.showerror("Error", f"No se pudo guardar proveedor: {det}", parent=modal)
        except Exception as e:
            messagebox.showerror("Error", f"No se pudo guardar proveedor: {e}", parent=modal)

    footer = tk.Frame(modal, bg=t["bg_surface_alt"], bd=1, relief="ridge", padx=10, pady=8)
    footer.pack(fill="x", side="bottom")
    crear_boton(footer, "Cancelar", modal.destroy, tipo="secondary", tam_fuente=9).pack(side="right", padx=5)
    crear_boton(footer, "Guardar Proveedor", guardar, tipo="success", icono="💾", tam_fuente=9).pack(side="right", padx=5)
    e_tel.bind("<Return>", lambda ev: guardar())
    e_nom.bind("<Return>", lambda ev: e_nit.focus_set())
    e_nit.bind("<Return>", lambda ev: e_tel.focus_set())


# ==============================================================================
# SELECTORES DINÁMICOS Y BÚSQUEDA ASISTIDA DE ARTÍCULOS
# ==============================================================================

def modal_buscar_articulo_catalogo(parent, articulos_provider, on_elegido):
    """Ventana emergente responsiva para búsqueda y selección asistida de productos."""
    dialog = tk.Toplevel(parent)
    dialog.title("🔎 Buscar Producto en Catálogo")
    t_d = aplicar_tema(dialog)
    dialog.configure(bg=t_d["bg_surface"])
    calcular_geometria_segura(dialog, 700, 480, 540, 380)
    dialog.transient(parent)
    dialog.grab_set()

    f_top = tk.Frame(dialog, bg=t_d["bg_surface"], padx=15, pady=10)
    f_top.pack(fill="x")
    tk.Label(f_top, text="🔍 Buscar por Nombre, Código o Código de Barras:", font=("Segoe UI", 10, "bold"),
             bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(anchor="w", pady=(0, 4))
    var_q = tk.StringVar()
    e_q = tk.Entry(f_top, textvariable=var_q, font=("Segoe UI", 11), bg=t_d["input_bg"],
                   fg=t_d["input_fg"], insertbackground=t_d["input_insert"])
    e_q.pack(fill="x")
    e_q.focus_set()

    f_tbl = tk.Frame(dialog, bg=t_d["bg_surface"], padx=15, pady=5)
    f_tbl.pack(fill="both", expand=True)
    cols = ("Código", "Nombre", "Tipo", "U. Medida", "Stock Bodega", "Stock Vitrina", "Costo")
    tree = ttk.Treeview(f_tbl, columns=cols, show="headings", selectmode="browse")
    for c in cols:
        tree.heading(c, text=c)
    tree.column("Código", width=80, anchor="center")
    tree.column("Nombre", width=220, anchor="w")
    tree.column("Tipo", width=70, anchor="center")
    tree.column("U. Medida", width=80, anchor="center")
    tree.column("Stock Bodega", width=85, anchor="center")
    tree.column("Stock Vitrina", width=85, anchor="center")
    tree.column("Costo", width=95, anchor="e")

    sc_y = ttk.Scrollbar(f_tbl, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=sc_y.set)
    tree.pack(side="left", fill="both", expand=True)
    sc_y.pack(side="right", fill="y")

    try:
        articulos = articulos_provider() or []
    except Exception:
        articulos = []
    art_map = {}

    def _render(filtro=""):
        tree.delete(*tree.get_children())
        art_map.clear()
        q = filtro.strip().lower()
        for a in articulos:
            nom = (a.get("nombre") or "").lower()
            cod = (a.get("codigo") or "").lower()
            cb = str(a.get("codigo_barras") or "").lower()
            if not q or (q in nom or q in cod or (cb and q in cb)):
                u = a.get("unidad_medida", "Unidad")
                item_id = tree.insert("", "end", values=(
                    a.get("codigo", ""),
                    a.get("nombre", ""),
                    a.get("tipo_producto", "Fisico"),
                    u,
                    formato_cant(a.get("stock_bodega", 0), u),
                    formato_cant(a.get("stock_vitrina", 0), u),
                    formato_peso(a.get("costo", a.get("precio_costo", 0.0)))
                ))
                art_map[item_id] = a

    _render()
    var_q.trace_add("write", lambda *a: _render(var_q.get()))

    def _seleccionar():
        sel = tree.selection()
        if not sel:
            return
        art = art_map.get(sel[0])
        if art:
            on_elegido(art)
            dialog.destroy()

    tree.bind("<Double-1>", lambda e: _seleccionar())
    dialog.bind("<Return>", lambda e: _seleccionar())
    dialog.bind("<Escape>", lambda e: dialog.destroy())

    f_btn = tk.Frame(dialog, bg=t_d["bg_surface_alt"], padx=15, pady=8, bd=1, relief="ridge")
    f_btn.pack(fill="x", side="bottom")
    crear_boton(f_btn, "Cancelar", dialog.destroy, tipo="secondary").pack(side="right", padx=5)
    crear_boton(f_btn, "Seleccionar", _seleccionar, tipo="success", icono="✅").pack(side="right", padx=5)


def hacer_combobox_buscable(combobox, var_texto, articulos_func, on_select_callback=None, parent_modal=None, boton_lupa_parent=None):
    """
    Convierte un Combobox estándar en un selector con filtro predictivo en tiempo real
    por nombre, código y código de barras. Soporta mayúsculas y minúsculas,
    despliega '(Sin coincidencias)' y permite navegación con teclado o búsqueda asistida.
    """
    articulos_cache = {"lista": []}

    def _obtener_lista():
        if not articulos_cache["lista"]:
            try:
                articulos_cache["lista"] = articulos_func() or []
            except Exception:
                articulos_cache["lista"] = []
        return articulos_cache["lista"]

    def _recargar_cache():
        try:
            articulos_cache["lista"] = articulos_func() or []
        except Exception:
            articulos_cache["lista"] = []
        return articulos_cache["lista"]

    try:
        combobox.config(state="normal")
    except Exception:
        pass

    def _filtrar(e=None):
        if e and e.keysym in ("Up", "Down", "Return", "Escape", "Tab"):
            return

        q = var_texto.get().strip().lower()
        articulos = _obtener_lista()

        vistos = set()
        coincidencias = []
        for a in articulos:
            cod = str(a.get("codigo") or "").strip()
            nom = str(a.get("nombre") or "").strip()
            if not cod or cod in vistos:
                continue
            vistos.add(cod)
            nom_l = nom.lower()
            cod_l = cod.lower()
            cb_l = str(a.get("codigo_barras") or "").lower()
            if not q or (q in nom_l or q in cod_l or (cb_l and q in cb_l)):
                u = a.get("unidad_medida") or "Und"
                coincidencias.append(f"{cod} - {nom} ({u})")

        if coincidencias:
            combobox["values"] = coincidencias
        else:
            combobox["values"] = [f"⚠️ (Sin coincidencias para '{var_texto.get()}')"]

    _en_seleccion = [False]

    def _on_select(e=None):
        _en_seleccion[0] = True
        try:
            sel = var_texto.get()
            if sel.startswith("⚠️ (Sin coincidencias"):
                return
            if on_select_callback:
                on_select_callback(e)
        finally:
            _en_seleccion[0] = False

    def _on_var_write(*a):
        if _en_seleccion[0]:
            return
        _filtrar()

    try:
        var_texto.trace_add("write", _on_var_write)
    except Exception:
        pass

    def _on_focus_in(e=None):
        _recargar_cache()
        if not var_texto.get().strip() or var_texto.get().startswith("⚠️"):
            _filtrar()

    def _on_return(e=None):
        vals = combobox["values"]
        if vals and len(vals) == 1 and not vals[0].startswith("⚠️"):
            var_texto.set(vals[0])
            _on_select()

    combobox.bind("<KeyRelease>", _filtrar)
    combobox.bind("<<ComboboxSelected>>", _on_select)
    combobox.bind("<FocusIn>", _on_focus_in)
    combobox.bind("<Return>", _on_return)

    if boton_lupa_parent:
        crear_boton(
            boton_lupa_parent, "",
            lambda: modal_buscar_articulo_catalogo(
                parent_modal or combobox.winfo_toplevel(),
                _obtener_lista,
                lambda a: (var_texto.set(f"{a['codigo']} - {a['nombre']} ({a.get('unidad_medida') or 'Und'})"), _on_select())
            ),
            tipo="secondary", icono="🔍", tam_fuente=8, padx=5, pady=2,
            tooltip="Buscar artículo en catálogo visual"
        ).pack(side="left", padx=(2, 0))

    return _recargar_cache


# ==============================================================================
# MODAL FLOTANTE DE ENTRADA DE FACTURAS POR DISTRIBUIDOR
# ==============================================================================

def modal_productos_distribuidor(parent_modal, proveedor_id, proveedor_nombre, on_agregar_item_callback, abrir_nuevo_articulo_callback=None):
    """
    Ventana emergente flotante para agregar productos de un distribuidor específico.
    Muestra prioritariamente los productos asociados al distribuidor.
    Incluye:
    - Buscador dinámico por nombre, código y código de barras.
    - Botón 'PRODUCTOS DE BODEGA' para asociar o agregar productos existentes sin duplicarlos.
    - Botón 'AGREGAR PRODUCTO NUEVO' para registrar productos nuevos asociados a este distribuidor
      sin perder los datos de la factura actual.
    """
    dialog = tk.Toplevel(parent_modal)
    dialog.title(f"🏢 Productos de Distribuidor: {proveedor_nombre}")
    t_d = aplicar_tema(dialog)
    dialog.configure(bg=t_d["bg_surface"])
    calcular_geometria_segura(dialog, 900, 650, 720, 500)
    dialog.transient(parent_modal)
    dialog.grab_set()

    # 1. Cabecera
    f_head = tk.Frame(dialog, bg=t_d["bg_surface"], padx=20, pady=10)
    f_head.pack(fill="x")

    f_head_txt = tk.Frame(f_head, bg=t_d["bg_surface"])
    f_head_txt.pack(side="left", fill="x", expand=True)

    tk.Label(f_head_txt, text=f"🏢 Distribuidor: {proveedor_nombre}", font=("Segoe UI", 12, "bold"),
             bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(anchor="w")
    lbl_subhead = tk.Label(f_head_txt, text="Catálogo de productos asociados habitualmente a este proveedor",
                           font=("Segoe UI", 9), bg=t_d["bg_surface"], fg=t_d["text_muted"])
    lbl_subhead.pack(anchor="w")

    crear_boton(f_head, "Cerrar", dialog.destroy, tipo="secondary", icono="❌").pack(side="right")

    # 2. Barra de herramientas y filtros
    f_bar = tk.Frame(dialog, bg=t_d["bg_surface_alt"], padx=20, pady=8)
    f_bar.pack(fill="x")

    # Buscador
    tk.Label(f_bar, text="🔍 Buscar:", font=("Segoe UI", 9, "bold"),
             bg=t_d["bg_surface_alt"], fg=t_d["text_main"]).pack(side="left", padx=(0, 4))
    var_filtro_dist = tk.StringVar()
    e_filtro_dist = tk.Entry(f_bar, textvariable=var_filtro_dist, font=("Segoe UI", 10), width=24,
                             bg=t_d["input_bg"], fg=t_d["input_fg"], insertbackground=t_d["input_insert"])
    e_filtro_dist.pack(side="left", padx=(0, 15))

    # Estado de vista: 'DISTRIBUIDOR' o 'BODEGA'
    modo_vista = {"modo": "DISTRIBUIDOR"}

    # 3. Contenedor de la Tabla
    f_tabla = tk.Frame(dialog, bg=t_d["bg_surface"], padx=20, pady=5)
    f_tabla.pack(fill="both", expand=True)

    lbl_info_vacio = tk.Label(f_tabla, text="", font=("Segoe UI", 9, "bold"),
                              bg=t_d["bg_surface_alt"], fg="#3B82F6", padx=10, pady=10)

    cols_d = ("Código", "Nombre", "Categoría", "U. Medida", "Stock Bodega", "Stock Vitrina", "Último Costo", "Distribuidor")
    tree_dist = ttk.Treeview(f_tabla, columns=cols_d, show="headings", selectmode="browse")
    for c in cols_d:
        tree_dist.heading(c, text=c)
    tree_dist.column("Código", width=75, anchor="center")
    tree_dist.column("Nombre", width=220, anchor="w")
    tree_dist.column("Categoría", width=100, anchor="w")
    tree_dist.column("U. Medida", width=80, anchor="center")
    tree_dist.column("Stock Bodega", width=85, anchor="center")
    tree_dist.column("Stock Vitrina", width=85, anchor="center")
    tree_dist.column("Último Costo", width=100, anchor="e")
    tree_dist.column("Distribuidor", width=120, anchor="w")

    sc_y_dist = ttk.Scrollbar(f_tabla, orient="vertical", command=tree_dist.yview)
    tree_dist.configure(yscrollcommand=sc_y_dist.set)
    tree_dist.pack(side="left", fill="both", expand=True)
    sc_y_dist.pack(side="right", fill="y")

    prod_map = {}

    def cargar_articulos(filtro=""):
        tree_dist.delete(*tree_dist.get_children())
        prod_map.clear()
        q = filtro.strip().lower()

        if modo_vista["modo"] == "DISTRIBUIDOR":
            lbl_subhead.config(text=f"Mostrando productos asociados habitualmente a {proveedor_nombre}")
            btn_toggle_bodega.config(text="📦 PRODUCTOS DE BODEGA")
            btn_asociar.pack_forget()
            catalogo = obtener_catalogo(tipo="Fisico", solo_activos=True, proveedor_id=proveedor_id)
            if not catalogo:
                todos = obtener_catalogo(tipo="Fisico", solo_activos=True)
                catalogo = [it for it in todos if it.get("proveedor_id") == proveedor_id or str(it.get("proveedor_id")) == str(proveedor_id)]
        else:
            lbl_subhead.config(text="Mostrando todos los productos de Bodega (Seleccione para agregar a factura o asociar)")
            btn_toggle_bodega.config(text="🏢 VER PRODUCTOS DEL DISTRIBUIDOR")
            btn_asociar.pack(side="left", padx=5)
            catalogo = obtener_catalogo(tipo="Fisico", solo_activos=True)

        count_shown = 0
        for p in catalogo:
            nom = (p.get("nombre") or "").lower()
            cod = (p.get("codigo") or "").lower()
            cb = str(p.get("codigo_barras") or "").lower()
            if not q or (q in nom or q in cod or (cb and q in cb)):
                u = p.get("unidad_medida", "Unidad")
                it_id = tree_dist.insert("", "end", values=(
                    p.get("codigo", ""),
                    p.get("nombre", ""),
                    p.get("categoria", "General"),
                    u,
                    formato_cant(p.get("stock_bodega", 0), u),
                    formato_cant(p.get("stock_vitrina", 0), u),
                    formato_peso(p.get("costo", p.get("precio_costo", 0.0))),
                    p.get("proveedor_nombre") or "—"
                ))
                prod_map[it_id] = p
                count_shown += 1

        if count_shown == 0 and modo_vista["modo"] == "DISTRIBUIDOR":
            lbl_info_vacio.config(text=f"💡 No hay productos asociados previamente a '{proveedor_nombre}'.\nUse '📦 PRODUCTOS DE BODEGA' para asociar existentes o '➕ AGREGAR PRODUCTO NUEVO'.")
            lbl_info_vacio.pack(fill="x", pady=5)
        else:
            lbl_info_vacio.pack_forget()

    def toggle_modo_bodega():
        if modo_vista["modo"] == "DISTRIBUIDOR":
            modo_vista["modo"] = "BODEGA"
        else:
            modo_vista["modo"] = "DISTRIBUIDOR"
        cargar_articulos(var_filtro_dist.get())

    btn_toggle_bodega = crear_boton(
        f_bar, "📦 PRODUCTOS DE BODEGA", toggle_modo_bodega,
        tipo="info", icono="📦", tam_fuente=9, padx=8, pady=3,
        tooltip="Consultar todos los productos registrados en bodega"
    )
    btn_toggle_bodega.pack(side="left", padx=5)

    def asociar_producto_existente():
        sel = tree_dist.selection()
        if not sel:
            messagebox.showwarning("Aviso", "Seleccione un producto de la tabla para asociarlo a este distribuidor.", parent=dialog)
            return
        art = prod_map.get(sel[0])
        if not art:
            return
        try:
            actualizar_articulo(art["codigo"], {"proveedor_id": proveedor_id})
            messagebox.showinfo(
                "Asociación Exitosa",
                f"El producto '{art['nombre']}' ({art['codigo']}) fue asociado exitosamente a {proveedor_nombre}.\nConservó sus existencias e identificación.",
                parent=dialog
            )
            cargar_articulos(var_filtro_dist.get())
        except Exception as ex:
            messagebox.showerror("Error", f"No se pudo asociar el producto: {ex}", parent=dialog)

    btn_asociar = crear_boton(
        f_bar, "🏷️ Asociar al Distribuidor", asociar_producto_existente,
        tipo="warning", icono="🔗", tam_fuente=9, padx=8, pady=3,
        tooltip="Vincular este producto a este distribuidor sin duplicarlo"
    )

    def on_click_nuevo_producto():
        def _on_creado(nuevo_prod):
            cargar_articulos(var_filtro_dist.get())
            for it_id, p in prod_map.items():
                if p.get("codigo") == nuevo_prod.get("codigo"):
                    tree_dist.selection_set(it_id)
                    tree_dist.focus(it_id)
                    _on_articulo_click()
                    break
        if callable(abrir_nuevo_articulo_callback):
            abrir_nuevo_articulo_callback(_on_creado)

    btn_nuevo = crear_boton(
        f_bar, "AGREGAR PRODUCTO NUEVO", on_click_nuevo_producto,
        tipo="success", icono="➕", tam_fuente=9, padx=8, pady=3,
        tooltip="Registrar un nuevo producto en catálogo asociado a este distribuidor"
    )
    btn_nuevo.pack(side="right", padx=5)

    # 4. Panel Inferior para Ingreso Rápido a la Factura
    f_bottom = tk.LabelFrame(dialog, text=" 📥 Agregar Producto a la Factura ", font=("Segoe UI", 9, "bold"),
                             bg=t_d["bg_surface"], fg=t_d["text_main"], padx=15, pady=8)
    f_bottom.pack(fill="x", padx=20, pady=(0, 10))

    f_bt_r1 = tk.Frame(f_bottom, bg=t_d["bg_surface"])
    f_bt_r1.pack(fill="x", pady=2)

    lbl_prod_sel = tk.Label(f_bt_r1, text="Artículo: (Seleccione uno de la tabla)", font=("Segoe UI", 9, "bold"),
                            bg=t_d["bg_surface"], fg=t_d["text_main"])
    lbl_prod_sel.pack(side="left", padx=(0, 15))

    tk.Label(f_bt_r1, text="Presentación:", font=("Segoe UI", 9), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(side="left", padx=(0, 4))
    var_unid_d = tk.StringVar(value="Unidad")
    cb_unid_d = ttk.Combobox(f_bt_r1, textvariable=var_unid_d,
                             values=["Caja", "Paquete", "Docena", "Unidad", "Kilogramo", "Litro", "Metro"],
                             state="readonly", width=10)
    cb_unid_d.pack(side="left", padx=(0, 15))

    tk.Label(f_bt_r1, text="Factor (Contenido):", font=("Segoe UI", 9), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(side="left", padx=(0, 4))
    e_fac_d = tk.Entry(f_bt_r1, width=6, font=("Segoe UI", 9), bg=t_d["input_bg"], fg=t_d["input_fg"], insertbackground=t_d["input_insert"])
    e_fac_d.insert(0, "1")
    e_fac_d.pack(side="left", padx=(0, 15))

    tk.Label(f_bt_r1, text="Cant. Empaques:", font=("Segoe UI", 9), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(side="left", padx=(0, 4))
    e_cant_d = tk.Entry(f_bt_r1, width=6, font=("Segoe UI", 9), bg=t_d["input_bg"], fg=t_d["input_fg"], insertbackground=t_d["input_insert"])
    e_cant_d.insert(0, "1")
    e_cant_d.pack(side="left", padx=(0, 15))

    tk.Label(f_bt_r1, text="Costo por Empaque:", font=("Segoe UI", 9), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(side="left", padx=(0, 4))
    e_costo_d = CurrencyEntry(f_bt_r1, initial_value=0, show_symbol=True, width=14, font=("Segoe UI", 9),
                              bg=t_d["input_bg"], fg=t_d["input_fg"], insertbackground=t_d["input_insert"])
    e_costo_d.pack(side="left")

    f_bt_r2 = tk.Frame(f_bottom, bg=t_d["bg_surface"])
    f_bt_r2.pack(fill="x", pady=(4, 2))

    lbl_res_d = tk.Label(f_bt_r2, text="Subtotal: $0 COP", font=("Segoe UI", 9, "bold"),
                         bg=t_d["bg_surface"], fg="#3B82F6")
    lbl_res_d.pack(side="left")

    def _recalcular_subtotal_d(*a):
        try:
            fac = float(e_fac_d.get().strip() or 1.0)
            cant = float(e_cant_d.get().strip() or 1.0)
            cost_emp = float(e_costo_d.get_value())
            tot_u = fac * cant
            c_u = cost_emp / fac if fac > 0 else cost_emp
            sub = cant * cost_emp
            lbl_res_d.config(text=f"Resultado: {tot_u:g} unidades que ingresan a costo de {formato_peso(c_u)} c/u (Subtotal: {formato_peso(sub)})")
        except Exception:
            lbl_res_d.config(text="Resultado: —")

    e_fac_d.bind("<KeyRelease>", _recalcular_subtotal_d)
    e_cant_d.bind("<KeyRelease>", _recalcular_subtotal_d)
    e_costo_d.bind("<KeyRelease>", _recalcular_subtotal_d)

    articulo_seleccionado = {"art": None}

    def _on_articulo_click(event=None):
        sel = tree_dist.selection()
        if not sel:
            return
        art = prod_map.get(sel[0])
        if not art:
            return
        articulo_seleccionado["art"] = art
        lbl_prod_sel.config(text=f"Artículo: {art['codigo']} - {art['nombre']}")
        u = art.get("unidad_medida", "Unidad")
        if u in cb_unid_d["values"]:
            var_unid_d.set(u)
            if u in ("Unidad", "Kilogramo", "Litro", "Metro"):
                e_fac_d.delete(0, tk.END)
                e_fac_d.insert(0, "1")
        costo_art = float(art.get("costo") or art.get("precio_costo") or 0.0)
        e_costo_d.set_value(costo_art)
        _recalcular_subtotal_d()

    tree_dist.bind("<<TreeviewSelect>>", _on_articulo_click)

    def _agregar_item_a_factura():
        art = articulo_seleccionado["art"]
        if not art:
            messagebox.showwarning("Aviso", "Seleccione un producto del catálogo para agregarlo a la factura.", parent=dialog)
            return

        try:
            fac = float(e_fac_d.get().strip())
            cant = float(e_cant_d.get().strip())
            cost_emp = float(e_costo_d.get_value())
        except Exception:
            messagebox.showerror("Error", "Ingrese valores numéricos válidos.", parent=dialog)
            return

        if fac <= 0 or cant <= 0 or cost_emp < 0:
            messagebox.showwarning("Aviso", "Factor y Cantidad deben ser mayores a 0, y Costo mayor o igual a 0.", parent=dialog)
            return

        tot_u = fac * cant
        c_u = cost_emp / fac if fac > 0 else cost_emp
        sub = round(cant * cost_emp, 2)

        item_obj = {
            "producto_id": art["id"],
            "codigo": art["codigo"],
            "nombre": art["nombre"],
            "unidad_compra": var_unid_d.get(),
            "factor_conversion": fac,
            "cantidad_comprada": cant,
            "cantidad_unidades": tot_u,
            "costo_unidad_compra": cost_emp,
            "costo_unitario_convertido": c_u,
            "subtotal": sub
        }

        if on_agregar_item_callback:
            on_agregar_item_callback(item_obj)

        lbl_res_d.config(text=f"✅ '{art['nombre']}' agregado a la factura ({formato_peso(sub)})", fg="#10B981")
        e_cant_d.delete(0, tk.END)
        e_cant_d.insert(0, "1")

    crear_boton(f_bt_r2, "📥 Agregar a la Factura", _agregar_item_a_factura, tipo="success", icono="📥", tam_fuente=9).pack(side="right")
    tree_dist.bind("<Double-1>", lambda e: _agregar_item_a_factura())

    # Cargar lista inicial
    cargar_articulos()
    var_filtro_dist.trace_add("write", lambda *a: cargar_articulos(var_filtro_dist.get()))


# ==============================================================================
# HISTORIAL DE VENTAS POR PRODUCTO EN CATÁLOGOS (SOLO CONSULTA)
# ==============================================================================

def _abrir_selector_fecha_calendario(parent_win, var_fecha, titulo="Seleccionar Fecha"):
    """Selector de fecha emergente nativo en Tkinter (compatible con macOS y Windows)."""
    import calendar

    pop = tk.Toplevel(parent_win)
    pop.title(titulo)
    t_p = aplicar_tema(pop)
    calcular_geometria_segura(pop, 290, 275, 270, 255)
    pop.configure(bg=t_p["bg_surface"])
    pop.transient(parent_win)
    pop.grab_set()

    hoy = datetime.now()
    anio_sel = hoy.year
    mes_sel = hoy.month
    val_actual = (var_fecha.get() or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            dt_parsed = datetime.strptime(val_actual[:10], fmt)
            anio_sel = dt_parsed.year
            mes_sel = dt_parsed.month
            break
        except Exception:
            pass

    estado_cal = {"year": anio_sel, "month": mes_sel}
    nombres_meses = [
        "", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
        "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
    ]

    nav_bar = tk.Frame(pop, bg=t_p["bg_header"], padx=8, pady=6)
    nav_bar.pack(fill="x")

    lbl_mes = tk.Label(
        nav_bar,
        text="",
        font=("Segoe UI", 10, "bold"),
        bg=t_p["bg_header"],
        fg=t_p["text_header"],
    )

    grid_dias = tk.Frame(pop, bg=t_p["bg_surface"], padx=8, pady=6)
    grid_dias.pack(fill="both", expand=True)

    def _elegir_dia(d_num):
        f_iso = f"{estado_cal['year']:04d}-{estado_cal['month']:02d}-{d_num:02d}"
        var_fecha.set(f_iso)
        pop.destroy()

    def _renderizar_mes():
        for w in grid_dias.winfo_children():
            w.destroy()
        y = estado_cal["year"]
        m = estado_cal["month"]
        lbl_mes.config(text=f"{nombres_meses[m]} {y}")

        dias_sem = ["Lu", "Ma", "Mi", "Ju", "Vi", "Sá", "Do"]
        for col_i, d_nom in enumerate(dias_sem):
            tk.Label(
                grid_dias,
                text=d_nom,
                font=("Segoe UI", 8, "bold"),
                bg=t_p["bg_surface"],
                fg=t_p["text_muted"],
                width=3,
            ).grid(row=0, column=col_i, padx=1, pady=2)

        cal = calendar.Calendar(firstweekday=0)
        semanas = cal.monthdayscalendar(y, m)
        for r_idx, sem in enumerate(semanas, start=1):
            for c_idx, dia in enumerate(sem):
                if dia == 0:
                    tk.Label(grid_dias, text="", bg=t_p["bg_surface"], width=3).grid(row=r_idx, column=c_idx)
                else:
                    es_hoy = (y == hoy.year and m == hoy.month and dia == hoy.day)
                    bg_btn = t_p["btn_primary_bg"] if es_hoy else t_p["bg_surface_alt"]
                    fg_btn = t_p["btn_primary_fg"] if es_hoy else t_p["text_main"]
                    btn_d = tk.Button(
                        grid_dias,
                        text=str(dia),
                        width=3,
                        font=("Segoe UI", 8, "bold" if es_hoy else "normal"),
                        bg=bg_btn,
                        fg=fg_btn,
                        relief="flat",
                        cursor="hand2",
                        command=lambda dn=dia: _elegir_dia(dn),
                    )
                    btn_d.grid(row=r_idx, column=c_idx, padx=1, pady=1, sticky="nsew")
        for ci in range(7):
            grid_dias.columnconfigure(ci, weight=1)

    def _mes_ant():
        if estado_cal["month"] == 1:
            estado_cal["month"] = 12
            estado_cal["year"] -= 1
        else:
            estado_cal["month"] -= 1
        _renderizar_mes()

    def _mes_sig():
        if estado_cal["month"] == 12:
            estado_cal["month"] = 1
            estado_cal["year"] += 1
        else:
            estado_cal["month"] += 1
        _renderizar_mes()

    crear_boton(nav_bar, "◀", _mes_ant, tipo="secondary", tam_fuente=8, padx=6, pady=1).pack(side="left")
    crear_boton(nav_bar, "▶", _mes_sig, tipo="secondary", tam_fuente=8, padx=6, pady=1).pack(side="right")
    lbl_mes.pack(side="left", expand=True)

    foot_cal = tk.Frame(pop, bg=t_p["bg_surface_alt"], padx=8, pady=6)
    foot_cal.pack(fill="x", side="bottom")
    crear_boton(
        foot_cal,
        "Hoy",
        lambda: (var_fecha.set(hoy.strftime("%Y-%m-%d")), pop.destroy()),
        tipo="primary",
        tam_fuente=8,
        padx=8,
        pady=2,
    ).pack(side="left")
    crear_boton(foot_cal, "Cerrar", pop.destroy, tipo="secondary", tam_fuente=8, padx=8, pady=2).pack(side="right")

    pop.bind("<Escape>", lambda e: pop.destroy())
    _renderizar_mes()
    return pop


def abrir_modal_historial_ventas_producto(
    parent_win,
    codigo,
    producto_id=None,
    tipo_producto=None,
    info_inicial=None,
    conn=None,
):
    """
    Ventana emergente (modal) de solo consulta que muestra el historial de ventas
    exclusivo del producto seleccionado en Gestión de inventarios -> Catálogos.
    """
    info_base = info_inicial if isinstance(info_inicial, dict) else {}
    cod_str = str(codigo if codigo is not None else info_base.get("codigo", "")).strip()
    nom_init = str(info_base.get("nombre", "") or "").strip()
    cat_init = str(info_base.get("categoria", "") or "").strip()
    unid_init = str(info_base.get("unidad_medida", "Unidad") or "Unidad").strip()

    modal = tk.Toplevel(parent_win)
    modal.title(f"Historial de venta — {cod_str} {nom_init}".strip())
    t_m = aplicar_tema(modal)
    calcular_geometria_segura(modal, 1100, 660, 880, 520)
    modal.configure(bg=t_m["bg_app"])
    modal.transient(parent_win)
    modal.grab_set()

    def _fmt_moneda_hist(valor):
        try:
            v = float(valor or 0.0)
            if v < -0.004:
                return f"-${abs(v):,.0f} COP"
            return f"${v:,.0f} COP"
        except Exception:
            return "$0 COP"

    # 1. Encabezado con identificación clara del producto seleccionado
    hdr = tk.Frame(modal, bg=t_m["bg_header"], padx=20, pady=12)
    hdr.pack(fill="x")

    tk.Label(
        hdr,
        text="🧾 HISTORIAL DE VENTAS DEL PRODUCTO",
        font=("Segoe UI", 14, "bold"),
        bg=t_m["bg_header"],
        fg=t_m["text_header"],
    ).pack(anchor="w")

    f_ident = tk.Frame(hdr, bg=t_m["bg_header"])
    f_ident.pack(fill="x", pady=(6, 0))

    lbl_prod_cod = tk.Label(
        f_ident,
        text=f"Código: {cod_str or '—'}",
        font=("Segoe UI", 10, "bold"),
        bg=t_m["bg_badge"],
        fg=t_m["text_header"],
        padx=10,
        pady=3,
    )
    lbl_prod_cod.pack(side="left", padx=(0, 10))

    lbl_prod_nom = tk.Label(
        f_ident,
        text=f"Producto: {nom_init or 'Consultando...'}",
        font=("Segoe UI", 10, "bold"),
        bg=t_m["bg_header"],
        fg=t_m["text_header"],
    )
    lbl_prod_nom.pack(side="left", padx=(0, 14))

    lbl_prod_cat = tk.Label(
        f_ident,
        text=f"Categoría: {cat_init}" if cat_init else "",
        font=("Segoe UI", 10),
        bg=t_m["bg_header"],
        fg=t_m["text_header_sub"],
    )
    lbl_prod_cat.pack(side="left")

    # 2. Pie inferior fijo: Totales del período consultado + Botón Cerrar
    footer = tk.Frame(modal, bg=t_m["bg_surface_alt"], bd=1, relief="solid", padx=16, pady=10)
    footer.pack(fill="x", side="bottom")

    f_totales_cards = tk.Frame(footer, bg=t_m["bg_surface_alt"])
    f_totales_cards.pack(side="left", fill="x", expand=True)

    es_osc = theme_mgr.es_oscuro()
    col_unid = "#38BDF8" if es_osc else "#0284C7"
    col_din = "#34D399" if es_osc else "#047857"
    col_trx = "#A78BFA" if es_osc else "#7C3AED"
    col_anul = "#F87171" if es_osc else "#DC2626"
    col_dev = "#FBBF24" if es_osc else "#D97706"

    def _crear_card_total(parent_f, etiqueta, valor_inicial, color_valor):
        card = tk.Frame(parent_f, bg=t_m["bg_surface"], bd=1, relief="solid", padx=12, pady=6)
        card.pack(side="left", padx=(0, 10))
        tk.Label(
            card,
            text=etiqueta,
            font=("Segoe UI", 8, "bold"),
            bg=t_m["bg_surface"],
            fg=t_m["text_muted"],
        ).pack(anchor="w")
        lbl_v = tk.Label(
            card,
            text=valor_inicial,
            font=("Segoe UI", 11, "bold"),
            bg=t_m["bg_surface"],
            fg=color_valor,
        )
        lbl_v.pack(anchor="w")
        return lbl_v

    lbl_tot_unidades = _crear_card_total(f_totales_cards, "📦 UNIDADES VENDIDAS", "0", col_unid)
    lbl_tot_dinero = _crear_card_total(f_totales_cards, "💰 TOTAL DINERO VENDIDO", "$0 COP", col_din)
    lbl_tot_transacciones = _crear_card_total(f_totales_cards, "🧾 TRANSACCIONES", "0", col_trx)

    lbl_nota_anuladas = tk.Label(
        f_totales_cards,
        text="",
        font=("Segoe UI", 8, "italic"),
        bg=t_m["bg_surface_alt"],
        fg=col_anul,
    )
    lbl_nota_anuladas.pack(side="left", padx=(4, 0))

    crear_boton(
        footer,
        "Cerrar",
        modal.destroy,
        tipo="secondary",
        icono="✖",
        tam_fuente=9,
        padx=14,
        pady=5,
    ).pack(side="right", padx=(10, 0))

    # 3. Barra superior de filtros por fecha
    bar_filtros = tk.Frame(modal, bg=t_m["bg_surface"], bd=1, relief="solid", padx=14, pady=10)
    bar_filtros.pack(fill="x", padx=15, pady=(12, 8))

    hoy_iso = datetime.now().strftime("%Y-%m-%d")
    var_fecha_ini = tk.StringVar(master=modal, value=hoy_iso)
    var_fecha_fin = tk.StringVar(master=modal, value=hoy_iso)

    tk.Label(
        bar_filtros,
        text="Fecha inicial:",
        font=("Segoe UI", 9, "bold"),
        bg=t_m["bg_surface"],
        fg=t_m["text_main"],
    ).pack(side="left", padx=(0, 4))

    e_fecha_ini = tk.Entry(
        bar_filtros,
        textvariable=var_fecha_ini,
        width=12,
        font=("Segoe UI", 9),
        bg=t_m["input_bg"],
        fg=t_m["input_fg"],
        insertbackground=t_m["input_insert"],
        relief="solid",
        bd=1,
    )
    e_fecha_ini.pack(side="left", padx=(0, 2), ipady=2)

    crear_boton(
        bar_filtros,
        "📅",
        lambda: _abrir_selector_fecha_calendario(modal, var_fecha_ini, "Fecha inicial"),
        tipo="secondary",
        tam_fuente=8,
        padx=5,
        pady=2,
    ).pack(side="left", padx=(0, 12))

    tk.Label(
        bar_filtros,
        text="Fecha final:",
        font=("Segoe UI", 9, "bold"),
        bg=t_m["bg_surface"],
        fg=t_m["text_main"],
    ).pack(side="left", padx=(0, 4))

    e_fecha_fin = tk.Entry(
        bar_filtros,
        textvariable=var_fecha_fin,
        width=12,
        font=("Segoe UI", 9),
        bg=t_m["input_bg"],
        fg=t_m["input_fg"],
        insertbackground=t_m["input_insert"],
        relief="solid",
        bd=1,
    )
    e_fecha_fin.pack(side="left", padx=(0, 2), ipady=2)

    crear_boton(
        bar_filtros,
        "📅",
        lambda: _abrir_selector_fecha_calendario(modal, var_fecha_fin, "Fecha final"),
        tipo="secondary",
        tam_fuente=8,
        padx=5,
        pady=2,
    ).pack(side="left", padx=(0, 12))

    lbl_estado_periodo = tk.Label(
        bar_filtros,
        text="",
        font=("Segoe UI", 8, "italic"),
        bg=t_m["bg_surface"],
        fg=t_m["text_muted"],
    )
    lbl_estado_periodo.pack(side="right", padx=4)

    # 4. Banner informativo cuando no existen ventas en el período seleccionado
    f_aviso_vacio = tk.Frame(modal, bg=t_m["bg_surface"], bd=1, relief="solid", padx=12, pady=6)
    lbl_aviso_vacio = tk.Label(
        f_aviso_vacio,
        text="",
        font=("Segoe UI", 9, "bold"),
        bg=t_m["bg_surface"],
        fg=t_m["text_secondary"],
    )
    lbl_aviso_vacio.pack(anchor="w")

    # 5. Tabla desplazable de historial de ventas
    frame_tabla = tk.Frame(modal, bg=t_m["bg_surface"], bd=1, relief="solid")
    frame_tabla.pack(fill="both", expand=True, padx=15, pady=(0, 12))

    cols_hist = (
        "Fecha de venta",
        "Hora",
        "Factura / Comprobante",
        "Cantidad vendida",
        "Precio unitario",
        "Descuento",
        "Total vendido",
        "Método de pago",
        "Vendedor responsable",
        "Estado",
    )
    tree_hist = ttk.Treeview(frame_tabla, columns=cols_hist, show="headings", selectmode="browse")
    for col_name in cols_hist:
        tree_hist.heading(col_name, text=col_name)

    tree_hist.column("Fecha de venta", width=100, anchor="center")
    tree_hist.column("Hora", width=78, anchor="center")
    tree_hist.column("Factura / Comprobante", width=130, anchor="center")
    tree_hist.column("Cantidad vendida", width=110, anchor="center")
    tree_hist.column("Precio unitario", width=110, anchor="e")
    tree_hist.column("Descuento", width=95, anchor="e")
    tree_hist.column("Total vendido", width=115, anchor="e")
    tree_hist.column("Método de pago", width=125, anchor="center")
    tree_hist.column("Vendedor responsable", width=135, anchor="w")
    tree_hist.column("Estado", width=90, anchor="center")

    tree_hist.tag_configure("Anulada", foreground=col_anul, font=("Segoe UI", 9, "italic"))
    tree_hist.tag_configure("Devolucion", foreground=col_dev, font=("Segoe UI", 9, "bold"))

    sort_mgr_hist = TreeviewSortManager(tree_hist)

    sc_y = ttk.Scrollbar(frame_tabla, orient="vertical", command=tree_hist.yview)
    sc_x = ttk.Scrollbar(frame_tabla, orient="horizontal", command=tree_hist.xview)
    tree_hist.configure(yscrollcommand=sc_y.set, xscrollcommand=sc_x.set)
    tree_hist.grid(row=0, column=0, sticky="nsew")
    sc_y.grid(row=0, column=1, sticky="ns")
    sc_x.grid(row=1, column=0, sticky="ew")
    frame_tabla.rowconfigure(0, weight=1)
    frame_tabla.columnconfigure(0, weight=1)

    estado_modal = {"unidad": unid_init, "ultimo_resultado": None}

    def ejecutar_consulta(*_args):
        f_ini_raw = var_fecha_ini.get().strip()
        f_fin_raw = var_fecha_fin.get().strip()
        try:
            res = obtener_historial_ventas_producto(
                codigo=cod_str if cod_str else None,
                producto_id=producto_id,
                tipo_producto=tipo_producto,
                fecha_inicio=f_ini_raw if f_ini_raw else None,
                fecha_fin=f_fin_raw if f_fin_raw else None,
                conn=conn,
            )
        except ValueError as ve:
            messagebox.showwarning("Filtro de Fecha Inválido", str(ve), parent=modal)
            return
        except Exception as ex:
            messagebox.showerror("Error de Consulta", f"No se pudo consultar el historial de ventas:\n{ex}", parent=modal)
            return

        estado_modal["ultimo_resultado"] = res
        prod_db = res.get("producto") or {}
        filtros_ap = res.get("filtros") or {}
        ventas_list = res.get("ventas") or []
        totales = res.get("totales") or {}

        # Actualizar identificación oficial del producto desde base de datos
        c_db = prod_db.get("codigo") or cod_str or "—"
        n_db = prod_db.get("nombre") or nom_init or "—"
        cat_db = (prod_db.get("categoria") or cat_init or "").strip()
        u_db = prod_db.get("unidad_medida") or unid_init or "Unidad"
        estado_modal["unidad"] = u_db

        lbl_prod_cod.config(text=f"Código: {c_db}")
        lbl_prod_nom.config(text=f"Producto: {n_db}")
        lbl_prod_cat.config(text=f"Categoría: {cat_db}" if cat_db else "")
        modal.title(f"Historial de venta — {c_db} | {n_db}")

        fi_norm = filtros_ap.get("fecha_inicio") or ""
        ff_norm = filtros_ap.get("fecha_fin") or ""
        if fi_norm:
            var_fecha_ini.set(fi_norm)
        if ff_norm:
            var_fecha_fin.set(ff_norm)

        if fi_norm and ff_norm:
            if fi_norm == ff_norm:
                txt_per = f"Período: {fi_norm}"
                desc_vacio = f"el día {fi_norm}"
            else:
                txt_per = f"Período: {fi_norm} al {ff_norm}"
                desc_vacio = f"el período {fi_norm} al {ff_norm}"
        elif fi_norm:
            txt_per = f"Desde: {fi_norm}"
            desc_vacio = f"fechas desde {fi_norm}"
        elif ff_norm:
            txt_per = f"Hasta: {ff_norm}"
            desc_vacio = f"fechas hasta {ff_norm}"
        else:
            txt_per = "Período: Todas las fechas"
            desc_vacio = "el historial registrado"
        lbl_estado_periodo.config(text=txt_per)

        for iid in tree_hist.get_children():
            tree_hist.delete(iid)

        if not ventas_list:
            msg_sin_ventas = f"📭 No existen ventas registradas para este producto en {desc_vacio}."
            lbl_aviso_vacio.config(text=msg_sin_ventas)
            f_aviso_vacio.pack(fill="x", padx=15, pady=(0, 8), before=frame_tabla)
            insertar_estado_vacio(tree_hist, msg_sin_ventas, col_mensaje_idx=2)
        else:
            f_aviso_vacio.pack_forget()
            for v in ventas_list:
                tipo_op = str(v.get("tipo_operacion") or "VENTA").upper()
                est_v = str(v.get("estado") or "Completada")
                u_item = v.get("unidad_medida") or u_db
                cant_val = float(v.get("cantidad") or 0.0)
                pu_val = float(v.get("precio_unitario") or 0.0)
                desc_val = float(v.get("descuento") or 0.0)
                tot_val = float(v.get("total_vendido") or 0.0)
                fac_txt = str(v.get("numero_factura") or "—")

                row_tags = ()
                if tipo_op == "ANULADA":
                    row_tags = ("Anulada",)
                elif tipo_op == "DEVOLUCION":
                    row_tags = ("Devolucion",)

                desc_txt = _fmt_moneda_hist(desc_val) if desc_val > 0.004 else "—"

                tree_hist.insert(
                    "",
                    "end",
                    values=(
                        v.get("fecha") or "—",
                        v.get("hora") or "—",
                        fac_txt,
                        formato_cant(cant_val, u_item),
                        _fmt_moneda_hist(pu_val),
                        desc_txt,
                        _fmt_moneda_hist(tot_val),
                        v.get("metodo_pago") or "Efectivo",
                        v.get("vendedor") or "Administrador",
                        est_v,
                    ),
                    tags=row_tags,
                )
            sort_mgr_hist.registrar_datos_cargados()

        tot_u = float(totales.get("cantidad_total") or 0.0)
        tot_d = float(totales.get("total_vendido") or 0.0)
        tot_t = int(totales.get("total_transacciones") or 0)
        tot_anul = int(totales.get("transacciones_anuladas") or 0)

        lbl_tot_unidades.config(text=formato_cant(tot_u, u_db))
        lbl_tot_dinero.config(text=_fmt_moneda_hist(tot_d))
        lbl_tot_transacciones.config(text=str(tot_t))
        if tot_anul > 0:
            lbl_nota_anuladas.config(
                text=f"🚫 {tot_anul} anulada{'s' if tot_anul != 1 else ''} excluida{'s' if tot_anul != 1 else ''} de los totales"
            )
        else:
            lbl_nota_anuladas.config(text="")

    def limpiar_filtros_fecha():
        var_fecha_ini.set("")
        var_fecha_fin.set("")
        ejecutar_consulta()

    def filtrar_dia_hoy():
        h_actual = datetime.now().strftime("%Y-%m-%d")
        var_fecha_ini.set(h_actual)
        var_fecha_fin.set(h_actual)
        ejecutar_consulta()

    crear_boton(
        bar_filtros,
        "Consultar",
        ejecutar_consulta,
        tipo="primary",
        icono="🔍",
        tam_fuente=9,
        padx=10,
        pady=3,
    ).pack(side="left", padx=(0, 6))

    crear_boton(
        bar_filtros,
        "Limpiar filtros",
        limpiar_filtros_fecha,
        tipo="secondary",
        icono="🧹",
        tam_fuente=9,
        padx=10,
        pady=3,
    ).pack(side="left", padx=(0, 6))

    crear_boton(
        bar_filtros,
        "Hoy",
        filtrar_dia_hoy,
        tipo="secondary",
        icono="📆",
        tam_fuente=8,
        padx=8,
        pady=3,
    ).pack(side="left", padx=(0, 6))

    e_fecha_ini.bind("<Return>", ejecutar_consulta)
    e_fecha_fin.bind("<Return>", ejecutar_consulta)
    modal.bind("<Escape>", lambda e: modal.destroy())
    modal.protocol("WM_DELETE_WINDOW", modal.destroy)

    # Exponer referencias internas para pruebas automatizadas de interfaz sin alterar comportamiento
    modal._hist_refs = {
        "var_fecha_ini": var_fecha_ini,
        "var_fecha_fin": var_fecha_fin,
        "tree_hist": tree_hist,
        "lbl_prod_cod": lbl_prod_cod,
        "lbl_prod_nom": lbl_prod_nom,
        "lbl_prod_cat": lbl_prod_cat,
        "lbl_tot_unidades": lbl_tot_unidades,
        "lbl_tot_dinero": lbl_tot_dinero,
        "lbl_tot_transacciones": lbl_tot_transacciones,
        "lbl_aviso_vacio": lbl_aviso_vacio,
        "ejecutar_consulta": ejecutar_consulta,
        "limpiar_filtros_fecha": limpiar_filtros_fecha,
        "filtrar_dia_hoy": filtrar_dia_hoy,
        "estado_modal": estado_modal,
    }

    # Al abrir la ventana, mostrar por defecto las ventas del día actual
    ejecutar_consulta()
    return modal

# ==============================================================================
# APLICACIÓN PRINCIPAL DE INVENTARIO
# ==============================================================================

def iniciar_inventario(usuario_actual="Administrador", parent_pid="", parent=None):
    if parent:
        ventana = tk.Toplevel(parent)
    else:
        ventana = tk.Tk()
    parent_pid = parent_pid or os.environ.get("VMPOS_PARENT_PID", "")
    session_mgr.iniciar_vigilante_padre(ventana, parent_pid=parent_pid)
    iniciar_observador_tema(ventana)

    ventana.title(f"Inventario Profesional - {business_mgr.nombre}")
    t = aplicar_tema(ventana)
    calcular_geometria_segura(ventana, 1260, 780, 1020, 620)
    ventana.configure(bg=t["bg_app"])

    # 🎨 HEADER SUPERIOR CON RESUMEN RÁPIDO
    header = tk.Frame(ventana, bg=t["bg_header"], padx=20, pady=10)
    header.pack(fill="x")

    h_left = tk.Frame(header, bg=t["bg_header"])
    h_left.pack(side="left", fill="y")

    tk.Label(h_left, text="📦", font=("Segoe UI Emoji", 26), bg=t["bg_header"], fg="white").pack(side="left", padx=(0, 10))
    h_titles = tk.Frame(h_left, bg=t["bg_header"])
    h_titles.pack(side="left", fill="y")
    tk.Label(h_titles, text="CONTROL DE INVENTARIO Y BODEGA", font=("Segoe UI", 16, "bold"),
             bg=t["bg_header"], fg=t["text_header"]).pack(anchor="w")
    tk.Label(h_titles, text="Catálogo Unificado • Bodega • Vitrina • Traslados Atómicos • Kárdex",
             font=("Segoe UI", 10), bg=t["bg_header"], fg=t["text_header_sub"]).pack(anchor="w")

    h_right = tk.Frame(header, bg=t["bg_header"])
    h_right.pack(side="right", fill="y")

    def _limpiar_recursos_inv():
        try:
            session_mgr.cancelar_timers(ventana)
        except Exception:
            pass

    def _cerrar_inventario():
        _limpiar_recursos_inv()
        try:
            if ventana.winfo_exists():
                ventana.destroy()
        except Exception:
            pass

    ventana.protocol("WM_DELETE_WINDOW", _cerrar_inventario)
    ventana.bind("<Destroy>", lambda e: _limpiar_recursos_inv() if getattr(e, "widget", None) is ventana else None, add="+")

    def alternar_tema():
        theme_mgr.alternar_tema()
        _cerrar_inventario()
        nueva = iniciar_inventario(usuario_actual, parent_pid=parent_pid, parent=parent)
        if nueva:
            try:
                session_mgr.registrar_modulo("inventario", nueva)
            except Exception:
                pass

    btn_tema_txt = "☀️ Modo Claro" if theme_mgr.es_oscuro() else "🌙 Modo Oscuro"
    crear_boton(h_right, btn_tema_txt, alternar_tema, tipo="secondary", tam_fuente=8, padx=8, pady=2).pack(anchor="e", pady=(0, 4))

    lbl_reloj = tk.Label(h_right, text="", font=("Segoe UI", 10), bg=t["bg_header"], fg=t["text_header_sub"])
    lbl_reloj.pack(anchor="e")

    def actualizar_reloj():
        if ventana.winfo_exists():
            ahora = datetime.now()
            lbl_reloj.config(text=f"👤 {usuario_actual}  |  📅 {ahora.strftime('%d/%m/%Y %H:%M:%S')}")
            tid = ventana.after(1000, actualizar_reloj)
            session_mgr.registrar_timer(ventana, tid)
    actualizar_reloj()

    # 📊 BARRA DE KPI GLOBALES (Colores validados WCAG 2.1 AA >= 4.5:1)
    kpi_bar = tk.Frame(ventana, bg=t["bg_surface"], bd=1, relief="solid", padx=15, pady=8)
    kpi_bar.pack(fill="x", padx=15, pady=(10, 5))

    c_bodega = "#0284C7" if not theme_mgr.es_oscuro() else "#38BDF8"
    c_vitrina = "#047857" if not theme_mgr.es_oscuro() else "#34D399"
    c_val_total = "#7C3AED" if not theme_mgr.es_oscuro() else "#A78BFA"
    c_alertas = "#DC2626" if not theme_mgr.es_oscuro() else "#F87171"

    lbl_kpi_total_art = tk.Label(kpi_bar, text="Artículos: 0", font=("Segoe UI", 10, "bold"), bg=t["bg_surface"], fg=t["text_main"])
    lbl_kpi_total_art.pack(side="left", padx=12)

    lbl_kpi_bodega = tk.Label(kpi_bar, text="Bodega: 0 und ($0)", font=("Segoe UI", 10, "bold"), bg=t["bg_surface"], fg=c_bodega)
    lbl_kpi_bodega.pack(side="left", padx=12)

    lbl_kpi_vitrina = tk.Label(kpi_bar, text="Vitrina: 0 und ($0)", font=("Segoe UI", 10, "bold"), bg=t["bg_surface"], fg=c_vitrina)
    lbl_kpi_vitrina.pack(side="left", padx=12)

    lbl_kpi_val_total = tk.Label(kpi_bar, text="Total Inventario a Costo: $0", font=("Segoe UI", 10, "bold"), bg=t["bg_surface"], fg=c_val_total)
    lbl_kpi_val_total.pack(side="left", padx=12)

    lbl_kpi_alertas = tk.Label(kpi_bar, text="Alertas: 0", font=("Segoe UI", 10, "bold"), bg=t["bg_surface"], fg=c_alertas)
    lbl_kpi_alertas.pack(side="right", padx=12)

    def refrescar_kpis():
        try:
            res = obtener_resumen_indicadores()
            u_b = res.get("unidades_bodega", 0)
            v_b = res.get("valor_bodega_costo", 0)
            u_v = res.get("unidades_vitrina", 0)
            v_v = res.get("valor_vitrina_costo", 0)
            v_tot = res.get("valor_inventario_total", 0)
            tot_art = res.get("total_articulos", 0)
            n_alt = res.get("total_alertas", 0)

            lbl_kpi_total_art.config(text=f"📋 Catálogo: {tot_art} ítems")
            lbl_kpi_bodega.config(text=f"🏭 Bodega: {formato_cant(u_b)} ({formato_peso(v_b)})")
            lbl_kpi_vitrina.config(text=f"🏪 Vitrina: {formato_cant(u_v)} ({formato_peso(v_v)})")
            lbl_kpi_val_total.config(text=f"📦 Valor Total Costo: {formato_peso(v_tot)}")
            lbl_kpi_alertas.config(text=f"🔔 Alertas: {n_alt}")
            lbl_kpi_alertas.config(fg="#EF4444" if n_alt > 0 else "#10B981")
        except Exception as e:
            print(f"Error refrescando KPIs: {e}")

    # 📑 CONTENEDOR PRINCIPAL CON NOTEBOOK (6 SECCIONES)
    main_frame = tk.Frame(ventana, bg=t["bg_app"], padx=15, pady=5)
    main_frame.pack(fill="both", expand=True)

    notebook = ttk.Notebook(main_frame)
    notebook.pack(fill="both", expand=True)

    tab_catalogo = tk.Frame(notebook, bg=t["bg_surface"])
    tab_bodega = tk.Frame(notebook, bg=t["bg_surface"])
    tab_vitrina = tk.Frame(notebook, bg=t["bg_surface"])
    tab_traslados = tk.Frame(notebook, bg=t["bg_surface"])
    tab_compras = tk.Frame(notebook, bg=t["bg_surface"])
    tab_materiales = tk.Frame(notebook, bg=t["bg_surface"])
    tab_kardex = tk.Frame(notebook, bg=t["bg_surface"])

    notebook.add(tab_catalogo, text="📋 Catálogo de Artículos")
    notebook.add(tab_bodega, text="🏭 Bodega (Depósito)")
    notebook.add(tab_vitrina, text="🏪 Vitrina (Punto de Venta)")
    notebook.add(tab_traslados, text="🔄 Traslados Internos")
    notebook.add(tab_compras, text="📥 Entradas y Compras")
    notebook.add(tab_materiales, text="👷 Materiales de Operarios")
    notebook.add(tab_kardex, text="📜 Kárdex e Historial")

    # ==========================================================================
    # SECCIÓN 1: CATÁLOGO DE ARTÍCULOS
    # ==========================================================================
    bar_cat = tk.Frame(tab_catalogo, bg=t["bg_surface"], padx=15, pady=8)
    bar_cat.pack(fill="x")

    bar_cat_row1 = tk.Frame(bar_cat, bg=t["bg_surface"])
    bar_cat_row1.pack(fill="x", pady=(0, 6))

    tk.Label(bar_cat_row1, text="Buscar:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_filtro_cat = tk.StringVar()
    e_filtro_cat = tk.Entry(bar_cat_row1, textvariable=var_filtro_cat, width=22, font=("Segoe UI", 9),
                            bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"])
    e_filtro_cat.pack(side="left", padx=(0, 10))

    tk.Label(bar_cat_row1, text="Tipo:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_tipo_cat = tk.StringVar(value="Todos")
    cb_tipo_cat = ttk.Combobox(bar_cat_row1, textvariable=var_tipo_cat, values=["Todos", "Fisico", "Servicio"], state="readonly", width=10)
    cb_tipo_cat.pack(side="left", padx=(0, 10))

    var_incluir_serv_op = tk.BooleanVar(value=False)
    chk_serv_op_inv = tk.Checkbutton(
        bar_cat_row1,
        text="Servicios de operarios",
        variable=var_incluir_serv_op,
        bg=t["bg_surface"],
        fg=t["text_main"],
        activebackground=t["bg_surface"],
        selectcolor=t.get("bg_surface_alt", t["bg_surface"]),
        font=("Segoe UI", 9, "bold"),
        cursor="hand2",
    )
    chk_serv_op_inv.pack(side="left", padx=(4, 8))

    bar_cat_row2 = tk.Frame(bar_cat, bg=t["bg_surface"])
    bar_cat_row2.pack(fill="x")

    tk.Label(bar_cat_row2, text="Categoría:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_cat_filtro = tk.StringVar(value="Todas")
    cb_cat_filtro = ttk.Combobox(bar_cat_row2, textvariable=var_cat_filtro, state="readonly", width=14)
    cb_cat_filtro.pack(side="left", padx=(0, 8))

    tk.Label(bar_cat_row2, text="Proveedor:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_prov_filtro = tk.StringVar(value="Todos")
    cb_prov_filtro = ttk.Combobox(bar_cat_row2, textvariable=var_prov_filtro, state="readonly", width=14)
    cb_prov_filtro.pack(side="left", padx=(0, 8))

    tk.Label(bar_cat_row2, text="Estado:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_est_filtro = tk.StringVar(value="Todos")
    cb_est_filtro = ttk.Combobox(bar_cat_row2, textvariable=var_est_filtro, values=["Todos", "Activo", "Inactivo"], state="readonly", width=9)
    cb_est_filtro.pack(side="left", padx=(0, 8))

    tk.Label(bar_cat_row2, text="Disponibilidad:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_disp_filtro = tk.StringVar(value="Todos")
    cb_disp_filtro = ttk.Combobox(bar_cat_row2, textvariable=var_disp_filtro,
                                  values=["Todos", "En Stock (>0)", "Bajo Stock (≤ Mínimo)", "Agotado (0)"], state="readonly", width=15)
    cb_disp_filtro.pack(side="left", padx=(0, 8))

    def refrescar_combos_catalogo():
        cats = ["Todas"] + obtener_categorias_locales()
        cb_cat_filtro["values"] = cats
        if var_cat_filtro.get() not in cats:
            var_cat_filtro.set("Todas")

        provs = ["Todos"] + [p[1] for p in obtener_proveedores_locales()]
        cb_prov_filtro["values"] = provs
        if var_prov_filtro.get() not in provs:
            var_prov_filtro.set("Todos")

    def limpiar_filtros_catalogo():
        var_filtro_cat.set("")
        var_tipo_cat.set("Todos")
        var_cat_filtro.set("Todas")
        var_prov_filtro.set("Todos")
        var_est_filtro.set("Todos")
        var_disp_filtro.set("Todos")
        var_incluir_serv_op.set(False)
        cargar_tabla_catalogo()

    crear_boton(bar_cat_row2, "Limpiar Filtros", limpiar_filtros_catalogo, tipo="secondary", icono="🧹", tam_fuente=8, padx=6, pady=2).pack(side="left", padx=(0, 8))

    lbl_cat_contador = tk.Label(bar_cat_row2, text="", font=("Segoe UI", 8, "italic"), bg=t["bg_surface"], fg=t["text_muted"])
    lbl_cat_contador.pack(side="right", padx=5)

    sort_mgr_cat_holder = [None]
    cat_items_map = {}

    def cargar_tabla_catalogo():
        for r in tree_cat.get_children():
            tree_cat.delete(r)
        cat_items_map.clear()
        refrescar_combos_catalogo()
        items = obtener_catalogo(
            filtro=var_filtro_cat.get().strip(),
            categoria=var_cat_filtro.get(),
            tipo=var_tipo_cat.get(),
            estado=var_est_filtro.get(),
            proveedor=var_prov_filtro.get(),
            disponibilidad=var_disp_filtro.get(),
            incluir_servicios_operarios=bool(var_incluir_serv_op.get()),
            excluir_privados_operarios=(not bool(var_incluir_serv_op.get())),
        )
        if not items:
            insertar_estado_vacio(tree_cat, "🔍 No se encontraron artículos que coincidan con la búsqueda o filtros.", col_mensaje_idx=2)
            lbl_cat_contador.config(text="0 artículos encontrados")
        else:
            for it in items:
                p_id = it["id"]
                cod = it["codigo"]
                op_nom_cat = str(it.get("operario_nombre") or "").strip()
                nom = f"{it['nombre']} [Op: {op_nom_cat}]" if op_nom_cat else it["nombre"]
                tipo_p = it["tipo_producto"]
                cat = (f"{it['categoria'] or 'Servicios'} ({op_nom_cat})" if op_nom_cat else (it["categoria"] or "General"))
                u_med = it["unidad_medida"] or "Unidad"
                precio_v = formato_peso(it["precio"])
                costo_u = formato_peso(it["costo"])
                if tipo_p == "Servicio":
                    st_b = "—"
                    st_v = "—"
                    st_tot = "— (Servicio)"
                else:
                    st_b = formato_cant(it["stock_bodega"])
                    st_v = formato_cant(it["stock_vitrina"])
                    st_tot = formato_cant(it["stock"], u_med)
                est = it["estado"] or "Activo"

                iid_cat = tree_cat.insert("", "end", values=(
                    p_id, cod, nom, tipo_p, cat, u_med, precio_v, costo_u, st_b, st_v, st_tot, est
                ))
                cat_items_map[iid_cat] = dict(it)
            lbl_cat_contador.config(text=f"{len(items)} artículos encontrados")
            if sort_mgr_cat_holder[0]:
                sort_mgr_cat_holder[0].registrar_datos_cargados()
        refrescar_kpis()

    _debounce_cat = [None]
    def _on_filtro_cat_change(*a):
        if _debounce_cat[0]:
            try:
                ventana.after_cancel(_debounce_cat[0])
            except Exception:
                pass
        _debounce_cat[0] = ventana.after(200, cargar_tabla_catalogo)
        session_mgr.registrar_timer(ventana, _debounce_cat[0])

    var_filtro_cat.trace_add("write", _on_filtro_cat_change)
    cb_tipo_cat.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_catalogo())
    cb_cat_filtro.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_catalogo())
    cb_prov_filtro.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_catalogo())
    cb_est_filtro.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_catalogo())
    chk_serv_op_inv.config(command=cargar_tabla_catalogo)
    cb_disp_filtro.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_catalogo())

    # Botones Catálogo
    def abrir_modal_articulo(articulo_existente=None, on_creado_callback=None, ubicacion_destino=None, proveedor_preseleccionado=None, parent_modal=None):
        modal = tk.Toplevel(parent_modal or ventana)
        es_edicion = articulo_existente is not None
        art = articulo_existente if (es_edicion and isinstance(articulo_existente, dict)) else {}
        if es_edicion:
            tit_win = "Editar Artículo"
            tit_head = "✏️ Editar Artículo"
        elif ubicacion_destino == "BODEGA":
            tit_win = "Nuevo Artículo - Bodega"
            tit_head = "📦 Registrar Nuevo Artículo (Destino: Bodega)"
        elif ubicacion_destino == "VITRINA":
            tit_win = "Nuevo Artículo - Vitrina"
            tit_head = "🏬 Registrar Nuevo Artículo (Destino: Vitrina)"
        else:
            tit_win = "Nuevo Artículo en Catálogo"
            tit_head = "✨ Registrar Nuevo Artículo"

        modal.title(tit_win)
        t_mod = aplicar_tema(modal)
        calcular_geometria_segura(modal, 580, 680, 480, 480)
        modal.configure(bg=t_mod["bg_surface"])
        modal.transient(parent_modal or ventana)
        modal.grab_set()

        header_m = tk.Frame(modal, bg=t_mod["bg_surface"], padx=20, pady=10)
        header_m.pack(fill="x")
        tk.Label(header_m, text=tit_head,
                 font=("Segoe UI", 13, "bold"), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).pack(anchor="w")

        # Barra inferior fija con botones (siempre visible independientemente del tamaño de pantalla o scroll)
        f_footer = tk.Frame(modal, bg=t_mod["bg_surface_alt"], bd=1, relief="ridge", padx=15, pady=10)
        f_footer.pack(fill="x", side="bottom")

        sc = ScrollableContainer(modal, bg=t_mod["bg_surface"])
        sc.pack(fill="both", expand=True, padx=15, pady=5)
        f_fields = tk.Frame(sc.content_frame, bg=t_mod["bg_surface"])
        f_fields.pack(fill="both", expand=True, padx=10, pady=5)

        row_idx = 0
        # Tipo
        tk.Label(f_fields, text="Tipo de Artículo:", font=("Segoe UI", 9, "bold"), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).grid(row=row_idx, column=0, sticky="w", pady=4)
        var_tipo = tk.StringVar(value=art.get("tipo_producto", "Fisico") if es_edicion else "Fisico")
        cb_tipo = ttk.Combobox(f_fields, textvariable=var_tipo, values=["Fisico", "Servicio"], state="disabled" if es_edicion else "readonly", width=30)
        cb_tipo.grid(row=row_idx, column=1, sticky="w", pady=4, padx=5)

        row_idx += 1
        # Código
        tk.Label(f_fields, text="Código SKU:", font=("Segoe UI", 9, "bold"), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).grid(row=row_idx, column=0, sticky="w", pady=4)
        cod_sug = art.get("codigo", "") if es_edicion else sugerir_proximo_codigo(var_tipo.get())
        e_cod = tk.Entry(f_fields, font=("Segoe UI", 10), width=32, bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_cod.insert(0, cod_sug)
        if es_edicion:
            e_cod.config(state="readonly")
        e_cod.grid(row=row_idx, column=1, sticky="w", pady=4, padx=5)

        row_idx += 1
        # Código de barras
        tk.Label(f_fields, text="Código de Barras (opcional):", font=("Segoe UI", 9), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).grid(row=row_idx, column=0, sticky="w", pady=4)
        e_bar = tk.Entry(f_fields, font=("Segoe UI", 10), width=32, bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        if es_edicion and art.get("codigo_barras"):
            e_bar.insert(0, str(art.get("codigo_barras", "")))
        e_bar.grid(row=row_idx, column=1, sticky="w", pady=4, padx=5)

        row_idx += 1
        # Nombre
        tk.Label(f_fields, text="Nombre del Artículo:", font=("Segoe UI", 9, "bold"), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).grid(row=row_idx, column=0, sticky="w", pady=4)
        e_nom = tk.Entry(f_fields, font=("Segoe UI", 10), width=32, bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        if es_edicion:
            e_nom.insert(0, str(art.get("nombre", "")))
        e_nom.grid(row=row_idx, column=1, sticky="w", pady=4, padx=5)

        row_idx += 1
        # Categoría
        tk.Label(f_fields, text="Categoría:", font=("Segoe UI", 9), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).grid(row=row_idx, column=0, sticky="w", pady=4)
        var_cat = tk.StringVar(value=art.get("categoria", "General") if es_edicion else "General")
        e_cat = tk.Entry(f_fields, textvariable=var_cat, font=("Segoe UI", 10), width=32, bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_cat.grid(row=row_idx, column=1, sticky="w", pady=4, padx=5)

        row_idx += 1
        # Unidad de medida
        tk.Label(f_fields, text="Unidad de Medida Base:", font=("Segoe UI", 9), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).grid(row=row_idx, column=0, sticky="w", pady=4)
        var_u = tk.StringVar(value=art.get("unidad_medida", "Unidad") if es_edicion else "Unidad")
        cb_u = ttk.Combobox(f_fields, textvariable=var_u, values=TODAS_LAS_UNIDADES, state="readonly", width=30)
        cb_u.grid(row=row_idx, column=1, sticky="w", pady=4, padx=5)

        row_idx += 1
        # Precio de Venta
        tk.Label(f_fields, text="Precio de Venta:", font=("Segoe UI", 9, "bold"), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).grid(row=row_idx, column=0, sticky="w", pady=4)
        e_precio = CurrencyEntry(f_fields, initial_value=art.get("precio", 0.0) if es_edicion else 0.0,
                                 show_symbol=True, width=32, font=("Segoe UI", 10), bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_precio.grid(row=row_idx, column=1, sticky="w", pady=4, padx=5)

        row_idx += 1
        # Casilla «Precios varios» (dinámico en venta para servicios / recargas)
        var_precios_varios = tk.BooleanVar(value=bool(art.get("precio_variable", False)) if es_edicion else False)
        chk_precios_varios = tk.Checkbutton(
            f_fields,
            text="Precios varios (Permitir ingresar precio al vender en caja, ej: recargas)",
            variable=var_precios_varios,
            font=("Segoe UI", 9),
            bg=t_mod["bg_surface"],
            fg=t_mod["text_main"],
            activebackground=t_mod["bg_surface"],
            activeforeground=t_mod["text_main"],
            selectcolor=t_mod["input_bg"],
            cursor="hand2"
        )
        chk_precios_varios.grid(row=row_idx, column=1, sticky="w", pady=2, padx=5)

        row_idx += 1
        # Costo de adquisición
        tk.Label(f_fields, text="Costo de Adquisición / Directo:", font=("Segoe UI", 9, "bold"), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).grid(row=row_idx, column=0, sticky="w", pady=4)
        e_costo = CurrencyEntry(f_fields, initial_value=articulo_existente.get("costo", 0.0) if es_edicion else 0.0,
                                show_symbol=True, width=32, font=("Segoe UI", 10), bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_costo.grid(row=row_idx, column=1, sticky="w", pady=4, padx=5)

        row_idx += 1
        # Proveedor
        tk.Label(f_fields, text="Proveedor Habitual:", font=("Segoe UI", 9), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).grid(row=row_idx, column=0, sticky="w", pady=4)
        provs = obtener_proveedores_locales()
        lista_prov = ["Ninguno"] + [f"{p[0]} - {p[1]}" for p in provs]
        prov_actual = "Ninguno"
        if es_edicion and art.get("proveedor_id"):
            for p in provs:
                if p[0] == art.get("proveedor_id"):
                    prov_actual = f"{p[0]} - {p[1]}"
                    break
        elif proveedor_preseleccionado and not es_edicion:
            for p in provs:
                if p[0] == proveedor_preseleccionado or str(p[0]) == str(proveedor_preseleccionado):
                    prov_actual = f"{p[0]} - {p[1]}"
                    break
        var_prov = tk.StringVar(value=prov_actual)
        cb_prov = ttk.Combobox(f_fields, textvariable=var_prov, values=lista_prov, state="readonly", width=25)
        cb_prov.grid(row=row_idx, column=1, sticky="w", pady=4, padx=5)
        crear_boton(f_fields, "+", lambda: modal_crear_proveedor_rapido(modal, cb_prov, var_prov),
                    tipo="secondary", tam_fuente=8, padx=6, pady=2).grid(row=row_idx, column=2, sticky="w", padx=2)

        row_idx += 1
        # Comisión acordada con el proveedor habitual
        lbl_comision = tk.Label(f_fields, text="Comisión Acordada (%):", font=("Segoe UI", 9, "bold"), bg=t_mod["bg_surface"], fg=t_mod["text_main"])
        lbl_comision.grid(row=row_idx, column=0, sticky="w", pady=4)

        com_init = float(art.get("porcentaje_comision", 0.0) or 0.0) if es_edicion else 0.0
        var_comision = tk.StringVar(value=f"{com_init:g}" if com_init > 0 else "")
        f_comision_box = tk.Frame(f_fields, bg=t_mod["bg_surface"])
        f_comision_box.grid(row=row_idx, column=1, sticky="w", pady=4, padx=5)

        e_comision = tk.Entry(f_comision_box, textvariable=var_comision, font=("Segoe UI", 10), width=8, bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_comision.pack(side="left")
        lbl_pct = tk.Label(f_comision_box, text="%", font=("Segoe UI", 9, "bold"), bg=t_mod["bg_surface"], fg=t_mod["text_main"])
        lbl_pct.pack(side="left", padx=2)
        lbl_com_hint = tk.Label(f_comision_box, text="(Opcional, 0 a 100%. Ej: 10 para 10%)", font=("Segoe UI", 8, "italic"), bg=t_mod["bg_surface"], fg=t_mod["text_muted"])
        lbl_com_hint.pack(side="left", padx=(6, 0))

        # Campos específicos para productos físicos
        row_idx += 1
        lbl_sb = tk.Label(f_fields, text="Stock Inicial Bodega:", font=("Segoe UI", 9), bg=t_mod["bg_surface"], fg=t_mod["text_main"])
        lbl_sb.grid(row=row_idx, column=0, sticky="w", pady=4)
        e_sb = tk.Entry(f_fields, font=("Segoe UI", 10), width=32, bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_sb.insert(0, str(int(art.get("stock_bodega", 0))) if es_edicion else "0")
        if es_edicion:
            e_sb.config(state="readonly")
        e_sb.grid(row=row_idx, column=1, sticky="w", pady=4, padx=5)

        row_idx += 1
        lbl_sv = tk.Label(f_fields, text="Stock Inicial Vitrina:", font=("Segoe UI", 9), bg=t_mod["bg_surface"], fg=t_mod["text_main"])
        lbl_sv.grid(row=row_idx, column=0, sticky="w", pady=4)
        e_sv = tk.Entry(f_fields, font=("Segoe UI", 10), width=32, bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_sv.insert(0, str(int(art.get("stock_vitrina", 0))) if es_edicion else "0")
        if es_edicion:
            e_sv.config(state="readonly")
        e_sv.grid(row=row_idx, column=1, sticky="w", pady=4, padx=5)

        row_idx += 1
        lbl_smb = tk.Label(f_fields, text="Stock Mínimo Bodega:", font=("Segoe UI", 9), bg=t_mod["bg_surface"], fg=t_mod["text_main"])
        lbl_smb.grid(row=row_idx, column=0, sticky="w", pady=4)
        e_smb = tk.Entry(f_fields, font=("Segoe UI", 10), width=32, bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_smb.insert(0, str(int(art.get("stock_minimo_bodega", 5))) if es_edicion else "5")
        e_smb.grid(row=row_idx, column=1, sticky="w", pady=4, padx=5)

        row_idx += 1
        lbl_smv = tk.Label(f_fields, text="Stock Mínimo Vitrina:", font=("Segoe UI", 9), bg=t_mod["bg_surface"], fg=t_mod["text_main"])
        lbl_smv.grid(row=row_idx, column=0, sticky="w", pady=4)
        e_smv = tk.Entry(f_fields, font=("Segoe UI", 10), width=32, bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_smv.insert(0, str(int(art.get("stock_minimo_vitrina", 3))) if es_edicion else "3")
        e_smv.grid(row=row_idx, column=1, sticky="w", pady=4, padx=5)

        def actualizar_campos_segun_tipo(*a):
            t_sel = var_tipo.get()
            if t_sel == "Servicio":
                lbl_sb.grid_remove()
                e_sb.grid_remove()
                lbl_sv.grid_remove()
                e_sv.grid_remove()
                lbl_smb.grid_remove()
                e_smb.grid_remove()
                lbl_smv.grid_remove()
                e_smv.grid_remove()
            else:
                lbl_sb.grid()
                e_sb.grid()
                lbl_sv.grid()
                e_sv.grid()
                lbl_smb.grid()
                e_smb.grid()
                lbl_smv.grid()
                e_smv.grid()
            if not es_edicion:
                e_cod.delete(0, tk.END)
                e_cod.insert(0, sugerir_proximo_codigo(t_sel))

        def actualizar_campos_proveedor(*a):
            p_val = var_prov.get()
            tiene_prov = bool(p_val and p_val != "Ninguno")
            if tiene_prov:
                lbl_comision.grid()
                f_comision_box.grid()
            else:
                lbl_comision.grid_remove()
                f_comision_box.grid_remove()

        var_tipo.trace_add("write", actualizar_campos_segun_tipo)
        var_prov.trace_add("write", actualizar_campos_proveedor)
        actualizar_campos_segun_tipo()
        actualizar_campos_proveedor()

        def guardar_datos():
            cod = e_cod.get().strip()
            nom = e_nom.get().strip()
            t_art = var_tipo.get()
            p_venta = float(e_precio.get_value())
            c_adq = float(e_costo.get_value())
            c_bar = e_bar.get().strip()
            categoria = var_cat.get().strip() or "General"
            u_base = var_u.get().strip() or "Unidad"

            prov_id_val = None
            if var_prov.get() and var_prov.get() != "Ninguno":
                try:
                    prov_id_val = int(str(var_prov.get()).split("-")[0].strip())
                except Exception:
                    prov_id_val = None

            if not cod or not nom:
                messagebox.showwarning("Campos Requeridos", "El código y el nombre del artículo son obligatorios.", parent=modal)
                return

            # Validar comisión de proveedor
            porc_comision = 0.0
            if prov_id_val:
                c_str = var_comision.get().strip().replace("%", "")
                if c_str:
                    try:
                        porc_comision = float(c_str)
                    except ValueError:
                        messagebox.showwarning("Comisión Inválida", "El porcentaje de comisión debe ser un número válido entre 0 y 100.", parent=modal)
                        return
                    if porc_comision < 0 or porc_comision > 100:
                        messagebox.showwarning("Comisión Fuera de Rango", "El porcentaje de comisión debe estar entre 0% y 100%.", parent=modal)
                        return
            else:
                porc_comision = 0.0

            try:
                if es_edicion:
                    sm_b = float(e_smb.get().strip() or 5.0)
                    sm_v = float(e_smv.get().strip() or 3.0)
                    datos_up = {
                        "nombre": nom,
                        "tipo_producto": articulo_existente.get("tipo_producto", t_art),
                        "precio": p_venta,
                        "costo": c_adq,
                        "categoria": categoria,
                        "marca": articulo_existente.get("marca", ""),
                        "descripcion": articulo_existente.get("descripcion", ""),
                        "codigo_barras": c_bar,
                        "unidad_medida": u_base,
                        "proveedor_id": prov_id_val,
                        "precio_variable": 1 if var_precios_varios.get() else 0,
                        "porcentaje_comision": porc_comision,
                        "stock_minimo_bodega": sm_b,
                        "stock_minimo_vitrina": sm_v,
                        "estado": articulo_existente.get("estado", "Activo")
                    }
                    actualizar_articulo(articulo_existente.get("codigo") or articulo_existente["id"], datos_up)
                    messagebox.showinfo("Éxito", f"Artículo '{nom}' actualizado correctamente.", parent=modal)
                else:
                    st_b = float(e_sb.get().strip() or 0.0) if t_art == "Fisico" else 0.0
                    st_v = float(e_sv.get().strip() or 0.0) if t_art == "Fisico" else 0.0
                    sm_b = float(e_smb.get().strip() or 5.0) if t_art == "Fisico" else 0.0
                    sm_v = float(e_smv.get().strip() or 3.0) if t_art == "Fisico" else 0.0

                    datos_ins = {
                        "codigo": cod,
                        "nombre": nom,
                        "tipo_producto": t_art,
                        "precio": p_venta,
                        "costo": c_adq,
                        "categoria": categoria,
                        "codigo_barras": c_bar,
                        "unidad_medida": u_base,
                        "proveedor_id": prov_id_val,
                        "precio_variable": 1 if var_precios_varios.get() else 0,
                        "porcentaje_comision": porc_comision,
                        "stock_bodega": st_b,
                        "stock_vitrina": st_v,
                        "stock_minimo_bodega": sm_b,
                        "stock_minimo_vitrina": sm_v,
                        "estado": "Activo"
                    }
                    creado = crear_articulo(datos_ins, usuario=usuario_actual)
                    messagebox.showinfo("Éxito", f"Artículo '{nom}' registrado exitosamente en el catálogo.", parent=modal)

                modal.destroy()
                try:
                    cargar_tabla_catalogo()
                except Exception:
                    pass
                try:
                    cargar_tabla_bodega()
                except Exception:
                    pass
                try:
                    cargar_tabla_vitrina()
                except Exception:
                    pass
                if not es_edicion and on_creado_callback:
                    on_creado_callback(creado or datos_ins)
            except Exception as ex:
                mostrar_error(
                    "No se pudo guardar el producto",
                    str(ex),
                    parent=modal,
                    error=ex,
                    contexto="inventario.articulo",
                    operacion="guardar_datos",
                )

        crear_boton(f_footer, "Cancelar", modal.destroy, tipo="secondary", tam_fuente=9).pack(side="right", padx=5)
        crear_boton(f_footer, "Guardar Cambios" if es_edicion else "Registrar Artículo", guardar_datos, tipo="success", icono="💾", tam_fuente=9).pack(side="right", padx=5)

    def editar_articulo_seleccionado():
        sel = tree_cat.selection()
        if not sel:
            messagebox.showwarning("Aviso", "Seleccione una fila del catálogo para editar.", parent=ventana)
            return
        vals = tree_cat.item(sel[0])["values"]
        cod = str(vals[1])
        art = obtener_articulo_por_codigo(cod)
        if art:
            abrir_modal_articulo(art)

    def alternar_estado_seleccionado():
        sel = tree_cat.selection()
        if not sel:
            messagebox.showwarning("Aviso", "Seleccione un artículo de la tabla.", parent=ventana)
            return
        vals = tree_cat.item(sel[0])["values"]
        cod_sku = str(vals[1])
        nom = vals[2]
        tipo_sel = str(vals[3])
        est_actual = vals[11]
        nuevo_est = "Inactivo" if est_actual == "Activo" else "Activo"
        if messagebox.askyesno("Confirmar", f"¿Desea cambiar el estado de '{nom}' a '{nuevo_est}'?", parent=ventana):
            cambiar_estado_articulo(cod_sku, nuevo_est, tipo_producto=tipo_sel)
            cargar_tabla_catalogo()
            cargar_tabla_bodega()
            cargar_tabla_vitrina()
            refrescar_kpis()

    _modal_eliminar_art_ref = {"win": None}

    def eliminar_articulo_seleccionado():
        sel = tree_cat.selection()
        if not sel:
            messagebox.showwarning("Aviso", "Seleccione un producto o servicio del catálogo para eliminar.", parent=ventana)
            return
        iid = sel[0]
        tags_fila = tree_cat.item(iid, "tags") or ()
        if TreeviewSortManager.TAG_ESTADO_VACIO in tags_fila:
            messagebox.showwarning("Aviso", "Seleccione un artículo válido del catálogo.", parent=ventana)
            return

        art_map = cat_items_map.get(iid)
        if art_map:
            cod_sku = str(art_map.get("codigo") or "")
            nom = str(art_map.get("nombre") or "")
            tipo_sel = str(art_map.get("tipo_producto") or "Fisico")
        else:
            vals = tree_cat.item(iid)["values"]
            if not vals or len(vals) < 4:
                return
            cod_sku = str(vals[1])
            nom = str(vals[2])
            tipo_sel = str(vals[3])

        # Control de permisos en cliente y backend (el backend valida rol Admin o permiso productos.eliminar)
        rol_actual = str(getattr(session_mgr, "rol_actual", "") or "").strip().lower()
        es_admin_ui = (not rol_actual and "administrador" in str(usuario_actual).lower()) or (
            rol_actual in ("administrador", "admin", "gerente")
        )
        if rol_actual in ("operario", "operador") and tipo_sel != "Servicio":
            messagebox.showwarning(
                "Acceso restringido",
                "Solo un administrador o usuario autorizado puede eliminar productos físicos del catálogo.",
                parent=ventana,
            )
            return

        w_ant = _modal_eliminar_art_ref.get("win")
        if w_ant is not None:
            try:
                if w_ant.winfo_exists():
                    w_ant.lift()
                    w_ant.focus_force()
                    return
            except Exception:
                pass

        modal_del = tk.Toplevel(ventana)
        _modal_eliminar_art_ref["win"] = modal_del
        modal_del.title("Confirmar eliminación de producto")
        t_del = aplicar_tema(modal_del)
        calcular_geometria_segura(modal_del, 500, 340, 440, 300)
        modal_del.configure(bg=t_del["bg_surface"])
        modal_del.transient(ventana)
        modal_del.grab_set()

        body_del = tk.Frame(modal_del, bg=t_del["bg_surface"], padx=22, pady=18)
        body_del.pack(fill="both", expand=True)

        tk.Label(
            body_del,
            text="🗑️ Retirar artículo del catálogo",
            font=("Segoe UI", 13, "bold"),
            bg=t_del["bg_surface"],
            fg=t_del.get("accent_danger", "#DC2626"),
        ).pack(anchor="w", pady=(0, 8))

        tk.Label(
            body_del,
            text=f"Producto / Servicio: {nom}\nCódigo SKU: {cod_sku}   |   Tipo: {tipo_sel}",
            font=("Segoe UI", 10, "bold"),
            bg=t_del["bg_surface"],
            fg=t_del["text_main"],
            justify="left",
            wraplength=440,
        ).pack(anchor="w", pady=(0, 10))

        tk.Label(
            body_del,
            text=(
                "Este artículo dejará de estar disponible en el catálogo de ventas, inventarios y búsquedas "
                "para nuevas operaciones.\n\n"
                "Si tiene ventas, compras o movimientos históricos, sus facturas pasadas y registros contables "
                "se conservarán intactos."
            ),
            font=("Segoe UI", 9),
            bg=t_del["bg_surface"],
            fg=t_del["text_muted"],
            justify="left",
            wraplength=440,
        ).pack(anchor="w", pady=(0, 10))

        tk.Label(
            body_del,
            text="Motivo de eliminación (opcional):",
            font=("Segoe UI", 9, "bold"),
            bg=t_del["bg_surface"],
            fg=t_del["text_main"],
        ).pack(anchor="w")
        entry_motivo = tk.Entry(body_del, font=("Segoe UI", 10), bg=t_del.get("bg_input", "#FFFFFF"), fg=t_del["text_main"])
        entry_motivo.pack(fill="x", pady=(4, 14), ipady=4)

        btn_row = tk.Frame(body_del, bg=t_del["bg_surface"])
        btn_row.pack(fill="x", side="bottom")

        def _confirmar_eliminacion():
            btn_conf.config(state="disabled")
            try:
                motivo_val = entry_motivo.get().strip()
                res_del = eliminar_articulo(cod_sku, tipo_producto=tipo_sel, motivo=motivo_val)
                modal_del.destroy()
                cargar_tabla_catalogo()
                cargar_tabla_bodega()
                cargar_tabla_vitrina()
                refrescar_kpis()
                messagebox.showinfo(
                    "Artículo retirado",
                    str(res_del.get("message") or f"'{nom}' ({cod_sku}) retirado correctamente del catálogo activo."),
                    parent=ventana,
                )
            except Exception as exc:
                btn_conf.config(state="normal")
                mostrar_error("No se pudo eliminar el artículo", str(exc), parent=modal_del)

        crear_boton(btn_row, "Cancelar", modal_del.destroy, tipo="secondary", tam_fuente=9).pack(side="right", padx=(6, 0))
        btn_conf = crear_boton(btn_row, "Confirmar eliminación", _confirmar_eliminacion, tipo="danger", icono="🗑️", tam_fuente=9)
        btn_conf.pack(side="right")

    def abrir_historial_ventas_seleccionado():
        sel = tree_cat.selection()
        if not sel:
            messagebox.showwarning(
                "Aviso",
                "Seleccione un producto del catálogo para consultar su historial de venta.",
                parent=ventana,
            )
            return
        iid = sel[0]
        tags_fila = tree_cat.item(iid, "tags") or ()
        if TreeviewSortManager.TAG_ESTADO_VACIO in tags_fila:
            messagebox.showwarning(
                "Aviso",
                "Seleccione un producto válido del catálogo para consultar su historial de venta.",
                parent=ventana,
            )
            return
        art_map = cat_items_map.get(iid)
        if art_map:
            cod_sel = str(art_map.get("codigo") or "")
            pid_sel = art_map.get("id")
            tipo_sel = str(art_map.get("tipo_producto") or "Fisico")
            info_init = art_map
        else:
            vals = tree_cat.item(iid)["values"]
            if not vals or len(vals) < 5 or str(vals[1]).strip() in ("", "—"):
                messagebox.showwarning(
                    "Aviso",
                    "Seleccione un producto válido del catálogo para consultar su historial de venta.",
                    parent=ventana,
                )
                return
            pid_sel = int(vals[0]) if str(vals[0]).isdigit() else None
            cod_sel = str(vals[1]).strip()
            tipo_sel = str(vals[3]).strip()
            info_init = {
                "id": pid_sel,
                "codigo": cod_sel,
                "nombre": str(vals[2]),
                "tipo_producto": tipo_sel,
                "categoria": str(vals[4]),
                "unidad_medida": str(vals[5]) if len(vals) > 5 else "Unidad",
            }

        abrir_modal_historial_ventas_producto(
            parent_win=ventana,
            codigo=cod_sel,
            producto_id=pid_sel,
            tipo_producto=tipo_sel,
            info_inicial=info_init,
        )

    crear_boton(bar_cat_row1, "Actualizar", cargar_tabla_catalogo, tipo="secondary", icono="🔄", tam_fuente=9).pack(side="right", padx=3)
    crear_boton(bar_cat_row1, "Eliminar", eliminar_articulo_seleccionado, tipo="danger", icono="🗑️", tam_fuente=9).pack(side="right", padx=3)
    crear_boton(bar_cat_row1, "Activar/Inactivar", alternar_estado_seleccionado, tipo="secondary", icono="⚡", tam_fuente=9).pack(side="right", padx=3)
    crear_boton(bar_cat_row1, "Historial de venta", abrir_historial_ventas_seleccionado, tipo="info", icono="🧾", tam_fuente=9).pack(side="right", padx=3)
    crear_boton(bar_cat_row1, "Editar", editar_articulo_seleccionado, tipo="primary", icono="✏️", tam_fuente=9).pack(side="right", padx=3)
    crear_boton(bar_cat_row1, "Nuevo Artículo", lambda: abrir_modal_articulo(None), tipo="success", icono="➕", tam_fuente=9).pack(side="right", padx=3)

    # Tabla Catálogo
    frame_tree_cat = tk.Frame(tab_catalogo, bg=t["bg_surface"])
    frame_tree_cat.pack(fill="both", expand=True, padx=15, pady=(0, 15))

    cols_cat = ("ID", "Código SKU", "Nombre", "Tipo", "Categoría", "Unidad", "Precio Venta", "Costo Directo", "En Bodega", "En Vitrina", "Stock Total", "Estado")
    tree_cat = ttk.Treeview(frame_tree_cat, columns=cols_cat, show="headings", selectmode="browse")
    for c in cols_cat:
        tree_cat.heading(c, text=c)
    tree_cat.column("ID", width=45, anchor="center")
    tree_cat.column("Código SKU", width=95, anchor="center")
    tree_cat.column("Nombre", width=220, anchor="w")
    tree_cat.column("Tipo", width=80, anchor="center")
    tree_cat.column("Categoría", width=110, anchor="w")
    tree_cat.column("Unidad", width=75, anchor="center")
    tree_cat.column("Precio Venta", width=105, anchor="e")
    tree_cat.column("Costo Directo", width=105, anchor="e")
    tree_cat.column("En Bodega", width=85, anchor="center")
    tree_cat.column("En Vitrina", width=85, anchor="center")
    tree_cat.column("Stock Total", width=100, anchor="center")
    tree_cat.column("Estado", width=75, anchor="center")

    sort_mgr_cat = TreeviewSortManager(tree_cat)
    sort_mgr_cat_holder[0] = sort_mgr_cat

    sc_cat_y = ttk.Scrollbar(frame_tree_cat, orient="vertical", command=tree_cat.yview)
    sc_cat_x = ttk.Scrollbar(frame_tree_cat, orient="horizontal", command=tree_cat.xview)
    tree_cat.configure(yscrollcommand=sc_cat_y.set, xscrollcommand=sc_cat_x.set)
    tree_cat.grid(row=0, column=0, sticky="nsew")
    sc_cat_y.grid(row=0, column=1, sticky="ns")
    sc_cat_x.grid(row=1, column=0, sticky="ew")
    frame_tree_cat.rowconfigure(0, weight=1)
    frame_tree_cat.columnconfigure(0, weight=1)

    # ==========================================================================
    # SECCIÓN 2: BODEGA (DEPÓSITO)
    # ==========================================================================
    bar_bod = tk.Frame(tab_bodega, bg=t["bg_surface"], padx=15, pady=8)
    bar_bod.pack(fill="x")

    bar_bod_row1 = tk.Frame(bar_bod, bg=t["bg_surface"])
    bar_bod_row1.pack(fill="x", pady=(0, 6))

    tk.Label(bar_bod_row1, text="Buscar en Bodega:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_filtro_bod = tk.StringVar()
    e_filtro_bod = tk.Entry(bar_bod_row1, textvariable=var_filtro_bod, width=22, font=("Segoe UI", 9),
                            bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"])
    e_filtro_bod.pack(side="left", padx=(0, 10))

    bar_bod_row2 = tk.Frame(bar_bod, bg=t["bg_surface"])
    bar_bod_row2.pack(fill="x")

    tk.Label(bar_bod_row2, text="Categoría:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_cat_bod = tk.StringVar(value="Todas")
    cb_cat_bod = ttk.Combobox(bar_bod_row2, textvariable=var_cat_bod, state="readonly", width=14)
    cb_cat_bod.pack(side="left", padx=(0, 8))

    tk.Label(bar_bod_row2, text="Alerta / Stock:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_alerta_bod = tk.StringVar(value="Todos")
    cb_alerta_bod = ttk.Combobox(bar_bod_row2, textvariable=var_alerta_bod, values=["Todos", "Normal", "Bajo Stock (Alerta)", "Agotado (0)"], state="readonly", width=16)
    cb_alerta_bod.pack(side="left", padx=(0, 8))

    def refrescar_combos_bodega():
        cats = ["Todas"] + obtener_categorias_locales()
        cb_cat_bod["values"] = cats
        if var_cat_bod.get() not in cats:
            var_cat_bod.set("Todas")

    def limpiar_filtros_bodega():
        var_filtro_bod.set("")
        var_cat_bod.set("Todas")
        var_alerta_bod.set("Todos")
        cargar_tabla_bodega()

    crear_boton(bar_bod_row2, "Limpiar Filtros", limpiar_filtros_bodega, tipo="secondary", icono="🧹", tam_fuente=8, padx=6, pady=2).pack(side="left", padx=(0, 8))

    lbl_bod_contador = tk.Label(bar_bod_row2, text="", font=("Segoe UI", 8, "italic"), bg=t["bg_surface"], fg=t["text_muted"])
    lbl_bod_contador.pack(side="right", padx=5)

    sort_mgr_bod_holder = [None]

    def cargar_tabla_bodega():
        for r in tree_bod.get_children():
            tree_bod.delete(r)
        refrescar_combos_bodega()
        items = obtener_existencias_bodega(
            filtro=var_filtro_bod.get().strip(),
            categoria=var_cat_bod.get(),
            alerta=var_alerta_bod.get()
        )
        if not items:
            insertar_estado_vacio(tree_bod, "🔍 No hay existencias en bodega con los criterios seleccionados.", col_mensaje_idx=1)
            lbl_bod_contador.config(text="0 artículos encontrados")
        else:
            for it in items:
                tree_bod.insert("", "end", values=(
                    it["codigo"], it["nombre"], it["categoria"], it["unidad_medida"],
                    formato_cant(it["stock_bodega"]),
                    formato_cant(it["stock_minimo_bodega"]),
                    formato_peso(it["costo"]),
                    formato_peso(it["valor_total_bodega"]),
                    it["alerta_bodega"]
                ))
            lbl_bod_contador.config(text=f"{len(items)} artículos en bodega")
            if sort_mgr_bod_holder[0]:
                sort_mgr_bod_holder[0].registrar_datos_cargados()
        refrescar_kpis()

    _debounce_bod = [None]
    def _on_filtro_bod_change(*a):
        if _debounce_bod[0]:
            try:
                ventana.after_cancel(_debounce_bod[0])
            except Exception:
                pass
        _debounce_bod[0] = ventana.after(200, cargar_tabla_bodega)

    var_filtro_bod.trace_add("write", _on_filtro_bod_change)
    cb_cat_bod.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_bodega())
    cb_alerta_bod.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_bodega())

    def abrir_traslado_desde_bodega():
        sel = tree_bod.selection()
        cod_pre = None
        if sel:
            cod_pre = str(tree_bod.item(sel[0])["values"][0])
        notebook.select(tab_traslados)
        if cod_pre:
            cb_tras_prod.set(cod_pre)
            var_tras_origen.set("BODEGA")
            var_tras_destino.set("VITRINA")
            actualizar_info_traslado()

    def abrir_modal_ajuste(ubicacion_fija):
        modal = tk.Toplevel(ventana)
        modal.title(f"Ajuste de Conteo Físico - {ubicacion_fija}")
        t_mod = aplicar_tema(modal)
        calcular_geometria_segura(modal, 480, 420, 400, 340)
        modal.configure(bg=t_mod["bg_surface"])
        modal.transient(ventana)
        modal.grab_set()

        f_foot = tk.Frame(modal, bg=t_mod["bg_surface_alt"], bd=1, relief="ridge", padx=15, pady=8)
        f_foot.pack(fill="x", side="bottom")
        crear_boton(f_foot, "Cancelar", modal.destroy, tipo="secondary", tam_fuente=9).pack(side="right", padx=5)
        crear_boton(f_foot, "Aplicar Ajuste", lambda: confirmar_ajuste(), tipo="warning", icono="⚖️", tam_fuente=9).pack(side="right", padx=5)

        f_aj = tk.Frame(modal, bg=t_mod["bg_surface"], padx=20, pady=15)
        f_aj.pack(fill="both", expand=True)

        tk.Label(f_aj, text=f"⚖️ Conteo Físico en {ubicacion_fija}", font=("Segoe UI", 13, "bold"),
                 bg=t_mod["bg_surface"], fg=t_mod["text_main"]).pack(anchor="w", pady=(0, 10))

        art_seleccionado = [None]
        var_art_aj = tk.StringVar()

        lbl_saldo_actual = tk.Label(f_aj, text="Stock registrado en sistema: —", font=("Segoe UI", 10, "bold"),
                                    bg=t_mod["bg_surface"], fg=t_mod["text_muted"])
        lbl_saldo_actual.pack(anchor="w", pady=(0, 4))

        lbl_diferencia = tk.Label(f_aj, text="Diferencia física vs sistema: —", font=("Segoe UI", 10, "italic"),
                                  bg=t_mod["bg_surface"], fg=t_mod["text_muted"])
        lbl_diferencia.pack(anchor="w", pady=(0, 10))

        def recalcular_diferencia(*a):
            art = art_seleccionado[0]
            if not art:
                lbl_diferencia.config(text="Diferencia física vs sistema: —", fg=t_mod["text_muted"])
                return
            st_val = art["stock_bodega"] if ubicacion_fija == "BODEGA" else art["stock_vitrina"]
            u = art.get("unidad_medida") or "Unidad"
            txt = e_conteo.get().strip()
            if not txt:
                lbl_diferencia.config(text="Diferencia física vs sistema: —", fg=t_mod["text_muted"])
                return
            try:
                c_real = float(txt)
                diff = c_real - st_val
                if diff < 0:
                    lbl_diferencia.config(text=f"📉 Diferencia: {diff:g} {u} (Faltante)", fg="#DC2626")
                elif diff > 0:
                    lbl_diferencia.config(text=f"📈 Diferencia: +{diff:g} {u} (Sobrante)", fg="#10B981")
                else:
                    lbl_diferencia.config(text=f"✅ Diferencia: 0 {u} (Conteo exacto)", fg="#059669")
            except Exception:
                lbl_diferencia.config(text="Diferencia física vs sistema: —", fg=t_mod["text_muted"])

        def on_art_aj_sel(e=None):
            sel_txt = var_art_aj.get()
            if sel_txt and not sel_txt.startswith("⚠️"):
                cod = sel_txt.split(" - ")[0].strip()
                art = obtener_articulo_por_codigo(cod)
                if art:
                    art_seleccionado[0] = art
                    u = art.get("unidad_medida") or "Unidad"
                    st_val = art["stock_bodega"] if ubicacion_fija == "BODEGA" else art["stock_vitrina"]
                    lbl_saldo_actual.config(
                        text=f"📦 {art['nombre']} ({cod}) | Stock en {ubicacion_fija}: {formato_cant(st_val, u)}",
                        fg=t_mod["text_main"]
                    )
                    e_conteo.delete(0, tk.END)
                    e_conteo.insert(0, str(int(st_val) if float(st_val).is_integer() else st_val))
                    recalcular_diferencia()

        tk.Label(f_aj, text="Seleccione Artículo Físico:", font=("Segoe UI", 9, "bold"),
                 bg=t_mod["bg_surface"], fg=t_mod["text_main"]).pack(anchor="w", pady=(5, 2))
        articulos = obtener_catalogo(tipo="Fisico", solo_activos=True)
        lista_arts = [f"{a['codigo']} - {a['nombre']}" for a in articulos]
        f_cb_aj = tk.Frame(f_aj, bg=t_mod["bg_surface"])
        f_cb_aj.pack(fill="x", pady=(0, 10))
        cb_art_aj = ttk.Combobox(f_cb_aj, textvariable=var_art_aj, values=lista_arts, width=38)
        cb_art_aj.pack(side="left", fill="x", expand=True, padx=(0, 4))
        hacer_combobox_buscable(cb_art_aj, var_art_aj, lambda: articulos, on_select_callback=lambda *a: on_art_aj_sel(*a), parent_modal=modal, boton_lupa_parent=f_cb_aj)

        tk.Label(f_aj, text="Cantidad Real Contada (Física):", font=("Segoe UI", 9, "bold"),
                 bg=t_mod["bg_surface"], fg=t_mod["text_main"]).pack(anchor="w", pady=(5, 2))
        e_conteo = tk.Entry(f_aj, font=("Segoe UI", 11), bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_conteo.pack(fill="x", pady=(0, 10))
        e_conteo.bind("<KeyRelease>", recalcular_diferencia)

        tk.Label(f_aj, text="Motivo / Observación del Ajuste:", font=("Segoe UI", 9),
                 bg=t_mod["bg_surface"], fg=t_mod["text_main"]).pack(anchor="w", pady=(5, 2))
        e_motivo = tk.Entry(f_aj, font=("Segoe UI", 10), bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_motivo.pack(fill="x", pady=(0, 15))

        cb_art_aj.bind("<<ComboboxSelected>>", on_art_aj_sel)

        def confirmar_ajuste():
            sel_txt = var_art_aj.get()
            if not sel_txt:
                messagebox.showwarning("Aviso", "Seleccione un artículo.", parent=modal)
                return
            cod = sel_txt.split(" - ")[0]
            val_txt = e_conteo.get().strip()
            mot = e_motivo.get().strip()
            try:
                c_flt = float(val_txt)
                res = registrar_ajuste_inventario(cod, ubicacion_fija, c_flt, usuario=usuario_actual, motivo=mot)
                if "mensaje" in res:
                    messagebox.showinfo("Sin Cambios", res["mensaje"], parent=modal)
                else:
                    messagebox.showinfo("Éxito", f"Ajuste aplicado correctamente.\nNuevo stock en {ubicacion_fija}: {res['stock_nuevo']}", parent=modal)
                modal.destroy()
                cargar_tabla_bodega()
                cargar_tabla_vitrina()
                cargar_tabla_kardex()
            except Exception as ex:
                mostrar_error(
                    "No se pudo aplicar el ajuste",
                    str(ex),
                    parent=modal,
                    error=ex,
                    contexto="inventario.ajuste",
                    operacion="aplicar_ajuste",
                )

    crear_boton(bar_bod_row1, "Actualizar", cargar_tabla_bodega, tipo="secondary", icono="🔄", tam_fuente=9).pack(side="right", padx=3)
    crear_boton(bar_bod_row1, "Ajuste Conteo Físico", lambda: abrir_modal_ajuste("BODEGA"), tipo="warning", icono="⚖️", tam_fuente=9).pack(side="right", padx=3)
    crear_boton(bar_bod_row1, "Trasladar a Vitrina", abrir_traslado_desde_bodega, tipo="secondary", icono="🚚", tam_fuente=9).pack(side="right", padx=3)
    crear_boton(bar_bod_row1, "Entrada / Compra", lambda: abrir_modal_nueva_compra(), tipo="success", icono="📥", tam_fuente=9).pack(side="right", padx=3)
    crear_boton(bar_bod_row1, "Nuevo Artículo en Bodega", lambda: abrir_modal_articulo(ubicacion_destino="BODEGA"), tipo="primary", icono="➕", tam_fuente=9).pack(side="right", padx=3)

    frame_tree_bod = tk.Frame(tab_bodega, bg=t["bg_surface"])
    frame_tree_bod.pack(fill="both", expand=True, padx=15, pady=(0, 15))

    cols_bod = ("Código SKU", "Artículo", "Categoría", "Unidad", "Stock en Bodega", "Stock Mínimo", "Costo Unitario", "Valor Total a Costo", "Estado Alerta")
    tree_bod = ttk.Treeview(frame_tree_bod, columns=cols_bod, show="headings", selectmode="browse")
    for c in cols_bod:
        tree_bod.heading(c, text=c)
    tree_bod.column("Código SKU", width=95, anchor="center")
    tree_bod.column("Artículo", width=240, anchor="w")
    tree_bod.column("Categoría", width=120, anchor="w")
    tree_bod.column("Unidad", width=80, anchor="center")
    tree_bod.column("Stock en Bodega", width=110, anchor="center")
    tree_bod.column("Stock Mínimo", width=100, anchor="center")
    tree_bod.column("Costo Unitario", width=110, anchor="e")
    tree_bod.column("Valor Total a Costo", width=130, anchor="e")
    tree_bod.column("Estado Alerta", width=140, anchor="center")

    sort_mgr_bod = TreeviewSortManager(tree_bod)
    sort_mgr_bod_holder[0] = sort_mgr_bod

    sc_bod_y = ttk.Scrollbar(frame_tree_bod, orient="vertical", command=tree_bod.yview)
    tree_bod.configure(yscrollcommand=sc_bod_y.set)
    tree_bod.grid(row=0, column=0, sticky="nsew")
    sc_bod_y.grid(row=0, column=1, sticky="ns")
    frame_tree_bod.rowconfigure(0, weight=1)
    frame_tree_bod.columnconfigure(0, weight=1)

    # ==========================================================================
    # SECCIÓN 3: VITRINA (PUNTO DE VENTA)
    # ==========================================================================
    bar_vit = tk.Frame(tab_vitrina, bg=t["bg_surface"], padx=15, pady=8)
    bar_vit.pack(fill="x")

    bar_vit_row1 = tk.Frame(bar_vit, bg=t["bg_surface"])
    bar_vit_row1.pack(fill="x", pady=(0, 6))

    tk.Label(bar_vit_row1, text="Buscar en Vitrina:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_filtro_vit = tk.StringVar()
    e_filtro_vit = tk.Entry(bar_vit_row1, textvariable=var_filtro_vit, width=22, font=("Segoe UI", 9),
                            bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"])
    e_filtro_vit.pack(side="left", padx=(0, 10))

    bar_vit_row2 = tk.Frame(bar_vit, bg=t["bg_surface"])
    bar_vit_row2.pack(fill="x")

    tk.Label(bar_vit_row2, text="Categoría:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_cat_vit = tk.StringVar(value="Todas")
    cb_cat_vit = ttk.Combobox(bar_vit_row2, textvariable=var_cat_vit, state="readonly", width=14)
    cb_cat_vit.pack(side="left", padx=(0, 8))

    tk.Label(bar_vit_row2, text="Disponibilidad:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_disp_vit = tk.StringVar(value="Todos")
    cb_disp_vit = ttk.Combobox(bar_vit_row2, textvariable=var_disp_vit, values=["Todos", "Disponible", "Reponer Vitrina", "Agotado (0)"], state="readonly", width=16)
    cb_disp_vit.pack(side="left", padx=(0, 8))

    def refrescar_combos_vitrina():
        cats = ["Todas"] + obtener_categorias_locales()
        cb_cat_vit["values"] = cats
        if var_cat_vit.get() not in cats:
            var_cat_vit.set("Todas")

    def limpiar_filtros_vitrina():
        var_filtro_vit.set("")
        var_cat_vit.set("Todas")
        var_disp_vit.set("Todos")
        cargar_tabla_vitrina()

    crear_boton(bar_vit_row2, "Limpiar Filtros", limpiar_filtros_vitrina, tipo="secondary", icono="🧹", tam_fuente=8, padx=6, pady=2).pack(side="left", padx=(0, 8))

    lbl_vit_contador = tk.Label(bar_vit_row2, text="", font=("Segoe UI", 8, "italic"), bg=t["bg_surface"], fg=t["text_muted"])
    lbl_vit_contador.pack(side="right", padx=5)

    sort_mgr_vit_holder = [None]

    def cargar_tabla_vitrina():
        for r in tree_vit.get_children():
            tree_vit.delete(r)
        refrescar_combos_vitrina()
        items = obtener_existencias_vitrina(
            filtro=var_filtro_vit.get().strip(),
            categoria=var_cat_vit.get(),
            alerta=var_disp_vit.get()
        )
        if not items:
            insertar_estado_vacio(tree_vit, "🔍 No hay artículos en vitrina con los criterios seleccionados.", col_mensaje_idx=1)
            lbl_vit_contador.config(text="0 artículos encontrados")
        else:
            for it in items:
                tree_vit.insert("", "end", values=(
                    it["codigo"], it["nombre"], it["categoria"], it["unidad_medida"],
                    formato_cant(it["stock_vitrina"]),
                    formato_cant(it["stock_minimo_vitrina"]),
                    formato_peso(it["precio"]),
                    formato_peso(it["valor_venta_vitrina"]),
                    formato_cant(it["stock_bodega"]),
                    it["alerta_vitrina"]
                ))
            lbl_vit_contador.config(text=f"{len(items)} artículos en vitrina")
            if sort_mgr_vit_holder[0]:
                sort_mgr_vit_holder[0].registrar_datos_cargados()
        refrescar_kpis()

    _debounce_vit = [None]
    def _on_filtro_vit_change(*a):
        if _debounce_vit[0]:
            try:
                ventana.after_cancel(_debounce_vit[0])
            except Exception:
                pass
        _debounce_vit[0] = ventana.after(200, cargar_tabla_vitrina)

    var_filtro_vit.trace_add("write", _on_filtro_vit_change)
    cb_cat_vit.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_vitrina())
    cb_disp_vit.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_vitrina())

    def solicitar_reposicion_vitrina():
        sel = tree_vit.selection()
        cod_pre = None
        if sel:
            cod_pre = str(tree_vit.item(sel[0])["values"][0])
        notebook.select(tab_traslados)
        if cod_pre:
            cb_tras_prod.set(cod_pre)
            var_tras_origen.set("BODEGA")
            var_tras_destino.set("VITRINA")
            actualizar_info_traslado()

    crear_boton(bar_vit_row1, "Actualizar", cargar_tabla_vitrina, tipo="secondary", icono="🔄", tam_fuente=9).pack(side="right", padx=3)
    crear_boton(bar_vit_row1, "Ajuste Conteo Vitrina", lambda: abrir_modal_ajuste("VITRINA"), tipo="warning", icono="⚖️", tam_fuente=9).pack(side="right", padx=3)
    crear_boton(bar_vit_row1, "Solicitar Reposición (Bodega -> Vitrina)", solicitar_reposicion_vitrina, tipo="primary", icono="📥", tam_fuente=9).pack(side="right", padx=3)

    frame_tree_vit = tk.Frame(tab_vitrina, bg=t["bg_surface"])
    frame_tree_vit.pack(fill="both", expand=True, padx=15, pady=(0, 15))

    cols_vit = ("Código SKU", "Artículo", "Categoría", "Unidad", "Stock en Vitrina", "Stock Mínimo", "Precio Venta", "Valor Total Venta", "Disponible en Bodega", "Estado Disponibilidad")
    tree_vit = ttk.Treeview(frame_tree_vit, columns=cols_vit, show="headings", selectmode="browse")
    for c in cols_vit:
        tree_vit.heading(c, text=c)
    tree_vit.column("Código SKU", width=95, anchor="center")
    tree_vit.column("Artículo", width=220, anchor="w")
    tree_vit.column("Categoría", width=110, anchor="w")
    tree_vit.column("Unidad", width=75, anchor="center")
    tree_vit.column("Stock en Vitrina", width=110, anchor="center")
    tree_vit.column("Stock Mínimo", width=100, anchor="center")
    tree_vit.column("Precio Venta", width=105, anchor="e")
    tree_vit.column("Valor Total Venta", width=120, anchor="e")
    tree_vit.column("Disponible en Bodega", width=130, anchor="center")
    tree_vit.column("Estado Disponibilidad", width=150, anchor="center")

    sort_mgr_vit = TreeviewSortManager(tree_vit)
    sort_mgr_vit_holder[0] = sort_mgr_vit

    sc_vit_y = ttk.Scrollbar(frame_tree_vit, orient="vertical", command=tree_vit.yview)
    tree_vit.configure(yscrollcommand=sc_vit_y.set)
    tree_vit.grid(row=0, column=0, sticky="nsew")
    sc_vit_y.grid(row=0, column=1, sticky="ns")
    frame_tree_vit.rowconfigure(0, weight=1)
    frame_tree_vit.columnconfigure(0, weight=1)

    # ==========================================================================
    # SECCIÓN 4: TRASLADOS ENTRE UBICACIONES (PROCESO ATÓMICO)
    # ==========================================================================
    f_tras_main = tk.Frame(tab_traslados, bg=t["bg_surface"], padx=20, pady=15)
    f_tras_main.pack(fill="both", expand=True)

    # Panel Izquierdo: Formulario de traslado
    f_tras_form = tk.LabelFrame(f_tras_main, text=" 🚚 Nuevo Traslado de Mercancía ", font=("Segoe UI", 11, "bold"),
                                bg=t["bg_surface"], fg=t["text_main"], padx=15, pady=15)
    f_tras_form.pack(side="left", fill="y", padx=(0, 15))

    tk.Label(f_tras_form, text="Artículo a Trasladar:", font=("Segoe UI", 9, "bold"),
             bg=t["bg_surface"], fg=t["text_main"]).pack(anchor="w", pady=(0, 2))
    var_tras_prod = tk.StringVar()
    f_cb_tras = tk.Frame(f_tras_form, bg=t["bg_surface"])
    f_cb_tras.pack(fill="x", pady=(0, 10))
    cb_tras_prod = ttk.Combobox(f_cb_tras, textvariable=var_tras_prod, width=30)
    cb_tras_prod.pack(side="left", fill="x", expand=True, padx=(0, 4))
    hacer_combobox_buscable(cb_tras_prod, var_tras_prod, lambda: obtener_catalogo(tipo="Fisico", solo_activos=True), on_select_callback=lambda *a: actualizar_info_traslado(*a), parent_modal=ventana, boton_lupa_parent=f_cb_tras)

    # Origen y Destino
    f_orig_dest = tk.Frame(f_tras_form, bg=t["bg_surface"])
    f_orig_dest.pack(fill="x", pady=(0, 10))

    f_or = tk.Frame(f_orig_dest, bg=t["bg_surface"])
    f_or.pack(side="left", fill="x", expand=True, padx=(0, 5))
    tk.Label(f_or, text="Ubicación Origen:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).pack(anchor="w")
    var_tras_origen = tk.StringVar(value="BODEGA")
    cb_tras_origen = ttk.Combobox(f_or, textvariable=var_tras_origen, values=["BODEGA", "VITRINA"], state="readonly", width=14)
    cb_tras_origen.pack(fill="x", pady=2)

    f_de = tk.Frame(f_orig_dest, bg=t["bg_surface"])
    f_de.pack(side="right", fill="x", expand=True, padx=(5, 0))
    tk.Label(f_de, text="Ubicación Destino:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).pack(anchor="w")
    var_tras_destino = tk.StringVar(value="VITRINA")
    cb_tras_destino = ttk.Combobox(f_de, textvariable=var_tras_destino, values=["VITRINA", "BODEGA"], state="readonly", width=14)
    cb_tras_destino.pack(fill="x", pady=2)

    # Indicador dinámico de existencias
    f_box_saldos = tk.Frame(f_tras_form, bg=t["bg_surface_alt"], bd=1, relief="solid", padx=10, pady=10)
    f_box_saldos.pack(fill="x", pady=(0, 12))

    lbl_saldo_origen = tk.Label(f_box_saldos, text="Disponible en Origen: 0 und", font=("Segoe UI", 9, "bold"),
                                bg=t["bg_surface_alt"], fg="#3B82F6")
    lbl_saldo_origen.pack(anchor="w")
    lbl_saldo_destino = tk.Label(f_box_saldos, text="Disponible en Destino: 0 und", font=("Segoe UI", 9),
                                 bg=t["bg_surface_alt"], fg=t["text_muted"])
    lbl_saldo_destino.pack(anchor="w")
    lbl_proyeccion = tk.Label(f_box_saldos, text="Proyección post-traslado: —", font=("Segoe UI", 9, "italic"),
                              bg=t["bg_surface_alt"], fg="#10B981")
    lbl_proyeccion.pack(anchor="w", pady=(4, 0))

    tk.Label(f_tras_form, text="Cantidad a Trasladar:", font=("Segoe UI", 9, "bold"),
             bg=t["bg_surface"], fg=t["text_main"]).pack(anchor="w", pady=(0, 2))
    e_tras_cant = tk.Entry(f_tras_form, font=("Segoe UI", 11), bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"])
    e_tras_cant.pack(fill="x", pady=(0, 10))

    tk.Label(f_tras_form, text="Observaciones / Motivo:", font=("Segoe UI", 9),
             bg=t["bg_surface"], fg=t["text_main"]).pack(anchor="w", pady=(0, 2))
    e_tras_obs = tk.Entry(f_tras_form, font=("Segoe UI", 10), bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"])
    e_tras_obs.pack(fill="x", pady=(0, 15))

    def actualizar_info_traslado(*a):
        sel_txt = var_tras_prod.get()
        if not sel_txt:
            return
        cod = sel_txt.split(" - ")[0]
        art = obtener_articulo_por_codigo(cod)
        if not art:
            return
        orig = var_tras_origen.get()
        dest = var_tras_destino.get()
        u = art["unidad_medida"] or "Unidad"

        st_or = art["stock_bodega"] if orig == "BODEGA" else art["stock_vitrina"]
        st_de = art["stock_vitrina"] if dest == "VITRINA" else art["stock_bodega"]

        lbl_saldo_origen.config(text=f"Disponible en {orig}: {formato_cant(st_or, u)}")
        lbl_saldo_destino.config(text=f"Disponible en {dest}: {formato_cant(st_de, u)}")

        # Calcular proyección
        cant_txt = e_tras_cant.get().strip()
        try:
            c_flt = float(cant_txt)
            if c_flt > 0:
                p_or = st_or - c_flt
                p_de = st_de + c_flt
                lbl_proyeccion.config(text=f"Proyección: {orig} ({p_or:g}) -> {dest} ({p_de:g})")
                lbl_proyeccion.config(fg="#10B981" if p_or >= 0 else "#EF4444")
            else:
                lbl_proyeccion.config(text="Proyección post-traslado: —", fg=t["text_muted"])
        except Exception:
            lbl_proyeccion.config(text="Proyección post-traslado: —", fg=t["text_muted"])

    cb_tras_prod.bind("<<ComboboxSelected>>", actualizar_info_traslado)
    cb_tras_origen.bind("<<ComboboxSelected>>", actualizar_info_traslado)
    cb_tras_destino.bind("<<ComboboxSelected>>", actualizar_info_traslado)
    e_tras_cant.bind("<KeyRelease>", actualizar_info_traslado)

    def ejecutar_traslado_click():
        sel_txt = var_tras_prod.get()
        if not sel_txt:
            messagebox.showwarning("Aviso", "Seleccione un producto a trasladar.", parent=ventana)
            return
        cod = sel_txt.split(" - ")[0]
        orig = var_tras_origen.get()
        dest = var_tras_destino.get()
        cant_str = e_tras_cant.get().strip()
        obs = e_tras_obs.get().strip()

        try:
            res = ejecutar_traslado(cod, orig, dest, cant_str, usuario=usuario_actual, observaciones=obs)
            messagebox.showinfo(
                "Traslado Completado",
                f"✅ Traslado {res['numero_traslado']} ejecutado exitosamente.\n\n"
                f"Artículo: {res['producto']}\n"
                f"Movimiento: {res['cantidad']:g} und ({orig} -> {dest})\n"
                f"Saldo final en Bodega: {res['stock_bodega']:g}\n"
                f"Saldo final en Vitrina: {res['stock_vitrina']:g}",
                parent=ventana
            )
            e_tras_cant.delete(0, tk.END)
            e_tras_obs.delete(0, tk.END)
            actualizar_info_traslado()
            cargar_tabla_bodega()
            cargar_tabla_vitrina()
            cargar_tabla_traslados()
            cargar_tabla_kardex()
        except Exception as ex:
            messagebox.showerror("Error en Traslado", str(ex), parent=ventana)

    crear_boton(f_tras_form, "Ejecutar Traslado Atómico", ejecutar_traslado_click,
                tipo="success", icono="🚀", tam_fuente=10).pack(fill="x", ipady=4)

    # Panel Derecho: Historial de Traslados
    f_tras_hist = tk.LabelFrame(f_tras_main, text=" 📜 Historial de Traslados Registrados ", font=("Segoe UI", 11, "bold"),
                                bg=t["bg_surface"], fg=t["text_main"], padx=10, pady=10)
    f_tras_hist.pack(side="right", fill="both", expand=True)

    f_th_ctrl = tk.Frame(f_tras_hist, bg=t["bg_surface"], padx=5, pady=4)
    f_th_ctrl.pack(fill="x", pady=(0, 6))

    tk.Label(f_th_ctrl, text="Buscar:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_filtro_th = tk.StringVar()
    e_filtro_th = tk.Entry(f_th_ctrl, textvariable=var_filtro_th, width=16, font=("Segoe UI", 9),
                           bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"])
    e_filtro_th.pack(side="left", padx=(0, 8))

    tk.Label(f_th_ctrl, text="Trayectoria:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_tray_th = tk.StringVar(value="Todas")
    cb_tray_th = ttk.Combobox(f_th_ctrl, textvariable=var_tray_th, values=["Todas", "BODEGA ➔ VITRINA", "VITRINA ➔ BODEGA"], state="readonly", width=16)
    cb_tray_th.pack(side="left", padx=(0, 8))

    def limpiar_filtros_traslados():
        var_filtro_th.set("")
        var_tray_th.set("Todas")
        cargar_tabla_traslados()

    crear_boton(f_th_ctrl, "Limpiar", limpiar_filtros_traslados, tipo="secondary", icono="🧹", tam_fuente=8, padx=4, pady=1).pack(side="left", padx=(0, 6))
    crear_boton(f_th_ctrl, "Actualizar", lambda: cargar_tabla_traslados(), tipo="secondary", icono="🔄", tam_fuente=8, padx=4, pady=1).pack(side="right")

    cols_th = ("Nº Traslado", "Fecha", "Hora", "SKU", "Artículo", "Origen", "Destino", "Cantidad", "Usuario", "Estado")
    tree_th = ttk.Treeview(f_tras_hist, columns=cols_th, show="headings", selectmode="browse")
    for c in cols_th:
        tree_th.heading(c, text=c)
    tree_th.column("Nº Traslado", width=90, anchor="center")
    tree_th.column("Fecha", width=85, anchor="center")
    tree_th.column("Hora", width=75, anchor="center")
    tree_th.column("SKU", width=75, anchor="center")
    tree_th.column("Artículo", width=180, anchor="w")
    tree_th.column("Origen", width=75, anchor="center")
    tree_th.column("Destino", width=75, anchor="center")
    tree_th.column("Cantidad", width=75, anchor="center")
    tree_th.column("Usuario", width=95, anchor="center")
    tree_th.column("Estado", width=85, anchor="center")

    sort_mgr_th = TreeviewSortManager(tree_th)

    sc_th_y = ttk.Scrollbar(f_tras_hist, orient="vertical", command=tree_th.yview)
    tree_th.configure(yscrollcommand=sc_th_y.set)
    tree_th.pack(side="left", fill="both", expand=True)
    sc_th_y.pack(side="right", fill="y")

    def cargar_tabla_traslados():
        for r in tree_th.get_children():
            tree_th.delete(r)
        lista = obtener_historial_traslados(limit=300)
        f_txt = var_filtro_th.get().strip()
        tray_sel = var_tray_th.get()

        items_filtrados = []
        for t_item in lista:
            tray_txt = f"{t_item.get('ubicacion_origen', '')} ➔ {t_item.get('ubicacion_destino', '')}"
            if tray_sel != "Todas" and tray_sel != tray_txt:
                continue
            if f_txt:
                campos = [
                    t_item.get("numero_traslado"),
                    t_item.get("codigo_producto"),
                    t_item.get("nombre_producto"),
                    t_item.get("usuario"),
                    t_item.get("estado"),
                ]
                if not coincide_busqueda(campos, f_txt):
                    continue
            items_filtrados.append(t_item)

        if not items_filtrados:
            insertar_estado_vacio(tree_th, "🔍 No hay traslados registrados con estos criterios.", col_mensaje_idx=4)
        else:
            for t_item in items_filtrados:
                tree_th.insert("", "end", values=(
                    t_item["numero_traslado"], t_item["fecha"], t_item["hora"],
                    t_item["codigo_producto"], t_item["nombre_producto"],
                    t_item["ubicacion_origen"], t_item["ubicacion_destino"],
                    formato_cant(t_item["cantidad"]), t_item["usuario"], t_item["estado"]
                ))
            sort_mgr_th.registrar_datos_cargados()

        # Actualizar combo de productos de traslado
        prods_f = obtener_catalogo(tipo="Fisico", solo_activos=True)
        cb_tras_prod["values"] = [f"{p['codigo']} - {p['nombre']}" for p in prods_f]

    _debounce_th = [None]
    def _on_filtro_th_change(*a):
        if _debounce_th[0]:
            try:
                ventana.after_cancel(_debounce_th[0])
            except Exception:
                pass
        _debounce_th[0] = ventana.after(200, cargar_tabla_traslados)

    var_filtro_th.trace_add("write", _on_filtro_th_change)
    cb_tray_th.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_traslados())

    # ==========================================================================
    # SECCIÓN 5: ENTRADAS Y COMPRAS DE MERCANCÍA (CONVERSIÓN DE PRESENTACIONES)
    # ==========================================================================
    bar_cmp = tk.Frame(tab_compras, bg=t["bg_surface"], padx=15, pady=10)
    bar_cmp.pack(fill="x")

    tk.Label(bar_cmp, text="📥 Recepción de Compras de Mercancía a Proveedores", font=("Segoe UI", 12, "bold"),
             bg=t["bg_surface"], fg=t["text_main"]).pack(side="left")

    def abrir_modal_nueva_compra(compra_existente=None):
        es_edicion = bool(compra_existente)
        modal = tk.Toplevel(ventana)
        if es_edicion:
            modal.title(f"Editar Entrada / Compra {compra_existente.get('numero_compra', '')}")
        else:
            modal.title("Registrar Entrada / Compra de Mercancía")
        t_mod = aplicar_tema(modal)
        calcular_geometria_segura(modal, 780, 640, 680, 500)
        modal.configure(bg=t_mod["bg_surface"])
        modal.transient(ventana)
        modal.grab_set()

        f_top = tk.Frame(modal, bg=t_mod["bg_surface"], padx=20, pady=10)
        f_top.pack(fill="x")

        # Proveedor con botón de creación rápida
        tk.Label(f_top, text="Proveedor:", font=("Segoe UI", 9, "bold"), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).grid(row=0, column=0, sticky="w", pady=4)
        f_prov_box = tk.Frame(f_top, bg=t_mod["bg_surface"])
        f_prov_box.grid(row=0, column=1, sticky="w", pady=4, padx=5)

        p_list = obtener_proveedores_locales()
        var_cp_prov = tk.StringVar(value=f"{p_list[0][0]} - {p_list[0][1]}" if p_list else "Ninguno")
        cb_cp_prov = ttk.Combobox(f_prov_box, textvariable=var_cp_prov, values=[f"{p[0]} - {p[1]}" for p in p_list] or ["Ninguno"], state="readonly", width=22)
        cb_cp_prov.pack(side="left")

        def crear_prov_compra():
            modal_crear_proveedor_rapido(modal, combo_widget=cb_cp_prov, var_widget=var_cp_prov)

        crear_boton(f_prov_box, "+", crear_prov_compra, tipo="success", icono="➕", tam_fuente=8, padx=6, pady=2, tooltip="Crear nuevo proveedor").pack(side="left", padx=(4, 2))

        def abrir_popup_catalogo_distribuidor(auto_prompt=False):
            sel = var_cp_prov.get()
            if not sel or sel == "Ninguno" or " - " not in sel:
                if not auto_prompt:
                    messagebox.showwarning("Aviso", "Seleccione un proveedor válido primero.", parent=modal)
                return
            prov_id = int(sel.split(" - ")[0])
            prov_nom = sel.split(" - ", 1)[1]

            def _on_agregar(item_obj):
                items_en_compra.append(item_obj)
                _insertar_fila_item(item_obj)
                _recalcular_total()

            def _abrir_nuevo(on_creado_cb):
                abrir_modal_articulo(
                    articulo_existente=None,
                    on_creado_callback=on_creado_cb,
                    ubicacion_destino=var_cp_dest.get(),
                    proveedor_preseleccionado=prov_id,
                    parent_modal=modal
                )

            modal_productos_distribuidor(
                parent_modal=modal,
                proveedor_id=prov_id,
                proveedor_nombre=prov_nom,
                on_agregar_item_callback=_on_agregar,
                abrir_nuevo_articulo_callback=_abrir_nuevo
            )

        crear_boton(f_prov_box, "Catálogo", lambda: abrir_popup_catalogo_distribuidor(auto_prompt=False),
                    tipo="primary", icono="🏢", tam_fuente=8, padx=6, pady=2,
                    tooltip="Abrir ventana flotante con los productos de este distribuidor").pack(side="left", padx=(2, 0))
        cb_cp_prov.bind("<<ComboboxSelected>>", lambda e: abrir_popup_catalogo_distribuidor(auto_prompt=True))

        # Documento Factura
        tk.Label(f_top, text="Nº Factura / Remisión:", font=("Segoe UI", 9, "bold"), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).grid(row=0, column=2, sticky="w", pady=4, padx=(15, 0))
        e_cp_fac = tk.Entry(f_top, font=("Segoe UI", 10), width=20, bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_cp_fac.grid(row=0, column=3, sticky="w", pady=4, padx=5)

        # Ubicación receptora
        tk.Label(f_top, text="Ingresar a:", font=("Segoe UI", 9, "bold"), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).grid(row=1, column=0, sticky="w", pady=4)
        var_cp_dest = tk.StringVar(value="BODEGA")
        cb_cp_dest = ttk.Combobox(f_top, textvariable=var_cp_dest, values=["BODEGA", "VITRINA"], state="readonly", width=22)
        cb_cp_dest.grid(row=1, column=1, sticky="w", pady=4, padx=5)

        # Panel de ingreso de ítems
        f_add_item = tk.LabelFrame(modal, text=" 📦 Agregar Artículo a la Entrada ", font=("Segoe UI", 10, "bold"),
                                   bg=t_mod["bg_surface"], fg=t_mod["text_main"], padx=15, pady=8)
        f_add_item.pack(fill="x", padx=20, pady=5)

        # Fila 1: Artículo, botón Nuevo y Presentación
        f_ai_r1 = tk.Frame(f_add_item, bg=t_mod["bg_surface"])
        f_ai_r1.pack(fill="x", pady=2)

        tk.Label(f_ai_r1, text="Artículo:", font=("Segoe UI", 9, "bold"), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).pack(side="left", padx=(0, 5))
        var_ai_prod = tk.StringVar()
        f_cb_ai = tk.Frame(f_ai_r1, bg=t_mod["bg_surface"])
        f_cb_ai.pack(side="left", padx=(0, 4))
        cb_ai_prod = ttk.Combobox(f_cb_ai, textvariable=var_ai_prod, width=28)
        cb_ai_prod.pack(side="left")

        def crear_articulo_desde_compra():
            def on_creado(nuevo_art):
                recargar_combo_articulos(nuevo_art.get("codigo"))
            abrir_modal_articulo(articulo_existente=None, on_creado_callback=on_creado, ubicacion_destino=var_cp_dest.get())

        crear_boton(f_ai_r1, "Nuevo", crear_articulo_desde_compra, tipo="success", icono="➕", tam_fuente=8, padx=6, pady=2, tooltip="Crear nuevo artículo en catálogo").pack(side="left", padx=(0, 15))

        tk.Label(f_ai_r1, text="Presentación:", font=("Segoe UI", 9), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).pack(side="left", padx=(0, 5))
        var_ai_unid = tk.StringVar(value="Unidad")
        cb_ai_unid = ttk.Combobox(f_ai_r1, textvariable=var_ai_unid, values=["Caja", "Paquete", "Docena", "Unidad", "Kilogramo", "Litro", "Metro"], state="readonly", width=12)
        cb_ai_unid.pack(side="left")

        # Fila 2: Factor, Cantidad y Costo
        f_ai_r2 = tk.Frame(f_add_item, bg=t_mod["bg_surface"])
        f_ai_r2.pack(fill="x", pady=4)

        tk.Label(f_ai_r2, text="Contenido por Empaque (Factor):", font=("Segoe UI", 9), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).pack(side="left", padx=(0, 4))
        e_ai_factor = tk.Entry(f_ai_r2, width=7, font=("Segoe UI", 10), bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_ai_factor.insert(0, "1")
        e_ai_factor.pack(side="left", padx=(0, 12))

        tk.Label(f_ai_r2, text="Cant. Empaques:", font=("Segoe UI", 9), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).pack(side="left", padx=(0, 4))
        e_ai_cant = tk.Entry(f_ai_r2, width=7, font=("Segoe UI", 10), bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_ai_cant.insert(0, "1")
        e_ai_cant.pack(side="left", padx=(0, 12))

        tk.Label(f_ai_r2, text="Costo por Empaque:", font=("Segoe UI", 9), bg=t_mod["bg_surface"], fg=t_mod["text_main"]).pack(side="left", padx=(0, 4))
        e_ai_costo = CurrencyEntry(f_ai_r2, initial_value=0, show_symbol=True, width=15, font=("Segoe UI", 10),
                                   bg=t_mod["input_bg"], fg=t_mod["input_fg"], insertbackground=t_mod["input_insert"])
        e_ai_costo.pack(side="left")

        # Fila 3: Resultado de cálculo y botón prominente de AGREGAR A LA ENTRADA
        f_ai_r3 = tk.Frame(f_add_item, bg=t_mod["bg_surface"])
        f_ai_r3.pack(fill="x", pady=(4, 2))

        lbl_ai_res = tk.Label(f_ai_r3, text="Resultado: 1 unidades que ingresan a costo de $0 c/u", font=("Segoe UI", 9, "bold"),
                              bg=t_mod["bg_surface"], fg="#3B82F6")
        lbl_ai_res.pack(side="left", anchor="w")

        def actualizar_calculo_item(*a):
            try:
                fac = float(e_ai_factor.get().strip() or 1.0)
                cant = float(e_ai_cant.get().strip() or 1.0)
                cost_emp = float(e_ai_costo.get_value())
                tot_u = fac * cant
                c_u = cost_emp / fac if fac > 0 else cost_emp
                lbl_ai_res.config(text=f"Resultado: {tot_u:g} unidades que ingresan a costo de {formato_peso(c_u)} c/u (Subtotal: {formato_peso(cant * cost_emp)})")
            except Exception:
                lbl_ai_res.config(text="Resultado: —")

        def on_producto_seleccionado(event=None):
            sel_art = var_ai_prod.get()
            if not sel_art:
                return
            cod = sel_art.split(" - ")[0].strip()
            art = obtener_articulo_por_codigo(cod)
            if art:
                if float(e_ai_costo.get_value()) == 0.0 and art.get("costo"):
                    e_ai_costo.set_value(art["costo"])
                u = art.get("unidad_medida", "Unidad")
                if u in cb_ai_unid["values"]:
                    var_ai_unid.set(u)
                    if u in ("Unidad", "Kilogramo", "Litro", "Metro"):
                        e_ai_factor.delete(0, tk.END)
                        e_ai_factor.insert(0, "1")
            actualizar_calculo_item()

        def recargar_combo_articulos(codigo_sel=None):
            prods = obtener_catalogo(tipo="Fisico", solo_activos=True)
            vals = [f"{p['codigo']} - {p['nombre']}" for p in prods]
            cb_ai_prod["values"] = vals
            if codigo_sel:
                for v in vals:
                    if v.startswith(f"{codigo_sel} -"):
                        var_ai_prod.set(v)
                        on_producto_seleccionado()
                        break
            elif vals and (not var_ai_prod.get() or var_ai_prod.get() not in vals):
                var_ai_prod.set(vals[0])
                on_producto_seleccionado()
            elif not vals:
                var_ai_prod.set("")
                lbl_ai_res.config(text="💡 No hay artículos en catálogo. Presione '➕ Nuevo' para registrar el primero.")
            actualizar_calculo_item()

        cb_ai_prod.bind("<<ComboboxSelected>>", on_producto_seleccionado)
        hacer_combobox_buscable(cb_ai_prod, var_ai_prod, lambda: obtener_catalogo(tipo="Fisico", solo_activos=True), on_select_callback=lambda e: on_producto_seleccionado(), parent_modal=modal, boton_lupa_parent=f_cb_ai)
        e_ai_factor.bind("<KeyRelease>", actualizar_calculo_item)
        e_ai_cant.bind("<KeyRelease>", actualizar_calculo_item)
        e_ai_costo.bind("<KeyRelease>", actualizar_calculo_item)
        recargar_combo_articulos()

        items_en_compra = []

        # Barra inferior fija con total y botones de confirmación
        f_foot_cp = tk.Frame(modal, bg=t_mod["bg_surface_alt"], bd=1, relief="ridge", padx=15, pady=8)
        f_foot_cp.pack(fill="x", side="bottom")

        lbl_total_compra = tk.Label(modal, text="TOTAL ENTRADA: $0 COP", font=("Segoe UI", 12, "bold"),
                                    bg=t_mod["bg_surface"], fg="#10B981")
        lbl_total_compra.pack(side="bottom", anchor="e", padx=25, pady=5)

        # Tabla temporal de ítems a recibir (ocupa el espacio restante)
        f_grid_items = tk.Frame(modal, bg=t_mod["bg_surface"], padx=20, pady=5)
        f_grid_items.pack(fill="both", expand=True)

        cols_ci = ("Código", "Artículo", "Empaque", "Factor", "Cant. Empaques", "Unidades Base", "Costo Empaque", "Costo Unitario", "Subtotal")
        tree_ci = ttk.Treeview(f_grid_items, columns=cols_ci, show="headings", selectmode="browse")
        for c in cols_ci:
            tree_ci.heading(c, text=c)
        tree_ci.column("Código", width=75, anchor="center")
        tree_ci.column("Artículo", width=180, anchor="w")
        tree_ci.column("Empaque", width=75, anchor="center")
        tree_ci.column("Factor", width=60, anchor="center")
        tree_ci.column("Cant. Empaques", width=95, anchor="center")
        tree_ci.column("Unidades Base", width=95, anchor="center")
        tree_ci.column("Costo Empaque", width=105, anchor="e")
        tree_ci.column("Costo Unitario", width=105, anchor="e")
        tree_ci.column("Subtotal", width=110, anchor="e")

        sc_ci_y = ttk.Scrollbar(f_grid_items, orient="vertical", command=tree_ci.yview)
        tree_ci.configure(yscrollcommand=sc_ci_y.set)
        tree_ci.pack(side="left", fill="both", expand=True)
        sc_ci_y.pack(side="right", fill="y")

        def _recalcular_total():
            tot = sum(it["subtotal"] for it in items_en_compra)
            lbl_total_compra.config(text=f"TOTAL ENTRADA: {formato_peso(tot)}")

        def _insertar_fila_item(item_obj):
            tree_ci.insert("", "end", values=(
                item_obj["codigo"], item_obj["nombre"], item_obj["unidad_compra"],
                f"{item_obj['factor_conversion']:g}", f"{item_obj['cantidad_comprada']:g}",
                f"{item_obj['cantidad_unidades']:g}", formato_peso(item_obj["costo_unidad_compra"]),
                formato_peso(item_obj["costo_unitario_convertido"]), formato_peso(item_obj["subtotal"])
            ))

        def quitar_item_tabla():
            sel = tree_ci.selection()
            if not sel:
                messagebox.showwarning("Aviso", "Seleccione una fila de la tabla para quitarla.", parent=modal)
                return
            idx = tree_ci.index(sel[0])
            tree_ci.delete(sel[0])
            if 0 <= idx < len(items_en_compra):
                items_en_compra.pop(idx)
            _recalcular_total()

        estado_edicion = {"pendiente": False}

        def editar_item_tabla(event=None):
            """Carga el ítem seleccionado en el formulario superior para corregirlo y volver a agregarlo."""
            sel = tree_ci.selection()
            if not sel:
                messagebox.showwarning("Aviso", "Seleccione una fila de la tabla para editarla.", parent=modal)
                return
            if estado_edicion["pendiente"]:
                messagebox.showwarning("Aviso", "Primero vuelva a agregar el ítem que está editando (➕ Agregar a la Entrada).", parent=modal)
                return
            idx = tree_ci.index(sel[0])
            if not (0 <= idx < len(items_en_compra)):
                return
            it = items_en_compra.pop(idx)
            tree_ci.delete(sel[0])
            _recalcular_total()
            estado_edicion["pendiente"] = True

            vals = list(cb_ai_prod["values"])
            objetivo = next((v for v in vals if v.startswith(f"{it['codigo']} -")), None)
            if objetivo is None:
                objetivo = f"{it['codigo']} - {it['nombre']}"
                cb_ai_prod["values"] = vals + [objetivo]
            var_ai_prod.set(objetivo)
            if it["unidad_compra"] not in cb_ai_unid["values"]:
                cb_ai_unid["values"] = list(cb_ai_unid["values"]) + [it["unidad_compra"]]
            var_ai_unid.set(it["unidad_compra"])
            e_ai_factor.delete(0, tk.END)
            e_ai_factor.insert(0, f"{it['factor_conversion']:g}")
            e_ai_cant.delete(0, tk.END)
            e_ai_cant.insert(0, f"{it['cantidad_comprada']:g}")
            e_ai_costo.set_value(it["costo_unidad_compra"])
            actualizar_calculo_item()
            lbl_ai_res.config(text=f"✏️ Editando: {it['nombre']}. Corrija los valores y pulse '➕ Agregar a la Entrada'.")
            e_ai_cant.focus_set()

        tree_ci.bind("<Double-1>", editar_item_tabla)

        f_table_actions = tk.Frame(modal, bg=t_mod["bg_surface"], padx=20)
        f_table_actions.pack(fill="x")
        crear_boton(f_table_actions, "Editar Ítem", editar_item_tabla, tipo="primary", icono="✏️", tam_fuente=8, padx=6, pady=2).pack(side="left", padx=(0, 6))
        crear_boton(f_table_actions, "Quitar Ítem", quitar_item_tabla, tipo="secondary", icono="🗑️", tam_fuente=8, padx=6, pady=2).pack(side="left")

        def agregar_item_tabla():
            sel_art = var_ai_prod.get()
            if not sel_art:
                messagebox.showwarning("Aviso", "Seleccione un artículo.", parent=modal)
                cb_ai_prod.focus_set()
                return
            cod = sel_art.split(" - ")[0].strip()
            art = obtener_articulo_por_codigo(cod)
            if not art:
                messagebox.showwarning("Aviso", f"No se encontró el artículo '{cod}'.", parent=modal)
                return

            try:
                fac = float(e_ai_factor.get().strip() or 1.0)
                cant = float(e_ai_cant.get().strip() or 1.0)
                cost_emp = float(e_ai_costo.get_value())
                if fac <= 0 or cant <= 0 or cost_emp <= 0:
                    messagebox.showwarning("Valores Inválidos", "El factor, cantidad y costo deben ser mayores a cero.", parent=modal)
                    return
                unid_base_tot = fac * cant
                c_unit = cost_emp / fac
                sub = cant * cost_emp

                item_obj = {
                    "producto_id": art["id"],
                    "codigo": cod,
                    "nombre": art["nombre"],
                    "unidad_compra": var_ai_unid.get(),
                    "factor_conversion": fac,
                    "cantidad_comprada": cant,
                    "cantidad_unidades": unid_base_tot,
                    "costo_unidad_compra": cost_emp,
                    "costo_unitario_convertido": c_unit,
                    "subtotal": sub
                }
                items_en_compra.append(item_obj)
                estado_edicion["pendiente"] = False
                _insertar_fila_item(item_obj)
                _recalcular_total()
                lbl_ai_res.config(text=f"✅ Agregado: {cant:g} {var_ai_unid.get()} de {art['nombre']} ({formato_peso(sub)})")
                # Resetear campos para agilizar el ingreso del siguiente artículo
                e_ai_cant.delete(0, tk.END)
                e_ai_cant.insert(0, "1")
                e_ai_costo.set_value(0)
                cb_ai_prod.focus_set()
            except Exception as ex:
                messagebox.showerror("Error", str(ex), parent=modal)

        # Botón prominente en la fila 3 de f_add_item (siempre visible)
        crear_boton(f_ai_r3, "Agregar a la Entrada", agregar_item_tabla, tipo="primary", icono="➕", tam_fuente=9, padx=12, pady=3).pack(side="right")

        # Vincular tecla Enter para agregar automáticamente
        e_ai_factor.bind("<Return>", lambda e: agregar_item_tabla())
        e_ai_cant.bind("<Return>", lambda e: agregar_item_tabla())
        e_ai_costo.bind("<Return>", lambda e: agregar_item_tabla())

        def guardar_compra():
            # Si hay un ítem cargado en el formulario por "Editar Ítem" y no se re-agregó, agregarlo
            if estado_edicion["pendiente"]:
                agregar_item_tabla()
                if estado_edicion["pendiente"]:
                    return  # La validación falló; el usuario debe corregir los valores
            # Si no hay ítems pero hay datos válidos en el formulario superior, auto-agregar
            if not items_en_compra:
                sel_art = var_ai_prod.get()
                cost_emp = float(e_ai_costo.get_value())
                cant = float(e_ai_cant.get().strip() or 0.0)
                if sel_art and cost_emp > 0 and cant > 0:
                    agregar_item_tabla()

            if not items_en_compra:
                messagebox.showwarning("Aviso", "Agregue al menos un ítem a la entrada pulsando '➕ Agregar a la Entrada'.", parent=modal)
                return

            prov_txt = var_cp_prov.get()
            prov_id = None
            prov_nom = "Proveedor General"
            if prov_txt != "Ninguno":
                try:
                    prov_id = int(prov_txt.split(" - ")[0])
                    prov_nom = prov_txt.split(" - ", 1)[1]
                except Exception:
                    pass
            doc_fac = e_cp_fac.get().strip()
            dest = var_cp_dest.get()

            try:
                if es_edicion:
                    res = editar_compra(
                        compra_id=compra_existente["id"],
                        proveedor_id=prov_id,
                        proveedor_nombre=prov_nom,
                        doc_referencia=doc_fac,
                        items=items_en_compra,
                        ubicacion_destino=dest,
                        usuario=usuario_actual
                    )
                    messagebox.showinfo("Éxito", f"✅ Entrada {res['numero_compra']} actualizada correctamente.\nNuevo total: {formato_peso(res['total'])}", parent=modal)
                else:
                    res = registrar_compra_entrada(
                        proveedor_id=prov_id,
                        proveedor_nombre=prov_nom,
                        doc_referencia=doc_fac,
                        items=items_en_compra,
                        ubicacion_destino=dest,
                        usuario=usuario_actual
                    )
                    messagebox.showinfo("Éxito", f"✅ Entrada de mercancía {res['numero_compra']} registrada correctamente.\nTotal: {formato_peso(res['total'])}", parent=modal)
                modal.destroy()
                refrescar_tras_cambio_compra()
            except Exception as ex:
                messagebox.showerror("Error al Guardar", str(ex), parent=modal)

        # Precargar la información de la compra cuando se abre en modo edición
        if es_edicion:
            prov_id_ex = compra_existente.get("proveedor_id")
            prov_nom_ex = compra_existente.get("proveedor_nombre") or ""
            if prov_id_ex:
                etiqueta_prov = next((f"{p[0]} - {p[1]}" for p in p_list if str(p[0]) == str(prov_id_ex)),
                                     f"{prov_id_ex} - {prov_nom_ex}")
                if etiqueta_prov not in cb_cp_prov["values"]:
                    cb_cp_prov["values"] = list(cb_cp_prov["values"]) + [etiqueta_prov]
                var_cp_prov.set(etiqueta_prov)
            else:
                if "Ninguno" not in cb_cp_prov["values"]:
                    cb_cp_prov["values"] = list(cb_cp_prov["values"]) + ["Ninguno"]
                var_cp_prov.set("Ninguno")
            e_cp_fac.insert(0, compra_existente.get("documento_referencia") or "")
            var_cp_dest.set((compra_existente.get("ubicacion_destino") or "BODEGA").upper())

            for d in compra_existente.get("items", []):
                it = {
                    "producto_id": d.get("producto_id"),
                    "codigo": d.get("codigo_producto"),
                    "nombre": d.get("nombre_producto"),
                    "unidad_compra": d.get("unidad_compra") or "Unidad",
                    "factor_conversion": float(d.get("factor_conversion") or 1.0),
                    "cantidad_comprada": float(d.get("cantidad_comprada") or 0.0),
                    "cantidad_unidades": float(d.get("cantidad_unidades") or 0.0),
                    "costo_unidad_compra": float(d.get("costo_unidad_compra") or 0.0),
                    "costo_unitario_convertido": float(d.get("costo_unitario_convertido") or 0.0),
                    "subtotal": float(d.get("subtotal") or 0.0),
                }
                items_en_compra.append(it)
                _insertar_fila_item(it)
            _recalcular_total()
            e_ai_costo.set_value(0)
            lbl_ai_res.config(text=f"✏️ Editando {compra_existente.get('numero_compra', '')} ({compra_existente.get('fecha', '')}). "
                                   "Doble clic en un ítem para modificarlo.")

        crear_boton(f_foot_cp, "Cancelar", modal.destroy, tipo="secondary", tam_fuente=9).pack(side="right", padx=5)
        texto_guardar = "Guardar Cambios de la Entrada" if es_edicion else "Confirmar Entrada de Mercancía"
        crear_boton(f_foot_cp, texto_guardar, guardar_compra, tipo="success", icono="💾", tam_fuente=10).pack(side="right", padx=5)

    def refrescar_tras_cambio_compra():
        for fn in (lambda: cargar_tabla_bodega(), lambda: cargar_tabla_vitrina(),
                   lambda: cargar_tabla_catalogo(), lambda: cargar_tabla_compras(),
                   lambda: cargar_tabla_kardex(), lambda: refrescar_kpis()):
            try:
                fn()
            except Exception:
                pass

    def _compra_seleccionada():
        sel = tree_cmp.selection()
        if not sel:
            messagebox.showwarning("Aviso", "Seleccione una entrada / compra de la tabla.", parent=ventana)
            return None
        try:
            return int(sel[0])
        except (TypeError, ValueError):
            return None

    def editar_compra_seleccionada(event=None):
        cid = _compra_seleccionada()
        if cid is None:
            return
        datos = obtener_detalle_compra(cid)
        if not datos:
            messagebox.showerror("Error", "La compra seleccionada ya no existe.", parent=ventana)
            cargar_tabla_compras()
            return
        abrir_modal_nueva_compra(compra_existente=datos)

    def eliminar_compra_seleccionada():
        cid = _compra_seleccionada()
        if cid is None:
            return
        datos = obtener_detalle_compra(cid)
        if not datos:
            cargar_tabla_compras()
            return
        resumen = "\n".join(
            f"  • {d['nombre_producto']}: {float(d['cantidad_unidades']):g} unid."
            for d in datos.get("items", [])[:8]
        )
        if len(datos.get("items", [])) > 8:
            resumen += f"\n  • ... y {len(datos['items']) - 8} ítems más"
        if not messagebox.askyesno(
            "Eliminar Entrada / Compra",
            f"¿Eliminar la entrada {datos['numero_compra']} de {datos['proveedor_nombre']} "
            f"por {formato_peso(datos['total_compra'])}?\n\n"
            f"Se descontarán de {datos['ubicacion_destino']} las unidades que ingresaron:\n{resumen}\n\n"
            "Esta acción quedará registrada en el Kárdex.",
            parent=ventana
        ):
            return
        try:
            res = eliminar_compra(cid, usuario=usuario_actual)
            messagebox.showinfo("Eliminada", f"🗑️ La entrada {res['numero_compra']} fue eliminada y el inventario se ajustó.", parent=ventana)
            refrescar_tras_cambio_compra()
        except Exception as ex:
            messagebox.showerror("No se pudo eliminar", str(ex), parent=ventana)

    bar_cmp_row1 = tk.Frame(bar_cmp, bg=t["bg_surface"])
    bar_cmp_row1.pack(fill="x", pady=(0, 6))

    tk.Label(bar_cmp_row1, text="📥 Recepción de Compras de Mercancía a Proveedores", font=("Segoe UI", 11, "bold"),
             bg=t["bg_surface"], fg=t["text_main"]).pack(side="left")

    crear_boton(bar_cmp_row1, "Registrar Nueva Entrada / Compra", abrir_modal_nueva_compra, tipo="success", icono="➕", tam_fuente=9).pack(side="right")
    crear_boton(bar_cmp_row1, "Eliminar", eliminar_compra_seleccionada, tipo="danger", icono="🗑️", tam_fuente=9).pack(side="right", padx=(0, 6))
    crear_boton(bar_cmp_row1, "Ver / Editar", editar_compra_seleccionada, tipo="primary", icono="✏️", tam_fuente=9).pack(side="right", padx=(0, 6))

    bar_cmp_row2 = tk.Frame(bar_cmp, bg=t["bg_surface"])
    bar_cmp_row2.pack(fill="x")

    tk.Label(bar_cmp_row2, text="Buscar:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_filtro_cmp = tk.StringVar()
    e_filtro_cmp = tk.Entry(bar_cmp_row2, textvariable=var_filtro_cmp, width=18, font=("Segoe UI", 9),
                            bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"])
    e_filtro_cmp.pack(side="left", padx=(0, 10))

    tk.Label(bar_cmp_row2, text="Proveedor:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_prov_cmp = tk.StringVar(value="Todos")
    cb_prov_cmp = ttk.Combobox(bar_cmp_row2, textvariable=var_prov_cmp, state="readonly", width=16)
    cb_prov_cmp.pack(side="left", padx=(0, 10))

    tk.Label(bar_cmp_row2, text="Destino:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_dest_cmp = tk.StringVar(value="Todos")
    cb_dest_cmp = ttk.Combobox(bar_cmp_row2, textvariable=var_dest_cmp, values=["Todos", "BODEGA", "VITRINA"], state="readonly", width=10)
    cb_dest_cmp.pack(side="left", padx=(0, 10))

    def refrescar_combos_compras():
        provs = ["Todos"] + [p[1] for p in obtener_proveedores_locales()]
        cb_prov_cmp["values"] = provs
        if var_prov_cmp.get() not in provs:
            var_prov_cmp.set("Todos")

    def limpiar_filtros_compras():
        var_filtro_cmp.set("")
        var_prov_cmp.set("Todos")
        var_dest_cmp.set("Todos")
        cargar_tabla_compras()

    crear_boton(bar_cmp_row2, "Limpiar Filtros", limpiar_filtros_compras, tipo="secondary", icono="🧹", tam_fuente=8, padx=6, pady=2).pack(side="left", padx=(0, 8))
    crear_boton(bar_cmp_row2, "Actualizar", lambda: cargar_tabla_compras(), tipo="secondary", icono="🔄", tam_fuente=8, padx=6, pady=2).pack(side="left", padx=(0, 8))

    lbl_cmp_contador = tk.Label(bar_cmp_row2, text="", font=("Segoe UI", 8, "italic"), bg=t["bg_surface"], fg=t["text_muted"])
    lbl_cmp_contador.pack(side="right", padx=5)

    frame_tree_cmp = tk.Frame(tab_compras, bg=t["bg_surface"])
    frame_tree_cmp.pack(fill="both", expand=True, padx=15, pady=(0, 15))

    cols_cmp = ("Nº Entrada", "Fecha", "Hora", "Proveedor", "Doc. Factura", "Destino", "Total Compra", "Ítems", "Usuario", "Estado")
    tree_cmp = ttk.Treeview(frame_tree_cmp, columns=cols_cmp, show="headings", selectmode="browse")
    for c in cols_cmp:
        tree_cmp.heading(c, text=c)
    tree_cmp.column("Nº Entrada", width=95, anchor="center")
    tree_cmp.column("Fecha", width=85, anchor="center")
    tree_cmp.column("Hora", width=75, anchor="center")
    tree_cmp.column("Proveedor", width=180, anchor="w")
    tree_cmp.column("Doc. Factura", width=110, anchor="center")
    tree_cmp.column("Destino", width=85, anchor="center")
    tree_cmp.column("Total Compra", width=120, anchor="e")
    tree_cmp.column("Ítems", width=65, anchor="center")
    tree_cmp.column("Usuario", width=95, anchor="center")
    tree_cmp.column("Estado", width=85, anchor="center")

    sort_mgr_cmp = TreeviewSortManager(tree_cmp)

    sc_cmp_y = ttk.Scrollbar(frame_tree_cmp, orient="vertical", command=tree_cmp.yview)
    tree_cmp.configure(yscrollcommand=sc_cmp_y.set)
    tree_cmp.pack(side="left", fill="both", expand=True)
    sc_cmp_y.pack(side="right", fill="y")

    def cargar_tabla_compras():
        for r in tree_cmp.get_children():
            tree_cmp.delete(r)
        refrescar_combos_compras()
        lista = obtener_historial_compras(limit=300)
        prov_sel = normalizar_texto(var_prov_cmp.get())
        dest_sel = var_dest_cmp.get()
        f_txt = var_filtro_cmp.get().strip()

        items_filtrados = []
        for c_item in lista:
            if prov_sel and prov_sel != "todos" and normalizar_texto(c_item.get("proveedor_nombre")) != prov_sel:
                continue
            if dest_sel != "Todos" and c_item.get("ubicacion_destino") != dest_sel:
                continue
            if f_txt:
                campos = [
                    c_item.get("numero_compra"),
                    c_item.get("proveedor_nombre"),
                    c_item.get("documento_referencia"),
                    c_item.get("usuario"),
                    c_item.get("ubicacion_destino"),
                ]
                if not coincide_busqueda(campos, f_txt):
                    continue
            items_filtrados.append(c_item)

        if not items_filtrados:
            insertar_estado_vacio(tree_cmp, "🔍 No hay entradas o compras que coincidan con los filtros.", col_mensaje_idx=3)
            lbl_cmp_contador.config(text="0 compras encontradas")
        else:
            for c_item in items_filtrados:
                tree_cmp.insert("", "end", iid=str(c_item["id"]), values=(
                    c_item["numero_compra"], c_item["fecha"], c_item["hora"],
                    c_item["proveedor_nombre"], c_item["documento_referencia"] or "—",
                    c_item["ubicacion_destino"], formato_peso(c_item["total_compra"]),
                    c_item["cantidad_items"], c_item["usuario"], c_item["estado"]
                ))
            lbl_cmp_contador.config(text=f"{len(items_filtrados)} compras encontradas")
            sort_mgr_cmp.registrar_datos_cargados()

    _debounce_cmp = [None]
    def _on_filtro_cmp_change(*a):
        if _debounce_cmp[0]:
            try:
                ventana.after_cancel(_debounce_cmp[0])
            except Exception:
                pass
        _debounce_cmp[0] = ventana.after(200, cargar_tabla_compras)

    var_filtro_cmp.trace_add("write", _on_filtro_cmp_change)
    cb_prov_cmp.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_compras())
    cb_dest_cmp.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_compras())

    tree_cmp.bind("<Double-1>", editar_compra_seleccionada)
    tree_cmp.bind("<Delete>", lambda e: eliminar_compra_seleccionada())

    # ==========================================================================
    # SECCIÓN 6: KÁRDEX E HISTORIAL DE MOVIMIENTOS
    # ==========================================================================
    bar_kdx = tk.Frame(tab_kardex, bg=t["bg_surface"], padx=15, pady=8)
    bar_kdx.pack(fill="x")

    bar_kdx_row1 = tk.Frame(bar_kdx, bg=t["bg_surface"])
    bar_kdx_row1.pack(fill="x")

    tk.Label(bar_kdx_row1, text="Buscar:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_filtro_kdx = tk.StringVar()
    e_filtro_kdx = tk.Entry(bar_kdx_row1, textvariable=var_filtro_kdx, width=18, font=("Segoe UI", 9),
                            bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"])
    e_filtro_kdx.pack(side="left", padx=(0, 8))

    tk.Label(bar_kdx_row1, text="Tipo de Movimiento:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_tipo_kdx = tk.StringVar(value="Todos")
    tipos_mov_list = ["Todos", "ENTRADA_COMPRA", "ENTRADA_INICIAL", "TRASLADO_BODEGA_A_VITRINA", "TRASLADO_VITRINA_A_BODEGA", "VENTA", "DEVOLUCION_VENTA", "AJUSTE_POSITIVO", "AJUSTE_NEGATIVO", "REVERSION_COMPRA"]
    cb_tipo_kdx = ttk.Combobox(bar_kdx_row1, textvariable=var_tipo_kdx, values=tipos_mov_list, state="readonly", width=18)
    cb_tipo_kdx.pack(side="left", padx=(0, 8))

    tk.Label(bar_kdx_row1, text="Ubicación:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_ubic_kdx = tk.StringVar(value="Todas")
    cb_ubic_kdx = ttk.Combobox(bar_kdx_row1, textvariable=var_ubic_kdx, values=["Todas", "BODEGA", "VITRINA", "OPERARIO"], state="readonly", width=10)
    cb_ubic_kdx.pack(side="left", padx=(0, 8))

    def limpiar_filtros_kardex():
        var_filtro_kdx.set("")
        var_tipo_kdx.set("Todos")
        var_ubic_kdx.set("Todas")
        cargar_tabla_kardex()

    crear_boton(bar_kdx_row1, "Limpiar Filtros", limpiar_filtros_kardex, tipo="secondary", icono="🧹", tam_fuente=8, padx=6, pady=2).pack(side="left", padx=(0, 6))
    crear_boton(bar_kdx_row1, "Actualizar", lambda: cargar_tabla_kardex(), tipo="secondary", icono="🔄", tam_fuente=8, padx=6, pady=2).pack(side="left", padx=(0, 6))

    lbl_kdx_contador = tk.Label(bar_kdx_row1, text="", font=("Segoe UI", 8, "italic"), bg=t["bg_surface"], fg=t["text_muted"])
    lbl_kdx_contador.pack(side="right", padx=5)

    frame_tree_kdx = tk.Frame(tab_kardex, bg=t["bg_surface"])
    frame_tree_kdx.pack(fill="both", expand=True, padx=15, pady=(0, 15))

    cols_kdx = ("ID", "Fecha", "Hora", "Tipo Movimiento", "SKU", "Artículo", "Cantidad", "Trayectoria", "Costo Unit.", "Valor Total", "Referencia", "Usuario", "Observaciones")
    tree_kdx = ttk.Treeview(frame_tree_kdx, columns=cols_kdx, show="headings", selectmode="browse")
    for c in cols_kdx:
        tree_kdx.heading(c, text=c)
    tree_kdx.column("ID", width=45, anchor="center")
    tree_kdx.column("Fecha", width=80, anchor="center")
    tree_kdx.column("Hora", width=70, anchor="center")
    tree_kdx.column("Tipo Movimiento", width=170, anchor="center")
    tree_kdx.column("SKU", width=75, anchor="center")
    tree_kdx.column("Artículo", width=180, anchor="w")
    tree_kdx.column("Cantidad", width=95, anchor="center")
    tree_kdx.column("Trayectoria", width=160, anchor="center")
    tree_kdx.column("Costo Unit.", width=95, anchor="e")
    tree_kdx.column("Valor Total", width=105, anchor="e")
    tree_kdx.column("Referencia", width=120, anchor="center")
    tree_kdx.column("Usuario", width=95, anchor="center")
    tree_kdx.column("Observaciones", width=220, anchor="w")

    sort_mgr_kdx = TreeviewSortManager(tree_kdx)

    sc_kdx_y = ttk.Scrollbar(frame_tree_kdx, orient="vertical", command=tree_kdx.yview)
    sc_kdx_x = ttk.Scrollbar(frame_tree_kdx, orient="horizontal", command=tree_kdx.xview)
    tree_kdx.configure(yscrollcommand=sc_kdx_y.set, xscrollcommand=sc_kdx_x.set)
    tree_kdx.grid(row=0, column=0, sticky="nsew")
    sc_kdx_y.grid(row=0, column=1, sticky="ns")
    sc_kdx_x.grid(row=1, column=0, sticky="ew")
    frame_tree_kdx.rowconfigure(0, weight=1)
    frame_tree_kdx.columnconfigure(0, weight=1)

    def cargar_tabla_kardex():
        for r in tree_kdx.get_children():
            tree_kdx.delete(r)
        f_txt = var_filtro_kdx.get().strip()
        u_sel = var_ubic_kdx.get()
        items = obtener_kardex(
            filtro_codigo=f_txt if f_txt else None,
            tipo_movimiento=var_tipo_kdx.get()
        )
        items_filtrados = []
        for m in items:
            if u_sel != "Todas":
                tray = f"{m.get('ubicacion_origen', '')} {m.get('ubicacion_destino', '')}".upper()
                if u_sel not in tray:
                    continue
            if f_txt:
                campos = [
                    m.get("codigo_producto"),
                    m.get("nombre_producto"),
                    m.get("referencia"),
                    m.get("usuario"),
                    m.get("observaciones"),
                ]
                if not coincide_busqueda(campos, f_txt):
                    continue
            items_filtrados.append(m)

        if not items_filtrados:
            insertar_estado_vacio(tree_kdx, "🔍 No se encontraron movimientos en el kárdex con estos criterios.", col_mensaje_idx=5)
            lbl_kdx_contador.config(text="0 movimientos encontrados")
        else:
            for m in items_filtrados:
                tree_kdx.insert("", "end", values=(
                    m["id"], m["fecha"], m["hora"], m["tipo_movimiento"],
                    m["codigo_producto"], m["nombre_producto"],
                    formato_cant(m["cantidad"], m["unidad_medida"]),
                    f"{m['ubicacion_origen']} ➔ {m['ubicacion_destino']}",
                    formato_peso(m["costo_unitario"]),
                    formato_peso(m["valor_total"]),
                    m["referencia"], m["usuario"], m["observaciones"]
                ))
            lbl_kdx_contador.config(text=f"{len(items_filtrados)} movimientos")
            sort_mgr_kdx.registrar_datos_cargados()

    _debounce_kdx = [None]
    def _on_filtro_kdx_change(*a):
        if _debounce_kdx[0]:
            try:
                ventana.after_cancel(_debounce_kdx[0])
            except Exception:
                pass
        _debounce_kdx[0] = ventana.after(200, cargar_tabla_kardex)

    var_filtro_kdx.trace_add("write", _on_filtro_kdx_change)
    cb_tipo_kdx.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_kardex())
    cb_ubic_kdx.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_kardex())

    # ==========================================================================
    # SECCIÓN 7: MATERIALES DE OPERARIOS (BODEGA, TRASLADOS, CONSUMOS Y SALDOS)
    # ==========================================================================
    from interface.materiales_manager import (
        obtener_trabajadores_para_materiales,
        obtener_materiales_catalogo,
        obtener_resumen_todos_operarios,
        obtener_historial_materiales,
        trasladar_bodega_a_operario,
        devolver_operario_a_bodega,
        registrar_desperdicio_material,
        obtener_presentaciones_material,
        guardar_presentacion_material,
        obtener_kpis_materiales
    )

    # 1. Barra de KPIs / Tarjetas Resumen de Materiales
    bar_mat_kpis = tk.Frame(tab_materiales, bg=t["bg_surface"], padx=15, pady=8)
    bar_mat_kpis.pack(fill="x")

    def _crear_badge_mat(parent_f, titulo, valor, color_fg="#3B82F6"):
        f = tk.Frame(parent_f, bg=t["bg_card"], bd=1, relief="solid", padx=10, pady=5)
        f.pack(side="left", padx=4, fill="y")
        tk.Label(f, text=titulo, font=("Segoe UI", 8), bg=t["bg_card"], fg=t["text_muted"]).pack(anchor="w")
        lbl_v = tk.Label(f, text=valor, font=("Segoe UI", 11, "bold"), bg=t["bg_card"], fg=color_fg)
        lbl_v.pack(anchor="w")
        return lbl_v

    badge_mat_bodega = _crear_badge_mat(bar_mat_kpis, "Stock en Bodega", "0", color_fg="#2563eb")
    badge_mat_operarios = _crear_badge_mat(bar_mat_kpis, "En Poder de Operarios", "0", color_fg="#059669")
    badge_mat_consumido = _crear_badge_mat(bar_mat_kpis, "Consumido en Trabajos", "0", color_fg="#7c3aed")
    badge_mat_desperdicio = _crear_badge_mat(bar_mat_kpis, "Desperdiciado / Merma", "0", color_fg="#dc2626")
    badge_mat_devuelto = _crear_badge_mat(bar_mat_kpis, "Devuelto a Bodega", "0", color_fg="#d97706")

    # 2. Barra de Filtros y Acciones
    bar_mat_ctrl = tk.Frame(tab_materiales, bg=t["bg_surface"], padx=15, pady=6)
    bar_mat_ctrl.pack(fill="x")

    tk.Label(bar_mat_ctrl, text="Trabajador:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_mat_filtro_user = tk.StringVar(value="Todos")
    cb_mat_filtro_user = ttk.Combobox(bar_mat_ctrl, textvariable=var_mat_filtro_user, state="readonly", width=16)
    cb_mat_filtro_user.pack(side="left", padx=(0, 10))

    tk.Label(bar_mat_ctrl, text="Buscar:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_mat_filtro_txt = tk.StringVar()
    e_mat_filtro_txt = tk.Entry(bar_mat_ctrl, textvariable=var_mat_filtro_txt, font=("Segoe UI", 9), width=16,
                                bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"], relief="solid", bd=1)
    e_mat_filtro_txt.pack(side="left", padx=(0, 10))

    tk.Label(bar_mat_ctrl, text="Disponibilidad:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_disp_saldos = tk.StringVar(value="Todos")
    cb_disp_saldos = ttk.Combobox(bar_mat_ctrl, textvariable=var_disp_saldos, values=["Todos", "Con Saldo (>0)", "Agotado (0)"], state="readonly", width=14)
    cb_disp_saldos.pack(side="left", padx=(0, 10))

    def limpiar_filtros_saldos():
        var_mat_filtro_user.set("Todos")
        var_mat_filtro_txt.set("")
        var_disp_saldos.set("Todos")
        cargar_tabla_materiales()

    crear_boton(bar_mat_ctrl, "Limpiar Filtros", limpiar_filtros_saldos, tipo="secondary", icono="🧹", tam_fuente=8, padx=6, pady=2).pack(side="left", padx=(0, 8))
    crear_boton(bar_mat_ctrl, "Actualizar", lambda: cargar_tabla_materiales(), tipo="secondary", icono="🔄", tam_fuente=8, padx=6, pady=2).pack(side="left", padx=(0, 8))

    lbl_mat_contador = tk.Label(bar_mat_ctrl, text="", font=("Segoe UI", 8, "italic"), bg=t["bg_surface"], fg=t["text_muted"])
    lbl_mat_contador.pack(side="right", padx=5)

    # 3. Notebook Secundario: Saldos vs Historial
    nb_mat = ttk.Notebook(tab_materiales)
    nb_mat.pack(fill="both", expand=True, padx=15, pady=(4, 10))

    subtab_saldos = tk.Frame(nb_mat, bg=t["bg_surface"])
    subtab_hist = tk.Frame(nb_mat, bg=t["bg_surface"])
    nb_mat.add(subtab_saldos, text="  👥 Saldos Actuales por Trabajador  ")
    nb_mat.add(subtab_hist, text="  📜 Historial y Trazabilidad de Materiales  ")

    # Treeview Saldos
    frame_tree_saldos = tk.Frame(subtab_saldos, bg=t["bg_surface"])
    frame_tree_saldos.pack(fill="both", expand=True, padx=8, pady=8)

    cols_sal = ("Trabajador", "Rol", "Código", "Material", "Unidad", "Disponible", "Recibido", "Consumido", "Desperdicio", "Devuelto", "Último Movimiento", "Fecha Act.")
    tree_saldos = ttk.Treeview(frame_tree_saldos, columns=cols_sal, show="headings", selectmode="browse")
    for c in cols_sal:
        tree_saldos.heading(c, text=c)
    tree_saldos.column("Trabajador", width=110, anchor="w")
    tree_saldos.column("Rol", width=85, anchor="center")
    tree_saldos.column("Código", width=75, anchor="center")
    tree_saldos.column("Material", width=180, anchor="w")
    tree_saldos.column("Unidad", width=70, anchor="center")
    tree_saldos.column("Disponible", width=95, anchor="e")
    tree_saldos.column("Recibido", width=85, anchor="e")
    tree_saldos.column("Consumido", width=85, anchor="e")
    tree_saldos.column("Desperdicio", width=85, anchor="e")
    tree_saldos.column("Devuelto", width=85, anchor="e")
    tree_saldos.column("Último Movimiento", width=130, anchor="center")
    tree_saldos.column("Fecha Act.", width=110, anchor="center")

    sort_mgr_saldos = TreeviewSortManager(tree_saldos)

    sc_sal_y = ttk.Scrollbar(frame_tree_saldos, orient="vertical", command=tree_saldos.yview)
    tree_saldos.configure(yscrollcommand=sc_sal_y.set)
    tree_saldos.pack(side="left", fill="both", expand=True)
    sc_sal_y.pack(side="right", fill="y")

    tree_saldos.tag_configure("disponible", foreground="#059669")
    tree_saldos.tag_configure("agotado", foreground="#dc2626")

    # Treeview Historial de Materiales
    frame_hist_ctrl = tk.Frame(subtab_hist, bg=t["bg_surface"], padx=10, pady=6)
    frame_hist_ctrl.pack(fill="x")

    tk.Label(frame_hist_ctrl, text="Tipo de Movimiento:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_hist_tipo = tk.StringVar(value="Todos")
    cb_hist_tipo = ttk.Combobox(frame_hist_ctrl, textvariable=var_hist_tipo,
                                values=["Todos", "TRASLADO_BODEGA_A_OPERARIO", "DEVOLUCION_OPERARIO_A_BODEGA", "CONSUMO_VENTA", "DESPERDICIO", "ENTRADA_COMPRA"],
                                state="readonly", width=25)
    cb_hist_tipo.pack(side="left", padx=(0, 10))

    tk.Label(frame_hist_ctrl, text="Buscar:", font=("Segoe UI", 9), bg=t["bg_surface"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    var_hist_busqueda = tk.StringVar()
    e_hist_busqueda = tk.Entry(frame_hist_ctrl, textvariable=var_hist_busqueda, font=("Segoe UI", 9), width=18,
                               bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"], relief="solid", bd=1)
    e_hist_busqueda.pack(side="left", padx=(0, 8))

    def limpiar_filtros_hist_mat():
        var_hist_tipo.set("Todos")
        var_hist_busqueda.set("")
        cargar_tabla_materiales()

    crear_boton(frame_hist_ctrl, "Limpiar", limpiar_filtros_hist_mat, tipo="secondary", icono="🧹", tam_fuente=8, padx=4, pady=1).pack(side="left", padx=(0, 8))

    lbl_hist_contador = tk.Label(frame_hist_ctrl, text="", font=("Segoe UI", 8, "italic"), bg=t["bg_surface"], fg=t["text_muted"])
    lbl_hist_contador.pack(side="right", padx=5)

    frame_tree_hist = tk.Frame(subtab_hist, bg=t["bg_surface"])
    frame_tree_hist.pack(fill="both", expand=True, padx=8, pady=(0, 8))

    cols_hmat = ("ID", "Fecha", "Hora", "Tipo Movimiento", "Código", "Material", "Cantidad", "Unidad", "Origen", "Destino", "Responsable", "Referencia", "Observaciones")
    tree_hist_mat = ttk.Treeview(frame_tree_hist, columns=cols_hmat, show="headings", selectmode="browse")
    for c in cols_hmat:
        tree_hist_mat.heading(c, text=c)
    tree_hist_mat.column("ID", width=45, anchor="center")
    tree_hist_mat.column("Fecha", width=80, anchor="center")
    tree_hist_mat.column("Hora", width=70, anchor="center")
    tree_hist_mat.column("Tipo Movimiento", width=180, anchor="center")
    tree_hist_mat.column("Código", width=70, anchor="center")
    tree_hist_mat.column("Material", width=170, anchor="w")
    tree_hist_mat.column("Cantidad", width=85, anchor="e")
    tree_hist_mat.column("Unidad", width=70, anchor="center")
    tree_hist_mat.column("Origen", width=130, anchor="center")
    tree_hist_mat.column("Destino", width=130, anchor="center")
    tree_hist_mat.column("Responsable", width=95, anchor="center")
    tree_hist_mat.column("Referencia", width=120, anchor="center")
    tree_hist_mat.column("Observaciones", width=200, anchor="w")

    sort_mgr_hmat = TreeviewSortManager(tree_hist_mat)

    sc_hmat_y = ttk.Scrollbar(frame_tree_hist, orient="vertical", command=tree_hist_mat.yview)
    tree_hist_mat.configure(yscrollcommand=sc_hmat_y.set)
    tree_hist_mat.pack(side="left", fill="both", expand=True)
    sc_hmat_y.pack(side="right", fill="y")

    # Función principal de carga de tablas de materiales
    def cargar_tabla_materiales():
        # 1. Actualizar lista de trabajadores en el combo
        trabajadores = obtener_trabajadores_para_materiales()
        valores_cb = ["Todos"] + [t_w["usuario"] for t_w in trabajadores]
        cb_mat_filtro_user["values"] = valores_cb
        if var_mat_filtro_user.get() not in valores_cb:
            var_mat_filtro_user.set("Todos")

        # 2. Actualizar KPIs
        kpis = obtener_kpis_materiales()
        badge_mat_bodega.config(text=f"{kpis.get('total_bodega', 0):,.0f}")
        badge_mat_operarios.config(text=f"{kpis.get('total_operarios_disponible', 0):,.0f}")
        badge_mat_consumido.config(text=f"{kpis.get('total_operarios_consumido', 0):,.0f}")
        badge_mat_desperdicio.config(text=f"{kpis.get('total_operarios_desperdiciado', 0):,.0f}")
        badge_mat_devuelto.config(text=f"{kpis.get('total_operarios_devuelto', 0):,.0f}")

        # 3. Cargar Saldos
        f_u = var_mat_filtro_user.get()
        f_t = var_mat_filtro_txt.get().strip()
        disp_filtro = var_disp_saldos.get()
        saldos = obtener_resumen_todos_operarios(filtro_usuario=f_u, filtro_texto=f_t)

        saldos_filtrados = []
        for s in saldos:
            disp = float(s.get("stock_disponible", 0.0))
            if disp_filtro == "Con Saldo (>0)" and disp <= 0:
                continue
            if disp_filtro == "Agotado (0)" and disp > 0:
                continue
            saldos_filtrados.append(s)

        tree_saldos.delete(*tree_saldos.get_children())
        if not saldos_filtrados:
            insertar_estado_vacio(tree_saldos, "🔍 No se encontraron saldos de materiales para este filtro.", col_mensaje_idx=3)
            lbl_mat_contador.config(text="0 saldos encontrados")
        else:
            for s in saldos_filtrados:
                disp = float(s.get("stock_disponible", 0.0))
                tag = "disponible" if disp > 0 else "agotado"
                f_act = s.get("fecha_actualizacion") or ""
                if " " in f_act:
                    f_act = f_act.split()[0]
                tree_saldos.insert("", "end", values=(
                    s.get("usuario_nombre"),
                    s.get("rol", "Operario"),
                    s.get("codigo_producto"),
                    s.get("nombre_producto"),
                    s.get("unidad_medida"),
                    f"{disp:,.0f}" if disp.is_integer() else f"{disp:,.2f}",
                    f"{float(s.get('total_recibido', 0)):,.0f}",
                    f"{float(s.get('total_consumido', 0)):,.0f}",
                    f"{float(s.get('total_desperdiciado', 0)):,.0f}",
                    f"{float(s.get('total_devuelto', 0)):,.0f}",
                    s.get("ultimo_movimiento", ""),
                    f_act
                ), tags=(tag,))
            lbl_mat_contador.config(text=f"{len(saldos_filtrados)} saldos registrados")
            sort_mgr_saldos.registrar_datos_cargados()

        # 4. Cargar Historial
        tipo_h = var_hist_tipo.get()
        f_h_busq = var_hist_busqueda.get().strip()
        historial = obtener_historial_materiales(
            filtro_usuario=f_u if f_u != "Todos" else None,
            filtro_material=f_t if f_t else None,
            limit=300
        )
        hist_filtrados = []
        for h in historial:
            t_mov = h.get("tipo_movimiento", "")
            if tipo_h != "Todos" and t_mov != tipo_h:
                continue
            if f_h_busq:
                campos_h = [
                    h.get("codigo_producto"),
                    h.get("nombre_producto"),
                    h.get("usuario"),
                    h.get("referencia"),
                    h.get("observaciones"),
                ]
                if not coincide_busqueda(campos_h, f_h_busq):
                    continue
            hist_filtrados.append(h)

        tree_hist_mat.delete(*tree_hist_mat.get_children())
        if not hist_filtrados:
            insertar_estado_vacio(tree_hist_mat, "🔍 No hay movimientos de material registrados con estos filtros.", col_mensaje_idx=5)
            lbl_hist_contador.config(text="0 movimientos encontrados")
        else:
            for h in hist_filtrados:
                t_mov = h.get("tipo_movimiento", "")
                cant_flt = float(h.get("cantidad", 0.0))
                cant_fmt = f"{cant_flt:,.0f}" if cant_flt.is_integer() else f"{cant_flt:,.2f}"
                tree_hist_mat.insert("", "end", values=(
                    h.get("id"),
                    h.get("fecha"),
                    h.get("hora"),
                    t_mov,
                    h.get("codigo_producto"),
                    h.get("nombre_producto"),
                    cant_fmt,
                    h.get("unidad_medida"),
                    h.get("ubicacion_origen"),
                    h.get("ubicacion_destino"),
                    h.get("usuario"),
                    h.get("referencia"),
                    h.get("observaciones", "")
                ))
            lbl_hist_contador.config(text=f"{len(hist_filtrados)} movimientos")
            sort_mgr_hmat.registrar_datos_cargados()

    cb_mat_filtro_user.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_materiales())
    cb_disp_saldos.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_materiales())
    cb_hist_tipo.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_materiales())

    _debounce_mat = [None]
    def _on_mat_txt_change(*a):
        if _debounce_mat[0]:
            try:
                ventana.after_cancel(_debounce_mat[0])
            except Exception:
                pass
        _debounce_mat[0] = ventana.after(200, cargar_tabla_materiales)

    var_mat_filtro_txt.trace_add("write", _on_mat_txt_change)
    var_hist_busqueda.trace_add("write", _on_mat_txt_change)
    cb_hist_tipo.bind("<<ComboboxSelected>>", lambda e: cargar_tabla_materiales())

    # ==========================================================================
    # MODALES DE GESTIÓN DE MATERIALES
    # ==========================================================================

    def abrir_modal_traslado_mat():
        """Modal para entregar materiales desde Bodega hacia un trabajador."""
        dlg = tk.Toplevel(ventana)
        dlg.title("➕ Trasladar Material de Bodega a Trabajador")
        t_d = aplicar_tema(dlg)
        calcular_geometria_segura(dlg, 540, 480, 460, 420)
        dlg.configure(bg=t_d["bg_surface"])
        dlg.transient(ventana)
        dlg.grab_set()

        head_f = tk.Frame(dlg, bg=t_d["primary"], height=42)
        head_f.pack(fill="x")
        head_f.pack_propagate(False)
        tk.Label(head_f, text="➕ TRASLADO DE BODEGA A OPERARIO / ADMINISTRADOR", font=("Segoe UI", 10, "bold"), bg=t_d["primary"], fg="white").pack(side="left", padx=12)

        body = tk.Frame(dlg, bg=t_d["bg_surface"], padx=20, pady=12)
        body.pack(fill="both", expand=True)

        materiales = obtener_materiales_catalogo()
        if not materiales:
            messagebox.showwarning("Sin Materiales", "No hay artículos físicos ni materiales en el catálogo.", parent=dlg)
            dlg.destroy()
            return

        trabajadores = obtener_trabajadores_para_materiales()
        if not trabajadores:
            messagebox.showwarning("Sin Trabajadores", "No hay trabajadores registrados para recibir materiales.", parent=dlg)
            dlg.destroy()
            return

        # 1. Seleccionar Material
        tk.Label(body, text="Material a entregar (desde Bodega):", font=("Segoe UI", 9, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(anchor="w", pady=(0, 2))
        var_mat_sel = tk.StringVar(value=f"{materiales[0]['codigo']} - {materiales[0]['nombre']}")
        cb_mat = ttk.Combobox(body, textvariable=var_mat_sel, values=[f"{m['codigo']} - {m['nombre']}" for m in materiales], state="readonly")
        cb_mat.pack(fill="x", pady=(0, 8))

        lbl_bod_stock = tk.Label(body, text="", font=("Segoe UI", 9, "bold"), bg=t_d["bg_surface"], fg="#2563eb")
        lbl_bod_stock.pack(anchor="w", pady=(0, 6))

        def _on_mat_change(*a):
            sel = var_mat_sel.get()
            for m in materiales:
                if f"{m['codigo']} - {m['nombre']}" == sel:
                    st_b = float(m.get("stock_bodega", 0.0))
                    lbl_bod_stock.config(text=f"📦 Existencias en Bodega: {st_b:g} {m.get('unidad_medida', 'Unidad')}")
                    lbl_unid_hint.config(text=f"Unidades ({m.get('unidad_medida', 'Unidad')}):")
                    break

        # 2. Seleccionar Trabajador Destino
        tk.Label(body, text="Trabajador receptor (Operario o Administrador):", font=("Segoe UI", 9, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(anchor="w", pady=(2, 2))
        var_dest_user = tk.StringVar(value=trabajadores[0]["usuario"])
        cb_dest_user = ttk.Combobox(body, textvariable=var_dest_user, values=[tw["usuario"] for tw in trabajadores], state="readonly")
        cb_dest_user.pack(fill="x", pady=(0, 8))

        # 3. Cantidad a Trasladar
        lbl_unid_hint = tk.Label(body, text="Cantidad a entregar:", font=("Segoe UI", 9, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"])
        lbl_unid_hint.pack(anchor="w", pady=(2, 2))
        var_cant_tras = tk.StringVar(value="50")
        e_cant_tras = tk.Entry(body, textvariable=var_cant_tras, font=("Segoe UI", 11, "bold"),
                               bg=t_d["input_bg"], fg=t_d["input_fg"], insertbackground=t_d["input_insert"], relief="solid", bd=1)
        e_cant_tras.pack(fill="x", pady=(0, 8))

        # 4. Observaciones
        tk.Label(body, text="Observaciones / Motivo de entrega (opcional):", font=("Segoe UI", 8), bg=t_d["bg_surface"], fg=t_d["text_muted"]).pack(anchor="w", pady=(2, 2))
        e_obs_tras = tk.Entry(body, font=("Segoe UI", 9), bg=t_d["input_bg"], fg=t_d["input_fg"], insertbackground=t_d["input_insert"], relief="solid", bd=1)
        e_obs_tras.pack(fill="x", pady=(0, 12))

        cb_mat.bind("<<ComboboxSelected>>", _on_mat_change)
        _on_mat_change()

        def _confirmar():
            sel_m = var_mat_sel.get()
            mat_obj = next((m for m in materiales if f"{m['codigo']} - {m['nombre']}" == sel_m), None)
            if not mat_obj:
                return

            try:
                cant = float(var_cant_tras.get().strip() or 0.0)
            except ValueError:
                messagebox.showwarning("Cantidad Inválida", "Ingrese un número válido.", parent=dlg)
                return

            if cant <= 0:
                messagebox.showwarning("Cantidad Inválida", "La cantidad debe ser mayor a cero.", parent=dlg)
                return

            dest_u = var_dest_user.get()
            obs = e_obs_tras.get().strip()

            try:
                res = trasladar_bodega_a_operario(
                    producto_id=mat_obj["id"],
                    usuario_destino=dest_u,
                    cantidad_unidades=cant,
                    usuario_responsable=usuario_actual,
                    observaciones=obs
                )
                dlg.destroy()
                cargar_tabla_materiales()
                refrescar_kpis()
                messagebox.showinfo(
                    "Traslado Exitoso",
                    f"✅ Entregadas {cant:g} {mat_obj['unidad_medida']} de '{mat_obj['nombre']}' al trabajador '{dest_u}'.\n\n"
                    f"• Saldo restante en Bodega: {res['saldo_bodega_restante']:g}\n"
                    f"• Saldo nuevo del trabajador: {res['saldo_operario_nuevo']:g}",
                    parent=ventana
                )
            except Exception as ex:
                messagebox.showerror("Error al Trasladar", str(ex), parent=dlg)

        bot_f = tk.Frame(dlg, bg=t_d["bg_surface"], padx=20, pady=10)
        bot_f.pack(side="bottom", fill="x")
        crear_boton(bot_f, "Cancelar", dlg.destroy, tipo="secondary", tam_fuente=9).pack(side="right", padx=4)
        crear_boton(bot_f, "Confirmar Entrega", _confirmar, tipo="success", tam_fuente=9, negrita=True).pack(side="right", padx=4)

    def abrir_modal_devolucion_mat():
        """Modal para devolver material sobrante de un trabajador a Bodega."""
        dlg = tk.Toplevel(ventana)
        dlg.title("↩️ Devolver Material a Bodega")
        t_d = aplicar_tema(dlg)
        calcular_geometria_segura(dlg, 540, 460, 460, 400)
        dlg.configure(bg=t_d["bg_surface"])
        dlg.transient(ventana)
        dlg.grab_set()

        head_f = tk.Frame(dlg, bg="#d97706", height=42)
        head_f.pack(fill="x")
        head_f.pack_propagate(False)
        tk.Label(head_f, text="↩️ DEVOLUCIÓN DE MATERIAL A BODEGA", font=("Segoe UI", 10, "bold"), bg="#d97706", fg="white").pack(side="left", padx=12)

        body = tk.Frame(dlg, bg=t_d["bg_surface"], padx=20, pady=12)
        body.pack(fill="both", expand=True)

        trabajadores = obtener_trabajadores_para_materiales()
        tk.Label(body, text="Trabajador que devuelve el material:", font=("Segoe UI", 9, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(anchor="w", pady=(0, 2))
        var_dev_user = tk.StringVar(value=trabajadores[0]["usuario"] if trabajadores else "Administrador")
        cb_dev_user = ttk.Combobox(body, textvariable=var_dev_user, values=[tw["usuario"] for tw in trabajadores], state="readonly")
        cb_dev_user.pack(fill="x", pady=(0, 8))

        tk.Label(body, text="Material a devolver:", font=("Segoe UI", 9, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(anchor="w", pady=(2, 2))
        var_mat_dev = tk.StringVar()
        cb_mat_dev = ttk.Combobox(body, textvariable=var_mat_dev, state="readonly")
        cb_mat_dev.pack(fill="x", pady=(0, 6))

        lbl_saldo_dev = tk.Label(body, text="", font=("Segoe UI", 9, "bold"), bg=t_d["bg_surface"], fg="#059669")
        lbl_saldo_dev.pack(anchor="w", pady=(0, 6))

        materiales_usuario_map = {}

        def _recargar_materiales_usuario(*a):
            u = var_dev_user.get()
            from interface.materiales_manager import obtener_inventario_operario
            items_u = obtener_inventario_operario(u)
            materiales_usuario_map.clear()
            opciones = []
            for it in items_u:
                if float(it.get("stock_disponible", 0.0)) > 0:
                    key = f"{it['codigo_producto']} - {it['nombre_producto']}"
                    materiales_usuario_map[key] = it
                    opciones.append(key)
            cb_mat_dev["values"] = opciones
            if opciones:
                var_mat_dev.set(opciones[0])
                _on_mat_dev_change()
            else:
                var_mat_dev.set("")
                lbl_saldo_dev.config(text="⚠️ Este trabajador no tiene materiales disponibles con saldo.", fg="#dc2626")

        def _on_mat_dev_change(*a):
            key = var_mat_dev.get()
            it = materiales_usuario_map.get(key)
            if it:
                disp = float(it.get("stock_disponible", 0.0))
                lbl_saldo_dev.config(text=f"Saldo disponible en manos de {it['usuario_nombre']}: {disp:g} {it['unidad_medida']}", fg="#059669")

        cb_dev_user.bind("<<ComboboxSelected>>", _recargar_materiales_usuario)
        cb_mat_dev.bind("<<ComboboxSelected>>", _on_mat_dev_change)
        _recargar_materiales_usuario()

        tk.Label(body, text="Cantidad a reintegrar a Bodega:", font=("Segoe UI", 9, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(anchor="w", pady=(2, 2))
        var_cant_dev = tk.StringVar(value="10")
        e_cant_dev = tk.Entry(body, textvariable=var_cant_dev, font=("Segoe UI", 11, "bold"),
                              bg=t_d["input_bg"], fg=t_d["input_fg"], insertbackground=t_d["input_insert"], relief="solid", bd=1)
        e_cant_dev.pack(fill="x", pady=(0, 8))

        tk.Label(body, text="Motivo / Observación:", font=("Segoe UI", 8), bg=t_d["bg_surface"], fg=t_d["text_muted"]).pack(anchor="w", pady=(2, 2))
        e_obs_dev = tk.Entry(body, font=("Segoe UI", 9), bg=t_d["input_bg"], fg=t_d["input_fg"], insertbackground=t_d["input_insert"], relief="solid", bd=1)
        e_obs_dev.pack(fill="x", pady=(0, 10))

        def _confirmar_dev():
            it = materiales_usuario_map.get(var_mat_dev.get())
            if not it:
                messagebox.showwarning("Seleccione Material", "Seleccione un material con saldo para devolver.", parent=dlg)
                return

            try:
                cant = float(var_cant_dev.get().strip() or 0.0)
            except ValueError:
                messagebox.showwarning("Cantidad Inválida", "Ingrese un valor numérico.", parent=dlg)
                return

            if cant <= 0:
                messagebox.showwarning("Cantidad Inválida", "La cantidad debe ser mayor a cero.", parent=dlg)
                return

            try:
                res = devolver_operario_a_bodega(
                    producto_id=it["producto_id"],
                    usuario_origen=it["usuario_nombre"],
                    cantidad_unidades=cant,
                    usuario_responsable=usuario_actual,
                    observaciones=e_obs_dev.get().strip()
                )
                dlg.destroy()
                cargar_tabla_materiales()
                refrescar_kpis()
                messagebox.showinfo(
                    "Devolución Exitosa",
                    f"✅ Devueltas {cant:g} {it['unidad_medida']} a Bodega.\n\n"
                    f"• Nuevo saldo de {it['usuario_nombre']}: {res['nuevo_saldo_operario']:g}\n"
                    f"• Nuevo saldo en Bodega: {res['nuevo_saldo_bodega']:g}",
                    parent=ventana
                )
            except Exception as ex:
                messagebox.showerror("Error al Devolver", str(ex), parent=dlg)

        bot_f = tk.Frame(dlg, bg=t_d["bg_surface"], padx=20, pady=10)
        bot_f.pack(side="bottom", fill="x")
        crear_boton(bot_f, "Cancelar", dlg.destroy, tipo="secondary", tam_fuente=9).pack(side="right", padx=4)
        crear_boton(bot_f, "Confirmar Devolución", _confirmar_dev, tipo="warning", tam_fuente=9, negrita=True).pack(side="right", padx=4)

    def abrir_modal_desperdicio_mat():
        """Modal para reportar material dañado / merma de un trabajador."""
        dlg = tk.Toplevel(ventana)
        dlg.title("⚠️ Registrar Desperdicio o Merma de Material")
        t_d = aplicar_tema(dlg)
        calcular_geometria_segura(dlg, 540, 460, 460, 400)
        dlg.configure(bg=t_d["bg_surface"])
        dlg.transient(ventana)
        dlg.grab_set()

        head_f = tk.Frame(dlg, bg="#dc2626", height=42)
        head_f.pack(fill="x")
        head_f.pack_propagate(False)
        tk.Label(head_f, text="⚠️ REGISTRAR DESPERDICIO O MERMA", font=("Segoe UI", 10, "bold"), bg="#dc2626", fg="white").pack(side="left", padx=12)

        body = tk.Frame(dlg, bg=t_d["bg_surface"], padx=20, pady=12)
        body.pack(fill="both", expand=True)

        trabajadores = obtener_trabajadores_para_materiales()
        tk.Label(body, text="Trabajador responsable del material:", font=("Segoe UI", 9, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(anchor="w", pady=(0, 2))
        var_dsp_user = tk.StringVar(value=trabajadores[0]["usuario"] if trabajadores else "Administrador")
        cb_dsp_user = ttk.Combobox(body, textvariable=var_dsp_user, values=[tw["usuario"] for tw in trabajadores], state="readonly")
        cb_dsp_user.pack(fill="x", pady=(0, 8))

        tk.Label(body, text="Material dañado / desperdiciado:", font=("Segoe UI", 9, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(anchor="w", pady=(2, 2))
        var_mat_dsp = tk.StringVar()
        cb_mat_dsp = ttk.Combobox(body, textvariable=var_mat_dsp, state="readonly")
        cb_mat_dsp.pack(fill="x", pady=(0, 6))

        lbl_saldo_dsp = tk.Label(body, text="", font=("Segoe UI", 9, "bold"), bg=t_d["bg_surface"], fg="#059669")
        lbl_saldo_dsp.pack(anchor="w", pady=(0, 6))

        mat_dsp_map = {}

        def _recargar_mat_dsp(*a):
            u = var_dsp_user.get()
            from interface.materiales_manager import obtener_inventario_operario
            items_u = obtener_inventario_operario(u)
            mat_dsp_map.clear()
            opciones = []
            for it in items_u:
                if float(it.get("stock_disponible", 0.0)) > 0:
                    key = f"{it['codigo_producto']} - {it['nombre_producto']}"
                    mat_dsp_map[key] = it
                    opciones.append(key)
            cb_mat_dsp["values"] = opciones
            if opciones:
                var_mat_dsp.set(opciones[0])
                _on_mat_dsp_change()
            else:
                var_mat_dsp.set("")
                lbl_saldo_dsp.config(text="⚠️ Este trabajador no tiene saldo disponible en ningún material.", fg="#dc2626")

        def _on_mat_dsp_change(*a):
            it = mat_dsp_map.get(var_mat_dsp.get())
            if it:
                lbl_saldo_dsp.config(text=f"Saldo disponible: {float(it.get('stock_disponible', 0)):g} {it['unidad_medida']}", fg="#059669")

        cb_dsp_user.bind("<<ComboboxSelected>>", _recargar_mat_dsp)
        cb_mat_dsp.bind("<<ComboboxSelected>>", _on_mat_dsp_change)
        _recargar_mat_dsp()

        tk.Label(body, text="Cantidad desperdiciada:", font=("Segoe UI", 9, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(anchor="w", pady=(2, 2))
        var_cant_dsp = tk.StringVar(value="5")
        e_cant_dsp = tk.Entry(body, textvariable=var_cant_dsp, font=("Segoe UI", 11, "bold"),
                              bg=t_d["input_bg"], fg=t_d["input_fg"], insertbackground=t_d["input_insert"], relief="solid", bd=1)
        e_cant_dsp.pack(fill="x", pady=(0, 8))

        tk.Label(body, text="Motivo del desperdicio (obligatorio):", font=("Segoe UI", 9, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(anchor="w", pady=(2, 2))
        e_motivo_dsp = tk.Entry(body, font=("Segoe UI", 9), bg=t_d["input_bg"], fg=t_d["input_fg"], insertbackground=t_d["input_insert"], relief="solid", bd=1)
        e_motivo_dsp.insert(0, "Hoja atascada / error de impresión")
        e_motivo_dsp.pack(fill="x", pady=(0, 10))

        def _confirmar_dsp():
            it = mat_dsp_map.get(var_mat_dsp.get())
            if not it:
                messagebox.showwarning("Seleccione Material", "Seleccione un material con saldo.", parent=dlg)
                return

            try:
                cant = float(var_cant_dsp.get().strip() or 0.0)
            except ValueError:
                messagebox.showwarning("Cantidad Inválida", "Ingrese un valor numérico.", parent=dlg)
                return

            if cant <= 0:
                messagebox.showwarning("Cantidad Inválida", "La cantidad debe ser mayor a cero.", parent=dlg)
                return

            mot = e_motivo_dsp.get().strip()
            if not mot or len(mot) < 3:
                messagebox.showwarning("Motivo Requerido", "Por favor ingrese el motivo del desperdicio (mínimo 3 caracteres).", parent=dlg)
                return

            try:
                res = registrar_desperdicio_material(
                    producto_id=it["producto_id"],
                    usuario_origen=it["usuario_nombre"],
                    cantidad_unidades=cant,
                    motivo=mot,
                    usuario_responsable=usuario_actual
                )
                dlg.destroy()
                cargar_tabla_materiales()
                refrescar_kpis()
                messagebox.showinfo(
                    "Desperdicio Registrado",
                    f"⚠️ Registradas {cant:g} {it['unidad_medida']} de desperdicio.\n\n"
                    f"• Saldo restante de {it['usuario_nombre']}: {res['saldo_restante']:g} {it['unidad_medida']}",
                    parent=ventana
                )
            except Exception as ex:
                messagebox.showerror("Error al Registrar", str(ex), parent=dlg)

        bot_f = tk.Frame(dlg, bg=t_d["bg_surface"], padx=20, pady=10)
        bot_f.pack(side="bottom", fill="x")
        crear_boton(bot_f, "Cancelar", dlg.destroy, tipo="secondary", tam_fuente=9).pack(side="right", padx=4)
        crear_boton(bot_f, "Registrar Desperdicio", _confirmar_dsp, tipo="danger", tam_fuente=9, negrita=True).pack(side="right", padx=4)

    def abrir_modal_presentaciones():
        """Modal para configurar paquetes, resmas y factores de conversión a unidades base."""
        dlg = tk.Toplevel(ventana)
        dlg.title("📦 Configuración de Presentaciones y Factores de Conversión")
        t_d = aplicar_tema(dlg)
        calcular_geometria_segura(dlg, 680, 520, 560, 420)
        dlg.configure(bg=t_d["bg_surface"])
        dlg.transient(ventana)
        dlg.grab_set()

        head_f = tk.Frame(dlg, bg=t_d["primary"], height=42)
        head_f.pack(fill="x")
        head_f.pack_propagate(False)
        tk.Label(head_f, text="📦 CONFIGURAR PRESENTACIONES Y CONVERSIÓN DE PAQUETES", font=("Segoe UI", 10, "bold"), bg=t_d["primary"], fg="white").pack(side="left", padx=12)

        body = tk.Frame(dlg, bg=t_d["bg_surface"], padx=15, pady=10)
        body.pack(fill="both", expand=True)

        materiales = obtener_materiales_catalogo()

        row_sel = tk.Frame(body, bg=t_d["bg_surface"])
        row_sel.pack(fill="x", pady=(0, 8))
        tk.Label(row_sel, text="Material / Producto:", font=("Segoe UI", 9, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(side="left", padx=(0, 6))
        var_pres_prod = tk.StringVar(value=f"{materiales[0]['codigo']} - {materiales[0]['nombre']}" if materiales else "")
        cb_pres_prod = ttk.Combobox(row_sel, textvariable=var_pres_prod, values=[f"{m['codigo']} - {m['nombre']}" for m in materiales], state="readonly", width=35)
        cb_pres_prod.pack(side="left")

        # Treeview de presentaciones existentes
        frame_t_pres = tk.Frame(body, bg=t_d["bg_card"], bd=1, relief="solid")
        frame_t_pres.pack(fill="both", expand=True, pady=6)

        cols_p = ("ID", "Presentación", "Unidad Compra", "Contenido (Factor)", "Unidad Consumo", "Costo Ref.")
        tree_pres = ttk.Treeview(frame_t_pres, columns=cols_p, show="headings", height=5)
        for c in cols_p:
            tree_pres.heading(c, text=c)
        tree_pres.column("ID", width=40, anchor="center")
        tree_pres.column("Presentación", width=160, anchor="w")
        tree_pres.column("Unidad Compra", width=100, anchor="center")
        tree_pres.column("Contenido (Factor)", width=120, anchor="center")
        tree_pres.column("Unidad Consumo", width=110, anchor="center")
        tree_pres.column("Costo Ref.", width=90, anchor="e")
        tree_pres.pack(fill="both", expand=True)

        def _recargar_tree_pres(*a):
            tree_pres.delete(*tree_pres.get_children())
            sel = var_pres_prod.get()
            m_obj = next((m for m in materiales if f"{m['codigo']} - {m['nombre']}" == sel), None)
            if m_obj:
                pres_list = obtener_presentaciones_material(m_obj["id"])
                for p in pres_list:
                    tree_pres.insert("", "end", values=(
                        p["id"], p["nombre_presentacion"], p["unidad_compra"],
                        f"{float(p['cantidad_unidades_base']):g}",
                        p["unidad_consumo"],
                        f"${float(p.get('costo_defecto') or 0):,.0f}"
                    ))

        cb_pres_prod.bind("<<ComboboxSelected>>", _recargar_tree_pres)
        _recargar_tree_pres()

        # Formulario para agregar nueva presentación
        f_add = tk.LabelFrame(body, text=" ➕ Agregar Nueva Presentación ", font=("Segoe UI", 9, "bold"),
                              bg=t_d["bg_surface"], fg=t_d["text_main"], padx=10, pady=6)
        f_add.pack(fill="x", pady=6)

        r1 = tk.Frame(f_add, bg=t_d["bg_surface"])
        r1.pack(fill="x", pady=2)
        tk.Label(r1, text="Nombre Presentación:", font=("Segoe UI", 8, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(side="left", padx=(0, 4))
        e_p_nom = tk.Entry(r1, font=("Segoe UI", 9), width=18, bg=t_d["input_bg"], fg=t_d["input_fg"], insertbackground=t_d["input_insert"], relief="solid", bd=1)
        e_p_nom.insert(0, "Paquete x500")
        e_p_nom.pack(side="left", padx=(0, 10))

        tk.Label(r1, text="Unidad Compra:", font=("Segoe UI", 8), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(side="left", padx=(0, 4))
        var_p_ucomp = tk.StringVar(value="Paquete")
        cb_p_ucomp = ttk.Combobox(r1, textvariable=var_p_ucomp, values=["Paquete", "Resma", "Caja", "Docena", "Cartón", "Rollo"], state="readonly", width=10)
        cb_p_ucomp.pack(side="left")

        r2 = tk.Frame(f_add, bg=t_d["bg_surface"])
        r2.pack(fill="x", pady=4)
        tk.Label(r2, text="Contenido (Unidades base por paquete):", font=("Segoe UI", 8, "bold"), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(side="left", padx=(0, 4))
        e_p_factor = tk.Entry(r2, font=("Segoe UI", 9, "bold"), width=8, bg=t_d["input_bg"], fg=t_d["input_fg"], insertbackground=t_d["input_insert"], relief="solid", bd=1)
        e_p_factor.insert(0, "500")
        e_p_factor.pack(side="left", padx=(0, 10))

        tk.Label(r2, text="Unidad de Consumo:", font=("Segoe UI", 8), bg=t_d["bg_surface"], fg=t_d["text_main"]).pack(side="left", padx=(0, 4))
        var_p_ucons = tk.StringVar(value="Hoja")
        cb_p_ucons = ttk.Combobox(r2, textvariable=var_p_ucons, values=["Hoja", "Unidad", "Metro", "Gramo"], state="readonly", width=8)
        cb_p_ucons.pack(side="left")

        def _guardar_pres():
            m_obj = next((m for m in materiales if f"{m['codigo']} - {m['nombre']}" == var_pres_prod.get()), None)
            if not m_obj:
                return
            nom_p = e_p_nom.get().strip()
            if not nom_p:
                messagebox.showwarning("Nombre Requerido", "Ingrese el nombre de la presentación.", parent=dlg)
                return
            try:
                fac = float(e_p_factor.get().strip() or 1.0)
            except ValueError:
                messagebox.showwarning("Factor Inválido", "Ingrese una cantidad numérica válida.", parent=dlg)
                return
            if fac <= 0:
                messagebox.showwarning("Factor Inválido", "El factor debe ser mayor a cero.", parent=dlg)
                return

            try:
                guardar_presentacion_material(
                    producto_id=m_obj["id"],
                    codigo_producto=m_obj["codigo"],
                    nombre_presentacion=nom_p,
                    unidad_compra=var_p_ucomp.get(),
                    cantidad_unidades_base=fac,
                    unidad_consumo=var_p_ucons.get()
                )
                _recargar_tree_pres()
                messagebox.showinfo("Éxito", f"✅ Presentación '{nom_p}' registrada (1 {var_p_ucomp.get()} = {fac:g} {var_p_ucons.get()}).", parent=dlg)
            except Exception as ex:
                messagebox.showerror("Error", str(ex), parent=dlg)

        crear_boton(f_add, "Guardar Presentación", _guardar_pres, tipo="success", tam_fuente=8, icono="💾").pack(side="right", pady=2)

        bot_p = tk.Frame(dlg, bg=t_d["bg_surface"], padx=15, pady=8)
        bot_p.pack(side="bottom", fill="x")
        crear_boton(bot_p, "Cerrar", dlg.destroy, tipo="secondary", tam_fuente=9).pack(side="right")

    # Botones en la barra de control
    crear_boton(bar_mat_ctrl, "Trasladar desde Bodega", abrir_modal_traslado_mat, tipo="success", icono="➕", tam_fuente=8).pack(side="right", padx=2)
    crear_boton(bar_mat_ctrl, "Devolución a Bodega", abrir_modal_devolucion_mat, tipo="warning", icono="↩️", tam_fuente=8).pack(side="right", padx=2)
    crear_boton(bar_mat_ctrl, "Registrar Desperdicio", abrir_modal_desperdicio_mat, tipo="danger", icono="⚠️", tam_fuente=8).pack(side="right", padx=2)
    crear_boton(bar_mat_ctrl, "Presentaciones", abrir_modal_presentaciones, tipo="info", icono="📦", tam_fuente=8).pack(side="right", padx=2)
    crear_boton(bar_mat_ctrl, "Refrescar", cargar_tabla_materiales, tipo="secondary", icono="🔄", tam_fuente=8).pack(side="right", padx=2)

    # Cargar datos iniciales en todas las vistas
    cargar_tabla_catalogo()
    cargar_tabla_bodega()
    cargar_tabla_vitrina()
    cargar_tabla_traslados()
    cargar_tabla_compras()
    cargar_tabla_materiales()
    cargar_tabla_kardex()

    import time as _time_sync
    _estado_sync = {"ultimo": _time_sync.monotonic()}

    def _refrescar_pestana_activa(forzar=False):
        ahora_m = _time_sync.monotonic()
        if not forzar and (ahora_m - _estado_sync["ultimo"]) < 3.0:
            return
        _estado_sync["ultimo"] = ahora_m
        try:
            idx = notebook.index(notebook.select())
            if idx == 0:
                cargar_tabla_catalogo()
            elif idx == 1:
                cargar_tabla_bodega()
            elif idx == 2:
                cargar_tabla_vitrina()
            elif idx == 3:
                cargar_tabla_traslados()
            elif idx == 4:
                cargar_tabla_compras()
            elif idx == 5:
                cargar_tabla_materiales()
            elif idx == 6:
                cargar_tabla_kardex()
        except Exception:
            pass

    notebook.bind("<<NotebookTabChanged>>", lambda e: _refrescar_pestana_activa(forzar=True))
    ventana.bind("<FocusIn>", lambda e: _refrescar_pestana_activa(forzar=False) if e.widget is ventana else None)

    # Footer
    footer = tk.Frame(ventana, bg=t["bg_footer"], padx=20, pady=8)
    footer.pack(fill="x", side="bottom")
    tk.Label(footer, text=business_mgr.obtener_texto_ubicacion_contacto(), font=("Segoe UI", 9), bg=t["bg_footer"], fg=t["text_header"]).pack(side="left")
    tk.Label(footer, text=f"✨ {business_mgr.nombre} • Inventario Centralizado Conectado a Caja y Ventas", font=("Segoe UI", 9), bg=t["bg_footer"], fg=t["text_header_sub"]).pack(side="right")

    if not parent:
        ventana.mainloop()
    return ventana

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Gestión de Inventario VmPOS")
    parser.add_argument("--usuario", default="")
    parser.add_argument("--parent_pid", default="")
    if "-h" in sys.argv or "--help" in sys.argv:
        parser.print_help()
        sys.exit(0)
    args, _ = parser.parse_known_args()

    usuario = args.usuario or os.environ.get("VMPOS_USUARIO", "Administrador")
    parent_pid = args.parent_pid or os.environ.get("VMPOS_PARENT_PID", "")
    iniciar_inventario(usuario_actual=usuario, parent_pid=parent_pid)
