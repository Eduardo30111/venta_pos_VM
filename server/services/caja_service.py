import json
from datetime import datetime
from typing import Optional, Dict, Any, List
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import func, or_, and_
from fastapi import HTTPException

from ..models.caja import SesionCaja, MovimientoCaja, MovimientoFinanciero
from ..models.venta import Venta, Pago
from ..models.finanzas import CuentaPorCobrar


class CajaService:
    @staticmethod
    async def obtener_sesion_activa(db: AsyncSession, terminal_id: Optional[int] = None) -> Optional[SesionCaja]:
        try:
            conds = [SesionCaja.estado == "Abierta"]
            if terminal_id is not None:
                conds.append(SesionCaja.terminal_id == terminal_id)
            res = await db.execute(
                select(SesionCaja)
                .where(*conds)
                .order_by(SesionCaja.id.desc())
                .limit(1)
            )
            return res.scalars().first()
        except Exception as e:
            err_msg = str(e).lower()
            if "no such column" in err_msg or "operationalerror" in err_msg:
                try:
                    from sqlalchemy import text
                    cols_caja = [
                        ("arqueo_apertura_json", "TEXT"),
                        ("arqueo_cierre_json", "TEXT"),
                        ("monto_transferencias_esperado", "FLOAT DEFAULT 0.0"),
                        ("monto_transferencias_verificado", "FLOAT DEFAULT 0.0"),
                        ("diferencia_banco", "FLOAT DEFAULT 0.0"),
                        ("estado_banco", "VARCHAR DEFAULT 'Pendiente'"),
                        ("terminal_id", "INTEGER"),
                        ("terminal_nombre", "VARCHAR"),
                        ("observaciones", "VARCHAR"),
                        ("fecha_cierre", "VARCHAR"),
                        ("hora_cierre", "VARCHAR"),
                        ("usuario_cierre", "VARCHAR"),
                        ("monto_esperado_efectivo", "FLOAT DEFAULT 0.0"),
                        ("monto_real_contado", "FLOAT DEFAULT 0.0"),
                        ("diferencia", "FLOAT DEFAULT 0.0"),
                        ("created_at", "TIMESTAMP"),
                    ]
                    for c_nom, c_def in cols_caja:
                        try:
                            await db.execute(text(f"ALTER TABLE sesiones_caja ADD COLUMN {c_nom} {c_def}"))
                        except Exception:
                            pass
                    await db.commit()
                    conds = [SesionCaja.estado == "Abierta"]
                    if terminal_id is not None:
                        conds.append(SesionCaja.terminal_id == terminal_id)
                    res = await db.execute(
                        select(SesionCaja)
                        .where(*conds)
                        .order_by(SesionCaja.id.desc())
                        .limit(1)
                    )
                    return res.scalars().first()
                except Exception as e_repair:
                    print(f"Aviso auto-reparando esquema sesiones_caja: {e_repair}")
                    return None
            return None

    @staticmethod
    async def abrir_sesion(
        db: AsyncSession,
        usuario: str = "Administrador",
        monto_inicial: float = 0.0,
        terminal_id: Optional[int] = 1,
        terminal_nombre: Optional[str] = "CAJA-01",
        arqueo_apertura: Optional[Any] = None,
    ) -> SesionCaja:
        activa = await CajaService.obtener_sesion_activa(db, terminal_id=terminal_id)
        if activa:
            return activa

        import json
        ahora = datetime.now()
        f_str = ahora.strftime("%Y-%m-%d")
        h_str = ahora.strftime("%H:%M:%S")
        monto_ini = max(0.0, float(monto_inicial or 0.0))
        arq_json = json.dumps(arqueo_apertura, ensure_ascii=False) if isinstance(arqueo_apertura, (dict, list)) else (arqueo_apertura if isinstance(arqueo_apertura, str) else None)

        sesion = SesionCaja(
            fecha_apertura=f_str,
            hora_apertura=h_str,
            usuario_apertura=usuario or "Administrador",
            terminal_id=terminal_id,
            terminal_nombre=terminal_nombre or "CAJA-01",
            monto_inicial=monto_ini,
            arqueo_apertura_json=arq_json,
            estado="Abierta",
        )
        db.add(sesion)
        await db.flush()

        mov_caja = MovimientoCaja(
            sesion_caja_id=sesion.id,
            fecha=f_str,
            hora=h_str,
            tipo="APERTURA",
            monto=monto_ini,
            usuario=usuario or "Administrador",
            terminal=terminal_nombre or "CAJA-01",
            referencia_id=f"SESION-{sesion.id}",
            descripcion="Apertura de turno con base inicial",
        )
        db.add(mov_caja)

        mov_fin = MovimientoFinanciero(
            fecha=f_str,
            hora=h_str,
            tipo="APERTURA_CAJA",
            concepto="Apertura de turno con base inicial",
            monto=monto_ini,
            metodo_pago="Efectivo",
            cuenta_afectada="CAJA_FISICA",
            usuario=usuario or "Administrador",
            referencia_origen=f"SESION-{sesion.id}",
            sesion_caja_id=sesion.id,
            estado="Activo",
            observaciones="Base inicial de gaveta",
        )
        db.add(mov_fin)
        await db.flush()
        return sesion

    @staticmethod
    async def registrar_movimiento_caja(
        db: AsyncSession,
        tipo: str,
        monto: float,
        usuario: str = "Administrador",
        terminal: str = "CAJA-01",
        referencia_id: Optional[str] = None,
        descripcion: str = "",
        sesion_id: Optional[int] = None,
        sincronizar_financiero: bool = True,
        fecha_str: Optional[str] = None,
        hora_str: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> MovimientoCaja:
        if idempotency_key:
            res_m = await db.execute(select(MovimientoCaja).where(MovimientoCaja.idempotency_key == idempotency_key))
            existente = res_m.scalars().first()
            if existente:
                return existente

        ahora = datetime.now()
        f_str = fecha_str or ahora.strftime("%Y-%m-%d")
        h_str = hora_str or ahora.strftime("%H:%M:%S")

        if not sesion_id:
            activa = await CajaService.obtener_sesion_activa(db)
            if activa:
                sesion_id = activa.id
            else:
                nueva = await CajaService.abrir_sesion(
                    db=db,
                    usuario=usuario,
                    monto_inicial=0.0,
                    terminal_nombre=terminal,
                )
                sesion_id = nueva.id

        mov = MovimientoCaja(
            sesion_caja_id=sesion_id,
            fecha=f_str,
            hora=h_str,
            tipo=tipo,
            monto=float(monto),
            usuario=usuario or "Administrador",
            terminal=terminal or "CAJA-01",
            referencia_id=str(referencia_id or ""),
            descripcion=descripcion or f"Movimiento {tipo}",
            idempotency_key=idempotency_key,
        )
        db.add(mov)
        await db.flush()

        if sincronizar_financiero and tipo != "CIERRE":
            tipo_fin_map = {
                "APERTURA": "APERTURA_CAJA",
                "VENTA_EFECTIVO": "VENTA_EFECTIVO",
                "ABONO_EFECTIVO": "ABONO_EFECTIVO",
                "EGRESO": "GASTO_PAGADO",
                "RETIRO": "RETIRO_CAJA",
                "AJUSTE": "AJUSTE_AUTORIZADO",
                "DEVOLUCION_VENTA": "DEVOLUCION_VENTA",
            }
            tipo_f = tipo_fin_map.get(tipo, "AJUSTE_AUTORIZADO")
            fin_idem = f"fin:{idempotency_key}" if idempotency_key else None
            mf = MovimientoFinanciero(
                fecha=f_str,
                hora=h_str,
                tipo=tipo_f,
                concepto=descripcion or f"Movimiento {tipo}",
                monto=float(monto),
                metodo_pago="Efectivo",
                cuenta_afectada="CAJA_FISICA",
                usuario=usuario or "Administrador",
                referencia_origen=str(referencia_id or mov.id),
                sesion_caja_id=sesion_id,
                estado="Activo",
                observaciones=f"Sincronizado desde caja física #{mov.id}",
                idempotency_key=fin_idem,
            )
            db.add(mf)
            await db.flush()

        return mov

    @staticmethod
    def _inferir_metadatos_movimiento(tipo: str, cuenta_afectada: str) -> tuple:
        """Infiere (categoria, naturaleza, origen_modulo) de forma determinista para trazabilidad contable."""
        t = str(tipo or "").upper()
        mapa = {
            "APERTURA_CAJA": ("Apertura Caja", "NEUTRO", "CAJA"),
            "VENTA_EFECTIVO": ("Ventas", "INGRESO", "VENTAS"),
            "VENTA_TRANSFERENCIA": ("Ventas", "INGRESO", "VENTAS"),
            "VENTA_CREDITO": ("Ventas Crédito", "NEUTRO", "VENTAS"),
            "ABONO_EFECTIVO": ("Cartera", "INGRESO", "CARTERA"),
            "ABONO_TRANSFERENCIA": ("Cartera", "INGRESO", "CARTERA"),
            "GASTO_PAGADO": ("Operativo diario", "EGRESO", "GASTOS"),
            "PAGO_PROVEEDOR": ("Proveedores", "EGRESO", "PROVEEDORES"),
            "EGRESO_PROVEEDOR": ("Proveedores", "EGRESO", "PROVEEDORES"),
            "PAGO_NOMINA": ("Nomina", "EGRESO", "NOMINA"),
            "COMPRA_INVENTARIO": ("Inventario", "EGRESO", "INVENTARIO"),
            "RETIRO_CAJA": ("Retiros", "EGRESO", "CAJA"),
            "TRANSFERENCIA_INTERNA": ("Transferencia Interna", "NEUTRO", "CAJA"),
            "CONSIGNACION_BANCO": ("Transferencia Interna", "NEUTRO", "CAJA"),
            "INGRESO_EXTRAORDINARIO": ("Otros Ingresos", "INGRESO", "CAJA"),
            "DEVOLUCION_VENTA": ("Devoluciones", "EGRESO", "VENTAS"),
            "AJUSTE_AUTORIZADO": ("Ajustes", "NEUTRO", "CAJA"),
            "REVERSO_PAGO_PROVEEDOR": ("Proveedores", "INGRESO", "PROVEEDORES"),
        }
        return mapa.get(t, ("Otros", "EGRESO" if "EGRESO" in t or "PAGO" in t else "INGRESO", "CAJA"))

    @staticmethod
    async def registrar_movimiento_financiero(
        db: AsyncSession,
        tipo: str,
        concepto: str,
        monto: float,
        metodo_pago: str = "Efectivo",
        cuenta_afectada: str = "CAJA_FISICA",
        usuario: str = "Administrador",
        referencia_origen: str = "",
        sesion_id: Optional[int] = None,
        observaciones: str = "",
        estado: str = "Activo",
        sincronizar_caja: bool = True,
        terminal: str = "CAJA-01",
        fecha_str: Optional[str] = None,
        hora_str: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        categoria: Optional[str] = None,
        naturaleza: Optional[str] = None,
        origen_modulo: Optional[str] = None,
        destino_cuenta: Optional[str] = None,
        entidad_origen_id: Optional[str] = None,
        tercero_nombre: Optional[str] = None,
    ) -> MovimientoFinanciero:
        if idempotency_key:
            res_mf = await db.execute(select(MovimientoFinanciero).where(MovimientoFinanciero.idempotency_key == idempotency_key))
            existente = res_mf.scalars().first()
            if existente:
                return existente

        ahora = datetime.now()
        f_str = fecha_str or ahora.strftime("%Y-%m-%d")
        h_str = hora_str or ahora.strftime("%H:%M:%S")
        f_reg = ahora.strftime("%Y-%m-%d %H:%M:%S")

        cat_def, nat_def, ori_def = CajaService._inferir_metadatos_movimiento(tipo, cuenta_afectada)

        if not sesion_id:
            activa = await CajaService.obtener_sesion_activa(db)
            if activa:
                sesion_id = activa.id
            elif cuenta_afectada == "CAJA_FISICA" and sincronizar_caja:
                nueva = await CajaService.abrir_sesion(
                    db=db,
                    usuario=usuario,
                    monto_inicial=0.0,
                    terminal_nombre=terminal,
                )
                sesion_id = nueva.id

        mf = MovimientoFinanciero(
            fecha=f_str,
            hora=h_str,
            fecha_registro=f_reg,
            tipo=str(tipo),
            categoria=str(categoria or cat_def),
            naturaleza=str(naturaleza or nat_def),
            origen_modulo=str(origen_modulo or ori_def),
            concepto=str(concepto),
            monto=float(monto),
            metodo_pago=str(metodo_pago),
            cuenta_afectada=str(cuenta_afectada),
            destino_cuenta=str(destino_cuenta) if destino_cuenta else None,
            usuario=str(usuario or "Administrador"),
            referencia_origen=str(referencia_origen or ""),
            entidad_origen_id=str(entidad_origen_id or referencia_origen or ""),
            tercero_nombre=str(tercero_nombre) if tercero_nombre else None,
            sesion_caja_id=sesion_id,
            estado=str(estado or "Activo"),
            observaciones=str(observaciones or ""),
            idempotency_key=idempotency_key,
        )
        db.add(mf)
        await db.flush()

        if cuenta_afectada == "CAJA_FISICA" and sincronizar_caja:
            tipo_caja_map = {
                "APERTURA_CAJA": "APERTURA",
                "VENTA_EFECTIVO": "VENTA_EFECTIVO",
                "ABONO_EFECTIVO": "ABONO_EFECTIVO",
                "GASTO_PAGADO": "EGRESO",
                "PAGO_PROVEEDOR": "EGRESO",
                "PAGO_NOMINA": "EGRESO",
                "COMPRA_INVENTARIO": "EGRESO",
                "RETIRO_CAJA": "RETIRO",
                "TRANSFERENCIA_INTERNA": "RETIRO" if float(monto) >= 0 else "AJUSTE",
                "INGRESO_EXTRAORDINARIO": "AJUSTE",
                "DEVOLUCION_VENTA": "DEVOLUCION_VENTA",
                "AJUSTE_AUTORIZADO": "AJUSTE",
            }
            t_caja = tipo_caja_map.get(tipo, "AJUSTE" if "INGRESO" in tipo else "EGRESO")
            mc_idem = f"MC-{idempotency_key}" if idempotency_key else None
            await CajaService.registrar_movimiento_caja(
                db=db,
                tipo=t_caja,
                monto=abs(float(monto)) if t_caja in ("EGRESO", "RETIRO", "DEVOLUCION_VENTA") else float(monto),
                usuario=usuario,
                terminal=terminal,
                referencia_id=str(referencia_origen or mf.id),
                descripcion=concepto,
                sesion_id=sesion_id,
                sincronizar_financiero=False,
                fecha_str=f_str,
                hora_str=h_str,
                idempotency_key=mc_idem,
            )

        return mf

    @staticmethod
    async def registrar_transferencia_interna(
        db: AsyncSession,
        monto: float,
        cuenta_origen: str,
        cuenta_destino: str,
        usuario: str = "Administrador",
        concepto: str = "Transferencia interna entre cuentas",
        observaciones: str = "",
        sesion_id: Optional[int] = None,
        terminal: str = "CAJA-01",
        fecha_str: Optional[str] = None,
        hora_str: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Registra una transferencia interna entre cuentas (ej. Consignación CAJA_FISICA -> BANCO_TRANSFERENCIA)
        como operación neutra para el Estado de Resultados (NO es ingreso ni gasto nuevo).
        """
        monto_flt = round(float(monto or 0.0), 2)
        if monto_flt <= 0:
            raise ValueError("El monto de la transferencia interna debe ser mayor a 0.")
        if cuenta_origen == cuenta_destino:
            raise ValueError("La cuenta de origen y destino deben ser diferentes.")

        ref = f"TR-INT-{datetime.now().strftime('%Y%m%d%H%M%S')}"
        idem_out = f"{idempotency_key}:OUT" if idempotency_key else None
        idem_in = f"{idempotency_key}:IN" if idempotency_key else None

        # 1. Salida en cuenta origen
        mf_out = await CajaService.registrar_movimiento_financiero(
            db=db,
            tipo="TRANSFERENCIA_INTERNA",
            concepto=f"{concepto} (Salida {cuenta_origen} -> {cuenta_destino})",
            monto=monto_flt,
            metodo_pago="Efectivo" if cuenta_origen == "CAJA_FISICA" else "Transferencia",
            cuenta_afectada=cuenta_origen,
            destino_cuenta=cuenta_destino,
            categoria="Transferencia Interna",
            naturaleza="NEUTRO",
            origen_modulo="CAJA",
            usuario=usuario,
            referencia_origen=ref,
            entidad_origen_id=ref,
            sesion_id=sesion_id,
            observaciones=observaciones,
            sincronizar_caja=(cuenta_origen == "CAJA_FISICA"),
            terminal=terminal,
            fecha_str=fecha_str,
            hora_str=hora_str,
            idempotency_key=idem_out,
        )

        # 2. Entrada en cuenta destino (tipo CONSIGNACION_BANCO o TRANSFERENCIA_INTERNA_ENTRADA)
        tipo_in = "CONSIGNACION_BANCO" if cuenta_destino == "BANCO_TRANSFERENCIA" else "INGRESO_TRANSFERENCIA_INTERNA"
        mf_in = await CajaService.registrar_movimiento_financiero(
            db=db,
            tipo=tipo_in,
            concepto=f"{concepto} (Entrada {cuenta_origen} -> {cuenta_destino})",
            monto=monto_flt,
            metodo_pago="Efectivo" if cuenta_destino == "CAJA_FISICA" else "Transferencia",
            cuenta_afectada=cuenta_destino,
            destino_cuenta=cuenta_destino,
            categoria="Transferencia Interna",
            naturaleza="NEUTRO",
            origen_modulo="CAJA",
            usuario=usuario,
            referencia_origen=ref,
            entidad_origen_id=ref,
            sesion_id=mf_out.sesion_caja_id or sesion_id,
            observaciones=observaciones,
            sincronizar_caja=(cuenta_destino == "CAJA_FISICA"),
            terminal=terminal,
            fecha_str=fecha_str,
            hora_str=hora_str,
            idempotency_key=idem_in,
        )
        return {"referencia": ref, "salida_id": mf_out.id, "entrada_id": mf_in.id, "monto": monto_flt}

    @staticmethod
    def _sesion_to_dict(s: SesionCaja) -> Dict[str, Any]:
        return {
            "id": s.id,
            "fecha_apertura": s.fecha_apertura,
            "hora_apertura": s.hora_apertura,
            "usuario_apertura": s.usuario_apertura,
            "terminal_id": s.terminal_id,
            "terminal_nombre": s.terminal_nombre,
            "monto_inicial": float(s.monto_inicial or 0.0),
            "monto_base": float(s.monto_inicial or 0.0),
            "fecha_cierre": s.fecha_cierre,
            "hora_cierre": s.hora_cierre,
            "usuario_cierre": s.usuario_cierre,
            "monto_esperado_efectivo": float(s.monto_esperado_efectivo or 0.0),
            "monto_esperado": float(s.monto_esperado_efectivo or 0.0),
            "monto_real_contado": float(s.monto_real_contado or 0.0),
            "diferencia": float(s.diferencia or 0.0),
            "monto_transferencias_esperado": float(s.monto_transferencias_esperado or 0.0),
            "monto_transferencias_verificado": float(s.monto_transferencias_verificado or 0.0),
            "diferencia_banco": float(s.diferencia_banco or 0.0),
            "estado_banco": s.estado_banco or "Pendiente",
            "observaciones": s.observaciones or "",
            "arqueo_apertura_json": getattr(s, "arqueo_apertura_json", "") or "",
            "arqueo_cierre_json": getattr(s, "arqueo_cierre_json", "") or "",
            "estado": s.estado or "Abierta",
        }

    @staticmethod
    async def calcular_arqueo_sesion(db: AsyncSession, sesion_id: int) -> Dict[str, Any]:
        res_s = await db.execute(select(SesionCaja).where(SesionCaja.id == sesion_id))
        sesion = res_s.scalars().first()
        if not sesion:
            return {}

        sesion_dict = CajaService._sesion_to_dict(sesion)
        monto_inicial = float(sesion.monto_inicial or 0.0)

        res_m = await db.execute(
            select(MovimientoCaja.tipo, func.sum(MovimientoCaja.monto))
            .where(MovimientoCaja.sesion_caja_id == sesion_id)
            .group_by(MovimientoCaja.tipo)
        )
        movs = {tipo: float(total or 0.0) for tipo, total in res_m.all()}

        ventas_efectivo = movs.get("VENTA_EFECTIVO", 0.0)
        abonos_efectivo = movs.get("ABONO_EFECTIVO", 0.0)
        egresos = movs.get("EGRESO", 0.0)
        retiros = movs.get("RETIRO", 0.0)
        devoluciones = movs.get("DEVOLUCION_VENTA", 0.0)
        ajustes = movs.get("AJUSTE", 0.0)

        efectivo_esperado = (
            monto_inicial + ventas_efectivo + abonos_efectivo - egresos - retiros - devoluciones + ajustes
        )

        # Ventas activas en esta sesión (o legadas sin sesion_caja_id del mismo día)
        res_v = await db.execute(
            select(Pago.metodo, func.sum(Pago.monto))
            .join(Venta, Pago.venta_id == Venta.id)
            .where(
                Venta.estado.notin_(["Anulada", "Pendiente_Caja"]),
                or_(
                    Venta.sesion_caja_id == sesion_id,
                    and_(Venta.sesion_caja_id.is_(None), Venta.fecha == sesion.fecha_apertura),
                ),
            )
            .group_by(Pago.metodo)
        )
        v_map: Dict[str, float] = {}
        for m_raw, val in res_v.all():
            m_norm = (m_raw or "Efectivo").strip().capitalize()
            v_map[m_norm] = v_map.get(m_norm, 0.0) + float(val or 0.0)

        transf_total = v_map.get("Transferencia", 0.0)
        fiado_total = v_map.get("Fiado", 0.0)
        ef_ventas_total = v_map.get("Efectivo", ventas_efectivo)

        res_b = await db.execute(
            select(MovimientoFinanciero)
            .where(
                or_(
                    MovimientoFinanciero.sesion_caja_id == sesion_id,
                    and_(
                        MovimientoFinanciero.sesion_caja_id.is_(None),
                        MovimientoFinanciero.fecha == sesion.fecha_apertura,
                    ),
                ),
                MovimientoFinanciero.cuenta_afectada == "BANCO_TRANSFERENCIA",
                MovimientoFinanciero.estado != "Anulado",
            )
        )
        b_rows = res_b.scalars().all()
        abonos_transferencia = 0.0
        gastos_transferencia = 0.0
        devol_transferencia = 0.0
        ajustes_transferencia = 0.0
        consignaciones_banco = 0.0
        salidas_internas_banco = 0.0

        # Ventas anuladas o editadas de esta misma sesión (ya reflejadas en transf_total; no duplicar)
        res_va = await db.execute(
            select(Venta.id).where(Venta.estado == "Anulada", Venta.sesion_caja_id == sesion_id)
        )
        ventas_anuladas_misma_sesion = {f"ANULACION-VENTA-{vid}" for vid in res_va.scalars().all()}

        res_v_act_ids = await db.execute(
            select(Venta.id).where(
                Venta.estado.notin_(["Anulada", "Pendiente_Caja"]),
                Venta.sesion_caja_id == sesion_id,
            )
        )
        ventas_editadas_misma_sesion = {f"EDIT-VENTA-{vid}" for vid in res_v_act_ids.scalars().all()}

        for bm in b_rows:
            val_m = float(bm.monto or 0.0)
            ref_bm = str(bm.referencia_origen or "")
            if bm.tipo == "ABONO_TRANSFERENCIA":
                abonos_transferencia += val_m
            elif bm.tipo in ("CONSIGNACION_BANCO", "INGRESO_EXTRAORDINARIO"):
                consignaciones_banco += val_m
            elif bm.tipo == "TRANSFERENCIA_INTERNA":
                salidas_internas_banco += abs(val_m)
            elif bm.tipo in ("GASTO_PAGADO", "PAGO_PROVEEDOR", "EGRESO_PROVEEDOR", "PAGO_NOMINA", "COMPRA_INVENTARIO"):
                gastos_transferencia += val_m
            elif bm.tipo == "DEVOLUCION_VENTA":
                # Solo descontar devoluciones de ventas de sesiones anteriores (evitar doble resta)
                if ref_bm not in ventas_anuladas_misma_sesion:
                    devol_transferencia += val_m
            elif bm.tipo == "AJUSTE_AUTORIZADO":
                # Evitar doble conteo de ediciones de ventas ya reflejadas en Pago de esta misma sesión
                if ref_bm not in ventas_editadas_misma_sesion:
                    ajustes_transferencia += val_m

        res_cxc = await db.execute(
            select(func.sum(CuentaPorCobrar.saldo_pendiente)).where(CuentaPorCobrar.estado == "Pendiente")
        )
        saldo_cartera_total = float(res_cxc.scalar() or 0.0)

        total_ventas_facturadas = ef_ventas_total + transf_total + fiado_total
        entradas_efectivo = ventas_efectivo + abonos_efectivo + (ajustes if ajustes > 0 else 0.0)
        salidas_efectivo = egresos + retiros + devoluciones + (abs(ajustes) if ajustes < 0 else 0.0)
        transferencias_esperadas = (
            transf_total
            + abonos_transferencia
            + consignaciones_banco
            - gastos_transferencia
            - salidas_internas_banco
            - devol_transferencia
            + ajustes_transferencia
        )

        return {
            "sesion": sesion_dict,
            "monto_inicial": monto_inicial,
            "monto_base": monto_inicial,
            "entradas_efectivo": entradas_efectivo,
            "salidas_efectivo": salidas_efectivo,
            "ventas_efectivo": ventas_efectivo,
            "abonos_efectivo": abonos_efectivo,
            "ingresos_autorizados": (ajustes if ajustes > 0 else 0.0),
            "egresos": egresos,
            "retiros": retiros,
            "devoluciones": devoluciones,
            "ajustes": ajustes,
            "efectivo_esperado": efectivo_esperado,
            "monto_esperado_efectivo": efectivo_esperado,
            "monto_esperado": efectivo_esperado,
            "ventas_transferencia": transf_total,
            "abonos_transferencia": abonos_transferencia,
            "consignaciones_banco": consignaciones_banco,
            "gastos_transferencia": gastos_transferencia,
            "salidas_internas_banco": salidas_internas_banco,
            "transferencias_esperadas": transferencias_esperadas,
            "total_transferencia": transf_total,
            "ventas_fiado": fiado_total,
            "total_ventas_facturadas": total_ventas_facturadas,
            "saldo_cartera_total": saldo_cartera_total,
        }

    @staticmethod
    async def cerrar_sesion(
        db: AsyncSession,
        sesion_id: int,
        usuario: str = "Administrador",
        monto_real_contado: Optional[float] = None,
        observaciones: str = "",
        terminal: str = "CAJA-01",
        monto_transferencias_verificado: Optional[float] = None,
        arqueo_cierre: Optional[Dict[str, Any]] = None,
        arqueo_cierre_json: Optional[str] = None,
    ) -> Dict[str, Any]:
        res_s = await db.execute(select(SesionCaja).with_for_update().where(SesionCaja.id == sesion_id))
        sesion = res_s.scalars().first()
        if not sesion:
            raise HTTPException(status_code=404, detail=f"No se encontró la sesión de caja #{sesion_id}")
        if sesion.estado == "Cerrada":
            raise HTTPException(status_code=400, detail=f"La sesión #{sesion_id} ya fue cerrada")

        arqueo = await CajaService.calcular_arqueo_sesion(db, sesion_id)
        efectivo_esperado = float(arqueo["efectivo_esperado"])
        contado = float(monto_real_contado if monto_real_contado is not None else 0.0)
        diferencia = contado - efectivo_esperado

        transf_esperadas = float(arqueo.get("transferencias_esperadas", 0.0))
        transf_verif = (
            float(monto_transferencias_verificado)
            if monto_transferencias_verificado is not None
            else transf_esperadas
        )
        dif_banco = transf_verif - transf_esperadas
        estado_banco = "Verificada" if abs(dif_banco) < 0.01 else "Con diferencia"

        ahora = datetime.now()
        f_str = ahora.strftime("%Y-%m-%d")
        h_str = ahora.strftime("%H:%M:%S")

        sesion.estado = "Cerrada"
        sesion.fecha_cierre = f_str
        sesion.hora_cierre = h_str
        sesion.usuario_cierre = usuario or "Administrador"
        sesion.monto_esperado_efectivo = efectivo_esperado
        sesion.monto_real_contado = contado
        sesion.diferencia = diferencia
        sesion.observaciones = observaciones or ""
        sesion.monto_transferencias_esperado = transf_esperadas
        sesion.monto_transferencias_verificado = transf_verif
        sesion.diferencia_banco = dif_banco
        sesion.estado_banco = estado_banco

        arq_cierre_str = arqueo_cierre_json
        if not arq_cierre_str and arqueo_cierre:
            try:
                arq_cierre_str = json.dumps(arqueo_cierre, ensure_ascii=False)
            except Exception:
                arq_cierre_str = None
        if arq_cierre_str:
            sesion.arqueo_cierre_json = arq_cierre_str

        mov_cierre = MovimientoCaja(
            sesion_caja_id=sesion_id,
            fecha=f_str,
            hora=h_str,
            tipo="CIERRE",
            monto=contado,
            usuario=usuario or "Administrador",
            terminal=terminal or "CAJA-01",
            referencia_id=f"CIERRE-{sesion_id}",
            descripcion=f"Cierre de caja. Diferencia: {diferencia:+,.0f} COP",
        )
        db.add(mov_cierre)
        await db.flush()

        tipo_dif = "Cuadrada" if abs(diferencia) < 0.01 else ("Faltante" if diferencia < 0 else "Sobrante")
        estado_cierre = "CUADRADA" if abs(diferencia) < 0.01 else ("CON_FALTANTE" if diferencia < 0 else "CON_SOBRANTE")
        return {
            "sesion_id": sesion_id,
            "efectivo_esperado": efectivo_esperado,
            "monto_esperado": efectivo_esperado,
            "monto_real_contado": contado,
            "monto_real_efectivo": contado,
            "diferencia": diferencia,
            "diferencia_efectivo": diferencia,
            "transferencias_esperadas": transf_esperadas,
            "transferencias_verificadas": transf_verif,
            "diferencia_banco": dif_banco,
            "estado_banco": estado_banco,
            "estado": "Cerrada",
            "tipo_diferencia": tipo_dif,
            "estado_cierre": estado_cierre,
        }
