from datetime import datetime
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import func
from typing import Optional, Dict, Any, List

from ..database import get_db
from ..models.venta import Venta, DetalleVenta, Pago
from ..models.producto import Producto
from ..models.finanzas import CuentaPorCobrar, Abono, Gasto
from ..models.cliente import Cliente
from ..models.caja import SesionCaja, MovimientoCaja, MovimientoFinanciero
from ..models.nomina import Comision, Asistencia, Liquidacion
from ..models.usuario import Usuario
from ..middleware.auth import get_current_user

router = APIRouter(prefix="/contabilidad", tags=["contabilidad"])

# Tipos de gasto que representan liquidaciones de pasivos ya contabilizados
# en COGS (proveedores) o en Nómina Devengada (no se suman dos veces en P&G).
TIPOS_GASTO_INTERNOS = ("Liquidacion_Nomina", "Proveedor", "Pago_Proveedor")


@router.get("/resumen-financiero")
async def get_resumen_financiero(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    fecha: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
) -> Dict[str, Any]:
    hoy_str = datetime.now().strftime("%Y-%m-%d")
    if fecha:
        fecha_inicio = fecha
        fecha_fin = fecha
    f_ini = fecha_inicio or hoy_str
    f_fin = fecha_fin or f_ini

    v_fecha = func.coalesce(Venta.fecha, func.date(Venta.created_at))

    # 1. Ventas activas
    res_act = await db.execute(
        select(func.sum(Venta.total), func.count(Venta.id)).where(
            v_fecha >= f_ini,
            v_fecha <= f_fin,
            Venta.estado != "Anulada",
            Venta.estado != "Pendiente_Caja",
        )
    )
    row_act = res_act.first()
    total_ventas = float((row_act[0] if row_act else 0.0) or 0.0)
    cant_ventas = int((row_act[1] if row_act else 0) or 0)
    ticket_promedio = (total_ventas / cant_ventas) if cant_ventas > 0 else 0.0

    # 2. Ventas anuladas
    res_anu = await db.execute(
        select(func.sum(Venta.total), func.count(Venta.id)).where(
            v_fecha >= f_ini,
            v_fecha <= f_fin,
            Venta.estado == "Anulada",
        )
    )
    row_anu = res_anu.first()
    total_anuladas = float((row_anu[0] if row_anu else 0.0) or 0.0)
    cant_anuladas = int((row_anu[1] if row_anu else 0) or 0)

    # 3. Desglose por método de pago
    res_pag = await db.execute(
        select(Pago.metodo, func.sum(Pago.monto))
        .join(Venta, Pago.venta_id == Venta.id)
        .where(
            v_fecha >= f_ini,
            v_fecha <= f_fin,
            Venta.estado != "Anulada",
            Venta.estado != "Pendiente_Caja",
        )
        .group_by(Pago.metodo)
    )
    metodos_map: Dict[str, float] = {}
    for m_raw, val in res_pag.all():
        m_norm = (m_raw or "Efectivo").strip().capitalize()
        metodos_map[m_norm] = metodos_map.get(m_norm, 0.0) + float(val or 0.0)

    efectivo_ventas = metodos_map.get("Efectivo", 0.0)
    transferencia_ventas = metodos_map.get("Transferencia", 0.0)
    fiado_ventas = metodos_map.get("Fiado", 0.0)

    # 4. Control de Caja Física
    res_mc = await db.execute(
        select(MovimientoCaja.tipo, func.sum(MovimientoCaja.monto))
        .where(MovimientoCaja.fecha >= f_ini, MovimientoCaja.fecha <= f_fin)
        .group_by(MovimientoCaja.tipo)
    )
    movs_caja = {t: float(val or 0.0) for t, val in res_mc.all()}

    base_inicial_caja = movs_caja.get("APERTURA", 0.0)
    ingresos_ventas_efectivo = movs_caja.get("VENTA_EFECTIVO", efectivo_ventas)
    ingresos_abonos_efectivo = movs_caja.get("ABONO_EFECTIVO", 0.0)
    egresos_caja = movs_caja.get("EGRESO", 0.0)
    retiros_caja = movs_caja.get("RETIRO", 0.0)
    devoluciones_caja = movs_caja.get("DEVOLUCION_VENTA", 0.0)
    ajustes_caja = movs_caja.get("AJUSTE", 0.0)

    efectivo_esperado_caja = (
        base_inicial_caja
        + ingresos_ventas_efectivo
        + ingresos_abonos_efectivo
        - egresos_caja
        - retiros_caja
        - devoluciones_caja
        + ajustes_caja
    )

    # Abonos en transferencia (Banco)
    ab_fecha = func.coalesce(Abono.fecha, func.date(Abono.created_at))
    res_ab_tr = await db.execute(
        select(func.sum(Abono.monto)).where(
            ab_fecha >= f_ini,
            ab_fecha <= f_fin,
            func.lower(Abono.metodo) != "efectivo",
        )
    )
    abonos_transferencia = float(res_ab_tr.scalar() or 0.0)

    # 5. Deuda global actual de clientes
    res_deuda = await db.execute(
        select(func.sum(CuentaPorCobrar.saldo_pendiente)).where(CuentaPorCobrar.estado == "Pendiente")
    )
    deuda_total_clientes = float(res_deuda.scalar() or 0.0)

    # 6. Desglose detallado por Operario
    users_res = await db.execute(select(Usuario))
    users_map = {
        u.id: (f"{u.nombre or ''} {u.apellidos or ''}".strip() or u.usuario)
        for u in users_res.scalars().all()
    }

    res_v_op = await db.execute(
        select(Venta).where(
            v_fecha >= f_ini,
            v_fecha <= f_fin,
            Venta.estado != "Anulada",
            Venta.estado != "Pendiente_Caja",
        )
    )
    ventas_op_list = res_v_op.scalars().all()
    v_ids_op = [v.id for v in ventas_op_list]
    pagos_por_venta_op: Dict[int, List[Pago]] = {}
    if v_ids_op:
        res_p_op = await db.execute(select(Pago).where(Pago.venta_id.in_(v_ids_op)))
        for p_row in res_p_op.scalars().all():
            pagos_por_venta_op.setdefault(p_row.venta_id, []).append(p_row)

    op_stats: Dict[str, Dict[str, Any]] = {}
    for v in ventas_op_list:
        op_name = v.operario_nombre or users_map.get(v.usuario_id, f"Usuario {v.usuario_id}")
        entry = op_stats.setdefault(
            op_name,
            {
                "operario": op_name,
                "total_vendido": 0.0,
                "cant_ventas": 0,
                "efectivo": 0.0,
                "transferencia": 0.0,
                "fiado": 0.0,
            },
        )
        entry["total_vendido"] += float(v.total or 0.0)
        entry["cant_ventas"] += 1
        p_rows = pagos_por_venta_op.get(v.id, [])
        if p_rows:
            for p_r in p_rows:
                mp = (p_r.metodo or "Efectivo").strip().capitalize()
                if mp == "Efectivo":
                    entry["efectivo"] += float(p_r.monto or 0.0)
                elif mp == "Transferencia":
                    entry["transferencia"] += float(p_r.monto or 0.0)
                elif mp == "Fiado":
                    entry["fiado"] += float(p_r.monto or 0.0)
        else:
            mp = (v.metodo_pago_principal or "Efectivo").strip().capitalize()
            if mp == "Efectivo":
                entry["efectivo"] += float(v.total or 0.0)
            elif mp == "Transferencia":
                entry["transferencia"] += float(v.total or 0.0)
            elif mp == "Fiado":
                entry["fiado"] += float(v.total or 0.0)

    operarios_list = sorted(op_stats.values(), key=lambda x: x["total_vendido"], reverse=True)

    suma_metodos = efectivo_ventas + transferencia_ventas + fiado_ventas
    diferencia_metodos = total_ventas - suma_metodos
    hay_inconsistencia_ventas = abs(diferencia_metodos) > 0.01

    return {
        "ventas_totales_facturadas": total_ventas,
        "cantidad_ventas": cant_ventas,
        "ganancia_neta_estimada": round(total_ventas - egresos_caja, 2),
        "periodo": {"inicio": f_ini, "fin": f_fin},
        "ventas": {
            "total_ventas": total_ventas,
            "cant_ventas": cant_ventas,
            "ticket_promedio": ticket_promedio,
            "total_anuladas": total_anuladas,
            "cant_anuladas": cant_anuladas,
        },
        "metodos_pago": {
            "efectivo": efectivo_ventas,
            "transferencia": transferencia_ventas,
            "fiado": fiado_ventas,
            "abonos_efectivo": ingresos_abonos_efectivo,
            "abonos_transferencia": abonos_transferencia,
            "suma_metodos": suma_metodos,
            "inconsistencia": hay_inconsistencia_ventas,
            "diferencia": diferencia_metodos,
            "pct_efectivo": (efectivo_ventas / total_ventas * 100.0) if total_ventas > 0 else 0.0,
            "pct_transferencia": (transferencia_ventas / total_ventas * 100.0) if total_ventas > 0 else 0.0,
            "pct_fiado": (fiado_ventas / total_ventas * 100.0) if total_ventas > 0 else 0.0,
        },
        "caja_fisica": {
            "base_inicial": base_inicial_caja,
            "ventas_efectivo": ingresos_ventas_efectivo,
            "abonos_efectivo": ingresos_abonos_efectivo,
            "egresos": egresos_caja,
            "retiros": retiros_caja,
            "devoluciones": devoluciones_caja,
            "ajustes": ajustes_caja,
            "efectivo_esperado": efectivo_esperado_caja,
        },
        "cartera": {"total_deuda_clientes": deuda_total_clientes},
        "operarios": operarios_list,
    }


