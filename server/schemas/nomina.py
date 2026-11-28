from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime

class ComisionResponse(BaseModel):
    id: int
    usuario_id: int
    venta_id: int
    servicio_id: Optional[int] = None
    producto_id: Optional[int] = None
    valor_servicio: float
    utilidad: float
    porcentaje: float
    monto_comision: float
    estado: str
    created_at: datetime

    class Config:
        from_attributes = True

class AsistenciaCreate(BaseModel):
    usuario_id: int
    fecha: str
    estado: str

class AsistenciaResponse(BaseModel):
    id: int
    usuario_id: int
    fecha: datetime
    estado: str
    registrado_por: int
    salario_generado: float

    class Config:
        from_attributes = True

class LiquidacionCreate(BaseModel):
    usuario_id: int
    usuario_nombre: Optional[str] = None
    periodo_inicio: Optional[datetime] = None
    periodo_fin: Optional[datetime] = None
    observaciones: Optional[str] = None
    metodo_pago: Optional[str] = "Efectivo"
    origen_fondo: Optional[str] = None
    estado_pago: Optional[str] = "Liquidado"  # Liquidado / Pendiente (Pendiente no descuenta ningún fondo)
    excepcion_saldo_negativo: bool = False
    motivo_excepcion: Optional[str] = None
    tipo_operacion: Optional[str] = "LIQUIDACION_TOTAL"
    monto_personalizado: Optional[float] = None
    salario_pagado: Optional[float] = None
    comisiones_pagadas: Optional[float] = None
    fecha_movimiento: Optional[str] = None
    hora_movimiento: Optional[str] = None
    codigo_pago: Optional[str] = None
    comprobante: Optional[str] = None
    sesion_caja_id: Optional[int] = None
    idempotency_key: Optional[str] = None

class LiquidacionResponse(BaseModel):
    id: int
    usuario_id: int
    periodo_inicio: datetime
    periodo_fin: datetime
    total_servicios_vendidos: float
    total_comisiones: float
    total_salario_fijo: float
    total_liquidado: float
    metodo_pago: Optional[str] = "Efectivo"
    origen_fondo: Optional[str] = None
    estado_pago: Optional[str] = "Liquidado"  # Liquidado / Pendiente (Pendiente no descuenta ningún fondo)
    excepcion_saldo_negativo: bool = False
    motivo_excepcion: Optional[str] = None
    tipo_operacion: Optional[str] = "LIQUIDACION_TOTAL"
    codigo_pago: Optional[str] = None
    fecha_movimiento: Optional[str] = None
    cuenta_afectada: Optional[str] = None
    origen_fondo: Optional[str] = None
    autorizado_por: Optional[str] = None
    gasto_id: Optional[int] = None
    movimiento_financiero_id: Optional[int] = None
    estado: str
    observaciones: Optional[str] = None
    created_at: datetime
    nombre_persona: Optional[str] = None
    monto: Optional[float] = None
    fecha: Optional[str] = None
    mes_anio: Optional[str] = None
    repetido: Optional[bool] = False

    class Config:
        from_attributes = True
