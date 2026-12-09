import re
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.exc import IntegrityError

from ..database import get_db
from ..models.caja import FondoFinanciero
from ..models.usuario import Usuario
from ..services.fondos_service import FondosService
from ..middleware.auth import get_current_user, require_admin
from ..middleware.audit import log_audit
from ..async_lock import LazyAsyncLock

router = APIRouter(prefix="/fondos", tags=["fondos"])
_FONDOS_LOCK = LazyAsyncLock()


def _nombre_usuario(u: Usuario) -> str:
    return f"{u.nombre or ''} {u.apellidos or ''}".strip() or u.usuario


class TrasladoFondoRequest(BaseModel):
    fondo_origen: str
    fondo_destino: str
    monto: float
    concepto: Optional[str] = "Traslado entre fondos"
    motivo: Optional[str] = ""
    referencia: Optional[str] = ""
    sesion_id: Optional[int] = None
    terminal: Optional[str] = "CAJA-01"
    fecha: Optional[str] = None
    hora: Optional[str] = None
    idempotency_key: Optional[str] = None


class AsignacionFondoRequest(BaseModel):
    fondo_origen: Optional[str] = None
    fondo_destino: Optional[str] = None
    codigo_fondo: Optional[str] = None  # Alias compatible hacia atrás para fondo_destino
    monto: float
    motivo: str
    concepto: Optional[str] = "Asignación entre fondos"
    referencia: Optional[str] = ""
    sesion_id: Optional[int] = None
    terminal: Optional[str] = "CAJA-01"
    fecha: Optional[str] = None
    hora: Optional[str] = None
    idempotency_key: Optional[str] = None


class AporteCapitalRequest(BaseModel):
    codigo_fondo: str
    monto: float
    motivo: str
    referencia: Optional[str] = ""
    sesion_id: Optional[int] = None
    fecha: Optional[str] = None
    hora: Optional[str] = None
    idempotency_key: Optional[str] = None


class LiquidacionDuenoRequest(BaseModel):
    origen_fondo: str
    monto: float
    concepto: str
    destinatario: Optional[str] = "Dueño"
    motivo: Optional[str] = ""
    referencia: Optional[str] = ""
    sesion_id: Optional[int] = None
    terminal: Optional[str] = "CAJA-01"
    fecha: Optional[str] = None
    hora: Optional[str] = None
    idempotency_key: Optional[str] = None


class AjusteConciliacionRequest(BaseModel):
    codigo_fondo: str
    direccion: str  # ENTRADA / SALIDA
    monto: float
    motivo: str
    evidencia_referencia: str
    idempotency_key: Optional[str] = None


class CuentaBancariaCreateRequest(BaseModel):
    nombre: str
    entidad_bancaria: Optional[str] = ""
    numero_cuenta: Optional[str] = ""
    saldo_inicial: float = 0.0
    descripcion: Optional[str] = ""
    fondo_origen: Optional[str] = None
    origen_externo: bool = False


class ReversoFondoRequest(BaseModel):
    motivo: str
    idempotency_key: Optional[str] = None


@router.get("/saldos")
async def get_saldos_fondos(
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
) -> Dict[str, Any]:
    return await FondosService.obtener_resumen_fondos(db)


@router.get("/ultima-base-cambio")
async def get_ultima_base_cambio(
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
) -> Dict[str, Any]:
    return await FondosService.obtener_ultima_base_cambio(db)


@router.get("/movimientos")
async def get_movimientos_fondos(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    tipo_movimiento: Optional[str] = Query(None),
    fondo_codigo: Optional[str] = Query(None),
    estado: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
) -> List[Dict[str, Any]]:
    return await FondosService.listar_movimientos(
        db=db,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
        tipo_movimiento=tipo_movimiento,
        fondo_codigo=fondo_codigo,
        estado=estado,
        limit=limit,
    )


