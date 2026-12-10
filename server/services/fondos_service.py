import asyncio
import os
import json
import shutil
import uuid
from datetime import datetime
from typing import Optional, Dict, Any, List, Tuple
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import func, or_

from ..models.caja import FondoFinanciero, MovimientoFondo, MovimientoFinanciero, MovimientoCaja, SesionCaja


FONDO_CAJA = "CAJA_FISICA"
FONDO_GANANCIAS = "FONDO_GANANCIAS"
FONDO_BANCO = "BANCO_TRANSFERENCIA"

FONDOS_BASE_DEF = (
    (FONDO_CAJA, "Caja física", "CAJA_FISICA", "Dinero en efectivo en la caja registradora para cambio y pagos en efectivo."),
    (FONDO_GANANCIAS, "Fondo de ganancias operativas", "FONDO_GANANCIAS", "Dinero separado expresamente por el administrador para pagos de nómina, proveedores y compromisos."),
    (FONDO_BANCO, "Banco / transferencia", "BANCO", "Dinero disponible en cuenta bancaria principal y medios digitales (Nequi, Daviplata, Transferencia)."),
)

# Tipos de MovimientoFinanciero que representan SALIDA real de un fondo
TIPOS_SALIDA_FONDO = {
    "GASTO_PAGADO",
    "PAGO_PROVEEDOR",
    "EGRESO_PROVEEDOR",
    "PAGO_NOMINA",
    "COMPRA_INVENTARIO",
    "RETIRO_CAJA",
    "DEVOLUCION_VENTA",
    "TRANSFERENCIA_INTERNA",
    "TRASLADO_SALIDA",
    "ASIGNACION_SALIDA",
    "LIQUIDACION_DUENO",
    "AJUSTE_CONCILIACION_SALIDA",
}

# Tipos de MovimientoFinanciero que representan ENTRADA real a un fondo
TIPOS_ENTRADA_FONDO = {
    "APERTURA_CAJA",
    "VENTA_EFECTIVO",
    "VENTA_TRANSFERENCIA",
    "ABONO_EFECTIVO",
    "ABONO_TRANSFERENCIA",
    "CONSIGNACION_BANCO",
    "INGRESO_TRANSFERENCIA_INTERNA",
    "INGRESO_EXTRAORDINARIO",
    "REVERSO_PAGO_PROVEEDOR",
    "REVERSO_PAGO",
    "REVERSO_LIQUIDACION_DUENO",
    "TRASLADO_ENTRADA",
    "ASIGNACION_ENTRADA",
    "ASIGNACION_FONDO",
    "APORTE_CAPITAL_EXTERNO",
    "AJUSTE_CONCILIACION_ENTRADA",
}


