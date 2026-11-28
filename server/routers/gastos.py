import asyncio
from datetime import datetime
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from typing import List, Optional, Dict, Any

from ..database import get_db
from ..models.finanzas import Gasto, GastoRecurrente
from ..models.caja import MovimientoFinanciero
from ..schemas.gasto import (
    GastoCreate,
    GastoUpdate,
    GastoResponse,
    PagarGastoRequest,
    GastoRecurrenteCreate,
)
from ..services.caja_service import CajaService
from ..middleware.auth import get_current_user, require_admin
from ..middleware.audit import log_audit
from ..models.usuario import Usuario
from ..models.caja import SesionCaja
from ..async_lock import LazyAsyncLock

router = APIRouter(prefix="/gastos", tags=["gastos"])

_GASTO_LOCK = LazyAsyncLock()


def _normalizar_metodo_gasto(metodo: str, estado: str = "Pagado") -> str:
    m = (metodo or "Efectivo").strip().lower()
    if m in ("efectivo", "cash", "caja", "caja física", "caja fisica", "caja_fisica"):
        return "Efectivo"
    if m in ("fondo operativo", "fondo_ganancias", "fondo de ganancias operativas", "ganancias operativas", "otra cuenta", "otro", "otra"):
        return "Fondo Operativo"
    if m in ("transferencia", "nequi", "daviplata", "bancolombia", "banco", "qr", "transferencia bancaria", "banco_transferencia"):
        return "Transferencia"
    if m in ("pendiente", "credito", "crédito", "por pagar") and str(estado or "").strip().lower() == "pendiente":
        return "Efectivo"
    raise HTTPException(status_code=400, detail="El medio de pago debe ser Efectivo, Fondo Operativo o Transferencia")


def _cuenta_desde_metodo(metodo: str, origen_fondo: Optional[str] = None) -> str:
    from ..services.fondos_service import FondosService
    cod, _ = FondosService.normalizar_origen_fondo(origen_fondo, metodo)
    return cod