@router.post("/trasladar")
async def post_trasladar_fondos(
    req: TrasladoFondoRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
) -> Dict[str, Any]:
    async with _FONDOS_LOCK:
        try:
            u_nom = _nombre_usuario(current_user)
            res = await FondosService.trasladar_entre_fondos(
                db=db,
                fondo_origen=req.fondo_origen,
                fondo_destino=req.fondo_destino,
                monto=req.monto,
                usuario=u_nom,
                concepto=req.concepto or "Traslado entre fondos",
                motivo=req.motivo or req.concepto or "Traslado entre fondos",
                referencia=req.referencia or "",
                sesion_id=req.sesion_id,
                terminal=req.terminal or "CAJA-01",
                fecha_str=req.fecha,
                hora_str=req.hora,
                idempotency_key=req.idempotency_key,
            )
            if not res.get("repetido"):
                await log_audit(
                    db=db,
                    modulo="FONDOS",
                    accion="TRASLADO",
                    entidad_id=res.get("salida_id"),
                    usuario_id=current_user.id,
                    usuario_nombre=u_nom,
                    valor_nuevo={
                        "origen": res.get("fondo_origen"),
                        "destino": res.get("fondo_destino"),
                        "monto": res.get("monto"),
                        "referencia": res.get("referencia"),
                        "motivo": req.motivo or req.concepto,
                    },
                    auto_commit=False,
                )
            await db.commit()
            return res
        except HTTPException:
            await db.rollback()
            raise
        except IntegrityError:
            await db.rollback()
            raise HTTPException(status_code=409, detail="Traslado duplicado o conflicto de concurrencia.")
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Error registrando traslado entre fondos: {e}")


@router.post("/asignar")
async def post_asignar_fondos(
    req: AsignacionFondoRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
) -> Dict[str, Any]:
    async with _FONDOS_LOCK:
        try:
            u_nom = _nombre_usuario(current_user)
            dest = (req.fondo_destino or req.codigo_fondo or "").strip()
            res = await FondosService.asignar_fondos(
                db=db,
                fondo_origen=req.fondo_origen,
                fondo_destino=dest,
                monto=req.monto,
                concepto=req.concepto or "Asignación entre fondos",
                motivo=req.motivo,
                usuario=u_nom,
                referencia=req.referencia or "",
                sesion_id=req.sesion_id,
                fecha_str=req.fecha,
                hora_str=req.hora,
                idempotency_key=req.idempotency_key,
            )
            if not res.get("repetido"):
                await log_audit(
                    db=db,
                    modulo="FONDOS",
                    accion="ASIGNACION",
                    entidad_id=res.get("movimiento_id"),
                    usuario_id=current_user.id,
                    usuario_nombre=u_nom,
                    valor_nuevo={
                        "origen": res.get("fondo_origen"),
                        "destino": res.get("fondo_destino"),
                        "monto": res.get("monto"),
                        "saldo_origen_anterior": res.get("saldo_origen_anterior"),
                        "saldo_origen_posterior": res.get("saldo_origen_posterior"),
                        "saldo_destino_anterior": res.get("saldo_destino_anterior"),
                        "saldo_destino_posterior": res.get("saldo_destino_posterior"),
                        "referencia": res.get("referencia"),
                        "motivo": req.motivo,
                    },
                    auto_commit=False,
                )
            await db.commit()
            return res
        except HTTPException:
            await db.rollback()
            raise
        except IntegrityError:
            await db.rollback()
            raise HTTPException(status_code=409, detail="Asignación duplicada o conflicto de concurrencia.")
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Error asignando fondos: {e}")


@router.post("/aporte-capital")
async def post_aporte_capital_externo(
    req: AporteCapitalRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
) -> Dict[str, Any]:
    async with _FONDOS_LOCK:
        try:
            u_nom = _nombre_usuario(current_user)
            res = await FondosService.registrar_aporte_capital_externo(
                db=db,
                codigo_fondo=req.codigo_fondo,
                monto=req.monto,
                motivo=req.motivo,
                usuario=u_nom,
                referencia=req.referencia or "",
                sesion_id=req.sesion_id,
                fecha_str=req.fecha,
                hora_str=req.hora,
                idempotency_key=req.idempotency_key,
            )
            if not res.get("repetido"):
                await log_audit(
                    db=db,
                    modulo="FONDOS",
                    accion="APORTE_CAPITAL_EXTERNO",
                    entidad_id=res.get("movimiento_id"),
                    usuario_id=current_user.id,
                    usuario_nombre=u_nom,
                    valor_nuevo={
                        "fondo": res.get("fondo_codigo"),
                        "monto": res.get("monto"),
                        "saldo_anterior": res.get("saldo_anterior"),
                        "saldo_posterior": res.get("saldo_posterior"),
                        "motivo": req.motivo,
                    },
                    auto_commit=False,
                )
            await db.commit()
            return res
        except HTTPException:
            await db.rollback()
            raise
        except IntegrityError:
            await db.rollback()
            raise HTTPException(status_code=409, detail="Aporte duplicado o conflicto de concurrencia.")
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Error registrando aporte de capital: {e}")