class FondosService:
    """
    Motor centralizado para la gestión de las tres fuentes independientes de dinero en VmPOS:
      1. CAJA_FISICA (Caja física)
      2. FONDO_GANANCIAS (Fondo de ganancias operativas)
      3. BANCO_TRANSFERENCIA y cuentas bancarias adicionales (tipo_fondo='BANCO')
    """

    @staticmethod
    def normalizar_origen_fondo(
        origen_fondo: Optional[str] = None,
        metodo_pago: Optional[str] = None,
    ) -> Tuple[str, str]:
        """
        Normaliza (origen_fondo, metodo_pago) -> (codigo_fondo_canonico, metodo_pago_canonico).
        Si `origen_fondo` es una cuenta bancaria personalizada (ej. 'BANCO_NEQUI'), la conserva.
        """
        of_raw = (origen_fondo or "").strip()
        of_low = of_raw.lower()
        mp_raw = (metodo_pago or "").strip()
        mp_low = mp_raw.lower()

        # 1. Prioridad explícita a origen_fondo si fue proporcionado
        if of_low:
            if of_low in ("caja_fisica", "caja fisica", "caja física", "caja", "efectivo", "gaveta"):
                return FONDO_CAJA, "Efectivo"
            if of_low in (
                "fondo_ganancias",
                "fondo ganancias",
                "fondo_operativo",
                "fondo operativo",
                "fondo de ganancias operativas",
                "ganancias operativas",
                "ganancias",
            ):
                return FONDO_GANANCIAS, "Fondo Operativo"
            if of_low in ("banco_transferencia", "banco", "transferencia", "banco / transferencia", "banco/transferencia"):
                return FONDO_BANCO, "Transferencia"
            if of_raw.upper().startswith("BANCO_"):
                return of_raw.upper(), "Transferencia"
            if of_low in ("otra_cuenta", "otra cuenta"):
                return FONDO_GANANCIAS, "Fondo Operativo"

        # 2. Fallback por compatibilidad hacia atrás con metodo_pago
        if mp_low in ("fondo operativo", "fondo_ganancias", "fondo de ganancias operativas", "ganancias operativas"):
            return FONDO_GANANCIAS, "Fondo Operativo"
        if mp_low in ("transferencia", "nequi", "daviplata", "bancolombia", "banco", "qr", "transferencia bancaria"):
            return FONDO_BANCO, "Transferencia"
        if mp_low in ("otra cuenta", "otro", "otra"):
            return FONDO_GANANCIAS, "Fondo Operativo"
        return FONDO_CAJA, "Efectivo"

    @staticmethod
    def es_codigo_banco(codigo_fondo: str) -> bool:
        c = str(codigo_fondo or "").strip().upper()
        return c == FONDO_BANCO or c.startswith("BANCO_")

    @staticmethod
    async def asegurar_fondos_base(db: AsyncSession) -> Dict[str, FondoFinanciero]:
        """Garantiza la existencia idempotente de los 3 fondos base sin alterar saldos existentes."""
        res = await db.execute(select(FondoFinanciero))
        existentes = {f.codigo: f for f in res.scalars().all()}

        creados = False
        for codigo, nombre, tipo_f, desc in FONDOS_BASE_DEF:
            if codigo not in existentes:
                f = FondoFinanciero(
                    codigo=codigo,
                    nombre=nombre,
                    tipo_fondo=tipo_f,
                    saldo_actual=0.0,
                    es_principal=True,
                    activo=True,
                    descripcion=desc,
                )
                db.add(f)
                existentes[codigo] = f
                creados = True

        if creados:
            await db.flush()
        return existentes

    @staticmethod
    async def obtener_fondo(db: AsyncSession, codigo_fondo: str, for_update: bool = False) -> FondoFinanciero:
        await FondosService.asegurar_fondos_base(db)
        cod = str(codigo_fondo or FONDO_CAJA).strip().upper()
        q = select(FondoFinanciero).where(FondoFinanciero.codigo == cod)
        if for_update:
            q = q.with_for_update()
        res = await db.execute(q)
        fondo = res.scalars().first()
        if not fondo:
            raise HTTPException(status_code=404, detail=f"El fondo financiero '{cod}' no existe.")
        if not fondo.activo:
            raise HTTPException(status_code=400, detail=f"El fondo financiero '{fondo.nombre}' está inactivo.")
        return fondo

    @staticmethod
    async def sincronizar_saldo_caja_con_sesion(db: AsyncSession) -> float:
        """
        Mantiene el saldo de CAJA_FISICA 100% coherente con la sesión de caja activa (arqueo vivo).
        Si NO hay sesión abierta, conserva el saldo persistido (ej. dinero reservado para cambio del último cierre).
        """
        fondo_caja = await FondosService.obtener_fondo(db, FONDO_CAJA)
        res_s = await db.execute(
            select(SesionCaja)
            .where(SesionCaja.estado == "Abierta")
            .order_by(SesionCaja.id.desc())
            .limit(1)
        )
        activa = res_s.scalars().first()
        if activa:
            from .caja_service import CajaService
            arqueo = await CajaService.calcular_arqueo_sesion(db, activa.id)
            saldo_vivo = round(float(arqueo.get("efectivo_esperado", 0.0) or 0.0), 2)
            if abs(float(fondo_caja.saldo_actual or 0.0) - saldo_vivo) > 0.005:
                fondo_caja.saldo_actual = saldo_vivo
                await db.flush()
            return saldo_vivo
        return round(float(fondo_caja.saldo_actual or 0.0), 2)

    @staticmethod
    async def obtener_saldo_disponible(db: AsyncSession, codigo_fondo: str) -> float:
        cod = str(codigo_fondo or FONDO_CAJA).strip().upper()
        if cod == FONDO_CAJA:
            return await FondosService.sincronizar_saldo_caja_con_sesion(db)
        fondo = await FondosService.obtener_fondo(db, cod)
        return round(float(fondo.saldo_actual or 0.0), 2)

    @staticmethod
    async def obtener_ultima_base_cambio(db: AsyncSession) -> Dict[str, Any]:
        """Devuelve el valor reservado para cambio del último cierre de caja registrado."""
        res = await db.execute(
            select(SesionCaja)
            .where(SesionCaja.estado == "Cerrada")
            .order_by(SesionCaja.id.desc())
            .limit(1)
        )
        ultima = res.scalars().first()
        if not ultima:
            saldo_caja = await FondosService.obtener_saldo_disponible(db, FONDO_CAJA)
            return {
                "tiene_cierre_previo": False,
                "sesion_anterior_id": None,
                "monto_reservado_cambio": max(0.0, saldo_caja),
                "fecha_cierre": None,
            }
        # Si el cierre registró explícitamente monto_reservado_cambio, usarlo; si no, compatibilidad con cierres legacy
        res_val = getattr(ultima, "monto_reservado_cambio", None)
        if res_val is not None and (
            float(res_val or 0.0) > 0
            or float(getattr(ultima, "monto_trasladado_fondo", 0.0) or 0.0) > 0
            or float(getattr(ultima, "monto_retirado_cierre", 0.0) or 0.0) > 0
        ):
            base_sugerida = max(0.0, round(float(res_val or 0.0), 2))
        else:
            base_sugerida = max(0.0, round(float(ultima.monto_real_contado or 0.0), 2))
        return {
            "tiene_cierre_previo": True,
            "sesion_anterior_id": ultima.id,
            "monto_reservado_cambio": base_sugerida,
            "fecha_cierre": ultima.fecha_cierre,
            "hora_cierre": ultima.hora_cierre,
            "usuario_cierre": ultima.usuario_cierre,
        }

    @staticmethod
    async def obtener_resumen_fondos(db: AsyncSession) -> Dict[str, Any]:
        """Retorna el estado financiero en tiempo real de las 3 fuentes independientes y cuentas bancarias."""
        await FondosService.asegurar_fondos_base(db)
        saldo_caja = await FondosService.sincronizar_saldo_caja_con_sesion(db)

        res = await db.execute(
            select(FondoFinanciero)
            .where(FondoFinanciero.activo == True)  # noqa: E712
            .order_by(FondoFinanciero.id.asc())
        )
        fondos = res.scalars().all()

        saldo_ganancias = 0.0
        saldo_banco_principal = 0.0
        saldo_bancos_total = 0.0
        cuentas_bancarias: List[Dict[str, Any]] = []
        fondos_lista: List[Dict[str, Any]] = []

        for f in fondos:
            s_val = saldo_caja if f.codigo == FONDO_CAJA else round(float(f.saldo_actual or 0.0), 2)
            item = {
                "id": f.id,
                "codigo": f.codigo,
                "nombre": f.nombre,
                "tipo_fondo": f.tipo_fondo,
                "saldo_actual": s_val,
                "numero_cuenta": f.numero_cuenta or "",
                "entidad_bancaria": f.entidad_bancaria or "",
                "es_principal": bool(f.es_principal),
                "descripcion": f.descripcion or "",
            }
            fondos_lista.append(item)
            if f.codigo == FONDO_GANANCIAS:
                saldo_ganancias = s_val
            elif f.tipo_fondo == "BANCO":
                saldo_bancos_total = round(saldo_bancos_total + s_val, 2)
                if f.codigo == FONDO_BANCO:
                    saldo_banco_principal = s_val
                cuentas_bancarias.append(item)

        total_disponible = round(saldo_caja + saldo_ganancias + saldo_bancos_total, 2)
        ultima_base = await FondosService.obtener_ultima_base_cambio(db)

        return {
            "caja_fisica": saldo_caja,
            "fondo_ganancias_operativas": saldo_ganancias,
            "fondo_ganancias": saldo_ganancias,
            "banco_principal": saldo_banco_principal,
            "banco_disponible": saldo_bancos_total,
            "total_fondos_disponibles": total_disponible,
            "cuentas_bancarias": cuentas_bancarias,
            "fondos": fondos_lista,
            "ultima_base_cambio": ultima_base,
            "nota_contable": "Fondos disponibles representan liquidez real por fuente; NO equivalen a la utilidad neta contable.",
        }

    @staticmethod
    async def validar_saldo_suficiente(
        db: AsyncSession,
        codigo_fondo: str,
        monto: float,
        excepcion_saldo_negativo: bool = False,
        es_admin: bool = False,
        autorizado_por: Optional[str] = None,
        motivo_excepcion: Optional[str] = None,
    ) -> Tuple[FondoFinanciero, float, Optional[str]]:
        """
        Valida que el fondo tenga saldo suficiente para un desembolso o traslado.
        Regla estricta: NO permite saldos negativos silenciosos.
        Si se solicita excepción administrativa, exige rol admin y motivo >= 5 caracteres.
        """
        monto_flt = round(float(monto or 0.0), 2)
        if monto_flt <= 0:
            raise HTTPException(status_code=400, detail="El valor del desembolso debe ser mayor a cero.")

        fondo = await FondosService.obtener_fondo(db, codigo_fondo, for_update=True)
        saldo_disp = await FondosService.obtener_saldo_disponible(db, fondo.codigo)

        if saldo_disp + 0.005 >= monto_flt:
            return fondo, saldo_disp, None

        # Saldo insuficiente
        if excepcion_saldo_negativo:
            if not es_admin:
                raise HTTPException(
                    status_code=403,
                    detail="Solo un Administrador puede autorizar una excepción por saldo insuficiente.",
                )
            mot_clean = (motivo_excepcion or "").strip()
            if len(mot_clean) < 5:
                raise HTTPException(
                    status_code=400,
                    detail="La excepción administrativa por saldo insuficiente requiere un motivo detallado (mínimo 5 caracteres).",
                )
            return fondo, saldo_disp, (autorizado_por or "Administrador")

        raise HTTPException(
            status_code=400,
            detail=(
                f"Saldo insuficiente en {fondo.nombre}. "
                f"Disponible: ${saldo_disp:,.0f} COP | Requerido: ${monto_flt:,.0f} COP. "
                f"Seleccione otra fuente de dinero o traslade fondos primero."
            ),
        )

    @staticmethod
    async def registrar_movimiento_fondo(
        db: AsyncSession,
        codigo_fondo: str,
        direccion: str,
        monto: float,
        tipo_movimiento: str,
        concepto: str,
        modulo_origen: str,
        usuario: str = "Administrador",
        referencia_documento: str = "",
        entidad_origen_id: str = "",
        motivo: str = "",
        fondo_destino_codigo: Optional[str] = None,
        autorizado_por: Optional[str] = None,
        reverso_de_id: Optional[int] = None,
        fecha_str: Optional[str] = None,
        hora_str: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        validar_saldo: bool = False,
        excepcion_saldo_negativo: bool = False,
        es_admin: bool = False,
        motivo_excepcion: Optional[str] = None,
        actualizar_saldo_caja_directo: bool = True,
    ) -> MovimientoFondo:
        """
        Registra un movimiento inmutable y auditable en `movimientos_fondos` actualizando el saldo
        del fondo correspondiente con saldo_anterior y saldo_posterior exactos.
        """
        if idempotency_key:
            res_ex = await db.execute(
                select(MovimientoFondo).where(MovimientoFondo.idempotency_key == idempotency_key)
            )
            existente = res_ex.scalars().first()
            if existente:
                return existente

        dir_norm = str(direccion or "SALIDA").strip().upper()
        if dir_norm not in ("ENTRADA", "SALIDA"):
            raise ValueError("La dirección del movimiento de fondo debe ser ENTRADA o SALIDA.")

        monto_flt = round(abs(float(monto or 0.0)), 2)
        if monto_flt <= 0 and tipo_movimiento != "APERTURA_CAJA":
            raise HTTPException(status_code=400, detail="El valor del movimiento debe ser mayor a cero.")

        cod = str(codigo_fondo or FONDO_CAJA).strip().upper()
        if dir_norm == "SALIDA" and validar_saldo:
            fondo, saldo_ant, aut_exc = await FondosService.validar_saldo_suficiente(
                db=db,
                codigo_fondo=cod,
                monto=monto_flt,
                excepcion_saldo_negativo=excepcion_saldo_negativo,
                es_admin=es_admin,
                autorizado_por=autorizado_por or usuario,
                motivo_excepcion=motivo_excepcion or motivo,
            )
            if aut_exc and not autorizado_por:
                autorizado_por = aut_exc
        else:
            fondo = await FondosService.obtener_fondo(db, cod, for_update=True)
            saldo_ant = await FondosService.obtener_saldo_disponible(db, fondo.codigo)

        if dir_norm == "ENTRADA":
            saldo_post = round(saldo_ant + monto_flt, 2)
        else:
            saldo_post = round(saldo_ant - monto_flt, 2)

        if fondo.codigo != FONDO_CAJA or actualizar_saldo_caja_directo:
            fondo.saldo_actual = saldo_post

        ahora = datetime.now()
        f_str = (fecha_str or "").strip()[:10] or ahora.strftime("%Y-%m-%d")
        h_str = (hora_str or "").strip()[:8] or ahora.strftime("%H:%M:%S")
        f_reg = ahora.strftime("%Y-%m-%d %H:%M:%S")
        cod_mov = f"MFND-{ahora.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"

        mov = MovimientoFondo(
            codigo_movimiento=cod_mov,
            fecha=f_str,
            hora=h_str,
            fecha_registro=f_reg,
            tipo_movimiento=str(tipo_movimiento),
            fondo_id=fondo.id,
            fondo_codigo=fondo.codigo,
            fondo_destino_codigo=str(fondo_destino_codigo).upper() if fondo_destino_codigo else None,
            direccion=dir_norm,
            monto=monto_flt,
            saldo_anterior=saldo_ant,
            saldo_posterior=saldo_post,
            concepto=str(concepto),
            motivo=str(motivo or motivo_excepcion or ""),
            referencia_documento=str(referencia_documento or cod_mov),
            modulo_origen=str(modulo_origen or "FONDOS").upper(),
            entidad_origen_id=str(entidad_origen_id or ""),
            usuario=str(usuario or "Administrador"),
            autorizado_por=str(autorizado_por) if autorizado_por else None,
            estado="Aplicado",
            reverso_de_id=reverso_de_id,
            estado_sincronizacion="SINCRONIZADO",
            idempotency_key=idempotency_key,
        )
        db.add(mov)
        await db.flush()
        return mov

    @staticmethod
    async def _mover_entre_fondos(
        db: AsyncSession,
        fondo_origen: str,
        fondo_destino: str,
        monto: float,
        tipo_operacion: str = "TRASLADO",
        usuario: str = "Administrador",
        concepto: str = "Traslado entre fondos",
        motivo: str = "",
        referencia: str = "",
        sesion_id: Optional[int] = None,
        terminal: str = "CAJA-01",
        fecha_str: Optional[str] = None,
        hora_str: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Motor atómico unificado para TRASLADO y ASIGNACION entre dos fondos independientes.
        Garantiza que todo valor acreditado en el destino se descuenta obligatoriamente del origen:
        el dinero total disponible del negocio NUNCA aumenta ni se duplica.
        """
        es_asignacion = (str(tipo_operacion or "TRASLADO").strip().upper() == "ASIGNACION")
        tipo_mov_out = "ASIGNACION_SALIDA" if es_asignacion else "TRASLADO_SALIDA"
        tipo_mov_in = "ASIGNACION_ENTRADA" if es_asignacion else "TRASLADO_ENTRADA"
        pref_ref = "ASIG-FND" if es_asignacion else "TR-FND"
        cat_mf = "Asignación entre Fondos" if es_asignacion else "Transferencia Interna"
        etq_op = "asignación" if es_asignacion else "traslado"

        if not fondo_origen or not str(fondo_origen).strip():
            raise HTTPException(
                status_code=400,
                detail="Debe seleccionar una cuenta de origen con saldo disponible. No se puede crear dinero sin origen financiero.",
            )
        if not fondo_destino or not str(fondo_destino).strip():
            raise HTTPException(
                status_code=400,
                detail="Debe seleccionar una cuenta de destino válida.",
            )

        orig_cod, _ = FondosService.normalizar_origen_fondo(fondo_origen)
        dest_cod, _ = FondosService.normalizar_origen_fondo(fondo_destino)
        if orig_cod == dest_cod:
            raise HTTPException(status_code=400, detail="La cuenta de origen y la cuenta de destino deben ser diferentes.")

        monto_flt = round(float(monto or 0.0), 2)
        if monto_flt <= 0:
            raise HTTPException(status_code=400, detail=f"El valor de la operación ({etq_op}) debe ser mayor a cero.")

        mot_clean = (motivo or concepto or "").strip()
        if len(mot_clean) < 3:
            raise HTTPException(status_code=400, detail=f"Debe indicar un concepto o motivo válido para el {etq_op}.")

        idem_clean = (idempotency_key or "").strip() or None
        if idem_clean:
            res_ex = await db.execute(
                select(MovimientoFondo).where(MovimientoFondo.idempotency_key == f"{idem_clean}:OUT")
            )
            ex_out = res_ex.scalars().first()
            if ex_out:
                res_in = await db.execute(
                    select(MovimientoFondo).where(MovimientoFondo.idempotency_key == f"{idem_clean}:IN")
                )
                ex_in = res_in.scalars().first()
                return {
                    "ok": True,
                    "repetido": True,
                    "tipo_operacion": "ASIGNACION" if es_asignacion else "TRASLADO",
                    "referencia": ex_out.referencia_documento,
                    "fondo_origen": orig_cod,
                    "fondo_destino": dest_cod,
                    "fondo_codigo": dest_cod,
                    "monto": float(ex_out.monto),
                    "saldo_origen_anterior": float(ex_out.saldo_anterior),
                    "saldo_origen_posterior": float(ex_out.saldo_posterior),
                    "saldo_destino_anterior": float(ex_in.saldo_anterior) if ex_in else 0.0,
                    "saldo_destino_posterior": float(ex_in.saldo_posterior) if ex_in else 0.0,
                    "saldo_anterior": float(ex_in.saldo_anterior) if ex_in else float(ex_out.saldo_anterior),
                    "saldo_posterior": float(ex_in.saldo_posterior) if ex_in else float(ex_out.saldo_posterior),
                    "salida_id": ex_out.id,
                    "entrada_id": ex_in.id if ex_in else None,
                    "movimiento_id": ex_in.id if ex_in else ex_out.id,
                    "saldos": await FondosService.obtener_resumen_fondos(db),
                }

        # Validar ambos fondos y saldo suficiente en origen (NUNCA permite saldos negativos)
        f_orig, saldo_orig_ant, _ = await FondosService.validar_saldo_suficiente(
            db=db,
            codigo_fondo=orig_cod,
            monto=monto_flt,
            excepcion_saldo_negativo=False,
        )
        f_dest = await FondosService.obtener_fondo(db, dest_cod, for_update=True)

        ahora = datetime.now()
        f_str = (fecha_str or "").strip()[:10] or ahora.strftime("%Y-%m-%d")
        h_str = (hora_str or "").strip()[:8] or ahora.strftime("%H:%M:%S")
        ref_doc = (referencia or "").strip() or f"{pref_ref}-{ahora.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
        concepto_base = (concepto or mot_clean).strip()

        from .caja_service import CajaService

        # 1. Salida del fondo origen (si es CAJA_FISICA, registra RETIRO en MovimientoCaja vía MovimientoFinanciero)
        mf_out = await CajaService.registrar_movimiento_financiero(
            db=db,
            tipo="TRANSFERENCIA_INTERNA",
            categoria=cat_mf,
            naturaleza="NEUTRO",
            origen_modulo="FONDOS",
            concepto=f"{concepto_base}: {f_orig.nombre} → {f_dest.nombre}",
            monto=monto_flt,
            metodo_pago="Efectivo" if orig_cod == FONDO_CAJA else ("Transferencia" if FondosService.es_codigo_banco(orig_cod) else "Fondo Operativo"),
            cuenta_afectada=orig_cod,
            destino_cuenta=dest_cod,
            usuario=usuario,
            referencia_origen=ref_doc,
            entidad_origen_id=ref_doc,
            sesion_id=sesion_id,
            observaciones=mot_clean,
            sincronizar_caja=(orig_cod == FONDO_CAJA),
            terminal=terminal,
            fecha_str=f_str,
            hora_str=h_str,
            idempotency_key=f"MF-{idem_clean}:OUT" if idem_clean else f"MF-{ref_doc}:OUT",
            validar_saldo=False,
            registrar_en_fondos=False,
        )
        mov_out = await FondosService.registrar_movimiento_fondo(
            db=db,
            codigo_fondo=orig_cod,
            fondo_destino_codigo=dest_cod,
            direccion="SALIDA",
            monto=monto_flt,
            tipo_movimiento=tipo_mov_out,
            concepto=f"{concepto_base} ({f_orig.nombre} → {f_dest.nombre})",
            motivo=mot_clean,
            referencia_documento=ref_doc,
            modulo_origen="FONDOS",
            entidad_origen_id=str(mf_out.id),
            usuario=usuario,
            autorizado_por=usuario,
            fecha_str=f_str,
            hora_str=h_str,
            idempotency_key=f"{idem_clean}:OUT" if idem_clean else None,
            validar_saldo=False,
            actualizar_saldo_caja_directo=True,
        )
        if orig_cod == FONDO_CAJA:
            mov_out.saldo_anterior = saldo_orig_ant
            mov_out.saldo_posterior = round(saldo_orig_ant - monto_flt, 2)
            f_orig.saldo_actual = mov_out.saldo_posterior
        mf_out.saldo_anterior = mov_out.saldo_anterior
        mf_out.saldo_posterior = mov_out.saldo_posterior

        # 2. Entrada en el fondo destino
        tipo_mf_in = "CONSIGNACION_BANCO" if FondosService.es_codigo_banco(dest_cod) else "INGRESO_TRANSFERENCIA_INTERNA"
        mf_in = await CajaService.registrar_movimiento_financiero(
            db=db,
            tipo=tipo_mf_in,
            categoria=cat_mf,
            naturaleza="NEUTRO",
            origen_modulo="FONDOS",
            concepto=f"{concepto_base}: {f_orig.nombre} → {f_dest.nombre}",
            monto=monto_flt,
            metodo_pago="Efectivo" if dest_cod == FONDO_CAJA else ("Transferencia" if FondosService.es_codigo_banco(dest_cod) else "Fondo Operativo"),
            cuenta_afectada=dest_cod,
            destino_cuenta=dest_cod,
            usuario=usuario,
            referencia_origen=ref_doc,
            entidad_origen_id=ref_doc,
            sesion_id=mf_out.sesion_caja_id or sesion_id,
            observaciones=mot_clean,
            sincronizar_caja=(dest_cod == FONDO_CAJA),
            terminal=terminal,
            fecha_str=f_str,
            hora_str=h_str,
            idempotency_key=f"MF-{idem_clean}:IN" if idem_clean else f"MF-{ref_doc}:IN",
            validar_saldo=False,
            registrar_en_fondos=False,
        )
        saldo_dest_ant = await FondosService.obtener_saldo_disponible(db, dest_cod)
        if dest_cod == FONDO_CAJA:
            saldo_dest_ant_real = round(saldo_dest_ant - monto_flt, 2)
        else:
            saldo_dest_ant_real = saldo_dest_ant

        mov_in = await FondosService.registrar_movimiento_fondo(
            db=db,
            codigo_fondo=dest_cod,
            fondo_destino_codigo=dest_cod,
            direccion="ENTRADA",
            monto=monto_flt,
            tipo_movimiento=tipo_mov_in,
            concepto=f"{concepto_base} ({f_orig.nombre} → {f_dest.nombre})",
            motivo=mot_clean,
            referencia_documento=ref_doc,
            modulo_origen="FONDOS",
            entidad_origen_id=str(mf_in.id),
            usuario=usuario,
            autorizado_por=usuario,
            fecha_str=f_str,
            hora_str=h_str,
            idempotency_key=f"{idem_clean}:IN" if idem_clean else None,
            validar_saldo=False,
            actualizar_saldo_caja_directo=(dest_cod != FONDO_CAJA),
        )
        if dest_cod == FONDO_CAJA:
            mov_in.saldo_anterior = saldo_dest_ant_real
            mov_in.saldo_posterior = round(saldo_dest_ant_real + monto_flt, 2)
            f_dest.saldo_actual = mov_in.saldo_posterior
        mf_in.saldo_anterior = mov_in.saldo_anterior
        mf_in.saldo_posterior = mov_in.saldo_posterior
        await db.flush()

        return {
            "ok": True,
            "repetido": False,
            "tipo_operacion": "ASIGNACION" if es_asignacion else "TRASLADO",
            "referencia": ref_doc,
            "fecha": f_str,
            "hora": h_str,
            "usuario": usuario,
            "fondo_origen": orig_cod,
            "fondo_origen_nombre": f_orig.nombre,
            "fondo_destino": dest_cod,
            "fondo_destino_nombre": f_dest.nombre,
            "fondo_codigo": dest_cod,
            "fondo_nombre": f_dest.nombre,
            "monto": monto_flt,
            "saldo_origen_anterior": mov_out.saldo_anterior,
            "saldo_origen_posterior": mov_out.saldo_posterior,
            "saldo_destino_anterior": mov_in.saldo_anterior,
            "saldo_destino_posterior": mov_in.saldo_posterior,
            "saldo_anterior": mov_in.saldo_anterior,
            "saldo_posterior": mov_in.saldo_posterior,
            "salida_id": mov_out.id,
            "entrada_id": mov_in.id,
            "movimiento_id": mov_in.id,
            "codigo_movimiento": mov_in.codigo_movimiento,
            "saldos": await FondosService.obtener_resumen_fondos(db),
        }

    @staticmethod
    async def trasladar_entre_fondos(
        db: AsyncSession,
        fondo_origen: str,
        fondo_destino: str,
        monto: float,
        usuario: str = "Administrador",
        concepto: str = "Traslado entre fondos",
        motivo: str = "",
        referencia: str = "",
        sesion_id: Optional[int] = None,
        terminal: str = "CAJA-01",
        fecha_str: Optional[str] = None,
        hora_str: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Traslado auditable entre dos fondos independientes (no altera liquidez total ni el P&G)."""
        return await FondosService._mover_entre_fondos(
            db=db,
            fondo_origen=fondo_origen,
            fondo_destino=fondo_destino,
            monto=monto,
            tipo_operacion="TRASLADO",
            usuario=usuario,
            concepto=concepto,
            motivo=motivo,
            referencia=referencia,
            sesion_id=sesion_id,
            terminal=terminal,
            fecha_str=fecha_str,
            hora_str=hora_str,
            idempotency_key=idempotency_key,
        )

    @staticmethod
    async def asignar_fondos(
        db: AsyncSession,
        codigo_fondo: Optional[str] = None,
        monto: float = 0.0,
        motivo: str = "",
        usuario: str = "Administrador",
        referencia: str = "",
        sesion_id: Optional[int] = None,
        fecha_str: Optional[str] = None,
        hora_str: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        fondo_origen: Optional[str] = None,
        fondo_destino: Optional[str] = None,
        concepto: str = "Asignación entre fondos",
    ) -> Dict[str, Any]:
        """
        Asignación contable de dinero entre cuentas del negocio.
        REGLA INVARIANTE: Siempre exige una cuenta de origen con saldo disponible y descuenta
        obligatoriamente el mismo valor en el origen antes de acreditarlo en el destino.
        """
        dest = (fondo_destino or codigo_fondo or "").strip()
        return await FondosService._mover_entre_fondos(
            db=db,
            fondo_origen=fondo_origen or "",
            fondo_destino=dest,
            monto=monto,
            tipo_operacion="ASIGNACION",
            usuario=usuario,
            concepto=concepto or "Asignación entre fondos",
            motivo=motivo,
            referencia=referencia,
            sesion_id=sesion_id,
            fecha_str=fecha_str,
            hora_str=hora_str,
            idempotency_key=idempotency_key,
        )

    @staticmethod
    async def registrar_aporte_capital_externo(
        db: AsyncSession,
        codigo_fondo: str,
        monto: float,
        motivo: str,
        usuario: str = "Administrador",
        referencia: str = "",
        sesion_id: Optional[int] = None,
        fecha_str: Optional[str] = None,
        hora_str: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Registra un aporte de capital externo o saldo preexistente (ej. apertura cuenta bancaria externa).
        Nunca se invoca desde el botón Asignar entre fondos; mantiene trazabilidad separada en libros.
        """
        cod, met_cod = FondosService.normalizar_origen_fondo(codigo_fondo)
        monto_flt = round(float(monto or 0.0), 2)
        if monto_flt <= 0:
            raise HTTPException(status_code=400, detail="El valor del aporte externo debe ser mayor a cero.")
        mot_clean = (motivo or "").strip()
        if len(mot_clean) < 3:
            raise HTTPException(status_code=400, detail="Debe indicar el origen o motivo del capital externo.")

        idem_clean = (idempotency_key or "").strip() or None
        if idem_clean:
            res_ex = await db.execute(select(MovimientoFondo).where(MovimientoFondo.idempotency_key == idem_clean))
            ex = res_ex.scalars().first()
            if ex:
                return {
                    "ok": True,
                    "repetido": True,
                    "movimiento_id": ex.id,
                    "fondo_codigo": ex.fondo_codigo,
                    "monto": float(ex.monto),
                    "saldo_anterior": float(ex.saldo_anterior),
                    "saldo_posterior": float(ex.saldo_posterior),
                    "saldos": await FondosService.obtener_resumen_fondos(db),
                }

        fondo = await FondosService.obtener_fondo(db, cod, for_update=True)
        ahora = datetime.now()
        f_str = (fecha_str or "").strip()[:10] or ahora.strftime("%Y-%m-%d")
        h_str = (hora_str or "").strip()[:8] or ahora.strftime("%H:%M:%S")
        ref_doc = (referencia or "").strip() or f"CAP-EXT-{ahora.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
        saldo_ant = await FondosService.obtener_saldo_disponible(db, cod)

        from .caja_service import CajaService

        mf_cap = await CajaService.registrar_movimiento_financiero(
            db=db,
            tipo="APORTE_CAPITAL_EXTERNO",
            categoria="Capital Externo",
            naturaleza="NEUTRO",
            origen_modulo="CAPITAL_EXTERNO",
            concepto=f"Aporte capital externo a {fondo.nombre}: {mot_clean}",
            monto=monto_flt,
            metodo_pago=met_cod,
            cuenta_afectada=cod,
            destino_cuenta=cod,
            usuario=usuario,
            autorizado_por=usuario,
            referencia_origen=ref_doc,
            entidad_origen_id=ref_doc,
            sesion_id=sesion_id,
            observaciones=mot_clean,
            sincronizar_caja=(cod == FONDO_CAJA),
            fecha_str=f_str,
            hora_str=h_str,
            idempotency_key=f"MF-{idem_clean}" if idem_clean else f"MF-{ref_doc}",
            validar_saldo=False,
            registrar_en_fondos=False,
        )

        mov = await FondosService.registrar_movimiento_fondo(
            db=db,
            codigo_fondo=cod,
            direccion="ENTRADA",
            monto=monto_flt,
            tipo_movimiento="APORTE_CAPITAL_EXTERNO",
            concepto=f"Aporte capital externo a {fondo.nombre}: {mot_clean}",
            motivo=mot_clean,
            referencia_documento=ref_doc,
            modulo_origen="CAPITAL_EXTERNO",
            entidad_origen_id=str(mf_cap.id),
            usuario=usuario,
            autorizado_por=usuario,
            fecha_str=f_str,
            hora_str=h_str,
            idempotency_key=idem_clean,
            validar_saldo=False,
            actualizar_saldo_caja_directo=True,
        )
        if cod == FONDO_CAJA:
            mov.saldo_anterior = saldo_ant
            mov.saldo_posterior = round(saldo_ant + monto_flt, 2)
            fondo.saldo_actual = mov.saldo_posterior
        mf_cap.saldo_anterior = mov.saldo_anterior
        mf_cap.saldo_posterior = mov.saldo_posterior
        await db.flush()

        return {
            "ok": True,
            "repetido": False,
            "tipo_operacion": "APORTE_CAPITAL_EXTERNO",
            "movimiento_id": mov.id,
            "codigo_movimiento": mov.codigo_movimiento,
            "referencia": ref_doc,
            "fondo_codigo": cod,
            "fondo_nombre": fondo.nombre,
            "monto": monto_flt,
            "saldo_anterior": mov.saldo_anterior,
            "saldo_posterior": mov.saldo_posterior,
            "saldos": await FondosService.obtener_resumen_fondos(db),
        }

    @staticmethod
    async def liquidar_al_dueno(
        db: AsyncSession,
        origen_fondo: str,
        monto: float,
        concepto: str,
        destinatario: str = "Dueño",
        motivo: str = "",
        referencia: str = "",
        usuario: str = "Administrador",
        autorizado_por: Optional[str] = None,
        sesion_id: Optional[int] = None,
        terminal: str = "CAJA-01",
        fecha_str: Optional[str] = None,
        hora_str: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Registra una entrega definitiva de dinero al dueño / propietario (LIQUIDACION_DUENO).
        - Reduce el saldo disponible de la fuente elegida (CAJA_FISICA, FONDO_GANANCIAS o BANCO)
          y reduce el total de fondos disponibles del negocio.
        - NO traslada dinero a otra cuenta interna.
        - NO se registra como gasto operativo en el P&G.
        - Queda inmutable en historial e informes contables.
        """
        orig_cod, met_cod = FondosService.normalizar_origen_fondo(origen_fondo)
        monto_flt = round(float(monto or 0.0), 2)
        if monto_flt <= 0:
            raise HTTPException(status_code=400, detail="El valor a liquidar al dueño debe ser mayor a cero.")

        mot_final = (concepto or motivo or "").strip()
        if len(mot_final) < 3:
            raise HTTPException(status_code=400, detail="Debe indicar un concepto o descripción para la liquidación.")

        dest_clean = (destinatario or "Dueño").strip() or "Dueño"
        idem_clean = (idempotency_key or "").strip() or None
        if idem_clean:
            res_ex = await db.execute(select(MovimientoFondo).where(MovimientoFondo.idempotency_key == idem_clean))
            ex = res_ex.scalars().first()
            if ex:
                return {
                    "ok": True,
                    "repetido": True,
                    "tipo_operacion": "LIQUIDACION_DUENO",
                    "movimiento_id": ex.id,
                    "codigo_movimiento": ex.codigo_movimiento,
                    "referencia": ex.referencia_documento,
                    "origen_fondo": ex.fondo_codigo,
                    "destinatario": dest_clean,
                    "monto": float(ex.monto),
                    "saldo_anterior": float(ex.saldo_anterior),
                    "saldo_posterior": float(ex.saldo_posterior),
                    "fecha": ex.fecha,
                    "hora": ex.hora,
                    "usuario": ex.usuario,
                    "autorizado_por": ex.autorizado_por or ex.usuario,
                    "saldos": await FondosService.obtener_resumen_fondos(db),
                }

        f_orig, saldo_ant, _ = await FondosService.validar_saldo_suficiente(
            db=db,
            codigo_fondo=orig_cod,
            monto=monto_flt,
            excepcion_saldo_negativo=False,
        )

        ahora = datetime.now()
        f_str = (fecha_str or "").strip()[:10] or ahora.strftime("%Y-%m-%d")
        h_str = (hora_str or "").strip()[:8] or ahora.strftime("%H:%M:%S")
        ref_doc = (referencia or "").strip() or f"LIQ-DUENO-{ahora.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
        aut_final = (autorizado_por or usuario or "Administrador").strip()

        from .caja_service import CajaService

        mf_liq = await CajaService.registrar_movimiento_financiero(
            db=db,
            tipo="LIQUIDACION_DUENO",
            categoria="Liquidación al Dueño",
            naturaleza="NEUTRO",
            origen_modulo="FONDOS",
            concepto=f"Liquidación a {dest_clean} desde {f_orig.nombre}: {mot_final}",
            monto=monto_flt,
            metodo_pago=met_cod,
            cuenta_afectada=orig_cod,
            destino_cuenta="PROPIETARIO",
            usuario=usuario,
            autorizado_por=aut_final,
            tercero_nombre=dest_clean,
            referencia_origen=ref_doc,
            entidad_origen_id=ref_doc,
            sesion_id=sesion_id,
            observaciones=motivo or mot_final,
            sincronizar_caja=(orig_cod == FONDO_CAJA),
            terminal=terminal,
            fecha_str=f_str,
            hora_str=h_str,
            idempotency_key=f"MF-{idem_clean}" if idem_clean else f"MF-{ref_doc}",
            validar_saldo=False,
            registrar_en_fondos=False,
        )

        mov = await FondosService.registrar_movimiento_fondo(
            db=db,
            codigo_fondo=orig_cod,
            fondo_destino_codigo="PROPIETARIO",
            direccion="SALIDA",
            monto=monto_flt,
            tipo_movimiento="LIQUIDACION_DUENO",
            concepto=f"Liquidación a {dest_clean}: {mot_final}",
            motivo=motivo or mot_final,
            referencia_documento=ref_doc,
            modulo_origen="FONDOS",
            entidad_origen_id=str(mf_liq.id),
            usuario=usuario,
            autorizado_por=aut_final,
            fecha_str=f_str,
            hora_str=h_str,
            idempotency_key=idem_clean,
            validar_saldo=False,
            actualizar_saldo_caja_directo=True,
        )
        if orig_cod == FONDO_CAJA:
            mov.saldo_anterior = saldo_ant
            mov.saldo_posterior = round(saldo_ant - monto_flt, 2)
            f_orig.saldo_actual = mov.saldo_posterior
        mf_liq.saldo_anterior = mov.saldo_anterior
        mf_liq.saldo_posterior = mov.saldo_posterior
        await db.flush()

        return {
            "ok": True,
            "repetido": False,
            "tipo_operacion": "LIQUIDACION_DUENO",
            "movimiento_id": mov.id,
            "movimiento_financiero_id": mf_liq.id,
            "codigo_movimiento": mov.codigo_movimiento,
            "referencia": ref_doc,
            "origen_fondo": orig_cod,
            "origen_fondo_nombre": f_orig.nombre,
            "destinatario": dest_clean,
            "concepto": mot_final,
            "monto": monto_flt,
            "saldo_anterior": mov.saldo_anterior,
            "saldo_posterior": mov.saldo_posterior,
            "fecha": f_str,
            "hora": h_str,
            "usuario": usuario,
            "autorizado_por": aut_final,
            "saldos": await FondosService.obtener_resumen_fondos(db),
        }

    @staticmethod
    async def _aplicar_contra_asiento_unico(
        db: AsyncSession,
        orig: MovimientoFondo,
        motivo: str,
        usuario: str,
        autorizado_por: str,
        idempotency_key: Optional[str] = None,
    ) -> MovimientoFondo:
        """Aplica el contra-asiento de un MovimientoFondo único (sin borrar el registro histórico)."""
        dir_reverso = "ENTRADA" if orig.direccion == "SALIDA" else "SALIDA"
        monto_rev = round(float(orig.monto or 0.0), 2)
        cod_fondo = orig.fondo_codigo

        if dir_reverso == "SALIDA":
            await FondosService.validar_saldo_suficiente(
                db=db,
                codigo_fondo=cod_fondo,
                monto=monto_rev,
                excepcion_saldo_negativo=False,
            )

        ahora = datetime.now()
        f_str = ahora.strftime("%Y-%m-%d")
        h_str = ahora.strftime("%H:%M:%S")
        ref_rev = f"REV-{orig.codigo_movimiento}"
        saldo_ant_caja = await FondosService.obtener_saldo_disponible(db, cod_fondo) if cod_fondo == FONDO_CAJA else None
        es_liq_dueno = (orig.tipo_movimiento == "LIQUIDACION_DUENO")
        tipo_rev_mf = "REVERSO_LIQUIDACION_DUENO" if es_liq_dueno else "REVERSO_PAGO"

        if es_liq_dueno:
            from .caja_service import CajaService

            mf_rev = await CajaService.registrar_movimiento_financiero(
                db=db,
                tipo="REVERSO_LIQUIDACION_DUENO",
                categoria="Liquidación al Dueño",
                naturaleza="NEUTRO",
                origen_modulo="FONDOS",
                concepto=f"Reverso de {orig.concepto}",
                monto=monto_rev,
                metodo_pago="Efectivo" if cod_fondo == FONDO_CAJA else ("Transferencia" if FondosService.es_codigo_banco(cod_fondo) else "Fondo Operativo"),
                cuenta_afectada=cod_fondo,
                destino_cuenta=cod_fondo,
                usuario=usuario,
                autorizado_por=autorizado_por or usuario,
                referencia_origen=ref_rev,
                entidad_origen_id=str(orig.id),
                observaciones=motivo,
                sincronizar_caja=(cod_fondo == FONDO_CAJA),
                fecha_str=f_str,
                hora_str=h_str,
                idempotency_key=f"MF-REV-FND-{orig.id}",
                validar_saldo=False,
                registrar_en_fondos=False,
            )
        elif cod_fondo == FONDO_CAJA:
            from .caja_service import CajaService

            activa = await CajaService.obtener_sesion_activa(db)
            if activa:
                await CajaService.registrar_movimiento_caja(
                    db=db,
                    tipo="AJUSTE" if dir_reverso == "ENTRADA" else "RETIRO",
                    monto=monto_rev,
                    usuario=usuario,
                    referencia_id=ref_rev,
                    descripcion=f"Reverso {orig.codigo_movimiento}: {motivo}",
                    sesion_id=activa.id,
                    sincronizar_financiero=False,
                    fecha_str=f_str,
                    hora_str=h_str,
                    idempotency_key=f"MC-REV-{orig.id}",
                )

        rev = await FondosService.registrar_movimiento_fondo(
            db=db,
            codigo_fondo=cod_fondo,
            direccion=dir_reverso,
            monto=monto_rev,
            tipo_movimiento=tipo_rev_mf,
            concepto=f"Reverso de {orig.concepto}",
            motivo=motivo,
            referencia_documento=ref_rev,
            modulo_origen=orig.modulo_origen or "FONDOS",
            entidad_origen_id=str(orig.id),
            usuario=usuario,
            autorizado_por=autorizado_por or usuario,
            reverso_de_id=orig.id,
            fecha_str=f_str,
            hora_str=h_str,
            idempotency_key=idempotency_key or f"REV-MFND-{orig.id}",
            validar_saldo=False,
            actualizar_saldo_caja_directo=True,
        )
        if cod_fondo == FONDO_CAJA and saldo_ant_caja is not None:
            fondo_c = await FondosService.obtener_fondo(db, FONDO_CAJA)
            rev.saldo_anterior = saldo_ant_caja
            rev.saldo_posterior = round(
                saldo_ant_caja + monto_rev if dir_reverso == "ENTRADA" else saldo_ant_caja - monto_rev, 2
            )
            fondo_c.saldo_actual = rev.saldo_posterior
        if es_liq_dueno:
            mf_rev.saldo_anterior = rev.saldo_anterior
            mf_rev.saldo_posterior = rev.saldo_posterior

        orig.estado = "Revertido"
        await db.flush()
        return rev

    @staticmethod
    async def revertir_movimiento_fondo(
        db: AsyncSession,
        movimiento_id: int,
        motivo: str,
        usuario: str,
        autorizado_por: str,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Anula un movimiento de fondo mediante un reverso auditable e inmutable (NUNCA borra registros),
        restituyendo el saldo exacto al fondo original.
        Si el movimiento pertenece a un TRASLADO o ASIGNACIÓN entre dos fondos, revierte ambas patas
        atómicamente para jamás descuadrar la liquidez total.
        """
        mot_clean = (motivo or "").strip()
        if len(mot_clean) < 5:
            raise HTTPException(status_code=400, detail="El motivo del reverso debe tener al menos 5 caracteres.")

        res_m = await db.execute(
            select(MovimientoFondo).with_for_update().where(MovimientoFondo.id == movimiento_id)
        )
        orig = res_m.scalars().first()
        if not orig:
            raise HTTPException(status_code=404, detail=f"No existe el movimiento de fondo #{movimiento_id}.")
        if orig.estado == "Revertido":
            raise HTTPException(status_code=400, detail=f"El movimiento #{movimiento_id} ya fue revertido anteriormente.")
        if orig.tipo_movimiento in ("REVERSO_PAGO", "REVERSO_LIQUIDACION_DUENO"):
            raise HTTPException(status_code=400, detail="No se puede revertir un movimiento de reverso.")

        tipos_pareados = {"TRASLADO_SALIDA", "TRASLADO_ENTRADA", "ASIGNACION_SALIDA", "ASIGNACION_ENTRADA"}
        pareado: Optional[MovimientoFondo] = None
        if orig.tipo_movimiento in tipos_pareados and orig.referencia_documento:
            res_par = await db.execute(
                select(MovimientoFondo)
                .with_for_update()
                .where(
                    MovimientoFondo.referencia_documento == orig.referencia_documento,
                    MovimientoFondo.id != orig.id,
                    MovimientoFondo.estado == "Aplicado",
                    MovimientoFondo.tipo_movimiento.in_(tipos_pareados),
                )
                .limit(1)
            )
            pareado = res_par.scalars().first()

        # En operaciones pareadas, validar primero el fondo que recibió la entrada para no revertir a medias
        if pareado is not None:
            pata_entrada = orig if orig.direccion == "ENTRADA" else pareado
            pata_salida = pareado if orig.direccion == "ENTRADA" else orig
            rev_in = await FondosService._aplicar_contra_asiento_unico(
                db=db,
                orig=pata_entrada,
                motivo=mot_clean,
                usuario=usuario,
                autorizado_por=autorizado_por,
                idempotency_key=(f"{idempotency_key}:IN" if idempotency_key else None),
            )
            rev_out = await FondosService._aplicar_contra_asiento_unico(
                db=db,
                orig=pata_salida,
                motivo=mot_clean,
                usuario=usuario,
                autorizado_por=autorizado_por,
                idempotency_key=(f"{idempotency_key}:OUT" if idempotency_key else None),
            )
            rev_principal = rev_in if orig.id == pata_entrada.id else rev_out
            return {
                "ok": True,
                "pareado": True,
                "movimiento_original_id": orig.id,
                "movimiento_pareado_id": pareado.id,
                "reverso_id": rev_principal.id,
                "reverso_pareado_id": rev_out.id if rev_principal.id == rev_in.id else rev_in.id,
                "codigo_reverso": rev_principal.codigo_movimiento,
                "fondo_codigo": orig.fondo_codigo,
                "monto_restituido": round(float(orig.monto or 0.0), 2),
                "direccion_reverso": rev_principal.direccion,
                "saldo_anterior": rev_principal.saldo_anterior,
                "saldo_posterior": rev_principal.saldo_posterior,
                "usuario": usuario,
                "autorizado_por": autorizado_por or usuario,
                "motivo": mot_clean,
                "saldos": await FondosService.obtener_resumen_fondos(db),
            }

        rev = await FondosService._aplicar_contra_asiento_unico(
            db=db,
            orig=orig,
            motivo=mot_clean,
            usuario=usuario,
            autorizado_por=autorizado_por,
            idempotency_key=idempotency_key,
        )
        return {
            "ok": True,
            "pareado": False,
            "movimiento_original_id": orig.id,
            "reverso_id": rev.id,
            "codigo_reverso": rev.codigo_movimiento,
            "fondo_codigo": orig.fondo_codigo,
            "monto_restituido": round(float(orig.monto or 0.0), 2),
            "direccion_reverso": rev.direccion,
            "saldo_anterior": rev.saldo_anterior,
            "saldo_posterior": rev.saldo_posterior,
            "usuario": usuario,
            "autorizado_por": autorizado_por or usuario,
            "motivo": mot_clean,
            "saldos": await FondosService.obtener_resumen_fondos(db),
        }

    @staticmethod
    async def listar_movimientos(
        db: AsyncSession,
        fecha_inicio: Optional[str] = None,
        fecha_fin: Optional[str] = None,
        tipo_movimiento: Optional[str] = None,
        fondo_codigo: Optional[str] = None,
        estado: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        await FondosService.asegurar_fondos_base(db)
        res_f = await db.execute(select(FondoFinanciero))
        nombres_f = {f.codigo: f.nombre for f in res_f.scalars().all()}

        q = select(MovimientoFondo)
        if fecha_inicio:
            q = q.where(MovimientoFondo.fecha >= fecha_inicio.strip()[:10])
        if fecha_fin:
            q = q.where(MovimientoFondo.fecha <= fecha_fin.strip()[:10])
        if tipo_movimiento and tipo_movimiento.strip() not in ("Todos", "Todas", ""):
            q = q.where(MovimientoFondo.tipo_movimiento == tipo_movimiento.strip().upper())
        if fondo_codigo and fondo_codigo.strip() not in ("Todos", "Todas", ""):
            fc = fondo_codigo.strip().upper()
            q = q.where(
                or_(
                    MovimientoFondo.fondo_codigo == fc,
                    MovimientoFondo.fondo_destino_codigo == fc,
                )
            )
        if estado and estado.strip() not in ("Todos", "Todas", ""):
            q = q.where(MovimientoFondo.estado == estado.strip())

        q = q.order_by(MovimientoFondo.id.desc()).limit(max(1, min(1000, int(limit or 200))))
        res = await db.execute(q)
        salida = []
        for m in res.scalars().all():
            salida.append(
                {
                    "id": m.id,
                    "codigo_movimiento": m.codigo_movimiento,
                    "fecha": m.fecha,
                    "hora": m.hora,
                    "fecha_registro": m.fecha_registro or "",
                    "tipo_movimiento": m.tipo_movimiento,
                    "fondo_codigo": m.fondo_codigo,
                    "fondo_nombre": nombres_f.get(m.fondo_codigo, m.fondo_codigo),
                    "fondo_destino_codigo": m.fondo_destino_codigo or "",
                    "fondo_destino_nombre": nombres_f.get(m.fondo_destino_codigo, m.fondo_destino_codigo or "") if m.fondo_destino_codigo else "",
                    "direccion": m.direccion,
                    "monto": float(m.monto or 0.0),
                    "saldo_anterior": float(m.saldo_anterior or 0.0),
                    "saldo_posterior": float(m.saldo_posterior or 0.0),
                    "concepto": m.concepto,
                    "motivo": m.motivo or "",
                    "referencia_documento": m.referencia_documento or "",
                    "modulo_origen": m.modulo_origen,
                    "entidad_origen_id": m.entidad_origen_id or "",
                    "usuario": m.usuario,
                    "autorizado_por": m.autorizado_por or "",
                    "estado": m.estado or "Aplicado",
                    "reverso_de_id": m.reverso_de_id,
                    "estado_sincronizacion": m.estado_sincronizacion or "SINCRONIZADO",
                }
            )
        return salida

    @staticmethod
    async def auditar_conciliacion_fondos(db: AsyncSession) -> Dict[str, Any]:
        """
        Auditoría 100% de SOLO LECTURA sobre fondos y movimientos históricos.
        Identifica:
          1. Asignaciones históricas sin cuenta de origen (`ASIGNACION_FONDO` sin salida emparejada).
          2. Traslados o asignaciones incompletas (una pata sin su par correspondiente).
          3. Descuadres entre `fondos_financieros.saldo_actual` y la suma neta de movimientos aplicados.
          4. Cuadre global de liquidez (ventas, traslados internos, asignaciones, capital externo, liquidaciones al dueño, egresos).
        Nunca modifica ni elimina registros históricos.
        """
        resumen = await FondosService.obtener_resumen_fondos(db)
        res_f = await db.execute(select(FondoFinanciero).order_by(FondoFinanciero.id.asc()))
        fondos = res_f.scalars().all()
        res_m = await db.execute(select(MovimientoFondo).order_by(MovimientoFondo.id.asc()))
        movs = res_m.scalars().all()

        anomalias: List[Dict[str, Any]] = []
        pares_por_ref: Dict[str, List[MovimientoFondo]] = {}

        # Contadores de trazabilidad contable
        ventas_recaudadas = 0.0
        abonos_recaudados = 0.0
        traslados_internos_mov = 0.0
        asignaciones_internas_mov = 0.0
        asignaciones_legacy_sin_origen = 0.0
        capital_externo_total = 0.0
        liquidaciones_dueno_bruto = 0.0
        reversos_liq_dueno = 0.0
        egresos_operativos_fondos = 0.0

        # Saldos reconstruidos desde movimientos para FONDO_GANANCIAS y BANCO*
        neto_por_fondo: Dict[str, float] = {f.codigo: 0.0 for f in fondos}

        for m in movs:
            if (m.estado or "Aplicado") != "Aplicado":
                continue
            cod = m.fondo_codigo
            val = round(float(m.monto or 0.0), 2)
            t = str(m.tipo_movimiento or "").upper()
            dir_u = str(m.direccion or "").upper()

            if cod == FONDO_CAJA and t == "APERTURA_CAJA":
                neto_por_fondo[cod] = round(float(m.saldo_posterior if m.saldo_posterior is not None else val), 2)
            else:
                if dir_u == "ENTRADA":
                    neto_por_fondo[cod] = round(neto_por_fondo.get(cod, 0.0) + val, 2)
                else:
                    neto_por_fondo[cod] = round(neto_por_fondo.get(cod, 0.0) - val, 2)

            if t in ("VENTA_EFECTIVO", "VENTA_TRANSFERENCIA"):
                ventas_recaudadas = round(ventas_recaudadas + val, 2)
            elif t in ("ABONO_EFECTIVO", "ABONO_TRANSFERENCIA"):
                abonos_recaudados = round(abonos_recaudados + val, 2)
            elif t == "TRASLADO_SALIDA":
                traslados_internos_mov = round(traslados_internos_mov + val, 2)
                pares_por_ref.setdefault(m.referencia_documento or f"ID-{m.id}", []).append(m)
            elif t == "TRASLADO_ENTRADA":
                pares_por_ref.setdefault(m.referencia_documento or f"ID-{m.id}", []).append(m)
            elif t == "ASIGNACION_SALIDA":
                asignaciones_internas_mov = round(asignaciones_internas_mov + val, 2)
                pares_por_ref.setdefault(m.referencia_documento or f"ID-{m.id}", []).append(m)
            elif t == "ASIGNACION_ENTRADA":
                pares_por_ref.setdefault(m.referencia_documento or f"ID-{m.id}", []).append(m)
            elif t == "APORTE_CAPITAL_EXTERNO":
                capital_externo_total = round(capital_externo_total + val, 2)
            elif t == "LIQUIDACION_DUENO":
                liquidaciones_dueno_bruto = round(liquidaciones_dueno_bruto + val, 2)
            elif t == "REVERSO_LIQUIDACION_DUENO":
                reversos_liq_dueno = round(reversos_liq_dueno + val, 2)
            elif t in ("GASTO_PAGADO", "PAGO_PROVEEDOR", "EGRESO_PROVEEDOR", "PAGO_NOMINA", "COMPRA_INVENTARIO", "DEVOLUCION_VENTA", "RETIRO_CAJA"):
                egresos_operativos_fondos = round(egresos_operativos_fondos + val, 2)
            elif t == "ASIGNACION_FONDO":
                # Asignación legacy sin origen descontado: marcar para revisión administrativa
                asignaciones_legacy_sin_origen = round(asignaciones_legacy_sin_origen + val, 2)
                es_ini_banco = str(m.referencia_documento or "").startswith("INI-BANCO_")
                anomalias.append(
                    {
                        "tipo": "ASIGNACION_SIN_ORIGEN",
                        "severidad": "INFO" if es_ini_banco else "CRITICA",
                        "requiere_revision_admin": True,
                        "movimiento_id": m.id,
                        "codigo_movimiento": m.codigo_movimiento,
                        "fecha": m.fecha,
                        "hora": m.hora,
                        "fondo_codigo": m.fondo_codigo,
                        "monto": val,
                        "motivo_original": m.motivo or m.concepto,
                        "referencia": m.referencia_documento or "",
                        "descripcion": (
                            f"Asignación histórica #{m.id} de ${val:,.0f} COP en {m.fondo_codigo} sin cuenta de origen descontada."
                            if not es_ini_banco
                            else f"Saldo inicial bancario #{m.id} de ${val:,.0f} COP en {m.fondo_codigo} registrado con modelo anterior (requiere confirmar si es capital externo)."
                        ),
                    }
                )

        # Verificar integridad de traslados / asignaciones pareadas
        for ref, grupo in pares_por_ref.items():
            salidas = [x for x in grupo if str(x.direccion).upper() == "SALIDA"]
            entradas = [x for x in grupo if str(x.direccion).upper() == "ENTRADA"]
            sum_out = round(sum(float(x.monto or 0.0) for x in salidas), 2)
            sum_in = round(sum(float(x.monto or 0.0) for x in entradas), 2)
            if abs(sum_out - sum_in) > 0.01 or len(salidas) == 0 or len(entradas) == 0:
                anomalias.append(
                    {
                        "tipo": "TRASLADO_INCOMPLETO",
                        "severidad": "CRITICA",
                        "requiere_revision_admin": True,
                        "referencia": ref,
                        "movimiento_id": grupo[0].id,
                        "fondo_codigo": grupo[0].fondo_codigo,
                        "monto": round(abs(sum_in - sum_out), 2),
                        "descripcion": (
                            f"Operación '{ref}' incompleta: Salidas ${sum_out:,.0f} COP vs Entradas ${sum_in:,.0f} COP."
                        ),
                    }
                )

        # Verificar consistencia entre saldo_actual en fondos_financieros y movimientos aplicados
        comparativo_fondos: List[Dict[str, Any]] = []
        for f in fondos:
            if not f.activo:
                continue
            s_lib = round(
                resumen["caja_fisica"] if f.codigo == FONDO_CAJA else float(f.saldo_actual or 0.0),
                2,
            )
            s_mov = round(float(neto_por_fondo.get(f.codigo, 0.0)), 2)
            dif = round(s_lib - s_mov, 2)
            comparativo_fondos.append(
                {
                    "codigo": f.codigo,
                    "nombre": f.nombre,
                    "saldo_actual": s_lib,
                    "saldo_segun_movimientos": s_mov,
                    "diferencia": dif,
                    "conciliado": abs(dif) <= 0.01,
                }
            )
            if abs(dif) > 0.01:
                anomalias.append(
                    {
                        "tipo": "DESCUADRE_SALDO_LIBRO",
                        "severidad": "ALTA",
                        "requiere_revision_admin": True,
                        "fondo_codigo": f.codigo,
                        "monto": abs(dif),
                        "saldo_actual": s_lib,
                        "saldo_segun_movimientos": s_mov,
                        "diferencia": dif,
                        "descripcion": (
                            f"El saldo actual de {f.nombre} (${s_lib:,.0f}) difiere del reconstruido por movimientos "
                            f"(${s_mov:,.0f}) en ${dif:,.0f} COP."
                        ),
                    }
                )

        liquidaciones_dueno_neto = round(liquidaciones_dueno_bruto - reversos_liq_dueno, 2)
        estado_ok = (len([a for a in anomalias if a.get("severidad") in ("CRITICA", "ALTA")]) == 0)

        return {
            "ok": True,
            "estado_general": "CONCILIADO" if estado_ok else "REQUIERE_REVISION",
            "total_anomalias": len(anomalias),
            "anomalias": anomalias,
            "comparativo_fondos": comparativo_fondos,
            "saldos_actuales": resumen,
            "resumen_origenes": {
                "ventas_recaudadas": ventas_recaudadas,
                "abonos_recaudados": abonos_recaudados,
                "traslados_internos_movilizados": traslados_internos_mov,
                "asignaciones_internas_movilizadas": asignaciones_internas_mov,
                "asignaciones_legacy_sin_origen": asignaciones_legacy_sin_origen,
                "capital_externo": capital_externo_total,
                "liquidaciones_dueno_neto": liquidaciones_dueno_neto,
                "egresos_operativos_fondos": egresos_operativos_fondos,
            },
        }

    @staticmethod
    def _respaldar_bd_conciliacion() -> str:
        """Crea copia de seguridad verificable de las bases SQLite activas antes de aplicar ajustes."""
        base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        bk_dir = os.path.join(base_dir, "backups", f"conciliacion_fondos_{ts}")
        os.makedirs(bk_dir, exist_ok=True)
        from ..config import settings

        archivos_ok: List[str] = []
        url = str(settings.DATABASE_URL or "")
        rutas = []
        if url.startswith("sqlite"):
            ruta_srv = url.split("///", 1)[-1]
            if ruta_srv and os.path.isfile(ruta_srv):
                rutas.append(ruta_srv)
        db_dir = os.path.join(base_dir, "database")
        for nom in ("vmpos_server.db", "ventas.db"):
            p = os.path.join(db_dir, nom)
            if os.path.isfile(p) and p not in rutas:
                rutas.append(p)
        for r in rutas:
            dest = os.path.join(bk_dir, os.path.basename(r))
            c_src = None
            c_dst = None
            try:
                import sqlite3
                c_src = sqlite3.connect(r, timeout=10)
                c_dst = sqlite3.connect(dest, timeout=10)
                c_src.backup(c_dst)
            except Exception:
                shutil.copy2(r, dest)
            finally:
                for c_tmp in (c_dst, c_src):
                    if c_tmp is not None:
                        try:
                            c_tmp.close()
                        except Exception:
                            pass
            archivos_ok.append(os.path.basename(r))
        with open(os.path.join(bk_dir, "manifest.json"), "w", encoding="utf-8") as fp:
            json.dump({"fecha": datetime.now().isoformat(), "archivos": archivos_ok}, fp, indent=2)
        return bk_dir

    @staticmethod
    async def aplicar_ajuste_conciliacion(
        db: AsyncSession,
        codigo_fondo: str,
        direccion: str,
        monto: float,
        motivo: str,
        evidencia_referencia: str,
        usuario: str = "Administrador",
        autorizado_por: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Aplica un ajuste de conciliación auditable con respaldo automático previo,
        evidencia documental obligatoria y sin eliminar ni sobrescribir registros históricos.
        """
        cod, met_cod = FondosService.normalizar_origen_fondo(codigo_fondo)
        dir_norm = str(direccion or "").strip().upper()
        if dir_norm not in ("ENTRADA", "SALIDA"):
            raise HTTPException(status_code=400, detail="La dirección del ajuste debe ser ENTRADA o SALIDA.")
        monto_flt = round(float(monto or 0.0), 2)
        if monto_flt <= 0:
            raise HTTPException(status_code=400, detail="El valor del ajuste debe ser mayor a cero.")
        mot_clean = (motivo or "").strip()
        if len(mot_clean) < 10:
            raise HTTPException(
                status_code=400,
                detail="Todo ajuste de conciliación exige una justificación detallada (mínimo 10 caracteres).",
            )
        ev_clean = (evidencia_referencia or "").strip()
        if len(ev_clean) < 3:
            raise HTTPException(
                status_code=400,
                detail="Debe indicar el número de movimiento o evidencia documental que respalda la corrección.",
            )

        idem_clean = (idempotency_key or "").strip() or None
        if idem_clean:
            res_ex = await db.execute(select(MovimientoFondo).where(MovimientoFondo.idempotency_key == idem_clean))
            ex = res_ex.scalars().first()
            if ex:
                return {
                    "ok": True,
                    "repetido": True,
                    "movimiento_id": ex.id,
                    "codigo_movimiento": ex.codigo_movimiento,
                    "fondo_codigo": ex.fondo_codigo,
                    "monto": float(ex.monto),
                    "saldo_anterior": float(ex.saldo_anterior),
                    "saldo_posterior": float(ex.saldo_posterior),
                    "saldos": await FondosService.obtener_resumen_fondos(db),
                }

        if dir_norm == "SALIDA":
            fondo, saldo_ant, _ = await FondosService.validar_saldo_suficiente(
                db=db,
                codigo_fondo=cod,
                monto=monto_flt,
                excepcion_saldo_negativo=False,
            )
        else:
            fondo = await FondosService.obtener_fondo(db, cod, for_update=True)
            saldo_ant = await FondosService.obtener_saldo_disponible(db, cod)

        bk_dir = await asyncio.to_thread(FondosService._respaldar_bd_conciliacion)
        ahora = datetime.now()
        f_str = ahora.strftime("%Y-%m-%d")
        h_str = ahora.strftime("%H:%M:%S")
        ref_doc = f"CONC-{ahora.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
        tipo_mov = "AJUSTE_CONCILIACION_ENTRADA" if dir_norm == "ENTRADA" else "AJUSTE_CONCILIACION_SALIDA"
        aut_final = (autorizado_por or usuario or "Administrador").strip()

        from .caja_service import CajaService

        mf_aj = await CajaService.registrar_movimiento_financiero(
            db=db,
            tipo=tipo_mov,
            categoria="Conciliación Contable",
            naturaleza="NEUTRO",
            origen_modulo="RECONCILIACION",
            concepto=f"Ajuste de conciliación en {fondo.nombre} ({ev_clean}): {mot_clean}",
            monto=monto_flt if dir_norm == "ENTRADA" else -monto_flt,
            metodo_pago=met_cod,
            cuenta_afectada=cod,
            destino_cuenta=cod,
            usuario=usuario,
            autorizado_por=aut_final,
            referencia_origen=ref_doc,
            entidad_origen_id=ev_clean,
            observaciones=f"Respaldo: {bk_dir} | Evidencia: {ev_clean} | {mot_clean}",
            sincronizar_caja=(cod == FONDO_CAJA),
            fecha_str=f_str,
            hora_str=h_str,
            idempotency_key=f"MF-{idem_clean}" if idem_clean else f"MF-{ref_doc}",
            validar_saldo=False,
            registrar_en_fondos=False,
        )

        mov = await FondosService.registrar_movimiento_fondo(
            db=db,
            codigo_fondo=cod,
            direccion=dir_norm,
            monto=monto_flt,
            tipo_movimiento=tipo_mov,
            concepto=f"Ajuste conciliación ({ev_clean}): {mot_clean}",
            motivo=mot_clean,
            referencia_documento=ref_doc,
            modulo_origen="RECONCILIACION",
            entidad_origen_id=ev_clean,
            usuario=usuario,
            autorizado_por=aut_final,
            fecha_str=f_str,
            hora_str=h_str,
            idempotency_key=idem_clean,
            validar_saldo=False,
            actualizar_saldo_caja_directo=True,
        )
        if cod == FONDO_CAJA:
            mov.saldo_anterior = saldo_ant
            mov.saldo_posterior = round(saldo_ant + monto_flt if dir_norm == "ENTRADA" else saldo_ant - monto_flt, 2)
            fondo.saldo_actual = mov.saldo_posterior
        mf_aj.saldo_anterior = mov.saldo_anterior
        mf_aj.saldo_posterior = mov.saldo_posterior
        await db.flush()

        return {
            "ok": True,
            "repetido": False,
            "movimiento_id": mov.id,
            "codigo_movimiento": mov.codigo_movimiento,
            "referencia": ref_doc,
            "evidencia_referencia": ev_clean,
            "backup_path": bk_dir,
            "fondo_codigo": cod,
            "fondo_nombre": fondo.nombre,
            "direccion": dir_norm,
            "monto": monto_flt,
            "saldo_anterior": mov.saldo_anterior,
            "saldo_posterior": mov.saldo_posterior,
            "motivo": mot_clean,
            "usuario": usuario,
            "autorizado_por": aut_final,
            "saldos": await FondosService.obtener_resumen_fondos(db),
        }
