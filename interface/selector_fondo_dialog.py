"""
Ventanas modales reutilizables de Control de Fondos y Selección de Origen del Dinero (VmPOS v4.1.7).
Conserva exactamente la identidad visual, tokens de color y tipografía nativa de macOS y Windows.
"""
import tkinter as tk
from tkinter import ttk
try:
    from .notificaciones import messagebox, mostrar_error
except ImportError:
    from interface.notificaciones import messagebox, mostrar_error
from typing import Optional, Dict, Any, Callable

try:
    from .theme_manager import aplicar_tema, crear_boton, calcular_geometria_segura, FONT_FAMILY
    from .components.currency_entry import CurrencyEntry
    from .fondos_manager import (
        FONDO_CAJA,
        FONDO_GANANCIAS,
        FONDO_BANCO,
        obtener_saldos_fondos,
        trasladar_entre_fondos,
        asignar_fondos,
        crear_cuenta_bancaria,
        nombre_legible_fondo,
    )
except ImportError:
    from theme_manager import aplicar_tema, crear_boton, calcular_geometria_segura, FONT_FAMILY
    from components.currency_entry import CurrencyEntry
    from fondos_manager import (
        FONDO_CAJA,
        FONDO_GANANCIAS,
        FONDO_BANCO,
        obtener_saldos_fondos,
        trasladar_entre_fondos,
        asignar_fondos,
        crear_cuenta_bancaria,
        nombre_legible_fondo,
    )