@router.post("/liquidar-dueno")
async def post_liquidar_dueno(
    req: LiquidacionDuenoRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
) -> Dict[str, Any]:
    async with _FONDOS_LOCK:
        try:
            u_nom = _nombre_usuario(current_user)
            res = await FondosService.liquidar_al_dueno(
                db=db,
                origen_fondo=req.origen_fondo,
                monto=req.monto,
                concepto=req.concepto,
                destinatario=req.destinatario or "Dueño",
                motivo=req.motivo or "",
                referencia=req.referencia or "",
                usuario=u_nom,
                autorizado_por=u_nom,
                sesion_id=req.sesion_id,
                terminal=req.terminal or "CAJA-01",
                fecha_str=req.fecha,
                hora_str=req.hora,
                idempotency_key=req.idempotency_key,
            )
            if not res.get("repetido"):
                await log_audit(
                    db=db,
                    modulo="FONDOS",
                    accion="LIQUIDACION_DUENO",
                    entidad_id=res.get("movimiento_id"),
                    usuario_id=current_user.id,
                    usuario_nombre=u_nom,
                    valor_nuevo={
                        "origen_fondo": res.get("origen_fondo"),
                        "destinatario": res.get("destinatario"),
                        "monto": res.get("monto"),
                        "saldo_anterior": res.get("saldo_anterior"),
                        "saldo_posterior": res.get("saldo_posterior"),
                        "referencia": res.get("referencia"),
                        "concepto": req.concepto,
                    },
                    auto_commit=False,
                )
            await db.commit()
            return res
        except HTTPException:
            await db.rollback()
            raise
        except IntegrityError:
            await db.rollback()
            raise HTTPException(status_code=409, detail="Liquidación duplicada o conflicto de concurrencia.")
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Error registrando liquidación al dueño: {e}")


@router.get("/conciliacion")
async def get_conciliacion_fondos(
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
) -> Dict[str, Any]:
    return await FondosService.auditar_conciliacion_fondos(db)


@router.post("/conciliacion/corregir")
async def post_corregir_conciliacion_fondos(
    req: AjusteConciliacionRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
) -> Dict[str, Any]:
    async with _FONDOS_LOCK:
        try:
            u_nom = _nombre_usuario(current_user)
            res = await FondosService.aplicar_ajuste_conciliacion(
                db=db,
                codigo_fondo=req.codigo_fondo,
                direccion=req.direccion,
                monto=req.monto,
                motivo=req.motivo,
                evidencia_referencia=req.evidencia_referencia,
                usuario=u_nom,
                autorizado_por=u_nom,
                idempotency_key=req.idempotency_key,
            )
            if not res.get("repetido"):
                await log_audit(
                    db=db,
                    modulo="FONDOS",
                    accion="CONCILIACION_FONDOS",
                    entidad_id=res.get("movimiento_id"),
                    usuario_id=current_user.id,
                    usuario_nombre=u_nom,
                    valor_anterior={"saldo_anterior": res.get("saldo_anterior")},
                    valor_nuevo={
                        "fondo": res.get("fondo_codigo"),
                        "direccion": res.get("direccion"),
                        "monto": res.get("monto"),
                        "saldo_posterior": res.get("saldo_posterior"),
                        "evidencia": req.evidencia_referencia,
                        "backup_path": res.get("backup_path"),
                        "motivo": req.motivo,
                    },
                    auto_commit=False,
                )
            await db.commit()
            return res
        except HTTPException:
            await db.rollback()
            raise
        except IntegrityError:
            await db.rollback()
            raise HTTPException(status_code=409, detail="Ajuste de conciliación duplicado.")
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Error aplicando corrección de conciliación: {e}")


