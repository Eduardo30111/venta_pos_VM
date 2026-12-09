import asyncio
from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.exc import IntegrityError
from typing import List, Optional
from datetime import datetime, date
from sqlalchemy import func, or_, and_, case, cast, String
from ..database import get_db
from ..models.nomina import Comision, Asistencia, Liquidacion
from ..models.finanzas import Gasto, CuentaPorPagar, CuentaPorCobrar
from ..models.proveedor import Proveedor
from ..models.usuario import Usuario
from ..models.venta import Venta, DetalleVenta
from ..schemas.nomina import ComisionResponse, AsistenciaCreate, AsistenciaResponse, LiquidacionCreate, LiquidacionResponse
from ..services.caja_service import CajaService
from ..middleware.auth import get_current_user, require_admin, is_admin_role
from ..middleware.audit import log_audit
from ..async_lock import LazyAsyncLock

router = APIRouter(prefix="/nomina", tags=["nomina"])

_LIQ_NOMINA_LOCK = LazyAsyncLock()

async def _construir_cuenta_comisiones_usuario(
    db: AsyncSession,
    target_user: Usuario,
    fecha_inicio: Optional[str] = None,
    fecha_fin: Optional[str] = None,
):
    """Construye el resumen financiero completo de ventas y comisiones de un trabajador."""
    hoy_str = datetime.now().strftime("%Y-%m-%d")
    f_fecha_v = func.coalesce(Venta.fecha, func.date(Venta.created_at))

    # 1. Consultar todas las comisiones del trabajador unidas con Venta y DetalleVenta
    stmt = (
        select(Comision, Venta, DetalleVenta)
        .join(Venta, Comision.venta_id == Venta.id)
        .outerjoin(DetalleVenta, Comision.detalle_venta_id == DetalleVenta.id)
        .where(Comision.usuario_id == target_user.id)
        .order_by(Comision.id.desc())
    )
    if fecha_inicio:
        stmt = stmt.where(f_fecha_v >= fecha_inicio)
    if fecha_fin:
        stmt = stmt.where(f_fecha_v <= fecha_fin)

    res = await db.execute(stmt)
    rows = res.all()

    comision_generada = 0.0
    comision_pendiente = 0.0
    comision_pagada = 0.0
    comision_en_espera_caja = 0.0
    comision_hoy = 0.0
    total_vendido_comisiones = 0.0
    total_vendido_hoy = 0.0
    ventas_unicas_activas = set()
    ventas_unicas_hoy = set()
    historial = []

    for c, v, det in rows:
        est_c = str(c.estado or "")
        est_v = str(v.estado or "")
        monto_c = float(c.monto_comision or 0.0)
        val_srv = float(c.valor_servicio or (det.subtotal if det else 0.0) or 0.0)
        f_op = v.fecha or (v.created_at.strftime("%Y-%m-%d") if v.created_at else (c.created_at.strftime("%Y-%m-%d") if c.created_at else hoy_str))
        h_op = v.hora or (v.created_at.strftime("%H:%M:%S") if v.created_at else "")

        if est_v not in ("Anulada", "Devuelta_Operario") and est_c != "Anulada":
            if est_c == "Pendiente_Caja" or est_v == "Pendiente_Caja":
                comision_en_espera_caja = round(comision_en_espera_caja + monto_c, 2)
            else:
                comision_generada = round(comision_generada + monto_c, 2)
                total_vendido_comisiones = round(total_vendido_comisiones + val_srv, 2)
                ventas_unicas_activas.add(v.id)
                if est_c == "Pendiente":
                    comision_pendiente = round(comision_pendiente + monto_c, 2)
                elif est_c == "Liquidada":
                    comision_pagada = round(comision_pagada + monto_c, 2)
                if f_op == hoy_str:
                    comision_hoy = round(comision_hoy + monto_c, 2)
                    total_vendido_hoy = round(total_vendido_hoy + val_srv, 2)
                    ventas_unicas_hoy.add(v.id)

        historial.append(
            {
                "id": c.id,
                "venta_id": v.id,
                "venta_numero": v.numero or f"V-{v.id}",
                "fecha": f_op,
                "hora": h_op,
                "tipo_item": (det.tipo_item if det else None) or ("Servicio" if c.servicio_id else "Producto"),
                "item_nombre": (det.item_nombre if det else None) or ("Servicio" if c.servicio_id else "Producto"),
                "valor_venta": round(val_srv, 2),
                "utilidad": float(c.utilidad or 0.0),
                "porcentaje": float(c.porcentaje or 0.0),
                "monto_comision": round(monto_c, 2),
                "estado": est_c,
                "venta_estado": est_v,
                "cobrado_por": getattr(v, "cobrado_por_nombre", None) or "",
                "liquidacion_id": c.liquidacion_id,
            }
        )

    # 2. Métricas individuales del trabajador (operario o vendedor) sin mezclar productos de caja ni ventas de terceros
    f_venta_str = func.substr(
        func.coalesce(func.nullif(func.trim(Venta.fecha), ""), cast(Venta.created_at, String)),
        1,
        10,
    )
    stmt_det_propios = (
        select(DetalleVenta, Venta, f_venta_str.label("f_op"))
        .join(Venta, DetalleVenta.venta_id == Venta.id)
        .where(
            or_(
                DetalleVenta.responsable_usuario_id == target_user.id,
                and_(DetalleVenta.responsable_usuario_id.is_(None), Venta.usuario_id == target_user.id),
            ),
            func.coalesce(DetalleVenta.origen_linea, "OPERARIO") != "CAJA",
            Venta.estado.notin_(["Anulada", "Devuelta_Operario"]),
        )
    )
    if fecha_inicio:
        stmt_det_propios = stmt_det_propios.where(f_venta_str >= fecha_inicio)
    if fecha_fin:
        stmt_det_propios = stmt_det_propios.where(f_venta_str <= fecha_fin)

    det_propios_rows = (await db.execute(stmt_det_propios)).all()
    venta_ids_propios = list({v.id for _, v, _ in det_propios_rows})

    cxc_por_venta: dict = {}
    subtotal_orden_map: dict = {}
    if venta_ids_propios:
        cxc_res = await db.execute(
            select(CuentaPorCobrar.venta_id, func.coalesce(func.sum(CuentaPorCobrar.saldo_pendiente), 0.0))
            .where(CuentaPorCobrar.venta_id.in_(venta_ids_propios), CuentaPorCobrar.estado != "Anulada")
            .group_by(CuentaPorCobrar.venta_id)
        )
        for vid_c, s_c in cxc_res.all():
            cxc_por_venta[int(vid_c)] = float(s_c or 0.0)

        sub_tot_res = await db.execute(
            select(DetalleVenta.venta_id, func.coalesce(func.sum(DetalleVenta.subtotal), 0.0))
            .where(DetalleVenta.venta_id.in_(venta_ids_propios))
            .group_by(DetalleVenta.venta_id)
        )
        for vid_s, s_tot in sub_tot_res.all():
            subtotal_orden_map[int(vid_s)] = float(s_tot or 0.0)

    ventas_propias_agrupadas: dict = {}
    servicios_realizados_hoy_f = 0.0
    clientes_unicos_hoy = set()

    for det_p, v_p, f_op_v in det_propios_rows:
        vid = int(v_p.id)
        sub_bruto_v = subtotal_orden_map.get(vid, float(v_p.subtotal or v_p.total or 0.0))
        desc_v = float(v_p.descuento or 0.0)
        factor_v = (max(0.0, sub_bruto_v - desc_v) / sub_bruto_v) if (sub_bruto_v > 0 and desc_v > 0) else 1.0
        val_linea_neto = round(float(det_p.subtotal or 0.0) * factor_v, 2)

        grp = ventas_propias_agrupadas.get(vid)
        if grp is None:
            grp = {
                "venta": v_p,
                "f_op": f_op_v or hoy_str,
                "valor_op": 0.0,
            }
            ventas_propias_agrupadas[vid] = grp
        grp["valor_op"] = round(grp["valor_op"] + val_linea_neto, 2)

        if (f_op_v or "") == hoy_str:
            qty = float(det_p.cantidad or 1.0)
            servicios_realizados_hoy_f += qty if qty > 0 else 1.0

    valor_trabajos_hoy = 0.0
    valor_trabajos_total = 0.0
    dinero_recaudado_trabajos = 0.0
    dinero_recaudado_trabajos_hoy = 0.0
    pendiente_por_cobrar_trabajos = 0.0
    total_trabajado_completado = 0.0
    vendido_hoy_completado = 0.0
    ventas_completadas_set = set()
    ventas_hoy_completadas_set = set()

    for vid, grp in ventas_propias_agrupadas.items():
        v_p = grp["venta"]
        f_op_v = grp["f_op"]
        val_op = float(grp["valor_op"])
        est_v = str(v_p.estado or "Completada")

        valor_trabajos_total = round(valor_trabajos_total + val_op, 2)
        if f_op_v == hoy_str:
            valor_trabajos_hoy = round(valor_trabajos_hoy + val_op, 2)
            cli_doc_norm = str(getattr(v_p, "cliente_documento", "") or "").strip().lower()
            if getattr(v_p, "cliente_id", None):
                clientes_unicos_hoy.add(f"cid:{v_p.cliente_id}")
            elif cli_doc_norm not in ("", "consumidor final", "cf", "none", "null"):
                clientes_unicos_hoy.add(f"doc:{cli_doc_norm}")
            else:
                clientes_unicos_hoy.add(f"venta:{vid}")

        if est_v == "Pendiente_Caja":
            pendiente_por_cobrar_trabajos = round(pendiente_por_cobrar_trabajos + val_op, 2)
        else:
            total_trabajado_completado = round(total_trabajado_completado + val_op, 2)
            ventas_completadas_set.add(vid)
            if f_op_v == hoy_str:
                vendido_hoy_completado = round(vendido_hoy_completado + val_op, 2)
                ventas_hoy_completadas_set.add(vid)

            tot_v = float(v_p.total or 0.0)
            saldo_v = float(cxc_por_venta.get(vid, v_p.saldo_pendiente or 0.0))
            if v_p.saldo_pendiente is not None and vid in cxc_por_venta:
                saldo_v = min(float(v_p.saldo_pendiente), float(cxc_por_venta[vid]))
            saldo_v = max(0.0, saldo_v)
            ratio_cobrado = max(0.0, min(1.0, (tot_v - saldo_v) / tot_v)) if tot_v > 0 else 1.0
            rec_op = round(val_op * ratio_cobrado, 2)
            pend_op = round(max(0.0, val_op - rec_op), 2)
            dinero_recaudado_trabajos = round(dinero_recaudado_trabajos + rec_op, 2)
            pendiente_por_cobrar_trabajos = round(pendiente_por_cobrar_trabajos + pend_op, 2)
            if f_op_v == hoy_str:
                dinero_recaudado_trabajos_hoy = round(dinero_recaudado_trabajos_hoy + rec_op, 2)

    devueltas_cnt = int(
        (
            await db.execute(
                select(func.count(Venta.id)).where(
                    Venta.usuario_id == target_user.id,
                    Venta.estado == "Devuelta_Operario",
                )
            )
        ).scalar()
        or 0
    )

    total_trabajado_propio = total_trabajado_completado
    cant_ventas_usr = len(ventas_completadas_set)
    ventas_hoy_cnt = len(ventas_hoy_completadas_set)
    vendido_hoy_val = vendido_hoy_completado
    servicios_realizados_hoy_int = (
        int(servicios_realizados_hoy_f)
        if float(servicios_realizados_hoy_f).is_integer()
        else round(servicios_realizados_hoy_f, 2)
    )

    first_day_month = datetime(date.today().year, date.today().month, 1)
    liq_mes_res = await db.execute(
        select(func.coalesce(func.sum(Liquidacion.total_liquidado), 0.0)).where(
            Liquidacion.usuario_id == target_user.id,
            Liquidacion.created_at >= first_day_month,
            Liquidacion.estado == "Liquidado",
        )
    )
    total_liquidado_mes = float(liq_mes_res.scalar() or 0.0)

    liq_all_res = await db.execute(
        select(Liquidacion)
        .where(Liquidacion.usuario_id == target_user.id, Liquidacion.estado != "Anulado")
        .order_by(Liquidacion.id.desc())
    )
    liquidaciones = [
        {
            "id": l.id,
            "codigo_pago": l.codigo_pago or f"LIQ-{l.id}",
            "fecha": l.fecha_movimiento or (l.created_at.strftime("%Y-%m-%d") if l.created_at else ""),
            "hora": l.hora_movimiento or (l.created_at.strftime("%H:%M:%S") if l.created_at else ""),
            "tipo_operacion": l.tipo_operacion or "LIQUIDACION_TOTAL",
            "metodo_pago": l.metodo_pago or "Efectivo",
            "total_comisiones": float(l.total_comisiones or 0.0),
            "total_salario_fijo": float(l.total_salario_fijo or 0.0),
            "total_liquidado": float(l.total_liquidado or 0.0),
            "estado": l.estado,
            "observaciones": l.observaciones or "",
        }
        for l in liq_all_res.scalars().all()
    ]

    nombre_comp = f"{target_user.nombre or ''} {target_user.apellidos or ''}".strip() or target_user.usuario
    return {
        "ok": True,
        "usuario_id": target_user.id,
        "usuario": target_user.usuario,
        "nombre_completo": nombre_comp,
        "rol": target_user.rol,
        "tipo_remuneracion": target_user.tipo_remuneracion or "Porcentual",
        "porcentaje_comision": float(target_user.porcentaje_comision or 0.0),
        "salario_diario": float(target_user.salario_diario or 0.0),
        "total_vendido": round(total_trabajado_propio or total_vendido_comisiones, 2),
        "total_vendido_hoy": round(vendido_hoy_val, 2),
        "ventas_completadas": cant_ventas_usr,
        "ventas_hoy": ventas_hoy_cnt,
        "clientes_atendidos_hoy": len(clientes_unicos_hoy),
        "servicios_realizados_hoy": servicios_realizados_hoy_int,
        "valor_trabajos_hoy": round(valor_trabajos_hoy, 2),
        "valor_trabajos_total": round(valor_trabajos_total, 2),
        "dinero_recaudado_trabajos": round(dinero_recaudado_trabajos, 2),
        "dinero_recaudado_trabajos_hoy": round(dinero_recaudado_trabajos_hoy, 2),
        "pendiente_por_cobrar_trabajos": round(pendiente_por_cobrar_trabajos, 2),
        "ordenes_devueltas_count": devueltas_cnt,
        "comision_generada": round(comision_generada, 2),
        "comision_pendiente": round(comision_pendiente, 2),
        "comision_pagada": round(comision_pagada, 2),
        "comision_en_espera_caja": round(comision_en_espera_caja, 2),
        "comision_hoy": round(comision_hoy, 2),
        "total_liquidado_mes": round(total_liquidado_mes, 2),
        "historial": historial,
        "liquidaciones": liquidaciones,
    }


