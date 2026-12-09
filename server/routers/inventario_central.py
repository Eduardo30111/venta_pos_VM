import asyncio
from datetime import datetime
import unicodedata
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import func, or_, and_, delete, cast, String
from sqlalchemy.exc import IntegrityError

from ..database import get_db
from ..models.producto import Producto
from ..models.servicio import Servicio
from ..models.categoria import Categoria
from ..models.proveedor import Proveedor
from ..models.venta import Venta, DetalleVenta, Pago
from ..models.inventario import (
    MovimientoInventario,
    TrasladoInventario,
    CompraInventario,
    DetalleCompra,
    InventarioOperario,
    PresentacionProducto,
    ConsumoMaterialVenta,
)
from ..models.usuario import Usuario
from ..models.terminal import Terminal
from ..models.finanzas import CuentaPorPagar
from ..models.nomina import Comision
from ..models.permiso import PermisoUsuario
from ..async_lock import SHARED_INVENTORY_LOCK
from ..schemas.inventario import (
    ArticuloCatalogoCreate,
    ArticuloCatalogoUpdate,
    TrasladoCreate,
    AjusteInventarioCreate,
    CompraCreate,
)
from ..middleware.auth import get_current_user, require_admin, require_roles, is_admin_role
from ..middleware.audit import log_audit
from ..services.venta_service import VentaService
from ..async_lock import SHARED_INVENTORY_LOCK

router = APIRouter(prefix="/inventario", tags=["inventario"])

_COMPRA_LOCK = SHARED_INVENTORY_LOCK
_TRASLADO_LOCK = SHARED_INVENTORY_LOCK
_AJUSTE_LOCK = SHARED_INVENTORY_LOCK

UNIDADES_DISCRETAS = {"Unidad", "Caja", "Paquete", "Docena", "Servicio"}


def _validar_cantidad_unidad(unidad: str, cantidad: float):
    if cantidad <= 0:
        raise HTTPException(status_code=400, detail="La cantidad debe ser mayor a cero.")
    if (unidad or "Unidad") in UNIDADES_DISCRETAS and not float(cantidad).is_integer():
        raise HTTPException(
            status_code=400,
            detail=f"La unidad '{unidad}' es discreta y no admite fracciones decimales.",
        )


async def _obtener_terminal_id_valido(db: AsyncSession, terminal_id: Optional[int] = None) -> int:
    """Devuelve un terminal_id existente y válido, creando CAJA-01 si la tabla está vacía."""
    try:
        async with db.begin_nested():
            if terminal_id:
                t_ok = (await db.execute(select(Terminal.id).where(Terminal.id == int(terminal_id)))).scalar()
                if t_ok:
                    return int(t_ok)
            t_any = (await db.execute(select(Terminal.id).order_by(Terminal.id.asc()).limit(1))).scalar()
            if t_any:
                return int(t_any)
            nuevo_term = Terminal(nombre="CAJA-01", descripcion="Caja Principal")
            db.add(nuevo_term)
            await db.flush()
            return int(nuevo_term.id)
    except Exception:
        return int(terminal_id or 1)


async def _obtener_usuario_id_valido(db: AsyncSession, usuario_id: Optional[int]) -> int:
    """Garantiza un usuario_id no nulo válido para tablas históricas con NOT NULL."""
    if usuario_id:
        u_ok = (await db.execute(select(Usuario.id).where(Usuario.id == int(usuario_id)))).scalar()
        if u_ok:
            return int(u_ok)
    u_any = (await db.execute(select(Usuario.id).order_by(Usuario.id.asc()).limit(1))).scalar()
    return int(u_any or 1)


async def _asegurar_categoria(db: AsyncSession, nombre_cat: str, tipo_cat: str = "Ambos") -> Optional[int]:
    nom = (nombre_cat or "General").strip() or "General"
    res = await db.execute(select(Categoria).where(func.lower(Categoria.nombre) == nom.lower()))
    cat = res.scalars().first()
    if cat:
        return cat.id
    nueva = Categoria(nombre=nom, tipo=tipo_cat, estado="Activo")
    db.add(nueva)
    await db.flush()
    return nueva.id


def _fmt_dt(dt_val) -> str:
    if not dt_val:
        return ""
    if isinstance(dt_val, str):
        return dt_val
    return dt_val.strftime("%Y-%m-%d %H:%M:%S")


def _producto_a_catalogo(p: Producto, prov_map: Dict[int, str], cat_map: Dict[int, str]) -> Dict[str, Any]:
    sb = float(p.stock_bodega or 0.0)
    sv = float(p.stock_vitrina or 0.0)
    st = float(p.stock or 0.0)
    if sb == 0.0 and sv == 0.0 and st > 0.0:
        sv = st
    else:
        st = round(sb + sv, 4)
    cat_nom = p.categoria or (cat_map.get(p.categoria_id, "General") if p.categoria_id else "General")
    return {
        "id": p.id,
        "codigo": p.codigo or "",
        "nombre": p.nombre or "",
        "tipo_producto": "Fisico",
        "categoria": cat_nom or "General",
        "categoria_id": p.categoria_id,
        "marca": p.marca or "",
        "codigo_barras": p.codigo_barras or "",
        "unidad_medida": p.unidad_medida or "Unidad",
        "precio": float(p.precio_venta or 0.0),
        "precio_venta": float(p.precio_venta or 0.0),
        "costo": float(p.precio_costo or 0.0),
        "precio_costo": float(p.precio_costo or 0.0),
        "stock": st,
        "stock_total": st,
        "stock_bodega": sb,
        "stock_vitrina": sv,
        "stock_minimo_bodega": float(p.stock_minimo_bodega if p.stock_minimo_bodega is not None else 5.0),
        "stock_minimo_vitrina": float(p.stock_minimo_vitrina if p.stock_minimo_vitrina is not None else 3.0),
        "proveedor_id": p.proveedor_id,
        "proveedor_nombre": prov_map.get(p.proveedor_id) if p.proveedor_id else None,
        "precio_variable": 1 if p.precio_variable else 0,
        "porcentaje_comision": float(p.porcentaje_comision or 0.0),
        "descripcion": p.descripcion or "",
        "estado": p.estado or "Activo",
        "fecha_creacion": _fmt_dt(p.created_at),
        "fecha_modificacion": _fmt_dt(p.updated_at or p.created_at),
    }


def _servicio_a_catalogo(
    s: Servicio,
    prov_map: Dict[int, str],
    cat_map: Dict[int, str],
    op_map: Optional[Dict[int, str]] = None,
) -> Dict[str, Any]:
    cat_nom = s.categoria or (cat_map.get(s.categoria_id, "Servicios") if s.categoria_id else "Servicios")
    op_id = getattr(s, "creado_por_operario_id", None)
    op_nom = op_map.get(op_id) if (op_map and op_id is not None) else None
    es_priv = bool(getattr(s, "solo_operarios", False)) or (op_id is not None)
    return {
        "id": s.id,
        "codigo": s.codigo or "",
        "nombre": s.nombre or "",
        "tipo_producto": "Servicio",
        "categoria": cat_nom or "Servicios",
        "categoria_id": s.categoria_id,
        "marca": s.marca or "",
        "codigo_barras": s.codigo_barras or "",
        "unidad_medida": s.unidad_medida or "Servicio",
        "precio": float(s.precio_venta or 0.0),
        "precio_venta": float(s.precio_venta or 0.0),
        "costo": float(s.costo_proveedor or 0.0),
        "precio_costo": float(s.costo_proveedor or 0.0),
        "stock": 0.0,
        "stock_bodega": 0.0,
        "stock_vitrina": 0.0,
        "stock_minimo_bodega": 0.0,
        "stock_minimo_vitrina": 0.0,
        "proveedor_id": s.proveedor_id,
        "proveedor_nombre": prov_map.get(s.proveedor_id) if s.proveedor_id else None,
        "precio_variable": 1 if s.precio_variable else 0,
        "porcentaje_comision": float(s.porcentaje_comision or 0.0),
        "descripcion": s.descripcion or "",
        "estado": s.estado or "Activo",
        "solo_operarios": bool(s.solo_operarios),
        "es_servicio_operario": es_priv,
        "creado_por_operario_id": op_id,
        "operario_nombre": op_nom,
        "fecha_creacion": _fmt_dt(s.created_at),
        "fecha_modificacion": _fmt_dt(s.updated_at or s.created_at),
    }


def _norm_txt(s: Any) -> str:
    if s is None:
        return ""
    return unicodedata.normalize("NFKD", str(s)).encode("ASCII", "ignore").decode("utf-8").lower().strip()


