try:
    import httpx
    HTTPX_DISPONIBLE = True
except ImportError:
    httpx = None
    HTTPX_DISPONIBLE = False

import json
import os
import threading
import time
from .config import API_BASE_URL, TOKEN_FILE, TERMINAL_ID, TERMINAL_NOMBRE


class DummyResponse:
    def __init__(self, status_code=503, data=None, content=b"", is_network_error=True, error_type="unavailable"):
        self.status_code = status_code
        self._data = data or {"detail": "Servidor no disponible o dependencia httpx no instalada"}
        self.content = content
        self.is_network_error = is_network_error
        self.error_type = error_type
        self.text = json.dumps(self._data, ensure_ascii=False)

    def json(self):
        return self._data


class APIClient:
    def __init__(self):
        self.base_url = API_BASE_URL
        self.terminal_id = TERMINAL_ID
        self.terminal_nombre = TERMINAL_NOMBRE
        self.modo = "servidor"
        self.token = self._load_token()
        self.timeout = 8.0
        self.servidor_disponible = None
        self._ultimo_check_ts = 0.0
        self._client = None
        self._clientes_retirados = []
        self._lock = threading.RLock()
        self.recargar_configuracion_red()

    def _construir_timeout(self, req_timeout=None):
        val = float(self.timeout if req_timeout is None else req_timeout)
        if not HTTPX_DISPONIBLE:
            return val
        return httpx.Timeout(connect=min(3.0, val), read=val, write=val, pool=3.0)

    def _init_client(self):
        if HTTPX_DISPONIBLE:
            with self._lock:
                try:
                    old_client = self._client
                    self._client = httpx.Client(timeout=self._construir_timeout())
                    if old_client is not None:
                        # No cerrar abruptamente un cliente mientras otros hilos podrían tener peticiones activas;
                        # retirar primero y cerrar únicamente el excedente más antiguo.
                        self._clientes_retirados.append(old_client)
                        while len(self._clientes_retirados) > 5:
                            antiguo = self._clientes_retirados.pop(0)
                            try:
                                antiguo.close()
                            except Exception:
                                pass
                except Exception:
                    self._client = None

    def cerrar(self):
        """Cierra ordenadamente todos los clientes httpx al finalizar la aplicación."""
        if not HTTPX_DISPONIBLE:
            return
        with self._lock:
            clientes = list(self._clientes_retirados)
            self._clientes_retirados.clear()
            if self._client is not None:
                clientes.append(self._client)
                self._client = None
        for cl in clientes:
            try:
                cl.close()
            except Exception:
                pass

    def _get_http_client(self):
        with self._lock:
            if self._client is None and HTTPX_DISPONIBLE:
                try:
                    self._client = httpx.Client(timeout=self._construir_timeout())
                except Exception:
                    return None
            return self._client

    def recargar_configuracion_red(self):
        """Recarga desde network_manager la configuración activa (modo, IP, puerto, terminal)."""
        try:
            from interface.network_manager import obtener_config_red
            cfg = obtener_config_red()
            with self._lock:
                self.modo = cfg.get("modo", "servidor")
                puerto = int(cfg.get("servidor_puerto", 8000))
                ip = "127.0.0.1" if self.modo == "servidor" else cfg.get("servidor_ip", "127.0.0.1")
                self.base_url = f"http://{ip}:{puerto}"
                self.terminal_id = int(cfg.get("terminal_id", 1))
                self.terminal_nombre = str(cfg.get("terminal_nombre", "CAJA-01"))
        except Exception:
            pass
        with self._lock:
            self.servidor_disponible = None
            self._ultimo_check_ts = 0.0
        self._init_client()

    def es_modo_cliente(self) -> bool:
        """Indica si esta computadora está configurada como CAJA SECUNDARIA (Cliente)."""
        try:
            from interface.network_manager import obtener_config_red
            return obtener_config_red().get("modo", "servidor") == "cliente"
        except Exception:
            return self.modo == "cliente"

    def actualizar_config_red(self, base_url, terminal_id=None, terminal_nombre=None, modo=None):
        """Actualiza dinámicamente la URL base y los datos de terminal en memoria."""
        with self._lock:
            if base_url:
                self.base_url = str(base_url).rstrip("/")
            if terminal_id is not None:
                self.terminal_id = int(terminal_id)
            if terminal_nombre is not None:
                self.terminal_nombre = str(terminal_nombre)
            if modo in ("servidor", "cliente"):
                self.modo = modo
            self.servidor_disponible = None
            self._ultimo_check_ts = 0.0
        self._init_client()

    def _load_token(self):
        env_token = os.getenv("VMPOS_TOKEN")
        if env_token:
            return env_token
        if os.path.exists(TOKEN_FILE):
            try:
                with open(TOKEN_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return data.get("access_token")
            except Exception:
                return None
        return None

    def _save_token(self, token_data):
        try:
            os.makedirs(os.path.dirname(os.path.abspath(TOKEN_FILE)), exist_ok=True)
            if os.name == "posix":
                fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(token_data, f)
                try:
                    os.chmod(TOKEN_FILE, 0o600)
                except Exception:
                    pass
            else:
                with open(TOKEN_FILE, "w", encoding="utf-8") as f:
                    json.dump(token_data, f)
        except Exception:
            pass
        self.token = token_data.get("access_token")

    def clear_token(self):
        if os.path.exists(TOKEN_FILE):
            try:
                os.remove(TOKEN_FILE)
            except Exception:
                pass
        with self._lock:
            self.token = None

    def logout(self):
        """Revoca el token JWT activo en el servidor (best-effort) y borra las credenciales locales."""
        if self.token and HTTPX_DISPONIBLE:
            try:
                client = self._get_http_client()
                if client is not None:
                    client.post(f"{self.base_url}/auth/logout", headers=self._get_headers(), timeout=1.5)
                else:
                    with httpx.Client(timeout=1.5) as tmp_client:
                        tmp_client.post(f"{self.base_url}/auth/logout", headers=self._get_headers(), timeout=1.5)
            except Exception:
                pass
        self.clear_token()

    def _get_headers(self):
        headers = {"Content-Type": "application/json"}
        with self._lock:
            tok = self.token
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        return headers

    def esta_disponible(self, forzar: bool = False) -> bool:
        """Verificación real del estado del servidor mediante `/api/health` con caché TTL de 2.5s."""
        if not HTTPX_DISPONIBLE:
            return False
        ahora = time.time()
        with self._lock:
            if not forzar and self.servidor_disponible is not None and (ahora - self._ultimo_check_ts) < 2.5:
                return bool(self.servidor_disponible)
            self._ultimo_check_ts = ahora
            url_check = f"{self.base_url}/api/health"
        try:
            client = self._get_http_client()
            if client is None:
                with self._lock:
                    self.servidor_disponible = False
                return False
            r = client.get(url_check, timeout=1.0)
            if r.status_code == 200:
                datos = r.json()
                ok = isinstance(datos, dict) and datos.get("status") == "ok" and datos.get("database") == "connected"
                with self._lock:
                    self.servidor_disponible = ok
                    self._ultimo_check_ts = time.time()
                return ok
            with self._lock:
                self.servidor_disponible = False
                self._ultimo_check_ts = time.time()
            return False
        except Exception:
            with self._lock:
                self.servidor_disponible = False
                self._ultimo_check_ts = time.time()
            return False

    def _asegurar_disponibilidad(self) -> bool:
        if not HTTPX_DISPONIBLE:
            return False
        return self.esta_disponible(forzar=False)

    def sincronizar_terminal_id(self):
        """Resuelve el terminal_id real en el servidor según terminal_nombre."""
        if not self.token:
            return
        try:
            resp = self.get("/terminales", timeout=3.0)
            if resp.status_code == 200 and isinstance(resp.json(), list):
                terminales = resp.json()
                nom_buscado = (self.terminal_nombre or "").strip().upper()
                for t in terminales:
                    if str(t.get("nombre", "")).strip().upper() == nom_buscado:
                        self.terminal_id = int(t["id"])
                        return
                if self.modo == "cliente" and len(terminales) >= 2 and self.terminal_id == 1:
                    self.terminal_id = int(terminales[1]["id"])
        except Exception:
            pass

    def login(self, username, password):
        if not HTTPX_DISPONIBLE:
            return False, "httpx no está instalado en este entorno"
        try:
            data = {"usuario": username, "password": password, "terminal_id": getattr(self, "terminal_id", 1)}
            client = self._get_http_client()
            if client is not None:
                response = client.post(f"{self.base_url}/auth/login", json=data, timeout=self.timeout)
            else:
                with httpx.Client(timeout=self.timeout) as tmp_client:
                    response = tmp_client.post(f"{self.base_url}/auth/login", json=data, timeout=self.timeout)

            if response.status_code == 200:
                token_data = response.json()
                self._save_token(token_data)
                with self._lock:
                    self.servidor_disponible = True
                    self._ultimo_check_ts = time.time()
                self.sincronizar_terminal_id()
                return True, "Login exitoso"
            else:
                try:
                    msg = response.json().get("detail", "Error de autenticación")
                except Exception:
                    msg = f"Error de autenticación ({response.status_code})"
                return False, msg
        except (httpx.ConnectError, httpx.TimeoutException) as e:
            with self._lock:
                self.servidor_disponible = False
                self._ultimo_check_ts = time.time()
            return False, f"Servidor no disponible en {self.base_url}: {e}"
        except httpx.RequestError as e:
            return False, f"Error de conexión al servidor: {e}"

    def _ejecutar_request(self, method: str, endpoint: str, params=None, data=None, json_body=None, timeout=None):
        if not self._asegurar_disponibilidad():
            return DummyResponse(503, {"detail": "Servidor central no disponible"}, is_network_error=True, error_type="unavailable")
        req_timeout = self._construir_timeout(timeout)

        try:
            client = self._get_http_client()
            tmp_client = None
            if client is None:
                tmp_client = httpx.Client(timeout=req_timeout)
                client = tmp_client
            try:
                kwargs = {
                    "headers": self._get_headers(),
                    "timeout": req_timeout,
                }
                if params is not None:
                    kwargs["params"] = params
                if data is not None:
                    kwargs["data"] = data
                if json_body is not None:
                    kwargs["json"] = json_body

                resp = client.request(method.upper(), f"{self.base_url}{endpoint}", **kwargs)
                resp.is_network_error = False
                resp.error_type = None
                with self._lock:
                    self.servidor_disponible = True
                    self._ultimo_check_ts = time.time()

                # Detección y manejo resiliente de 401
                if resp.status_code == 401 and self.token and endpoint != "/auth/login":
                    nuevo_token = self._load_token()
                    with self._lock:
                        tok_actual = self.token
                    if nuevo_token and nuevo_token != tok_actual:
                        with self._lock:
                            self.token = nuevo_token
                        kwargs["headers"] = self._get_headers()
                        resp = client.request(method.upper(), f"{self.base_url}{endpoint}", **kwargs)
                    else:
                        self.clear_token()
                return resp
            finally:
                if tmp_client is not None:
                    try:
                        tmp_client.close()
                    except Exception:
                        pass
        except (httpx.TimeoutException, httpx.ConnectError) as e:
            with self._lock:
                self.servidor_disponible = False
                self._ultimo_check_ts = time.time()
            err_type = "timeout" if isinstance(e, httpx.TimeoutException) else "connect"
            code = 504 if isinstance(e, httpx.TimeoutException) else 503
            return DummyResponse(code, {"detail": f"Error comunicando con servidor central ({err_type}): {e}"}, is_network_error=True, error_type=err_type)
        except httpx.RequestError as e:
            with self._lock:
                self.servidor_disponible = False
                self._ultimo_check_ts = time.time()
            return DummyResponse(503, {"detail": f"Error de red durante la solicitud: {e}"}, is_network_error=True, error_type="network")
        except Exception as e:
            return DummyResponse(503, {"detail": str(e)}, is_network_error=True, error_type="exception")

    def get(self, endpoint, params=None, timeout=None):
        return self._ejecutar_request("GET", endpoint, params=params, timeout=timeout)

    def post(self, endpoint, data=None, json=None, params=None, timeout=None):
        return self._ejecutar_request("POST", endpoint, params=params, data=data, json_body=json, timeout=timeout)

    def put(self, endpoint, json=None, params=None, timeout=None):
        return self._ejecutar_request("PUT", endpoint, params=params, json_body=json, timeout=timeout)

    def patch(self, endpoint, json=None, params=None, timeout=None):
        return self._ejecutar_request("PATCH", endpoint, params=params, json_body=json, timeout=timeout)

    def delete(self, endpoint, params=None, timeout=None):
        return self._ejecutar_request("DELETE", endpoint, params=params, timeout=timeout)


# Instancia global
api = APIClient()