@router.get("/metricas")
async def get_metricas_contables(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
) -> Dict[str, Any]:
    hoy_str = datetime.now().strftime("%Y-%m-%d")
    f_ini = fecha_inicio or hoy_str
    f_fin = fecha_fin or f_ini

    v_fecha = func.coalesce(Venta.fecha, func.date(Venta.created_at))
    g_fecha = func.coalesce(Gasto.fecha, func.date(Gasto.created_at))
    ab_fecha = func.coalesce(Abono.fecha, func.date(Abono.created_at))

    # 1. Ventas activas y anuladas
    r_act = (
        await db.execute(
            select(func.sum(Venta.total), func.count(Venta.id)).where(
                v_fecha >= f_ini,
                v_fecha <= f_fin,
                Venta.estado != "Anulada",
                Venta.estado != "Pendiente_Caja",
            )
        )
    ).first()
    ventas_activas = float((r_act[0] if r_act else 0.0) or 0.0)
    cant_activas = int((r_act[1] if r_act else 0) or 0)

    r_anu = (
        await db.execute(
            select(func.sum(Venta.total), func.count(Venta.id)).where(
                v_fecha >= f_ini,
                v_fecha <= f_fin,
                Venta.estado == "Anulada",
            )
        )
    ).first()
    ventas_anuladas = float((r_anu[0] if r_anu else 0.0) or 0.0)
    cant_anuladas = int((r_anu[1] if r_anu else 0) or 0)

    ventas_brutas = ventas_activas + ventas_anuladas
    ventas_netas = ventas_activas
    ticket_promedio = (ventas_netas / cant_activas) if cant_activas > 0 else 0.0

    # 2. Métodos de pago en ventas netas
    res_mp = await db.execute(
        select(Pago.metodo, func.sum(Pago.monto))
        .join(Venta, Pago.venta_id == Venta.id)
        .where(
            v_fecha >= f_ini,
            v_fecha <= f_fin,
            Venta.estado != "Anulada",
            Venta.estado != "Pendiente_Caja",
        )
        .group_by(Pago.metodo)
    )
    map_metodos: Dict[str, float] = {}
    for m_raw, val in res_mp.all():
        m_norm = (m_raw or "Efectivo").strip().capitalize()
        map_metodos[m_norm] = map_metodos.get(m_norm, 0.0) + float(val or 0.0)

    ventas_efectivo = map_metodos.get("Efectivo", 0.0)
    ventas_transferencia = map_metodos.get("Transferencia", 0.0)
    ventas_fiado = map_metodos.get("Fiado", 0.0)

    # 3. Costo de Ventas (COGS) histórico: productos físicos + costo de servicios de terceros (proveedores)
    res_cogs = await db.execute(
        select(func.sum(DetalleVenta.cantidad * func.coalesce(DetalleVenta.costo_unitario, 0.0)))
        .join(Venta, DetalleVenta.venta_id == Venta.id)
        .where(
            v_fecha >= f_ini,
            v_fecha <= f_fin,
            Venta.estado != "Anulada",
            Venta.estado != "Pendiente_Caja",
        )
    )
    cogs_total = round(float(res_cogs.scalar() or 0.0), 2)
    utilidad_bruta = round(ventas_netas - cogs_total, 2)
    margen_bruto_pct = (utilidad_bruta / ventas_netas * 100.0) if ventas_netas > 0 else 0.0

    # 4. Gastos Operativos desglosados en 4 categorías (excluye liquidaciones internas ya reflejadas en COGS/Nómina)
    gastos_por_cat = {
        "Operativo diario": 0.0,
        "Fijo periódico": 0.0,
        "Variable": 0.0,
        "Extraordinario": 0.0,
    }
    gastos_pagados = 0.0
    gastos_pendientes = 0.0
    gastos_transferencia = 0.0
    egresos_banco_totales = 0.0

    res_g = await db.execute(
        select(Gasto).where(
            g_fecha >= f_ini,
            g_fecha <= f_fin,
            func.coalesce(Gasto.estado, "Pagado") != "Anulado",
        )
    )
    gastos_rows_all = res_g.scalars().all()
    gastos_rows = []
    for g in gastos_rows_all:
        val = float(g.valor or 0.0)
        est = g.estado or "Pagado"
        es_liquidacion_interna = (g.tipo or "") in TIPOS_GASTO_INTERNOS

        if est == "Pagado" and (g.metodo_pago or "").strip().lower() == "transferencia":
            egresos_banco_totales += val

        if es_liquidacion_interna:
            continue

        gastos_rows.append(g)
        cat_name = (g.categoria or g.clasificacion or "Operativo diario").lower()
        if "fijo" in cat_name:
            cat_std = "Fijo periódico"
        elif "variable" in cat_name:
            cat_std = "Variable"
        elif "extraordinario" in cat_name or "imprevisto" in cat_name:
            cat_std = "Extraordinario"
        else:
            cat_std = "Operativo diario"

        gastos_por_cat[cat_std] = gastos_por_cat.get(cat_std, 0.0) + val
        if est == "Pagado":
            gastos_pagados += val
            if (g.metodo_pago or "").strip().lower() == "transferencia":
                gastos_transferencia += val
        else:
            gastos_pendientes += val

    total_gastos = round(sum(gastos_por_cat.values()), 2)

    # 5. Comisiones / Nómina devengada y pagada en el período (usa fecha operativa real de venta / pago)
    res_com = await db.execute(
        select(func.sum(Comision.monto_comision))
        .join(Venta, Comision.venta_id == Venta.id)
        .where(
            v_fecha >= f_ini,
            v_fecha <= f_fin,
            Comision.estado.notin_(["Anulada", "Pendiente_Caja"]),
            Venta.estado.notin_(["Anulada", "Pendiente_Caja"]),
        )
    )
    comisiones_dev = float(res_com.scalar() or 0.0)

    a_fecha = func.date(Asistencia.fecha)
    res_sal = await db.execute(
        select(func.sum(Asistencia.salario_generado)).where(
            a_fecha >= f_ini,
            a_fecha <= f_fin,
        )
    )
    salarios_dev = float(res_sal.scalar() or 0.0)
    nomina_devengada_base = round(comisiones_dev + salarios_dev, 2)

    # Pagos reales de nómina del período y obligaciones pendientes globales
    l_fecha = func.coalesce(Liquidacion.fecha_movimiento, func.date(Liquidacion.created_at))
    res_liq_nom = await db.execute(
        select(Liquidacion).where(
            l_fecha >= f_ini,
            l_fecha <= f_fin,
            Liquidacion.estado == "Liquidado",
        )
    )
    pagos_nomina_ef = 0.0
    pagos_nomina_tr = 0.0
    pagos_nomina_otros = 0.0
    for ln in res_liq_nom.scalars().all():
        m_ln = float(ln.total_liquidado or 0.0)
        met_ln = (getattr(ln, "metodo_pago", "Efectivo") or "Efectivo").strip().lower()
        if met_ln == "transferencia":
            pagos_nomina_tr += m_ln
        elif met_ln in ("otra cuenta", "otro", "otra"):
            pagos_nomina_otros += m_ln
        else:
            pagos_nomina_ef += m_ln
    pagos_nomina_realizados = round(pagos_nomina_ef + pagos_nomina_tr + pagos_nomina_otros, 2)

    # Evitar doble conteo: si ya hubo devengo en comisiones/asistencias se reconoce el devengo;
    # si hubo pagos directos/anticipos/sincronizados sin devengo previo en servidor, se reconoce el pago real.
    comisiones_totales = round(max(nomina_devengada_base, pagos_nomina_realizados), 2)

    res_com_pend = await db.execute(
        select(func.coalesce(func.sum(Comision.monto_comision), 0.0)).where(Comision.estado == "Pendiente")
    )
    res_sal_pend = await db.execute(
        select(func.coalesce(func.sum(Asistencia.salario_generado), 0.0)).where(
            Asistencia.salario_generado > 0,
            Asistencia.liquidacion_id.is_(None),
        )
    )
    obligaciones_nomina_pend = round(float(res_com_pend.scalar() or 0.0) + float(res_sal_pend.scalar() or 0.0), 2)

    metricas_nomina = {
        "gasto_personal_devengado": comisiones_totales,
        "salarios_devengados": round(salarios_dev, 2),
        "comisiones_devengadas": round(comisiones_dev, 2),
        "ajustes_devengados": 0.0,
        "pagos_nomina_realizados": pagos_nomina_realizados,
        "pagos_efectivo": round(pagos_nomina_ef, 2),
        "pagos_transferencia": round(pagos_nomina_tr, 2),
        "pagos_otra_cuenta": round(pagos_nomina_otros, 2),
        "obligaciones_pendientes": obligaciones_nomina_pend,
    }

    # 5b. Pagos a proveedores y obligaciones pendientes de proveedores (sin duplicar CMV en P&G)
    from ..models.proveedor import LiquidacionProveedor
    from ..models.finanzas import CuentaPorPagar
    lp_fecha = func.substr(func.coalesce(LiquidacionProveedor.fecha, func.date(LiquidacionProveedor.created_at)), 1, 10)
    res_lp = await db.execute(
        select(LiquidacionProveedor).where(
            lp_fecha >= f_ini,
            lp_fecha <= f_fin,
            func.coalesce(LiquidacionProveedor.estado, "Completada") != "Revertida",
        )
    )
    pagos_prov_ef = 0.0
    pagos_prov_tr = 0.0
    for lp in res_lp.scalars().all():
        neto_lp = max(0.0, float(lp.monto_pagado or 0.0) - float(getattr(lp, "dinero_de_mas", 0.0) or 0.0))
        if (lp.metodo_pago or "Efectivo").strip().lower() == "transferencia":
            pagos_prov_tr += neto_lp
        else:
            pagos_prov_ef += neto_lp
    pagos_proveedores_totales = round(pagos_prov_ef + pagos_prov_tr, 2)

    res_cxp_pend = await db.execute(
        select(func.coalesce(func.sum(CuentaPorPagar.saldo_pendiente), 0.0)).where(
            CuentaPorPagar.estado.notin_(["Pagada", "Anulada", "Pendiente_Caja"])
        )
    )
    obligaciones_proveedores_pend = round(float(res_cxp_pend.scalar() or 0.0), 2)

    res_g_pend_glob = await db.execute(
        select(func.coalesce(func.sum(Gasto.valor), 0.0)).where(
            Gasto.estado.in_(["Pendiente", "Vencido"]),
            Gasto.tipo.notin_(list(TIPOS_GASTO_INTERNOS)),
        )
    )
    gastos_pendientes_globales = round(float(res_g_pend_glob.scalar() or 0.0), 2)
    obligaciones_pendientes_totales = round(
        gastos_pendientes_globales + obligaciones_nomina_pend + obligaciones_proveedores_pend, 2
    )

    utilidad_operacional_neta = round(utilidad_bruta - total_gastos - comisiones_totales, 2)
    margen_neto_pct = (utilidad_operacional_neta / ventas_netas * 100.0) if ventas_netas > 0 else 0.0

    # 6. Flujo de Caja Física y Abonos (sin multiplicar base de apertura en rangos multi-día)
    res_mc = await db.execute(
        select(MovimientoCaja.tipo, func.sum(MovimientoCaja.monto))
        .where(MovimientoCaja.fecha >= f_ini, MovimientoCaja.fecha <= f_fin)
        .group_by(MovimientoCaja.tipo)
    )
    movs = {t: float(val or 0.0) for t, val in res_mc.all()}
    # Saldo inicial del período: base de la PRIMERA sesión del rango (nunca suma repetida de N aperturas)
    res_primera_ses = await db.execute(
        select(SesionCaja.monto_inicial)
        .where(SesionCaja.fecha_apertura >= f_ini, SesionCaja.fecha_apertura <= f_fin)
        .order_by(SesionCaja.id.asc())
        .limit(1)
    )
    primera_base = res_primera_ses.scalar()
    if primera_base is not None:
        apertura_caja = float(primera_base or 0.0)
    else:
        res_prev_cierre = await db.execute(
            select(SesionCaja.monto_real_contado)
            .where(SesionCaja.fecha_apertura < f_ini, SesionCaja.estado == "Cerrada")
            .order_by(SesionCaja.id.desc())
            .limit(1)
        )
        apertura_caja = float(res_prev_cierre.scalar() or 0.0)

    ingresos_ventas_efectivo = movs.get("VENTA_EFECTIVO", ventas_efectivo)
    ingresos_abonos_cartera = movs.get("ABONO_EFECTIVO", 0.0)
    egresos_caja = movs.get("EGRESO", 0.0)
    retiros_caja = movs.get("RETIRO", 0.0)
    devoluciones_caja = movs.get("DEVOLUCION_VENTA", 0.0)
    ajustes_caja = movs.get("AJUSTE", 0.0)

    flujo_neto_caja_periodo = round(
        ingresos_ventas_efectivo
        + ingresos_abonos_cartera
        - egresos_caja
        - retiros_caja
        - devoluciones_caja
        + ajustes_caja,
        2,
    )
    efectivo_esperado_caja = round(apertura_caja + flujo_neto_caja_periodo, 2)

    res_ab_tr = await db.execute(
        select(func.sum(Abono.monto)).where(
            ab_fecha >= f_ini,
            ab_fecha <= f_fin,
            func.lower(Abono.metodo) != "efectivo",
        )
    )
    abonos_transferencia = float(res_ab_tr.scalar() or 0.0)

    # 7. Diferencia de Caja acumulada
    res_dif = await db.execute(
        select(func.sum(SesionCaja.diferencia)).where(
            SesionCaja.fecha_cierre.isnot(None),
            SesionCaja.fecha_apertura >= f_ini,
            SesionCaja.fecha_apertura <= f_fin,
        )
    )
    diferencia_caja_acumulada = float(res_dif.scalar() or 0.0)

    # 8. Cartera y Deudores desde CuentaPorCobrar + Cliente
    res_cxc_tot = await db.execute(
        select(func.sum(CuentaPorCobrar.saldo_pendiente)).where(CuentaPorCobrar.estado == "Pendiente")
    )
    saldo_cartera_pendiente = round(float(res_cxc_tot.scalar() or 0.0), 2)

    res_deudores = await db.execute(
        select(
            Cliente.documento,
            Cliente.nombre,
            Cliente.telefono,
            func.sum(CuentaPorCobrar.saldo_pendiente).label("saldo"),
        )
        .join(CuentaPorCobrar, CuentaPorCobrar.cliente_id == Cliente.id)
        .where(CuentaPorCobrar.estado == "Pendiente", CuentaPorCobrar.saldo_pendiente > 0)
        .group_by(Cliente.id, Cliente.documento, Cliente.nombre, Cliente.telefono)
        .order_by(func.sum(CuentaPorCobrar.saldo_pendiente).desc())
        .limit(15)
    )
    top_deudores = [
        {
            "cedula": doc,
            "documento": doc,
            "nombre": nom,
            "telefono": tel or "",
            "saldo_pendiente": round(float(sal or 0.0), 2),
        }
        for doc, nom, tel, sal in res_deudores.all()
    ]

    # 9. Rendimiento por Operario
    users_res = await db.execute(select(Usuario))
    users_map = {
        u.id: (f"{u.nombre or ''} {u.apellidos or ''}".strip() or u.usuario)
        for u in users_res.scalars().all()
    }
    res_v_list = await db.execute(
        select(Venta).where(
            v_fecha >= f_ini,
            v_fecha <= f_fin,
            Venta.estado != "Anulada",
            Venta.estado != "Pendiente_Caja",
        )
    )
    ventas_periodo = res_v_list.scalars().all()
    v_ids_per = [v.id for v in ventas_periodo]
    pagos_por_venta_per: Dict[int, List[Pago]] = {}
    if v_ids_per:
        res_p_per = await db.execute(select(Pago).where(Pago.venta_id.in_(v_ids_per)))
        for pr in res_p_per.scalars().all():
            pagos_por_venta_per.setdefault(pr.venta_id, []).append(pr)

    op_map: Dict[str, Dict[str, Any]] = {}
    diarias_map: Dict[str, Dict[str, Any]] = {}
    for v in ventas_periodo:
        op_name = v.operario_nombre or users_map.get(v.usuario_id, f"Usuario {v.usuario_id}")
        st = op_map.setdefault(
            op_name,
            {
                "operario": op_name,
                "total_vendido": 0.0,
                "cant_ventas": 0,
                "efectivo": 0.0,
                "transferencia": 0.0,
                "fiado": 0.0,
            },
        )
        tot_v = float(v.total or 0.0)
        st["total_vendido"] += tot_v
        st["cant_ventas"] += 1
        p_rows = pagos_por_venta_per.get(v.id, [])
        if p_rows:
            for pr in p_rows:
                mp = (pr.metodo or "Efectivo").strip().capitalize()
                if mp == "Efectivo":
                    st["efectivo"] += float(pr.monto or 0.0)
                elif mp == "Transferencia":
                    st["transferencia"] += float(pr.monto or 0.0)
                elif mp == "Fiado":
                    st["fiado"] += float(pr.monto or 0.0)
        else:
            mp = (v.metodo_pago_principal or "Efectivo").strip().capitalize()
            if mp == "Efectivo":
                st["efectivo"] += tot_v
            elif mp == "Transferencia":
                st["transferencia"] += tot_v
            elif mp == "Fiado":
                st["fiado"] += tot_v

        f_key = v.fecha or (v.created_at.strftime("%Y-%m-%d") if v.created_at else f_ini)
        d_item = diarias_map.setdefault(f_key, {"fecha": f_key, "total": 0.0, "cantidad": 0})
        d_item["total"] += tot_v
        d_item["cantidad"] += 1

    operarios_stats = sorted(op_map.values(), key=lambda x: x["total_vendido"], reverse=True)

    ventas_diarias = []
    for f_key in sorted(diarias_map.keys()):
        d = diarias_map[f_key]
        try:
            d_label = datetime.strptime(f_key, "%Y-%m-%d").strftime("%d %b")
        except Exception:
            d_label = f_key[-5:]
        ventas_diarias.append(
            {
                "fecha": f_key,
                "dia_label": d_label,
                "total": d["total"],
                "cantidad": d["cantidad"],
            }
        )

    dia_mejor = max(ventas_diarias, key=lambda x: x["total"]) if ventas_diarias else None
    dia_peor = min(ventas_diarias, key=lambda x: x["total"]) if len(ventas_diarias) >= 2 else None

    # 10. Top 15 productos/servicios más vendidos
    res_top = await db.execute(
        select(
            DetalleVenta.item_codigo,
            DetalleVenta.item_nombre,
            func.sum(DetalleVenta.cantidad),
            func.sum(DetalleVenta.subtotal),
            func.sum(DetalleVenta.cantidad * func.coalesce(DetalleVenta.costo_unitario, 0.0)),
        )
        .join(Venta, DetalleVenta.venta_id == Venta.id)
        .where(
            v_fecha >= f_ini,
            v_fecha <= f_fin,
            Venta.estado != "Anulada",
            Venta.estado != "Pendiente_Caja",
        )
        .group_by(DetalleVenta.item_codigo, DetalleVenta.item_nombre)
        .order_by(func.sum(DetalleVenta.subtotal).desc())
        .limit(15)
    )
    top_productos = []
    for cod, nom, unid, tf_raw, ct_raw in res_top.all():
        tf = float(tf_raw or 0.0)
        ct = float(ct_raw or 0.0)
        gan = tf - ct
        mg = (gan / tf * 100.0) if tf > 0 else 0.0
        top_productos.append(
            {
                "codigo": cod,
                "nombre": nom,
                "unidades": int(round(float(unid or 0.0))),
                "facturado": tf,
                "costo": ct,
                "ganancia": gan,
                "margen_pct": mg,
            }
        )
    top_utilidad_productos = sorted(top_productos, key=lambda x: x["ganancia"], reverse=True)[:5]

    gastos_mayores = [
        {
            "id_gasto": g.id,
            "concepto": g.concepto,
            "valor": float(g.valor or 0.0),
            "fecha": g.fecha or "",
            "categoria": g.categoria or "Operativo diario",
            "estado": g.estado or "Pagado",
        }
        for g in sorted(gastos_rows, key=lambda x: float(x.valor or 0.0), reverse=True)[:5]
    ]

    res_low = await db.execute(
        select(Producto)
        .where(Producto.estado == "Activo", Producto.stock <= 5)
        .order_by(Producto.stock.asc())
        .limit(10)
    )
    productos_stock_bajo = [
        {
            "codigo": p.codigo,
            "nombre": p.nombre,
            "stock": float(p.stock or 0.0),
            "precio": float(p.precio_venta or 0.0),
            "costo": float(p.precio_costo or 0.0),
        }
        for p in res_low.scalars().all()
    ]

    # 11. Bancos y Valor de Inventario (sin descartar sesiones abiertas ni duplicar EDIT-VENTA)
    res_banco = await db.execute(
        select(
            func.sum(SesionCaja.monto_transferencias_esperado),
            func.sum(SesionCaja.monto_transferencias_verificado),
            func.sum(SesionCaja.diferencia_banco),
        ).where(
            SesionCaja.fecha_apertura >= f_ini,
            SesionCaja.fecha_apertura <= f_fin,
        )
    )
    rb = res_banco.first()
    banco_verificado = float((rb[1] if rb else 0.0) or 0.0)
    diferencia_banco_acum = float((rb[2] if rb else 0.0) or 0.0)

    # IDs de ventas activas y anuladas en este período para no duplicar ajustes EDIT-VENTA / ANULACION-VENTA
    res_v_act_p = await db.execute(
        select(Venta.id).where(
            v_fecha >= f_ini,
            v_fecha <= f_fin,
            Venta.estado.notin_(["Anulada", "Pendiente_Caja"]),
        )
    )
    refs_edit_periodo = {f"EDIT-VENTA-{vid}" for vid in res_v_act_p.scalars().all()}
    res_v_anu_p = await db.execute(
        select(Venta.id).where(
            v_fecha >= f_ini,
            v_fecha <= f_fin,
            Venta.estado == "Anulada",
        )
    )
    refs_anul_periodo = {f"ANULACION-VENTA-{vid}" for vid in res_v_anu_p.scalars().all()}

    res_b_mf = await db.execute(
        select(MovimientoFinanciero).where(
            MovimientoFinanciero.fecha >= f_ini,
            MovimientoFinanciero.fecha <= f_fin,
            MovimientoFinanciero.cuenta_afectada == "BANCO_TRANSFERENCIA",
            MovimientoFinanciero.estado != "Anulado",
        )
    )
    egresos_banco_mf = 0.0
    ingresos_banco_extra = 0.0
    devoluciones_banco_mf = 0.0
    ajustes_banco_mf = 0.0
    salidas_internas_banco = 0.0
    for bmf in res_b_mf.scalars().all():
        val_b = float(bmf.monto or 0.0)
        ref_b = str(bmf.referencia_origen or "")
        if bmf.tipo in ("GASTO_PAGADO", "PAGO_PROVEEDOR", "EGRESO_PROVEEDOR", "PAGO_NOMINA", "COMPRA_INVENTARIO"):
            egresos_banco_mf += val_b
        elif bmf.tipo in ("CONSIGNACION_BANCO", "INGRESO_EXTRAORDINARIO", "APORTE_CAPITAL_EXTERNO", "REVERSO_LIQUIDACION_DUENO"):
            ingresos_banco_extra += val_b
        elif bmf.tipo in ("TRANSFERENCIA_INTERNA", "LIQUIDACION_DUENO"):
            salidas_internas_banco += abs(val_b)
        elif bmf.tipo == "DEVOLUCION_VENTA":
            if ref_b not in refs_anul_periodo:
                devoluciones_banco_mf += val_b
        elif bmf.tipo in ("AJUSTE_AUTORIZADO", "AJUSTE_CONCILIACION_ENTRADA", "AJUSTE_CONCILIACION_SALIDA"):
            if ref_b not in refs_edit_periodo:
                ajustes_banco_mf += val_b

    egresos_banco_final = round(egresos_banco_mf if egresos_banco_mf > 0 else egresos_banco_totales, 2)
    ingresos_banco_totales = round(ventas_transferencia + abonos_transferencia + ingresos_banco_extra, 2)
    flujo_banco_calculado = round(
        ingresos_banco_totales
        - egresos_banco_final
        - salidas_internas_banco
        - devoluciones_banco_mf
        + ajustes_banco_mf,
        2,
    )
    dinero_bancos = flujo_banco_calculado

    # Otros fondos disponibles (cuenta OTRA_CUENTA)
    res_otra_mf = await db.execute(
        select(MovimientoFinanciero.naturaleza, MovimientoFinanciero.tipo, func.sum(MovimientoFinanciero.monto))
        .where(
            MovimientoFinanciero.fecha >= f_ini,
            MovimientoFinanciero.fecha <= f_fin,
            MovimientoFinanciero.cuenta_afectada == "OTRA_CUENTA",
            MovimientoFinanciero.estado != "Anulado",
        )
        .group_by(MovimientoFinanciero.naturaleza, MovimientoFinanciero.tipo)
    )
    otros_fondos_neto = 0.0
    for nat_o, tipo_o, val_o in res_otra_mf.all():
        v_o = float(val_o or 0.0)
        if (nat_o or "").upper() == "INGRESO" or tipo_o in ("INGRESO_EXTRAORDINARIO", "INGRESO_TRANSFERENCIA_INTERNA"):
            otros_fondos_neto += v_o
        else:
            otros_fondos_neto -= v_o
    otros_fondos_neto = round(otros_fondos_neto, 2)

    res_val_inv = await db.execute(
        select(func.sum(Producto.stock * func.coalesce(Producto.precio_costo, 0.0))).where(
            Producto.estado == "Activo",
            Producto.stock > 0,
        )
    )
    valor_inventario = float(res_val_inv.scalar() or 0.0)

    conceptos_22 = [
        {"numero": 1, "codigo": "ING-01", "concepto": "1. Ingresos Brutos por Ventas", "valor": ventas_brutas, "tipo": "Ingreso", "descripcion": "Facturación total generada (activas + anuladas)."},
        {"numero": 2, "codigo": "DEV-02", "concepto": "2. Devoluciones y Ventas Anuladas", "valor": -ventas_anuladas, "tipo": "Deducción", "descripcion": "Ventas canceladas o revertidas con retorno a inventario."},
        {"numero": 3, "codigo": "ING-03", "concepto": "3. Ingresos Netos Operacionales", "valor": ventas_netas, "tipo": "Ingreso Neto", "descripcion": "Facturación real efectiva después de cancelaciones."},
        {"numero": 4, "codigo": "COS-04", "concepto": "4. Costo de Mercancía Vendida (COGS)", "valor": -cogs_total, "tipo": "Costo", "descripcion": "Costo real de compra de los productos físicos facturados."},
        {"numero": 5, "codigo": "UTI-05", "concepto": "5. Utilidad Bruta Comercial", "valor": utilidad_bruta, "tipo": "Resultado", "descripcion": "Ganancia antes de descontar gastos operativos."},
        {"numero": 6, "codigo": "MAR-06", "concepto": "6. Margen Bruto Comercial (%)", "valor": margen_bruto_pct, "tipo": "Porcentaje", "descripcion": "Porcentaje de beneficio bruto sobre ingresos netos."},
        {"numero": 7, "codigo": "GAS-07", "concepto": "7. Gastos Operativos Diarios", "valor": -gastos_por_cat.get("Operativo diario", 0.0), "tipo": "Gasto", "descripcion": "Consumibles, insumos menores, transporte y aseo."},
        {"numero": 8, "codigo": "GAS-08", "concepto": "8. Gastos Fijos Periódicos", "valor": -gastos_por_cat.get("Fijo periódico", 0.0), "tipo": "Gasto", "descripcion": "Arriendo, servicios públicos, suscripciones fijas."},
        {"numero": 9, "codigo": "GAS-09", "concepto": "9. Gastos Variables", "valor": -gastos_por_cat.get("Variable", 0.0), "tipo": "Gasto", "descripcion": "Mantenimientos, publicidad, comisiones externas."},
        {"numero": 10, "codigo": "GAS-10", "concepto": "10. Gastos Extraordinarios / Imprevistos", "valor": -gastos_por_cat.get("Extraordinario", 0.0), "tipo": "Gasto", "descripcion": "Reparaciones urgentes o contingencias no habituales."},
        {"numero": 11, "codigo": "GAS-11", "concepto": "11. Total Gastos Operacionales", "valor": -total_gastos, "tipo": "Gasto Total", "descripcion": "Suma de los 4 rubros de gastos en el período."},
        {"numero": 12, "codigo": "UTI-12", "concepto": "12. Utilidad Antes de Nómina y Comisiones", "valor": utilidad_bruta - total_gastos, "tipo": "Resultado", "descripcion": "Beneficio comercial disponible para remuneración laboral."},
        {"numero": 13, "codigo": "NOM-13", "concepto": "13. Gastos de Personal y Comisiones", "valor": -comisiones_totales, "tipo": "Gasto Laboral", "descripcion": "Comisiones sobre servicios y salarios devengados."},
        {"numero": 14, "codigo": "UTI-14", "concepto": "14. Utilidad Operacional Neta Final", "valor": utilidad_operacional_neta, "tipo": "Resultado Final", "descripcion": "Ganancia líquida real del negocio en el período analizado."},
        {"numero": 15, "codigo": "MAR-15", "concepto": "15. Margen Neto Operacional (%)", "valor": margen_neto_pct, "tipo": "Porcentaje", "descripcion": "Rentabilidad neta final sobre las ventas netas."},
        {"numero": 16, "codigo": "FLU-16", "concepto": "16. Ventas Recaudadas en Efectivo", "valor": ventas_efectivo, "tipo": "Flujo Efectivo", "descripcion": "Entrada directa a la gaveta física de caja."},
        {"numero": 17, "codigo": "BAN-17", "concepto": "17. Ventas en Bancos / Transferencias", "valor": ventas_transferencia, "tipo": "Flujo Digital", "descripcion": "Recaudos vía Nequi, Daviplata o transferencias bancarias."},
        {"numero": 18, "codigo": "FIA-18", "concepto": "18. Ventas Otorgadas a Crédito (Fiados)", "valor": ventas_fiado, "tipo": "Cartera", "descripcion": "Ventas facturadas pendientes de pago por clientes (sin ingreso de dinero)."},
        {"numero": 19, "codigo": "ABO-19", "concepto": "19. Recaudos de Cartera (Abonos Recibidos)", "valor": ingresos_abonos_cartera + abonos_transferencia, "tipo": "Flujo Cartera", "descripcion": f"Cobros de fiados: Efectivo ${ingresos_abonos_cartera:,.0f} | Transferencia ${abonos_transferencia:,.0f}."},
        {"numero": 20, "codigo": "SAL-20", "concepto": "20. Saldo Total Cuentas por Cobrar", "valor": saldo_cartera_pendiente, "tipo": "Cartera Global", "descripcion": "Deuda viva acumulada de todos los clientes fiadores."},
        {"numero": 21, "codigo": "CAJ-21", "concepto": "21. Efectivo Físico Esperado en Caja", "valor": efectivo_esperado_caja, "tipo": "Tesorería", "descripcion": "Saldo que debe existir físicamente en gaveta (Base + Efectivo - Egresos)."},
        {"numero": 22, "codigo": "DIF-22", "concepto": "22. Diferencia Acumulada de Arqueos", "valor": diferencia_caja_acumulada, "tipo": "Control", "descripcion": "Suma de sobrantes (+) o faltantes (-) reportados en cierres."},
    ]

    tarjetas_kpi = {
        "A_ventas_netas": ventas_netas,
        "B_costo_ventas": cogs_total,
        "C_utilidad_bruta": utilidad_bruta,
        "D_gastos_operativos": total_gastos,
        "E_utilidad_operacional_neta": utilidad_operacional_neta,
        "F_margen_neto_pct": margen_neto_pct,
        "G_efectivo_en_caja": efectivo_esperado_caja,
        "H_cuentas_por_cobrar": saldo_cartera_pendiente,
        "I_dinero_en_bancos": dinero_bancos,
        "J_valor_inventario": valor_inventario,
    }

    # 12. Disponibilidad real de los 3 fondos independientes (NO es utilidad neta contable)
    from ..services.fondos_service import FondosService, FONDO_CAJA, FONDO_GANANCIAS
    from ..models.caja import MovimientoFondo

    resumen_fondos = await FondosService.obtener_resumen_fondos(db)
    res_mf_fnd = await db.execute(
        select(MovimientoFondo)
        .where(
            MovimientoFondo.fecha >= f_ini,
            MovimientoFondo.fecha <= f_fin,
            MovimientoFondo.estado == "Aplicado",
        )
        .order_by(MovimientoFondo.id.desc())
    )
    dinero_trasladado_p = 0.0
    dinero_asignado_p = 0.0
    dinero_liq_bruto_p = 0.0
    dinero_liq_rev_p = 0.0
    liq_desde_caja = 0.0
    liq_desde_ganancias = 0.0
    liq_desde_bancos = 0.0
    historico_liquidaciones_dueno: List[Dict[str, Any]] = []
    historico_traslados_asignaciones: List[Dict[str, Any]] = []

    for m_fnd in res_mf_fnd.scalars().all():
        tm = str(m_fnd.tipo_movimiento or "").upper()
        val_m = round(float(m_fnd.monto or 0.0), 2)
        if tm == "TRASLADO_SALIDA":
            dinero_trasladado_p = round(dinero_trasladado_p + val_m, 2)
            historico_traslados_asignaciones.append({
                "id": m_fnd.id,
                "tipo": "TRASLADO",
                "fecha": m_fnd.fecha,
                "hora": m_fnd.hora,
                "origen": m_fnd.fondo_codigo,
                "destino": m_fnd.fondo_destino_codigo or "",
                "valor": val_m,
                "usuario": m_fnd.usuario,
                "motivo": m_fnd.motivo or m_fnd.concepto,
                "referencia": m_fnd.referencia_documento or "",
            })
        elif tm == "ASIGNACION_SALIDA":
            dinero_asignado_p = round(dinero_asignado_p + val_m, 2)
            historico_traslados_asignaciones.append({
                "id": m_fnd.id,
                "tipo": "ASIGNACION",
                "fecha": m_fnd.fecha,
                "hora": m_fnd.hora,
                "origen": m_fnd.fondo_codigo,
                "destino": m_fnd.fondo_destino_codigo or "",
                "valor": val_m,
                "usuario": m_fnd.usuario,
                "motivo": m_fnd.motivo or m_fnd.concepto,
                "referencia": m_fnd.referencia_documento or "",
            })
        elif tm == "LIQUIDACION_DUENO":
            dinero_liq_bruto_p = round(dinero_liq_bruto_p + val_m, 2)
            fc = str(m_fnd.fondo_codigo or "").upper()
            if fc == FONDO_CAJA:
                liq_desde_caja = round(liq_desde_caja + val_m, 2)
            elif fc == FONDO_GANANCIAS:
                liq_desde_ganancias = round(liq_desde_ganancias + val_m, 2)
            else:
                liq_desde_bancos = round(liq_desde_bancos + val_m, 2)
            historico_liquidaciones_dueno.append({
                "id": m_fnd.id,
                "codigo_movimiento": m_fnd.codigo_movimiento,
                "fecha": m_fnd.fecha,
                "hora": m_fnd.hora,
                "origen_fondo": m_fnd.fondo_codigo,
                "valor": val_m,
                "saldo_anterior": float(m_fnd.saldo_anterior or 0.0),
                "saldo_posterior": float(m_fnd.saldo_posterior or 0.0),
                "usuario": m_fnd.usuario,
                "autorizado_por": m_fnd.autorizado_por or m_fnd.usuario,
                "concepto": m_fnd.concepto,
                "motivo": m_fnd.motivo or "",
                "referencia": m_fnd.referencia_documento or "",
            })
        elif tm == "REVERSO_LIQUIDACION_DUENO":
            dinero_liq_rev_p = round(dinero_liq_rev_p + val_m, 2)
            fc = str(m_fnd.fondo_codigo or "").upper()
            if fc == FONDO_CAJA:
                liq_desde_caja = round(max(0.0, liq_desde_caja - val_m), 2)
            elif fc == FONDO_GANANCIAS:
                liq_desde_ganancias = round(max(0.0, liq_desde_ganancias - val_m), 2)
            else:
                liq_desde_bancos = round(max(0.0, liq_desde_bancos - val_m), 2)

    dinero_liq_neto_p = round(max(0.0, dinero_liq_bruto_p - dinero_liq_rev_p), 2)
    dinero_recibido_ventas_p = round(ventas_efectivo + ventas_transferencia + ingresos_abonos_cartera + abonos_transferencia, 2)

    flujo_fondos_periodo = {
        "dinero_recibido_ventas": dinero_recibido_ventas_p,
        "dinero_trasladado_entre_fondos": dinero_trasladado_p,
        "dinero_asignado_entre_fondos": dinero_asignado_p,
        "dinero_liquidado_dueno": dinero_liq_neto_p,
        "liquidado_desde_caja": liq_desde_caja,
        "liquidado_desde_ganancias": liq_desde_ganancias,
        "liquidado_desde_bancos": liq_desde_bancos,
        "dinero_disponible_actual": resumen_fondos.get("total_fondos_disponibles", 0.0),
        "historico_liquidaciones": historico_liquidaciones_dueno,
        "historico_traslados": historico_traslados_asignaciones,
    }

    return {
        "periodo": {"inicio": f_ini, "fin": f_fin},
        "kpis": tarjetas_kpi,
        "valor_inventario": valor_inventario,
        "conceptos_22": conceptos_22,
        "ventas_diarias": ventas_diarias,
        "disponibilidad_fondos": resumen_fondos,
        "flujo_fondos_periodo": flujo_fondos_periodo,
        "analisis_negocio": {
            "dia_mejor": dia_mejor,
            "dia_peor": dia_peor,
            "gastos_mayores": gastos_mayores,
            "productos_stock_bajo": productos_stock_bajo,
            "top_utilidad_productos": top_utilidad_productos,
            "rentabilidad_bruta_pct": margen_bruto_pct,
            "rentabilidad_neta_pct": margen_neto_pct,
        },
        "resumen_ventas": {
            "ventas_brutas": ventas_brutas,
            "ventas_anuladas": ventas_anuladas,
            "ventas_netas": ventas_netas,
            "cant_activas": cant_activas,
            "cant_anuladas": cant_anuladas,
            "ticket_promedio": ticket_promedio,
            "efectivo": ventas_efectivo,
            "transferencia": ventas_transferencia,
            "fiado": ventas_fiado,
            "pct_efectivo": (ventas_efectivo / ventas_netas * 100.0) if ventas_netas > 0 else 0.0,
            "pct_transferencia": (ventas_transferencia / ventas_netas * 100.0) if ventas_netas > 0 else 0.0,
            "pct_fiado": (ventas_fiado / ventas_netas * 100.0) if ventas_netas > 0 else 0.0,
        },
        "caja_fisica": {
            "base_inicial": apertura_caja,
            "ingresos_ventas": ingresos_ventas_efectivo,
            "abonos_cartera": ingresos_abonos_cartera,
            "egresos_gastos": egresos_caja,
            "retiros": retiros_caja,
            "devoluciones": devoluciones_caja,
            "ajustes": ajustes_caja,
            "efectivo_esperado": efectivo_esperado_caja,
            "diferencia_acumulada": diferencia_caja_acumulada,
        },
        "gastos": {
            "total": total_gastos,
            "por_categoria": gastos_por_cat,
            "pagados": gastos_pagados,
            "pendientes": gastos_pendientes,
        },
        "comisiones_nomina": comisiones_totales,
        "nomina": metricas_nomina,
        "operarios": operarios_stats,
        "top_productos": top_productos,
        "top_deudores": top_deudores,
        "bancos": {
            "ventas_transferencia": ventas_transferencia,
            "abonos_transferencia": abonos_transferencia,
            "ingresos_extra": ingresos_banco_extra,
            "ingresos_totales": ingresos_banco_totales,
            "gastos_transferencia": egresos_banco_final,
            "gastos_operativos_transferencia": gastos_transferencia,
            "egresos_totales": round(egresos_banco_final + salidas_internas_banco + devoluciones_banco_mf, 2),
            "verificado_sesiones": banco_verificado,
            "diferencia_banco": diferencia_banco_acum,
            "saldo_estimado": dinero_bancos,
        },
        "proveedores": {
            "pagos_realizados": pagos_proveedores_totales,
            "pagos_efectivo": round(pagos_prov_ef, 2),
            "pagos_transferencia": round(pagos_prov_tr, 2),
            "obligaciones_pendientes": obligaciones_proveedores_pend,
        },
        "dinero_disponible": {
            "efectivo_en_caja": efectivo_esperado_caja,
            "dinero_en_bancos": dinero_bancos,
            "otros_fondos": otros_fondos_neto,
            "cuentas_por_cobrar": saldo_cartera_pendiente,
            "obligaciones_pendientes": obligaciones_pendientes_totales,
            "desglose_obligaciones": {
                "gastos_pendientes": gastos_pendientes_globales,
                "nomina_pendiente": obligaciones_nomina_pend,
                "proveedores_pendiente": obligaciones_proveedores_pend,
            },
        },
        "resumen_19_indicadores": {
            "1_saldo_inicial": apertura_caja,
            "2_ventas_netas": ventas_netas,
            "3_efectivo_recibido": round(ventas_efectivo + ingresos_abonos_cartera, 2),
            "4_transferencias_recibidas": round(ventas_transferencia + abonos_transferencia, 2),
            "5_abonos_cartera": round(ingresos_abonos_cartera + abonos_transferencia, 2),
            "6_ventas_fiadas": ventas_fiado,
            "7_costo_mercancia_vendida": cogs_total,
            "8_gastos_operativos": total_gastos,
            "9_nomina_devengada": comisiones_totales,
            "10_nomina_pagada": pagos_nomina_realizados,
            "11_pagos_proveedores": pagos_proveedores_totales,
            "12_retiros_caja": retiros_caja,
            "13_ingresos_banco": ingresos_banco_totales,
            "13_egresos_banco": round(egresos_banco_final + salidas_internas_banco + devoluciones_banco_mf, 2),
            "14_utilidad_bruta": utilidad_bruta,
            "15_utilidad_neta": utilidad_operacional_neta,
            "16_efectivo_final_esperado": efectivo_esperado_caja,
            "17_saldo_bancario_esperado": dinero_bancos,
            "18_obligaciones_pendientes": obligaciones_pendientes_totales,
            "19_cuentas_por_cobrar": saldo_cartera_pendiente,
        },
    }