def solicitar_origen_dinero(
    parent: tk.Misc,
    titulo: str,
    concepto: str,
    monto: float,
    referencia_default: str = "",
    fondo_sugerido: Optional[str] = None,
    permitir_excepcion_admin: bool = True,
    es_admin: bool = True,
) -> Optional[Dict[str, Any]]:
    """
    Muestra la ventana obligatoria de selección de origen del dinero antes de confirmar cualquier pago real.
    Presenta las 3 fuentes independientes con su saldo disponible en tiempo real:
      1. Caja física (CAJA_FISICA)
      2. Fondo de ganancias operativas (FONDO_GANANCIAS)
      3. Banco / transferencia (BANCO_TRANSFERENCIA o cuenta bancaria específica)

    Retorna un dict con:
      - origen_fondo: código canónico del fondo elegido
      - nombre_fondo: nombre legible
      - metodo_pago: 'Efectivo' | 'Fondo Operativo' | 'Transferencia'
      - referencia: comprobante / referencia ingresada
      - excepcion_saldo_negativo: bool
      - motivo_excepcion: str
    o None si el usuario cancela.
    """
    monto_req = round(float(monto or 0.0), 2)
    saldos = obtener_saldos_fondos()
    saldo_caja = float(saldos.get("caja_fisica", 0.0) or 0.0)
    saldo_gan = float(saldos.get("fondo_ganancias_operativas", 0.0) or 0.0)
    cuentas_banco = saldos.get("cuentas_bancarias") or [
        {"codigo": FONDO_BANCO, "nombre": "Banco / transferencia", "saldo_actual": float(saldos.get("banco_disponible", 0.0) or 0.0)}
    ]
    saldo_banco_total = float(saldos.get("banco_disponible", 0.0) or 0.0)

    dlg = tk.Toplevel(parent)
    dlg.title(titulo or "Seleccionar Origen del Dinero")
    tokens = aplicar_tema(dlg)
    calcular_geometria_segura(dlg, 560, 560, min_w=500, min_h=500, modal_padre=parent)
    dlg.transient(parent)
    dlg.grab_set()

    resultado: Dict[str, Any] = {"valor": None}

    # Footer fijo inferior (nunca queda cortado)
    footer = tk.Frame(dlg, bg=tokens.get("bg_surface", "#FFFFFF"), pady=12, padx=18)
    footer.pack(side="bottom", fill="x")
    tk.Frame(dlg, height=1, bg=tokens.get("border_main", "#CBD5E1")).pack(side="bottom", fill="x")

    body = tk.Frame(dlg, bg=tokens.get("bg_app", "#F8FAFC"), padx=18, pady=14)
    body.pack(fill="both", expand=True)

    # Encabezado de resumen
    hdr = tk.Frame(body, bg=tokens.get("bg_card", "#FFFFFF"), highlightbackground=tokens.get("border_main", "#CBD5E1"), highlightthickness=1, padx=14, pady=10)
    hdr.pack(fill="x", pady=(0, 12))

    tk.Label(
        hdr,
        text="💳 ¿De dónde sale el dinero para este pago?",
        font=(FONT_FAMILY, 12, "bold"),
        bg=tokens.get("bg_card", "#FFFFFF"),
        fg=tokens.get("text_main", "#0F172A"),
    ).pack(anchor="w")
    tk.Label(
        hdr,
        text=f"Concepto: {concepto}",
        font=(FONT_FAMILY, 9),
        bg=tokens.get("bg_card", "#FFFFFF"),
        fg=tokens.get("text_muted", "#64748B"),
        wraplength=490,
        justify="left",
    ).pack(anchor="w", pady=(3, 4))
    tk.Label(
        hdr,
        text=f"Valor a desembolsar: ${monto_req:,.0f} COP",
        font=(FONT_FAMILY, 13, "bold"),
        bg=tokens.get("bg_card", "#FFFFFF"),
        fg=tokens.get("primary", "#DB2777"),
    ).pack(anchor="w")

    # Selección obligatoria (sin preselección accidental si no se sugiere)
    sel_var = tk.StringVar(value=fondo_sugerido or "")
    banco_map = {f"{c['nombre']} — Disponible: ${float(c.get('saldo_actual', 0.0)):,.0f} COP": c for c in cuentas_banco}
    banco_labels = list(banco_map.keys())
    banco_sel_var = tk.StringVar(value=banco_labels[0] if banco_labels else "")

    def _saldo_seleccionado() -> tuple:
        v = sel_var.get()
        if v == FONDO_CAJA:
            return FONDO_CAJA, "Caja física", "Efectivo", saldo_caja
        if v == FONDO_GANANCIAS:
            return FONDO_GANANCIAS, "Fondo de ganancias operativas", "Fondo Operativo", saldo_gan
        if v == "BANCO":
            c_obj = banco_map.get(banco_sel_var.get()) or cuentas_banco[0]
            return c_obj["codigo"], c_obj["nombre"], "Transferencia", float(c_obj.get("saldo_actual", 0.0) or 0.0)
        return "", "", "", 0.0

    # Tarjetas de las 3 fuentes
    cards_frame = tk.Frame(body, bg=tokens.get("bg_app", "#F8FAFC"))
    cards_frame.pack(fill="x")

    opciones = [
        (
            FONDO_CAJA,
            "1. 💵 Caja física",
            "Dinero en efectivo en la gaveta / caja registradora (afecta arqueo y cierre).",
            saldo_caja,
        ),
        (
            FONDO_GANANCIAS,
            "2. 💰 Fondo de ganancias operativas",
            "Dinero separado expresamente para nómina y proveedores (NO afecta caja ni banco).",
            saldo_gan,
        ),
        (
            "BANCO",
            "3. 🏦 Banco / transferencia",
            "Dinero en cuentas bancarias / Nequi / Daviplata (NO afecta caja ni fondo operativo).",
            saldo_banco_total,
        ),
    ]

    for val_code, title_txt, desc_txt, sal_val in opciones:
        suf = (sal_val + 0.005 >= monto_req)
        card = tk.Frame(
            cards_frame,
            bg=tokens.get("bg_card", "#FFFFFF"),
            highlightbackground=tokens.get("border_main", "#CBD5E1"),
            highlightthickness=1,
            padx=12,
            pady=8,
            cursor="hand2",
        )
        card.pack(fill="x", pady=4)

        top_r = tk.Frame(card, bg=tokens.get("bg_card", "#FFFFFF"))
        top_r.pack(fill="x")

        rb = tk.Radiobutton(
            top_r,
            text=title_txt,
            variable=sel_var,
            value=val_code,
            font=(FONT_FAMILY, 10, "bold"),
            bg=tokens.get("bg_card", "#FFFFFF"),
            fg=tokens.get("text_main", "#0F172A"),
            activebackground=tokens.get("bg_card", "#FFFFFF"),
            selectcolor=tokens.get("bg_card", "#FFFFFF"),
        )
        rb.pack(side="left")

        color_sal = tokens.get("success", "#047857") if suf else tokens.get("danger", "#DC2626")
        etq_sal = f"Disponible: ${sal_val:,.0f} COP" + ("" if suf else "  ⚠ Insuficiente")
        lbl_s = tk.Label(
            top_r,
            text=etq_sal,
            font=(FONT_FAMILY, 9, "bold"),
            bg=tokens.get("bg_card", "#FFFFFF"),
            fg=color_sal,
        )
        lbl_s.pack(side="right")

        lbl_d = tk.Label(
            card,
            text=desc_txt,
            font=(FONT_FAMILY, 8),
            bg=tokens.get("bg_card", "#FFFFFF"),
            fg=tokens.get("text_muted", "#64748B"),
        )
        lbl_d.pack(anchor="w", padx=(22, 0))

        def _seleccionar(code=val_code):
            sel_var.set(code)
            _refrescar_estado()

        for w in (card, top_r, lbl_s, lbl_d):
            w.bind("<Button-1>", lambda _e, fn=_seleccionar: fn())
        rb.config(command=_refrescar_estado if "def" in "" else lambda: _refrescar_estado())

        if val_code == "BANCO" and len(cuentas_banco) > 1:
            cb_b = ttk.Combobox(card, textvariable=banco_sel_var, values=banco_labels, state="readonly", width=48)
            cb_b.pack(anchor="w", padx=(22, 0), pady=(4, 0))
            cb_b.bind("<<ComboboxSelected>>", lambda _e: (sel_var.set("BANCO"), _refrescar_estado()))

    # Referencia opcional (especialmente útil para Banco)
    ref_frame = tk.Frame(body, bg=tokens.get("bg_app", "#F8FAFC"))
    ref_frame.pack(fill="x", pady=(8, 4))
    tk.Label(
        ref_frame,
        text="Referencia / Comprobante (opcional):",
        font=(FONT_FAMILY, 9, "bold"),
        bg=tokens.get("bg_app", "#F8FAFC"),
        fg=tokens.get("text_main", "#0F172A"),
    ).pack(anchor="w")
    ref_var = tk.StringVar(value=referencia_default or "")
    tk.Entry(ref_frame, textvariable=ref_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 0))

    # Mensaje dinámico de validación y excepción administrativa (oculta salvo saldo insuficiente)
    lbl_alerta = tk.Label(
        body,
        text="Seleccione obligatoriamente una de las 3 fuentes para continuar.",
        font=(FONT_FAMILY, 9, "bold"),
        bg=tokens.get("bg_app", "#F8FAFC"),
        fg=tokens.get("info", "#0369A1"),
        wraplength=510,
        justify="left",
    )
    lbl_alerta.pack(anchor="w", pady=(6, 2))

    exc_frame = tk.Frame(body, bg="#FEF2F2", highlightbackground="#FECACA", highlightthickness=1, padx=10, pady=8)
    exc_var = tk.BooleanVar(value=False)
    exc_motivo_var = tk.StringVar(value="")

    tk.Checkbutton(
        exc_frame,
        text="Autorizar excepción administrativa por saldo insuficiente (quedará auditada)",
        variable=exc_var,
        font=(FONT_FAMILY, 8, "bold"),
        bg="#FEF2F2",
        fg="#991B1B",
        activebackground="#FEF2F2",
    ).pack(anchor="w")
    tk.Label(
        exc_frame,
        text="Motivo obligatorio de la excepción (mín. 5 caracteres):",
        font=(FONT_FAMILY, 8),
        bg="#FEF2F2",
        fg="#7F1D1D",
    ).pack(anchor="w", pady=(3, 1))
    tk.Entry(exc_frame, textvariable=exc_motivo_var, font=(FONT_FAMILY, 9)).pack(fill="x")

    def _refrescar_estado(*_args):
        cod, nom, _met, sal = _saldo_seleccionado()
        if not cod:
            lbl_alerta.config(
                text="Seleccione obligatoriamente una fuente de dinero antes de confirmar.",
                fg=tokens.get("info", "#0369A1"),
            )
            exc_frame.pack_forget()
            return
        if sal + 0.005 >= monto_req:
            restante = sal - monto_req
            lbl_alerta.config(
                text=f"✅ {nom}: Disponible ${sal:,.0f} COP → Quedará en ${restante:,.0f} COP.",
                fg=tokens.get("success", "#047857"),
            )
            exc_var.set(False)
            exc_frame.pack_forget()
        else:
            lbl_alerta.config(
                text=(
                    f"⛔ Saldo insuficiente en {nom}. "
                    f"Disponible: ${sal:,.0f} COP | Requerido: ${monto_req:,.0f} COP."
                ),
                fg=tokens.get("danger", "#DC2626"),
            )
            if permitir_excepcion_admin and es_admin:
                exc_frame.pack(fill="x", pady=(4, 0))
            else:
                exc_frame.pack_forget()

    def _confirmar():
        cod, nom, met, sal = _saldo_seleccionado()
        if not cod:
            messagebox.showwarning(
                "Fuente Obligatoria",
                "Debe seleccionar obligatoriamente de qué fondo sale el dinero (Caja física, Fondo de ganancias operativas o Banco / transferencia).",
                parent=dlg,
            )
            return
        es_insuf = (sal + 0.005 < monto_req)
        mot_exc = exc_motivo_var.get().strip()
        if es_insuf:
            if not (permitir_excepcion_admin and es_admin and exc_var.get()):
                mostrar_error(
                    "Dinero insuficiente",
                    f"El fondo seleccionado ({nom}) no tiene dinero suficiente para realizar este pago.\n\n"
                    f"• Disponible: ${sal:,.0f} COP\n"
                    f"• Requerido: ${monto_req:,.0f} COP",
                    instruccion="Selecciona otra fuente de dinero o revisa el saldo disponible.",
                    parent=dlg,
                    contexto="fondos.pago",
                )
                return
            if len(mot_exc) < 5:
                messagebox.showwarning(
                    "Motivo Obligatorio",
                    "Para autorizar una excepción por saldo insuficiente debe indicar un motivo detallado (mínimo 5 caracteres).",
                    parent=dlg,
                )
                return

        resultado["valor"] = {
            "origen_fondo": cod,
            "nombre_fondo": nom,
            "metodo_pago": met,
            "referencia": ref_var.get().strip(),
            "excepcion_saldo_negativo": bool(es_insuf and exc_var.get()),
            "motivo_excepcion": mot_exc if (es_insuf and exc_var.get()) else "",
        }
        dlg.destroy()

    def _cancelar():
        resultado["valor"] = None
        dlg.destroy()

    crear_boton(footer, "Cancelar", _cancelar, tipo="secondary").pack(side="right", padx=(8, 0))
    crear_boton(footer, "✅ Confirmar Origen y Pagar", _confirmar, tipo="success").pack(side="right")

    dlg.protocol("WM_DELETE_WINDOW", _cancelar)
    _refrescar_estado()
    dlg.wait_window()
    return resultado["valor"]


