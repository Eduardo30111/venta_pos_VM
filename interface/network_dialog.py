#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Archivo: interface/network_dialog.py
Ventana interactiva de configuración de red y servidor multi-caja para VmPOS.
Permite visualizar la IP del servidor, controlar el servicio central con verificación real (/api/health)
y conectar terminales clientes sincronizando inmediatamente la identidad comercial del servidor.
"""

import os
import sys
import threading
import tkinter as tk
from tkinter import ttk
try:
    from interface.notificaciones import messagebox, mostrar_exito, confirmar
except ImportError:
    from notificaciones import messagebox, mostrar_exito, confirmar

try:
    from interface.network_manager import (
        obtener_ips_locales,
        verificar_puerto_abierto,
        verificar_salud_servidor,
        probar_conexion,
        obtener_config_red,
        guardar_config_red,
        iniciar_servidor_segundo_plano,
        detener_servidor_segundo_plano,
        obtener_estado_control_servidor,
    )
except ImportError:
    from network_manager import (
        obtener_ips_locales,
        verificar_puerto_abierto,
        verificar_salud_servidor,
        probar_conexion,
        obtener_config_red,
        guardar_config_red,
        iniciar_servidor_segundo_plano,
        detener_servidor_segundo_plano,
        obtener_estado_control_servidor,
    )

try:
    from interface.business_manager import business_mgr
except ImportError:
    try:
        from business_manager import business_mgr
    except ImportError:
        business_mgr = None

try:
    from interface.theme_manager import aplicar_tema, calcular_color_texto_optimo, crear_boton
except ImportError:
    try:
        from theme_manager import aplicar_tema, calcular_color_texto_optimo, crear_boton
    except ImportError:
        def aplicar_tema(v):
            return {
                "bg_app": "#F1F5F9",
                "bg_surface": "#FFFFFF",
                "bg_card": "#FFFFFF",
                "accent": "#4F46E5",
                "text_primary": "#0F172A",
                "text_secondary": "#64748B",
                "border": "#E2E8F0",
            }
        def calcular_color_texto_optimo(c):
            return "#FFFFFF"
        def crear_boton(p, **kw):
            return tk.Button(p, **kw)


class NetworkDialog:
    def __init__(self, parent=None, on_saved=None):
        self.parent = parent
        self.on_saved = on_saved
        self._operacion_en_curso = False

        if parent:
            self.dialog = tk.Toplevel(parent)
            self.dialog.transient(parent)
        else:
            self.dialog = tk.Tk()

        self.dialog.title("VmPOS — Configuración de Red y Servidor Multi-Caja")
        self.dialog.geometry("650x680")
        self.dialog.minsize(590, 600)

        self.t = aplicar_tema(self.dialog)
        self.dialog.configure(bg=self.t["bg_app"])

        self.config_actual = obtener_config_red()

        self.modo_var = tk.StringVar(master=self.dialog, value=self.config_actual.get("modo", "servidor"))
        self.servidor_ip_var = tk.StringVar(master=self.dialog, value=str(self.config_actual.get("servidor_ip", "127.0.0.1")))
        self.servidor_puerto_var = tk.StringVar(master=self.dialog, value=str(self.config_actual.get("servidor_puerto", 8000)))
        self.terminal_id_var = tk.StringVar(master=self.dialog, value=str(self.config_actual.get("terminal_id", 1)))
        self.terminal_nombre_var = tk.StringVar(master=self.dialog, value=str(self.config_actual.get("terminal_nombre", "CAJA-01")))

        self.estado_servidor_var = tk.StringVar(master=self.dialog, value="⏳ Comprobando estado del servidor...")
        self.instruccion_servidor_var = tk.StringVar(master=self.dialog, value="")
        self.resultado_prueba_var = tk.StringVar(master=self.dialog, value="")
        self.color_resultado_var = tk.StringVar(master=self.dialog, value=self.t["text_secondary"])

        self._construir_ui()
        self._actualizar_vista_modo()
        self._actualizar_texto_instrucciones()

        # Mantener sincronizado el cuadro de instrucciones al cambiar IP o Puerto
        self.ip_destacada_var.trace_add("write", lambda *_: self._actualizar_texto_instrucciones())
        self.servidor_puerto_var.trace_add("write", lambda *_: self._actualizar_texto_instrucciones())

        self._verificar_estado_servidor_async()

        self.dialog.update_idletasks()
        try:
            x = (self.dialog.winfo_screenwidth() - self.dialog.winfo_reqwidth()) // 2
            y = (self.dialog.winfo_screenheight() - self.dialog.winfo_reqheight()) // 2
            self.dialog.geometry(f"+{max(0, x)}+{max(0, y)}")
        except Exception:
            pass

        if parent:
            self.dialog.grab_set()

    def _construir_ui(self):
        header_frame = tk.Frame(self.dialog, bg=self.t["accent"], height=70)
        header_frame.pack(fill="x")
        header_frame.pack_propagate(False)

        fg_header = calcular_color_texto_optimo(self.t["accent"])
        tk.Label(
            header_frame,
            text="🌐 Configuración de Red y Cajas Conectadas",
            font=("Segoe UI", 14, "bold"),
            bg=self.t["accent"],
            fg=fg_header,
        ).pack(pady=(12, 2))

        tk.Label(
            header_frame,
            text="Conecta varias computadoras para compartir inventario, ventas y configuración comercial",
            font=("Segoe UI", 9),
            bg=self.t["accent"],
            fg=fg_header,
        ).pack()

        content = tk.Frame(self.dialog, bg=self.t["bg_app"], padx=20, pady=15)
        content.pack(fill="both", expand=True)

        selector_card = tk.LabelFrame(
            content,
            text=" ¿Qué función cumple esta computadora? ",
            font=("Segoe UI", 10, "bold"),
            bg=self.t["bg_card"],
            fg=self.t["text_primary"],
            padx=15,
            pady=12,
            relief="solid",
            bd=1,
        )
        selector_card.pack(fill="x", pady=(0, 15))

        rb_select_bg = self.t.get("input_bg", self.t["bg_card"])

        rb_servidor = tk.Radiobutton(
            selector_card,
            text="🖥️ Esta computadora es el SERVIDOR (Caja Principal)",
            value="servidor",
            variable=self.modo_var,
            font=("Segoe UI", 10, "bold"),
            bg=self.t["bg_card"],
            fg=self.t["text_primary"],
            selectcolor=rb_select_bg,
            activebackground=self.t["bg_card"],
            activeforeground=self.t["text_primary"],
            command=self._actualizar_vista_modo,
        )
        rb_servidor.pack(anchor="w", pady=4)

        tk.Label(
            selector_card,
            text="Guarda la base de datos y configuración comercial central. Las demás cajas se conectarán a esta.",
            font=("Segoe UI", 8),
            bg=self.t["bg_card"],
            fg=self.t["text_secondary"],
        ).pack(anchor="w", padx=25, pady=(0, 8))

        rb_cliente = tk.Radiobutton(
            selector_card,
            text="💻 Esta computadora es una CAJA SECUNDARIA (Cliente)",
            value="cliente",
            variable=self.modo_var,
            font=("Segoe UI", 10, "bold"),
            bg=self.t["bg_card"],
            fg=self.t["text_primary"],
            selectcolor=rb_select_bg,
            activebackground=self.t["bg_card"],
            activeforeground=self.t["text_primary"],
            command=self._actualizar_vista_modo,
        )
        rb_cliente.pack(anchor="w", pady=4)

        tk.Label(
            selector_card,
            text="Se conecta por WiFi o cable LAN al Servidor Principal y adopta automáticamente su nombre comercial y logo.",
            font=("Segoe UI", 8),
            bg=self.t["bg_card"],
            fg=self.t["text_secondary"],
        ).pack(anchor="w", padx=25)

        self.frame_servidor = tk.LabelFrame(
            content,
            text=" Datos para compartir con las otras computadoras ",
            font=("Segoe UI", 10, "bold"),
            bg=self.t["bg_card"],
            fg=self.t["text_primary"],
            padx=15,
            pady=12,
            relief="solid",
            bd=1,
        )

        self.frame_cliente = tk.LabelFrame(
            content,
            text=" Conexión con la Computadora Servidor ",
            font=("Segoe UI", 10, "bold"),
            bg=self.t["bg_card"],
            fg=self.t["text_primary"],
            padx=15,
            pady=12,
            relief="solid",
            bd=1,
        )

        self._construir_vista_servidor()
        self._construir_vista_cliente()

        btn_bar = tk.Frame(self.dialog, bg=self.t["bg_app"], pady=12, padx=20)
        btn_bar.pack(fill="x", side="bottom")

        self.btn_guardar = crear_boton(
            btn_bar,
            text="💾 Guardar y Conectar",
            bg_color="#10B981",
            fg_color="white",
            font=("Segoe UI", 10, "bold"),
            command=self._guardar_y_conectar,
            padx=18,
            pady=6,
        )
        self.btn_guardar.pack(side="right", padx=(8, 0))

        crear_boton(
            btn_bar,
            text="Cancelar",
            bg_color=self.t["bg_surface"],
            fg_color=self.t["text_primary"],
            font=("Segoe UI", 10),
            command=self.dialog.destroy,
            padx=14,
            pady=6,
        ).pack(side="right")

    def _construir_vista_servidor(self):
        ips = obtener_ips_locales()
        ip_destacada = ips[0] if ips else "127.0.0.1"
        self.ip_destacada_var = tk.StringVar(master=self.dialog, value=ip_destacada)

        f_ip = tk.Frame(self.frame_servidor, bg=self.t["bg_card"])
        f_ip.pack(fill="x", pady=6)

        tk.Label(
            f_ip,
            text="Dirección IP de esta máquina:",
            font=("Segoe UI", 9, "bold"),
            bg=self.t["bg_card"],
            fg=self.t["text_primary"],
        ).pack(anchor="w")

        f_ip_box = tk.Frame(f_ip, bg="#E2E8F0", padx=8, pady=6, bd=1, relief="solid")
        f_ip_box.pack(fill="x", pady=4)

        if len(ips) > 1:
            cb_ips = ttk.Combobox(
                f_ip_box,
                textvariable=self.ip_destacada_var,
                values=ips,
                state="readonly",
                font=("Segoe UI", 12, "bold"),
                width=18,
            )
            cb_ips.pack(side="left", padx=5)

            def _on_ip_change(e=None):
                self.servidor_ip_var.set(self.ip_destacada_var.get())
                self._actualizar_texto_instrucciones()

            cb_ips.bind("<<ComboboxSelected>>", _on_ip_change)
        else:
            self.lbl_ip_valor = tk.Label(
                f_ip_box,
                textvariable=self.ip_destacada_var,
                font=("Segoe UI", 14, "bold"),
                bg="#E2E8F0",
                fg="#1E293B",
            )
            self.lbl_ip_valor.pack(side="left", padx=5)

        btn_copiar = tk.Button(
            f_ip_box,
            text="📋 Copiar IP",
            font=("Segoe UI", 9),
            bg="white",
            fg="#0F172A",
            relief="groove",
            command=lambda: self._copiar_al_portapapeles(self.ip_destacada_var.get()),
        )
        btn_copiar.pack(side="right", padx=5)

        f_puerto = tk.Frame(self.frame_servidor, bg=self.t["bg_card"])
        f_puerto.pack(fill="x", pady=6)

        tk.Label(
            f_puerto,
            text="Puerto oficial de comunicación (por defecto: 8000):",
            font=("Segoe UI", 9, "bold"),
            bg=self.t["bg_card"],
            fg=self.t["text_primary"],
        ).pack(anchor="w")

        entry_p = tk.Entry(
            f_puerto,
            textvariable=self.servidor_puerto_var,
            font=("Segoe UI", 10),
            width=10,
            relief="solid",
            bd=1,
        )
        entry_p.pack(anchor="w", pady=2)

        f_estado = tk.Frame(self.frame_servidor, bg=self.t["bg_card"])
        f_estado.pack(fill="x", pady=8)

        tk.Label(
            f_estado,
            text="Estado del Servicio Central:",
            font=("Segoe UI", 9, "bold"),
            bg=self.t["bg_card"],
            fg=self.t["text_primary"],
        ).pack(anchor="w")

        f_status_row = tk.Frame(self.frame_servidor, bg=self.t["bg_card"])
        f_status_row.pack(fill="x", pady=2)

        self.lbl_status = tk.Label(
            f_status_row,
            textvariable=self.estado_servidor_var,
            font=("Segoe UI", 9, "bold"),
            bg=self.t["bg_card"],
            fg="#64748B",
            wraplength=320,
            justify="left",
        )
        self.lbl_status.pack(side="left")

        self.btn_check_srv = tk.Button(
            f_status_row,
            text="🔄 Actualizar",
            font=("Segoe UI", 8),
            command=self._verificar_estado_servidor_async,
        )
        self.btn_check_srv.pack(side="right", padx=2)

        self.btn_detener_srv = tk.Button(
            f_status_row,
            text="⏹ Detener",
            font=("Segoe UI", 8),
            bg="#EF4444",
            fg="white",
            relief="groove",
            command=self._detener_servidor_click,
        )
        self.btn_detener_srv.pack(side="right", padx=2)

        self.btn_iniciar_srv = tk.Button(
            f_status_row,
            text="▶ Iniciar Servidor Ahora",
            font=("Segoe UI", 8, "bold"),
            bg="#10B981",
            fg="white",
            relief="groove",
            command=self._iniciar_servidor_click,
        )
        self.btn_iniciar_srv.pack(side="right", padx=4)

        msg_card = tk.Frame(self.frame_servidor, bg="#FEF3C7", padx=10, pady=10, bd=1, relief="solid")
        msg_card.pack(fill="x", pady=10)

        self.lbl_instrucciones = tk.Label(
            msg_card,
            textvariable=self.instruccion_servidor_var,
            font=("Segoe UI", 9),
            bg="#FEF3C7",
            fg="#92400E",
            justify="left",
        )
        self.lbl_instrucciones.pack(anchor="w")

    def _actualizar_texto_instrucciones(self):
        ip_mostrar = self.ip_destacada_var.get().strip() or "127.0.0.1"
        puerto_mostrar = self.servidor_puerto_var.get().strip() or "8000"
        self.instruccion_servidor_var.set(
            f"💡 Instrucción para las otras computadoras:\n"
            f"1. Abre VmPOS en las demás máquinas.\n"
            f"2. Entra a esta misma ventana y selecciona 'Caja Secundaria'.\n"
            f"3. Escribe la IP: {ip_mostrar} y Puerto: {puerto_mostrar}.\n"
            f"4. Presiona 'Probar Conexión' y luego 'Guardar y Conectar'."
        )

    def _construir_vista_cliente(self):
        f_ip = tk.Frame(self.frame_cliente, bg=self.t["bg_card"])
        f_ip.pack(fill="x", pady=4)

        tk.Label(
            f_ip,
            text="Dirección IP de la Computadora Servidor:",
            font=("Segoe UI", 9, "bold"),
            bg=self.t["bg_card"],
            fg=self.t["text_primary"],
        ).pack(anchor="w")

        entry_ip = tk.Entry(
            f_ip,
            textvariable=self.servidor_ip_var,
            font=("Segoe UI", 11),
            relief="solid",
            bd=1,
        )
        entry_ip.pack(fill="x", pady=2)

        tk.Label(
            f_ip,
            text="Ejemplo: 192.168.1.14 (la IP que muestra la computadora Servidor en pantalla)",
            font=("Segoe UI", 8),
            bg=self.t["bg_card"],
            fg=self.t["text_secondary"],
        ).pack(anchor="w")

        f_p = tk.Frame(self.frame_cliente, bg=self.t["bg_card"])
        f_p.pack(fill="x", pady=4)

        tk.Label(
            f_p,
            text="Puerto del Servidor (por defecto: 8000):",
            font=("Segoe UI", 9, "bold"),
            bg=self.t["bg_card"],
            fg=self.t["text_primary"],
        ).pack(anchor="w")

        entry_p = tk.Entry(
            f_p,
            textvariable=self.servidor_puerto_var,
            font=("Segoe UI", 10),
            width=10,
            relief="solid",
            bd=1,
        )
        entry_p.pack(anchor="w", pady=2)

        f_caja = tk.Frame(self.frame_cliente, bg=self.t["bg_card"])
        f_caja.pack(fill="x", pady=4)

        f_col1 = tk.Frame(f_caja, bg=self.t["bg_card"])
        f_col1.pack(side="left", fill="x", expand=True, padx=(0, 6))

        tk.Label(
            f_col1,
            text="Nombre de esta Caja:",
            font=("Segoe UI", 9, "bold"),
            bg=self.t["bg_card"],
            fg=self.t["text_primary"],
        ).pack(anchor="w")

        entry_nom = tk.Entry(
            f_col1,
            textvariable=self.terminal_nombre_var,
            font=("Segoe UI", 10),
            relief="solid",
            bd=1,
        )
        entry_nom.pack(fill="x", pady=2)

        f_col2 = tk.Frame(f_caja, bg=self.t["bg_card"])
        f_col2.pack(side="left", fill="x", expand=True, padx=(6, 0))

        tk.Label(
            f_col2,
            text="Número / ID de Caja:",
            font=("Segoe UI", 9, "bold"),
            bg=self.t["bg_card"],
            fg=self.t["text_primary"],
        ).pack(anchor="w")

        cb_id = ttk.Combobox(
            f_col2,
            textvariable=self.terminal_id_var,
            values=["1", "2", "3", "4", "5", "6", "7", "8", "9", "10"],
            state="readonly",
            font=("Segoe UI", 10),
        )
        cb_id.pack(fill="x", pady=2)

        f_btn_test = tk.Frame(self.frame_cliente, bg=self.t["bg_card"])
        f_btn_test.pack(fill="x", pady=10)

        self.btn_probar = crear_boton(
            f_btn_test,
            text="🔍 Probar Conexión con el Servidor",
            bg_color=self.t["accent"],
            fg_color="white",
            font=("Segoe UI", 9, "bold"),
            command=self._ejecutar_prueba_conexion,
            padx=12,
            pady=5,
        )
        self.btn_probar.pack(anchor="w")

        self.lbl_resultado = tk.Label(
            self.frame_cliente,
            textvariable=self.resultado_prueba_var,
            font=("Segoe UI", 9, "bold"),
            bg=self.t["bg_card"],
            fg=self.color_resultado_var.get(),
            wraplength=540,
            justify="left",
        )
        self.lbl_resultado.pack(anchor="w", pady=4)

    def _actualizar_vista_modo(self):
        modo = self.modo_var.get()
        if modo == "servidor":
            self.frame_cliente.pack_forget()
            self.frame_servidor.pack(fill="both", expand=True, pady=(0, 10))
            ips = obtener_ips_locales()
            self.servidor_ip_var.set(ips[0] if ips else "127.0.0.1")
            if int(self.terminal_id_var.get() or 1) == 1:
                self.terminal_nombre_var.set("CAJA-01")
        else:
            self.frame_servidor.pack_forget()
            self.frame_cliente.pack(fill="both", expand=True, pady=(0, 10))
            if int(self.terminal_id_var.get() or 1) == 1:
                self.terminal_id_var.set("2")
                self.terminal_nombre_var.set("CAJA-02")

    def _copiar_al_portapapeles(self, texto):
        try:
            self.dialog.clipboard_clear()
            self.dialog.clipboard_append(texto)
            messagebox.showinfo("Copiado", f"Dirección IP {texto} copiada al portapapeles.", parent=self.dialog)
        except Exception:
            pass

    def _aplicar_estado_visual_botones(self, estado: str, puerto: int, detalle: str = ""):
        """Actualiza los botones e indicadores según el estado real: detenido, iniciando, activo, error, deteniendo."""
        if not self.dialog.winfo_exists():
            return
        if estado == "iniciando":
            self.estado_servidor_var.set("⏳ Iniciando servidor y verificando /api/health...")
            self.lbl_status.config(fg="#3B82F6")
            self.btn_iniciar_srv.config(text="⏳ Iniciando...", state="disabled", bg="#94A3B8")
            self.btn_detener_srv.config(state="disabled")
        elif estado == "deteniendo":
            self.estado_servidor_var.set("⏳ Deteniendo servicio central...")
            self.lbl_status.config(fg="#F59E0B")
            self.btn_iniciar_srv.config(state="disabled")
            self.btn_detener_srv.config(state="disabled")
        elif estado == "activo":
            extra = f" — {detalle}" if detalle else ""
            self.estado_servidor_var.set(f"🟢 Servidor ACTIVO (Puerto {puerto}{extra})")
            self.lbl_status.config(fg="#10B981")
            self.btn_iniciar_srv.config(text="🟢 Servidor Activo", state="disabled", bg="#10B981")
            self.btn_detener_srv.config(state="normal")
        elif estado == "error":
            self.estado_servidor_var.set(f"🔴 Error en puerto {puerto}: {detalle or 'No responde /api/health'}")
            self.lbl_status.config(fg="#EF4444")
            self.btn_iniciar_srv.config(text="▶ Reintentar Inicio", state="normal", bg="#10B981")
            self.btn_detener_srv.config(state="normal")
        else:
            self.estado_servidor_var.set(f"🟡 Servidor Detenido (Puerto {puerto})")
            self.lbl_status.config(fg="#F59E0B")
            self.btn_iniciar_srv.config(text="▶ Iniciar Servidor Ahora", state="normal", bg="#10B981")
            self.btn_detener_srv.config(state="disabled")

    def _verificar_estado_servidor_async(self):
        def _check():
            try:
                puerto = int(self.servidor_puerto_var.get().strip() or 8000)
            except Exception:
                puerto = 8000
            ok, datos_h, _msg, _ms = verificar_salud_servidor("127.0.0.1", puerto=puerto, timeout=1.2)
            def _ui():
                if ok:
                    neg = datos_h.get("nombre_negocio") or "VmPOS"
                    self._aplicar_estado_visual_botones("activo", puerto, neg)
                else:
                    ctrl_st = obtener_estado_control_servidor()
                    if ctrl_st == "iniciando":
                        self._aplicar_estado_visual_botones("iniciando", puerto)
                    elif ctrl_st == "error":
                        self._aplicar_estado_visual_botones("error", puerto, "Revisa logs/server.log")
                    else:
                        self._aplicar_estado_visual_botones("detenido", puerto)
            if self.dialog.winfo_exists():
                self.dialog.after(0, _ui)

        threading.Thread(target=_check, daemon=True).start()

    def _iniciar_servidor_click(self):
        if self._operacion_en_curso:
            return
        self._operacion_en_curso = True
        try:
            puerto = int(self.servidor_puerto_var.get().strip() or 8000)
        except Exception:
            puerto = 8000

        # Persistir puerto antes de iniciar para que iniciar_servidor_segundo_plano use el puerto elegido
        guardar_config_red({"servidor_puerto": puerto})
        self._aplicar_estado_visual_botones("iniciando", puerto)

        def _start():
            ok, msg = iniciar_servidor_segundo_plano()
            def _done():
                self._operacion_en_curso = False
                if not self.dialog.winfo_exists():
                    return
                if ok:
                    self._aplicar_estado_visual_botones("activo", puerto)
                    messagebox.showinfo(
                        "Servidor Activo y Verificado",
                        f"{msg}\n\n"
                        f"Las demás computadoras ya pueden conectarse a:\n"
                        f"IP: {self.ip_destacada_var.get()}  •  Puerto: {puerto}",
                        parent=self.dialog,
                    )
                else:
                    self._aplicar_estado_visual_botones("error", puerto)
                    messagebox.showerror("Error al Iniciar Servidor", msg, parent=self.dialog)
                self._verificar_estado_servidor_async()
            if self.dialog.winfo_exists():
                self.dialog.after(0, _done)

        threading.Thread(target=_start, daemon=True).start()

    def _detener_servidor_click(self):
        if self._operacion_en_curso:
            return
        try:
            puerto = int(self.servidor_puerto_var.get().strip() or 8000)
        except Exception:
            puerto = 8000
        self._aplicar_estado_visual_botones("deteniendo", puerto)

        def _stop():
            detener_servidor_segundo_plano()
            if self.dialog.winfo_exists():
                self.dialog.after(0, lambda: self._aplicar_estado_visual_botones("detenido", puerto))

        threading.Thread(target=_stop, daemon=True).start()

    def _ejecutar_prueba_conexion(self):
        ip = self.servidor_ip_var.get().strip()
        try:
            puerto = int(self.servidor_puerto_var.get().strip() or 8000)
        except Exception:
            puerto = 8000

        self.resultado_prueba_var.set("⏳ Verificando servidor y base de datos (/api/health)...")
        self.lbl_resultado.config(fg="#64748B")
        self.btn_probar.config(state="disabled")

        def _test():
            ok, datos_h, msg, ms = verificar_salud_servidor(ip, puerto=puerto, timeout=3.5)
            def _update():
                if not self.dialog.winfo_exists():
                    return
                self.btn_probar.config(state="normal")
                if ok:
                    neg = datos_h.get("nombre_negocio") or "VmPOS"
                    self.resultado_prueba_var.set(f"✅ ¡Conexión Exitosa con '{neg}'! API y Base de Datos en línea ({ms} ms)")
                    self.lbl_resultado.config(fg="#10B981")
                else:
                    self.resultado_prueba_var.set(f"❌ {msg}")
                    self.lbl_resultado.config(fg="#EF4444")
            if self.dialog.winfo_exists():
                self.dialog.after(0, _update)

        threading.Thread(target=_test, daemon=True).start()

    def _guardar_y_conectar(self):
        if self._operacion_en_curso:
            return
        modo = self.modo_var.get()
        ip = self.servidor_ip_var.get().strip()
        try:
            puerto = int(self.servidor_puerto_var.get().strip() or 8000)
        except Exception:
            messagebox.showerror("Puerto Inválido", "Ingresa un número de puerto válido (por ejemplo: 8000).", parent=self.dialog)
            return

        try:
            t_id = int(self.terminal_id_var.get().strip() or 1)
        except Exception:
            t_id = 1
        t_nombre = self.terminal_nombre_var.get().strip() or f"CAJA-{t_id:02d}"

        if not ip:
            messagebox.showerror("Error", "Debes ingresar una dirección IP válida.", parent=self.dialog)
            return

        # Si es Caja Secundaria, verificar primero la salud del servidor central
        if modo == "cliente":
            ok_salud, datos_salud, msg_salud, _ms = verificar_salud_servidor(ip, puerto=puerto, timeout=3.0)
            if not ok_salud:
                continuar = confirmar(
                    "No hay conexión con el equipo principal",
                    f"No pudimos comunicarnos con el equipo principal ({ip}) en este momento.\n\n"
                    "¿Deseas guardar esta configuración de todos modos para conectar más tarde?",
                    instruccion="Verifica que el equipo principal esté encendido y conectado a la misma red.",
                    parent=self.dialog,
                    texto_si="Guardar de todos modos",
                    texto_no="Cancelar",
                    tipo_si="primary",
                )
                if not continuar:
                    return

        nueva_config = {
            "modo": modo,
            "servidor_ip": ip,
            "servidor_puerto": puerto,
            "terminal_id": t_id,
            "terminal_nombre": t_nombre,
        }

        ok = guardar_config_red(nueva_config)
        if not ok:
            messagebox.showerror("Error", "No se pudo guardar la configuración de red.", parent=self.dialog)
            return

        if modo == "servidor":
            salud_actual, _, _, _ = verificar_salud_servidor("127.0.0.1", puerto=puerto, timeout=0.8)
            if not salud_actual:
                ok_ini, msg_ini = iniciar_servidor_segundo_plano()
                if not ok_ini:
                    messagebox.showwarning("Aviso del Servidor", msg_ini, parent=self.dialog)

        # Recargar y sincronizar inmediatamente la configuración comercial (Nombre, NIT, Dirección, Teléfono, Logo)
        if business_mgr is not None:
            try:
                if modo == "cliente":
                    business_mgr.sincronizar_desde_servidor(ip=ip, puerto=puerto, notificar=True)
                else:
                    business_mgr.recargar()
                    business_mgr.notificar_cambio()
            except Exception as e_sync:
                print(f"Aviso sincronizando configuración comercial: {e_sync}")

        nombre_negocio_activo = business_mgr.nombre if business_mgr is not None else "VmPOS"

        mostrar_exito(
            "¡Conexión configurada!",
            f"La configuración de red se guardó y sincronizó correctamente.\n\n"
            f"• Modo: {'Caja secundaria' if modo == 'cliente' else 'Equipo principal'}\n"
            f"• Terminal: {t_nombre} (ID: {t_id})\n"
            f"• Negocio activo: {nombre_negocio_activo}",
            parent=self.dialog,
            boton_texto="Entendido",
        )

        if callable(self.on_saved):
            try:
                self.on_saved(nueva_config)
            except Exception:
                pass
        self.dialog.destroy()


def abrir_dialogo_red(parent=None, on_saved=None):
    """Abre el diálogo de configuración de red."""
    return NetworkDialog(parent=parent, on_saved=on_saved)


if __name__ == "__main__":
    app = NetworkDialog()
    app.dialog.mainloop()