@router.post("/cuentas-bancarias")
async def post_crear_cuenta_bancaria(
    req: CuentaBancariaCreateRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
) -> Dict[str, Any]:
    nom = (req.nombre or "").strip()
    if len(nom) < 2:
        raise HTTPException(status_code=400, detail="El nombre de la cuenta bancaria es obligatorio.")
    slug = re.sub(r"[^A-Z0-9]+", "_", nom.upper()).strip("_")[:24] or "CUENTA"
    codigo = f"BANCO_{slug}"

    async with _FONDOS_LOCK:
        await FondosService.asegurar_fondos_base(db)
        res_ex = await db.execute(select(FondoFinanciero).where(FondoFinanciero.codigo == codigo))
        if res_ex.scalars().first():
            raise HTTPException(status_code=400, detail=f"Ya existe una cuenta bancaria con código {codigo}.")

        saldo_ini = max(0.0, round(float(req.saldo_inicial or 0.0), 2))
        cuenta = FondoFinanciero(
            codigo=codigo,
            nombre=nom,
            tipo_fondo="BANCO",
            saldo_actual=0.0,
            numero_cuenta=(req.numero_cuenta or "").strip() or None,
            entidad_bancaria=(req.entidad_bancaria or "").strip() or None,
            es_principal=False,
            activo=True,
            descripcion=(req.descripcion or "").strip() or f"Cuenta bancaria {nom}",
        )
        db.add(cuenta)
        await db.flush()

        u_nom = _nombre_usuario(current_user)
        if saldo_ini > 0:
            if req.fondo_origen and str(req.fondo_origen).strip():
                await FondosService.asignar_fondos(
                    db=db,
                    fondo_origen=req.fondo_origen,
                    fondo_destino=codigo,
                    monto=saldo_ini,
                    concepto=f"Apertura cuenta bancaria {nom}",
                    motivo=f"Fondeo inicial de cuenta bancaria {nom}",
                    usuario=u_nom,
                    referencia=f"INI-{codigo}",
                )
            else:
                await FondosService.registrar_aporte_capital_externo(
                    db=db,
                    codigo_fondo=codigo,
                    monto=saldo_ini,
                    motivo=f"Saldo inicial externo cuenta bancaria {nom}",
                    usuario=u_nom,
                    referencia=f"INI-{codigo}",
                )
        await log_audit(
            db=db,
            modulo="FONDOS",
            accion="CREAR_CUENTA_BANCO",
            entidad_id=cuenta.id,
            usuario_id=current_user.id,
            usuario_nombre=u_nom,
            valor_nuevo={"codigo": codigo, "nombre": nom, "saldo_inicial": saldo_ini},
            auto_commit=False,
        )
        await db.commit()
        return {
            "ok": True,
            "id": cuenta.id,
            "codigo": codigo,
            "nombre": nom,
            "saldo_actual": saldo_ini,
            "saldos": await FondosService.obtener_resumen_fondos(db),
        }


@router.post("/movimientos/{movimiento_id}/revertir")
async def post_revertir_movimiento_fondo(
    movimiento_id: int,
    req: ReversoFondoRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    current_user: Usuario = Depends(require_admin),
) -> Dict[str, Any]:
    async with _FONDOS_LOCK:
        try:
            u_nom = _nombre_usuario(current_user)
            res = await FondosService.revertir_movimiento_fondo(
                db=db,
                movimiento_id=movimiento_id,
                motivo=req.motivo,
                usuario=u_nom,
                autorizado_por=u_nom,
                idempotency_key=req.idempotency_key,
            )
            await log_audit(
                db=db,
                modulo="FONDOS",
                accion="REVERSO",
                entidad_id=res.get("reverso_id"),
                usuario_id=current_user.id,
                usuario_nombre=u_nom,
                valor_nuevo={
                    "movimiento_original_id": movimiento_id,
                    "reverso_id": res.get("reverso_id"),
                    "fondo": res.get("fondo_codigo"),
                    "monto_restituido": res.get("monto_restituido"),
                    "motivo": req.motivo,
                },
                auto_commit=False,
            )
            await db.commit()
            return res
        except HTTPException:
            await db.rollback()
            raise
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Error revirtiendo movimiento de fondo: {e}")
