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

        # Sincronizar fondo CAJA_FISICA con la base inicial del turno recién abierto
        from .fondos_service import FondosService, FONDO_CAJA
        fondo_caja = await FondosService.obtener_fondo(db, FONDO_CAJA, for_update=True)
        saldo_prev_caja = round(float(fondo_caja.saldo_actual or 0.0), 2)
        fondo_caja.saldo_actual = monto_ini
        mov_f = await FondosService.registrar_movimiento_fondo(
            db=db,
            codigo_fondo=FONDO_CAJA,
            direccion="ENTRADA",
            monto=monto_ini,
            tipo_movimiento="APERTURA_CAJA",
            concepto=f"Apertura de turno #{sesion.id} con base inicial",
            motivo="Base inicial de gaveta para cambio",
            referencia_documento=f"SESION-{sesion.id}",
            modulo_origen="CAJA",
            entidad_origen_id=str(sesion.id),
            usuario=usuario or "Administrador",
            fecha_str=f_str,
            hora_str=h_str,
            idempotency_key=f"FND-APERTURA-{sesion.id}",
            validar_saldo=False,
            actualizar_saldo_caja_directo=False,
        )
        mov_f.saldo_anterior = saldo_prev_caja
        mov_f.saldo_posterior = monto_ini
        fondo_caja.saldo_actual = monto_ini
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
            await CajaService.registrar_movimiento_financiero(
                db=db,
                tipo=tipo_f,
                concepto=descripcion or f"Movimiento {tipo}",
                monto=float(monto),
                metodo_pago="Efectivo",
                cuenta_afectada="CAJA_FISICA",
                usuario=usuario or "Administrador",
                referencia_origen=str(referencia_id or mov.id),
                sesion_id=sesion_id,
                observaciones=f"Sincronizado desde caja física #{mov.id}",
                sincronizar_caja=False,
                terminal=terminal or "CAJA-01",
                fecha_str=f_str,
                hora_str=h_str,
                idempotency_key=fin_idem,
                validar_saldo=False,
            )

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
            "APORTE_CAPITAL_EXTERNO": ("Capital Externo", "NEUTRO", "FONDOS"),
            "LIQUIDACION_DUENO": ("Liquidación al Dueño", "NEUTRO", "FONDOS"),
            "REVERSO_LIQUIDACION_DUENO": ("Liquidación al Dueño", "NEUTRO", "FONDOS"),
            "AJUSTE_CONCILIACION_ENTRADA": ("Conciliación Contable", "NEUTRO", "RECONCILIACION"),
            "AJUSTE_CONCILIACION_SALIDA": ("Conciliación Contable", "NEUTRO", "RECONCILIACION"),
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
        validar_saldo: bool = False,
        excepcion_saldo_negativo: bool = False,
        es_admin: bool = False,
        autorizado_por: Optional[str] = None,
        motivo_excepcion: Optional[str] = None,
        registrar_en_fondos: bool = True,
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
        cuenta_up = str(cuenta_afectada or "CAJA_FISICA").strip().upper()
        tipo_up = str(tipo or "").strip().upper()
        nat_final = str(naturaleza or nat_def).strip().upper()

        from .fondos_service import (
            FondosService,
            FONDO_CAJA,
            FONDO_GANANCIAS,
            FONDO_BANCO,
            TIPOS_SALIDA_FONDO,
            TIPOS_ENTRADA_FONDO,
        )

        es_fondo_monetario = cuenta_up in (FONDO_CAJA, FONDO_GANANCIAS, FONDO_BANCO) or cuenta_up.startswith("BANCO_")
        monto_flt = round(float(monto or 0.0), 2)

        if tipo_up in TIPOS_SALIDA_FONDO:
            dir_fondo = "SALIDA" if monto_flt >= 0 else "ENTRADA"
        elif tipo_up in TIPOS_ENTRADA_FONDO:
            dir_fondo = "ENTRADA" if monto_flt >= 0 else "SALIDA"
        elif nat_final == "EGRESO":
            dir_fondo = "SALIDA" if monto_flt >= 0 else "ENTRADA"
        elif nat_final == "INGRESO":
            dir_fondo = "ENTRADA" if monto_flt >= 0 else "SALIDA"
        else:
            dir_fondo = "ENTRADA" if monto_flt >= 0 else "SALIDA"

        if registrar_en_fondos and es_fondo_monetario and dir_fondo == "SALIDA" and validar_saldo and abs(monto_flt) > 0:
            _, _, aut_exc = await FondosService.validar_saldo_suficiente(
                db=db,
                codigo_fondo=cuenta_up,
                monto=abs(monto_flt),
                excepcion_saldo_negativo=excepcion_saldo_negativo,
                es_admin=es_admin,
                autorizado_por=autorizado_por or usuario,
                motivo_excepcion=motivo_excepcion or observaciones,
            )
            if aut_exc and not autorizado_por:
                autorizado_por = aut_exc

        # Regla estricta: FONDO_GANANCIAS y BANCO jamás tocan MovimientoCaja
        debe_sincronizar_caja = (cuenta_up == FONDO_CAJA) and bool(sincronizar_caja)

        if not sesion_id:
            activa = await CajaService.obtener_sesion_activa(db)
            if activa:
                sesion_id = activa.id
            elif debe_sincronizar_caja:
                nueva = await CajaService.abrir_sesion(
                    db=db,
                    usuario=usuario,
                    monto_inicial=0.0,
                    terminal_nombre=terminal,
                )
                sesion_id = nueva.id

        saldo_ant_caja_pre = (
            await FondosService.obtener_saldo_disponible(db, FONDO_CAJA)
            if (registrar_en_fondos and cuenta_up == FONDO_CAJA)
            else None
        )

        mf = MovimientoFinanciero(
            fecha=f_str,
            hora=h_str,
            fecha_registro=f_reg,
            tipo=str(tipo),
            categoria=str(categoria or cat_def),
            naturaleza=nat_final,
            origen_modulo=str(origen_modulo or ori_def),
            concepto=str(concepto),
            monto=monto_flt,
            metodo_pago=str(metodo_pago),
            cuenta_afectada=cuenta_up,
            destino_cuenta=str(destino_cuenta).upper() if destino_cuenta else None,
            autorizado_por=str(autorizado_por) if autorizado_por else None,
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

        if debe_sincronizar_caja:
            tipo_caja_map = {
                "APERTURA_CAJA": "APERTURA",
                "VENTA_EFECTIVO": "VENTA_EFECTIVO",
                "ABONO_EFECTIVO": "ABONO_EFECTIVO",
                "GASTO_PAGADO": "EGRESO",
                "PAGO_PROVEEDOR": "EGRESO",
                "EGRESO_PROVEEDOR": "EGRESO",
                "PAGO_NOMINA": "EGRESO",
                "COMPRA_INVENTARIO": "EGRESO",
                "RETIRO_CAJA": "RETIRO",
                "LIQUIDACION_DUENO": "RETIRO",
                "REVERSO_LIQUIDACION_DUENO": "AJUSTE",
                "APORTE_CAPITAL_EXTERNO": "AJUSTE",
                "AJUSTE_CONCILIACION_SALIDA": "RETIRO",
                "AJUSTE_CONCILIACION_ENTRADA": "AJUSTE",
                "TRANSFERENCIA_INTERNA": "RETIRO" if monto_flt >= 0 else "AJUSTE",
                "INGRESO_TRANSFERENCIA_INTERNA": "AJUSTE",
                "INGRESO_EXTRAORDINARIO": "AJUSTE",
                "DEVOLUCION_VENTA": "DEVOLUCION_VENTA",
                "AJUSTE_AUTORIZADO": "AJUSTE",
                "REVERSO_PAGO_PROVEEDOR": "AJUSTE",
                "REVERSO_PAGO": "AJUSTE",
            }
            t_caja = tipo_caja_map.get(tipo_up, "AJUSTE" if "INGRESO" in tipo_up else "EGRESO")
            mc_idem = f"MC-{idempotency_key}" if idempotency_key else None
            await CajaService.registrar_movimiento_caja(
                db=db,
                tipo=t_caja,
                monto=abs(monto_flt) if t_caja in ("EGRESO", "RETIRO", "DEVOLUCION_VENTA") else monto_flt,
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

        if registrar_en_fondos and es_fondo_monetario and abs(monto_flt) > 0 and str(estado or "Activo") != "Anulado":
            fnd_idem = f"FND-{idempotency_key}" if idempotency_key else f"FND-MF-{mf.id}"
            mov_f = await FondosService.registrar_movimiento_fondo(
                db=db,
                codigo_fondo=cuenta_up,
                fondo_destino_codigo=destino_cuenta,
                direccion=dir_fondo,
                monto=abs(monto_flt),
                tipo_movimiento=tipo_up,
                concepto=concepto,
                motivo=observaciones or motivo_excepcion or "",
                referencia_documento=str(referencia_origen or f"MF-{mf.id}"),
                modulo_origen=str(origen_modulo or ori_def),
                entidad_origen_id=str(entidad_origen_id or mf.id),
                usuario=usuario,
                autorizado_por=autorizado_por,
                fecha_str=f_str,
                hora_str=h_str,
                idempotency_key=fnd_idem,
                validar_saldo=False,
                actualizar_saldo_caja_directo=(cuenta_up != FONDO_CAJA),
            )
            if cuenta_up == FONDO_CAJA and saldo_ant_caja_pre is not None:
                fondo_c = await FondosService.obtener_fondo(db, FONDO_CAJA)
                saldo_post_c = round(
                    saldo_ant_caja_pre + abs(monto_flt)
                    if dir_fondo == "ENTRADA"
                    else saldo_ant_caja_pre - abs(monto_flt),
                    2,
                )
                mov_f.saldo_anterior = saldo_ant_caja_pre
                mov_f.saldo_posterior = saldo_post_c
                fondo_c.saldo_actual = saldo_post_c
            mf.saldo_anterior = mov_f.saldo_anterior
            mf.saldo_posterior = mov_f.saldo_posterior
            await db.flush()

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
        """Delega al motor centralizado de traslados entre fondos (CAJA_FISICA / FONDO_GANANCIAS / BANCO)."""
        from .fondos_service import FondosService
        return await FondosService.trasladar_entre_fondos(
            db=db,
            fondo_origen=cuenta_origen,
            fondo_destino=cuenta_destino,
            monto=monto,
            usuario=usuario,
            concepto=concepto,
            motivo=observaciones or concepto,
            sesion_id=sesion_id,
            terminal=terminal,
            fecha_str=fecha_str,
            hora_str=hora_str,
            idempotency_key=idempotency_key,
        )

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
            "monto_trasladado_fondo": float(getattr(s, "monto_trasladado_fondo", 0.0) or 0.0),
            "monto_retirado_cierre": float(getattr(s, "monto_retirado_cierre", 0.0) or 0.0),
            "destino_retiro_cierre": getattr(s, "destino_retiro_cierre", "") or "",
            "monto_reservado_cambio": float(getattr(s, "monto_reservado_cambio", 0.0) or 0.0),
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
            elif bm.tipo in ("CONSIGNACION_BANCO", "INGRESO_EXTRAORDINARIO", "APORTE_CAPITAL_EXTERNO", "REVERSO_LIQUIDACION_DUENO"):
                consignaciones_banco += val_m
            elif bm.tipo in ("TRANSFERENCIA_INTERNA", "LIQUIDACION_DUENO"):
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

        # Traslados explícitos de entrada/salida que afectaron CAJA_FISICA en esta sesión
        res_tr_c = await db.execute(
            select(MovimientoFinanciero.tipo, func.sum(MovimientoFinanciero.monto))
            .where(
                MovimientoFinanciero.sesion_caja_id == sesion_id,
                MovimientoFinanciero.cuenta_afectada == "CAJA_FISICA",
                MovimientoFinanciero.estado != "Anulado",
                MovimientoFinanciero.tipo.in_(["TRANSFERENCIA_INTERNA", "INGRESO_TRANSFERENCIA_INTERNA"]),
            )
            .group_by(MovimientoFinanciero.tipo)
        )
        tr_c_map = {t: float(v or 0.0) for t, v in res_tr_c.all()}
        traslados_salida_caja = round(abs(tr_c_map.get("TRANSFERENCIA_INTERNA", 0.0)), 2)
        traslados_entrada_caja = round(abs(tr_c_map.get("INGRESO_TRANSFERENCIA_INTERNA", 0.0)), 2)

        return {
            "sesion": sesion_dict,
            "monto_inicial": monto_inicial,
            "monto_base": monto_inicial,
            "entradas_efectivo": entradas_efectivo,
            "salidas_efectivo": salidas_efectivo,
            "ventas_efectivo": ventas_efectivo,
            "abonos_efectivo": abonos_efectivo,
            "ingresos_autorizados": (ajustes if ajustes > 0 else 0.0),
            "traslados_entrada_caja": traslados_entrada_caja,
            "traslados_salida_caja": traslados_salida_caja,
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
        monto_reservado_cambio: Optional[float] = None,
        monto_trasladado_fondo: Optional[float] = None,
        monto_retirado_cierre: Optional[float] = None,
        destino_retiro_cierre: Optional[str] = "",
    ) -> Dict[str, Any]:
        res_s = await db.execute(select(SesionCaja).with_for_update().where(SesionCaja.id == sesion_id))
        sesion = res_s.scalars().first()
        if not sesion:
            raise HTTPException(status_code=404, detail=f"No se encontró la sesión de caja #{sesion_id}")
        if sesion.estado == "Cerrada":
            raise HTTPException(status_code=400, detail=f"La sesión #{sesion_id} ya fue cerrada")

        arqueo = await CajaService.calcular_arqueo_sesion(db, sesion_id)
        efectivo_esperado = float(arqueo["efectivo_esperado"])
        contado = round(float(monto_real_contado if monto_real_contado is not None else 0.0), 2)
        diferencia = round(contado - efectivo_esperado, 2)

        # Distribución de dinero al cierre (Sección 6: base para cambio, traslado a Fondo Operativo, retiro)
        tiene_distribucion = any(
            v is not None for v in (monto_reservado_cambio, monto_trasladado_fondo, monto_retirado_cierre)
        )
        trasladado = round(float(monto_trasladado_fondo or 0.0), 2)
        retirado = round(float(monto_retirado_cierre or 0.0), 2)
        destino_ret = (destino_retiro_cierre or "").strip()

        if trasladado < 0 or retirado < 0 or (monto_reservado_cambio is not None and float(monto_reservado_cambio) < 0):
            raise HTTPException(status_code=400, detail="Los montos de distribución al cierre no pueden ser negativos.")

        if tiene_distribucion:
            if monto_reservado_cambio is None:
                reservado = round(contado - trasladado - retirado, 2)
                if reservado < -0.01:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"La suma de traslado (${trasladado:,.0f}) + retiro (${retirado:,.0f}) "
                            f"supera el dinero físico contado (${contado:,.0f})."
                        ),
                    )
                reservado = max(0.0, reservado)
            else:
                reservado = round(float(monto_reservado_cambio), 2)
                suma_dist = round(reservado + trasladado + retirado, 2)
                if abs(suma_dist - contado) > 0.01:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"La distribución del cierre no cuadra con el dinero contado: "
                            f"Reservado (${reservado:,.0f}) + Trasladado (${trasladado:,.0f}) + Retirado (${retirado:,.0f}) "
                            f"= ${suma_dist:,.0f} ≠ Contado (${contado:,.0f})."
                        ),
                    )
            if retirado > 0 and not destino_ret:
                destino_ret = "Retiro al cierre de caja"
        else:
            reservado = max(0.0, contado)
            trasladado = 0.0
            retirado = 0.0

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
        sesion.monto_trasladado_fondo = trasladado
        sesion.monto_retirado_cierre = retirado
        sesion.destino_retiro_cierre = destino_ret
        sesion.monto_reservado_cambio = reservado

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
            descripcion=(
                f"Cierre de caja. Diferencia: {diferencia:+,.0f} COP | "
                f"Cambio sig. turno: ${reservado:,.0f} | Fondo Op.: ${trasladado:,.0f} | Retiro: ${retirado:,.0f}"
            ),
        )
        db.add(mov_cierre)
        await db.flush()

        # Aplicar distribución al cierre sobre los fondos independientes (SIN duplicar ingresos)
        from .fondos_service import FondosService, FONDO_CAJA, FONDO_GANANCIAS, FONDO_BANCO

        fondo_caja = await FondosService.obtener_fondo(db, FONDO_CAJA, for_update=True)
        # Partimos del efectivo físico realmente contado en gaveta al cierre
        saldo_caja_cursor = contado

        if trasladado > 0:
            ref_tr = f"CIERRE-{sesion_id}-FONDO"
            f_gan = await FondosService.obtener_fondo(db, FONDO_GANANCIAS, for_update=True)
            # Salida de Caja Física hacia Fondo de Ganancias Operativas (neutra en P&G)
            mov_out = await FondosService.registrar_movimiento_fondo(
                db=db,
                codigo_fondo=FONDO_CAJA,
                fondo_destino_codigo=FONDO_GANANCIAS,
                direccion="SALIDA",
                monto=trasladado,
                tipo_movimiento="TRASLADO_SALIDA",
                concepto=f"Traslado de Cierre #{sesion_id}: Caja física → Fondo de ganancias operativas",
                motivo=observaciones or "Separación de efectivo al cierre de caja",
                referencia_documento=ref_tr,
                modulo_origen="CAJA",
                entidad_origen_id=str(sesion_id),
                usuario=usuario or "Administrador",
                autorizado_por=usuario or "Administrador",
                fecha_str=f_str,
                hora_str=h_str,
                idempotency_key=f"FND-CIERRE-{sesion_id}-TR-OUT",
                validar_saldo=False,
                actualizar_saldo_caja_directo=False,
            )
            mov_out.saldo_anterior = saldo_caja_cursor
            saldo_caja_cursor = round(saldo_caja_cursor - trasladado, 2)
            mov_out.saldo_posterior = saldo_caja_cursor

            await FondosService.registrar_movimiento_fondo(
                db=db,
                codigo_fondo=FONDO_GANANCIAS,
                fondo_destino_codigo=FONDO_GANANCIAS,
                direccion="ENTRADA",
                monto=trasladado,
                tipo_movimiento="TRASLADO_ENTRADA",
                concepto=f"Traslado de Cierre #{sesion_id}: Caja física → Fondo de ganancias operativas",
                motivo=observaciones or "Separación de efectivo al cierre de caja",
                referencia_documento=ref_tr,
                modulo_origen="CAJA",
                entidad_origen_id=str(sesion_id),
                usuario=usuario or "Administrador",
                autorizado_por=usuario or "Administrador",
                fecha_str=f_str,
                hora_str=h_str,
                idempotency_key=f"FND-CIERRE-{sesion_id}-TR-IN",
                validar_saldo=False,
            )

        if retirado > 0:
            ref_ret = f"CIERRE-{sesion_id}-RET"
            dest_up = destino_ret.upper()
            es_consig_banco = dest_up in ("BANCO", "BANCO_TRANSFERENCIA", "CONSIGNACION BANCO", "CONSIGNACIÓN BANCO") or dest_up.startswith("BANCO_")
            if es_consig_banco:
                dest_b = dest_up if dest_up.startswith("BANCO_") else FONDO_BANCO
                mov_r_out = await FondosService.registrar_movimiento_fondo(
                    db=db,
                    codigo_fondo=FONDO_CAJA,
                    fondo_destino_codigo=dest_b,
                    direccion="SALIDA",
                    monto=retirado,
                    tipo_movimiento="TRASLADO_SALIDA",
                    concepto=f"Consignación en Cierre #{sesion_id}: Caja física → {dest_b}",
                    motivo=destino_ret,
                    referencia_documento=ref_ret,
                    modulo_origen="CAJA",
                    entidad_origen_id=str(sesion_id),
                    usuario=usuario or "Administrador",
                    autorizado_por=usuario or "Administrador",
                    fecha_str=f_str,
                    hora_str=h_str,
                    idempotency_key=f"FND-CIERRE-{sesion_id}-RET-OUT",
                    validar_saldo=False,
                    actualizar_saldo_caja_directo=False,
                )
                mov_r_out.saldo_anterior = saldo_caja_cursor
                saldo_caja_cursor = round(saldo_caja_cursor - retirado, 2)
                mov_r_out.saldo_posterior = saldo_caja_cursor

                await FondosService.registrar_movimiento_fondo(
                    db=db,
                    codigo_fondo=dest_b,
                    fondo_destino_codigo=dest_b,
                    direccion="ENTRADA",
                    monto=retirado,
                    tipo_movimiento="TRASLADO_ENTRADA",
                    concepto=f"Consignación en Cierre #{sesion_id}: Caja física → {dest_b}",
                    motivo=destino_ret,
                    referencia_documento=ref_ret,
                    modulo_origen="CAJA",
                    entidad_origen_id=str(sesion_id),
                    usuario=usuario or "Administrador",
                    autorizado_por=usuario or "Administrador",
                    fecha_str=f_str,
                    hora_str=h_str,
                    idempotency_key=f"FND-CIERRE-{sesion_id}-RET-IN",
                    validar_saldo=False,
                )
            else:
                mov_r_out = await FondosService.registrar_movimiento_fondo(
                    db=db,
                    codigo_fondo=FONDO_CAJA,
                    direccion="SALIDA",
                    monto=retirado,
                    tipo_movimiento="RETIRO_CAJA",
                    concepto=f"Retiro de Cierre #{sesion_id} ({destino_ret})",
                    motivo=destino_ret,
                    referencia_documento=ref_ret,
                    modulo_origen="CAJA",
                    entidad_origen_id=str(sesion_id),
                    usuario=usuario or "Administrador",
                    autorizado_por=usuario or "Administrador",
                    fecha_str=f_str,
                    hora_str=h_str,
                    idempotency_key=f"FND-CIERRE-{sesion_id}-RET",
                    validar_saldo=False,
                    actualizar_saldo_caja_directo=False,
                )
                mov_r_out.saldo_anterior = saldo_caja_cursor
                saldo_caja_cursor = round(saldo_caja_cursor - retirado, 2)
                mov_r_out.saldo_posterior = saldo_caja_cursor

        # El saldo físico restante en gaveta es exactamente la base reservada para cambio del siguiente turno
        fondo_caja.saldo_actual = reservado
        await db.flush()

        tipo_dif = "Cuadrada" if abs(diferencia) < 0.01 else ("Faltante" if diferencia < 0 else "Sobrante")
        estado_cierre = "CUADRADA" if abs(diferencia) < 0.01 else ("CON_FALTANTE" if diferencia < 0 else "CON_SOBRANTE")
        saldos_post = await FondosService.obtener_resumen_fondos(db)
        return {
            "sesion_id": sesion_id,
            "efectivo_esperado": efectivo_esperado,
            "monto_esperado": efectivo_esperado,
            "monto_real_contado": contado,
            "monto_real_efectivo": contado,
            "diferencia": diferencia,
            "diferencia_efectivo": diferencia,
            "monto_reservado_cambio": reservado,
            "monto_trasladado_fondo": trasladado,
            "monto_retirado_cierre": retirado,
            "destino_retiro_cierre": destino_ret,
            "transferencias_esperadas": transf_esperadas,
            "transferencias_verificadas": transf_verif,
            "diferencia_banco": dif_banco,
            "estado_banco": estado_banco,
            "estado": "Cerrada",
            "tipo_diferencia": tipo_dif,
            "estado_cierre": estado_cierre,
            "saldos_fondos": saldos_post,
        }