def abrir_modal_traslado_fondos(
    parent: tk.Misc,
    usuario: str = "Administrador",
    on_success: Optional[Callable[[Dict[str, Any]], None]] = None,
):
    """Ventana modal para trasladar dinero entre Caja física, Fondo de ganancias operativas y Banco."""
    saldos = obtener_saldos_fondos()
    fondos_list = saldos.get("fondos") or []
    mapa_f = {f"{f['nombre']} (Disp: ${float(f.get('saldo_actual', 0.0)):,.0f} COP)": f for f in fondos_list}
    labels_f = list(mapa_f.keys())
    if len(labels_f) < 2:
        messagebox.showerror("Fondos", "No se encontraron fondos disponibles para trasladar.", parent=parent)
        return

    dlg = tk.Toplevel(parent)
    dlg.title("⇄ Traslado entre Fondos")
    tokens = aplicar_tema(dlg)
    calcular_geometria_segura(dlg, 520, 440, min_w=460, min_h=400, modal_padre=parent)
    dlg.transient(parent)
    dlg.grab_set()

    footer = tk.Frame(dlg, bg=tokens.get("bg_surface", "#FFFFFF"), pady=12, padx=18)
    footer.pack(side="bottom", fill="x")
    tk.Frame(dlg, height=1, bg=tokens.get("border_main", "#CBD5E1")).pack(side="bottom", fill="x")

    body = tk.Frame(dlg, bg=tokens.get("bg_app", "#F8FAFC"), padx=18, pady=14)
    body.pack(fill="both", expand=True)

    tk.Label(
        body,
        text="⇄ Trasladar Dinero entre Fondos",
        font=(FONT_FAMILY, 12, "bold"),
        bg=tokens.get("bg_app", "#F8FAFC"),
        fg=tokens.get("text_main", "#0F172A"),
    ).pack(anchor="w")
    tk.Label(
        body,
        text="Un traslado mueve liquidez real entre fondos SIN crear ingresos ni gastos contables.",
        font=(FONT_FAMILY, 8),
        bg=tokens.get("bg_app", "#F8FAFC"),
        fg=tokens.get("text_muted", "#64748B"),
    ).pack(anchor="w", pady=(2, 10))

    tk.Label(body, text="Fondo de Origen (sale el dinero):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    orig_var = tk.StringVar(value=labels_f[0])
    ttk.Combobox(body, textvariable=orig_var, values=labels_f, state="readonly", width=55).pack(fill="x", pady=(2, 8))

    tk.Label(body, text="Fondo de Destino (entra el dinero):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    dest_var = tk.StringVar(value=labels_f[1])
    ttk.Combobox(body, textvariable=dest_var, values=labels_f, state="readonly", width=55).pack(fill="x", pady=(2, 8))

    tk.Label(body, text="Valor a trasladar (COP):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    e_monto = CurrencyEntry(body)
    e_monto.pack(fill="x", pady=(2, 8))

    tk.Label(body, text="Concepto / Motivo obligatorio:", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    mot_var = tk.StringVar(value="Traslado operativo entre fondos")
    tk.Entry(body, textvariable=mot_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 8))

    tk.Label(body, text="Referencia (opcional):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    ref_var = tk.StringVar(value="")
    tk.Entry(body, textvariable=ref_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 6))

    def _ejecutar():
        f_o = mapa_f.get(orig_var.get())
        f_d = mapa_f.get(dest_var.get())
        if not f_o or not f_d:
            return
        if f_o["codigo"] == f_d["codigo"]:
            messagebox.showwarning("Traslado Inválido", "El fondo de origen y destino deben ser diferentes.", parent=dlg)
            return
        monto_v = float(e_monto.get_value() or 0)
        if monto_v <= 0:
            messagebox.showwarning("Valor Inválido", "Ingrese un valor mayor a $0.", parent=dlg)
            return
        sal_o = float(f_o.get("saldo_actual", 0.0) or 0.0)
        if sal_o + 0.005 < monto_v:
            messagebox.showerror(
                "Saldo Insuficiente",
                f"No hay saldo suficiente en {f_o['nombre']}.\nDisponible: ${sal_o:,.0f} COP | Requerido: ${monto_v:,.0f} COP.",
                parent=dlg,
            )
            return
        mot = mot_var.get().strip()
        if len(mot) < 3:
            messagebox.showwarning("Motivo Requerido", "Ingrese un motivo o concepto para el traslado.", parent=dlg)
            return
        if not messagebox.askyesno(
            "Confirmar Traslado",
            f"¿Confirmar traslado de ${monto_v:,.0f} COP?\n\n"
            f"• Sale de: {f_o['nombre']}\n"
            f"• Entra a: {f_d['nombre']}\n"
            f"• Motivo: {mot}",
            parent=dlg,
        ):
            return
        try:
            res = trasladar_entre_fondos(
                fondo_origen=f_o["codigo"],
                fondo_destino=f_d["codigo"],
                monto=monto_v,
                concepto=mot,
                motivo=mot,
                referencia=ref_var.get().strip(),
                usuario=usuario,
            )
            messagebox.showinfo(
                "Traslado Registrado",
                f"✅ Traslado de ${monto_v:,.0f} COP registrado correctamente.\nReferencia: {res.get('referencia', '')}",
                parent=dlg,
            )
            dlg.destroy()
            if on_success:
                on_success(res)
        except Exception as exc:
            messagebox.showerror("Error en Traslado", str(exc), parent=dlg)

    crear_boton(footer, "Cancelar", dlg.destroy, tipo="secondary").pack(side="right", padx=(8, 0))
    crear_boton(footer, "✅ Confirmar Traslado", _ejecutar, tipo="success").pack(side="right")


def abrir_modal_asignar_fondo(
    parent: tk.Misc,
    usuario: str = "Administrador",
    on_success: Optional[Callable[[Dict[str, Any]], None]] = None,
):
    """Modal administrativo para asignar saldo inicial / aporte a un fondo o crear una cuenta bancaria."""
    saldos = obtener_saldos_fondos()
    fondos_list = saldos.get("fondos") or []
    mapa_f = {f"{f['nombre']} (Actual: ${float(f.get('saldo_actual', 0.0)):,.0f} COP)": f for f in fondos_list}
    labels_f = list(mapa_f.keys())

    dlg = tk.Toplevel(parent)
    dlg.title("➕ Asignar Fondos / Cuentas Bancarias")
    tokens = aplicar_tema(dlg)
    calcular_geometria_segura(dlg, 520, 440, min_w=460, min_h=390, modal_padre=parent)
    dlg.transient(parent)
    dlg.grab_set()

    nb = ttk.Notebook(dlg)
    nb.pack(fill="both", expand=True, padx=12, pady=10)

    # Pestaña 1: Asignar saldo explícito a un fondo
    tab1 = tk.Frame(nb, bg=tokens.get("bg_app", "#F8FAFC"), padx=14, pady=12)
    nb.add(tab1, text="💰 Asignar Dinero a Fondo")

    tk.Label(tab1, text="Fondo destino:", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    f_var = tk.StringVar(value=labels_f[1] if len(labels_f) > 1 else (labels_f[0] if labels_f else ""))
    ttk.Combobox(tab1, textvariable=f_var, values=labels_f, state="readonly", width=52).pack(fill="x", pady=(2, 8))

    tk.Label(tab1, text="Valor a asignar (COP):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    e_val = CurrencyEntry(tab1)
    e_val.pack(fill="x", pady=(2, 8))

    tk.Label(tab1, text="Motivo / Origen del dinero (obligatorio):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    m_var = tk.StringVar(value="Reserva inicial de fondo operativo")
    tk.Entry(tab1, textvariable=m_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 8))

    tk.Label(tab1, text="Referencia (opcional):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    r_var = tk.StringVar(value="")
    tk.Entry(tab1, textvariable=r_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 12))

    def _guardar_asig():
        f_obj = mapa_f.get(f_var.get())
        if not f_obj:
            return
        val = float(e_val.get_value() or 0)
        mot = m_var.get().strip()
        if val <= 0 or len(mot) < 3:
            messagebox.showwarning("Datos Incompletos", "Ingrese un valor mayor a $0 y un motivo válido.", parent=dlg)
            return
        try:
            res = asignar_fondos(f_obj["codigo"], val, mot, referencia=r_var.get().strip(), usuario=usuario)
            messagebox.showinfo("Asignación Exitosa", f"✅ Se asignaron ${val:,.0f} COP a {f_obj['nombre']}.", parent=dlg)
            dlg.destroy()
            if on_success:
                on_success(res)
        except Exception as exc:
            messagebox.showerror("Error", str(exc), parent=dlg)

    crear_boton(tab1, "✅ Guardar Asignación", _guardar_asig, tipo="success").pack(anchor="e", pady=(6, 0))

    # Pestaña 2: Nueva Cuenta Bancaria
    tab2 = tk.Frame(nb, bg=tokens.get("bg_app", "#F8FAFC"), padx=14, pady=12)
    nb.add(tab2, text="🏦 Nueva Cuenta Bancaria")

    tk.Label(tab2, text="Nombre de la cuenta (ej. Bancolombia Ahorros / Nequi):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    nb_var = tk.StringVar(value="")
    tk.Entry(tab2, textvariable=nb_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 8))

    tk.Label(tab2, text="Entidad bancaria:", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    ent_var = tk.StringVar(value="")
    tk.Entry(tab2, textvariable=ent_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 8))

    tk.Label(tab2, text="Número de cuenta (opcional):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    num_var = tk.StringVar(value="")
    tk.Entry(tab2, textvariable=num_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 8))

    tk.Label(tab2, text="Saldo inicial (COP):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    e_si = CurrencyEntry(tab2)
    e_si.pack(fill="x", pady=(2, 12))

    def _crear_banco():
        nom = nb_var.get().strip()
        if len(nom) < 2:
            messagebox.showwarning("Nombre Requerido", "Ingrese el nombre de la cuenta bancaria.", parent=dlg)
            return
        try:
            res = crear_cuenta_bancaria(nom, ent_var.get().strip(), num_var.get().strip(), float(e_si.get_value() or 0))
            messagebox.showinfo("Cuenta Creada", f"✅ Cuenta bancaria '{nom}' creada correctamente.", parent=dlg)
            dlg.destroy()
            if on_success:
                on_success(res)
        except Exception as exc:
            messagebox.showerror("Error", str(exc), parent=dlg)

    crear_boton(tab2, "✅ Crear Cuenta Bancaria", _crear_banco, tipo="primary").pack(anchor="e", pady=(6, 0))
