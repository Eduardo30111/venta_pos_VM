#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gestor Centralizado de Sesión, Ventanas y Ciclo de Vida - VmPOS
Archivo: interface/session_manager.py

Responsabilidades:
1. Control del ciclo de vida de la sesión activa y estado de autenticación.
2. Registro y supervisión de todos los subprocesos hijos (ventas, inventario, caja, etc.).
3. Registro y supervisión de ventanas modales y Toplevels secundarias.
4. Cancelación segura de temporizadores (after) y callbacks de Tkinter.
5. Cierre atómico y ordenado de sesión:
   - Invalidación de tokens y credenciales de entorno.
   - Cierre forzoso y limpio de todas las ventanas secundarias y subprocesos.
   - Retorno limpio a la pantalla de inicio de sesión.
6. Vigilancia de proceso padre (Parent Watcher) para que los procesos hijos
   se autodestruyan si la ventana principal del Dashboard se cierra o muere.
"""

import atexit
import os
import sys
import subprocess
import threading
import time
import platform
import weakref

# Garantizar resolución cruzada de módulos
try:
    from client.api_client import api
except ImportError:
    try:
        sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from client.api_client import api
    except Exception:
        api = None


def verificar_proceso_vivo(pid):
    """
    Verifica si un proceso con el PID dado sigue existiendo y en ejecución.
    Multiplataforma: compatible con macOS, Linux y Windows sin dependencias externas.
    """
    if not pid or pid <= 0:
        return False
    try:
        if platform.system() == "Windows":
            import ctypes
            kernel32 = ctypes.windll.kernel32
            SYNCHRONIZE = 0x00100000
            process = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
            if not process:
                return False
            # WaitForSingleObject con timeout 0: retorna 0 (WAIT_OBJECT_0) si ya terminó
            wait_res = kernel32.WaitForSingleObject(process, 0)
            kernel32.CloseHandle(process)
            return wait_res != 0  # Si es 258 (WAIT_TIMEOUT), sigue vivo
        else:
            # macOS / Linux / POSIX
            os.kill(int(pid), 0)
            return True
    except (OSError, ProcessLookupError, PermissionError):
        return False
    except Exception:
        return True


class SessionManager:
    """
    Gestor singleton del ciclo de vida de sesiones, procesos hijos y ventanas de VmPOS.
    """
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(SessionManager, cls).__new__(cls)
            cls._instance._init_manager()
        return cls._instance

    def _init_manager(self):
        self.sesion_activa = False
        self.usuario_actual = ""
        self.rol_actual = ""
        self.user_id_actual = None
        self.inicio_sesion_ts = None
        self._subprocesos = []      # Lista de dicts: {"proc": Popen, "nombre": str, "pid": int}
        self._ventanas = []         # Lista de referencias a Toplevel
        self._timers = {}           # Mapeo id(widget) -> (weakref.ref(widget), list_of_after_ids acotada)
        self._operaciones_criticas = set()
        self._ops_lock = threading.Lock()
        self._modulos = {}          # Mapeo clave_modulo -> widget_toplevel (módulos normales de instancia única)
        self._ventanas_ventas = []  # Excepción multiventana para Ventas: lista de {"ventana", "app", "numero"}
        self._contador_ventas = 0
        self._login_window = None

    def registrar_login_window(self, window):
        """Registra la ventana de inicio de sesión para retorno in-process sin recrear procesos."""
        self._login_window = window

    def iniciar_sesion(self, usuario, rol="Administrador", user_id=None, token=None):
        """Inicializa una sesión válida en el sistema."""
        self.sesion_activa = True
        self.usuario_actual = str(usuario or "").strip()
        self.rol_actual = str(rol or "").strip()
        self.user_id_actual = user_id
        self.inicio_sesion_ts = time.time()
        self._subprocesos.clear()
        self._ventanas.clear()
        self._timers.clear()
        self._modulos.clear()
        self._ventanas_ventas.clear()
        self._contador_ventas = 0

        if token and api:
            api.token = token
            os.environ["VMPOS_TOKEN"] = str(token)

        if usuario:
            os.environ["VMPOS_USUARIO"] = str(usuario)
        if rol:
            os.environ["VMPOS_ROL"] = str(rol)
        if user_id:
            os.environ["VMPOS_USER_ID"] = str(user_id)

    def registrar_subproceso(self, proc, nombre="Módulo"):
        """
        Registra un proceso hijo generado con subprocess.Popen para supervisión de ciclo de vida.
        """
        self._limpiar_subprocesos_muertos()
        if proc and hasattr(proc, "poll"):
            self._subprocesos.append({
                "proc": proc,
                "nombre": nombre,
                "pid": getattr(proc, "pid", None)
            })

    @property
    def subprocesos_activos(self):
        """Retorna la lista de procesos hijos que siguen actualmente en ejecución."""
        self._limpiar_subprocesos_muertos()
        return list(self._subprocesos)

    def verificar_proceso_vivo(self, pid):
        """Verifica si un proceso con el PID dado sigue existiendo y en ejecución."""
        return verificar_proceso_vivo(pid)

    def _limpiar_subprocesos_muertos(self):
        """Elimina de la lista interna los procesos que ya terminaron normalmente."""
        activos = []
        for item in self._subprocesos:
            p = item.get("proc")
            if p and p.poll() is None:
                activos.append(item)
        self._subprocesos = activos

    def cerrar_otros_modulos(self, excepto_clave: str = "") -> int:
        """
        Cierra ordenadamente las ventanas de módulos normales abiertas distintas a `excepto_clave`.
        Mantiene intactas todas las ventanas independientes de Ventas (`_ventanas_ventas`).
        """
        excepto_norm = str(excepto_clave or "").strip().lower()
        cerrados = 0
        for clave, w in list(self._modulos.items()):
            if clave == excepto_norm or clave == "ventas":
                continue
            self._modulos.pop(clave, None)
            if w is not None:
                try:
                    if hasattr(w, "winfo_exists") and w.winfo_exists():
                        try:
                            w.grab_release()
                        except Exception:
                            pass
                        w.destroy()
                        cerrados += 1
                except Exception:
                    pass
                try:
                    if w in self._ventanas:
                        self._ventanas.remove(w)
                except Exception:
                    pass
        return cerrados

    def registrar_ventana_ventas(self, toplevel_widget, app=None) -> int:
        """Registra una nueva ventana independiente de Ventas permitiendo múltiples instancias activas."""
        self._limpiar_ventanas_muertas()
        self.obtener_ventanas_ventas()
        self._contador_ventas += 1
        num = self._contador_ventas
        entrada = {"ventana": toplevel_widget, "app": app, "numero": num}
        self._ventanas_ventas.append(entrada)
        self.registrar_ventana(toplevel_widget)
        try:
            toplevel_widget.bind(
                "<Destroy>",
                lambda e, w=toplevel_widget: (
                    self.desregistrar_ventana_ventas(w) if getattr(e, "widget", None) == w else None
                ),
                add="+",
            )
        except Exception:
            pass
        return num

    def desregistrar_ventana_ventas(self, toplevel_widget):
        """Elimina del registro una única ventana de Ventas sin afectar las demás."""
        restantes = []
        for entry in list(self._ventanas_ventas):
            w = entry.get("ventana")
            if w is toplevel_widget:
                continue
            try:
                if w and w.winfo_exists():
                    restantes.append(entry)
            except Exception:
                pass
        self._ventanas_ventas = restantes
        if not self._ventanas_ventas:
            self._contador_ventas = 0

    def obtener_ventanas_ventas(self) -> list:
        """Retorna la lista vigente de ventanas independientes de Ventas que siguen abiertas."""
        vivas = []
        for entry in list(self._ventanas_ventas):
            w = entry.get("ventana")
            try:
                if w and w.winfo_exists():
                    vivas.append(entry)
            except Exception:
                pass
        self._ventanas_ventas = vivas
        if not vivas:
            self._contador_ventas = 0
        return list(vivas)

    def registrar_modulo(self, clave: str, toplevel_widget):
        """Registra una ventana principal de módulo garantizando instancia única y cierre de otros módulos."""
        self._limpiar_ventanas_muertas()
        if not clave or not toplevel_widget:
            return
        k = str(clave).strip().lower()
        if k == "ventas":
            return
        self.cerrar_otros_modulos(excepto_clave=k)
        self._modulos[k] = toplevel_widget
        self.registrar_ventana(toplevel_widget)
        try:
            toplevel_widget.bind(
                "<Destroy>",
                lambda e, cl=k, w=toplevel_widget: (
                    self._modulos.pop(cl, None)
                    if (getattr(e, "widget", None) == w and self._modulos.get(cl) is w)
                    else None
                ),
                add="+",
            )
        except Exception:
            pass

    def desregistrar_modulo(self, clave: str):
        """Elimina el registro de un módulo al cerrarse su ventana."""
        self._modulos.pop(str(clave).strip().lower(), None)

    def obtener_modulo(self, clave: str):
        """Retorna el widget de la ventana del módulo si existe y sigue viva."""
        k = str(clave).strip().lower()
        w = self._modulos.get(k)
        if w:
            try:
                if w.winfo_exists():
                    return w
            except Exception:
                pass
            self._modulos.pop(k, None)
        return None

    def enfocar_o_restaurar_modulo(self, clave: str) -> bool:
        """
        Restaura, desenfoca o trae al frente la ventana del módulo si ya está abierta o minimizada.
        Retorna True si la ventana existía y fue restaurada/enfocada, False si no existe.
        """
        w = self.obtener_modulo(clave)
        if not w:
            return False
        try:
            # Compatibilidad Windows / Mac / Linux para restauración de ventanas minimizadas
            if hasattr(w, "state"):
                try:
                    if w.state() == "iconic":
                        w.state("normal")
                except Exception:
                    pass
            w.deiconify()
            w.lift()
            w.focus_force()
            return True
        except Exception:
            return False

    def liberar_todos_los_grabs(self):
        """Libera de forma segura cualquier grab_set() que pudiera haber quedado bloqueando la UI."""
        self._limpiar_ventanas_muertas()
        for w in list(self._ventanas):
            try:
                if w and w.winfo_exists():
                    w.grab_release()
            except Exception:
                pass

    def registrar_ventana(self, toplevel_widget):
        """Registra una ventana secundaria Toplevel o modal in-process."""
        self._limpiar_ventanas_muertas()
        if toplevel_widget and toplevel_widget not in self._ventanas:
            self._ventanas.append(toplevel_widget)
            try:
                toplevel_widget.bind("<Destroy>", lambda e, wid=toplevel_widget: self._on_destroy_ventana(e, wid), add="+")
            except Exception:
                pass

    def _on_destroy_ventana(self, event, widget):
        """Callback al destruirse una ventana para garantizar liberación de grab."""
        try:
            if event.widget == widget:
                widget.grab_release()
        except Exception:
            pass

    def _limpiar_ventanas_muertas(self):
        """Elimina ventanas que ya fueron destruidas."""
        vivas = []
        for w in self._ventanas:
            try:
                if w and w.winfo_exists():
                    vivas.append(w)
            except Exception:
                pass
        self._ventanas = vivas

    def registrar_timer(self, widget, after_id):
        """Registra un ID de temporizador (after) agrupado por widget con weakref para evitar fugas."""
        if not widget or not after_id:
            return
        # Podar entradas cuyos widgets ya fueron recolectados o destruidos
        muertos = []
        for wid_key, (w_ref, _) in list(self._timers.items()):
            w_obj = w_ref()
            try:
                if w_obj is None or not w_obj.winfo_exists():
                    muertos.append(wid_key)
            except Exception:
                muertos.append(wid_key)
        for mk in muertos:
            self._timers.pop(mk, None)

        wid = id(widget)
        entrada = self._timers.get(wid)
        if entrada is None or entrada[0]() is not widget:
            try:
                self._timers[wid] = (weakref.ref(widget), [after_id])
            except TypeError:
                return
        else:
            ids_lista = entrada[1]
            if after_id not in ids_lista:
                ids_lista.append(after_id)
                if len(ids_lista) > 250:
                    del ids_lista[:len(ids_lista) - 250]

    def cancelar_timers(self, root=None):
        """
        Cancela los temporizadores pendientes registrados.
        Si `root` se proporciona, cancela únicamente los del widget `root` (sin tocar otras ventanas).
        Si `root` es None, cancela todos los temporizadores registrados.
        """
        if root is not None:
            wid = id(root)
            entrada = self._timers.pop(wid, None)
            if entrada is not None:
                w_obj = entrada[0]()
                for after_id in list(entrada[1]):
                    try:
                        target = w_obj if w_obj is not None else root
                        if target and target.winfo_exists() and after_id:
                            target.after_cancel(after_id)
                    except Exception:
                        pass
            return

        for _, (w_ref, ids_lista) in list(self._timers.items()):
            w_obj = w_ref()
            for after_id in list(ids_lista):
                try:
                    if w_obj and w_obj.winfo_exists() and after_id:
                        w_obj.after_cancel(after_id)
                except Exception:
                    pass
        self._timers.clear()

    def registrar_operacion_critica(self, op_id: str):
        """Marca una operación financiera o de venta en curso para evitar cierres a medias."""
        if not op_id:
            return
        with self._ops_lock:
            self._operaciones_criticas.add(str(op_id))

    def finalizar_operacion_critica(self, op_id: str):
        """Libera el bloqueo de operación financiera crítica."""
        if not op_id:
            return
        with self._ops_lock:
            self._operaciones_criticas.discard(str(op_id))

    def hay_operaciones_criticas_activas(self) -> bool:
        """Indica si hay transacciones financieras activas en este momento."""
        with self._ops_lock:
            return len(self._operaciones_criticas) > 0

    def cerrar_todas_las_ventanas(self):
        """Cierra de forma segura todas las ventanas modales y secundarias in-process."""
        self.liberar_todos_los_grabs()
        self._limpiar_ventanas_muertas()
        for w in list(self._ventanas):
            try:
                if w and w.winfo_exists():
                    try:
                        w.grab_release()
                    except Exception:
                        pass
                    w.destroy()
            except Exception as e:
                print(f"Aviso destruyendo ventana secundaria: {e}")
        self._ventanas.clear()
        self._modulos.clear()
        self._ventanas_ventas.clear()
        self._contador_ventas = 0

    def terminar_subprocesos(self, timeout=1.5):
        """
        Termina todos los subprocesos hijos activos.
        Envía SIGTERM, espera con timeout, y si no responden aplica SIGKILL.
        """
        self._limpiar_subprocesos_muertos()
        procesos_a_esperar = []

        for item in self._subprocesos:
            proc = item.get("proc")
            nombre = item.get("nombre", "Proceso")
            if proc and proc.poll() is None:
                try:
                    proc.terminate()
                    procesos_a_esperar.append((proc, nombre))
                except Exception as e:
                    print(f"Error al enviar terminate a {nombre}: {e}")

        # Esperar finalización limpia con timeout
        t_inicio = time.time()
        for proc, nombre in procesos_a_esperar:
            tiempo_restante = max(0.1, timeout - (time.time() - t_inicio))
            try:
                proc.wait(timeout=tiempo_restante)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=0.5)
                except Exception:
                    pass
            except Exception:
                pass

        self._subprocesos.clear()

    def cerrar_sesion(self, root_window=None, lanzar_login=True, login_window=None):
        """
        Cierra completamente la sesión activa:
        1. Marca sesion_activa = False.
        2. Invalida tokens y variables de entorno.
        3. Cierra todas las ventanas secundarias y modales con liberación de grab.
        4. Termina todos los subprocesos hijos.
        5. Cancela temporizadores de la ventana raíz.
        6. Destruye la ventana raíz si existe.
        7. Si lanzar_login=True: restaura la ventana de login existente in-process sin matar la app.
           Si lanzar_login=False: cierra la ventana de login y termina la aplicación limpiamente.
        """
        self.sesion_activa = False
        win_login = login_window or self._login_window

        # 1. Revocar token en servidor sin bloquear el hilo principal UI (máx 0.5s) y limpiar token local
        if api:
            try:
                if hasattr(api, "logout"):
                    t_out = threading.Thread(target=api.logout, daemon=True, name="VmPOS-Logout")
                    t_out.start()
                    t_out.join(timeout=0.5)
                if hasattr(api, "clear_token"):
                    api.clear_token()
                else:
                    api.token = None
            except Exception:
                api.token = None
        for env_k in ["VMPOS_TOKEN", "VMPOS_USUARIO", "VMPOS_ROL", "VMPOS_USER_ID"]:
            os.environ.pop(env_k, None)

        # 2. Cancelar temporizadores antes de destruir ventanas (evita callbacks huérfanos TclError)
        self.cancelar_timers(None)

        # 3. Cerrar ventanas modales / Toplevels
        self.cerrar_todas_las_ventanas()

        # 4. Terminar subprocesos hijos de la sesión
        self.terminar_subprocesos(timeout=1.5)

        hidden_root = getattr(root_window, "_hidden_root", None) if root_window is not None else None

        # 5. Si se cierra definitivamente el programa, detener servicios de fondo ANTES de salir de mainloop
        if not lanzar_login:
            try:
                from interface.diagnostico_estabilidad import monitor_estabilidad
                monitor_estabilidad.detener_watchdogs()
            except Exception:
                pass
            try:
                from interface.sync_manager import sync_mgr
                sync_mgr.detener_demonio_sincronizacion(timeout=1.0)
            except Exception:
                pass
            try:
                from interface.network_manager import detener_servidor_segundo_plano
                detener_servidor_segundo_plano(timeout=2.0)
            except Exception:
                pass
            if api and hasattr(api, "cerrar"):
                try:
                    api.cerrar()
                except Exception:
                    pass

        # 6. Destruir ventana del dashboard
        if root_window:
            try:
                if root_window.winfo_exists():
                    root_window.destroy()
            except Exception as e:
                print(f"Aviso destruyendo ventana principal: {e}")

        # 7. Retorno in-process a la pantalla de login o cierre definitivo sin ventanas/mainloop colgados
        if lanzar_login:
            if win_login:
                try:
                    if win_login.winfo_exists():
                        if hasattr(win_login, "limpiar_para_nuevo_login"):
                            win_login.limpiar_para_nuevo_login()
                        try:
                            if hasattr(win_login, "state") and win_login.state() == "iconic":
                                win_login.state("normal")
                        except Exception:
                            pass
                        win_login.deiconify()
                        win_login.lift()
                        win_login.focus_force()
                        return
                except Exception as e_res:
                    print(f"Aviso restaurando login in-process: {e_res}")

            # Fallback en caso de inicio sin ventana padre retenida
            try:
                if getattr(sys, "frozen", False):
                    subprocess.Popen([sys.executable])
                else:
                    base_dir = os.path.dirname(os.path.abspath(__file__))
                    login_script = os.path.join(base_dir, "inicio_sesion.py")
                    if os.path.exists(login_script):
                        subprocess.Popen([sys.executable, login_script])
            except Exception as e:
                print(f"Error relanzando inicio de sesión: {e}")
        else:
            # Salir completamente de la aplicación destruyendo login y _hidden_root + quit()
            for root_cand in (win_login, hidden_root):
                if root_cand is None:
                    continue
                try:
                    if root_cand.winfo_exists():
                        root_cand.destroy()
                except Exception:
                    pass
                try:
                    root_cand.quit()
                except Exception:
                    pass

    def iniciar_vigilante_padre(self, root_window, parent_pid=None, intervalo_ms=1500):
        """
        Inicia un ciclo recurrente en una ventana hija (proceso secundario)
        para autodestruirse si el proceso padre (Dashboard) ya no existe.
        """
        pid = parent_pid or os.environ.get("VMPOS_PARENT_PID")
        if not pid:
            return

        try:
            pid_int = int(pid)
        except ValueError:
            return

        def _verificar():
            try:
                if not root_window.winfo_exists():
                    return
                if not verificar_proceso_vivo(pid_int):
                    try:
                        root_window.destroy()
                    except Exception:
                        pass
                    sys.exit(0)
                    return
                root_window.after(intervalo_ms, _verificar)
            except Exception:
                pass

        try:
            root_window.after(intervalo_ms, _verificar)
        except Exception:
            pass


# Instancia singleton global unificada bajo ambos nombres de módulo
session_mgr = SessionManager()
sys.modules.setdefault("session_manager", sys.modules[__name__])
sys.modules.setdefault("interface.session_manager", sys.modules[__name__])


def _limpieza_salida_proceso():
    """Salvaguarda atexit: garantiza cierre sin procesos huérfanos en Windows y macOS."""
    if "--run-server" in sys.argv:
        return
    try:
        from interface.diagnostico_estabilidad import monitor_estabilidad
        monitor_estabilidad.detener_watchdogs()
    except Exception:
        pass
    try:
        from interface.sync_manager import sync_mgr
        sync_mgr.detener_demonio_sincronizacion(timeout=1.0)
    except Exception:
        pass
    try:
        session_mgr.terminar_subprocesos(timeout=1.0)
    except Exception:
        pass
    try:
        from interface.network_manager import detener_servidor_segundo_plano
        detener_servidor_segundo_plano(timeout=1.5)
    except Exception:
        pass
    try:
        if api and hasattr(api, "cerrar"):
            api.cerrar()
    except Exception:
        pass


atexit.register(_limpieza_salida_proceso)
