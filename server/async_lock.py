import asyncio
from typing import Dict, Any


class LazyAsyncLock:
    """Mutex asíncrono seguro que se enlaza dinámicamente al event loop en ejecución.
    Poda automáticamente loops cerrados para evitar crecimiento en ciclos prolongados o pruebas."""

    def __init__(self):
        self._locks: Dict[Any, Any] = {}

    def _get_lock(self) -> asyncio.Lock:
        # Podar loops cerrados para evitar acumulación ni colisión de id(loop)
        cerrados = [
            k for k, (lp, _lk) in list(self._locks.items())
            if lp is not None and getattr(lp, "is_closed", lambda: False)()
        ]
        for k in cerrados:
            self._locks.pop(k, None)

        try:
            loop = asyncio.get_running_loop()
            key = id(loop)
        except RuntimeError:
            loop = None
            key = 0

        entrada = self._locks.get(key)
        if entrada is None or entrada[0] is not loop:
            lk = asyncio.Lock()
            self._locks[key] = (loop, lk)
            return lk
        return entrada[1]

    async def __aenter__(self):
        return await self._get_lock().__aenter__()

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return await self._get_lock().__aexit__(exc_type, exc_val, exc_tb)


# Lock compartido para serializar operaciones concurrentes de inventario, ventas, compras y traslados
SHARED_INVENTORY_LOCK = LazyAsyncLock()
