import tkinter as tk
from tkinter import ttk
try:
    from interface.notificaciones import messagebox
except ImportError:
    from notificaciones import messagebox
from datetime import datetime, date, timedelta
import os
import queue
import sys
import uuid
import time
import threading

# Agregar ruta base para importar client
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from client.api_client import api
from interface.business_manager import business_mgr

try:
    from theme_manager import (
        theme_mgr, aplicar_tema, calcular_geometria_segura,
        calcular_color_texto_optimo, crear_boton, ScrollableContainer,
        iniciar_observador_tema
    )
except ImportError:
    from interface.theme_manager import (
        theme_mgr, aplicar_tema, calcular_geometria_segura,
        calcular_color_texto_optimo, crear_boton, ScrollableContainer,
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

def iniciar_clientes(parent_pid="", parent=None):
    if parent:
        ventana = tk.Toplevel(parent)
    else:
        ventana = tk.Tk()
    parent_pid = parent_pid or os.environ.get("VMPOS_PARENT_PID", "")
    session_mgr.iniciar_vigilante_padre(ventana, parent_pid=parent_pid)
    iniciar_observador_tema(ventana)

    ventana.title(f"💎 Clientes y Cuentas por Cobrar - {business_mgr.nombre}")
    
    t = aplicar_tema(ventana)
    calcular_geometria_segura(ventana, 1140, 720, 920, 560)
    ventana.resizable(True, True)
    ventana.configure(bg=t["bg_app"])

    # Variables de estado
    filtro_tipo_var = tk.StringVar(value="todos") # todos | compras | fiados
    filtro_fecha_var = tk.StringVar(value="Hoy")   # Hoy | Ayer | Esta semana | Este mes | Rango personalizado
    fecha_desde_custom = None
    fecha_hasta_custom = None
    search_var = tk.StringVar()
    ventana_cerrada = [False]
    estado_carga_principal = {"en_curso": False, "pendiente": False, "silencioso_pend": True}
    lbl_estado_carga = None
    cola_ui = queue.Queue()
    timers_locales = []

    # Cache de clientes cargados
    clientes_cache = []

    def _registrar_timer_local(after_id):
        if after_id:
            timers_locales.append(after_id)
            if len(timers_locales) > 12:
                del timers_locales[:-6]
            session_mgr.registrar_timer(ventana, after_id)

    def _cancelar_timers_locales():
        ventana_cerrada[0] = True
        for tid in list(timers_locales):
            try:
                if ventana.winfo_exists():
                    ventana.after_cancel(tid)
            except Exception:
                pass
        timers_locales.clear()

    def _ejecutar_en_ui(widget_objetivo, fn):
        if ventana_cerrada[0]:
            return
        cola_ui.put((widget_objetivo, fn))

    def _drenar_cola_ui():
        if ventana_cerrada[0]:
            return
        try:
            while not ventana_cerrada[0]:
                widget_objetivo, fn = cola_ui.get_nowait()
                try:
                    if widget_objetivo is not None and widget_objetivo.winfo_exists():
                        fn()
                except Exception:
                    pass
        except queue.Empty:
            pass
        try:
            if not ventana_cerrada[0] and ventana.winfo_exists():
                tid_q = ventana.after(40, _drenar_cola_ui)
                timers_locales.append(tid_q)
        except Exception:
            pass

    _drenar_cola_ui()

    def _set_estado_carga(texto=""):
        if lbl_estado_carga is None or ventana_cerrada[0]:
            return
        try:
            if lbl_estado_carga.winfo_exists():
                lbl_estado_carga.config(text=texto)
        except Exception:
            pass

    def _cerrar_modal_seguro(modal_win, prev_grab=None):
        try:
            if modal_win is not None and modal_win.winfo_exists():
                modal_win.grab_release()
                modal_win.destroy()
        except Exception:
            pass
        if prev_grab is not None:
            try:
                if prev_grab.winfo_exists() and str(prev_grab.state() or "").lower() not in ("withdrawn", "iconic"):
                    prev_grab.grab_set()
                    prev_grab.lift()
            except Exception:
                pass

    def _preparar_modal(modal_win, parent_win=None):
        prev_grab = None
        try:
            prev_grab = modal_win.grab_current()
        except Exception:
            prev_grab = None
        try:
            session_mgr.registrar_ventana(modal_win)
        except Exception:
            pass
        if parent_win is not None:
            try:
                if parent_win.winfo_exists() and str(parent_win.winfo_toplevel().state() or "").lower() not in ("withdrawn", "iconic"):
                    modal_win.transient(parent_win)
            except Exception:
                pass
        try:
            modal_win.lift()
            modal_win.focus_force()
            modal_win.grab_set()
        except Exception:
            pass
        modal_win.protocol("WM_DELETE_WINDOW", lambda mw=modal_win, pg=prev_grab: _cerrar_modal_seguro(mw, pg))
        modal_win.bind("<Escape>", lambda _e, mw=modal_win, pg=prev_grab: _cerrar_modal_seguro(mw, pg))
        return prev_grab

    def _cerrar_ventana_clientes():
        _cancelar_timers_locales()
        try:
            # Liberar grab únicamente en esta ventana y sus submodales (no tocar otras ventanas como Ventas)
            for sub_w in list(ventana.winfo_children()):
                if isinstance(sub_w, tk.Toplevel):
                    try:
                        if sub_w.winfo_exists():
                            sub_w.grab_release()
                    except Exception:
                        pass
            if ventana.winfo_exists():
                ventana.grab_release()
        except Exception:
            pass
        try:
            session_mgr.desregistrar_modulo("clientes")
        except Exception:
            pass
        try:
            if ventana.winfo_exists():
                ventana.destroy()
        except Exception:
            pass

    ventana.protocol("WM_DELETE_WINDOW", _cerrar_ventana_clientes)
    ventana.bind("<Destroy>", lambda e: _cancelar_timers_locales() if getattr(e, "widget", None) is ventana else None, add="+")

    # =========================================================================
    # 1. HEADER
    # =========================================================================
    header_frame = tk.Frame(ventana, bg=t["bg_header"])
    header_frame.pack(fill="x")

    fg_h = calcular_color_texto_optimo(t["bg_header"])

    header_left = tk.Frame(header_frame, bg=t["bg_header"])
    header_left.pack(side="left", padx=16, pady=8)
    tk.Label(header_left, text="💎", font=("Segoe UI Emoji", 20), bg=t["bg_header"], fg=fg_h).pack(side="left")
    tk.Label(header_left, text="GESTIÓN DE CLIENTES Y CARTERA", font=("Segoe UI", 15, "bold"), bg=t["bg_header"], fg=t["text_header"]).pack(side="left", padx=8)

    header_right = tk.Frame(header_frame, bg=t["bg_header"])
    header_right.pack(side="right", padx=16, pady=8)

    def alternar_tema_clientes():
        theme_mgr.alternar_tema()
        _cerrar_ventana_clientes()
        nueva = iniciar_clientes(parent_pid=parent_pid, parent=parent)
        if nueva:
            try:
                session_mgr.registrar_modulo("clientes", nueva)
            except Exception:
                pass

    btn_theme_txt = "☀️ Modo Claro" if theme_mgr.es_oscuro() else "🌙 Modo Oscuro"
    crear_boton(header_right, btn_theme_txt, alternar_tema_clientes, tipo="secondary", tam_fuente=8, padx=8, pady=2).pack(side="right", padx=(8, 0))

    lbl_tiempo = tk.Label(header_right, text="", font=("Segoe UI", 10, "bold"), bg=t["bg_header"], fg=t["text_header_sub"])
    lbl_tiempo.pack(side="right")

    def actualizar_reloj():
        if ventana_cerrada[0]:
            return
        try:
            if ventana.winfo_exists():
                ahora = datetime.now()
                lbl_tiempo.config(text=f"📅 {ahora.strftime('%d-%m-%Y')}  ⏰ {ahora.strftime('%H:%M:%S')}")
                tid = ventana.after(1000, actualizar_reloj)
                _registrar_timer_local(tid)
        except Exception:
            pass

    actualizar_reloj()

    # =========================================================================
    # 2. FILTROS SUPERIORES: BUSCADOR, SEGMENTO (TODOS/COMPRAS/FIADOS) Y FECHAS
    # =========================================================================
    filter_bar = tk.Frame(ventana, bg=t["bg_surface_alt"], relief="groove", bd=1)
    filter_bar.pack(fill="x", pady=6, padx=14)

    # Buscador incremental
    search_box = tk.Frame(filter_bar, bg=t["bg_surface_alt"])
    search_box.pack(side="left", padx=8, pady=6)

    tk.Label(search_box, text="🔍 Buscar:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface_alt"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    entry_busqueda = tk.Entry(search_box, textvariable=search_var, font=("Segoe UI", 9), width=24, bg=t["input_bg"], fg=t["input_fg"], insertbackground=t["input_insert"], bd=1, relief="solid")
    entry_busqueda.pack(side="left", padx=2)

    def on_search_change(*args):
        # Búsqueda local reactiva sobre la caché para máxima fluidez
        filtrar_tabla_local()

    search_var.trace_add("write", on_search_change)

    # Segmented buttons: [ TODOS ] [ COMPRAS ] [ FIADOS ]
    seg_box = tk.Frame(filter_bar, bg=t["bg_surface_alt"])
    seg_box.pack(side="left", padx=12, pady=6)

    tk.Label(seg_box, text="Mostrar:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface_alt"], fg=t["text_main"]).pack(side="left", padx=(0, 6))

    btn_seg_todos = tk.Button(seg_box, text="TODOS", font=("Segoe UI", 9, "bold"), bd=0, padx=10, pady=3, cursor="hand2")
    btn_seg_compras = tk.Button(seg_box, text="COMPRAS", font=("Segoe UI", 9, "bold"), bd=0, padx=10, pady=3, cursor="hand2")
    btn_seg_fiados = tk.Button(seg_box, text="FIADOS", font=("Segoe UI", 9, "bold"), bd=0, padx=10, pady=3, cursor="hand2")

    btn_seg_todos.pack(side="left", padx=1)
    btn_seg_compras.pack(side="left", padx=1)
    btn_seg_fiados.pack(side="left", padx=1)

    def actualizar_botones_segmento():
        curr = filtro_tipo_var.get()
        btn_seg_todos.config(bg=t["btn_primary_bg"] if curr == "todos" else t["bg_surface"], fg=t["btn_primary_fg"] if curr == "todos" else t["text_main"])
        btn_seg_compras.config(bg=t["btn_primary_bg"] if curr == "compras" else t["bg_surface"], fg=t["btn_primary_fg"] if curr == "compras" else t["text_main"])
        btn_seg_fiados.config(bg=t["btn_primary_bg"] if curr == "fiados" else t["bg_surface"], fg=t["btn_primary_fg"] if curr == "fiados" else t["text_main"])

    def set_filtro_tipo(val):
        filtro_tipo_var.set(val)
        actualizar_botones_segmento()
        cargar_datos_servidor()

    btn_seg_todos.config(command=lambda: set_filtro_tipo("todos"))
    btn_seg_compras.config(command=lambda: set_filtro_tipo("compras"))
    btn_seg_fiados.config(command=lambda: set_filtro_tipo("fiados"))
    actualizar_botones_segmento()

    # Selector de fecha (Default HOY en cada sesión)
    date_box = tk.Frame(filter_bar, bg=t["bg_surface_alt"])
    date_box.pack(side="left", padx=12, pady=6)

    tk.Label(date_box, text="📅 Fecha:", font=("Segoe UI", 9, "bold"), bg=t["bg_surface_alt"], fg=t["text_main"]).pack(side="left", padx=(0, 4))
    cb_fecha = ttk.Combobox(date_box, textvariable=filtro_fecha_var, values=["Hoy", "Ayer", "Esta semana", "Este mes", "Rango personalizado", "Todo el Historial"], state="readonly", width=17, font=("Segoe UI", 9))
    cb_fecha.pack(side="left", padx=2)

    def on_date_change(event=None):
        val = filtro_fecha_var.get()
        if val == "Rango personalizado":
            abrir_modal_rango_personalizado()
        else:
            cargar_datos_servidor()

    cb_fecha.bind("<<ComboboxSelected>>", on_date_change)

    # Botón Destacado: [ 💰 FIADOS ]
    btn_fiados_destacado = crear_boton(
        filter_bar, 
        "GESTIÓN FIADOS", 
        lambda: abrir_modal_fiados(),
        tipo="success",
        icono="💰",
        tam_fuente=9
    )
    btn_fiados_destacado.pack(side="right", padx=10, pady=5)

    # =========================================================================
    # 3. TARJETAS DE RESUMEN
    # =========================================================================
    stats_frame = tk.Frame(ventana, bg=t["bg_app"])
    stats_frame.pack(fill="x", pady=3, padx=14)

    def crear_stat_card(parent, icono, titulo, var_val, color):
        card = tk.Frame(parent, bg=t["bg_card"], relief="solid", bd=1, padx=12, pady=5)
        card.pack(side="left", padx=5, fill="y")
        tk.Label(card, text=icono, font=("Segoe UI Emoji", 15), bg=t["bg_card"], fg=t["text_main"]).pack(side="left", padx=(0, 6))
        txt_f = tk.Frame(card, bg=t["bg_card"])
        txt_f.pack(side="left")
        tk.Label(txt_f, text=titulo, font=("Segoe UI", 8, "bold"), bg=t["bg_card"], fg=t["text_muted"]).pack(anchor="w")
        tk.Label(txt_f, textvariable=var_val, font=("Segoe UI", 11, "bold"), bg=t["bg_card"], fg=color).pack(anchor="w")
        return card

    total_clientes_var = tk.StringVar(value="0")
    compras_periodo_var = tk.StringVar(value="$0")
    clientes_fiado_var = tk.StringVar(value="0")
    deuda_total_var = tk.StringVar(value="$0")

    crear_stat_card(stats_frame, "👥", "Clientes", total_clientes_var, t["btn_primary_bg"])
    crear_stat_card(stats_frame, "🛍️", "Compras del Periodo", compras_periodo_var, t["btn_success_bg"])
    crear_stat_card(stats_frame, "💳", "Con Fiado", clientes_fiado_var, t["btn_purple_bg"])
    crear_stat_card(stats_frame, "⚠️", "Deuda Total Pendiente", deuda_total_var, t["btn_danger_bg"])

    # =========================================================================
    # 4. TABLA PRINCIPAL
    # =========================================================================
    table_frame = tk.Frame(ventana, bg=t["bg_app"])
    table_frame.pack(fill="both", expand=True, padx=14, pady=5)

    table_container = tk.Frame(table_frame, bg=t["bg_surface"], relief="solid", bd=1)
    table_container.pack(fill="both", expand=True)
    table_container.rowconfigure(0, weight=1)
    table_container.columnconfigure(0, weight=1)

    # Columnas principales con documento y operario/vendedor
    columnas = ("DOCUMENTO", "NOMBRE", "TELEFONO", "OPERARIO", "FIADO", "DEUDA_TOTAL")
    tabla = ttk.Treeview(table_container, columns=columnas, show="headings")

    tabla.heading("DOCUMENTO", text="DOCUMENTO")
    tabla.heading("NOMBRE", text="NOMBRE DEL CLIENTE")
    tabla.heading("TELEFONO", text="TELÉFONO")
    tabla.heading("OPERARIO", text="OPERARIO / VENDEDOR")
    tabla.heading("FIADO", text="FIADO")
    tabla.heading("DEUDA_TOTAL", text="DEUDA TOTAL")

    tabla.column("DOCUMENTO", width=115, minwidth=90, anchor="center")
    tabla.column("NOMBRE", width=250, minwidth=150, anchor="w")
    tabla.column("TELEFONO", width=120, minwidth=95, anchor="center")
    tabla.column("OPERARIO", width=170, minwidth=120, anchor="center")
    tabla.column("FIADO", width=85, minwidth=65, anchor="center")
    tabla.column("DEUDA_TOTAL", width=145, minwidth=100, anchor="e")

    v_scroll = ttk.Scrollbar(table_container, orient="vertical", command=tabla.yview)
    h_scroll = ttk.Scrollbar(table_container, orient="horizontal", command=tabla.xview)
    tabla.configure(yscrollcommand=v_scroll.set, xscrollcommand=h_scroll.set)

    tabla.grid(row=0, column=0, sticky="nsew")
    v_scroll.grid(row=0, column=1, sticky="ns")
    h_scroll.grid(row=1, column=0, sticky="ew")

    tabla.tag_configure("even", background=t["table_bg"])
    tabla.tag_configure("odd", background=t["table_row_alt"])
    tabla.tag_configure("deudor", foreground=t["btn_danger_bg"], font=("Segoe UI", 9, "bold"))

    # Map item id de la tabla a dict cliente
    item_to_cliente_map = {}

    def get_cliente_seleccionado():
        sel = tabla.selection()
        if not sel:
            return None
        return item_to_cliente_map.get(sel[0])

    # =========================================================================
    # CARGA DE DATOS DEL SERVIDOR Y FILTRADO LOCAL
    # =========================================================================
    ultimo_refresh_ts = [0.0]

    def cargar_datos_servidor(silencioso=False):
        if ventana_cerrada[0]:
            return
        ultimo_refresh_ts[0] = time.time()
        if estado_carga_principal["en_curso"]:
            estado_carga_principal["pendiente"] = True
            estado_carga_principal["silencioso_pend"] = estado_carga_principal["silencioso_pend"] and silencioso
            return

        estado_carga_principal["en_curso"] = True
        estado_carga_principal["pendiente"] = False
        estado_carga_principal["silencioso_pend"] = True
        _set_estado_carga("⏳ Cargando clientes...")

        params = {}
        tipo = filtro_tipo_var.get()
        if tipo in ("compras", "fiados"):
            params["filtro_tipo"] = tipo

        f_val = filtro_fecha_var.get()
        if f_val == "Hoy":
            params["fecha_filtro"] = "hoy"
        elif f_val == "Ayer":
            params["fecha_filtro"] = "ayer"
        elif f_val == "Esta semana":
            params["fecha_filtro"] = "esta_semana"
        elif f_val == "Este mes":
            params["fecha_filtro"] = "este_mes"
        elif f_val == "Rango personalizado" and fecha_desde_custom and fecha_hasta_custom:
            params["fecha_filtro"] = "personalizado"
            params["fecha_desde"] = str(fecha_desde_custom)
            params["fecha_hasta"] = str(fecha_hasta_custom)

        def _worker():
            datos = None
            err_msg = None
            try:
                resp = api.get("/clientes", params=params, timeout=6.0)
                if resp.status_code == 200:
                    datos = resp.json()
                else:
                    try:
                        err_msg = resp.json().get("detail", resp.text)
                    except Exception:
                        err_msg = resp.text
            except Exception as e:
                err_msg = str(e)

            def _done():
                nonlocal clientes_cache
                estado_carga_principal["en_curso"] = False
                _set_estado_carga("")
                if datos is not None:
                    clientes_cache = datos if isinstance(datos, list) else []
                    filtrar_tabla_local()
                elif not silencioso and not ventana_cerrada[0]:
                    messagebox.showerror(
                        "Error de Conexión con Servidor Central",
                        f"No se pudo consultar la lista de clientes:\n\n{err_msg}",
                        parent=ventana,
                    )
                if estado_carga_principal["pendiente"] and not ventana_cerrada[0]:
                    sil_next = estado_carga_principal["silencioso_pend"]
                    estado_carga_principal["pendiente"] = False
                    estado_carga_principal["silencioso_pend"] = True
                    cargar_datos_servidor(silencioso=sil_next)

            _ejecutar_en_ui(ventana, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def filtrar_tabla_local():
        item_to_cliente_map.clear()
        tabla.delete(*tabla.get_children())

        busq = search_var.get().strip().lower()

        tot_clientes = 0
        tot_compras = 0.0
        tot_con_fiado = 0
        tot_deuda = 0.0

        for c in clientes_cache:
            nombre = str(c.get("nombre", "") or "")
            doc = str(c.get("documento") or c.get("cedula") or "")
            tel = str(c.get("telefono", "") or "")
            operario = str(c.get("operario_venta") or c.get("vendedor") or "—")

            if busq:
                if busq not in nombre.lower() and busq not in doc.lower() and busq not in tel.lower() and busq not in operario.lower():
                    continue

            tot_clientes += 1
            tot_compras += float(c.get("total_compras", 0) or 0)
            deuda = float(c.get("deuda_total") if c.get("deuda_total") is not None else (c.get("saldo_pendiente", 0) or 0))
            tot_deuda += deuda

            permite_fiado = bool(c.get("permite_fiado", False))
            if permite_fiado or deuda > 0:
                tot_con_fiado += 1
                fiado_str = "✅ Sí"
            else:
                fiado_str = "No"

            deuda_str = f"${deuda:,.0f} COP" if deuda > 0 else "$0 COP"

            tag = "even" if len(tabla.get_children()) % 2 == 0 else "odd"
            tags = [tag]
            if deuda > 0:
                tags.append("deudor")

            item_id = tabla.insert("", "end", values=(
                doc if doc else "—",
                nombre,
                tel if tel else "—",
                operario,
                fiado_str,
                deuda_str
            ), tags=tuple(tags))
            item_to_cliente_map[item_id] = c

        total_clientes_var.set(str(tot_clientes))
        compras_periodo_var.set(f"${tot_compras:,.0f}")
        clientes_fiado_var.set(str(tot_con_fiado))
        deuda_total_var.set(f"${tot_deuda:,.0f}")

    # =========================================================================
    # 5. MODALES Y DIÁLOGOS ESPECÍFICOS
    # =========================================================================

    # Modal Rango Personalizado
    def abrir_modal_rango_personalizado():
        nonlocal fecha_desde_custom, fecha_hasta_custom
        dlg = tk.Toplevel(ventana)
        dlg.title("📅 Seleccionar Rango de Fechas")
        t_dlg = aplicar_tema(dlg)
        dlg.configure(bg=t_dlg["bg_surface"])
        prev_grab_rango = _preparar_modal(dlg, ventana)

        calcular_geometria_segura(dlg, 400, 240, 340, 200, modal_padre=ventana)

        tk.Label(dlg, text="📅 Rango Personalizado", font=("Segoe UI", 12, "bold"), bg=t_dlg["bg_surface"], fg=t_dlg["text_main"]).pack(pady=10)

        f_frame = tk.Frame(dlg, bg=t_dlg["bg_surface"])
        f_frame.pack(pady=5)

        tk.Label(f_frame, text="Desde (AAAA-MM-DD):", font=("Segoe UI", 9, "bold"), bg=t_dlg["bg_surface"], fg=t_dlg["text_main"]).grid(row=0, column=0, pady=5, sticky="w")
        e_desde = tk.Entry(f_frame, font=("Segoe UI", 10), width=15, bg=t_dlg["input_bg"], fg=t_dlg["input_fg"], insertbackground=t_dlg["input_insert"])
        e_desde.grid(row=0, column=1, padx=5, pady=5)
        e_desde.insert(0, str(fecha_desde_custom or date.today() - timedelta(days=7)))

        tk.Label(f_frame, text="Hasta (AAAA-MM-DD):", font=("Segoe UI", 9, "bold"), bg=t_dlg["bg_surface"], fg=t_dlg["text_main"]).grid(row=1, column=0, pady=5, sticky="w")
        e_hasta = tk.Entry(f_frame, font=("Segoe UI", 10), width=15, bg=t_dlg["input_bg"], fg=t_dlg["input_fg"], insertbackground=t_dlg["input_insert"])
        e_hasta.grid(row=1, column=1, padx=5, pady=5)
        e_hasta.insert(0, str(fecha_hasta_custom or date.today()))

        def aplicar():
            nonlocal fecha_desde_custom, fecha_hasta_custom
            try:
                d1 = datetime.strptime(e_desde.get().strip(), "%Y-%m-%d").date()
                d2 = datetime.strptime(e_hasta.get().strip(), "%Y-%m-%d").date()
                if d1 > d2:
                    messagebox.showerror("Error", "La fecha 'Desde' no puede ser posterior a 'Hasta'", parent=dlg)
                    return
                fecha_desde_custom = d1
                fecha_hasta_custom = d2
                _cerrar_modal_seguro(dlg, prev_grab_rango)
                cargar_datos_servidor()
            except ValueError:
                messagebox.showerror("Error", "Formato de fecha inválido. Utilice AAAA-MM-DD", parent=dlg)

        btn_f = tk.Frame(dlg, bg=t_dlg["bg_surface"])
        btn_f.pack(pady=15)
        crear_boton(btn_f, "Cancelar", lambda: _cerrar_modal_seguro(dlg, prev_grab_rango), tipo="secondary", tam_fuente=9).pack(side="left", padx=5)
        crear_boton(btn_f, "Aplicar Rango", aplicar, tipo="primary", tam_fuente=9).pack(side="left", padx=5)

    # Modal GESTIÓN DE FIADOS
    def abrir_modal_fiados():
        dlg_f = tk.Toplevel(ventana)
        dlg_f.title("💰 Gestión Especializada de Fiados y Cuentas por Cobrar")
        t_f = aplicar_tema(dlg_f)
        dlg_f.configure(bg=t_f["bg_app"])
        prev_grab_fiados = _preparar_modal(dlg_f, ventana)

        calcular_geometria_segura(dlg_f, 1080, 680, 860, 500, modal_padre=ventana)

        # Header
        h_f = tk.Frame(dlg_f, bg=t_f["bg_header"])
        h_f.pack(fill="x")
        tk.Label(h_f, text="💰 CARTERA DE CUENTAS POR COBRAR (FIADOS)", font=("Segoe UI", 13, "bold"), bg=t_f["bg_header"], fg="white").pack(side="left", padx=16, pady=10)
        lbl_estado_fiados = tk.Label(h_f, text="", font=("Segoe UI", 9, "bold"), bg=t_f["bg_header"], fg="#FDE68A")
        lbl_estado_fiados.pack(side="right", padx=16)

        # Barra superior de acciones
        bar_f = tk.Frame(dlg_f, bg=t_f["bg_surface_alt"], bd=1, relief="groove")
        bar_f.pack(fill="x", padx=12, pady=6)

        search_fiado_var = tk.StringVar()
        tk.Label(bar_f, text="🔍 Buscar:", font=("Segoe UI", 9, "bold"), bg=t_f["bg_surface_alt"], fg=t_f["text_main"]).pack(side="left", padx=8, pady=6)
        e_sf = tk.Entry(bar_f, textvariable=search_fiado_var, font=("Segoe UI", 9), width=24, bg=t_f["input_bg"], fg=t_f["input_fg"], insertbackground=t_f["input_insert"], bd=1, relief="solid")
        e_sf.pack(side="left", padx=4, pady=6)

        btn_ref_f = crear_boton(bar_f, "Actualizar", lambda: cargar_fiados(), tipo="secondary", icono="🔄", tam_fuente=9)
        btn_ref_f.pack(side="right", padx=6, pady=6)

        btn_eliminar_f = crear_boton(bar_f, "ELIMINAR CLIENTE", lambda: eliminar_desde_fiados(), tipo="danger", icono="🗑️", tam_fuente=9)
        btn_eliminar_f.pack(side="right", padx=6, pady=6)

        btn_abonar_f = crear_boton(bar_f, "VER / ABONAR", lambda: abonar_desde_fiados(), tipo="info", icono="💵", tam_fuente=9)
        btn_abonar_f.pack(side="right", padx=6, pady=6)

        btn_nuevo_f = crear_boton(bar_f, "NUEVO FIADO", lambda: abrir_modal_nuevo_fiado(parent_win=dlg_f, on_success=lambda: cargar_fiados()), tipo="success", icono="➕", tam_fuente=9)
        btn_nuevo_f.pack(side="right", padx=6, pady=6)

        # Tabla de Fiados
        table_f_box = tk.Frame(dlg_f, bg=t_f["bg_surface"], bd=1, relief="solid")
        table_f_box.pack(fill="both", expand=True, padx=12, pady=6)
        table_f_box.rowconfigure(0, weight=1)
        table_f_box.columnconfigure(0, weight=1)

        cols_f = ("DOC", "NOMBRE", "TEL", "OPERARIO", "TOTAL_FIADO", "TOTAL_ABONADO", "DEUDA_ACTUAL", "ULTIMO_ABONO", "ESTADO")
        t_fiados = ttk.Treeview(table_f_box, columns=cols_f, show="headings")

        t_fiados.heading("DOC", text="DOCUMENTO")
        t_fiados.heading("NOMBRE", text="NOMBRE")
        t_fiados.heading("TEL", text="TELÉFONO")
        t_fiados.heading("OPERARIO", text="OPERARIO / VENDEDOR")
        t_fiados.heading("TOTAL_FIADO", text="TOTAL FIADO")
        t_fiados.heading("TOTAL_ABONADO", text="TOTAL ABONADO")
        t_fiados.heading("DEUDA_ACTUAL", text="DEUDA ACTUAL")
        t_fiados.heading("ULTIMO_ABONO", text="ÚLTIMO ABONO")
        t_fiados.heading("ESTADO", text="ESTADO")

        t_fiados.column("DOC", width=100, anchor="center")
        t_fiados.column("NOMBRE", width=190, anchor="w")
        t_fiados.column("TEL", width=110, anchor="center")
        t_fiados.column("OPERARIO", width=160, anchor="center")
        t_fiados.column("TOTAL_FIADO", width=110, anchor="e")
        t_fiados.column("TOTAL_ABONADO", width=110, anchor="e")
        t_fiados.column("DEUDA_ACTUAL", width=120, anchor="e")
        t_fiados.column("ULTIMO_ABONO", width=120, anchor="center")
        t_fiados.column("ESTADO", width=100, anchor="center")

        vs_f = ttk.Scrollbar(table_f_box, orient="vertical", command=t_fiados.yview)
        hs_f = ttk.Scrollbar(table_f_box, orient="horizontal", command=t_fiados.xview)
        t_fiados.configure(yscrollcommand=vs_f.set, xscrollcommand=hs_f.set)

        t_fiados.grid(row=0, column=0, sticky="nsew")
        vs_f.grid(row=0, column=1, sticky="ns")
        hs_f.grid(row=1, column=0, sticky="ew")

        t_fiados.tag_configure("even", background=t_f["table_bg"])
        t_fiados.tag_configure("odd", background=t_f["table_row_alt"])
        t_fiados.tag_configure("pendiente", foreground=t_f["btn_danger_bg"], font=("Segoe UI", 9, "bold"))
        t_fiados.tag_configure("pagado", foreground=t_f["btn_info_bg"])
        t_fiados.tag_configure("aldia", foreground=t_f["btn_success_bg"])

        fiados_raw_cache = []
        item_to_fiado_map = {}
        fiados_op_lock = {"cargando": False, "eliminando": False}

        def cargar_fiados(silencioso=False):
            if fiados_op_lock["cargando"]:
                return
            fiados_op_lock["cargando"] = True
            try:
                if dlg_f.winfo_exists():
                    lbl_estado_fiados.config(text="⏳ Cargando cartera...")
                    btn_ref_f.config(state="disabled")
            except Exception:
                pass

            def _worker_fiados():
                datos_f = None
                err_f = None
                try:
                    r = api.get("/clientes/fiados/resumen", timeout=6.0)
                    if r.status_code == 200:
                        datos_f = r.json()
                    else:
                        try:
                            err_f = r.json().get("detail", r.text)
                        except Exception:
                            err_f = r.text
                except Exception as e:
                    err_f = str(e)

                def _done_fiados():
                    nonlocal fiados_raw_cache
                    fiados_op_lock["cargando"] = False
                    try:
                        if dlg_f.winfo_exists():
                            lbl_estado_fiados.config(text="")
                            btn_ref_f.config(state="normal")
                    except Exception:
                        pass
                    if datos_f is not None:
                        fiados_raw_cache = datos_f if isinstance(datos_f, list) else []
                        filtrar_fiados_local()
                    elif not silencioso:
                        try:
                            if dlg_f.winfo_exists():
                                messagebox.showerror("Error", f"No se pudo consultar la cartera de fiados en el servidor central:\n{err_f}", parent=dlg_f)
                        except Exception:
                            pass

                _ejecutar_en_ui(dlg_f, _done_fiados)

            threading.Thread(target=_worker_fiados, daemon=True).start()

        def filtrar_fiados_local(*args):
            item_to_fiado_map.clear()
            t_fiados.delete(*t_fiados.get_children())
            b = search_fiado_var.get().strip().lower()

            for item in fiados_raw_cache:
                doc = str(item.get("documento", "") or "")
                nom = str(item.get("nombre", "") or "")
                tel = str(item.get("telefono", "") or "")
                op_f = str(item.get("operario_venta") or item.get("vendedor") or "—")
                if b and (b not in doc.lower() and b not in nom.lower() and b not in tel.lower() and b not in op_f.lower()):
                    continue

                tf = float(item.get("total_fiado", 0) or 0)
                ta = float(item.get("total_abonado", 0) or 0)
                da = float(item.get("deuda_actual", 0) or 0)
                ult = item.get("ultimo_abono")
                ult_str = str(ult)[:10] if ult else "—"
                est = str(item.get("estado", "AL DÍA"))

                tag_row = "even" if len(t_fiados.get_children()) % 2 == 0 else "odd"
                tags = [tag_row]
                if est == "PENDIENTE":
                    tags.append("pendiente")
                elif est == "PAGADO":
                    tags.append("pagado")
                else:
                    tags.append("aldia")

                iid = t_fiados.insert("", "end", values=(
                    doc,
                    nom,
                    tel if tel else "—",
                    op_f,
                    f"${tf:,.0f}",
                    f"${ta:,.0f}",
                    f"${da:,.0f}",
                    ult_str,
                    est
                ), tags=tuple(tags))
                item_to_fiado_map[iid] = item


        search_fiado_var.trace_add("write", filtrar_fiados_local)

        def abonar_desde_fiados():
            sel = t_fiados.selection()
            if not sel:
                messagebox.showwarning("Selección requerida", "Por favor selecciona un cliente de la lista.", parent=dlg_f)
                return
            cli_info = item_to_fiado_map.get(sel[0])
            if cli_info:
                abrir_modal_abonar(cli_info["cliente_id"], parent_win=dlg_f, on_abono_hecho=lambda: (cargar_fiados(), cargar_datos_servidor()))

        def eliminar_desde_fiados():
            if fiados_op_lock["eliminando"]:
                return
            sel = t_fiados.selection()
            if not sel:
                messagebox.showwarning("Selección requerida", "Por favor selecciona un cliente de la lista para eliminar.", parent=dlg_f)
                return
            cli_info = item_to_fiado_map.get(sel[0])
            if not cli_info:
                return

            cid = cli_info.get("cliente_id") or cli_info.get("id")
            nom = cli_info.get("nombre", "Cliente")
            doc = str(cli_info.get("documento") or cli_info.get("cedula") or "").strip()
            deuda = float(cli_info.get("deuda_actual", 0) or cli_info.get("saldo_pendiente", 0) or 0.0)

            # Confirmación de eliminación definitiva
            if deuda > 0.01:
                confirmacion = messagebox.askyesno(
                    "⚠️ Eliminar Cliente con Deuda",
                    f"El cliente '{nom}' (Doc: {doc}) registra una deuda pendiente de ${deuda:,.0f} COP.\n\n"
                    f"¿Desea ELIMINARLO DEFINITIVAMENTE y cancelar este saldo de la cartera?\n\n"
                    f"(Presione 'Sí' para borrar al cliente y su saldo por completo, o 'No' para cancelar)",
                    parent=dlg_f
                )
            else:
                confirmacion = messagebox.askyesno(
                    "🗑️ Confirmar Eliminación Definitiva",
                    f"¿Está seguro de que desea ELIMINAR DEFINITIVAMENTE al cliente '{nom}' (Doc: {doc})?\n\n"
                    f"El cliente será borrado por completo de la base de datos.",
                    parent=dlg_f
                )
            if not confirmacion:
                return

            fiados_op_lock["eliminando"] = True
            try:
                if dlg_f.winfo_exists():
                    btn_eliminar_f.config(state="disabled", text="⏳ Eliminando...")
                    lbl_estado_fiados.config(text="⏳ Eliminando cliente...")
            except Exception:
                pass

            def _worker_del_f():
                ok_del = False
                msg_api = None
                err_del = None
                try:
                    resp = api.delete(f"/clientes/{cid}", params={"permanente": True, "forzar": True}, timeout=10.0)
                    if resp.status_code == 200:
                        ok_del = True
                        try:
                            msg_api = resp.json().get("message")
                        except Exception:
                            msg_api = None
                    else:
                        try:
                            err_del = resp.json().get("detail", resp.text)
                        except Exception:
                            err_del = resp.text
                except Exception as e_api:
                    err_del = str(e_api)

                def _done_del_f():
                    fiados_op_lock["eliminando"] = False
                    try:
                        if dlg_f.winfo_exists():
                            btn_eliminar_f.config(state="normal", text="🗑️  ELIMINAR CLIENTE")
                            lbl_estado_fiados.config(text="")
                    except Exception:
                        pass
                    if ok_del:
                        padre_msg = dlg_f if dlg_f.winfo_exists() else ventana
                        messagebox.showinfo("Cliente Eliminado", msg_api or f"✅ Cliente '{nom}' eliminado en el servidor central.", parent=padre_msg)
                        cargar_fiados()
                        cargar_datos_servidor()
                    else:
                        padre_msg = dlg_f if dlg_f.winfo_exists() else ventana
                        messagebox.showerror("Error", f"No se pudo eliminar en el servidor central:\n{err_del}", parent=padre_msg)

                _ejecutar_en_ui(dlg_f, _done_del_f)

            threading.Thread(target=_worker_del_f, daemon=True).start()

        t_fiados.bind("<Double-1>", lambda e: abonar_desde_fiados())
        cargar_fiados()

    # Modal NUEVO FIADO con PRE-CHEQUEO
    def abrir_modal_nuevo_fiado(parent_win=None, on_success=None):
        parent = parent_win or ventana
        modal_nf = tk.Toplevel(parent)
        modal_nf.title("➕ Registrar Cliente para Fiado (Antiduplicados)")
        t_nf = aplicar_tema(modal_nf)
        modal_nf.configure(bg=t_nf["bg_surface"])
        prev_grab_nf = _preparar_modal(modal_nf, parent)

        calcular_geometria_segura(modal_nf, 520, 620, 440, 420, modal_padre=parent)

        # 1. Header fijo
        tk.Label(modal_nf, text="➕ NUEVO CLIENTE PARA CRÉDITO / FIADO", font=("Segoe UI", 12, "bold"), bg=t_nf["bg_surface"], fg=t_nf["text_main"]).pack(pady=10)

        # 2. Footer de acción fijo
        footer_nf = tk.Frame(modal_nf, bg=t_nf["bg_surface_alt"], bd=1, relief="ridge")
        footer_nf.pack(side="bottom", fill="x", padx=15, pady=10)

        # 3. Contenedor central scrollable
        sc_nf = ScrollableContainer(modal_nf, bg=t_nf["bg_surface"])
        sc_nf.pack(fill="both", expand=True, padx=10, pady=5)

        # Paso 1: Pre-chequeo
        step1_frame = tk.LabelFrame(sc_nf.content_frame, text=" 1. Pre-chequeo de Identidad (Evita duplicados) ", font=("Segoe UI", 9, "bold"), bg=t_nf["bg_surface"], fg=t_nf["text_main"], padx=10, pady=8)
        step1_frame.pack(fill="x", padx=10, pady=5)

        precheck_var = tk.StringVar()
        tk.Label(step1_frame, text="Buscar Doc / Tel / Nombre:", font=("Segoe UI", 9), bg=t_nf["bg_surface"], fg=t_nf["text_main"]).pack(anchor="w")
        
        pre_box = tk.Frame(step1_frame, bg=t_nf["bg_surface"])
        pre_box.pack(fill="x", pady=4)
        e_pre = tk.Entry(pre_box, textvariable=precheck_var, font=("Segoe UI", 10), bg=t_nf["input_bg"], fg=t_nf["input_fg"], insertbackground=t_nf["input_insert"], bd=1, relief="solid")
        e_pre.pack(side="left", fill="x", expand=True, padx=(0, 6))

        lbl_status_pre = tk.Label(step1_frame, text="", font=("Segoe UI", 9), bg=t_nf["bg_surface"])
        lbl_status_pre.pack(anchor="w", pady=2)

        # Paso 2: Formulario
        step2_frame = tk.LabelFrame(sc_nf.content_frame, text=" 2. Datos del Cliente ", font=("Segoe UI", 9, "bold"), bg=t_nf["bg_surface"], fg=t_nf["text_main"], padx=10, pady=8)
        step2_frame.pack(fill="both", expand=True, padx=10, pady=5)

        tk.Label(step2_frame, text="Documento / Cédula (*):", font=("Segoe UI", 9, "bold"), bg=t_nf["bg_surface"], fg=t_nf["text_main"]).grid(row=0, column=0, sticky="w", pady=3)
        e_doc = tk.Entry(step2_frame, font=("Segoe UI", 9), bg=t_nf["input_bg"], fg=t_nf["input_fg"], insertbackground=t_nf["input_insert"], bd=1, relief="solid")
        e_doc.grid(row=0, column=1, sticky="ew", pady=3, padx=5)

        tk.Label(step2_frame, text="Nombre Completo (*):", font=("Segoe UI", 9, "bold"), bg=t_nf["bg_surface"], fg=t_nf["text_main"]).grid(row=1, column=0, sticky="w", pady=3)
        e_nom = tk.Entry(step2_frame, font=("Segoe UI", 9), bg=t_nf["input_bg"], fg=t_nf["input_fg"], insertbackground=t_nf["input_insert"], bd=1, relief="solid")
        e_nom.grid(row=1, column=1, sticky="ew", pady=3, padx=5)

        tk.Label(step2_frame, text="Teléfono:", font=("Segoe UI", 9), bg=t_nf["bg_surface"], fg=t_nf["text_main"]).grid(row=2, column=0, sticky="w", pady=3)
        e_tel = tk.Entry(step2_frame, font=("Segoe UI", 9), bg=t_nf["input_bg"], fg=t_nf["input_fg"], insertbackground=t_nf["input_insert"], bd=1, relief="solid")
        e_tel.grid(row=2, column=1, sticky="ew", pady=3, padx=5)

        tk.Label(step2_frame, text="Dirección:", font=("Segoe UI", 9), bg=t_nf["bg_surface"], fg=t_nf["text_main"]).grid(row=3, column=0, sticky="w", pady=3)
        e_dir = tk.Entry(step2_frame, font=("Segoe UI", 9), bg=t_nf["input_bg"], fg=t_nf["input_fg"], insertbackground=t_nf["input_insert"], bd=1, relief="solid")
        e_dir.grid(row=3, column=1, sticky="ew", pady=3, padx=5)

        tk.Label(step2_frame, text="Límite de Crédito ($):", font=("Segoe UI", 9), bg=t_nf["bg_surface"], fg=t_nf["text_main"]).grid(row=4, column=0, sticky="w", pady=3)
        e_lim = tk.Entry(step2_frame, font=("Segoe UI", 9), bg=t_nf["input_bg"], fg=t_nf["input_fg"], insertbackground=t_nf["input_insert"], bd=1, relief="solid")
        e_lim.grid(row=4, column=1, sticky="ew", pady=3, padx=5)
        e_lim.insert(0, "0")

        permite_var = tk.BooleanVar(value=True)
        chk_fiado = tk.Checkbutton(step2_frame, text="Habilitar Crédito / Fiado", variable=permite_var, font=("Segoe UI", 9, "bold"), bg=t_nf["bg_surface"], fg=t_nf["text_main"], selectcolor=t_nf["input_bg"], activebackground=t_nf["bg_surface"])
        chk_fiado.grid(row=5, column=0, columnspan=2, sticky="w", pady=6)
        step2_frame.columnconfigure(1, weight=1)

        nf_estado = {"buscando": False, "guardando": False}

        def ejecutar_precheck():
            if nf_estado["buscando"]:
                return
            q = precheck_var.get().strip()
            if not q:
                return
            nf_estado["buscando"] = True
            try:
                btn_verificar.config(state="disabled", text="⏳ Buscando...")
                lbl_status_pre.config(text="Consultando identidad en el servidor...", fg=t_nf["text_muted"])
            except Exception:
                pass

            def _worker_pre():
                data = None
                err_p = None
                try:
                    res = api.get("/clientes/buscar-precheck", params={"q": q}, timeout=6.0)
                    if res.status_code == 200:
                        data = res.json()
                    else:
                        err_p = f"HTTP {res.status_code}"
                except Exception as e:
                    err_p = str(e)

                def _done_pre():
                    nf_estado["buscando"] = False
                    try:
                        if modal_nf.winfo_exists():
                            btn_verificar.config(state="normal", text="🔍  Verificar")
                    except Exception:
                        pass
                    if not modal_nf.winfo_exists():
                        return
                    if data is not None:
                        if data.get("existe"):
                            cli = data["cliente"]
                            lbl_status_pre.config(
                                text=f"⚠️ Cliente YA existe: {cli['nombre']} (Doc: {cli['documento']})\nDeuda actual: ${cli['saldo_pendiente']:,.0f}",
                                fg=t_nf["btn_danger_bg"]
                            )
                            e_doc.delete(0, "end")
                            e_doc.insert(0, cli["documento"])
                            e_nom.delete(0, "end")
                            e_nom.insert(0, cli["nombre"])
                            e_tel.delete(0, "end")
                            e_tel.insert(0, cli.get("telefono") or "")
                            e_dir.delete(0, "end")
                            e_dir.insert(0, cli.get("direccion") or "")
                            permite_var.set(bool(cli.get("permite_fiado", True)))
                        else:
                            lbl_status_pre.config(text="✅ Cliente no encontrado. Puede crearlo a continuación.", fg=t_nf["btn_success_bg"])
                            if q.isdigit() and len(q) >= 5:
                                e_doc.delete(0, "end")
                                e_doc.insert(0, q)
                    else:
                        lbl_status_pre.config(text=f"Error en consulta: {err_p}", fg=t_nf["btn_danger_bg"])

                _ejecutar_en_ui(modal_nf, _done_pre)

            threading.Thread(target=_worker_pre, daemon=True).start()

        btn_verificar = crear_boton(pre_box, "Verificar", ejecutar_precheck, tipo="info", icono="🔍", tam_fuente=9)
        btn_verificar.pack(side="right")

        def guardar_nuevo_fiado():
            if nf_estado["guardando"]:
                return
            doc = e_doc.get().strip()
            nom = e_nom.get().strip()
            tel = e_tel.get().strip()
            direc = e_dir.get().strip()
            try:
                lim = float(e_lim.get().strip() or 0.0)
            except ValueError:
                messagebox.showerror("Error", "El límite de crédito debe ser un número válido", parent=modal_nf)
                return

            if not doc or not nom:
                messagebox.showerror("Error", "Documento y Nombre son campos obligatorios", parent=modal_nf)
                return

            payload = {
                "documento": doc,
                "nombre": nom,
                "telefono": tel,
                "direccion": direc,
                "permite_fiado": bool(permite_var.get()),
                "limite_credito": lim,
                "estado": "Activo",
            }

            nf_estado["guardando"] = True
            try:
                btn_guardar_nf.config(state="disabled", text="⏳ Guardando...")
            except Exception:
                pass

            def _worker_save_nf():
                ok_s = False
                err_s = None
                try:
                    resp = api.post("/clientes", json=payload, timeout=10.0)
                    if resp.status_code in (200, 201):
                        ok_s = True
                    else:
                        try:
                            err_s = resp.json().get("detail", resp.text)
                        except Exception:
                            err_s = resp.text
                except Exception as e:
                    err_s = str(e)

                def _done_save_nf():
                    nf_estado["guardando"] = False
                    if ok_s:
                        _cerrar_modal_seguro(modal_nf, prev_grab_nf)
                        messagebox.showinfo("Éxito", f"Cliente '{nom}' registrado correctamente en el servidor central.", parent=parent)
                        if on_success:
                            on_success()
                        cargar_datos_servidor()
                    else:
                        try:
                            if modal_nf.winfo_exists():
                                btn_guardar_nf.config(state="normal", text="💾  Guardar Cliente Fiado")
                                messagebox.showerror("No se pudo guardar", f"El servidor central rechazó el registro:\n\n{err_s}", parent=modal_nf)
                        except Exception:
                            pass

                _ejecutar_en_ui(modal_nf, _done_save_nf)

            threading.Thread(target=_worker_save_nf, daemon=True).start()

        crear_boton(footer_nf, "Cancelar", lambda: _cerrar_modal_seguro(modal_nf, prev_grab_nf), tipo="secondary", icono="❌", tam_fuente=9).pack(side="right", padx=5, pady=4)
        btn_guardar_nf = crear_boton(footer_nf, "Guardar Cliente Fiado", guardar_nuevo_fiado, tipo="success", icono="💾", tam_fuente=9)
        btn_guardar_nf.pack(side="right", padx=5, pady=4)

    # Modal VER / ABONAR
    def abrir_modal_abonar(cliente_id, parent_win=None, on_abono_hecho=None):
        parent = parent_win or ventana
        modal_ab = tk.Toplevel(parent)
        modal_ab.title("💵 Cuenta de Fiados, Libro Mayor y Registro de Abono")
        t_ab = aplicar_tema(modal_ab)
        modal_ab.configure(bg=t_ab["bg_app"])
        prev_grab_ab = _preparar_modal(modal_ab, parent)

        calcular_geometria_segura(modal_ab, 920, 680, 780, 520, modal_padre=parent)

        # Datos detalle del cliente
        detalle_data = {}
        abono_refrescando = [False]

        # Header
        hdr_ab = tk.Frame(modal_ab, bg=t_ab["bg_header"])
        hdr_ab.pack(fill="x")
        lbl_titulo_ab = tk.Label(hdr_ab, text="💵 CUENTA CORRIENTE Y GESTIÓN DE ABONOS", font=("Segoe UI", 12, "bold"), bg=t_ab["bg_header"], fg="white")
        lbl_titulo_ab.pack(side="left", padx=16, pady=8)

        # Footer fijo al fondo
        ftr_ab = tk.Frame(modal_ab, bg=t_ab["bg_surface_alt"], bd=1, relief="ridge")
        ftr_ab.pack(fill="x", side="bottom", padx=14, pady=8)
        crear_boton(ftr_ab, "Cerrar", lambda: _cerrar_modal_seguro(modal_ab, prev_grab_ab), tipo="secondary", tam_fuente=9).pack(side="right", padx=5, pady=4)

        # Panel de Resumen Financiero
        summary_panel = tk.Frame(modal_ab, bg=t_ab["bg_card"], relief="solid", bd=1)
        summary_panel.pack(fill="x", padx=14, pady=8)

        lbl_nombre_cli = tk.Label(summary_panel, text="Cliente: ...", font=("Segoe UI", 11, "bold"), bg=t_ab["bg_card"], fg=t_ab["text_main"])
        lbl_nombre_cli.pack(anchor="w", padx=12, pady=(6, 2))

        cards_sub = tk.Frame(summary_panel, bg=t_ab["bg_card"])
        cards_sub.pack(fill="x", padx=12, pady=(2, 8))

        lbl_tot_fiado = tk.Label(cards_sub, text="Total Fiado: $0", font=("Segoe UI", 10), bg=t_ab["bg_card"], fg=t_ab["text_muted"])
        lbl_tot_fiado.pack(side="left", padx=(0, 20))

        lbl_tot_abonado = tk.Label(cards_sub, text="Total Abonado: $0", font=("Segoe UI", 10), bg=t_ab["bg_card"], fg=t_ab["btn_success_bg"])
        lbl_tot_abonado.pack(side="left", padx=20)

        lbl_saldo_actual = tk.Label(cards_sub, text="DEUDA ACTUAL: $0 COP", font=("Segoe UI", 12, "bold"), bg=t_ab["bg_card"], fg=t_ab["btn_danger_bg"])
        lbl_saldo_actual.pack(side="right", padx=10)

        # Notebook / Tabs para Libro Mayor y Cuentas Pendientes
        nb_frame = tk.Frame(modal_ab, bg=t_ab["bg_app"])
        nb_frame.pack(fill="both", expand=True, padx=14, pady=4)

        tk.Label(nb_frame, text="📖 Historial de Movimientos Contables (Libro Mayor Inmutable):", font=("Segoe UI", 9, "bold"), bg=t_ab["bg_app"], fg=t_ab["text_main"]).pack(anchor="w", pady=(0, 2))

        # Tabla de movimientos
        mov_container = tk.Frame(nb_frame, bg=t_ab["bg_surface"], bd=1, relief="solid")
        mov_container.pack(fill="both", expand=True)
        mov_container.rowconfigure(0, weight=1)
        mov_container.columnconfigure(0, weight=1)

        cols_mov = ("FECHA", "TIPO", "VENTA", "MONTO", "SALDO_ANT", "SALDO_NUEVO", "METODO", "USUARIO")
        t_movs = ttk.Treeview(mov_container, columns=cols_mov, show="headings")

        t_movs.heading("FECHA", text="FECHA / HORA")
        t_movs.heading("TIPO", text="TIPO MOV.")
        t_movs.heading("VENTA", text="VENTA / REF")
        t_movs.heading("MONTO", text="VALOR")
        t_movs.heading("SALDO_ANT", text="SALDO ANTERIOR")
        t_movs.heading("SALDO_NUEVO", text="SALDO NUEVO")
        t_movs.heading("METODO", text="MÉTODO")
        t_movs.heading("USUARIO", text="REGISTRADO POR")

        t_movs.column("FECHA", width=140, anchor="center")
        t_movs.column("TIPO", width=90, anchor="center")
        t_movs.column("VENTA", width=100, anchor="center")
        t_movs.column("MONTO", width=110, anchor="e")
        t_movs.column("SALDO_ANT", width=120, anchor="e")
        t_movs.column("SALDO_NUEVO", width=120, anchor="e")
        t_movs.column("METODO", width=100, anchor="center")
        t_movs.column("USUARIO", width=120, anchor="w")

        vs_m = ttk.Scrollbar(mov_container, orient="vertical", command=t_movs.yview)
        hs_m = ttk.Scrollbar(mov_container, orient="horizontal", command=t_movs.xview)
        t_movs.configure(yscrollcommand=vs_m.set, xscrollcommand=hs_m.set)

        t_movs.grid(row=0, column=0, sticky="nsew")
        vs_m.grid(row=0, column=1, sticky="ns")
        hs_m.grid(row=1, column=0, sticky="ew")

        t_movs.tag_configure("FIADO", foreground=t_ab["btn_danger_bg"])
        t_movs.tag_configure("ABONO", foreground=t_ab["btn_success_bg"], font=("Segoe UI", 9, "bold"))
        t_movs.tag_configure("ANULACION", foreground=t_ab["btn_purple_bg"])
        t_movs.tag_configure("AJUSTE_MANUAL", foreground=t_ab["btn_warning_bg"])

        # Sección de Registro de Abono
        abono_box = tk.LabelFrame(modal_ab, text=" ➕ Registrar Nuevo Abono ", font=("Segoe UI", 9, "bold"), bg=t_ab["bg_surface"], fg=t_ab["text_main"], padx=12, pady=6)
        abono_box.pack(fill="x", padx=14, pady=6)

        abono_row = tk.Frame(abono_box, bg=t_ab["bg_surface"])
        abono_row.pack(fill="x")

        tk.Label(abono_row, text="Valor Abono ($):", font=("Segoe UI", 9, "bold"), bg=t_ab["bg_surface"], fg=t_ab["text_main"]).pack(side="left", padx=(0, 4))
        e_monto = CurrencyEntry(
            abono_row,
            initial_value=0,
            show_symbol=True,
            font=("Segoe UI", 11, "bold"),
            width=14,
            bg=t_ab["input_bg"],
            fg=t_ab["input_fg"],
            insertbackground=t_ab["input_insert"],
            bd=1,
            relief="solid"
        )
        e_monto.pack(side="left", padx=4)

        tk.Label(abono_row, text="Método:", font=("Segoe UI", 9, "bold"), bg=t_ab["bg_surface"], fg=t_ab["text_main"]).pack(side="left", padx=(12, 4))
        metodo_var = tk.StringVar(value="Efectivo")
        cb_metodo = ttk.Combobox(abono_row, textvariable=metodo_var, values=["Efectivo", "Transferencia"], state="readonly", width=14, font=("Segoe UI", 9))
        cb_metodo.pack(side="left", padx=4)

        tk.Label(abono_row, text="Observación:", font=("Segoe UI", 9), bg=t_ab["bg_surface"], fg=t_ab["text_main"]).pack(side="left", padx=(12, 4))
        obs_var = tk.StringVar()
        e_obs = tk.Entry(abono_row, textvariable=obs_var, font=("Segoe UI", 9), width=20, bg=t_ab["input_bg"], fg=t_ab["input_fg"], insertbackground=t_ab["input_insert"], bd=1, relief="solid")
        e_obs.pack(side="left", padx=4)

        def refrescar_detalle():
            if abono_refrescando[0]:
                return
            abono_refrescando[0] = True
            try:
                if modal_ab.winfo_exists():
                    lbl_nombre_cli.config(text="⏳ Consultando estado de cuenta en el servidor...")
            except Exception:
                pass

            def _worker_ref_det():
                data_det = None
                err_det = None
                try:
                    r = api.get(f"/clientes/{cliente_id}/deuda-detalle", timeout=6.0)
                    if r.status_code == 200:
                        data_det = r.json()
                    else:
                        err_det = f"Error al cargar detalle ({r.status_code})"
                except Exception as e:
                    err_det = f"Error de red: {e}"

                def _done_ref_det():
                    nonlocal detalle_data
                    abono_refrescando[0] = False
                    if not modal_ab.winfo_exists():
                        return
                    if data_det is not None:
                        detalle_data = data_det
                        c_info = detalle_data.get("cliente", {})
                        lbl_nombre_cli.config(text=f"Cliente: {c_info.get('nombre', '')} | Doc: {c_info.get('documento', '')} | Tel: {c_info.get('telefono', '—')}")

                        tf = float(detalle_data.get("total_fiado", 0) or 0)
                        ta = float(detalle_data.get("total_abonado", 0) or 0)
                        da = float(detalle_data.get("deuda_actual", 0) or 0)

                        lbl_tot_fiado.config(text=f"Total Fiado: ${tf:,.0f}")
                        lbl_tot_abonado.config(text=f"Total Abonado: ${ta:,.0f}")
                        lbl_saldo_actual.config(text=f"DEUDA ACTUAL: ${da:,.0f} COP")

                        t_movs.delete(*t_movs.get_children())
                        for mov in detalle_data.get("movimientos", []):
                            f_str = str(mov.get("created_at", ""))[:19].replace("T", " ")
                            tipo_m = mov.get("tipo", "")
                            monto_m = float(mov.get("monto", 0) or 0)
                            s_ant = float(mov.get("saldo_anterior", 0) or 0)
                            s_post = float(mov.get("saldo_nuevo", 0) or 0)
                            v_num = mov.get("numero_venta") or "—"
                            met = mov.get("metodo_pago") or "—"
                            u_nom = mov.get("usuario_nombre") or ""

                            signo = "+" if tipo_m in ("FIADO",) else ("-" if tipo_m in ("ABONO", "ANULACION") else "")
                            t_movs.insert("", "end", values=(
                                f_str,
                                tipo_m,
                                v_num,
                                f"{signo}${monto_m:,.0f}",
                                f"${s_ant:,.0f}",
                                f"${s_post:,.0f}",
                                met,
                                u_nom
                            ), tags=(tipo_m,))
                    else:
                        lbl_nombre_cli.config(text="Cliente: No se pudo cargar el detalle")
                        messagebox.showerror("Error", err_det or "Error consultando el servidor central", parent=modal_ab)

                _ejecutar_en_ui(modal_ab, _done_ref_det)

            threading.Thread(target=_worker_ref_det, daemon=True).start()

        def intentar_registrar_abono():
            monto = e_monto.get_value()
            if monto <= 0:
                messagebox.showerror("Monto Inválido", "El monto de abono debe ser mayor a cero.", parent=modal_ab)
                return

            deuda_actual = float(detalle_data.get("deuda_actual", 0) or 0)
            if monto > deuda_actual:
                messagebox.showerror(
                    "Error de Validación",
                    f"El abono (${monto:,.0f}) no puede ser superior al saldo pendiente (${deuda_actual:,.0f}).",
                    parent=modal_ab
                )
                return

            metodo = metodo_var.get()
            c_info = detalle_data.get("cliente", {})
            saldo_nuevo = deuda_actual - monto

            # Submodal de confirmación
            conf = tk.Toplevel(modal_ab)
            conf.title("Confirmar Registro de Abono")
            t_conf = aplicar_tema(conf)
            conf.configure(bg=t_conf["bg_surface"])
            prev_grab_conf = _preparar_modal(conf, modal_ab)

            calcular_geometria_segura(conf, 400, 280, 360, 240, modal_padre=modal_ab)

            tk.Label(conf, text="⚠️ CONFIRMAR ABONO", font=("Segoe UI", 12, "bold"), bg=t_conf["bg_surface"], fg=t_conf["text_main"]).pack(pady=10)

            c_frame = tk.Frame(conf, bg=t_conf["bg_card"], relief="solid", bd=1, padx=14, pady=10)
            c_frame.pack(fill="both", expand=True, padx=15, pady=5)

            tk.Label(c_frame, text=f"Cliente: {c_info.get('nombre')}", font=("Segoe UI", 9, "bold"), bg=t_conf["bg_card"], fg=t_conf["text_main"]).pack(anchor="w", pady=2)
            tk.Label(c_frame, text=f"Saldo anterior: ${deuda_actual:,.0f} COP", font=("Segoe UI", 9), bg=t_conf["bg_card"], fg=t_conf["text_muted"]).pack(anchor="w", pady=2)
            tk.Label(c_frame, text=f"Valor Abono: ${monto:,.0f} COP", font=("Segoe UI", 10, "bold"), bg=t_conf["bg_card"], fg=t_conf["btn_success_bg"]).pack(anchor="w", pady=2)
            tk.Label(c_frame, text=f"Nuevo Saldo: ${saldo_nuevo:,.0f} COP", font=("Segoe UI", 10, "bold"), bg=t_conf["bg_card"], fg=t_conf["btn_danger_bg"]).pack(anchor="w", pady=2)
            tk.Label(c_frame, text=f"Método de Pago: {metodo}", font=("Segoe UI", 9), bg=t_conf["bg_card"], fg=t_conf["text_main"]).pack(anchor="w", pady=2)

            idem_abono_key = f"abono-{uuid.uuid4()}"
            estado_abono = {"en_curso": False}

            def _cerrar_conf_si_libre(_e=None):
                if not estado_abono["en_curso"]:
                    _cerrar_modal_seguro(conf, prev_grab_conf)

            conf.protocol("WM_DELETE_WINDOW", _cerrar_conf_si_libre)
            conf.bind("<Escape>", _cerrar_conf_si_libre)

            c_btn_f = tk.Frame(conf, bg=t_conf["bg_surface"])
            c_btn_f.pack(pady=10)

            def confirmar_final():
                if estado_abono["en_curso"]:
                    return
                estado_abono["en_curso"] = True
                c_nom = str(c_info.get("nombre") or f"Cliente #{cliente_id}").strip()
                obs_txt = obs_var.get().strip() or None
                try:
                    btn_conf_abono.config(state="disabled", text="⏳ Registrando abono...")
                    btn_canc_abono.config(state="disabled")
                    conf.update_idletasks()
                except Exception:
                    pass

                def _worker_abono():
                    try:
                        payload = {
                            "monto": monto,
                            "metodo": metodo,
                            "observacion": obs_txt,
                            "idempotency_key": idem_abono_key,
                        }
                        resp_api = api.post(f"/clientes/{cliente_id}/abonos", json=payload, timeout=10.0)
                        _ejecutar_en_ui(ventana, lambda r=resp_api: _finalizar_abono_ui(r, None))
                    except Exception as exc_ab:
                        _ejecutar_en_ui(ventana, lambda _e=exc_ab: _finalizar_abono_ui(None, _e))

                def _finalizar_abono_ui(resp_api, exc_ab):
                    estado_abono["en_curso"] = False
                    padre_err = conf if (conf.winfo_exists()) else (modal_ab if modal_ab.winfo_exists() else ventana)
                    if exc_ab is not None:
                        try:
                            if conf.winfo_exists():
                                btn_conf_abono.config(state="normal", text="CONFIRMAR ABONO")
                                btn_canc_abono.config(state="normal")
                        except Exception:
                            pass
                        messagebox.showerror("Error de Red", f"No se pudo registrar el abono en el servidor central:\n{exc_ab}", parent=padre_err)
                        return

                    if resp_api is not None and resp_api.status_code in (200, 201):
                        data_api = resp_api.json()
                        nuevo_saldo_mostrar = float(data_api.get("saldo_nuevo", saldo_nuevo))
                        _cerrar_modal_seguro(conf, prev_grab_conf)
                        padre_exito = modal_ab if modal_ab.winfo_exists() else ventana
                        messagebox.showinfo(
                            "✅ Abono Registrado",
                            f"Abono registrado correctamente para {c_nom}.\n\n"
                            f"💵 Monto abonado: ${monto:,.0f} COP ({metodo})\n"
                            f"📉 Nuevo saldo pendiente: ${nuevo_saldo_mostrar:,.0f} COP",
                            parent=padre_exito,
                        )
                        if modal_ab.winfo_exists():
                            e_monto.clear()
                            obs_var.set("")
                            refrescar_detalle()

                        if str(metodo).strip().lower() == "efectivo":
                            def _abrir_gaveta_async():
                                try:
                                    try:
                                        from interface.receipt_manager import pulsar_apertura_cajon
                                    except ImportError:
                                        from receipt_manager import pulsar_apertura_cajon
                                    pulsar_apertura_cajon()
                                except Exception as e_caj:
                                    print(f"Aviso abriendo gaveta en abono: {e_caj}")
                            threading.Thread(target=_abrir_gaveta_async, daemon=True).start()

                        if on_abono_hecho:
                            on_abono_hecho()
                    else:
                        try:
                            if conf.winfo_exists():
                                btn_conf_abono.config(state="normal", text="CONFIRMAR ABONO")
                                btn_canc_abono.config(state="normal")
                        except Exception:
                            pass
                        try:
                            det_err = resp_api.json().get("detail", resp_api.text) if resp_api is not None else "Sin conexión con el servidor"
                        except Exception:
                            det_err = resp_api.text if resp_api is not None else "Sin conexión con el servidor"
                        messagebox.showerror(
                            "No se pudo registrar el abono",
                            f"El servidor central rechazó o no pudo procesar el abono:\n\n{det_err}",
                            parent=padre_err,
                        )

                threading.Thread(target=_worker_abono, daemon=True).start()

            btn_canc_abono = crear_boton(
                c_btn_f,
                "Cancelar",
                _cerrar_conf_si_libre,
                tipo="secondary",
                tam_fuente=9,
            )
            btn_canc_abono.pack(side="left", padx=5)
            btn_conf_abono = crear_boton(c_btn_f, "CONFIRMAR ABONO", confirmar_final, tipo="success", tam_fuente=9)
            btn_conf_abono.pack(side="left", padx=5)

        btn_proc_abono = crear_boton(abono_row, "REGISTRAR ABONO", intentar_registrar_abono, tipo="success", icono="💾", tam_fuente=9)
        btn_proc_abono.pack(side="right", padx=6)

        refrescar_detalle()

    # Modal VER DETALLE INTEGRAL DEL CLIENTE
    def abrir_modal_ver_detalle(cliente_id):
        modal_det = tk.Toplevel(ventana)
        modal_det.title("📋 Ficha y Compras del Cliente")
        t_det = aplicar_tema(modal_det)
        modal_det.configure(bg=t_det["bg_app"])
        prev_grab_det = _preparar_modal(modal_det, ventana)

        calcular_geometria_segura(modal_det, 960, 680, 800, 500, modal_padre=ventana)

        hdr_d = tk.Frame(modal_det, bg=t_det["bg_header"])
        hdr_d.pack(fill="x")
        tk.Label(hdr_d, text="📋 DETALLE GENERAL Y COMPRAS DEL CLIENTE", font=("Segoe UI", 12, "bold"), bg=t_det["bg_header"], fg="white").pack(side="left", padx=16, pady=8)

        # Footer fijo al fondo
        ftr_d = tk.Frame(modal_det, bg=t_det["bg_surface_alt"], bd=1, relief="ridge")
        ftr_d.pack(fill="x", side="bottom", padx=14, pady=8)

        def ir_a_abonar():
            _cerrar_modal_seguro(modal_det, prev_grab_det)
            abrir_modal_abonar(cliente_id, on_abono_hecho=lambda: cargar_datos_servidor())

        crear_boton(ftr_d, "Ver Historial y Abonar", ir_a_abonar, tipo="info", icono="💵", tam_fuente=9).pack(side="left", padx=10, pady=4)
        crear_boton(ftr_d, "Cerrar", lambda: _cerrar_modal_seguro(modal_det, prev_grab_det), tipo="secondary", tam_fuente=9).pack(side="right", padx=5, pady=4)

        # Resumen superior
        info_panel = tk.Frame(modal_det, bg=t_det["bg_card"], relief="solid", bd=1)
        info_panel.pack(fill="x", padx=14, pady=8)

        lbl_info_cli = tk.Label(info_panel, text="⏳ Cargando información del cliente...", font=("Segoe UI", 10), bg=t_det["bg_card"], fg=t_det["text_main"], justify="left")
        lbl_info_cli.pack(anchor="w", padx=14, pady=8)

        # Tabla compras del cliente
        table_d_box = tk.Frame(modal_det, bg=t_det["bg_surface"], bd=1, relief="solid")
        table_d_box.pack(fill="both", expand=True, padx=14, pady=4)
        table_d_box.rowconfigure(0, weight=1)
        table_d_box.columnconfigure(0, weight=1)

        cols_c = ("ID", "NUMERO", "FECHA", "HORA", "TOTAL", "METODO", "VENDEDOR", "ESTADO")
        t_compras = ttk.Treeview(table_d_box, columns=cols_c, show="headings")

        t_compras.heading("ID", text="ID")
        t_compras.heading("NUMERO", text="N° FACTURA")
        t_compras.heading("FECHA", text="FECHA")
        t_compras.heading("HORA", text="HORA")
        t_compras.heading("TOTAL", text="TOTAL VENTA")
        t_compras.heading("METODO", text="MÉTODO PAGO")
        t_compras.heading("VENDEDOR", text="VENDEDOR / OPERARIO")
        t_compras.heading("ESTADO", text="ESTADO")

        t_compras.column("ID", width=45, anchor="center")
        t_compras.column("NUMERO", width=120, anchor="center")
        t_compras.column("FECHA", width=100, anchor="center")
        t_compras.column("HORA", width=80, anchor="center")
        t_compras.column("TOTAL", width=120, anchor="e")
        t_compras.column("METODO", width=110, anchor="center")
        t_compras.column("VENDEDOR", width=150, anchor="w")
        t_compras.column("ESTADO", width=90, anchor="center")

        vs_c = ttk.Scrollbar(table_d_box, orient="vertical", command=t_compras.yview)
        hs_c = ttk.Scrollbar(table_d_box, orient="horizontal", command=t_compras.xview)
        t_compras.configure(yscrollcommand=vs_c.set, xscrollcommand=hs_c.set)

        t_compras.grid(row=0, column=0, sticky="nsew")
        vs_c.grid(row=0, column=1, sticky="ns")
        hs_c.grid(row=1, column=0, sticky="ew")

        def _worker_detalle_cli():
            cli_d = None
            dd_d = {}
            compras_d = []
            err_det = None
            try:
                r_cli = api.get(f"/clientes/{cliente_id}", timeout=6.0)
                r_dd = api.get(f"/clientes/{cliente_id}/deuda-detalle", timeout=6.0)
                if r_cli.status_code == 200:
                    cli_d = r_cli.json()
                    dd_d = r_dd.json() if r_dd.status_code == 200 else {}
                else:
                    err_det = f"No se pudo consultar el cliente ({r_cli.status_code})"
                r_comp = api.get(f"/clientes/{cliente_id}/compras", timeout=6.0)
                if r_comp.status_code == 200:
                    compras_d = r_comp.json() or []
            except Exception as ex:
                err_det = str(ex)

            def _done_detalle_cli():
                if not modal_det.winfo_exists():
                    return
                if err_det and cli_d is None:
                    lbl_info_cli.config(text="No se pudo cargar la ficha del cliente.")
                    messagebox.showerror("Error", f"Error al consultar detalle: {err_det}", parent=modal_det)
                    return
                if cli_d is not None:
                    txt = (
                        f"Cliente: {cli_d.get('nombre')}    |    Documento: {cli_d.get('documento')}    |    Teléfono: {cli_d.get('telefono') or '—'}\n"
                        f"Permite Fiado: {'Sí' if cli_d.get('permite_fiado') else 'No'}    |    Límite Crédito: ${cli_d.get('limite_credito', 0):,.0f}    |    Estado: {cli_d.get('estado')}\n"
                        f"Total Compras: ${dd_d.get('total_compras', 0):,.0f}    |    Total Fiado: ${dd_d.get('total_fiado', 0):,.0f}    |    Total Abonado: ${dd_d.get('total_abonado', 0):,.0f}    |    Deuda Actual: ${dd_d.get('deuda_actual', 0):,.0f}"
                    )
                    lbl_info_cli.config(text=txt)
                t_compras.delete(*t_compras.get_children())
                for c in compras_d:
                    t_compras.insert("", "end", values=(
                        c.get("id"),
                        c.get("numero"),
                        c.get("fecha"),
                        c.get("hora"),
                        f"${c.get('total', 0):,.0f}",
                        c.get("metodo_pago"),
                        c.get("vendedor"),
                        c.get("estado")
                    ))

            _ejecutar_en_ui(modal_det, _done_detalle_cli)

        threading.Thread(target=_worker_detalle_cli, daemon=True).start()

    # Modal Crear / Editar Cliente
    def abrir_modal_cliente(cliente_data=None):
        es_edit = cliente_data is not None
        modal_c = tk.Toplevel(ventana)
        modal_c.title("✏️ Editar Cliente" if es_edit else "👤 Nuevo Cliente")
        t_c = aplicar_tema(modal_c)
        modal_c.configure(bg=t_c["bg_surface"])
        prev_grab_mc = _preparar_modal(modal_c, ventana)

        calcular_geometria_segura(modal_c, 460, 420, 400, 350, modal_padre=ventana)

        titulo = "✏️ EDITAR CLIENTE" if es_edit else "👤 REGISTRAR NUEVO CLIENTE"
        tk.Label(modal_c, text=titulo, font=("Segoe UI", 12, "bold"), bg=t_c["bg_surface"], fg=t_c["text_main"]).pack(pady=10)

        # Footer fijo al fondo
        footer_mc = tk.Frame(modal_c, bg=t_c["bg_surface_alt"], bd=1, relief="ridge")
        footer_mc.pack(side="bottom", fill="x", padx=15, pady=10)

        f_body = tk.Frame(modal_c, bg=t_c["bg_surface"], padx=20)
        f_body.pack(fill="both", expand=True)

        tk.Label(f_body, text="Documento / Cédula (*):", font=("Segoe UI", 9, "bold"), bg=t_c["bg_surface"], fg=t_c["text_main"]).grid(row=0, column=0, sticky="w", pady=4)
        e_doc = tk.Entry(f_body, font=("Segoe UI", 9), bg=t_c["input_bg"], fg=t_c["input_fg"], insertbackground=t_c["input_insert"], bd=1, relief="solid")
        e_doc.grid(row=0, column=1, sticky="ew", pady=4, padx=5)

        tk.Label(f_body, text="Nombre Completo (*):", font=("Segoe UI", 9, "bold"), bg=t_c["bg_surface"], fg=t_c["text_main"]).grid(row=1, column=0, sticky="w", pady=4)
        e_nom = tk.Entry(f_body, font=("Segoe UI", 9), bg=t_c["input_bg"], fg=t_c["input_fg"], insertbackground=t_c["input_insert"], bd=1, relief="solid")
        e_nom.grid(row=1, column=1, sticky="ew", pady=4, padx=5)

        tk.Label(f_body, text="Teléfono:", font=("Segoe UI", 9), bg=t_c["bg_surface"], fg=t_c["text_main"]).grid(row=2, column=0, sticky="w", pady=4)
        e_tel = tk.Entry(f_body, font=("Segoe UI", 9), bg=t_c["input_bg"], fg=t_c["input_fg"], insertbackground=t_c["input_insert"], bd=1, relief="solid")
        e_tel.grid(row=2, column=1, sticky="ew", pady=4, padx=5)

        tk.Label(f_body, text="Dirección:", font=("Segoe UI", 9), bg=t_c["bg_surface"], fg=t_c["text_main"]).grid(row=3, column=0, sticky="w", pady=4)
        e_dir = tk.Entry(f_body, font=("Segoe UI", 9), bg=t_c["input_bg"], fg=t_c["input_fg"], insertbackground=t_c["input_insert"], bd=1, relief="solid")
        e_dir.grid(row=3, column=1, sticky="ew", pady=4, padx=5)

        tk.Label(f_body, text="Límite Crédito ($):", font=("Segoe UI", 9), bg=t_c["bg_surface"], fg=t_c["text_main"]).grid(row=4, column=0, sticky="w", pady=4)
        e_lim = tk.Entry(f_body, font=("Segoe UI", 9), bg=t_c["input_bg"], fg=t_c["input_fg"], insertbackground=t_c["input_insert"], bd=1, relief="solid")
        e_lim.grid(row=4, column=1, sticky="ew", pady=4, padx=5)

        permite_var = tk.BooleanVar(value=True)
        chk_fiado = tk.Checkbutton(f_body, text="Permitir Crédito (Fiado)", variable=permite_var, font=("Segoe UI", 9, "bold"), bg=t_c["bg_surface"], fg=t_c["text_main"], selectcolor=t_c["input_bg"], activebackground=t_c["bg_surface"])
        chk_fiado.grid(row=5, column=0, columnspan=2, sticky="w", pady=8)

        f_body.columnconfigure(1, weight=1)

        if es_edit:
            e_doc.insert(0, cliente_data.get("documento") or cliente_data.get("cedula") or "")
            e_nom.insert(0, cliente_data.get("nombre") or "")
            e_tel.insert(0, cliente_data.get("telefono") or "")
            e_dir.insert(0, cliente_data.get("direccion") or "")
            e_lim.insert(0, str(cliente_data.get("limite_credito", 0.0) or 0.0))
            permite_var.set(bool(cliente_data.get("permite_fiado", True)))
        else:
            e_lim.insert(0, "0")

        mc_guardando = [False]

        def guardar():
            if mc_guardando[0]:
                return
            doc = e_doc.get().strip()
            nom = e_nom.get().strip()
            tel = e_tel.get().strip()
            direc = e_dir.get().strip()
            try:
                lim = float(e_lim.get().strip() or 0.0)
            except ValueError:
                messagebox.showerror("Error", "Límite de crédito inválido", parent=modal_c)
                return

            if not doc or not nom:
                messagebox.showerror("Error", "Documento y Nombre son campos requeridos", parent=modal_c)
                return

            payload = {
                "documento": doc,
                "nombre": nom,
                "telefono": tel,
                "direccion": direc,
                "permite_fiado": bool(permite_var.get()),
                "limite_credito": lim,
            }

            mc_guardando[0] = True
            try:
                btn_guardar_mc.config(state="disabled", text="⏳ Guardando...")
            except Exception:
                pass

            def _worker_save_mc():
                ok_mc = False
                err_mc = None
                try:
                    if es_edit:
                        cid = cliente_data["id"]
                        resp = api.put(f"/clientes/{cid}", json=payload, timeout=10.0)
                    else:
                        payload["estado"] = "Activo"
                        resp = api.post("/clientes", json=payload, timeout=10.0)
                    if resp.status_code in (200, 201):
                        ok_mc = True
                    else:
                        try:
                            err_mc = resp.json().get("detail", resp.text)
                        except Exception:
                            err_mc = resp.text
                except Exception as e:
                    err_mc = str(e)

                def _done_save_mc():
                    mc_guardando[0] = False
                    if ok_mc:
                        _cerrar_modal_seguro(modal_c, prev_grab_mc)
                        messagebox.showinfo("Éxito", "Cliente guardado exitosamente en el servidor central.", parent=ventana)
                        cargar_datos_servidor()
                    else:
                        try:
                            if modal_c.winfo_exists():
                                btn_guardar_mc.config(state="normal", text="💾  Guardar")
                                messagebox.showerror("No se pudo guardar", f"El servidor central rechazó la operación:\n\n{err_mc}", parent=modal_c)
                        except Exception:
                            pass

                _ejecutar_en_ui(modal_c, _done_save_mc)

            threading.Thread(target=_worker_save_mc, daemon=True).start()

        crear_boton(footer_mc, "Cancelar", lambda: _cerrar_modal_seguro(modal_c, prev_grab_mc), tipo="secondary", icono="❌", tam_fuente=9).pack(side="right", padx=5, pady=4)
        btn_guardar_mc = crear_boton(footer_mc, "Guardar", guardar, tipo="success", icono="💾", tam_fuente=9)
        btn_guardar_mc.pack(side="right", padx=5, pady=4)

    ops_accion_lock = {"eliminando": False, "reactivando": False}

    # Eliminar definitivamente cliente de la base de datos central
    def eliminar_cliente_ui():
        if ops_accion_lock["eliminando"]:
            return
        cli = get_cliente_seleccionado()
        if not cli:
            messagebox.showwarning("Selección requerida", "Por favor selecciona un cliente de la lista.", parent=ventana)
            return

        cid = cli["id"]
        nom = cli["nombre"]
        doc = str(cli.get("documento") or cli.get("cedula") or "").strip()
        deuda = float(cli.get("deuda_total") or cli.get("saldo_pendiente") or 0.0)

        if deuda > 0.01:
            confirmacion = messagebox.askyesno(
                "⚠️ Eliminar Cliente con Deuda",
                f"El cliente '{nom}' (Doc: {doc}) registra una deuda pendiente de ${deuda:,.0f} COP.\n\n"
                f"¿Está seguro de que desea ELIMINARLO DEFINITIVAMENTE y cancelar esa deuda de la cartera?\n\n"
                f"(Presione 'Sí' para borrar el cliente por completo, o 'No' para cancelar)",
                parent=ventana
            )
        else:
            confirmacion = messagebox.askyesno(
                "🗑️ Confirmar Eliminación Definitiva",
                f"¿Está seguro de que desea ELIMINAR DEFINITIVAMENTE al cliente '{nom}' (Doc: {doc})?\n\n"
                f"El cliente será borrado por completo de la base de datos central.",
                parent=ventana
            )
        if not confirmacion:
            return

        ops_accion_lock["eliminando"] = True
        _set_estado_carga("⏳ Eliminando cliente...")

        def _worker_del_cli():
            ok_d = False
            msg_api = None
            err_d = None
            try:
                resp = api.delete(f"/clientes/{cid}", params={"permanente": True, "forzar": True}, timeout=10.0)
                if resp.status_code == 200:
                    ok_d = True
                    try:
                        msg_api = resp.json().get("message")
                    except Exception:
                        msg_api = None
                else:
                    try:
                        err_d = resp.json().get("detail", resp.text)
                    except Exception:
                        err_d = resp.text
            except Exception as e:
                err_d = str(e)

            def _done_del_cli():
                ops_accion_lock["eliminando"] = False
                _set_estado_carga("")
                if ventana_cerrada[0]:
                    return
                if ok_d:
                    messagebox.showinfo("Cliente Eliminado", msg_api or f"✅ Cliente '{nom}' eliminado en el servidor central.", parent=ventana)
                    cargar_datos_servidor()
                else:
                    messagebox.showerror("Error", f"No se pudo eliminar en el servidor central:\n{err_d}", parent=ventana)

            _ejecutar_en_ui(ventana, _done_del_cli)

        threading.Thread(target=_worker_del_cli, daemon=True).start()

    # Reactivar cliente para crédito y ventas en el servidor central
    def reactivar_cliente_ui():
        if ops_accion_lock["reactivando"]:
            return
        cli = get_cliente_seleccionado()
        if not cli:
            messagebox.showwarning("Selección requerida", "Por favor selecciona un cliente de la lista para reactivar.", parent=ventana)
            return

        cid = cli["id"]
        nom = cli["nombre"]
        ops_accion_lock["reactivando"] = True
        _set_estado_carga("⏳ Reactivando cliente...")

        def _worker_react_cli():
            ok_r = False
            err_r = None
            try:
                resp = api.put(f"/clientes/{cid}", json={"estado": "Activo", "permite_fiado": True}, timeout=10.0)
                if resp.status_code in (200, 201):
                    ok_r = True
                else:
                    try:
                        err_r = resp.json().get("detail", resp.text)
                    except Exception:
                        err_r = resp.text
            except Exception as e_api:
                err_r = str(e_api)

            def _done_react_cli():
                ops_accion_lock["reactivando"] = False
                _set_estado_carga("")
                if ventana_cerrada[0]:
                    return
                if ok_r:
                    messagebox.showinfo("Cliente Reactivado", f"✅ Cliente '{nom}' reactivado exitosamente con crédito habilitado.", parent=ventana)
                    cargar_datos_servidor()
                else:
                    messagebox.showerror("Error", f"No se pudo reactivar al cliente:\n{err_r}", parent=ventana)

            _ejecutar_en_ui(ventana, _done_react_cli)

        threading.Thread(target=_worker_react_cli, daemon=True).start()

    # Doble clic en tabla principal abre el detalle
    def on_doble_clic(event):
        cli = get_cliente_seleccionado()
        if cli:
            abrir_modal_ver_detalle(cli["id"])

    tabla.bind("<Double-1>", on_doble_clic)

    # =========================================================================
    # 6. BARRA INFERIOR DE ACCIONES
    # =========================================================================
    bottom_bar = tk.Frame(ventana, bg=t["bg_app"])
    bottom_bar.pack(fill="x", padx=14, pady=6)

    btn_actions = tk.Frame(bottom_bar, bg=t["bg_app"])
    btn_actions.pack(side="left")

    lbl_estado_carga = tk.Label(bottom_bar, text="", font=("Segoe UI", 9, "bold"), bg=t["bg_app"], fg=t["text_muted"])
    lbl_estado_carga.pack(side="right", padx=6)

    def on_nuevo_clic():
        abrir_modal_cliente()

    def on_editar_clic():
        cli = get_cliente_seleccionado()
        if not cli:
            messagebox.showwarning("Selección requerida", "Selecciona un cliente para editar.", parent=ventana)
            return
        abrir_modal_cliente(cli)

    def on_detalle_clic():
        cli = get_cliente_seleccionado()
        if not cli:
            messagebox.showwarning("Selección requerida", "Selecciona un cliente para ver su detalle.", parent=ventana)
            return
        abrir_modal_ver_detalle(cli["id"])

    def on_abonar_directo():
        cli = get_cliente_seleccionado()
        if not cli:
            messagebox.showwarning("Selección requerida", "Selecciona un cliente para gestionar su deuda.", parent=ventana)
            return
        abrir_modal_abonar(cli["id"], on_abono_hecho=lambda: cargar_datos_servidor())

    acciones = [
        ("Nuevo Cliente", t["btn_primary_bg"], on_nuevo_clic, "👤"),
        ("Editar Cliente", t["btn_purple_bg"], on_editar_clic, "✏️"),
        ("Ver Detalle / Compras", t["btn_info_bg"], on_detalle_clic, "📋"),
        ("Gestionar Deuda / Abonar", t["btn_success_bg"], on_abonar_directo, "💵"),
        ("Reactivar Cliente", t["btn_success_bg"], reactivar_cliente_ui, "⚡"),
        ("Eliminar Cliente", t["btn_danger_bg"], eliminar_cliente_ui, "🗑️"),
        ("Actualizar", t["btn_secondary_bg"], lambda: cargar_datos_servidor(), "🔄")
    ]

    for txt, col, cmd, ico in acciones:
        b = crear_boton(btn_actions, txt, cmd, tipo=col, icono=ico, tam_fuente=9)
        b.pack(side="left", padx=4)

    # Footer
    footer = tk.Frame(ventana, bg=t["bg_footer"])
    footer.pack(fill="x", side="bottom")
    fg_f = calcular_color_texto_optimo(t["bg_footer"])
    tk.Label(footer, text=f"✨ {business_mgr.nombre} - Sistema Integral de Clientes, Cuentas por Cobrar y Trazabilidad Financiera 🌸", font=("Segoe UI", 9, "italic"), bg=t["bg_footer"], fg=fg_f).pack(pady=4)

    def _on_focus_in_clientes(event=None):
        if event is not None and getattr(event, "widget", None) is not ventana:
            return
        if time.time() - ultimo_refresh_ts[0] >= 2.5:
            cargar_datos_servidor(silencioso=True)

    ventana.bind("<FocusIn>", _on_focus_in_clientes)

    # Carga inicial (inicia siempre en HOY por defecto)
    cargar_datos_servidor()

    if not parent:
        ventana.mainloop()
    return ventana

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Clientes y Cartera VmPOS")
    parser.add_argument("--parent_pid", default="")
    if "-h" in sys.argv or "--help" in sys.argv:
        parser.print_help()
        sys.exit(0)
    args, _ = parser.parse_known_args()
    parent_pid = args.parent_pid or os.environ.get("VMPOS_PARENT_PID", "")
    iniciar_clientes(parent_pid=parent_pid)