@router.get("/catalogo")
async def obtener_catalogo_endpoint(
    filtro: Optional[str] = None,
    categoria: Optional[str] = None,
    tipo: Optional[str] = None,
    solo_activos: bool = False,
    estado: Optional[str] = None,
    proveedor_id: Optional[int] = None,
    proveedor: Optional[str] = None,
    operario_id: Optional[int] = None,
    incluir_servicios_operarios: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    prov_res = await db.execute(select(Proveedor))
    prov_map = {p.id: p.nombre for p in prov_res.scalars().all()}
    cat_res = await db.execute(select(Categoria))
    cat_map = {c.id: c.nombre for c in cat_res.scalars().all()}

    rol_norm = (current_user.rol or "").strip().lower()
    es_admin = is_admin_role(current_user)
    es_operario = (not es_admin) and rol_norm in ("operario", "operador")
    items: List[Dict[str, Any]] = []

    op_map: Dict[int, str] = {}
    if incluir_servicios_operarios or es_operario or operario_id is not None:
        u_res = await db.execute(select(Usuario))
        for u_op in u_res.scalars().all():
            op_map[u_op.id] = (f"{u_op.nombre or ''} {u_op.apellidos or ''}".strip() or u_op.usuario)

    # Filtrado base por estado
    debe_ser_activo = solo_activos or (estado == "Activo")
    debe_ser_inactivo = (estado == "Inactivo")

    if (not es_operario) and (not tipo or tipo in ("Todos", "Fisico", "Producto")):
        q_prod = select(Producto)
        if debe_ser_activo:
            q_prod = q_prod.where(Producto.estado == "Activo")
        elif debe_ser_inactivo:
            q_prod = q_prod.where(Producto.estado == "Inactivo")
        elif estado == "Eliminado":
            q_prod = q_prod.where(Producto.estado == "Eliminado")
        else:
            q_prod = q_prod.where(func.lower(func.coalesce(Producto.estado, "Activo")) != "eliminado")
        res_p = await db.execute(q_prod)
        for p in res_p.scalars().all():
            items.append(_producto_a_catalogo(p, prov_map, cat_map))

    if not tipo or tipo in ("Todos", "Servicio"):
        q_serv = select(Servicio)
        if debe_ser_activo:
            q_serv = q_serv.where(Servicio.estado == "Activo")
        elif debe_ser_inactivo:
            q_serv = q_serv.where(Servicio.estado == "Inactivo")
        elif estado == "Eliminado":
            q_serv = q_serv.where(Servicio.estado == "Eliminado")
        else:
            q_serv = q_serv.where(func.lower(func.coalesce(Servicio.estado, "Activo")) != "eliminado")
        if es_operario:
            # El operario SIEMPRE ve únicamente sus propios servicios privados
            q_serv = q_serv.where(Servicio.creado_por_operario_id == current_user.id)
        elif operario_id is not None:
            q_serv = q_serv.where(Servicio.creado_por_operario_id == int(operario_id))
        elif not incluir_servicios_operarios:
            # Tanto Vendedores/Cajeros como Administradores ven por defecto solo servicios comerciales compartidos
            q_serv = q_serv.where(
                or_(Servicio.solo_operarios == False, Servicio.solo_operarios.is_(None)),
                Servicio.creado_por_operario_id.is_(None),
            )
        res_s = await db.execute(q_serv)
        for s in res_s.scalars().all():
            items.append(_servicio_a_catalogo(s, prov_map, cat_map, op_map=op_map))

    # Filtro por categoría (insensible a tildes y mayúsculas)
    if categoria and categoria != "Todas":
        cat_q = _norm_txt(categoria)
        items = [it for it in items if _norm_txt(it.get("categoria")) == cat_q]

    # Filtro por proveedor por ID o Nombre
    if proveedor_id is not None:
        items = [it for it in items if it.get("proveedor_id") == int(proveedor_id)]
    elif proveedor and proveedor != "Todos":
        prov_q = _norm_txt(proveedor)
        items = [it for it in items if _norm_txt(it.get("proveedor_nombre")) == prov_q]

    # Búsqueda universal por Nombre, Código interno, Código de barras, Categoría, Proveedor, Operario, Descripción y Marca
    if filtro and filtro.strip():
        t_q = _norm_txt(filtro)
        def _coincide(it):
            campos = (
                it.get("codigo"),
                it.get("nombre"),
                it.get("codigo_barras"),
                it.get("categoria"),
                it.get("proveedor_nombre"),
                it.get("operario_nombre"),
                it.get("descripcion"),
                it.get("marca"),
            )
            for c in campos:
                if c and t_q in _norm_txt(c):
                    return True
            return False

        items = [it for it in items if _coincide(it)]

    items.sort(key=lambda x: _norm_txt(x.get("nombre")))
    return items


@router.get("/sugerir-codigo")
async def sugerir_codigo_endpoint(
    tipo: str = "Fisico",
    prefijo: Optional[str] = None,
    separador: Optional[str] = None,
    digitos: Optional[int] = None,
    numero_inicial: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    import re
    res_p = await db.execute(select(Producto.codigo))
    res_s = await db.execute(select(Servicio.codigo))
    codigos = set(str(c).strip() for c in list(res_p.scalars().all()) + list(res_s.scalars().all()) if c)

    es_servicio = (tipo or "").strip().lower() == "servicio"
    pref = prefijo if prefijo is not None else ("S" if es_servicio else "")
    sep = separador if separador is not None else ""
    cant_dig = max(1, min(12, int(digitos or 5)))
    num_ini = max(1, int(numero_inicial or 1))

    prefix_full = f"{pref}{sep}".upper()
    max_num = num_ini - 1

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

    return {"codigo": candidato}


@router.get("/articulo/{codigo}")
async def obtener_articulo_por_codigo_endpoint(
    codigo: str,
    incluir_servicios_operarios: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    cod_clean = str(codigo or "").strip()
    prov_res = await db.execute(select(Proveedor))
    prov_map = {p.id: p.nombre for p in prov_res.scalars().all()}
    cat_res = await db.execute(select(Categoria))
    cat_map = {c.id: c.nombre for c in cat_res.scalars().all()}

    res_p = await db.execute(
        select(Producto).where(
            or_(
                Producto.codigo == cod_clean,
                Producto.codigo == cod_clean.zfill(5),
                Producto.codigo_barras == cod_clean,
            )
        )
    )
    prod = res_p.scalars().first()
    if prod:
        if str(prod.estado or "Activo").strip().lower() == "eliminado":
            raise HTTPException(status_code=404, detail=f"Artículo '{cod_clean}' no encontrado")
        return _producto_a_catalogo(prod, prov_map, cat_map)

    res_s = await db.execute(
        select(Servicio).where(
            or_(
                Servicio.codigo == cod_clean,
                Servicio.codigo_barras == cod_clean,
            )
        )
    )
    serv = res_s.scalars().first()
    if serv:
        if str(serv.estado or "Activo").strip().lower() == "eliminado":
            raise HTTPException(status_code=404, detail=f"Artículo '{cod_clean}' no encontrado")
        es_priv = bool(getattr(serv, "solo_operarios", False)) or (serv.creado_por_operario_id is not None)
        rol_norm = (current_user.rol or "").strip().lower()
        es_admin = is_admin_role(current_user)
        es_op = (not es_admin) and rol_norm in ("operario", "operador")
        if es_priv:
            if es_op and serv.creado_por_operario_id != current_user.id:
                raise HTTPException(status_code=403, detail="No tienes permiso para acceder al servicio privado de otro operario.")
            if (not es_op) and (not incluir_servicios_operarios):
                raise HTTPException(status_code=404, detail=f"Artículo '{cod_clean}' no encontrado en el catálogo comercial.")
        op_map: Dict[int, str] = {}
        if serv.creado_por_operario_id is not None:
            u_op = (await db.execute(select(Usuario).where(Usuario.id == serv.creado_por_operario_id))).scalars().first()
            if u_op:
                op_map[u_op.id] = (f"{u_op.nombre or ''} {u_op.apellidos or ''}".strip() or u_op.usuario)
        return _servicio_a_catalogo(serv, prov_map, cat_map, op_map=op_map)

    raise HTTPException(status_code=404, detail=f"Artículo '{cod_clean}' no encontrado")


def _normalizar_fecha_consulta(fecha_raw: Optional[str], campo: str = "fecha") -> Optional[str]:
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
        raise HTTPException(
            status_code=400,
            detail=f"Formato inválido en {campo}: '{fecha_raw}'. Use AAAA-MM-DD o DD/MM/AAAA.",
        )
    return norm


@router.get("/historial-ventas-producto")
async def obtener_historial_ventas_producto_endpoint(
    codigo: Optional[str] = Query(None),
    producto_id: Optional[int] = Query(None),
    tipo_producto: Optional[str] = Query(None),
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
) -> Dict[str, Any]:
    """
    Consulta de solo lectura del historial de ventas de un producto o servicio específico del catálogo.
    - Filtra exclusivamente las líneas de detalle pertenecientes al artículo consultado.
    - Respeta la fecha efectiva/operativa de la venta (Venta.fecha) sin confundirla con created_at.
    - Excluye ventas anuladas/canceladas de los totales efectivos, mostrándolas identificadas.
    - Identifica y netea devoluciones parciales o independientes sin duplicar registros.
    """
    cod_clean = str(codigo or "").strip()
    tipo_req = str(tipo_producto or "").strip().lower()

    if not cod_clean and not producto_id:
        raise HTTPException(
            status_code=400,
            detail="Debe indicar el código o identificador del producto a consultar.",
        )

    f_ini = _normalizar_fecha_consulta(fecha_inicio, "fecha inicial")
    f_fin = _normalizar_fecha_consulta(fecha_fin, "fecha final")
    if f_ini and f_fin and f_ini > f_fin:
        raise HTTPException(
            status_code=400,
            detail="La fecha inicial no puede ser mayor que la fecha final.",
        )

    cat_res = await db.execute(select(Categoria))
    cat_map = {c.id: c.nombre for c in cat_res.scalars().all()}

    prod_obj: Optional[Producto] = None
    serv_obj: Optional[Servicio] = None

    # 1. Resolver artículo oficial desde la base de datos
    if tipo_req == "servicio":
        if producto_id:
            r_s = await db.execute(select(Servicio).where(Servicio.id == int(producto_id)))
            serv_obj = r_s.scalars().first()
        if not serv_obj and cod_clean:
            r_s = await db.execute(
                select(Servicio).where(or_(Servicio.codigo == cod_clean, Servicio.codigo_barras == cod_clean))
            )
            serv_obj = r_s.scalars().first()
    elif tipo_req in ("fisico", "producto"):
        if producto_id:
            r_p = await db.execute(select(Producto).where(Producto.id == int(producto_id)))
            prod_obj = r_p.scalars().first()
        if not prod_obj and cod_clean:
            r_p = await db.execute(
                select(Producto).where(
                    or_(
                        Producto.codigo == cod_clean,
                        Producto.codigo == cod_clean.zfill(5),
                        Producto.codigo_barras == cod_clean,
                    )
                )
            )
            prod_obj = r_p.scalars().first()
    else:
        if cod_clean:
            r_p = await db.execute(
                select(Producto).where(
                    or_(
                        Producto.codigo == cod_clean,
                        Producto.codigo == cod_clean.zfill(5),
                        Producto.codigo_barras == cod_clean,
                    )
                )
            )
            prod_obj = r_p.scalars().first()
            if not prod_obj:
                r_s = await db.execute(
                    select(Servicio).where(or_(Servicio.codigo == cod_clean, Servicio.codigo_barras == cod_clean))
                )
                serv_obj = r_s.scalars().first()
        elif producto_id:
            r_p = await db.execute(select(Producto).where(Producto.id == int(producto_id)))
            prod_obj = r_p.scalars().first()
            if not prod_obj:
                r_s = await db.execute(select(Servicio).where(Servicio.id == int(producto_id)))
                serv_obj = r_s.scalars().first()

    if prod_obj:
        art_id = prod_obj.id
        art_cod = prod_obj.codigo or cod_clean
        art_nom = prod_obj.nombre or ""
        art_cat = prod_obj.categoria or (cat_map.get(prod_obj.categoria_id, "General") if prod_obj.categoria_id else "General") or "General"
        art_tipo = "Fisico"
        art_unid = prod_obj.unidad_medida or "Unidad"
        art_precio = float(prod_obj.precio_venta or 0.0)
    elif serv_obj:
        art_id = serv_obj.id
        art_cod = serv_obj.codigo or cod_clean
        art_nom = serv_obj.nombre or ""
        art_cat = serv_obj.categoria or (cat_map.get(serv_obj.categoria_id, "Servicios") if serv_obj.categoria_id else "Servicios") or "Servicios"
        art_tipo = "Servicio"
        art_unid = serv_obj.unidad_medida or "Servicio"
        art_precio = float(serv_obj.precio_venta or 0.0)
    else:
        raise HTTPException(
            status_code=404,
            detail=f"El artículo '{cod_clean or producto_id}' no existe en el catálogo de la base de datos.",
        )

    producto_info = {
        "id": art_id,
        "codigo": art_cod,
        "nombre": art_nom,
        "categoria": art_cat,
        "tipo_producto": art_tipo,
        "unidad_medida": art_unid,
        "precio_actual": art_precio,
    }

    # 2. Expresión dialect-agnostic (SQLite + PostgreSQL) para fecha real de venta
    fecha_efectiva_expr = func.substr(
        func.coalesce(
            func.nullif(func.trim(Venta.fecha), ""),
            cast(Venta.created_at, String),
        ),
        1,
        10,
    )

    if art_tipo == "Servicio":
        cond_item = and_(
            func.lower(func.coalesce(DetalleVenta.tipo_item, "")) == "servicio",
            or_(
                DetalleVenta.item_id == art_id,
                DetalleVenta.item_codigo == art_cod,
            ),
        )
    else:
        cods_equiv = {art_cod}
        if cod_clean:
            cods_equiv.add(cod_clean)
        if art_cod.isdigit():
            cods_equiv.add(art_cod.zfill(5))
            cods_equiv.add(str(int(art_cod)))
        cond_item = and_(
            func.lower(func.coalesce(DetalleVenta.tipo_item, "producto")).in_(
                ["producto", "fisico", "productos", ""]
            ),
            or_(
                DetalleVenta.item_id == art_id,
                DetalleVenta.item_codigo.in_(list(cods_equiv)),
            ),
        )

    q_ventas = (
        select(DetalleVenta, Venta, fecha_efectiva_expr.label("fecha_efectiva"))
        .join(Venta, DetalleVenta.venta_id == Venta.id)
        .where(
            cond_item,
            func.lower(func.coalesce(Venta.estado, "completada")) != "pendiente_caja",
        )
    )
    if f_ini:
        q_ventas = q_ventas.where(fecha_efectiva_expr >= f_ini)
    if f_fin:
        q_ventas = q_ventas.where(fecha_efectiva_expr <= f_fin)

    q_ventas = q_ventas.order_by(
        fecha_efectiva_expr.desc(),
        Venta.hora.desc(),
        Venta.id.desc(),
        DetalleVenta.id.asc(),
    )

    res_rows = (await db.execute(q_ventas)).all()

    venta_ids = list({v.id for _, v, _ in res_rows})
    user_ids = list({v.usuario_id for _, v, _ in res_rows if v.usuario_id})

    users_map: Dict[int, str] = {}
    if user_ids:
        u_res = await db.execute(select(Usuario).where(Usuario.id.in_(user_ids)))
        for u in u_res.scalars().all():
            users_map[u.id] = (f"{u.nombre or ''} {u.apellidos or ''}".strip() or u.usuario)

    pagos_por_venta: Dict[int, List[Pago]] = {}
    if venta_ids:
        p_res = await db.execute(select(Pago).where(Pago.venta_id.in_(venta_ids)).order_by(Pago.id.asc()))
        for pg in p_res.scalars().all():
            pagos_por_venta.setdefault(pg.venta_id, []).append(pg)

    registros: List[Dict[str, Any]] = []
    seen_detalle_ids = set()
    facturas_conocidas = set()

    unidades_efectivas = 0.0
    dinero_efectivo = 0.0
    ventas_efectivas_ids = set()
    transacciones_anuladas = set()

    estados_anulados = {"anulada", "anulado", "cancelada", "cancelado"}
    estados_devolucion = {"devuelta", "devuelto", "devolucion", "devolución", "reversada", "reversado"}

    for det, vta, f_ef in res_rows:
        if det.id in seen_detalle_ids:
            continue
        seen_detalle_ids.add(det.id)

        num_fac = (vta.numero or f"V-{vta.id:06d}").strip()
        facturas_conocidas.add(num_fac.upper())

        hora_ef = (vta.hora or "").strip()
        if not hora_ef and vta.created_at:
            hora_ef = vta.created_at.strftime("%H:%M:%S")

        vendedor = (vta.operario_nombre or "").strip()
        if not vendedor:
            vendedor = users_map.get(vta.usuario_id, f"Usuario #{vta.usuario_id}") if vta.usuario_id else "Administrador"

        pags_v = pagos_por_venta.get(vta.id, [])
        met_principal = (vta.metodo_pago_principal or "").strip()
        if pags_v:
            metodos_unicos = []
            for p in pags_v:
                m_nom = (p.metodo or "").strip()
                if m_nom and m_nom not in metodos_unicos:
                    metodos_unicos.append(m_nom)
            if len(metodos_unicos) > 1:
                metodo_display = f"Mixto ({' + '.join(metodos_unicos)})"
            elif len(metodos_unicos) == 1:
                metodo_display = metodos_unicos[0]
            else:
                metodo_display = met_principal or "Efectivo"
        else:
            metodo_display = met_principal or "Efectivo"

        cant = float(det.cantidad or 0.0)
        precio_unit = round(float(det.precio_vendido if det.precio_vendido is not None else (det.precio_original or 0.0)), 2)
        sub_raw = round(float(det.subtotal or 0.0), 2)
        desc_det = round(float(det.descuento or 0.0), 2)
        bruto_linea = round(precio_unit * abs(cant), 2)

        if desc_det > 0:
            descuento_linea = desc_det
            if abs((bruto_linea - descuento_linea) - abs(sub_raw)) <= 0.05:
                total_linea = abs(sub_raw)
            elif abs(bruto_linea - abs(sub_raw)) <= 0.05:
                total_linea = max(0.0, round(abs(sub_raw) - descuento_linea, 2))
            else:
                total_linea = abs(sub_raw)
        elif float(vta.descuento or 0.0) > 0 and float(vta.subtotal or 0.0) > 0 and abs(sub_raw) > 0:
            prop = min(1.0, abs(sub_raw) / float(vta.subtotal))
            descuento_linea = round(float(vta.descuento) * prop, 2)
            if abs(float(vta.subtotal) - float(vta.descuento) - float(vta.total or 0.0)) <= 0.05 and abs(bruto_linea - abs(sub_raw)) <= 0.05:
                total_linea = max(0.0, round(abs(sub_raw) - descuento_linea, 2))
            else:
                total_linea = abs(sub_raw)
        else:
            descuento_linea = 0.0
            total_linea = abs(sub_raw)

        est_raw = (vta.estado or "Completada").strip()
        est_low = est_raw.lower()

        es_anulada = est_low in estados_anulados
        es_dev_estado = est_low in estados_devolucion
        es_dev_linea = cant < 0 or sub_raw < 0

        if es_anulada:
            tipo_op = "ANULADA"
            estado_display = "Anulada"
            es_efectiva = False
            transacciones_anuladas.add(vta.id)
            cant_out = abs(cant)
            tot_out = total_linea
        elif es_dev_estado:
            tipo_op = "DEVOLUCION"
            estado_display = "Devuelta"
            es_efectiva = False
            transacciones_anuladas.add(vta.id)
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
            estado_display = est_raw
            es_efectiva = True
            cant_out = cant
            tot_out = total_linea
            unidades_efectivas = round(unidades_efectivas + cant_out, 4)
            dinero_efectivo = round(dinero_efectivo + tot_out, 2)
            ventas_efectivas_ids.add(vta.id)

        registros.append(
            {
                "detalle_id": det.id,
                "venta_id": vta.id,
                "fecha": f_ef or "",
                "hora": hora_ef,
                "numero_factura": num_fac,
                "cantidad": cant_out,
                "unidad_medida": art_unid,
                "precio_unitario": precio_unit,
                "descuento": descuento_linea,
                "total_vendido": tot_out,
                "metodo_pago": metodo_display,
                "vendedor": vendedor,
                "estado": estado_display,
                "tipo_operacion": tipo_op,
                "es_efectiva": es_efectiva,
                "motivo_anulacion": vta.motivo_anulacion or "",
            }
        )

    # 3. Incluir devoluciones parciales/independientes en Kárdex (excluyendo ANULACION-* y EDIT-REV-* ya reflejadas en Venta)
    if art_tipo == "Fisico":
        f_mov_expr = func.substr(
            func.coalesce(
                func.nullif(func.trim(MovimientoInventario.fecha), ""),
                cast(MovimientoInventario.created_at, String),
            ),
            1,
            10,
        )
        q_dev = select(MovimientoInventario, f_mov_expr.label("f_mov")).where(
            MovimientoInventario.producto_id == art_id,
            func.upper(func.coalesce(MovimientoInventario.tipo, MovimientoInventario.tipo_movimiento, "")) == "DEVOLUCION_VENTA",
        )
        if f_ini:
            q_dev = q_dev.where(f_mov_expr >= f_ini)
        if f_fin:
            q_dev = q_dev.where(f_mov_expr <= f_fin)
        q_dev = q_dev.order_by(f_mov_expr.desc(), MovimientoInventario.id.desc())

        res_devs = (await db.execute(q_dev)).all()
        for mov, f_m in res_devs:
            ref_up = (mov.referencia or "").strip().upper()
            obs_up = (mov.observacion or mov.observaciones or "").strip().upper()
            # Excluir reversos internos por anulación completa o edición in-place de factura
            if (
                ref_up.startswith("ANULACION-")
                or ref_up.startswith("EDIT-REV-")
                or "ANULACIÓN DE VENTA" in obs_up
                or "ANULACION DE VENTA" in obs_up
                or "REVERSO POR EDICIÓN" in obs_up
                or "REVERSO POR EDICION" in obs_up
            ):
                continue

            cant_dev = abs(float(mov.cantidad or 0.0))
            if cant_dev <= 0:
                continue
            pu_match = None
            for reg_prev in registros:
                fac_prev = str(reg_prev.get("numero_factura") or "").upper()
                if fac_prev and fac_prev in ref_up:
                    pu_match = float(reg_prev.get("precio_unitario") or 0.0)
                    break
            pu_dev = round(float(pu_match if pu_match is not None else (art_precio or mov.costo_unitario or 0.0)), 2)
            val_dev = round(pu_dev * cant_dev, 2)
            h_mov = (mov.hora or "").strip()
            if not h_mov and mov.created_at:
                h_mov = mov.created_at.strftime("%H:%M:%S")
            usu_dev = (mov.usuario_nombre or mov.usuario or "").strip() or "Administrador"
            ref_disp = (mov.referencia or f"DEV-{mov.id:05d}").strip()

            unidades_efectivas = round(unidades_efectivas - cant_dev, 4)
            dinero_efectivo = round(dinero_efectivo - val_dev, 2)

            registros.append(
                {
                    "detalle_id": f"DEV-{mov.id}",
                    "venta_id": None,
                    "fecha": f_m or "",
                    "hora": h_mov,
                    "numero_factura": ref_disp,
                    "cantidad": -cant_dev,
                    "unidad_medida": mov.unidad_medida or art_unid,
                    "precio_unitario": pu_dev,
                    "descuento": 0.0,
                    "total_vendido": -val_dev,
                    "metodo_pago": "Devolución",
                    "vendedor": usu_dev,
                    "estado": "Devolución",
                    "tipo_operacion": "DEVOLUCION",
                    "es_efectiva": True,
                    "motivo_anulacion": mov.observacion or mov.observaciones or "",
                }
            )

        if res_devs:
            registros.sort(
                key=lambda r: (r.get("fecha") or "", r.get("hora") or "", str(r.get("numero_factura") or "")),
                reverse=True,
            )

    return {
        "producto": producto_info,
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


@router.get("/existe-codigo-barras")
async def existe_codigo_barras_endpoint(
    codigo_barras: str,
    excluir_id: Optional[int] = None,
    excluir_codigo: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    cb = (codigo_barras or "").strip()
    if not cb:
        return {"existe": False}
    q_p = select(Producto).where(Producto.codigo_barras == cb)
    if excluir_id is not None:
        q_p = q_p.where(Producto.id != excluir_id)
    if excluir_codigo:
        q_p = q_p.where(Producto.codigo != excluir_codigo)
    r_p = await db.execute(q_p)
    if r_p.scalars().first():
        return {"existe": True}
    q_s = select(Servicio).where(Servicio.codigo_barras == cb)
    if excluir_codigo:
        q_s = q_s.where(Servicio.codigo != excluir_codigo)
    r_s = await db.execute(q_s)
    return {"existe": r_s.scalars().first() is not None}


@router.post("/articulo")
async def crear_articulo_endpoint(
    datos: ArticuloCatalogoCreate,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    codigo = str(datos.codigo or "").strip()
    nombre = str(datos.nombre or "").strip()
    tipo = str(datos.tipo_producto or "Fisico").strip()
    rol_norm = (current_user.rol or "").strip().lower()
    if not is_admin_role(current_user):
        if not (rol_norm in ("operario", "operador") and tipo == "Servicio"):
            raise HTTPException(
                status_code=403,
                detail="Operación restringida: solo un administrador puede crear productos físicos o servicios globales.",
            )
    if not codigo:
        raise HTTPException(status_code=400, detail="El código SKU es obligatorio.")
    if not nombre:
        raise HTTPException(status_code=400, detail="El nombre del artículo es obligatorio.")
    if tipo != "Servicio" and float(datos.precio or 0.0) < 0:
        raise HTTPException(status_code=400, detail="El precio de venta no puede ser negativo.")

    # Unicidad global de SKU entre Productos y Servicios
    dup_p = await db.execute(select(Producto.id).where(Producto.codigo == codigo))
    dup_s = await db.execute(select(Servicio.id).where(Servicio.codigo == codigo))
    if dup_p.scalars().first() or dup_s.scalars().first():
        raise HTTPException(
            status_code=409,
            detail=f"Ya existe un artículo con el código '{codigo}'. Los códigos deben ser únicos.",
        )

    cb_clean = (datos.codigo_barras or "").strip() or None
    if cb_clean:
        dup_cb_p = await db.execute(select(Producto.id).where(Producto.codigo_barras == cb_clean))
        dup_cb_s = await db.execute(select(Servicio.id).where(Servicio.codigo_barras == cb_clean))
        if dup_cb_p.scalars().first() or dup_cb_s.scalars().first():
            raise HTTPException(
                status_code=409,
                detail=f"El código de barras '{cb_clean}' ya está asignado a otro artículo.",
            )

    cat_nom = (datos.categoria or ("Servicios" if tipo == "Servicio" else "General")).strip()
    cat_id = await _asegurar_categoria(db, cat_nom, "Servicio" if tipo == "Servicio" else "Producto")
    pct_com = max(0.0, min(100.0, float(datos.porcentaje_comision or 0.0)))
    usuario_nom = (f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario)
    ahora = datetime.now()
    f_str = ahora.strftime("%Y-%m-%d")
    h_str = ahora.strftime("%H:%M:%S")

    if tipo == "Servicio":
        rol_norm = (current_user.rol or "").strip().lower()
        nuevo_serv = Servicio(
            codigo=codigo,
            nombre=nombre,
            descripcion=datos.descripcion or "",
            categoria_id=cat_id,
            categoria=cat_nom,
            marca=datos.marca or "",
            codigo_barras=cb_clean,
            unidad_medida=datos.unidad_medida or "Servicio",
            precio_venta=float(datos.precio or 0.0),
            tipo_servicio="Proveedor" if datos.proveedor_id else "Interno",
            proveedor_id=datos.proveedor_id,
            costo_proveedor=float(datos.costo or 0.0),
            porcentaje_comision=pct_com,
            genera_comision=True,
            precio_variable=bool(datos.precio_variable),
            solo_operarios=(rol_norm in ("operario", "operador")),
            creado_por_operario_id=(current_user.id if rol_norm in ("operario", "operador") else None),
            estado=datos.estado or "Activo",
        )
        db.add(nuevo_serv)
        await db.commit()
        await db.refresh(nuevo_serv)
        await log_audit(
            db,
            current_user.id,
            usuario_nom,
            None,
            None,
            "CREAR",
            "SERVICIOS",
            "servicios",
            str(nuevo_serv.id),
            valor_nuevo=datos.model_dump(),
        )
        return {"id": nuevo_serv.id, "codigo": nuevo_serv.codigo, "nombre": nuevo_serv.nombre, "tipo_producto": "Servicio"}

    sb = max(0.0, float(datos.stock_bodega or 0.0))
    sv = max(0.0, float(datos.stock_vitrina or 0.0))
    st_tot = round(sb + sv, 4)
    costo_val = max(0.0, float(datos.costo or 0.0))
    unidad_med = (datos.unidad_medida or "Unidad").strip() or "Unidad"

    nuevo_prod = Producto(
        codigo=codigo,
        nombre=nombre,
        descripcion=datos.descripcion or "",
        categoria_id=cat_id,
        categoria=cat_nom,
        marca=datos.marca or "",
        unidad_medida=unidad_med,
        precio_costo=costo_val,
        precio_venta=float(datos.precio or 0.0),
        stock=st_tot,
        stock_minimo=float(datos.stock_minimo_vitrina or 3.0),
        stock_bodega=sb,
        stock_vitrina=sv,
        stock_minimo_bodega=float(datos.stock_minimo_bodega if datos.stock_minimo_bodega is not None else 5.0),
        stock_minimo_vitrina=float(datos.stock_minimo_vitrina if datos.stock_minimo_vitrina is not None else 3.0),
        proveedor_id=datos.proveedor_id,
        codigo_barras=cb_clean,
        precio_variable=bool(datos.precio_variable),
        porcentaje_comision=pct_com,
        estado=datos.estado or "Activo",
    )
    db.add(nuevo_prod)
    await db.flush()

    term_id = await _obtener_terminal_id_valido(db)
    uid_mov = await _obtener_usuario_id_valido(db, getattr(current_user, "id", None))

    if sb > 0:
        db.add(
            MovimientoInventario(
                fecha=f_str,
                hora=h_str,
                producto_id=nuevo_prod.id,
                codigo_producto=codigo,
                nombre_producto=nombre,
                tipo="ENTRADA_INICIAL",
                cantidad=sb,
                unidad_medida=unidad_med,
                ubicacion_origen="PROVEEDOR",
                ubicacion_destino="BODEGA",
                stock_anterior=0.0,
                stock_nuevo=sb,
                stock_origen_ant=0.0,
                stock_origen_des=0.0,
                stock_destino_ant=0.0,
                stock_destino_des=sb,
                costo_unitario=costo_val,
                valor_total=round(sb * costo_val, 2),
                referencia="ALTA-CATALOGO",
                usuario_id=uid_mov,
                usuario_nombre=usuario_nom,
                terminal_id=term_id,
                observacion="Stock inicial de apertura en Bodega",
                estado="Completado",
            )
        )
    if sv > 0:
        db.add(
            MovimientoInventario(
                fecha=f_str,
                hora=h_str,
                producto_id=nuevo_prod.id,
                codigo_producto=codigo,
                nombre_producto=nombre,
                tipo="ENTRADA_INICIAL",
                cantidad=sv,
                unidad_medida=unidad_med,
                ubicacion_origen="PROVEEDOR",
                ubicacion_destino="VITRINA",
                stock_anterior=sb,
                stock_nuevo=st_tot,
                stock_origen_ant=0.0,
                stock_origen_des=0.0,
                stock_destino_ant=0.0,
                stock_destino_des=sv,
                costo_unitario=costo_val,
                valor_total=round(sv * costo_val, 2),
                referencia="ALTA-CATALOGO",
                usuario_id=uid_mov,
                usuario_nombre=usuario_nom,
                terminal_id=term_id,
                observacion="Stock inicial de apertura en Vitrina",
                estado="Completado",
            )
        )

    await db.commit()
    await db.refresh(nuevo_prod)
    await log_audit(
        db,
        current_user.id,
        usuario_nom,
        None,
        None,
        "CREAR",
        "PRODUCTOS",
        "productos",
        str(nuevo_prod.id),
        valor_nuevo=datos.model_dump(),
    )
    return {"id": nuevo_prod.id, "codigo": nuevo_prod.codigo, "nombre": nuevo_prod.nombre, "tipo_producto": "Fisico"}


async def _resolver_articulo_existente(db: AsyncSession, id_o_codigo: str, tipo_hint: Optional[str] = None):
    key = str(id_o_codigo or "").strip()
    # Primero por código exacto (inequívoco entre productos y servicios)
    r_p_cod = await db.execute(select(Producto).where(Producto.codigo == key))
    p_cod = r_p_cod.scalars().first()
    if p_cod:
        return "Fisico", p_cod

    r_s_cod = await db.execute(select(Servicio).where(Servicio.codigo == key))
    s_cod = r_s_cod.scalars().first()
    if s_cod:
        return "Servicio", s_cod

    # Si es numérico y no coincidió con SKU exacto, buscar por ID según tipo_hint
    if key.isdigit():
        num_id = int(key)
        if tipo_hint == "Servicio":
            r_s = await db.execute(select(Servicio).where(Servicio.id == num_id))
            s_obj = r_s.scalars().first()
            if s_obj:
                return "Servicio", s_obj
        r_p = await db.execute(select(Producto).where(Producto.id == num_id))
        p_obj = r_p.scalars().first()
        if p_obj:
            return "Fisico", p_obj
        r_s2 = await db.execute(select(Servicio).where(Servicio.id == num_id))
        s_obj2 = r_s2.scalars().first()
        if s_obj2:
            return "Servicio", s_obj2

    return None, None


@router.put("/articulo/{id_o_codigo}")
async def actualizar_articulo_endpoint(
    id_o_codigo: str,
    datos: ArticuloCatalogoUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    cambios = datos.model_dump(exclude_unset=True)
    tipo_actual, obj = await _resolver_articulo_existente(db, id_o_codigo, cambios.get("tipo_producto"))
    if not obj:
        raise HTTPException(status_code=404, detail=f"Artículo '{id_o_codigo}' no encontrado.")

    rol_norm = (current_user.rol or "").strip().lower()
    if not is_admin_role(current_user):
        if not (tipo_actual == "Servicio" and rol_norm in ("operario", "operador") and obj.creado_por_operario_id == current_user.id):
            raise HTTPException(
                status_code=403,
                detail="Operación restringida: solo un administrador puede editar artículos del catálogo.",
            )

    usuario_nom = (f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario)

    if "codigo_barras" in cambios and cambios["codigo_barras"]:
        cb_new = str(cambios["codigo_barras"]).strip()
        q_p = select(Producto.id).where(Producto.codigo_barras == cb_new)
        q_s = select(Servicio.id).where(Servicio.codigo_barras == cb_new)
        if tipo_actual == "Fisico":
            q_p = q_p.where(Producto.id != obj.id)
        else:
            q_s = q_s.where(Servicio.id != obj.id)
        if (await db.execute(q_p)).scalars().first() or (await db.execute(q_s)).scalars().first():
            raise HTTPException(status_code=409, detail=f"El código de barras '{cb_new}' ya está en uso.")

    if tipo_actual == "Fisico":
        if "nombre" in cambios and cambios["nombre"] is not None:
            obj.nombre = cambios["nombre"].strip()
        if "precio" in cambios and cambios["precio"] is not None:
            obj.precio_venta = float(cambios["precio"])
        if "costo" in cambios and cambios["costo"] is not None:
            obj.precio_costo = float(cambios["costo"])
        if "categoria" in cambios and cambios["categoria"] is not None:
            cat_nom = cambios["categoria"].strip() or "General"
            obj.categoria = cat_nom
            obj.categoria_id = await _asegurar_categoria(db, cat_nom, "Producto")
        if "marca" in cambios and cambios["marca"] is not None:
            obj.marca = cambios["marca"].strip()
        if "codigo_barras" in cambios:
            obj.codigo_barras = (cambios["codigo_barras"] or "").strip() or None
        if "unidad_medida" in cambios and cambios["unidad_medida"] is not None:
            obj.unidad_medida = cambios["unidad_medida"].strip() or "Unidad"
        if "descripcion" in cambios and cambios["descripcion"] is not None:
            obj.descripcion = cambios["descripcion"].strip()
        if "proveedor_id" in cambios:
            obj.proveedor_id = cambios["proveedor_id"]
        if "estado" in cambios and cambios["estado"] is not None:
            obj.estado = cambios["estado"].strip()
        if "stock_minimo_bodega" in cambios and cambios["stock_minimo_bodega"] is not None:
            obj.stock_minimo_bodega = float(cambios["stock_minimo_bodega"])
        if "stock_minimo_vitrina" in cambios and cambios["stock_minimo_vitrina"] is not None:
            obj.stock_minimo_vitrina = float(cambios["stock_minimo_vitrina"])
            obj.stock_minimo = float(cambios["stock_minimo_vitrina"])
        if "precio_variable" in cambios and cambios["precio_variable"] is not None:
            obj.precio_variable = bool(cambios["precio_variable"])
        if "porcentaje_comision" in cambios and cambios["porcentaje_comision"] is not None:
            obj.porcentaje_comision = max(0.0, min(100.0, float(cambios["porcentaje_comision"])))

        await db.commit()
        await db.refresh(obj)
        await log_audit(
            db, current_user.id, usuario_nom, None, None, "EDITAR", "PRODUCTOS", "productos", str(obj.id), valor_nuevo=cambios
        )
        return {"ok": True, "id": obj.id, "codigo": obj.codigo, "nombre": obj.nombre}

    else:
        if "nombre" in cambios and cambios["nombre"] is not None:
            obj.nombre = cambios["nombre"].strip()
        if "precio" in cambios and cambios["precio"] is not None:
            obj.precio_venta = float(cambios["precio"])
        if "costo" in cambios and cambios["costo"] is not None:
            obj.costo_proveedor = float(cambios["costo"])
        if "categoria" in cambios and cambios["categoria"] is not None:
            cat_nom = cambios["categoria"].strip() or "Servicios"
            obj.categoria = cat_nom
            obj.categoria_id = await _asegurar_categoria(db, cat_nom, "Servicio")
        if "marca" in cambios and cambios["marca"] is not None:
            obj.marca = cambios["marca"].strip()
        if "codigo_barras" in cambios:
            obj.codigo_barras = (cambios["codigo_barras"] or "").strip() or None
        if "unidad_medida" in cambios and cambios["unidad_medida"] is not None:
            obj.unidad_medida = cambios["unidad_medida"].strip() or "Servicio"
        if "descripcion" in cambios and cambios["descripcion"] is not None:
            obj.descripcion = cambios["descripcion"].strip()
        if "proveedor_id" in cambios:
            obj.proveedor_id = cambios["proveedor_id"]
            obj.tipo_servicio = "Proveedor" if cambios["proveedor_id"] else "Interno"
        if "estado" in cambios and cambios["estado"] is not None:
            obj.estado = cambios["estado"].strip()
        if "precio_variable" in cambios and cambios["precio_variable"] is not None:
            obj.precio_variable = bool(cambios["precio_variable"])
        if "porcentaje_comision" in cambios and cambios["porcentaje_comision"] is not None:
            obj.porcentaje_comision = max(0.0, min(100.0, float(cambios["porcentaje_comision"])))

        await db.commit()
        await db.refresh(obj)
        await log_audit(
            db, current_user.id, usuario_nom, None, None, "EDITAR", "SERVICIOS", "servicios", str(obj.id), valor_nuevo=cambios
        )
        return {"ok": True, "id": obj.id, "codigo": obj.codigo, "nombre": obj.nombre}


@router.patch("/articulo/{id_o_codigo}/estado")
async def cambiar_estado_articulo_endpoint(
    id_o_codigo: str,
    estado: str = Query(...),
    tipo_producto: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    tipo_actual, obj = await _resolver_articulo_existente(db, id_o_codigo, tipo_producto)
    if not obj:
        raise HTTPException(status_code=404, detail=f"Artículo '{id_o_codigo}' no encontrado.")
    rol_norm = (current_user.rol or "").strip().lower()
    if not is_admin_role(current_user):
        if not (tipo_actual == "Servicio" and rol_norm in ("operario", "operador") and obj.creado_por_operario_id == current_user.id):
            raise HTTPException(
                status_code=403,
                detail="Operación restringida: solo un administrador o el operario creador puede cambiar el estado.",
            )
    est_ant = obj.estado
    obj.estado = estado
    usuario_nom = (f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario)
    await log_audit(
        db=db,
        modulo="INVENTARIO",
        accion="ESTADO_ARTICULO",
        entidad_id=obj.id,
        usuario_id=current_user.id,
        usuario_nombre=usuario_nom,
        valor_anterior={"codigo": obj.codigo, "estado": est_ant},
        valor_nuevo={"codigo": obj.codigo, "estado": estado},
        auto_commit=False,
    )
    await db.commit()
    return {"ok": True, "codigo": obj.codigo, "estado": obj.estado}


async def _contar_referencias_historicas_articulo(
    db: AsyncSession,
    tipo_actual: str,
    obj: Any,
) -> Dict[str, int]:
    """Cuenta referencias históricas/financieras de un producto o servicio para proteger trazabilidad."""
    if tipo_actual == "Servicio":
        cnt_ventas = int(
            (
                await db.execute(
                    select(func.count(DetalleVenta.id)).where(
                        DetalleVenta.item_id == obj.id,
                        func.lower(func.coalesce(DetalleVenta.tipo_item, "")) == "servicio",
                    )
                )
            ).scalar()
            or 0
        )
        cnt_com = int(
            (await db.execute(select(func.count(Comision.id)).where(Comision.servicio_id == obj.id))).scalar()
            or 0
        )
        return {
            "ventas_historicas": cnt_ventas,
            "comisiones": cnt_com,
        }

    cnt_ventas = int(
        (
            await db.execute(
                select(func.count(DetalleVenta.id)).where(
                    DetalleVenta.item_id == obj.id,
                    func.lower(func.coalesce(DetalleVenta.tipo_item, "")).in_(("producto", "fisico")),
                )
            )
        ).scalar()
        or 0
    )
    cnt_kardex = int(
        (await db.execute(select(func.count(MovimientoInventario.id)).where(MovimientoInventario.producto_id == obj.id))).scalar()
        or 0
    )
    cnt_compras = int(
        (await db.execute(select(func.count(DetalleCompra.id)).where(DetalleCompra.producto_id == obj.id))).scalar()
        or 0
    )
    cnt_traslados = int(
        (await db.execute(select(func.count(TrasladoInventario.id)).where(TrasladoInventario.producto_id == obj.id))).scalar()
        or 0
    )
    cnt_inv_op = int(
        (await db.execute(select(func.count(InventarioOperario.id)).where(InventarioOperario.producto_id == obj.id))).scalar()
        or 0
    )
    cnt_pres = int(
        (await db.execute(select(func.count(PresentacionProducto.id)).where(PresentacionProducto.producto_id == obj.id))).scalar()
        or 0
    )
    cnt_cons = int(
        (await db.execute(select(func.count(ConsumoMaterialVenta.id)).where(ConsumoMaterialVenta.producto_id == obj.id))).scalar()
        or 0
    )
    cnt_com = int(
        (await db.execute(select(func.count(Comision.id)).where(Comision.producto_id == obj.id))).scalar()
        or 0
    )
    return {
        "ventas_historicas": cnt_ventas,
        "movimientos_kardex": cnt_kardex,
        "compras_historicas": cnt_compras,
        "traslados_historicos": cnt_traslados,
        "inventario_operarios": cnt_inv_op,
        "presentaciones": cnt_pres,
        "consumos_material": cnt_cons,
        "comisiones": cnt_com,
    }


async def eliminar_articulo_con_historial(
    db: AsyncSession,
    tipo_actual: str,
    obj: Any,
    current_user: Usuario,
    motivo: Optional[str] = None,
    estado_logico: str = "Eliminado",
    modulo_audit: str = "INVENTARIO",
) -> Dict[str, Any]:
    """
    Elimina de forma segura un producto o servicio:
    - Si posee historial o dependencias financieras/inventario, realiza eliminación lógica permanente
      (estado='Eliminado' o estado_logico), conservando facturas, movimientos, compras y contabilidad.
    - Si no posee referencias históricas ni dependencias, realiza eliminación física controlada sin cascadas destructivas.
    """
    refs = await _contar_referencias_historicas_articulo(db, tipo_actual, obj)
    total_refs = sum(refs.values())
    usuario_nom = (f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario)
    motivo_limpio = (motivo or "").strip() or None
    fecha_elim = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tabla = "servicios" if tipo_actual == "Servicio" else "productos"
    snap_ant = {
        "codigo": getattr(obj, "codigo", None),
        "nombre": getattr(obj, "nombre", None),
        "tipo_producto": tipo_actual,
        "estado": getattr(obj, "estado", "Activo"),
        "precio_venta": float(getattr(obj, "precio_venta", 0.0) or 0.0),
        "costo_unitario": float(getattr(obj, "costo_unitario", 0.0) or 0.0),
    }

    if total_refs > 0:
        obj.estado = estado_logico
        await log_audit(
            db=db,
            usuario_id=current_user.id,
            usuario_nombre=usuario_nom,
            terminal_id=None,
            terminal_nombre="Terminal",
            accion="ELIMINAR_LOGICO",
            modulo=modulo_audit,
            tabla_afectada=tabla,
            registro_id=str(obj.id),
            valor_anterior=snap_ant,
            valor_nuevo={
                "estado": estado_logico,
                "codigo": snap_ant["codigo"],
                "nombre": snap_ant["nombre"],
                "motivo": motivo_limpio,
                "fecha_eliminacion": fecha_elim,
                "referencias_historicas": refs,
            },
            descripcion=(
                f"Eliminación lógica ({estado_logico}) de '{snap_ant['nombre']}' ({snap_ant['codigo']}) "
                f"conservando {total_refs} referencia(s) histórica(s)."
                + (f" Motivo: {motivo_limpio}" if motivo_limpio else "")
            ),
            auto_commit=False,
        )
        await db.commit()
        return {
            "ok": True,
            "id": obj.id,
            "codigo": snap_ant["codigo"],
            "nombre": snap_ant["nombre"],
            "tipo_producto": tipo_actual,
            "estado": estado_logico,
            "accion": "ELIMINADO_LOGICO",
            "eliminacion_logica": True,
            "desactivado": True,
            "motivo": motivo_limpio,
            "fecha_eliminacion": fecha_elim,
            "eliminado_por": usuario_nom,
            "referencias_historicas": refs,
            "message": (
                f"'{snap_ant['nombre']}' ({snap_ant['codigo']}) fue retirado de los catálogos activos "
                f"conservando su historial financiero ({total_refs} registro(s) asociado(s))."
            ),
        }

    obj_id = obj.id
    await db.delete(obj)
    await log_audit(
        db=db,
        usuario_id=current_user.id,
        usuario_nombre=usuario_nom,
        terminal_id=None,
        terminal_nombre="Terminal",
        accion="ELIMINAR_DEFINITIVO",
        modulo=modulo_audit,
        tabla_afectada=tabla,
        registro_id=str(obj_id),
        valor_anterior=snap_ant,
        valor_nuevo={
            "eliminacion_fisica": True,
            "motivo": motivo_limpio,
            "fecha_eliminacion": fecha_elim,
        },
        descripcion=(
            f"Eliminación física controlada de '{snap_ant['nombre']}' ({snap_ant['codigo']}) sin historial previo."
            + (f" Motivo: {motivo_limpio}" if motivo_limpio else "")
        ),
        auto_commit=False,
    )
    await db.commit()
    return {
        "ok": True,
        "id": obj_id,
        "codigo": snap_ant["codigo"],
        "nombre": snap_ant["nombre"],
        "tipo_producto": tipo_actual,
        "estado": "Eliminado",
        "accion": "ELIMINADO_DEFINITIVO",
        "eliminacion_logica": False,
        "desactivado": False,
        "motivo": motivo_limpio,
        "fecha_eliminacion": fecha_elim,
        "eliminado_por": usuario_nom,
        "referencias_historicas": refs,
        "message": f"'{snap_ant['nombre']}' ({snap_ant['codigo']}) eliminado definitivamente (sin movimientos históricos).",
    }


@router.delete("/articulo/{id_o_codigo}")
async def eliminar_articulo_endpoint(
    id_o_codigo: str,
    tipo_producto: Optional[str] = None,
    motivo: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    async with SHARED_INVENTORY_LOCK:
        tipo_actual, obj = await _resolver_articulo_existente(db, id_o_codigo, tipo_producto)
        if not obj:
            raise HTTPException(status_code=404, detail=f"Artículo '{id_o_codigo}' no encontrado.")

        rol_norm = (current_user.rol or "").strip().lower()
        es_admin = is_admin_role(current_user)
        if not es_admin:
            if tipo_actual == "Servicio" and rol_norm in ("operario", "operador") and obj.creado_por_operario_id == current_user.id:
                pass
            elif tipo_actual == "Fisico":
                perm_res = await db.execute(
                    select(PermisoUsuario).where(
                        PermisoUsuario.usuario_id == current_user.id,
                        PermisoUsuario.permiso == "productos.eliminar",
                        PermisoUsuario.concedido == True,
                    )
                )
                if not perm_res.scalars().first():
                    raise HTTPException(
                        status_code=403,
                        detail="Permisos insuficientes: se requiere autorización de administrador para eliminar productos del catálogo.",
                    )
            else:
                raise HTTPException(
                    status_code=403,
                    detail="Permisos insuficientes: solo un administrador o el operario creador puede eliminar este artículo.",
                )

        if str(getattr(obj, "estado", "Activo") or "").strip().lower() == "eliminado":
            return {
                "ok": True,
                "id": obj.id,
                "codigo": obj.codigo,
                "nombre": obj.nombre,
                "tipo_producto": tipo_actual,
                "estado": "Eliminado",
                "accion": "ELIMINADO_LOGICO",
                "eliminacion_logica": True,
                "desactivado": True,
                "message": f"'{obj.nombre}' ya se encontraba retirado del catálogo.",
            }

        return await eliminar_articulo_con_historial(
            db=db,
            tipo_actual=tipo_actual,
            obj=obj,
            current_user=current_user,
            motivo=motivo,
            estado_logico="Eliminado",
            modulo_audit="INVENTARIO",
        )


@router.get("/bodega")
async def obtener_bodega_endpoint(
    filtro: Optional[str] = None,
    categoria: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    catalogo = await obtener_catalogo_endpoint(
        filtro=filtro, categoria=categoria, tipo="Fisico", solo_activos=False, db=db, current_user=current_user
    )
    resultados = []
    for d in catalogo:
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
        resultados.append(item)
    return resultados


@router.get("/vitrina")
async def obtener_vitrina_endpoint(
    filtro: Optional[str] = None,
    categoria: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    catalogo = await obtener_catalogo_endpoint(
        filtro=filtro, categoria=categoria, tipo="Fisico", solo_activos=False, db=db, current_user=current_user
    )
    resultados = []
    for d in catalogo:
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
        resultados.append(item)
    return resultados


@router.post("/traslados")
async def ejecutar_traslado_endpoint(
    req: TrasladoCreate,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_roles("administrador", "admin", "gerente", "cajero", "vendedor")),
):
    idem_key = (getattr(req, "idempotency_key", None) or "").strip() or None
    async with _TRASLADO_LOCK:
        try:
            # Idempotencia estricta para traslados internos
            if idem_key:
                res_t = await db.execute(select(TrasladoInventario).where(TrasladoInventario.idempotency_key == idem_key))
                t_existente = res_t.scalars().first()
                if t_existente:
                    return {
                        "numero_traslado": t_existente.numero_traslado,
                        "producto": t_existente.nombre_producto,
                        "codigo": t_existente.codigo_producto,
                        "cantidad": t_existente.cantidad,
                        "origen": t_existente.ubicacion_origen,
                        "destino": t_existente.ubicacion_destino,
                        "repetido": True,
                    }

            origen = str(req.origen or "").strip().upper()
            destino = str(req.destino or "").strip().upper()
            if origen not in ("BODEGA", "VITRINA") or destino not in ("BODEGA", "VITRINA"):
                raise HTTPException(status_code=400, detail="Las ubicaciones deben ser BODEGA o VITRINA.")
            if origen == destino:
                raise HTTPException(status_code=400, detail="La ubicación de origen y destino deben ser diferentes.")

            cant_float = float(req.cantidad or 0.0)
            if cant_float <= 0:
                raise HTTPException(status_code=400, detail="La cantidad a trasladar debe ser mayor que cero.")

            key = str(req.codigo_o_id or "").strip()
            q_prod = select(Producto).with_for_update().where(
                or_(
                    Producto.codigo == key,
                    Producto.codigo == key.zfill(5),
                    Producto.codigo_barras == key,
                )
            )
            prod = (await db.execute(q_prod)).scalars().first()
            if not prod and key.isdigit():
                prod = (await db.execute(select(Producto).with_for_update().where(Producto.id == int(key)))).scalars().first()
            if not prod:
                raise HTTPException(status_code=404, detail=f"No se encontró el producto físico '{key}'.")

            unidad = prod.unidad_medida or "Unidad"
            _validar_cantidad_unidad(unidad, cant_float)

            sb_ant = float(prod.stock_bodega or 0.0)
            sv_ant = float(prod.stock_vitrina or 0.0)
            st_ant = float(prod.stock or 0.0)
            if sb_ant == 0.0 and sv_ant == 0.0 and st_ant > 0.0:
                sv_ant = st_ant

            if origen == "BODEGA":
                if sb_ant + 1e-6 < cant_float:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            f"Existencias insuficientes en Bodega para '{prod.nombre}'. "
                            f"Disponible: {sb_ant:g} {unidad}, Solicitado: {cant_float:g} {unidad}."
                        ),
                    )
                sb_des = round(sb_ant - cant_float, 4)
                sv_des = round(sv_ant + cant_float, 4)
                st_orig_ant, st_orig_des = sb_ant, sb_des
                st_dest_ant, st_dest_des = sv_ant, sv_des
                tipo_mov = "TRASLADO_BODEGA_A_VITRINA"
            else:
                if sv_ant + 1e-6 < cant_float:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            f"Existencias insuficientes en Vitrina para '{prod.nombre}'. "
                            f"Disponible: {sv_ant:g} {unidad}, Solicitado: {cant_float:g} {unidad}."
                        ),
                    )
                sv_des = round(sv_ant - cant_float, 4)
                sb_des = round(sb_ant + cant_float, 4)
                st_orig_ant, st_orig_des = sv_ant, sv_des
                st_dest_ant, st_dest_des = sb_ant, sb_des
                tipo_mov = "TRASLADO_VITRINA_A_BODEGA"

            cnt_res = await db.execute(select(func.count(TrasladoInventario.id)))
            total_tr = int(cnt_res.scalar() or 0)
            num_traslado = f"TR-{total_tr + 1:05d}"

            ahora = datetime.now()
            f_str = ahora.strftime("%Y-%m-%d")
            h_str = ahora.strftime("%H:%M:%S")
            usuario_nom = f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario
            st_nuevo = round(sb_des + sv_des, 4)
            costo_u = float(prod.precio_costo or 0.0)

            prod.stock_bodega = sb_des
            prod.stock_vitrina = sv_des
            prod.stock = st_nuevo

            term_id = await _obtener_terminal_id_valido(db)
            uid_mov = await _obtener_usuario_id_valido(db, getattr(current_user, "id", None))

            db.add(
                TrasladoInventario(
                    numero_traslado=num_traslado,
                    fecha=f_str,
                    hora=h_str,
                    producto_id=prod.id,
                    codigo_producto=prod.codigo or "",
                    nombre_producto=prod.nombre or "",
                    ubicacion_origen=origen,
                    ubicacion_destino=destino,
                    cantidad=cant_float,
                    usuario=usuario_nom,
                    estado="Completado",
                    observaciones=req.observaciones or "",
                    idempotency_key=idem_key,
                )
            )
            db.add(
                MovimientoInventario(
                    fecha=f_str,
                    hora=h_str,
                    producto_id=prod.id,
                    codigo_producto=prod.codigo,
                    nombre_producto=prod.nombre,
                    tipo=tipo_mov,
                    cantidad=cant_float,
                    unidad_medida=unidad,
                    ubicacion_origen=origen,
                    ubicacion_destino=destino,
                    stock_anterior=st_nuevo,
                    stock_nuevo=st_nuevo,
                    stock_origen_ant=st_orig_ant,
                    stock_origen_des=st_orig_des,
                    stock_destino_ant=st_dest_ant,
                    stock_destino_des=st_dest_des,
                    costo_unitario=costo_u,
                    valor_total=round(cant_float * costo_u, 2),
                    referencia=num_traslado,
                    usuario_id=uid_mov,
                    usuario_nombre=usuario_nom,
                    terminal_id=term_id,
                    observacion=req.observaciones or f"Traslado de {cant_float:g} {unidad} de {origen} a {destino}",
                    estado="Completado",
                    idempotency_key=f"mov:{idem_key}" if idem_key else None,
                )
            )
            await log_audit(
                db=db,
                modulo="INVENTARIO",
                accion="TRASLADO",
                entidad_id=prod.id,
                usuario_id=uid_mov,
                usuario_nombre=usuario_nom,
                terminal_id=term_id,
                valor_anterior={"stock_bodega": sb_ant, "stock_vitrina": sv_ant},
                valor_nuevo={
                    "numero_traslado": num_traslado,
                    "origen": origen,
                    "destino": destino,
                    "cantidad": cant_float,
                    "stock_bodega": sb_des,
                    "stock_vitrina": sv_des,
                },
                auto_commit=False,
            )
            await db.commit()
            return {
                "numero_traslado": num_traslado,
                "producto": prod.nombre,
                "codigo": prod.codigo,
                "origen": origen,
                "destino": destino,
                "cantidad": cant_float,
                "stock_bodega": sb_des,
                "stock_vitrina": sv_des,
                "stock_total": st_nuevo,
            }
        except IntegrityError:
            await db.rollback()
            if idem_key:
                res_t = await db.execute(select(TrasladoInventario).where(TrasladoInventario.idempotency_key == idem_key))
                t_existente = res_t.scalars().first()
                if t_existente:
                    return {
                        "numero_traslado": t_existente.numero_traslado,
                        "producto": t_existente.nombre_producto,
                        "codigo": t_existente.codigo_producto,
                        "cantidad": t_existente.cantidad,
                        "origen": t_existente.ubicacion_origen,
                        "destino": t_existente.ubicacion_destino,
                        "repetido": True,
                    }
            raise HTTPException(status_code=409, detail="Conflicto de concurrencia al registrar traslado.")
        except HTTPException:
            await db.rollback()
            raise
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Fallo al registrar traslado: {str(e)}")


@router.get("/traslados")
async def listar_traslados_endpoint(
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    res = await db.execute(
        select(TrasladoInventario, Producto.unidad_medida, Producto.precio_costo)
        .outerjoin(Producto, TrasladoInventario.producto_id == Producto.id)
        .order_by(TrasladoInventario.id.desc())
        .limit(limit)
    )
    out = []
    for t, u_med, costo in res.all():
        out.append(
            {
                "id": t.id,
                "numero_traslado": t.numero_traslado,
                "fecha": t.fecha,
                "hora": t.hora,
                "producto_id": t.producto_id,
                "codigo_producto": t.codigo_producto,
                "nombre_producto": t.nombre_producto,
                "ubicacion_origen": t.ubicacion_origen,
                "ubicacion_destino": t.ubicacion_destino,
                "cantidad": float(t.cantidad or 0.0),
                "usuario": t.usuario,
                "estado": t.estado,
                "observaciones": t.observaciones or "",
                "unidad_medida": u_med or "Unidad",
                "costo": float(costo or 0.0),
            }
        )
    return out


@router.post("/ajustes")
async def registrar_ajuste_endpoint(
    req: AjusteInventarioCreate,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
):
    idem_key = (getattr(req, "idempotency_key", None) or "").strip() or None
    async with _AJUSTE_LOCK:
        try:
            # Idempotencia estricta para ajustes de inventario
            if idem_key:
                res_m = await db.execute(select(MovimientoInventario).where(MovimientoInventario.idempotency_key == idem_key))
                m_existente = res_m.scalars().first()
                if m_existente:
                    return {
                        "producto": m_existente.nombre_producto,
                        "ubicacion": m_existente.ubicacion_destino or m_existente.ubicacion_origen,
                        "stock_anterior": m_existente.stock_anterior,
                        "stock_nuevo": m_existente.stock_nuevo,
                        "diferencia": m_existente.cantidad if m_existente.tipo == "AJUSTE_POSITIVO" else -m_existente.cantidad,
                        "tipo_ajuste": m_existente.tipo,
                        "repetido": True,
                    }

            ubicacion = str(req.ubicacion or "").strip().upper()
            if ubicacion not in ("BODEGA", "VITRINA"):
                raise HTTPException(status_code=400, detail="La ubicación a ajustar debe ser BODEGA o VITRINA.")
            conteo_flt = float(req.conteo_fisico)
            if conteo_flt < 0:
                raise HTTPException(status_code=400, detail="El conteo físico no puede ser negativo.")

            key = str(req.codigo_o_id or "").strip()
            prod = (
                await db.execute(
                    select(Producto).with_for_update().where(
                        or_(
                            Producto.codigo == key,
                            Producto.codigo == key.zfill(5),
                            Producto.codigo_barras == key,
                        )
                    )
                )
            ).scalars().first()
            if not prod and key.isdigit():
                prod = (await db.execute(select(Producto).with_for_update().where(Producto.id == int(key)))).scalars().first()
            if not prod:
                raise HTTPException(status_code=404, detail=f"No se encontró el artículo físico '{key}'.")

            sb_ant = float(prod.stock_bodega or 0.0)
            sv_ant = float(prod.stock_vitrina or 0.0)
            st_ant = float(prod.stock or 0.0)
            if sb_ant == 0.0 and sv_ant == 0.0 and st_ant > 0.0:
                sv_ant = st_ant

            stock_actual_ub = sb_ant if ubicacion == "BODEGA" else sv_ant
            delta = round(conteo_flt - stock_actual_ub, 4)
            if abs(delta) < 0.0001:
                return {"mensaje": "El conteo físico coincide exactamente con el sistema. No se requirió ajuste."}

            tipo_mov = "AJUSTE_POSITIVO" if delta > 0 else "AJUSTE_NEGATIVO"
            cant_ajuste = abs(delta)
            if ubicacion == "BODEGA":
                sb_des = conteo_flt
                sv_des = sv_ant
            else:
                sb_des = sb_ant
                sv_des = conteo_flt

            st_nuevo = round(sb_des + sv_des, 4)
            prod.stock_bodega = sb_des
            prod.stock_vitrina = sv_des
            prod.stock = st_nuevo

            ahora = datetime.now()
            f_str = ahora.strftime("%Y-%m-%d")
            h_str = ahora.strftime("%H:%M:%S")
            usuario_nom = f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario
            unidad = prod.unidad_medida or "Unidad"
            costo_u = float(prod.precio_costo or 0.0)

            user_id = await _obtener_usuario_id_valido(db, getattr(current_user, "id", None))
            term_id = await _obtener_terminal_id_valido(db)

            db.add(
                MovimientoInventario(
                    fecha=f_str,
                    hora=h_str,
                    producto_id=prod.id,
                    codigo_producto=prod.codigo,
                    nombre_producto=prod.nombre,
                    tipo=tipo_mov,
                    tipo_movimiento=tipo_mov,
                    cantidad=cant_ajuste,
                    unidad_medida=unidad,
                    ubicacion_origen=ubicacion if delta < 0 else "NINGUNA",
                    ubicacion_destino=ubicacion if delta > 0 else "NINGUNA",
                    stock_anterior=sb_ant + sv_ant,
                    stock_nuevo=st_nuevo,
                    stock_origen_ant=stock_actual_ub,
                    stock_origen_des=conteo_flt,
                    stock_destino_ant=stock_actual_ub,
                    stock_destino_des=conteo_flt,
                    costo_unitario=costo_u,
                    valor_total=round(cant_ajuste * costo_u, 2),
                    referencia="AJUSTE-FISICO",
                    usuario_id=user_id,
                    usuario_nombre=usuario_nom,
                    usuario=usuario_nom,
                    terminal_id=term_id,
                    observacion=req.motivo or f"Ajuste en {ubicacion}: {stock_actual_ub:g} -> {conteo_flt:g} {unidad}",
                    observaciones=req.motivo or f"Ajuste en {ubicacion}: {stock_actual_ub:g} -> {conteo_flt:g} {unidad}",
                    estado="Completado",
                    idempotency_key=idem_key,
                )
            )
            await log_audit(
                db=db,
                modulo="INVENTARIO",
                accion="AJUSTE_FISICO",
                entidad_id=prod.id,
                usuario_id=user_id,
                usuario_nombre=usuario_nom,
                terminal_id=term_id,
                valor_anterior={"ubicacion": ubicacion, "stock_anterior": stock_actual_ub},
                valor_nuevo={"ubicacion": ubicacion, "stock_nuevo": conteo_flt, "diferencia": delta, "motivo": req.motivo},
                auto_commit=False,
            )
            await db.commit()
            return {
                "producto": prod.nombre,
                "ubicacion": ubicacion,
                "stock_anterior": stock_actual_ub,
                "stock_nuevo": conteo_flt,
                "diferencia": delta,
                "tipo_ajuste": tipo_mov,
            }
        except IntegrityError:
            await db.rollback()
            if idem_key:
                res_m = await db.execute(select(MovimientoInventario).where(MovimientoInventario.idempotency_key == idem_key))
                m_existente = res_m.scalars().first()
                if m_existente:
                    return {
                        "producto": m_existente.nombre_producto,
                        "ubicacion": m_existente.ubicacion_destino or m_existente.ubicacion_origen,
                        "stock_anterior": m_existente.stock_anterior,
                        "stock_nuevo": m_existente.stock_nuevo,
                        "diferencia": m_existente.cantidad if m_existente.tipo == "AJUSTE_POSITIVO" else -m_existente.cantidad,
                        "tipo_ajuste": m_existente.tipo,
                        "repetido": True,
                    }
            raise HTTPException(status_code=409, detail="Conflicto de concurrencia al aplicar ajuste de inventario.")
        except HTTPException:
            await db.rollback()
            raise
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Fallo al aplicar ajuste de inventario: {str(e)}")


async def _generar_numero_compra_central(db: AsyncSession) -> str:
    res = await db.execute(select(CompraInventario.numero_compra))
    max_n = 0
    for nc in res.scalars().all():
        if nc and str(nc).startswith("CMP-"):
            part = str(nc).split("-")[1]
            if part.isdigit():
                max_n = max(max_n, int(part))
    res_m = await db.execute(select(MovimientoInventario.referencia).where(MovimientoInventario.referencia.like("CMP-%")))
    for ref in res_m.scalars().all():
        if ref and "-" in str(ref):
            part = str(ref).split("-")[1]
            if part.isdigit():
                max_n = max(max_n, int(part))
    return f"CMP-{max_n + 1:05d}"


async def _aplicar_items_compra_central(
    db: AsyncSession,
    compra_id: int,
    num_compra: str,
    items: list,
    ubicacion_destino: str,
    usuario_id: Optional[int],
    usuario_nom: str,
    f_str: str,
    h_str: str,
    etiqueta: str = "Entrada por compra",
    terminal_id: Optional[int] = None,
) -> float:
    term_id = await _obtener_terminal_id_valido(db, terminal_id)
    uid_mov = await _obtener_usuario_id_valido(db, usuario_id)
    total_compra = 0.0
    for it in items:
        cod = str(it.codigo or "").strip()
        prod = None
        if cod:
            prod = (
                await db.execute(
                    select(Producto).with_for_update().where(or_(Producto.codigo == cod, Producto.codigo == cod.zfill(5)))
                )
            ).scalars().first()
        if not prod and it.producto_id:
            prod = (await db.execute(select(Producto).with_for_update().where(Producto.id == int(it.producto_id)))).scalars().first()
        if not prod:
            raise HTTPException(status_code=404, detail=f"Artículo físico '{cod}' no encontrado en el catálogo central.")

        unidad_base = prod.unidad_medida or "Unidad"
        costo_ant = float(prod.precio_costo or 0.0)
        sb_ant = float(prod.stock_bodega or 0.0)
        sv_ant = float(prod.stock_vitrina or 0.0)
        st_ant = sb_ant + sv_ant

        unidad_compra = (it.unidad_compra or unidad_base).strip()
        factor = float(it.factor_conversion or 1.0)
        if factor <= 0:
            factor = 1.0
        cant_comprada = float(it.cantidad_comprada or 0.0)
        costo_pres = float(it.costo_unidad_compra or 0.0)
        if cant_comprada <= 0 or costo_pres <= 0:
            raise HTTPException(
                status_code=400,
                detail=f"La cantidad y el costo de '{prod.nombre}' deben ser mayores a cero.",
            )

        unidades_reales = round(cant_comprada * factor, 4)
        costo_unit_conv = round(costo_pres / factor, 4)
        subtotal_item = round(cant_comprada * costo_pres, 2)
        total_compra = round(total_compra + subtotal_item, 2)

        db.add(
            DetalleCompra(
                compra_id=compra_id,
                producto_id=prod.id,
                codigo_producto=prod.codigo or cod,
                nombre_producto=prod.nombre or "",
                unidad_compra=unidad_compra,
                factor_conversion=factor,
                cantidad_comprada=cant_comprada,
                cantidad_unidades=unidades_reales,
                costo_unidad_compra=costo_pres,
                costo_unitario_convertido=costo_unit_conv,
                subtotal=subtotal_item,
            )
        )

        if ubicacion_destino == "BODEGA":
            sb_des = round(sb_ant + unidades_reales, 4)
            sv_des = sv_ant
            st_dest_ant, st_dest_des = sb_ant, sb_des
        else:
            sb_des = sb_ant
            sv_des = round(sv_ant + unidades_reales, 4)
            st_dest_ant, st_dest_des = sv_ant, sv_des

        nuevo_total = round(sb_des + sv_des, 4)
        if nuevo_total > 0 and costo_unit_conv > 0:
            costo_pond = round(((st_ant * costo_ant) + (unidades_reales * costo_unit_conv)) / nuevo_total, 4)
        else:
            costo_pond = costo_unit_conv or costo_ant

        prod.stock_bodega = sb_des
        prod.stock_vitrina = sv_des
        prod.stock = nuevo_total
        prod.precio_costo = costo_pond

        obs_entrada = f"{etiqueta} {num_compra} ({cant_comprada:g} {unidad_compra} x {factor:g} = {unidades_reales:g} {unidad_base})"
        db.add(
            MovimientoInventario(
                fecha=f_str,
                hora=h_str,
                producto_id=prod.id,
                codigo_producto=prod.codigo,
                nombre_producto=prod.nombre,
                tipo="ENTRADA_COMPRA",
                tipo_movimiento="ENTRADA_COMPRA",
                cantidad=unidades_reales,
                unidad_medida=unidad_base,
                ubicacion_origen="PROVEEDOR",
                ubicacion_destino=ubicacion_destino,
                stock_anterior=st_ant,
                stock_nuevo=nuevo_total,
                stock_origen_ant=0.0,
                stock_origen_des=0.0,
                stock_destino_ant=st_dest_ant,
                stock_destino_des=st_dest_des,
                costo_unitario=costo_unit_conv,
                valor_total=subtotal_item,
                referencia=num_compra,
                usuario_id=uid_mov,
                usuario_nombre=usuario_nom,
                usuario=usuario_nom,
                terminal_id=term_id,
                observacion=obs_entrada,
                observaciones=obs_entrada,
                estado="Completado",
            )
        )
    return total_compra


async def _revertir_items_compra_central(
    db: AsyncSession,
    compra_id: int,
    num_compra: str,
    ubicacion_destino: str,
    usuario_id: Optional[int],
    usuario_nom: str,
    f_str: str,
    h_str: str,
    motivo: str = "Reversión de compra",
    terminal_id: Optional[int] = None,
):
    term_id = await _obtener_terminal_id_valido(db, terminal_id)
    uid_mov = await _obtener_usuario_id_valido(db, usuario_id)
    det_res = await db.execute(select(DetalleCompra).where(DetalleCompra.compra_id == compra_id))
    for det in det_res.scalars().all():
        prod = (
            await db.execute(select(Producto).with_for_update().where(Producto.id == det.producto_id))
        ).scalars().first()
        if not prod:
            continue
        unidades = float(det.cantidad_unidades or 0.0)
        costo_u_compra = float(det.costo_unitario_convertido or 0.0)
        subtotal = float(det.subtotal or 0.0)
        unidad_base = prod.unidad_medida or "Unidad"
        costo_act = float(prod.precio_costo or 0.0)
        sb_ant = float(prod.stock_bodega or 0.0)
        sv_ant = float(prod.stock_vitrina or 0.0)
        st_ant = sb_ant + sv_ant

        disponible = sb_ant if ubicacion_destino == "BODEGA" else sv_ant
        if disponible + 1e-6 < unidades:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"No se puede modificar/eliminar la compra {num_compra}: el artículo '{det.nombre_producto}' "
                    f"solo tiene {disponible:g} {unidad_base} en {ubicacion_destino} y la compra ingresó {unidades:g}."
                ),
            )

        if ubicacion_destino == "BODEGA":
            sb_des, sv_des = round(sb_ant - unidades, 4), sv_ant
            st_ub_ant, st_ub_des = sb_ant, sb_des
        else:
            sb_des, sv_des = sb_ant, round(sv_ant - unidades, 4)
            st_ub_ant, st_ub_des = sv_ant, sv_des

        nuevo_total = round(sb_des + sv_des, 4)
        if nuevo_total > 1e-9:
            costo_rev = round(((st_ant * costo_act) - (unidades * costo_u_compra)) / nuevo_total, 4)
            if costo_rev <= 0:
                costo_rev = costo_act
        else:
            costo_rev = costo_act

        prod.stock_bodega = sb_des
        prod.stock_vitrina = sv_des
        prod.stock = nuevo_total
        prod.precio_costo = costo_rev

        obs_rev = f"{motivo} {num_compra} (-{unidades:g} {unidad_base} de {ubicacion_destino})"
        db.add(
            MovimientoInventario(
                fecha=f_str,
                hora=h_str,
                producto_id=prod.id,
                codigo_producto=prod.codigo,
                nombre_producto=prod.nombre,
                tipo="REVERSION_COMPRA",
                tipo_movimiento="REVERSION_COMPRA",
                cantidad=unidades,
                unidad_medida=unidad_base,
                ubicacion_origen=ubicacion_destino,
                ubicacion_destino="PROVEEDOR",
                stock_anterior=st_ant,
                stock_nuevo=nuevo_total,
                stock_origen_ant=st_ub_ant,
                stock_origen_des=st_ub_des,
                stock_destino_ant=0.0,
                stock_destino_des=0.0,
                costo_unitario=costo_u_compra,
                valor_total=subtotal,
                referencia=num_compra,
                usuario_id=uid_mov,
                usuario_nombre=usuario_nom,
                usuario=usuario_nom,
                terminal_id=term_id,
                observacion=obs_rev,
                observaciones=obs_rev,
                estado="Completado",
            )
        )


@router.post("/compras")
async def registrar_compra_endpoint(
    req: CompraCreate,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
):
    idem_key = (getattr(req, "idempotency_key", None) or "").strip() or None
    async with _COMPRA_LOCK:
        try:
            # Idempotencia estricta para compras y entradas de mercancía
            if idem_key:
                res_c = await db.execute(select(CompraInventario).where(CompraInventario.idempotency_key == idem_key))
                compra_existente = res_c.scalars().first()
                if compra_existente:
                    return {
                        "numero_compra": compra_existente.numero_compra,
                        "compra_id": compra_existente.id,
                        "total": float(compra_existente.total_compra or 0.0),
                        "repetido": True,
                    }

            if not req.items:
                raise HTTPException(status_code=400, detail="Debe incluir al menos un artículo en la entrada de mercancía.")
            ubic = (req.ubicacion_destino or "BODEGA").strip().upper()
            if ubic not in ("BODEGA", "VITRINA"):
                ubic = "BODEGA"

            ahora = datetime.now()
            f_str = ahora.strftime("%Y-%m-%d")
            h_str = ahora.strftime("%H:%M:%S")
            usuario_nom = f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario
            num_compra = await _generar_numero_compra_central(db)

            prov_id = req.proveedor_id
            if prov_id is not None:
                p_chk = (await db.execute(select(Proveedor.id).where(Proveedor.id == prov_id))).scalar()
                if not p_chk:
                    prov_id = None

            user_id = current_user.id if current_user and getattr(current_user, "id", None) else None
            if user_id:
                u_chk = (await db.execute(select(Usuario.id).where(Usuario.id == user_id))).scalar()
                if not u_chk:
                    user_id = None

            es_credito_compra = bool(getattr(req, "generar_cuenta_por_pagar", False)) or (
                str(getattr(req, "tipo_pago", "") or "").strip().lower() in ("credito", "crédito", "fiado")
            )
            met_compra_raw = (getattr(req, "metodo_pago", None) or "").strip()
            tipo_pago_final = "Credito" if es_credito_compra else (req.tipo_pago or "Contado")
            met_pago_final = "Credito" if es_credito_compra else (met_compra_raw or "Efectivo")

            compra = CompraInventario(
                numero_compra=num_compra,
                fecha=f_str,
                hora=h_str,
                proveedor_id=prov_id,
                proveedor_nombre=req.proveedor_nombre or "Sin Proveedor",
                documento_referencia=req.doc_referencia or "",
                ubicacion_destino=ubic,
                total_compra=0.0,
                tipo_pago=tipo_pago_final,
                metodo_pago=met_pago_final,
                generar_cuenta_por_pagar=es_credito_compra,
                sesion_caja_id=getattr(req, "sesion_caja_id", None),
                usuario=usuario_nom,
                observaciones=req.observaciones or "",
                estado="Recibida",
                idempotency_key=idem_key,
            )
            db.add(compra)
            await db.flush()

            total_compra = await _aplicar_items_compra_central(
                db, compra.id, num_compra, req.items, ubic, user_id, usuario_nom, f_str, h_str
            )
            compra.total_compra = total_compra

            # Tratamiento contable estricto de Compras de Inventario:
            # - Compra a Crédito: aumenta Activo (Inventario) + crea Pasivo (CuentaPorPagar). NO crea Gasto operativo ni toca Caja/Banco.
            # - Compra de Contado con metodo_pago explícito: aumenta Activo (Inventario) + registra salida en Caja/Banco (tipo='COMPRA_INVENTARIO').
            #   NO crea Gasto operativo (el costo entra al P&G como CMV únicamente al vender la mercancía).
            cxp_id_generada = None
            mf_compra_id = None
            if es_credito_compra and prov_id and total_compra > 0:
                cxp_cmp = CuentaPorPagar(
                    proveedor_id=prov_id,
                    venta_id=None,
                    numero_venta=num_compra,
                    codigo_servicio=req.doc_referencia or num_compra,
                    nombre_servicio=f"Compra inventario {num_compra}",
                    precio_venta=total_compra,
                    porcentaje_comision=0.0,
                    monto_comision=0.0,
                    concepto=f"Compra {num_compra}" + (f" ({req.doc_referencia})" if req.doc_referencia else ""),
                    monto=total_compra,
                    monto_pagado=0.0,
                    saldo_pendiente=total_compra,
                    estado="Pendiente",
                    fecha=f_str,
                    hora=h_str,
                    usuario=usuario_nom,
                )
                db.add(cxp_cmp)
                await db.flush()
                cxp_id_generada = cxp_cmp.id
                await VentaService._recalcular_acumulados_proveedor(db, prov_id)
            elif (not es_credito_compra) and (met_compra_raw or getattr(req, "origen_fondo", None)) and total_compra > 0:
                from ..services.caja_service import CajaService
                from ..services.fondos_service import FondosService
                from ..middleware.auth import is_admin_role

                cta_af, m_norm = FondosService.normalizar_origen_fondo(
                    getattr(req, "origen_fondo", None),
                    met_compra_raw or "Efectivo",
                )
                exc_neg = bool(getattr(req, "excepcion_saldo_negativo", False))
                mot_exc = getattr(req, "motivo_excepcion", None)
                mf_cmp = await CajaService.registrar_movimiento_financiero(
                    db=db,
                    tipo="COMPRA_INVENTARIO",
                    categoria="Inventario",
                    naturaleza="EGRESO",
                    origen_modulo="INVENTARIO",
                    concepto=f"Compra mercancía {num_compra} ({req.proveedor_nombre or 'Proveedor'})",
                    monto=total_compra,
                    metodo_pago=m_norm,
                    cuenta_afectada=cta_af,
                    usuario=usuario_nom,
                    referencia_origen=num_compra,
                    entidad_origen_id=str(compra.id),
                    tercero_nombre=req.proveedor_nombre or None,
                    sesion_id=getattr(req, "sesion_caja_id", None),
                    observaciones=req.observaciones or "",
                    sincronizar_caja=(cta_af == "CAJA_FISICA"),
                    fecha_str=f_str,
                    hora_str=h_str,
                    idempotency_key=f"MF-COMPRA-{idem_key or compra.id}",
                    validar_saldo=True,
                    excepcion_saldo_negativo=exc_neg,
                    es_admin=is_admin_role(current_user),
                    autorizado_por=usuario_nom if exc_neg else None,
                    motivo_excepcion=mot_exc,
                )
                mf_compra_id = mf_cmp.id
                compra.sesion_caja_id = mf_cmp.sesion_caja_id

            await log_audit(
                db=db,
                modulo="INVENTARIO",
                accion="CREAR_COMPRA",
                entidad_id=compra.id,
                usuario_id=user_id,
                usuario_nombre=usuario_nom,
                valor_nuevo={
                    "numero_compra": num_compra,
                    "proveedor_id": prov_id,
                    "total": total_compra,
                    "ubicacion_destino": ubic,
                    "cxp_id": cxp_id_generada,
                },
                auto_commit=False,
            )
            await db.commit()
            return {"numero_compra": num_compra, "compra_id": compra.id, "total": total_compra, "cxp_id": cxp_id_generada}
        except IntegrityError:
            await db.rollback()
            if idem_key:
                res_c = await db.execute(select(CompraInventario).where(CompraInventario.idempotency_key == idem_key))
                compra_existente = res_c.scalars().first()
                if compra_existente:
                    return {
                        "numero_compra": compra_existente.numero_compra,
                        "compra_id": compra_existente.id,
                        "total": float(compra_existente.total_compra or 0.0),
                        "repetido": True,
                    }
            raise HTTPException(status_code=409, detail="Conflicto de concurrencia al registrar entrada de mercancía.")
        except HTTPException:
            await db.rollback()
            raise
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Fallo al registrar entrada de mercancía: {str(e)}")


@router.get("/compras")
async def listar_compras_endpoint(
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    res = await db.execute(select(CompraInventario).order_by(CompraInventario.id.desc()).limit(limit))
    compras = res.scalars().all()
    out = []
    for c in compras:
        cnt_res = await db.execute(select(func.count(DetalleCompra.id)).where(DetalleCompra.compra_id == c.id))
        cant_items = int(cnt_res.scalar() or 0)
        out.append(
            {
                "id": c.id,
                "numero_compra": c.numero_compra,
                "fecha": c.fecha,
                "hora": c.hora,
                "proveedor_id": c.proveedor_id,
                "proveedor_nombre": c.proveedor_nombre or "Sin Proveedor",
                "documento_referencia": c.documento_referencia or "",
                "ubicacion_destino": c.ubicacion_destino,
                "total_compra": float(c.total_compra or 0.0),
                "cantidad_items": cant_items,
                "usuario": c.usuario,
                "observaciones": c.observaciones or "",
                "estado": c.estado,
            }
        )
    return out


@router.get("/compras/{compra_id}")
async def detalle_compra_endpoint(
    compra_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    c = (await db.execute(select(CompraInventario).where(CompraInventario.id == compra_id))).scalars().first()
    if not c:
        raise HTTPException(status_code=404, detail="Compra no encontrada")
    det_res = await db.execute(
        select(DetalleCompra).where(DetalleCompra.compra_id == compra_id).order_by(DetalleCompra.id.asc())
    )
    items = [
        {
            "id": d.id,
            "compra_id": d.compra_id,
            "producto_id": d.producto_id,
            "codigo_producto": d.codigo_producto,
            "nombre_producto": d.nombre_producto,
            "unidad_compra": d.unidad_compra,
            "factor_conversion": float(d.factor_conversion or 1.0),
            "cantidad_comprada": float(d.cantidad_comprada or 0.0),
            "cantidad_unidades": float(d.cantidad_unidades or 0.0),
            "costo_unidad_compra": float(d.costo_unidad_compra or 0.0),
            "costo_unitario_convertido": float(d.costo_unitario_convertido or 0.0),
            "subtotal": float(d.subtotal or 0.0),
        }
        for d in det_res.scalars().all()
    ]
    return {
        "id": c.id,
        "numero_compra": c.numero_compra,
        "fecha": c.fecha,
        "hora": c.hora,
        "proveedor_id": c.proveedor_id,
        "proveedor_nombre": c.proveedor_nombre or "",
        "documento_referencia": c.documento_referencia or "",
        "ubicacion_destino": c.ubicacion_destino,
        "total_compra": float(c.total_compra or 0.0),
        "usuario": c.usuario,
        "observaciones": c.observaciones or "",
        "estado": c.estado,
        "items": items,
    }


@router.put("/compras/{compra_id}")
async def editar_compra_endpoint(
    compra_id: int,
    req: CompraCreate,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
):
    if not req.items:
        raise HTTPException(status_code=400, detail="La compra debe tener al menos un artículo.")
    async with _COMPRA_LOCK:
        c = (await db.execute(select(CompraInventario).with_for_update().where(CompraInventario.id == compra_id))).scalars().first()
        if not c:
            raise HTTPException(status_code=404, detail="La compra seleccionada ya no existe.")

        cxp_res = await db.execute(
            select(CuentaPorPagar).with_for_update().where(
                CuentaPorPagar.numero_venta == c.numero_compra,
                CuentaPorPagar.venta_id.is_(None),
            )
        )
        cxps_compra = cxp_res.scalars().all()
        provs_recalc = set()
        for cxp_c in cxps_compra:
            if cxp_c.estado == "Pagada" or float(cxp_c.monto_pagado or 0.0) > 0.01:
                raise HTTPException(
                    status_code=400,
                    detail=f"No se puede editar la compra {c.numero_compra}: ya tiene pagos aplicados al proveedor.",
                )
            provs_recalc.add(cxp_c.proveedor_id)

        ahora = datetime.now()
        f_str = ahora.strftime("%Y-%m-%d")
        h_str = ahora.strftime("%H:%M:%S")
        usuario_nom = f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario
        ubic_nueva = (req.ubicacion_destino or "BODEGA").strip().upper()
        if ubic_nueva not in ("BODEGA", "VITRINA"):
            ubic_nueva = "BODEGA"

        total_anterior = float(c.total_compra or 0.0)
        await _revertir_items_compra_central(
            db, compra_id, c.numero_compra, (c.ubicacion_destino or "BODEGA").upper(),
            current_user.id, usuario_nom, f_str, h_str, motivo="Edición: reversión de"
        )
        await db.execute(delete(DetalleCompra).where(DetalleCompra.compra_id == compra_id))

        nuevo_total = await _aplicar_items_compra_central(
            db, compra_id, c.numero_compra, req.items, ubic_nueva,
            current_user.id, usuario_nom, f_str, h_str, etiqueta="Edición: nueva entrada de"
        )
        c.proveedor_id = req.proveedor_id
        c.proveedor_nombre = req.proveedor_nombre or "Sin Proveedor"
        c.documento_referencia = req.doc_referencia or ""
        c.ubicacion_destino = ubic_nueva
        c.total_compra = nuevo_total
        if req.observaciones is not None:
            c.observaciones = req.observaciones

        # Sincronizar CXP de la compra si existía
        for cxp_c in cxps_compra:
            if req.proveedor_id:
                cxp_c.proveedor_id = req.proveedor_id
                cxp_c.precio_venta = nuevo_total
                cxp_c.monto = nuevo_total
                cxp_c.saldo_pendiente = nuevo_total
                provs_recalc.add(req.proveedor_id)
            else:
                cxp_c.estado = "Anulada"
                cxp_c.saldo_pendiente = 0.0
        await db.flush()
        for pid_r in provs_recalc:
            await VentaService._recalcular_acumulados_proveedor(db, pid_r)

        await log_audit(
            db=db,
            modulo="INVENTARIO",
            accion="EDITAR_COMPRA",
            entidad_id=c.id,
            usuario_id=current_user.id,
            usuario_nombre=usuario_nom,
            valor_anterior={"total_compra": total_anterior},
            valor_nuevo={"total_compra": nuevo_total, "ubicacion_destino": ubic_nueva},
            auto_commit=False,
        )
        await db.commit()
        return {"numero_compra": c.numero_compra, "compra_id": c.id, "total": nuevo_total}


@router.delete("/compras/{compra_id}")
async def eliminar_compra_endpoint(
    compra_id: int,
    usuario: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
):
    async with _COMPRA_LOCK:
        c = (await db.execute(select(CompraInventario).with_for_update().where(CompraInventario.id == compra_id))).scalars().first()
        if not c:
            raise HTTPException(status_code=404, detail="La compra seleccionada ya no existe.")

        cxp_res = await db.execute(
            select(CuentaPorPagar).with_for_update().where(
                CuentaPorPagar.numero_venta == c.numero_compra,
                CuentaPorPagar.venta_id.is_(None),
            )
        )
        cxps_compra = cxp_res.scalars().all()
        provs_recalc = set()
        for cxp_c in cxps_compra:
            if cxp_c.estado == "Pagada" or float(cxp_c.monto_pagado or 0.0) > 0.01:
                raise HTTPException(
                    status_code=400,
                    detail=f"No se puede eliminar la compra {c.numero_compra}: ya tiene pagos aplicados al proveedor.",
                )
            provs_recalc.add(cxp_c.proveedor_id)

        ahora = datetime.now()
        f_str = ahora.strftime("%Y-%m-%d")
        h_str = ahora.strftime("%H:%M:%S")
        usuario_nom = f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario
        num_compra = c.numero_compra
        total_ant = float(c.total_compra or 0.0)

        await _revertir_items_compra_central(
            db, compra_id, num_compra, (c.ubicacion_destino or "BODEGA").upper(),
            current_user.id, usuario_nom, f_str, h_str, motivo="Eliminación de compra"
        )
        for cxp_c in cxps_compra:
            cxp_c.estado = "Anulada"
            cxp_c.saldo_pendiente = 0.0
        await db.execute(delete(DetalleCompra).where(DetalleCompra.compra_id == compra_id))
        await db.delete(c)
        await db.flush()
        for pid_r in provs_recalc:
            await VentaService._recalcular_acumulados_proveedor(db, pid_r)

        await log_audit(
            db=db,
            modulo="INVENTARIO",
            accion="ELIMINAR_COMPRA",
            entidad_id=compra_id,
            usuario_id=current_user.id,
            usuario_nombre=usuario_nom,
            valor_anterior={"numero_compra": num_compra, "total_compra": total_ant},
            auto_commit=False,
        )
        await db.commit()
        return {"numero_compra": num_compra}


@router.get("/kardex")
async def obtener_kardex_endpoint(
    filtro_codigo: Optional[str] = None,
    tipo_movimiento: Optional[str] = None,
    fecha_inicio: Optional[str] = None,
    fecha_fin: Optional[str] = None,
    limit: int = 200,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    q = (
        select(
            MovimientoInventario,
            Producto.codigo,
            Producto.codigo_barras,
            Producto.nombre,
            Producto.categoria,
            Producto.unidad_medida,
        )
        .outerjoin(Producto, MovimientoInventario.producto_id == Producto.id)
        .order_by(MovimientoInventario.id.desc())
    )
    if tipo_movimiento and tipo_movimiento != "Todos":
        q = q.where(MovimientoInventario.tipo == tipo_movimiento)
    if fecha_inicio:
        q = q.where(MovimientoInventario.fecha >= fecha_inicio)
    if fecha_fin:
        q = q.where(MovimientoInventario.fecha <= fecha_fin)
    q = q.limit(limit * 2 if filtro_codigo else limit)

    res = await db.execute(q)
    out = []
    term = (filtro_codigo or "").strip().lower()
    for m, p_cod, p_bar, p_nom, p_cat, p_unid in res.all():
        cod_val = m.codigo_producto or p_cod or ""
        bar_val = p_bar or ""
        nom_val = m.nombre_producto or p_nom or ""
        ref_val = m.referencia or ""
        if term and (
            term not in cod_val.lower()
            and term not in bar_val.lower()
            and term not in nom_val.lower()
            and term not in ref_val.lower()
        ):
            continue
        f_val = m.fecha or (m.created_at.strftime("%Y-%m-%d") if m.created_at else "")
        h_val = m.hora or (m.created_at.strftime("%H:%M:%S") if m.created_at else "")
        out.append(
            {
                "id": m.id,
                "fecha": f_val,
                "hora": h_val,
                "producto_id": m.producto_id,
                "codigo_producto": cod_val,
                "nombre_producto": nom_val,
                "categoria": p_cat or "General",
                "tipo_movimiento": m.tipo,
                "cantidad": abs(float(m.cantidad or 0.0)),
                "unidad_medida": m.unidad_medida or p_unid or "Unidad",
                "ubicacion_origen": m.ubicacion_origen or ("VITRINA" if m.tipo == "VENTA" else "PROVEEDOR"),
                "ubicacion_destino": m.ubicacion_destino or ("CLIENTE" if m.tipo == "VENTA" else "VITRINA"),
                "stock_origen_ant": float(m.stock_origen_ant or m.stock_anterior or 0.0),
                "stock_origen_des": float(m.stock_origen_des or m.stock_nuevo or 0.0),
                "stock_destino_ant": float(m.stock_destino_ant or 0.0),
                "stock_destino_des": float(m.stock_destino_des or 0.0),
                "costo_unitario": float(m.costo_unitario or 0.0),
                "valor_total": float(m.valor_total or 0.0),
                "referencia": ref_val,
                "usuario": m.usuario_nombre or f"Usuario #{m.usuario_id or 1}",
                "observaciones": m.observacion or "",
                "estado": m.estado or "Completado",
            }
        )
        if len(out) >= limit:
            break
    return out


@router.get("/alertas")
async def obtener_alertas_endpoint(
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    catalogo = await obtener_catalogo_endpoint(tipo="Fisico", solo_activos=True, db=db, current_user=current_user)
    bajo_vitrina = []
    bajo_bodega = []
    agotados_globales = []
    for it in catalogo:
        sv = float(it["stock_vitrina"])
        sm_v = float(it["stock_minimo_vitrina"])
        sb = float(it["stock_bodega"])
        sm_b = float(it["stock_minimo_bodega"])
        st = float(it["stock"])
        row = {
            "codigo": it["codigo"],
            "nombre": it["nombre"],
            "categoria": it["categoria"],
            "stock_vitrina": sv,
            "stock_minimo_vitrina": sm_v,
            "stock_bodega": sb,
            "stock_minimo_bodega": sm_b,
            "stock": st,
            "unidad_medida": it["unidad_medida"],
        }
        if st <= 0:
            agotados_globales.append(row)
        else:
            if sv <= sm_v:
                bajo_vitrina.append(row)
            if sb <= sm_b:
                bajo_bodega.append(row)
    return {
        "bajo_vitrina": bajo_vitrina,
        "bajo_bodega": bajo_bodega,
        "agotados_globales": agotados_globales,
        "total_alertas": len(bajo_vitrina) + len(bajo_bodega) + len(agotados_globales),
    }


@router.get("/resumen-indicadores")
async def obtener_resumen_indicadores_endpoint(
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    catalogo = await obtener_catalogo_endpoint(solo_activos=True, db=db, current_user=current_user)
    fisicos = [it for it in catalogo if it["tipo_producto"] == "Fisico"]
    servicios = [it for it in catalogo if it["tipo_producto"] == "Servicio"]

    unid_bod = sum(float(it["stock_bodega"]) for it in fisicos)
    unid_vit = sum(float(it["stock_vitrina"]) for it in fisicos)
    unid_tot = sum(float(it["stock"]) for it in fisicos)
    val_bod_costo = sum(float(it["stock_bodega"]) * float(it["costo"]) for it in fisicos)
    val_vit_costo = sum(float(it["stock_vitrina"]) * float(it["costo"]) for it in fisicos)
    val_vit_venta = sum(float(it["stock_vitrina"]) * float(it["precio"]) for it in fisicos)
    val_inv_total = sum(float(it["stock"]) * float(it["costo"]) for it in fisicos)

    alertas = await obtener_alertas_endpoint(db=db, current_user=current_user)
    return {
        "total_articulos": len(catalogo),
        "total_fisicos": len(fisicos),
        "total_servicios": len(servicios),
        "unidades_bodega": round(unid_bod, 4),
        "unidades_vitrina": round(unid_vit, 4),
        "unidades_totales": round(unid_tot, 4),
        "valor_bodega_costo": round(val_bod_costo, 2),
        "valor_vitrina_costo": round(val_vit_costo, 2),
        "valor_vitrina_venta": round(val_vit_venta, 2),
        "valor_inventario_total": round(val_inv_total, 2),
        "alertas_bajo_vitrina": len(alertas["bajo_vitrina"]),
        "alertas_bajo_bodega": len(alertas["bajo_bodega"]),
        "alertas_agotados": len(alertas["agotados_globales"]),
        "total_alertas": alertas["total_alertas"],
    }