@router.get("/mi-cuenta")
async def get_mi_cuenta_comisiones(
    fecha_inicio: Optional[str] = None,
    fecha_fin: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    """Devuelve la cuenta completa de ventas y comisiones del empleado autenticado."""
    return await _construir_cuenta_comisiones_usuario(
        db, current_user, fecha_inicio=fecha_inicio, fecha_fin=fecha_fin
    )


@router.get("/mi-dashboard-operario")
async def get_mi_dashboard_operario(
    fecha_inicio: Optional[str] = None,
    fecha_fin: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    """Devuelve exclusivamente los 8 indicadores individuales del operario autenticado."""
    cuenta = await _construir_cuenta_comisiones_usuario(
        db, current_user, fecha_inicio=fecha_inicio, fecha_fin=fecha_fin
    )
    return {
        "ok": True,
        "usuario_id": cuenta["usuario_id"],
        "usuario": cuenta["usuario"],
        "nombre_completo": cuenta["nombre_completo"],
        "rol": cuenta["rol"],
        "porcentaje_comision": cuenta["porcentaje_comision"],
        "clientes_atendidos_hoy": cuenta["clientes_atendidos_hoy"],
        "servicios_realizados_hoy": cuenta["servicios_realizados_hoy"],
        "valor_trabajos_hoy": cuenta["valor_trabajos_hoy"],
        "dinero_recaudado_trabajos": cuenta["dinero_recaudado_trabajos"],
        "dinero_recaudado_trabajos_hoy": cuenta["dinero_recaudado_trabajos_hoy"],
        "pendiente_por_cobrar_trabajos": cuenta["pendiente_por_cobrar_trabajos"],
        "comision_generada": cuenta["comision_generada"],
        "comision_pendiente": cuenta["comision_pendiente"],
        "comision_pagada": cuenta["comision_pagada"],
        "comision_en_espera_caja": cuenta["comision_en_espera_caja"],
        "ordenes_devueltas_count": cuenta["ordenes_devueltas_count"],
    }


@router.get("/empleados/{id}/cuenta")
async def get_cuenta_empleado(
    id: int,
    usuario: Optional[str] = None,
    fecha_inicio: Optional[str] = None,
    fecha_fin: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    """Permite al Administrador (o al propio trabajador) consultar el estado detallado de su cuenta y comisiones."""
    target_user = None
    if usuario and usuario.strip():
        u_q = usuario.strip().lower()
        all_u = (await db.execute(select(Usuario))).scalars().all()
        for cand in all_u:
            nom_cand = f"{cand.nombre or ''} {cand.apellidos or ''}".strip().lower()
            if u_q in (str(cand.usuario or "").strip().lower(), nom_cand):
                target_user = cand
                break
    if target_user is None:
        res = await db.execute(select(Usuario).where(Usuario.id == id))
        target_user = res.scalars().first()
    if not target_user:
        raise HTTPException(status_code=404, detail="Trabajador no encontrado")
    if not is_admin_role(current_user) and current_user.id != target_user.id:
        raise HTTPException(status_code=403, detail="Solo un administrador puede consultar la cuenta de otro trabajador.")
    return await _construir_cuenta_comisiones_usuario(
        db, target_user, fecha_inicio=fecha_inicio, fecha_fin=fecha_fin
    )


@router.get("/mi-recaudo")
async def get_mi_recaudo(db: AsyncSession = Depends(get_db), current_user: Usuario = Depends(get_current_user)):
    """Obtiene el recaudo pendiente (comisiones), ventas del día y acumulado del usuario logueado."""
    cuenta = await _construir_cuenta_comisiones_usuario(db, current_user)
    return {
        "recaudo_diario": float(cuenta["comision_hoy"]),
        "recaudo_pendiente": float(cuenta["comision_pendiente"]),
        "ventas_hoy": int(cuenta["ventas_hoy"]),
        "total_mes": float(cuenta["total_liquidado_mes"]),
        "porcentaje_comision": float(cuenta["porcentaje_comision"]),
        "tipo_remuneracion": cuenta["tipo_remuneracion"],
        "usuario": cuenta["usuario"],
        "total_vendido": float(cuenta["total_vendido"]),
        "comision_generada": float(cuenta["comision_generada"]),
        "comision_pendiente": float(cuenta["comision_pendiente"]),
        "comision_pagada": float(cuenta["comision_pagada"]),
        "comision_en_espera_caja": float(cuenta["comision_en_espera_caja"]),
    }

@router.post("/solicitar-liquidacion")
async def solicitar_liquidacion(db: AsyncSession = Depends(get_db), current_user: Usuario = Depends(get_current_user)):
    """El empleado solicita su liquidación al administrador"""
    com_result = await db.execute(
        select(func.coalesce(func.sum(Comision.monto_comision), 0.0))
        .where(Comision.usuario_id == current_user.id, Comision.estado == 'Pendiente')
    )
    total_com = float(com_result.scalar() or 0.0)

    current_user.solicitud_liquidacion = datetime.now()
    await db.commit()
    await db.refresh(current_user)

    return {
        "ok": True,
        "message": "Solicitud de liquidación registrada con éxito",
        "usuario": current_user.usuario,
        "comisiones_pendientes": total_com,
        "solicitud_liquidacion": current_user.solicitud_liquidacion.isoformat() if current_user.solicitud_liquidacion else None
    }

@router.get("/solicitudes-pendientes")
async def get_solicitudes_pendientes(db: AsyncSession = Depends(get_db), current_user: Usuario = Depends(require_admin)):
    """Obtiene las solicitudes de liquidación activas para visualización del administrador"""
    result = await db.execute(
        select(Usuario).where(Usuario.rol != 'Administrador', Usuario.solicitud_liquidacion.isnot(None))
    )
    usuarios = result.scalars().all()
    ahora = datetime.now()

    solicitudes = []
    for u in usuarios:
        diff_seg = (ahora.astimezone() - u.solicitud_liquidacion).total_seconds() if (u.solicitud_liquidacion and u.solicitud_liquidacion.tzinfo) else ((ahora - u.solicitud_liquidacion).total_seconds() if u.solicitud_liquidacion else 99999)

        com_res = await db.execute(
            select(func.coalesce(func.sum(Comision.monto_comision), 0.0))
            .where(Comision.usuario_id == u.id, Comision.estado == 'Pendiente')
        )
        total_com = float(com_res.scalar() or 0.0)
        nombre_completo = f"{u.nombre or ''} {u.apellidos or ''}".strip() or u.usuario

        # Activa si se solicitó hace menos de 10 minutos (600s)
        activa = diff_seg <= 600

        solicitudes.append({
            "usuario_id": u.id,
            "usuario": u.usuario,
            "nombre_completo": nombre_completo,
            "rol": u.rol,
            "tipo_remuneracion": u.tipo_remuneracion or "Porcentual",
            "comisiones_pendientes": total_com,
            "solicitud_liquidacion": u.solicitud_liquidacion.isoformat() if u.solicitud_liquidacion else None,
            "segundos_transcurridos": int(diff_seg),
            "activa": activa
        })

    return solicitudes

@router.get("/empleados")
async def list_empleados(db: AsyncSession = Depends(get_db), current_user: Usuario = Depends(require_admin)):
    result = await db.execute(select(Usuario).order_by(Usuario.id.asc()))
    usuarios = result.scalars().all()
    ahora = datetime.now()

    empleados_list = []
    for u in usuarios:
        com_rows = (
            await db.execute(
                select(Comision.estado, func.coalesce(func.sum(Comision.monto_comision), 0.0))
                .where(Comision.usuario_id == u.id, Comision.estado.notin_(["Anulada", "Pendiente_Caja"]))
                .group_by(Comision.estado)
            )
        ).all()
        com_map = {str(est or ""): float(val or 0.0) for est, val in com_rows}
        total_pend = round(com_map.get("Pendiente", 0.0), 2)
        total_pag = round(com_map.get("Liquidada", 0.0), 2)
        total_gen = round(total_pend + total_pag, 2)

        if is_admin_role(u):
            tiene_config_com = (
                float(u.porcentaje_comision or 0.0) > 0.0
                or float(u.salario_diario or 0.0) > 0.0
                or total_gen > 0.0
            )
            if not tiene_config_com:
                continue

        sol_activa = False
        segundos = None
        estado_solicitud = "No solicitada"
        if u.solicitud_liquidacion:
            diff_seg = (ahora.astimezone() - u.solicitud_liquidacion).total_seconds() if u.solicitud_liquidacion.tzinfo else (ahora - u.solicitud_liquidacion).total_seconds()
            segundos = int(diff_seg)
            if diff_seg <= 600:
                sol_activa = True
                estado_solicitud = f"🟢 Solicitada (hace {int(diff_seg)}s)"
            else:
                estado_solicitud = f"🟡 Expirada (hace {int(diff_seg//60)}m)"

        nombre_comp = f"{u.nombre or ''} {u.apellidos or ''}".strip() or u.usuario

        empleados_list.append({
            "id": u.id,
            "usuario": u.usuario,
            "nombre": u.nombre,
            "apellidos": u.apellidos,
            "nombre_completo": nombre_comp,
            "rol": u.rol,
            "estado": u.estado or "Activo",
            "tipo_remuneracion": u.tipo_remuneracion or "Porcentual",
            "tipo_nomina": u.tipo_remuneracion or "Porcentual",
            "porcentaje_comision": u.porcentaje_comision or 0.0,
            "salario_diario": u.salario_diario or 0.0,
            "comisiones_acumuladas": total_pend,
            "comision_generada": total_gen,
            "comision_pendiente": total_pend,
            "comision_pagada": total_pag,
            "solicitud_liquidacion": u.solicitud_liquidacion.isoformat() if u.solicitud_liquidacion else None,
            "solicitud_activa": sol_activa,
            "solicitud_segundos": segundos,
            "estado_solicitud": estado_solicitud
        })

    return empleados_list

@router.get("/empleados/{id}/comisiones", response_model=List[ComisionResponse])
async def get_comisiones(id: int, db: AsyncSession = Depends(get_db), current_user: Usuario = Depends(get_current_user)):
    if not is_admin_role(current_user) and current_user.id != id:
        raise HTTPException(status_code=403, detail="Solo puede consultar sus propias comisiones.")
    result = await db.execute(select(Comision).where(Comision.usuario_id == id, Comision.estado == 'Pendiente'))
    return result.scalars().all()

@router.post("/asistencia", response_model=AsistenciaResponse)
async def register_asistencia(asistencia: AsistenciaCreate, db: AsyncSession = Depends(get_db), current_user: Usuario = Depends(get_current_user)):
    # Permitir a cualquier empleado registrar su propia asistencia al realizar venta; otros usuarios requieren admin
    if not is_admin_role(current_user) and asistencia.usuario_id != current_user.id:
        raise HTTPException(status_code=403, detail="Solo un Administrador puede registrar asistencia para otros empleados.")
    user_result = await db.execute(select(Usuario).where(Usuario.id == asistencia.usuario_id))
    user = user_result.scalars().first()
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")

    fecha_dt = datetime.strptime(asistencia.fecha, "%Y-%m-%d")
    fecha_str = fecha_dt.strftime("%Y-%m-%d")
    es_vendedor = str(user.rol or "").strip().lower() in ("vendedor", "vendedora")

    # Fase 3: El vendedor solo genera su salario diario cuando procesa su primera venta válida del día
    tiene_venta_valida = True
    if es_vendedor:
        v_fecha = func.coalesce(Venta.fecha, func.date(Venta.created_at))
        v_res = await db.execute(
            select(func.count(Venta.id)).where(
                Venta.usuario_id == user.id,
                v_fecha == fecha_str,
                Venta.estado == 'Completada'
            )
        )
        tiene_venta_valida = (v_res.scalar() or 0) > 0

    estado_final = asistencia.estado
    if es_vendedor and asistencia.estado == 'Presente' and not tiene_venta_valida:
        estado_final = 'Asistencia Marcada (Sin Venta)'
        salario_generado = 0.0
    else:
        salario_generado = (
            float(user.salario_diario or 0.0)
            if user.tipo_remuneracion in ('Fija', 'Mixta') and estado_final == 'Presente'
            else 0.0
        )

    res_exist = await db.execute(
        select(Asistencia).where(
            Asistencia.usuario_id == user.id,
            func.date(Asistencia.fecha) == fecha_str,
        )
    )
    db_asist = res_exist.scalars().first()
    if db_asist:
        if db_asist.estado != estado_final or (salario_generado > 0 and float(db_asist.salario_generado or 0.0) == 0.0):
            db_asist.estado = estado_final
            db_asist.salario_generado = salario_generado
            await db.commit()
            await db.refresh(db_asist)
        return db_asist
    
    db_asist = Asistencia(
        usuario_id=user.id,
        fecha=fecha_dt,
        estado=estado_final,
        registrado_por=current_user.id,
        salario_generado=salario_generado
    )
    db.add(db_asist)
    await db.commit()
    await db.refresh(db_asist)
    return db_asist

@router.get("/asistencia", response_model=List[AsistenciaResponse])
async def get_asistencias(fecha: str, db: AsyncSession = Depends(get_db), current_user: Usuario = Depends(get_current_user)):
    fecha_str = datetime.strptime(fecha, "%Y-%m-%d").strftime("%Y-%m-%d")
    q = select(Asistencia).where(func.date(Asistencia.fecha) == fecha_str)
    if not is_admin_role(current_user):
        q = q.where(Asistencia.usuario_id == current_user.id)
    result = await db.execute(q)
    return result.scalars().all()

@router.post("/liquidaciones", response_model=LiquidacionResponse)
async def create_liquidacion(liq: LiquidacionCreate, db: AsyncSession = Depends(get_db), current_user: Usuario = Depends(require_admin)):
    idem_clean = (getattr(liq, "idempotency_key", None) or "").strip() or None
    async with _LIQ_NOMINA_LOCK:
        try:
            # Idempotencia estricta para liquidaciones de nómina
            if idem_clean:
                res_l = await db.execute(select(Liquidacion).where(Liquidacion.idempotency_key == idem_clean))
                l_existente = res_l.scalars().first()
                if l_existente:
                    usr_res = await db.execute(select(Usuario).where(Usuario.id == l_existente.usuario_id))
                    target_user = usr_res.scalars().first()
                    nombre_emp = f"{target_user.nombre or ''} {target_user.apellidos or ''}".strip() if target_user else f"Usuario {l_existente.usuario_id}"
                    f_ref = l_existente.fecha_movimiento or (l_existente.created_at.strftime("%Y-%m-%d") if l_existente.created_at else "")
                    l_existente.nombre_persona = nombre_emp
                    l_existente.monto = float(l_existente.total_liquidado or 0.0)
                    l_existente.fecha = f"{f_ref} {l_existente.hora_movimiento or '00:00'}".strip() if f_ref else ""
                    l_existente.mes_anio = f"{f_ref[5:7]}-{f_ref[:4]}" if len(f_ref) >= 7 else ""
                    l_existente.repetido = True
                    return l_existente

            # Resolución segura del empleado (previene colisiones de ID entre usuarios.db y servidor)
            target_user = None
            usr_res = await db.execute(select(Usuario).where(Usuario.id == liq.usuario_id))
            target_user = usr_res.scalars().first()
            u_nom_req = (getattr(liq, "usuario_nombre", None) or "").strip()
            if u_nom_req:
                coincide_actual = False
                if target_user:
                    nom_act = f"{target_user.nombre or ''} {target_user.apellidos or ''}".strip().lower()
                    if u_nom_req.lower() in (nom_act, str(target_user.usuario or "").strip().lower()):
                        coincide_actual = True
                if not coincide_actual:
                    all_u = (await db.execute(select(Usuario))).scalars().all()
                    for cand in all_u:
                        nom_c = f"{cand.nombre or ''} {cand.apellidos or ''}".strip().lower()
                        if u_nom_req.lower() in (nom_c, str(cand.usuario or "").strip().lower()):
                            target_user = cand
                            break
            if not target_user:
                raise HTTPException(status_code=404, detail=f"Empleado no encontrado (ID {liq.usuario_id}, nombre '{u_nom_req}').")

            target_uid = target_user.id
            nombre_emp = f"{target_user.nombre or ''} {target_user.apellidos or ''}".strip() or target_user.usuario

            p_inicio = liq.periodo_inicio or datetime(2000, 1, 1)
            p_fin = liq.periodo_fin or datetime.now()
            # Normalizar fechas naive para compatibilidad con Asistencia.fecha (DateTime sin tz)
            p_inicio_naive = p_inicio.replace(tzinfo=None) if getattr(p_inicio, "tzinfo", None) else p_inicio
            p_fin_naive = p_fin.replace(tzinfo=None) if getattr(p_fin, "tzinfo", None) else p_fin

            # 1. Comisiones pendientes
            com_result = await db.execute(
                select(Comision)
                .with_for_update()
                .where(Comision.usuario_id == target_uid, Comision.estado == 'Pendiente')
                .order_by(Comision.id.asc())
            )
            comisiones = com_result.scalars().all()
            total_com = round(sum(float(c.monto_comision or 0.0) for c in comisiones), 2)

            # 2. Asistencias pendientes (NO liquidadas previamente -> evita re-pago infinito)
            asi_result = await db.execute(
                select(Asistencia)
                .with_for_update()
                .where(
                    Asistencia.usuario_id == target_uid,
                    Asistencia.fecha >= p_inicio_naive,
                    Asistencia.fecha <= p_fin_naive,
                    Asistencia.salario_generado > 0,
                    Asistencia.liquidacion_id.is_(None),
                )
                .order_by(Asistencia.id.asc())
            )
            asistencias = asi_result.scalars().all()
            total_sal = round(sum(float(a.salario_generado or 0.0) for a in asistencias), 2)
            total_pendiente_srv = round(total_com + total_sal, 2)

            tipo_op = str(getattr(liq, "tipo_operacion", None) or "LIQUIDACION_TOTAL").strip().upper()
            monto_pers = getattr(liq, "monto_personalizado", None)
            es_pago_explicito = (monto_pers is not None and float(monto_pers) > 0.0)

            if es_pago_explicito:
                total_liq = round(float(monto_pers), 2)
                sal_liq = round(float(getattr(liq, "salario_pagado", None) or min(total_sal, total_liq)), 2)
                com_liq = round(float(getattr(liq, "comisiones_pagadas", None) or max(0.0, total_liq - sal_liq)), 2)
            else:
                total_liq = total_pendiente_srv
                sal_liq = total_sal
                com_liq = total_com

            if total_liq <= 0.0:
                raise HTTPException(
                    status_code=400,
                    detail="El empleado no tiene comisiones ni salarios pendientes por liquidar.",
                )

            from ..services.fondos_service import FondosService
            estado_sol = str(getattr(liq, "estado_pago", None) or "Liquidado").strip().capitalize()
            es_obligacion_pendiente = (estado_sol == "Pendiente")

            ahora = datetime.now()
            f_mov = (getattr(liq, "fecha_movimiento", None) or "").strip()[:10] or ahora.strftime("%Y-%m-%d")
            h_mov = (getattr(liq, "hora_movimiento", None) or "").strip()[:8] or ahora.strftime("%H:%M:%S")
            f_reg = ahora.strftime("%Y-%m-%d %H:%M:%S")
            u_admin_nom = f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario
            cod_pago = (getattr(liq, "codigo_pago", None) or "").strip() or None

            if es_obligacion_pendiente:
                # REGLA: Obligación pendiente de nómina NO descuenta ningún fondo ni registra salida de dinero
                metodo = "Pendiente"
                cuenta_af = "NINGUNA"
                origen_f_val = None
            else:
                cuenta_af, metodo = FondosService.normalizar_origen_fondo(
                    getattr(liq, "origen_fondo", None),
                    liq.metodo_pago,
                )
                origen_f_val = cuenta_af
                # Validar saldo suficiente ANTES de crear la liquidación o modificar comisiones/asistencias
                await FondosService.validar_saldo_suficiente(
                    db=db,
                    codigo_fondo=cuenta_af,
                    monto=total_liq,
                    excepcion_saldo_negativo=bool(getattr(liq, "excepcion_saldo_negativo", False)),
                    es_admin=is_admin_role(current_user),
                    autorizado_por=u_admin_nom if getattr(liq, "excepcion_saldo_negativo", False) else None,
                    motivo_excepcion=getattr(liq, "motivo_excepcion", None) or liq.observaciones,
                )

            # 3. Liquidacion
            liquidacion = Liquidacion(
                usuario_id=target_uid,
                periodo_inicio=p_inicio_naive,
                periodo_fin=p_fin_naive,
                total_servicios_vendidos=len(comisiones),
                total_comisiones=com_liq,
                total_salario_fijo=sal_liq,
                total_liquidado=total_liq,
                metodo_pago=metodo,
                tipo_operacion=tipo_op,
                codigo_pago=cod_pago,
                fecha_movimiento=f_mov,
                hora_movimiento=h_mov,
                cuenta_afectada=cuenta_af,
                origen_fondo=origen_f_val,
                autorizado_por=u_admin_nom if getattr(liq, "excepcion_saldo_negativo", False) else None,
                sesion_caja_id=liq.sesion_caja_id if not es_obligacion_pendiente else None,
                estado="Pendiente" if es_obligacion_pendiente else "Liquidado",
                liquidado_por=current_user.id,
                observaciones=liq.observaciones,
                idempotency_key=idem_clean,
            )
            db.add(liquidacion)
            await db.flush()

            if not liquidacion.codigo_pago:
                liquidacion.codigo_pago = f"NOM-{liquidacion.id:05d}"
            ref_pago = liquidacion.codigo_pago

            # 4. Marcar comisiones y asistencias SOLO si se liquidó (si es Pendiente, quedan pendientes de pago)
            if not es_obligacion_pendiente:
                if not es_pago_explicito or total_liq >= (total_pendiente_srv - 0.01):
                    for c in comisiones:
                        c.estado = 'Liquidada'
                        c.liquidacion_id = liquidacion.id
                    for a in asistencias:
                        a.liquidacion_id = liquidacion.id
                else:
                    rem = total_liq
                    for a in asistencias:
                        v_a = float(a.salario_generado or 0.0)
                        if rem >= v_a - 0.01:
                            a.liquidacion_id = liquidacion.id
                            rem = round(rem - v_a, 2)
                    for c in comisiones:
                        v_c = float(c.monto_comision or 0.0)
                        if rem >= v_c - 0.01:
                            c.estado = 'Liquidada'
                            c.liquidacion_id = liquidacion.id
                            rem = round(rem - v_c, 2)

                # 5. Limpiar solicitud de liquidación del usuario
                target_user.solicitud_liquidacion = None

                # 6. Registrar salida real de dinero desde el fondo elegido (CAJA_FISICA / FONDO_GANANCIAS / BANCO)
                idem_base = idem_clean or f"NOMINA-{liquidacion.id}"
                mf = await CajaService.registrar_movimiento_financiero(
                    db=db,
                    tipo="PAGO_NOMINA",
                    categoria="Nomina",
                    naturaleza="EGRESO",
                    origen_modulo="NOMINA",
                    concepto=f"Pago Nómina ({tipo_op}) {ref_pago} - {nombre_emp}",
                    monto=total_liq,
                    metodo_pago=metodo,
                    cuenta_afectada=cuenta_af,
                    usuario=u_admin_nom,
                    referencia_origen=ref_pago,
                    entidad_origen_id=str(liquidacion.id),
                    tercero_nombre=nombre_emp,
                    sesion_id=liq.sesion_caja_id,
                    observaciones=liq.observaciones or f"Comisiones: {com_liq:,.0f} | Salarios: {sal_liq:,.0f}",
                    sincronizar_caja=(cuenta_af == "CAJA_FISICA"),
                    fecha_str=f_mov,
                    hora_str=h_mov,
                    idempotency_key=f"MF-{idem_base}",
                    validar_saldo=False,  # Ya validado arriba con lock
                    excepcion_saldo_negativo=bool(getattr(liq, "excepcion_saldo_negativo", False)),
                    es_admin=is_admin_role(current_user),
                    autorizado_por=u_admin_nom if getattr(liq, "excepcion_saldo_negativo", False) else None,
                    motivo_excepcion=getattr(liq, "motivo_excepcion", None),
                )

                # 7. Registro vinculado en tabla Gasto (tipo='Liquidacion_Nomina' para Control de Gastos sin doble conteo en P&G)
                gasto = Gasto(
                    concepto=f"Pago Nómina ({tipo_op}) - {nombre_emp}",
                    categoria="Nomina",
                    clasificacion="Gasto de Personal",
                    descripcion=f"Comisiones: ${com_liq:,.0f} | Salario: ${sal_liq:,.0f}",
                    valor=total_liq,
                    fecha=f_mov,
                    hora=h_mov,
                    fecha_pago=f"{f_mov} {h_mov}",
                    fecha_registro=f_reg,
                    metodo_pago=metodo,
                    estado="Pagado",
                    tipo="Liquidacion_Nomina",
                    origen_modulo="NOMINA",
                    origen_fondo=cuenta_af,
                    autorizado_por=u_admin_nom if getattr(liq, "excepcion_saldo_negativo", False) else None,
                    proveedor=nombre_emp,
                    comprobante=(getattr(liq, "comprobante", None) or ref_pago),
                    referencia_id=liquidacion.id,
                    usuario_id=current_user.id,
                    usuario_nombre=u_admin_nom,
                    sesion_caja_id=mf.sesion_caja_id,
                    observacion=liq.observaciones or "",
                    idempotency_key=f"GASTO-{idem_base}",
                )
                db.add(gasto)
                await db.flush()

                liquidacion.sesion_caja_id = mf.sesion_caja_id
                liquidacion.movimiento_financiero_id = mf.id
                liquidacion.gasto_id = gasto.id
            else:
                # Obligación pendiente: crear gasto en estado Pendiente para trazabilidad sin tocar fondos
                idem_base = idem_clean or f"NOMINA-{liquidacion.id}"
                gasto_pend = Gasto(
                    concepto=f"Obligación Nómina Pendiente ({tipo_op}) - {nombre_emp}",
                    categoria="Nomina",
                    clasificacion="Gasto de Personal",
                    descripcion=f"Comisiones: ${com_liq:,.0f} | Salario: ${sal_liq:,.0f} (Pendiente de pago)",
                    valor=total_liq,
                    fecha=f_mov,
                    hora=h_mov,
                    fecha_pago=None,
                    fecha_registro=f_reg,
                    metodo_pago="Pendiente",
                    estado="Pendiente",
                    tipo="Liquidacion_Nomina",
                    origen_modulo="NOMINA",
                    origen_fondo=None,
                    proveedor=nombre_emp,
                    comprobante=(getattr(liq, "comprobante", None) or ref_pago),
                    referencia_id=liquidacion.id,
                    usuario_id=current_user.id,
                    usuario_nombre=u_admin_nom,
                    observacion=liq.observaciones or "Obligación registrada como pendiente",
                    idempotency_key=f"GASTO-{idem_base}",
                )
                db.add(gasto_pend)
                await db.flush()
                liquidacion.gasto_id = gasto_pend.id

            await log_audit(
                db=db,
                modulo="NOMINA",
                accion="LIQUIDAR_NOMINA",
                entidad_id=liquidacion.id,
                usuario_id=current_user.id,
                usuario_nombre=u_admin_nom,
                valor_nuevo={
                    "usuario_id": target_uid,
                    "empleado": nombre_emp,
                    "tipo_operacion": tipo_op,
                    "codigo_pago": ref_pago,
                    "total_comisiones": com_liq,
                    "total_salario_fijo": sal_liq,
                    "total_liquidado": total_liq,
                    "metodo_pago": metodo,
                    "cuenta_afectada": cuenta_af,
                    "fecha_movimiento": f_mov,
                },
                auto_commit=False,
            )
            await db.commit()
            await db.refresh(liquidacion)

            # Campos de conveniencia
            liquidacion.nombre_persona = nombre_emp
            liquidacion.monto = liquidacion.total_liquidado
            liquidacion.fecha = f"{f_mov} {h_mov[:5]}"
            liquidacion.mes_anio = f"{f_mov[5:7]}-{f_mov[:4]}" if len(f_mov) >= 7 else ""
            return liquidacion

        except IntegrityError:
            await db.rollback()
            if idem_clean:
                res_l = await db.execute(select(Liquidacion).where(Liquidacion.idempotency_key == idem_clean))
                l_existente = res_l.scalars().first()
                if l_existente:
                    usr_res = await db.execute(select(Usuario).where(Usuario.id == l_existente.usuario_id))
                    target_user = usr_res.scalars().first()
                    nombre_emp = f"{target_user.nombre or ''} {target_user.apellidos or ''}".strip() if target_user else f"Usuario {l_existente.usuario_id}"
                    f_ref = l_existente.fecha_movimiento or (l_existente.created_at.strftime("%Y-%m-%d") if l_existente.created_at else "")
                    l_existente.nombre_persona = nombre_emp
                    l_existente.monto = float(l_existente.total_liquidado or 0.0)
                    l_existente.fecha = f"{f_ref} {l_existente.hora_movimiento or '00:00'}".strip() if f_ref else ""
                    l_existente.mes_anio = f"{f_ref[5:7]}-{f_ref[:4]}" if len(f_ref) >= 7 else ""
                    l_existente.repetido = True
                    return l_existente
            raise HTTPException(status_code=409, detail="Conflicto de concurrencia al liquidar nómina.")
        except HTTPException:
            await db.rollback()
            raise
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=400, detail=str(e))

@router.get("/liquidaciones", response_model=List[LiquidacionResponse])
async def list_liquidaciones(db: AsyncSession = Depends(get_db), current_user: Usuario = Depends(get_current_user)):
    query = select(Liquidacion)
    if current_user.rol != 'Administrador':
        query = query.where(Liquidacion.usuario_id == current_user.id)
    result = await db.execute(query.order_by(Liquidacion.id.desc()))
    liqs = result.scalars().all()

    users_res = await db.execute(select(Usuario))
    users_map = {u.id: (f"{u.nombre or ''} {u.apellidos or ''}".strip() or u.usuario) for u in users_res.scalars().all()}

    for l in liqs:
        l.nombre_persona = users_map.get(l.usuario_id, f"Usuario {l.usuario_id}")
        l.monto = l.total_liquidado
        f_ref = l.fecha_movimiento or (l.created_at.strftime("%Y-%m-%d") if l.created_at else "")
        h_ref = (l.hora_movimiento or (l.created_at.strftime("%H:%M") if l.created_at else ""))[:5]
        l.fecha = f"{f_ref} {h_ref}".strip() if f_ref else ""
        l.mes_anio = f"{f_ref[5:7]}-{f_ref[:4]}" if len(f_ref) >= 7 else ""

    return liqs

@router.get("/mis-comisiones")
async def get_mis_comisiones(
    incluir_historial: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    """Retorna las comisiones pendientes (o historial completo) del usuario logueado con detalles de venta e ítem."""
    stmt = (
        select(Comision, Venta, DetalleVenta)
        .join(Venta, Comision.venta_id == Venta.id)
        .outerjoin(DetalleVenta, Comision.detalle_venta_id == DetalleVenta.id)
        .where(Comision.usuario_id == current_user.id)
    )
    if not incluir_historial:
        stmt = stmt.where(Comision.estado == "Pendiente")
    result = await db.execute(stmt.order_by(Comision.id.desc()))
    rows = result.all()
    comisiones = []
    for c, v, det in rows:
        f_txt = (
            f"{v.fecha} {(v.hora or '')[:5]}".strip()
            if v and v.fecha
            else (c.created_at.strftime("%Y-%m-%d %H:%M") if c.created_at else "")
        )
        comisiones.append({
            "id": c.id,
            "venta_id": c.venta_id,
            "venta_numero": (v.numero if v else None) or f"V-{c.venta_id}",
            "fecha": f_txt,
            "tipo_item": (det.tipo_item if det else None) or ("Servicio" if c.servicio_id else "Producto"),
            "item_nombre": (det.item_nombre if det else None) or ("Servicio" if c.servicio_id else "Producto"),
            "valor_venta": float(c.valor_servicio or 0.0),
            "utilidad": float(c.utilidad or 0.0),
            "porcentaje": float(c.porcentaje or 0.0),
            "monto_comision": float(c.monto_comision or 0.0),
            "estado": c.estado,
        })
    return comisiones

@router.get("/liquidaciones/{id}", response_model=LiquidacionResponse)
async def get_liquidacion(id: int, db: AsyncSession = Depends(get_db), current_user: Usuario = Depends(get_current_user)):
    result = await db.execute(select(Liquidacion).where(Liquidacion.id == id))
    liq = result.scalars().first()
    if not liq:
        raise HTTPException(status_code=404, detail="Liquidación no encontrada")
    if not is_admin_role(current_user) and liq.usuario_id != current_user.id:
        raise HTTPException(status_code=403, detail="Solo puede consultar sus propias liquidaciones.")
    usr = await db.execute(select(Usuario).where(Usuario.id == liq.usuario_id))
    u = usr.scalars().first()
    liq.nombre_persona = (f"{u.nombre or ''} {u.apellidos or ''}".strip() or u.usuario) if u else f"Usuario {liq.usuario_id}"
    liq.monto = liq.total_liquidado
    liq.fecha = liq.created_at.strftime("%Y-%m-%d %H:%M") if liq.created_at else ""
    liq.mes_anio = liq.created_at.strftime("%m-%Y") if liq.created_at else ""
    return liq

@router.get("/proveedores")
async def list_proveedores_nomina(db: AsyncSession = Depends(get_db), current_user: Usuario = Depends(get_current_user)):
    """Obtiene los proveedores y sus saldos pendientes por pagar generados por ventas de productos y servicios"""
    res = await db.execute(select(Proveedor).order_by(Proveedor.id.asc()))
    proveedores = res.scalars().all()
    
    resultado = []
    for p in proveedores:
        cxp_res = await db.execute(
            select(func.coalesce(func.sum(CuentaPorPagar.saldo_pendiente), 0.0), func.count(CuentaPorPagar.id))
            .where(CuentaPorPagar.proveedor_id == p.id, CuentaPorPagar.estado.in_(["Pendiente", "Parcial"]))
        )
        row_cxp = cxp_res.first()
        saldo_pendiente = float(row_cxp[0] or 0.0) if (row_cxp and int(row_cxp[1] or 0) > 0) else float(p.saldo_acumulado or 0.0)
        resultado.append({
            "id": p.id,
            "nombre": p.nombre,
            "documento_nit": p.documento_nit,
            "telefono": p.telefono or "",
            "saldo_acumulado": saldo_pendiente,
            "saldo_pendiente": saldo_pendiente
        })
    return resultado

@router.get("/proveedores/historial")
async def list_historial_proveedores(mes_anio: Optional[str] = None, db: AsyncSession = Depends(get_db), current_user: Usuario = Depends(get_current_user)):
    """Obtiene el historial de liquidaciones / pagos realizados a proveedores a través de Gastos de tipo 'Pago_Proveedor' o 'Proveedor'"""
    query = select(Gasto).where(Gasto.tipo.in_(["Pago_Proveedor", "Proveedor"])).order_by(Gasto.id.desc())
    res = await db.execute(query)
    gastos = res.scalars().all()
    
    historial = []
    for g in gastos:
        fecha_str = g.fecha or (g.created_at.strftime("%Y-%m-%d %H:%M") if g.created_at else "")
        mes_str = g.fecha[:7] if g.fecha and len(g.fecha) >= 7 else (g.created_at.strftime("%m-%Y") if g.created_at else "")
        if mes_anio and mes_anio != "Todos" and mes_str != mes_anio:
            continue
        
        nombre_prov = g.proveedor or g.concepto.replace("Pago a Proveedor - ", "").replace("Liquidación proveedor: ", "").strip()
        historial.append({
            "id": g.id,
            "id_liquidacion": g.id,
            "persona_id": g.referencia_id,
            "nombre_persona": nombre_prov,
            "monto": float(g.valor or 0.0),
            "fecha": fecha_str,
            "mes_anio": mes_str,
            "concepto": g.concepto
        })
    return historial

@router.post("/liquidaciones/{liq_id}/pagar")
async def pagar_liquidacion_nomina_pendiente(
    liq_id: int,
    payload: Optional[dict] = Body(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
):
    """Liquida y paga una obligación de nómina previamente registrada en estado Pendiente desde el fondo seleccionado."""
    from ..services.fondos_service import FondosService
    data = payload or {}
    async with _LIQ_NOMINA_LOCK:
        res_l = await db.execute(select(Liquidacion).with_for_update().where(Liquidacion.id == liq_id))
        liq = res_l.scalars().first()
        if not liq:
            raise HTTPException(status_code=404, detail=f"No existe la liquidación #{liq_id}.")
        if liq.estado == "Liquidado":
            raise HTTPException(status_code=400, detail=f"La liquidación #{liq_id} ya fue pagada.")
        if liq.estado == "Anulado":
            raise HTTPException(status_code=400, detail=f"La liquidación #{liq_id} está anulada.")

        total_liq = round(float(liq.total_liquidado or 0.0), 2)
        cuenta_af, metodo = FondosService.normalizar_origen_fondo(
            data.get("origen_fondo"),
            data.get("metodo_pago") or "Efectivo",
        )
        u_admin_nom = f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario
        exc_neg = bool(data.get("excepcion_saldo_negativo", False))
        mot_exc = data.get("motivo_excepcion")

        await FondosService.validar_saldo_suficiente(
            db=db,
            codigo_fondo=cuenta_af,
            monto=total_liq,
            excepcion_saldo_negativo=exc_neg,
            es_admin=is_admin_role(current_user),
            autorizado_por=u_admin_nom if exc_neg else None,
            motivo_excepcion=mot_exc,
        )

        usr_res = await db.execute(select(Usuario).where(Usuario.id == liq.usuario_id))
        target_user = usr_res.scalars().first()
        nombre_emp = f"{target_user.nombre or ''} {target_user.apellidos or ''}".strip() if target_user else f"Usuario {liq.usuario_id}"

        ahora = datetime.now()
        f_mov = str(data.get("fecha_movimiento") or liq.fecha_movimiento or ahora.strftime("%Y-%m-%d"))[:10]
        h_mov = str(data.get("hora_movimiento") or liq.hora_movimiento or ahora.strftime("%H:%M:%S"))[:8]
        ref_pago = liq.codigo_pago or f"NOM-{liq.id:05d}"

        mf = await CajaService.registrar_movimiento_financiero(
            db=db,
            tipo="PAGO_NOMINA",
            categoria="Nomina",
            naturaleza="EGRESO",
            origen_modulo="NOMINA",
            concepto=f"Pago Nómina {ref_pago} - {nombre_emp}",
            monto=total_liq,
            metodo_pago=metodo,
            cuenta_afectada=cuenta_af,
            usuario=u_admin_nom,
            referencia_origen=ref_pago,
            entidad_origen_id=str(liq.id),
            tercero_nombre=nombre_emp,
            sesion_id=data.get("sesion_caja_id"),
            observaciones=str(data.get("observaciones") or liq.observaciones or ""),
            sincronizar_caja=(cuenta_af == "CAJA_FISICA"),
            fecha_str=f_mov,
            hora_str=h_mov,
            idempotency_key=str(data.get("idempotency_key") or f"MF-PAGAR-NOM-{liq.id}"),
            validar_saldo=False,
            excepcion_saldo_negativo=exc_neg,
            es_admin=is_admin_role(current_user),
            autorizado_por=u_admin_nom if exc_neg else None,
            motivo_excepcion=mot_exc,
        )

        liq.estado = "Liquidado"
        liq.metodo_pago = metodo
        liq.cuenta_afectada = cuenta_af
        liq.origen_fondo = cuenta_af
        liq.fecha_movimiento = f_mov
        liq.hora_movimiento = h_mov
        liq.sesion_caja_id = mf.sesion_caja_id
        liq.movimiento_financiero_id = mf.id
        if exc_neg:
            liq.autorizado_por = u_admin_nom

        if liq.gasto_id:
            res_g = await db.execute(select(Gasto).where(Gasto.id == liq.gasto_id))
            g = res_g.scalars().first()
            if g:
                g.estado = "Pagado"
                g.metodo_pago = metodo
                g.origen_fondo = cuenta_af
                g.fecha_pago = f"{f_mov} {h_mov}"
                g.sesion_caja_id = mf.sesion_caja_id

        await log_audit(
            db=db,
            modulo="NOMINA",
            accion="PAGAR_LIQUIDACION_PENDIENTE",
            entidad_id=liq.id,
            usuario_id=current_user.id,
            usuario_nombre=u_admin_nom,
            valor_nuevo={"liquidacion_id": liq.id, "monto": total_liq, "origen_fondo": cuenta_af, "metodo_pago": metodo},
            auto_commit=False,
        )
        await db.commit()
        return {
            "ok": True,
            "liquidacion_id": liq.id,
            "codigo_pago": ref_pago,
            "estado": "Liquidado",
            "monto": total_liq,
            "origen_fondo": cuenta_af,
            "metodo_pago": metodo,
            "movimiento_financiero_id": mf.id,
        }


@router.post("/liquidaciones/{liq_id}/revertir")
async def revertir_liquidacion_nomina(
    liq_id: int,
    payload: Optional[dict] = Body(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
):
    """Anula/revierte una liquidación de nómina mediante contra-asiento auditable restituyendo el fondo original."""
    from ..models.caja import MovimientoFondo, MovimientoFinanciero
    from ..services.fondos_service import FondosService

    data = payload or {}
    motivo = str(data.get("motivo") or "").strip()
    if len(motivo) < 5:
        raise HTTPException(status_code=400, detail="Debe indicar un motivo detallado para revertir la liquidación (mínimo 5 caracteres).")

    async with _LIQ_NOMINA_LOCK:
        res_l = await db.execute(select(Liquidacion).with_for_update().where(Liquidacion.id == liq_id))
        liq = res_l.scalars().first()
        if not liq:
            raise HTTPException(status_code=404, detail=f"No existe la liquidación #{liq_id}.")
        if liq.estado == "Anulado":
            raise HTTPException(status_code=400, detail=f"La liquidación #{liq_id} ya fue anulada/revertida.")

        u_admin_nom = f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario
        estaba_pagada = (liq.estado == "Liquidado")
        liq.estado = "Anulado"
        liq.observaciones = f"{liq.observaciones or ''} | Revertida: {motivo}".strip(" |")

        # Reabrir comisiones y asistencias asociadas
        res_coms = await db.execute(select(Comision).where(Comision.liquidacion_id == liq.id))
        for c in res_coms.scalars().all():
            c.estado = "Pendiente"
            c.liquidacion_id = None
        res_asist = await db.execute(select(Asistencia).where(Asistencia.liquidacion_id == liq.id))
        for a in res_asist.scalars().all():
            a.liquidacion_id = None

        # Anular gasto vinculado
        if liq.gasto_id:
            res_g = await db.execute(select(Gasto).where(Gasto.id == liq.gasto_id))
            g = res_g.scalars().first()
            if g:
                g.estado = "Anulado"
                g.observacion = f"{g.observacion or ''} | Revertida: {motivo}".strip(" |")

        reverso_info = None
        if estaba_pagada:
            ref_pago = liq.codigo_pago or f"NOM-{liq.id:05d}"
            # Buscar movimiento de fondo original para revertirlo auditadamente
            res_mfnd = await db.execute(
                select(MovimientoFondo).where(
                    MovimientoFondo.modulo_origen == "NOMINA",
                    MovimientoFondo.estado == "Aplicado",
                    (MovimientoFondo.referencia_documento == ref_pago) | (MovimientoFondo.entidad_origen_id == str(liq.id)),
                ).order_by(MovimientoFondo.id.desc())
            )
            mfnd = res_mfnd.scalars().first()
            if mfnd:
                reverso_info = await FondosService.revertir_movimiento_fondo(
                    db=db,
                    movimiento_id=mfnd.id,
                    motivo=f"Reverso liquidación nómina {ref_pago}: {motivo}",
                    usuario=u_admin_nom,
                    autorizado_por=u_admin_nom,
                )
            if liq.movimiento_financiero_id:
                res_mf = await db.execute(select(MovimientoFinanciero).where(MovimientoFinanciero.id == liq.movimiento_financiero_id))
                mf_orig = res_mf.scalars().first()
                if mf_orig:
                    mf_orig.estado = "Anulado"

        await log_audit(
            db=db,
            modulo="NOMINA",
            accion="REVERTIR_LIQUIDACION",
            entidad_id=liq.id,
            usuario_id=current_user.id,
            usuario_nombre=u_admin_nom,
            valor_nuevo={
                "liquidacion_id": liq.id,
                "monto": float(liq.total_liquidado or 0.0),
                "origen_fondo": liq.origen_fondo or liq.cuenta_afectada,
                "motivo": motivo,
                "reverso_fondo_id": reverso_info.get("reverso_id") if reverso_info else None,
            },
            auto_commit=False,
        )
        await db.commit()
        return {
            "ok": True,
            "liquidacion_id": liq.id,
            "estado": "Anulado",
            "autorizado_por": u_admin_nom,
            "motivo": motivo,
            "reverso_fondo": reverso_info,
        }


@router.post("/proveedores/{id}/liquidar")
async def liquidar_proveedor_nomina_proxy(
    id: int,
    payload: Optional[dict] = Body(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
):
    """Reenvía de forma segura al endpoint canónico de liquidación de proveedores respetando el monto y medio de pago solicitados"""
    from .proveedores import liquidar_proveedor, LiquidarProveedorRequest
    req_obj = LiquidarProveedorRequest(**(payload or {}))
    return await liquidar_proveedor(id=id, req=req_obj, db=db, current_user=current_user)

