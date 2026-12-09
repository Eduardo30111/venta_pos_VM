"""
Ventanas modales reutilizables de Control de Fondos y Selección de Origen del Dinero (VmPOS v4.1.7).
Conserva exactamente la identidad visual, tokens de color y tipografía nativa de macOS y Windows.
"""
import tkinter as tk
from tkinter import ttk
import uuid
from datetime import datetime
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
        liquidar_al_dueno,
        crear_cuenta_bancaria,
        obtener_conciliacion_fondos,
        aplicar_correccion_conciliacion,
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
        liquidar_al_dueno,
        crear_cuenta_bancaria,
        obtener_conciliacion_fondos,
        aplicar_correccion_conciliacion,
        nombre_legible_fondo,
    )


_DIALOGOS_FONDOS: Dict[str, Any] = {}


def _traer_dialogo_existente(clave: str) -> bool:
    win = _DIALOGOS_FONDOS.get(clave)
    if win is not None:
        try:
            if win.winfo_exists():
                win.lift()
                win.focus_force()
                return True
        except Exception:
            pass
        _DIALOGOS_FONDOS.pop(clave, None)
    return False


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
    try:
        saldos = obtener_saldos_fondos() or {}
    except Exception:
        saldos = {}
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
    try:
        dlg.transient(parent)
    except Exception:
        pass
    try:
        dlg.lift()
        dlg.focus_force()
    except Exception:
        pass
    try:
        dlg.grab_set()
    except Exception:
        pass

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
    try:
        dlg.wait_window()
    finally:
        if parent is not None:
            try:
                if parent.winfo_exists():
                    parent.lift()
                    parent.grab_set()
            except Exception:
                pass
    return resultado["valor"]