@router.get("", response_model=List[GastoResponse])
async def list_gastos(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    estado: Optional[str] = Query(None),
    categoria: Optional[str] = Query(None),
    incluir_internos: bool = Query(True),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    query = select(Gasto)
    f_col = func.coalesce(Gasto.fecha, func.date(Gasto.created_at))
    if fecha_inicio:
        query = query.where(f_col >= fecha_inicio)
    if fecha_fin:
        query = query.where(f_col <= fecha_fin)
    if estado and estado not in ("Todos", "Todas"):
        if estado == "Vencido":
            hoy_str = datetime.now().strftime("%Y-%m-%d")
            query = query.where(
                Gasto.estado == "Pendiente",
                Gasto.fecha_vencimiento.is_not(None),
                Gasto.fecha_vencimiento != "",
                Gasto.fecha_vencimiento < hoy_str,
            )
        else:
            query = query.where(Gasto.estado == estado)
    if categoria and categoria not in ("Todas", "Todos"):
        query = query.where(func.lower(Gasto.categoria) == categoria.strip().lower())
    if not incluir_internos:
        query = query.where(Gasto.tipo.notin_(["Liquidacion_Nomina", "Proveedor", "Pago_Proveedor"]))

    query = query.order_by(Gasto.id.desc())
    result = await db.execute(query)
    items = result.scalars().all()
    hoy_str = datetime.now().strftime("%Y-%m-%d")
    for g in items:
        if not g.fecha and g.created_at:
            g.fecha = g.created_at.strftime("%Y-%m-%d")
        if not g.hora and g.created_at:
            g.hora = g.created_at.strftime("%H:%M:%S")
        if g.estado == "Pendiente" and g.fecha_vencimiento and str(g.fecha_vencimiento) < hoy_str:
            g.estado = "Vencido"
    return items


@router.post("", response_model=GastoResponse)
async def create_gasto(
    gasto: GastoCreate,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    if float(gasto.valor or 0.0) <= 0:
        raise HTTPException(status_code=400, detail="El valor del gasto debe ser mayor a cero")

    # Idempotencia estricta para evitar pagos de gastos duplicados ante reintentos
    idem_clean = (getattr(gasto, "idempotency_key", None) or "").strip() or None
    async with _GASTO_LOCK:
        try:
            if idem_clean:
                res_g = await db.execute(select(Gasto).where(Gasto.idempotency_key == idem_clean))
                gasto_existente = res_g.scalars().first()
                if gasto_existente:
                    gasto_existente.repetido = True
                    return gasto_existente

            from ..services.fondos_service import FondosService
            from ..middleware.auth import is_admin_role

            estado = gasto.estado or "Pagado"
            ahora = datetime.now()
            f_str = gasto.fecha or ahora.strftime("%Y-%m-%d")
            h_str = gasto.hora or ahora.strftime("%H:%M:%S")
            f_reg = ahora.strftime("%Y-%m-%d %H:%M:%S")
            u_nom = f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario

            exc_neg = bool(getattr(gasto, "excepcion_saldo_negativo", False))
            mot_exc = getattr(gasto, "motivo_excepcion", None)

            if estado == "Pagado":
                cuenta_af, metodo = FondosService.normalizar_origen_fondo(
                    getattr(gasto, "origen_fondo", None),
                    gasto.metodo_pago,
                )
                # Validación estricta de saldo ANTES de guardar el gasto pagado
                await FondosService.validar_saldo_suficiente(
                    db=db,
                    codigo_fondo=cuenta_af,
                    monto=float(gasto.valor),
                    excepcion_saldo_negativo=exc_neg,
                    es_admin=is_admin_role(current_user),
                    autorizado_por=u_nom if exc_neg else None,
                    motivo_excepcion=mot_exc or gasto.observacion or gasto.observaciones,
                )
            else:
                # Gasto Pendiente NO valida ni descuenta ningún fondo
                metodo = _normalizar_metodo_gasto(gasto.metodo_pago, estado=estado)
                cuenta_af = None

            datos = gasto.model_dump(exclude={"observaciones", "excepcion_saldo_negativo", "motivo_excepcion"})
            obs_final = datos.get("observacion") or getattr(gasto, "observaciones", None) or ""
            datos["observacion"] = obs_final
            datos["metodo_pago"] = metodo
            datos["origen_fondo"] = cuenta_af
            datos["fecha"] = f_str
            datos["hora"] = h_str
            datos["fecha_registro"] = datos.get("fecha_registro") or f_reg
            datos["origen_modulo"] = datos.get("origen_modulo") or "GASTOS"
            datos["estado"] = estado
            datos["idempotency_key"] = idem_clean
            datos["clasificacion"] = datos.get("clasificacion") or datos.get("categoria") or "Operativo diario"
            if estado == "Pagado" and not datos.get("fecha_pago"):
                datos["fecha_pago"] = f"{f_str} {h_str}"

            db_gasto = Gasto(
                **datos,
                autorizado_por=u_nom if (estado == "Pagado" and exc_neg) else None,
                usuario_id=current_user.id,
                usuario_nombre=u_nom,
            )
            db.add(db_gasto)
            await db.flush()

            # REGLA CONTABLE: Solo si estado == 'Pagado' se genera salida en el fondo elegido.
            # Un gasto 'Pendiente' reconoce el gasto y la obligación pendiente, sin tocar ningún fondo.
            if estado == "Pagado" and cuenta_af:
                mf = await CajaService.registrar_movimiento_financiero(
                    db=db,
                    tipo="GASTO_PAGADO",
                    categoria=db_gasto.categoria or "Operativo diario",
                    naturaleza="EGRESO",
                    origen_modulo=db_gasto.origen_modulo or "GASTOS",
                    concepto=f"Gasto #{db_gasto.id}: {db_gasto.concepto}",
                    monto=float(db_gasto.valor),
                    metodo_pago=metodo,
                    cuenta_afectada=cuenta_af,
                    usuario=u_nom,
                    referencia_origen=f"GASTO-{db_gasto.id}",
                    entidad_origen_id=str(db_gasto.id),
                    tercero_nombre=db_gasto.proveedor or None,
                    sesion_id=db_gasto.sesion_caja_id,
                    observaciones=db_gasto.observacion or db_gasto.descripcion or "",
                    sincronizar_caja=(cuenta_af == "CAJA_FISICA"),
                    fecha_str=f_str,
                    hora_str=h_str,
                    idempotency_key=f"MF-GASTO-{idem_clean or db_gasto.id}",
                    validar_saldo=False,
                    excepcion_saldo_negativo=exc_neg,
                    es_admin=is_admin_role(current_user),
                    autorizado_por=u_nom if exc_neg else None,
                    motivo_excepcion=mot_exc,
                )
                if not db_gasto.sesion_caja_id and mf.sesion_caja_id:
                    db_gasto.sesion_caja_id = mf.sesion_caja_id

            await log_audit(
                db=db,
                modulo="GASTOS",
                accion="CREAR",
                entidad_id=db_gasto.id,
                usuario_id=current_user.id,
                usuario_nombre=u_nom,
                valor_nuevo={"concepto": db_gasto.concepto, "valor": float(db_gasto.valor), "metodo_pago": metodo, "estado": estado},
                auto_commit=False,
            )
            await db.commit()
            await db.refresh(db_gasto)
            return db_gasto
        except IntegrityError:
            await db.rollback()
            if idem_clean:
                res_g = await db.execute(select(Gasto).where(Gasto.idempotency_key == idem_clean))
                gasto_existente = res_g.scalars().first()
                if gasto_existente:
                    gasto_existente.repetido = True
                    return gasto_existente
            raise HTTPException(status_code=409, detail="Conflicto de concurrencia al registrar gasto.")
        except HTTPException:
            await db.rollback()
            raise
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Fallo al registrar gasto: {str(e)}")


@router.put("/{id}", response_model=GastoResponse)
async def update_gasto(
    id: int,
    gasto_update: GastoUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
):
    result = await db.execute(select(Gasto).where(Gasto.id == id))
    gasto = result.scalars().first()
    if not gasto:
        raise HTTPException(status_code=404, detail="Gasto no encontrado")
    if gasto.estado == "Anulado":
        raise HTTPException(status_code=400, detail="No se puede editar un gasto anulado.")

    cambios = gasto_update.model_dump(exclude_unset=True)
    if "observaciones" in cambios:
        if not cambios.get("observacion"):
            cambios["observacion"] = cambios.pop("observaciones")
        else:
            cambios.pop("observaciones", None)

    if gasto.estado == "Pagado":
        campos_financieros = {"valor", "metodo_pago", "estado"}
        alterados = [c for c in campos_financieros if c in cambios and getattr(gasto, c, None) != cambios[c]]
        if alterados:
            raise HTTPException(
                status_code=400,
                detail="No se puede modificar valor, estado o medio de pago de un gasto ya pagado. Anule el gasto y registre uno nuevo.",
            )
    elif cambios.get("estado") == "Pagado":
        raise HTTPException(
            status_code=400,
            detail="Para marcar un gasto pendiente como Pagado debe utilizar la acción de Pago (/gastos/{id}/pagar) para afectar correctamente caja o banco.",
        )

    if "metodo_pago" in cambios and cambios["metodo_pago"] is not None:
        cambios["metodo_pago"] = _normalizar_metodo_gasto(cambios["metodo_pago"], estado=gasto.estado)

    anterior = {k: getattr(gasto, k, None) for k in cambios.keys()}
    for key, value in cambios.items():
        setattr(gasto, key, value)
    u_nom = f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario
    await log_audit(
        db=db,
        modulo="GASTOS",
        accion="EDITAR",
        entidad_id=gasto.id,
        usuario_id=current_user.id,
        usuario_nombre=u_nom,
        valor_anterior=anterior,
        valor_nuevo=cambios,
        auto_commit=False,
    )
    await db.commit()
    await db.refresh(gasto)
    return gasto


@router.post("/{id}/pagar")
async def pagar_gasto_endpoint(
    id: int,
    req: PagarGastoRequest = Body(default=PagarGastoRequest()),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
) -> Dict[str, Any]:
    async with _GASTO_LOCK:
        result = await db.execute(select(Gasto).with_for_update().where(Gasto.id == id))
        g = result.scalars().first()
        if not g:
            raise HTTPException(status_code=404, detail=f"No existe el gasto #{id}")
        if g.estado == "Pagado":
            raise HTTPException(status_code=400, detail=f"El gasto #{id} ya fue pagado previamente.")
        if g.estado == "Anulado":
            raise HTTPException(status_code=400, detail=f"El gasto #{id} está anulado.")

        from ..services.fondos_service import FondosService
        from ..middleware.auth import is_admin_role

        cuenta_af, metodo = FondosService.normalizar_origen_fondo(
            getattr(req, "origen_fondo", None),
            req.metodo_pago,
        )
        ahora = datetime.now()
        f_str = (getattr(req, "fecha_pago", None) or "").strip()[:10] or ahora.strftime("%Y-%m-%d")
        h_str = ahora.strftime("%H:%M:%S")
        u_nom = f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario
        exc_neg = bool(getattr(req, "excepcion_saldo_negativo", False))
        mot_exc = getattr(req, "motivo_excepcion", None)

        # Validar saldo suficiente ANTES de marcar como Pagado
        await FondosService.validar_saldo_suficiente(
            db=db,
            codigo_fondo=cuenta_af,
            monto=float(g.valor),
            excepcion_saldo_negativo=exc_neg,
            es_admin=is_admin_role(current_user),
            autorizado_por=u_nom if exc_neg else None,
            motivo_excepcion=mot_exc or g.observacion,
        )

        g.estado = "Pagado"
        g.metodo_pago = metodo
        g.origen_fondo = cuenta_af
        if exc_neg:
            g.autorizado_por = u_nom
        g.fecha_pago = f"{f_str} {h_str}"
        g.usuario_nombre = u_nom
        if req.comprobante:
            g.comprobante = req.comprobante

        # Garantizar idempotencia: jamás registrar doble salida por el mismo gasto
        idem_pago = (getattr(req, "idempotency_key", None) or "").strip() or f"MF-PAGAR-GASTO-{g.id}"
        res_mf_prev = await db.execute(
            select(MovimientoFinanciero).where(
                MovimientoFinanciero.referencia_origen == f"GASTO-{g.id}",
                MovimientoFinanciero.estado == "Activo",
            )
        )
        mf = res_mf_prev.scalars().first()
        if not mf:
            mf = await CajaService.registrar_movimiento_financiero(
                db=db,
                tipo="GASTO_PAGADO",
                categoria=g.categoria or "Operativo diario",
                naturaleza="EGRESO",
                origen_modulo=g.origen_modulo or "GASTOS",
                concepto=f"Pago de Gasto #{g.id}: {g.concepto}",
                monto=float(g.valor),
                metodo_pago=metodo,
                cuenta_afectada=cuenta_af,
                usuario=u_nom,
                referencia_origen=f"GASTO-{g.id}",
                entidad_origen_id=str(g.id),
                tercero_nombre=g.proveedor or None,
                observaciones=g.observacion or "",
                sincronizar_caja=(cuenta_af == "CAJA_FISICA"),
                terminal=str(req.terminal or f"CAJA-{req.terminal_id or 1:02d}"),
                fecha_str=f_str,
                hora_str=h_str,
                idempotency_key=idem_pago,
                validar_saldo=False,
                excepcion_saldo_negativo=exc_neg,
                es_admin=is_admin_role(current_user),
                autorizado_por=u_nom if exc_neg else None,
                motivo_excepcion=mot_exc,
            )
        g.sesion_caja_id = mf.sesion_caja_id
        await log_audit(
            db=db,
            modulo="GASTOS",
            accion="PAGAR",
            entidad_id=g.id,
            usuario_id=current_user.id,
            usuario_nombre=u_nom,
            valor_nuevo={"valor": float(g.valor), "metodo_pago": metodo, "cuenta_afectada": cuenta_af, "sesion_caja_id": g.sesion_caja_id},
            auto_commit=False,
        )
        await db.commit()
        return {
            "ok": True,
            "id_gasto": g.id,
            "concepto": g.concepto,
            "monto": float(g.valor),
            "metodo_pago": metodo,
            "cuenta_afectada": cuenta_af,
            "movimiento_financiero_id": mf.id,
            "movimiento_caja_id": mf.id if cuenta_af == "CAJA_FISICA" else None,
            "fecha_pago": g.fecha_pago,
        }


@router.post("/{id}/anular")
async def anular_gasto_endpoint(
    id: int,
    motivo: Optional[str] = Query("Anulación administrativa"),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
) -> Dict[str, Any]:
    result = await db.execute(select(Gasto).with_for_update().where(Gasto.id == id))
    g = result.scalars().first()
    if not g:
        raise HTTPException(status_code=404, detail="Gasto no encontrado")
    if g.estado == "Anulado":
        return {"ok": True, "id_gasto": g.id, "estado": "Anulado"}
    if (g.tipo or "") in ("Liquidacion_Nomina", "Proveedor", "Pago_Proveedor"):
        raise HTTPException(
            status_code=400,
            detail="Este registro proviene de Nómina o Proveedores. Para mantener la integridad contable, reviértalo directamente desde su módulo de origen.",
        )

    estaba_pagado = g.estado == "Pagado"
    estado_anterior = g.estado
    g.estado = "Anulado"
    g.observacion = f"{g.observacion or ''} | Anulado: {motivo}".strip(" |")
    u_nom = f"{current_user.nombre or ''} {current_user.apellidos or ''}".strip() or current_user.usuario

    sesion_orig_abierta = False
    if g.sesion_caja_id:
        res_so = await db.execute(select(SesionCaja).where(SesionCaja.id == g.sesion_caja_id))
        so = res_so.scalars().first()
        sesion_orig_abierta = bool(so and so.estado == "Abierta")

    activa = await CajaService.obtener_sesion_activa(db)
    sesion_destino = g.sesion_caja_id if sesion_orig_abierta else (activa.id if activa else None)

    reverso_fondo = None
    if estaba_pagado:
        from ..models.caja import MovimientoFondo
        from ..services.fondos_service import FondosService

        # Buscar el movimiento de fondo original para revertirlo auditadamente
        res_mfnd = await db.execute(
            select(MovimientoFondo).where(
                MovimientoFondo.referencia_documento == f"GASTO-{g.id}",
                MovimientoFondo.estado == "Aplicado",
            ).order_by(MovimientoFondo.id.desc())
        )
        mfnd_orig = res_mfnd.scalars().first()
        mot_rev = (motivo or "Anulación administrativa").strip()
        if len(mot_rev) < 5:
            mot_rev = f"Anulación gasto #{g.id}: {mot_rev}"

        if mfnd_orig:
            reverso_fondo = await FondosService.revertir_movimiento_fondo(
                db=db,
                movimiento_id=mfnd_orig.id,
                motivo=mot_rev,
                usuario=u_nom,
                autorizado_por=u_nom,
            )
            mf_res = await db.execute(
                select(MovimientoFinanciero).where(MovimientoFinanciero.referencia_origen == f"GASTO-{g.id}")
            )
            for mf in mf_res.scalars().all():
                mf.estado = "Anulado"
        elif g.metodo_pago == "Efectivo":
            if sesion_orig_abierta:
                await CajaService.registrar_movimiento_caja(
                    db=db,
                    tipo="AJUSTE",
                    monto=float(g.valor),
                    usuario=u_nom,
                    referencia_id=f"ANUL-GASTO-{g.id}",
                    descripcion=f"Reversión egreso por anulación Gasto #{g.id}: {motivo}",
                    sesion_id=sesion_destino,
                    sincronizar_financiero=False,
                )
                mf_res = await db.execute(
                    select(MovimientoFinanciero).where(MovimientoFinanciero.referencia_origen == f"GASTO-{g.id}")
                )
                for mf in mf_res.scalars().all():
                    mf.estado = "Anulado"
            else:
                await CajaService.registrar_movimiento_caja(
                    db=db,
                    tipo="AJUSTE",
                    monto=float(g.valor),
                    usuario=u_nom,
                    referencia_id=f"ANUL-GASTO-{g.id}",
                    descripcion=f"Reversión en sesión activa de Gasto histórico #{g.id}: {motivo}",
                    sesion_id=sesion_destino,
                    sincronizar_financiero=True,
                )
        else:
            mf_res = await db.execute(
                select(MovimientoFinanciero).where(MovimientoFinanciero.referencia_origen == f"GASTO-{g.id}")
            )
            for mf in mf_res.scalars().all():
                mf.estado = "Anulado"
    else:
        mf_res = await db.execute(
            select(MovimientoFinanciero).where(MovimientoFinanciero.referencia_origen == f"GASTO-{g.id}")
        )
        for mf in mf_res.scalars().all():
            mf.estado = "Anulado"

    await log_audit(
        db=db,
        modulo="GASTOS",
        accion="ANULAR",
        entidad_id=g.id,
        usuario_id=current_user.id,
        usuario_nombre=u_nom,
        valor_anterior={"estado": estado_anterior, "valor": float(g.valor), "metodo_pago": g.metodo_pago, "origen_fondo": g.origen_fondo},
        valor_nuevo={"estado": "Anulado", "motivo": motivo, "reverso_fondo_id": reverso_fondo.get("reverso_id") if reverso_fondo else None},
        auto_commit=False,
    )
    await db.commit()
    return {"ok": True, "id_gasto": g.id, "estado": "Anulado", "reverso_fondo": reverso_fondo}


@router.delete("/{id}")
async def delete_gasto(
    id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
):
    return await anular_gasto_endpoint(id=id, motivo="Eliminación solicitada", db=db, current_user=current_user)


@router.get("/recurrentes")
async def list_recurrentes(
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
) -> List[Dict[str, Any]]:
    res = await db.execute(select(GastoRecurrente).order_by(GastoRecurrente.id.desc()))
    return [
        {
            "id": r.id,
            "concepto": r.concepto,
            "valor": float(r.valor or 0.0),
            "categoria": r.categoria,
            "clasificacion": r.clasificacion,
            "descripcion": r.descripcion or "",
            "frecuencia": r.frecuencia,
            "dia_corte": int(r.dia_corte or 1),
            "metodo_pago_defecto": r.metodo_pago_defecto,
            "proveedor": r.proveedor or "",
            "activo": 1 if r.activo else 0,
            "ultimo_periodo_generado": r.ultimo_periodo_generado,
        }
        for r in res.scalars().all()
    ]


@router.post("/recurrentes")
async def create_recurrente(
    rec: GastoRecurrenteCreate,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
) -> Dict[str, Any]:
    obj = GastoRecurrente(**rec.model_dump())
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return {"ok": True, "id": obj.id}


@router.put("/recurrentes/{id}")
async def update_recurrente(
    id: int,
    rec: GastoRecurrenteCreate,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
) -> Dict[str, Any]:
    res = await db.execute(select(GastoRecurrente).where(GastoRecurrente.id == id))
    obj = res.scalars().first()
    if not obj:
        raise HTTPException(status_code=404, detail="Plantilla recurrente no encontrada")
    for k, v in rec.model_dump().items():
        setattr(obj, k, v)
    await db.commit()
    return {"ok": True, "id": obj.id}


@router.delete("/recurrentes/{id}")
async def delete_recurrente(
    id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
) -> Dict[str, Any]:
    res = await db.execute(select(GastoRecurrente).where(GastoRecurrente.id == id))
    obj = res.scalars().first()
    if not obj:
        raise HTTPException(status_code=404, detail="Plantilla recurrente no encontrada")
    await db.delete(obj)
    await db.commit()
    return {"ok": True}


@router.post("/recurrentes/procesar")
async def procesar_recurrentes_endpoint(
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
) -> Dict[str, Any]:
    res = await db.execute(select(GastoRecurrente).where(GastoRecurrente.activo == True))  # noqa: E712
    recurrentes = res.scalars().all()
    hoy = datetime.now()
    f_str = hoy.strftime("%Y-%m-%d")
    h_str = hoy.strftime("%H:%M:%S")
    nuevos = 0

    for r in recurrentes:
        frecuencia = (r.frecuencia or "Mensual").strip()
        if frecuencia == "Diaria":
            periodo_key = hoy.strftime("%Y-%m-%d")
        elif frecuencia == "Semanal":
            periodo_key = f"{hoy.year}-W{hoy.isocalendar()[1]:02d}"
        elif frecuencia == "Quincenal":
            q = 1 if hoy.day <= 15 else 2
            periodo_key = f"{hoy.strftime('%Y-%m')}-Q{q}"
        elif frecuencia == "Anual":
            periodo_key = str(hoy.year)
        else:
            periodo_key = hoy.strftime("%Y-%m")

        if (r.ultimo_periodo_generado or "") == periodo_key:
            continue

        dia_corte = max(1, min(int(r.dia_corte or 1), 28))
        try:
            vencimiento = hoy.replace(day=dia_corte).strftime("%Y-%m-%d")
        except Exception:
            vencimiento = f_str

        obs = f"Gasto generado automáticamente ({frecuencia}) - Periodo {periodo_key}"
        db.add(
            Gasto(
                concepto=r.concepto,
                valor=float(r.valor or 0.0),
                fecha=f_str,
                hora=h_str,
                metodo_pago=r.metodo_pago_defecto or "Efectivo",
                categoria=r.categoria or "Fijo periódico",
                clasificacion=r.clasificacion or "Fijo periódico",
                descripcion=r.descripcion or "",
                fecha_vencimiento=vencimiento,
                frecuencia=frecuencia,
                estado="Pendiente",
                usuario_id=current_user.id,
                usuario_nombre="Sistema",
                proveedor=r.proveedor or "",
                comprobante="",
                observacion=obs,
                es_recurrente=True,
                recurrencia_id=r.id,
            )
        )
        r.ultimo_periodo_generado = periodo_key
        nuevos += 1

    if nuevos > 0:
        await db.commit()
    return {"ok": True, "nuevos": nuevos, "creados": nuevos}