def abrir_modal_traslado_fondos(
    parent: tk.Misc,
    usuario: str = "Administrador",
    on_success: Optional[Callable[[Dict[str, Any]], None]] = None,
):
    """Ventana modal para trasladar dinero entre Caja física, Fondo de ganancias operativas y Banco."""
    if _traer_dialogo_existente("traslado"):
        return

    saldos = obtener_saldos_fondos()
    fondos_list = saldos.get("fondos") or []
    mapa_f = {f"{f['nombre']} (Disp: ${float(f.get('saldo_actual', 0.0)):,.0f} COP)": f for f in fondos_list}
    labels_f = list(mapa_f.keys())
    if len(labels_f) < 2:
        messagebox.showerror("Fondos", "No se encontraron fondos disponibles para trasladar.", parent=parent)
        return

    dlg = tk.Toplevel(parent)
    _DIALOGOS_FONDOS["traslado"] = dlg
    dlg.title("⇄ Traslado entre Fondos")
    tokens = aplicar_tema(dlg)
    calcular_geometria_segura(dlg, 540, 480, min_w=480, min_h=430, modal_padre=parent)
    dlg.transient(parent)
    dlg.grab_set()

    idem_op = f"TR-FND-{uuid.uuid4().hex[:12].upper()}"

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
        text="Descuenta del fondo de origen y acredita el mismo importe en el destino sin crear dinero nuevo.",
        font=(FONT_FAMILY, 8),
        bg=tokens.get("bg_app", "#F8FAFC"),
        fg=tokens.get("text_muted", "#64748B"),
    ).pack(anchor="w", pady=(2, 10))

    tk.Label(body, text="Fondo de Origen (sale el dinero):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    orig_var = tk.StringVar(value=labels_f[0])
    cb_o = ttk.Combobox(body, textvariable=orig_var, values=labels_f, state="readonly", width=55)
    cb_o.pack(fill="x", pady=(2, 8))

    tk.Label(body, text="Fondo de Destino (entra el dinero):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    dest_var = tk.StringVar(value=labels_f[1])
    cb_d = ttk.Combobox(body, textvariable=dest_var, values=labels_f, state="readonly", width=55)
    cb_d.pack(fill="x", pady=(2, 8))

    lbl_prev = tk.Label(body, text="", font=(FONT_FAMILY, 8, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("info", "#0369A1"), justify="left", wraplength=480)

    def _refrescar_prev(*_a):
        f_o = mapa_f.get(orig_var.get())
        f_d = mapa_f.get(dest_var.get())
        try:
            mv = float(e_monto.get_value() or 0)
        except Exception:
            mv = 0.0
        if f_o and f_d:
            so = float(f_o.get("saldo_actual", 0.0) or 0.0)
            sd = float(f_d.get("saldo_actual", 0.0) or 0.0)
            lbl_prev.config(
                text=f"{f_o['nombre']}: ${so:,.0f} → ${(so - mv):,.0f}   |   {f_d['nombre']}: ${sd:,.0f} → ${(sd + mv):,.0f}",
                fg=tokens.get("danger", "#DC2626") if (mv > so + 0.005 or f_o["codigo"] == f_d["codigo"]) else tokens.get("success", "#047857"),
            )

    tk.Label(body, text="Valor a trasladar (COP):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    e_monto = CurrencyEntry(body, on_change=lambda _v: _refrescar_prev())
    e_monto.pack(fill="x", pady=(2, 6))
    lbl_prev.pack(anchor="w", pady=(0, 6))

    cb_o.bind("<<ComboboxSelected>>", _refrescar_prev)
    cb_d.bind("<<ComboboxSelected>>", _refrescar_prev)

    tk.Label(body, text="Concepto / Motivo obligatorio:", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    mot_var = tk.StringVar(value="Traslado operativo entre fondos")
    tk.Entry(body, textvariable=mot_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 8))

    tk.Label(body, text="Referencia (opcional):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    ref_var = tk.StringVar(value="")
    tk.Entry(body, textvariable=ref_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 6))

    def _cerrar():
        _DIALOGOS_FONDOS.pop("traslado", None)
        dlg.destroy()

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
            f"• Sale de: {f_o['nombre']} (Nuevo saldo: ${(sal_o - monto_v):,.0f} COP)\n"
            f"• Entra a: {f_d['nombre']} (Nuevo saldo: ${(float(f_d.get('saldo_actual', 0.0)) + monto_v):,.0f} COP)\n"
            f"• Motivo: {mot}",
            parent=dlg,
        ):
            return
        btn_ok.config(state="disabled")
        try:
            res = trasladar_entre_fondos(
                fondo_origen=f_o["codigo"],
                fondo_destino=f_d["codigo"],
                monto=monto_v,
                concepto=mot,
                motivo=mot,
                referencia=ref_var.get().strip(),
                usuario=usuario,
                idempotency_key=idem_op,
            )
            messagebox.showinfo(
                "Traslado Registrado",
                f"✅ Traslado de ${monto_v:,.0f} COP registrado correctamente.\n"
                f"• Origen ({f_o['nombre']}): ${float(res.get('saldo_origen_anterior', sal_o)):,.0f} → ${float(res.get('saldo_origen_posterior', sal_o - monto_v)):,.0f} COP\n"
                f"• Destino ({f_d['nombre']}): ${float(res.get('saldo_destino_anterior', f_d.get('saldo_actual', 0.0))):,.0f} → ${float(res.get('saldo_destino_posterior', 0.0)):,.0f} COP\n"
                f"Referencia: {res.get('referencia', '')}",
                parent=dlg,
            )
            _cerrar()
            if on_success:
                on_success(res)
        except Exception as exc:
            btn_ok.config(state="normal")
            messagebox.showerror("Error en Traslado", str(exc), parent=dlg)

    dlg.protocol("WM_DELETE_WINDOW", _cerrar)
    crear_boton(footer, "Cancelar", _cerrar, tipo="secondary").pack(side="right", padx=(8, 0))
    btn_ok = crear_boton(footer, "✅ Confirmar Traslado", _ejecutar, tipo="success")
    btn_ok.pack(side="right")
    _refrescar_prev()


def abrir_modal_asignar_fondo(
    parent: tk.Misc,
    usuario: str = "Administrador",
    on_success: Optional[Callable[[Dict[str, Any]], None]] = None,
):
    """
    Modal administrativo para asignar dinero DESDE una cuenta origen HACIA una cuenta destino
    (sin duplicar saldos) o crear una nueva cuenta bancaria.
    """
    if _traer_dialogo_existente("asignar"):
        return

    saldos = obtener_saldos_fondos()
    fondos_list = saldos.get("fondos") or []
    mapa_f = {f"{f['nombre']} (Disp: ${float(f.get('saldo_actual', 0.0)):,.0f} COP)": f for f in fondos_list}
    labels_f = list(mapa_f.keys())

    dlg = tk.Toplevel(parent)
    _DIALOGOS_FONDOS["asignar"] = dlg
    dlg.title("➕ Asignar Fondos (Origen → Destino) / Cuentas Bancarias")
    tokens = aplicar_tema(dlg)
    calcular_geometria_segura(dlg, 560, 520, min_w=500, min_h=460, modal_padre=parent)
    dlg.transient(parent)
    dlg.grab_set()

    idem_asig = f"ASIG-FND-{uuid.uuid4().hex[:12].upper()}"

    def _cerrar():
        _DIALOGOS_FONDOS.pop("asignar", None)
        dlg.destroy()

    dlg.protocol("WM_DELETE_WINDOW", _cerrar)

    nb = ttk.Notebook(dlg)
    nb.pack(fill="both", expand=True, padx=12, pady=10)

    # Pestaña 1: Asignar dinero entre fondos (SIEMPRE origen -> destino)
    tab1 = tk.Frame(nb, bg=tokens.get("bg_app", "#F8FAFC"), padx=14, pady=12)
    nb.add(tab1, text="💰 Asignar entre Fondos")

    tk.Label(
        tab1,
        text="Toda asignación descuenta el valor de la cuenta de origen antes de acreditarlo en el destino.",
        font=(FONT_FAMILY, 8, "italic"),
        bg=tokens.get("bg_app", "#F8FAFC"),
        fg=tokens.get("text_muted", "#64748B"),
        wraplength=500,
        justify="left",
    ).pack(anchor="w", pady=(0, 8))

    idx_orig_def = 0
    for idx_i, f_i in enumerate(fondos_list):
        if float(f_i.get("saldo_actual", 0.0) or 0.0) > 0:
            idx_orig_def = idx_i
            break
    idx_dest_def = 1 if len(labels_f) > 1 and idx_orig_def != 1 else 0

    tk.Label(tab1, text="Cuenta de origen (de dónde sale el dinero):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    orig_var = tk.StringVar(value=labels_f[idx_orig_def] if labels_f else "")
    cb_orig = ttk.Combobox(tab1, textvariable=orig_var, values=labels_f, state="readonly", width=54)
    cb_orig.pack(fill="x", pady=(2, 8))

    tk.Label(tab1, text="Cuenta de destino (a dónde se asigna):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    dest_var = tk.StringVar(value=labels_f[idx_dest_def] if labels_f else "")
    cb_dest = ttk.Combobox(tab1, textvariable=dest_var, values=labels_f, state="readonly", width=54)
    cb_dest.pack(fill="x", pady=(2, 8))

    lbl_prev_asig = tk.Label(tab1, text="", font=(FONT_FAMILY, 8, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("info", "#0369A1"), wraplength=500, justify="left")

    def _refrescar_asig(*_a):
        f_o = mapa_f.get(orig_var.get())
        f_d = mapa_f.get(dest_var.get())
        try:
            mv = float(e_val.get_value() or 0)
        except Exception:
            mv = 0.0
        if f_o and f_d:
            so = float(f_o.get("saldo_actual", 0.0) or 0.0)
            sd = float(f_d.get("saldo_actual", 0.0) or 0.0)
            tot = float(saldos.get("total_fondos_disponibles", 0.0) or 0.0)
            lbl_prev_asig.config(
                text=(
                    f"• Sale de {f_o['nombre']}: ${so:,.0f} → ${(so - mv):,.0f} COP\n"
                    f"• Entra a {f_d['nombre']}: ${sd:,.0f} → ${(sd + mv):,.0f} COP   |   Total negocio: ${tot:,.0f} COP (invariante)"
                ),
                fg=tokens.get("danger", "#DC2626") if (mv > so + 0.005 or f_o["codigo"] == f_d["codigo"]) else tokens.get("success", "#047857"),
            )

    tk.Label(tab1, text="Valor a asignar (COP):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    e_val = CurrencyEntry(tab1, on_change=lambda _v: _refrescar_asig())
    e_val.pack(fill="x", pady=(2, 6))
    lbl_prev_asig.pack(anchor="w", pady=(0, 8))

    cb_orig.bind("<<ComboboxSelected>>", _refrescar_asig)
    cb_dest.bind("<<ComboboxSelected>>", _refrescar_asig)

    tk.Label(tab1, text="Concepto / Motivo obligatorio:", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    m_var = tk.StringVar(value="Asignación operativa desde caja")
    tk.Entry(tab1, textvariable=m_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 8))

    tk.Label(tab1, text="Referencia (opcional):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    r_var = tk.StringVar(value="")
    tk.Entry(tab1, textvariable=r_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 10))

    def _guardar_asig():
        f_o = mapa_f.get(orig_var.get())
        f_d = mapa_f.get(dest_var.get())
        if not f_o or not f_d:
            return
        if f_o["codigo"] == f_d["codigo"]:
            messagebox.showwarning("Operación Inválida", "La cuenta de origen y la cuenta de destino deben ser diferentes.", parent=dlg)
            return
        val = float(e_val.get_value() or 0)
        mot = m_var.get().strip()
        if val <= 0:
            messagebox.showwarning("Valor Inválido", "Ingrese un valor mayor a $0.", parent=dlg)
            return
        sal_o = float(f_o.get("saldo_actual", 0.0) or 0.0)
        if sal_o + 0.005 < val:
            messagebox.showerror(
                "Dinero Insuficiente en Origen",
                f"No hay dinero suficiente en {f_o['nombre']}.\n"
                f"• Disponible en origen: ${sal_o:,.0f} COP\n"
                f"• Solicitado: ${val:,.0f} COP",
                parent=dlg,
            )
            return
        if len(mot) < 3:
            messagebox.showwarning("Motivo Requerido", "Ingrese un concepto o motivo válido (mínimo 3 caracteres).", parent=dlg)
            return
        if not messagebox.askyesno(
            "Confirmar Asignación",
            f"¿Confirmar asignación de ${val:,.0f} COP?\n\n"
            f"• Sale de: {f_o['nombre']} (${sal_o:,.0f} → ${(sal_o - val):,.0f} COP)\n"
            f"• Entra a: {f_d['nombre']} (${float(f_d.get('saldo_actual', 0.0)):,.0f} → ${(float(f_d.get('saldo_actual', 0.0)) + val):,.0f} COP)\n"
            f"• Motivo: {mot}",
            parent=dlg,
        ):
            return

        btn_guardar_asig.config(state="disabled")
        try:
            res = asignar_fondos(
                fondo_origen=f_o["codigo"],
                fondo_destino=f_d["codigo"],
                monto=val,
                motivo=mot,
                referencia=r_var.get().strip(),
                usuario=usuario,
                idempotency_key=idem_asig,
            )
            messagebox.showinfo(
                "Asignación Exitosa",
                f"✅ Se asignaron ${val:,.0f} COP correctamente sin duplicar saldos.\n"
                f"• Origen ({f_o['nombre']}): ${float(res.get('saldo_origen_posterior', sal_o - val)):,.0f} COP\n"
                f"• Destino ({f_d['nombre']}): ${float(res.get('saldo_destino_posterior', 0.0)):,.0f} COP\n"
                f"• Referencia: {res.get('referencia', '')}",
                parent=dlg,
            )
            _cerrar()
            if on_success:
                on_success(res)
        except Exception as exc:
            btn_guardar_asig.config(state="normal")
            messagebox.showerror("Error en Asignación", str(exc), parent=dlg)

    btn_guardar_asig = crear_boton(tab1, "✅ Confirmar Asignación", _guardar_asig, tipo="success")
    btn_guardar_asig.pack(anchor="e", pady=(4, 0))
    _refrescar_asig()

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

    tk.Label(tab2, text="Saldo inicial a trasladar a la nueva cuenta (COP):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    e_si = CurrencyEntry(tab2)
    e_si.pack(fill="x", pady=(2, 8))

    tk.Label(tab2, text="Origen del saldo inicial (si es > $0):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    ext_lbl = "Saldo externo preexistente en el banco (Capital externo)"
    opc_banco_ini = labels_f + [ext_lbl]
    orig_banco_var = tk.StringVar(value=labels_f[0] if labels_f else ext_lbl)
    ttk.Combobox(tab2, textvariable=orig_banco_var, values=opc_banco_ini, state="readonly", width=54).pack(fill="x", pady=(2, 12))

    def _crear_banco():
        nom = nb_var.get().strip()
        if len(nom) < 2:
            messagebox.showwarning("Nombre Requerido", "Ingrese el nombre de la cuenta bancaria.", parent=dlg)
            return
        si_v = float(e_si.get_value() or 0)
        sel_b = orig_banco_var.get()
        f_orig_b = None
        es_ext = False
        if si_v > 0:
            if sel_b == ext_lbl:
                es_ext = True
            else:
                obj_b = mapa_f.get(sel_b)
                if obj_b:
                    f_orig_b = obj_b["codigo"]
        btn_crear_b.config(state="disabled")
        try:
            res = crear_cuenta_bancaria(
                nom,
                ent_var.get().strip(),
                num_var.get().strip(),
                si_v,
                fondo_origen=f_orig_b,
                origen_externo=es_ext,
            )
            messagebox.showinfo("Cuenta Creada", f"✅ Cuenta bancaria '{nom}' creada correctamente.", parent=dlg)
            _cerrar()
            if on_success:
                on_success(res)
        except Exception as exc:
            btn_crear_b.config(state="normal")
            messagebox.showerror("Error", str(exc), parent=dlg)

    btn_crear_b = crear_boton(tab2, "✅ Crear Cuenta Bancaria", _crear_banco, tipo="primary")
    btn_crear_b.pack(anchor="e", pady=(6, 0))


def abrir_modal_liquidar_dueno(
    parent: tk.Misc,
    fondo_inicial: str = FONDO_GANANCIAS,
    usuario: str = "Administrador",
    on_success: Optional[Callable[[Dict[str, Any]], None]] = None,
):
    """
    Modal de LIQUIDACIÓN AL DUEÑO desde Fondo de Ganancias Operativas, Caja física o Bancos.
    Descuenta del fondo seleccionado y reduce el total disponible del negocio (salida definitiva
    al propietario), conservando el registro histórico fuera de los gastos operativos del P&G.
    """
    if _traer_dialogo_existente("liquidar_dueno"):
        return

    saldos = obtener_saldos_fondos()
    fondos_list = saldos.get("fondos") or []
    mapa_f = {f"{f['nombre']} (Disp: ${float(f.get('saldo_actual', 0.0)):,.0f} COP)": f for f in fondos_list}
    labels_f = list(mapa_f.keys())
    if not labels_f:
        messagebox.showerror("Fondos", "No se encontraron fuentes de dinero disponibles.", parent=parent)
        return

    cod_ini = str(fondo_inicial or FONDO_GANANCIAS).strip().upper()
    lbl_ini = next((lbl for lbl, obj in mapa_f.items() if obj.get("codigo") == cod_ini), labels_f[0])

    dlg = tk.Toplevel(parent)
    _DIALOGOS_FONDOS["liquidar_dueno"] = dlg
    dlg.title("💸 Liquidación Definitiva al Dueño")
    tokens = aplicar_tema(dlg)
    calcular_geometria_segura(dlg, 560, 560, min_w=500, min_h=500, modal_padre=parent)
    dlg.transient(parent)
    dlg.grab_set()

    idem_op = f"LIQ-D-{uuid.uuid4().hex[:12].upper()}"
    ahora_txt = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _cerrar():
        _DIALOGOS_FONDOS.pop("liquidar_dueno", None)
        dlg.destroy()

    dlg.protocol("WM_DELETE_WINDOW", _cerrar)

    footer = tk.Frame(dlg, bg=tokens.get("bg_surface", "#FFFFFF"), pady=12, padx=18)
    footer.pack(side="bottom", fill="x")
    tk.Frame(dlg, height=1, bg=tokens.get("border_main", "#CBD5E1")).pack(side="bottom", fill="x")

    body = tk.Frame(dlg, bg=tokens.get("bg_app", "#F8FAFC"), padx=18, pady=14)
    body.pack(fill="both", expand=True)

    tk.Label(
        body,
        text="💸 Liquidar Dinero al Dueño",
        font=(FONT_FAMILY, 13, "bold"),
        bg=tokens.get("bg_app", "#F8FAFC"),
        fg="#6D28D9",
    ).pack(anchor="w")
    tk.Label(
        body,
        text="Entrega definitiva al propietario: sale del dinero disponible del negocio sin distorsionar gastos operativos.",
        font=(FONT_FAMILY, 8),
        bg=tokens.get("bg_app", "#F8FAFC"),
        fg=tokens.get("text_muted", "#64748B"),
        wraplength=500,
        justify="left",
    ).pack(anchor="w", pady=(2, 10))

    meta_box = tk.Frame(body, bg=tokens.get("bg_card", "#FFFFFF"), highlightbackground=tokens.get("border_main", "#CBD5E1"), highlightthickness=1, padx=10, pady=6)
    meta_box.pack(fill="x", pady=(0, 10))
    tk.Label(
        meta_box,
        text=f"📅 Fecha/Hora: {ahora_txt}   |   👤 Usuario: {usuario}   |   🎯 Destinatario: Dueño",
        font=(FONT_FAMILY, 8, "bold"),
        bg=tokens.get("bg_card", "#FFFFFF"),
        fg=tokens.get("text_main", "#0F172A"),
    ).pack(anchor="w")

    tk.Label(body, text="Origen del dinero (¿de dónde sale la liquidación?):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    orig_var = tk.StringVar(value=lbl_ini)
    cb_orig = ttk.Combobox(body, textvariable=orig_var, values=labels_f, state="readonly", width=55)
    cb_orig.pack(fill="x", pady=(2, 8))

    lbl_prev_liq = tk.Label(body, text="", font=(FONT_FAMILY, 8, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), wraplength=500, justify="left")

    def _refrescar_liq(*_a):
        f_o = mapa_f.get(orig_var.get())
        try:
            mv = float(e_monto.get_value() or 0)
        except Exception:
            mv = 0.0
        if f_o:
            so = float(f_o.get("saldo_actual", 0.0) or 0.0)
            tot = float(saldos.get("total_fondos_disponibles", 0.0) or 0.0)
            if mv > so + 0.005:
                lbl_prev_liq.config(
                    text=f"⛔ Saldo insuficiente en {f_o['nombre']}. Disponible: ${so:,.0f} COP | Solicitado: ${mv:,.0f} COP.",
                    fg=tokens.get("danger", "#DC2626"),
                )
            else:
                lbl_prev_liq.config(
                    text=(
                        f"• {f_o['nombre']}: ${so:,.0f} → ${(so - mv):,.0f} COP (los demás fondos NO cambian)\n"
                        f"• Total disponible del negocio: ${tot:,.0f} → ${(tot - mv):,.0f} COP"
                    ),
                    fg=tokens.get("success", "#047857"),
                )

    tk.Label(body, text="Valor a liquidar al dueño (COP):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    e_monto = CurrencyEntry(body, on_change=lambda _v: _refrescar_liq())
    e_monto.pack(fill="x", pady=(2, 6))
    lbl_prev_liq.pack(anchor="w", pady=(0, 8))
    cb_orig.bind("<<ComboboxSelected>>", _refrescar_liq)

    tk.Label(body, text="Destinatario:", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    dest_var = tk.StringVar(value="Dueño / Propietario")
    tk.Entry(body, textvariable=dest_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 8))

    tk.Label(body, text="Concepto / Descripción obligatoria:", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    conc_var = tk.StringVar(value="Entrega de utilidades al dueño")
    tk.Entry(body, textvariable=conc_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 8))

    tk.Label(body, text="Referencia / Comprobante (opcional):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    ref_var = tk.StringVar(value="")
    tk.Entry(body, textvariable=ref_var, font=(FONT_FAMILY, 9)).pack(fill="x", pady=(2, 6))

    def _ejecutar_liq():
        f_o = mapa_f.get(orig_var.get())
        if not f_o:
            return
        monto_v = float(e_monto.get_value() or 0)
        if monto_v <= 0:
            messagebox.showwarning("Valor Inválido", "Ingrese un valor a liquidar mayor a $0.", parent=dlg)
            return
        sal_o = float(f_o.get("saldo_actual", 0.0) or 0.0)
        if sal_o + 0.005 < monto_v:
            messagebox.showerror(
                "Saldo Insuficiente",
                f"No hay dinero suficiente en {f_o['nombre']}.\nDisponible: ${sal_o:,.0f} COP | Solicitado: ${monto_v:,.0f} COP.",
                parent=dlg,
            )
            return
        conc = conc_var.get().strip()
        if len(conc) < 3:
            messagebox.showwarning("Concepto Requerido", "Ingrese un concepto o descripción para la liquidación.", parent=dlg)
            return
        dest_txt = dest_var.get().strip() or "Dueño"
        tot = float(saldos.get("total_fondos_disponibles", 0.0) or 0.0)
        if not messagebox.askyesno(
            "Confirmar Liquidación al Dueño",
            f"¿Confirmar entrega definitiva de ${monto_v:,.0f} COP?\n\n"
            f"• Sale de: {f_o['nombre']} (${sal_o:,.0f} → ${(sal_o - monto_v):,.0f} COP)\n"
            f"• Destinatario: {dest_txt}\n"
            f"• Nuevo total disponible del negocio: ${(tot - monto_v):,.0f} COP\n"
            f"• Concepto: {conc}\n\n"
            "El dinero saldrá del saldo disponible y quedará auditado en los informes históricos.",
            parent=dlg,
        ):
            return

        btn_liq.config(state="disabled")
        try:
            res = liquidar_al_dueno(
                origen_fondo=f_o["codigo"],
                monto=monto_v,
                concepto=conc,
                destinatario=dest_txt,
                motivo=conc,
                referencia=ref_var.get().strip(),
                usuario=usuario,
                idempotency_key=idem_op,
            )
            messagebox.showinfo(
                "Liquidación Registrada",
                f"✅ Liquidación al dueño por ${monto_v:,.0f} COP registrada correctamente.\n"
                f"• Fondo descontado: {f_o['nombre']} (Saldo nuevo: ${float(res.get('saldo_posterior', sal_o - monto_v)):,.0f} COP)\n"
                f"• Referencia: {res.get('referencia', '')}",
                parent=dlg,
            )
            _cerrar()
            if on_success:
                on_success(res)
        except Exception as exc:
            btn_liq.config(state="normal")
            messagebox.showerror("Error en Liquidación", str(exc), parent=dlg)

    crear_boton(footer, "Cancelar", _cerrar, tipo="secondary").pack(side="right", padx=(8, 0))
    btn_liq = crear_boton(footer, "💸 Confirmar Liquidación", _ejecutar_liq, tipo="primary")
    btn_liq.pack(side="right")
    _refrescar_liq()


def abrir_modal_conciliacion_fondos(
    parent: tk.Misc,
    usuario: str = "Administrador",
    on_success: Optional[Callable[[Dict[str, Any]], None]] = None,
):
    """Herramienta segura de auditoría y conciliación de fondos (solo lectura + ajuste auditado con respaldo)."""
    if _traer_dialogo_existente("conciliacion_fondos"):
        return

    try:
        rep = obtener_conciliacion_fondos()
    except Exception as exc:
        messagebox.showerror("Conciliación de Fondos", str(exc), parent=parent)
        return

    dlg = tk.Toplevel(parent)
    _DIALOGOS_FONDOS["conciliacion_fondos"] = dlg
    dlg.title("🔎 Auditoría y Conciliación de Fondos Contables")
    tokens = aplicar_tema(dlg)
    calcular_geometria_segura(dlg, 780, 620, min_w=700, min_h=540, modal_padre=parent)
    dlg.transient(parent)
    dlg.grab_set()

    def _cerrar():
        _DIALOGOS_FONDOS.pop("conciliacion_fondos", None)
        dlg.destroy()

    dlg.protocol("WM_DELETE_WINDOW", _cerrar)

    footer = tk.Frame(dlg, bg=tokens.get("bg_surface", "#FFFFFF"), pady=10, padx=16)
    footer.pack(side="bottom", fill="x")
    crear_boton(footer, "Cerrar", _cerrar, tipo="secondary").pack(side="right")

    body = tk.Frame(dlg, bg=tokens.get("bg_app", "#F8FAFC"), padx=16, pady=12)
    body.pack(fill="both", expand=True)

    est_g = rep.get("estado_general", "CONCILIADO")
    anoms = rep.get("anomalias") or []
    ro = rep.get("resumen_origenes") or {}

    color_est = "#047857" if est_g == "CONCILIADO" else "#B45309"
    tk.Label(
        body,
        text=f"Estado de Conciliación: {est_g}  |  Hallazgos detectados: {len(anoms)}",
        font=(FONT_FAMILY, 11, "bold"),
        bg=tokens.get("bg_app", "#F8FAFC"),
        fg=color_est,
    ).pack(anchor="w")

    tk.Label(
        body,
        text=(
            f"Ventas recaudadas: ${float(ro.get('ventas_recaudadas', 0)):,.0f}   |   "
            f"Traslados: ${float(ro.get('traslados_internos_movilizados', 0)):,.0f}   |   "
            f"Asignaciones: ${float(ro.get('asignaciones_internas_movilizadas', 0)):,.0f}   |   "
            f"Liquidado al dueño: ${float(ro.get('liquidaciones_dueno_neto', 0)):,.0f}"
        ),
        font=(FONT_FAMILY, 8),
        bg=tokens.get("bg_app", "#F8FAFC"),
        fg=tokens.get("text_muted", "#64748B"),
    ).pack(anchor="w", pady=(2, 8))

    # Tabla comparativa por fondo
    cols_c = ("Fondo", "Saldo Actual", "Saldo Reconstruido", "Diferencia", "Estado")
    t_comp = ttk.Treeview(body, columns=cols_c, show="headings", height=4)
    for c in cols_c:
        t_comp.heading(c, text=c)
        t_comp.column(c, width=140, anchor="e" if c not in ("Fondo", "Estado") else "w")
    t_comp.pack(fill="x", pady=(0, 8))
    for item in rep.get("comparativo_fondos") or []:
        t_comp.insert(
            "",
            "end",
            values=(
                item.get("nombre"),
                f"${float(item.get('saldo_actual', 0)):,.0f}",
                f"${float(item.get('saldo_segun_movimientos', 0)):,.0f}",
                f"${float(item.get('diferencia', 0)):,.0f}",
                "✅ OK" if item.get("conciliado") else "⚠ DESCUADRE",
            ),
        )

    tk.Label(body, text="Anomalías o Asignaciones sin Origen Detectadas (para revisión administrativa):", font=(FONT_FAMILY, 9, "bold"), bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A")).pack(anchor="w")
    cols_a = ("Tipo", "Severidad", "Fondo", "Monto", "Referencia", "Descripción")
    t_an = ttk.Treeview(body, columns=cols_a, show="headings", height=5)
    for c, w in zip(cols_a, [130, 80, 110, 90, 120, 260]):
        t_an.heading(c, text=c)
        t_an.column(c, width=w, anchor="e" if c == "Monto" else "w")
    t_an.pack(fill="both", expand=True, pady=(2, 8))
    for a in anoms:
        t_an.insert(
            "",
            "end",
            values=(
                a.get("tipo"),
                a.get("severidad"),
                a.get("fondo_codigo"),
                f"${float(a.get('monto', 0)):,.0f}",
                a.get("referencia", ""),
                a.get("descripcion", ""),
            ),
        )

    # Panel controlado de corrección manual auditada (requiere evidencia y genera backup)
    aj_frame = tk.LabelFrame(body, text="Ajuste Manual de Conciliación (Respaldo Automático + Evidencia Obligatoria)", bg=tokens.get("bg_app", "#F8FAFC"), fg=tokens.get("text_main", "#0F172A"), padx=10, pady=8)
    aj_frame.pack(fill="x")

    fondos_list = (rep.get("saldos_actuales") or {}).get("fondos") or []
    cod_list = [f["codigo"] for f in fondos_list] or [FONDO_CAJA, FONDO_GANANCIAS, FONDO_BANCO]

    r1 = tk.Frame(aj_frame, bg=tokens.get("bg_app", "#F8FAFC"))
    r1.pack(fill="x", pady=(0, 4))
    tk.Label(r1, text="Fondo:", bg=tokens.get("bg_app", "#F8FAFC")).pack(side="left")
    aj_f_var = tk.StringVar(value=cod_list[0])
    ttk.Combobox(r1, textvariable=aj_f_var, values=cod_list, state="readonly", width=22).pack(side="left", padx=(4, 10))
    tk.Label(r1, text="Acción:", bg=tokens.get("bg_app", "#F8FAFC")).pack(side="left")
    aj_dir_var = tk.StringVar(value="SALIDA")
    ttk.Combobox(r1, textvariable=aj_dir_var, values=["SALIDA", "ENTRADA"], state="readonly", width=10).pack(side="left", padx=(4, 10))
    tk.Label(r1, text="Valor:", bg=tokens.get("bg_app", "#F8FAFC")).pack(side="left")
    e_aj_m = CurrencyEntry(r1, width=14)
    e_aj_m.pack(side="left", padx=4)

    r2 = tk.Frame(aj_frame, bg=tokens.get("bg_app", "#F8FAFC"))
    r2.pack(fill="x")
    tk.Label(r2, text="Evidencia/Ref:", bg=tokens.get("bg_app", "#F8FAFC")).pack(side="left")
    ev_var = tk.StringVar(value="")
    tk.Entry(r2, textvariable=ev_var, width=18).pack(side="left", padx=(4, 10))
    tk.Label(r2, text="Motivo (mín. 10 car.):", bg=tokens.get("bg_app", "#F8FAFC")).pack(side="left")
    mot_aj_var = tk.StringVar(value="")
    tk.Entry(r2, textvariable=mot_aj_var).pack(side="left", fill="x", expand=True, padx=(4, 8))

    def _aplicar_aj():
        mv = float(e_aj_m.get_value() or 0)
        ev = ev_var.get().strip()
        mo = mot_aj_var.get().strip()
        if mv <= 0 or len(ev) < 3 or len(mo) < 10:
            messagebox.showwarning("Datos Requeridos", "Ingrese un valor > $0, evidencia/referencia y un motivo de al menos 10 caracteres.", parent=dlg)
            return
        if not messagebox.askyesno(
            "Confirmar Ajuste de Conciliación",
            f"Se creará un respaldo automático de la base de datos antes de registrar un ajuste {aj_dir_var.get()} de ${mv:,.0f} COP en {aj_f_var.get()}.\n\n¿Continuar?",
            parent=dlg,
        ):
            return
        try:
            res = aplicar_correccion_conciliacion(aj_f_var.get(), aj_dir_var.get(), mv, mo, ev)
            messagebox.showinfo(
                "Conciliación Aplicada",
                f"✅ Ajuste registrado con respaldo previo en:\n{res.get('backup_path', '')}\n\n"
                f"Saldo anterior: ${float(res.get('saldo_anterior', 0)):,.0f} → Nuevo: ${float(res.get('saldo_posterior', 0)):,.0f} COP",
                parent=dlg,
            )
            _cerrar()
            if on_success:
                on_success(res)
        except Exception as exc:
            messagebox.showerror("Error en Conciliación", str(exc), parent=dlg)

    crear_boton(r2, "Aplicar Ajuste Auditado", _aplicar_aj, tipo="primary", tam_fuente=8).pack(side="right")
