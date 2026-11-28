from sqlalchemy import Column, Integer, String, Float, Boolean, DateTime, ForeignKey
from sqlalchemy.sql import func
from ..database import Base


class FondoFinanciero(Base):
    """
    Fuentes de dinero independientes del negocio:
      - CAJA_FISICA: Dinero físico en caja registradora / gaveta
      - FONDO_GANANCIAS: Fondo de ganancias operativas reservado explícitamente por el administrador
      - BANCO_TRANSFERENCIA (y cuentas adicionales tipo_fondo='BANCO'): Cuentas bancarias / digitales
    """
    __tablename__ = "fondos_financieros"
    id = Column(Integer, primary_key=True, index=True)
    codigo = Column(String, unique=True, nullable=False, index=True)
    nombre = Column(String, nullable=False)
    tipo_fondo = Column(String, nullable=False, index=True)  # CAJA_FISICA / FONDO_GANANCIAS / BANCO
    saldo_actual = Column(Float, nullable=False, default=0.0)
    numero_cuenta = Column(String, nullable=True)
    entidad_bancaria = Column(String, nullable=True)
    es_principal = Column(Boolean, default=True)
    activo = Column(Boolean, default=True)
    descripcion = Column(String, nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class MovimientoFondo(Base):
    """
    Libro mayor inmutable y auditable de todos los movimientos de los fondos independientes
    (pagos, traslados entre fondos, asignaciones, entradas, reversos y ajustes autorizados).
    """
    __tablename__ = "movimientos_fondos"
    id = Column(Integer, primary_key=True, index=True)
    codigo_movimiento = Column(String, unique=True, nullable=False, index=True)
    fecha = Column(String, nullable=False, index=True)
    hora = Column(String, nullable=False)
    fecha_registro = Column(String, nullable=True)
    tipo_movimiento = Column(String, nullable=False, index=True)
    fondo_id = Column(Integer, ForeignKey("fondos_financieros.id"), nullable=False, index=True)
    fondo_codigo = Column(String, nullable=False, index=True)
    fondo_destino_codigo = Column(String, nullable=True, index=True)
    direccion = Column(String, nullable=False)  # ENTRADA / SALIDA
    monto = Column(Float, nullable=False, default=0.0)
    saldo_anterior = Column(Float, nullable=False, default=0.0)
    saldo_posterior = Column(Float, nullable=False, default=0.0)
    concepto = Column(String, nullable=False)
    motivo = Column(String, nullable=True)
    referencia_documento = Column(String, nullable=True, index=True)
    modulo_origen = Column(String, nullable=False, index=True)
    entidad_origen_id = Column(String, nullable=True, index=True)
    usuario = Column(String, nullable=False)
    autorizado_por = Column(String, nullable=True)
    estado = Column(String, default="Aplicado", index=True)  # Aplicado / Revertido
    reverso_de_id = Column(Integer, nullable=True, index=True)
    estado_sincronizacion = Column(String, default="SINCRONIZADO")
    idempotency_key = Column(String, unique=True, index=True, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class SesionCaja(Base):
    __tablename__ = "sesiones_caja"
    id = Column(Integer, primary_key=True, index=True)
    fecha_apertura = Column(String, nullable=False, index=True)
    hora_apertura = Column(String, nullable=False)
    usuario_apertura = Column(String, nullable=False)
    terminal_id = Column(Integer, ForeignKey("terminales.id"), nullable=True)
    terminal_nombre = Column(String, nullable=True)
    monto_inicial = Column(Float, default=0.0)
    fecha_cierre = Column(String, nullable=True)
    hora_cierre = Column(String, nullable=True)
    usuario_cierre = Column(String, nullable=True)
    monto_esperado_efectivo = Column(Float, default=0.0)
    monto_real_contado = Column(Float, default=0.0)
    diferencia = Column(Float, default=0.0)
    monto_transferencias_esperado = Column(Float, default=0.0)
    monto_transferencias_verificado = Column(Float, default=0.0)
    diferencia_banco = Column(Float, default=0.0)
    estado_banco = Column(String, default="Pendiente")
    observaciones = Column(String, nullable=True)
    arqueo_apertura_json = Column(String, nullable=True)
    arqueo_cierre_json = Column(String, nullable=True)
    monto_trasladado_fondo = Column(Float, default=0.0)
    monto_retirado_cierre = Column(Float, default=0.0)
    destino_retiro_cierre = Column(String, nullable=True)
    monto_reservado_cambio = Column(Float, default=0.0)
    estado = Column(String, default="Abierta", index=True)  # Abierta / Cerrada
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class MovimientoCaja(Base):
    __tablename__ = "movimientos_caja"
    id = Column(Integer, primary_key=True, index=True)
    sesion_caja_id = Column(Integer, ForeignKey("sesiones_caja.id"), nullable=True, index=True)
    fecha = Column(String, nullable=False, index=True)
    hora = Column(String, nullable=False)
    tipo = Column(String, nullable=False, index=True)  # APERTURA / VENTA_EFECTIVO / ABONO_EFECTIVO / EGRESO / RETIRO / AJUSTE / DEVOLUCION_VENTA / CIERRE
    monto = Column(Float, nullable=False, default=0.0)
    usuario = Column(String, nullable=False)
    terminal = Column(String, nullable=True)
    referencia_id = Column(String, nullable=True)
    descripcion = Column(String, nullable=True)
    idempotency_key = Column(String, unique=True, index=True, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class MovimientoFinanciero(Base):
    __tablename__ = "movimientos_financieros"
    id = Column(Integer, primary_key=True, index=True)
    fecha = Column(String, nullable=False, index=True)
    hora = Column(String, nullable=False)
    fecha_registro = Column(String, nullable=True)
    tipo = Column(String, nullable=False, index=True)  # VENTA_EFECTIVO / VENTA_TRANSFERENCIA / VENTA_CREDITO / ABONO_EFECTIVO / ABONO_TRANSFERENCIA / GASTO_PAGADO / PAGO_PROVEEDOR / PAGO_NOMINA / COMPRA_INVENTARIO / RETIRO_CAJA / TRANSFERENCIA_INTERNA / INGRESO_EXTRAORDINARIO / DEVOLUCION_VENTA / AJUSTE_AUTORIZADO / APERTURA_CAJA
    categoria = Column(String, nullable=True, index=True)
    naturaleza = Column(String, nullable=True, index=True)  # INGRESO / EGRESO / NEUTRO
    origen_modulo = Column(String, nullable=True, index=True)  # VENTAS / CARTERA / NOMINA / PROVEEDORES / GASTOS / CAJA / INVENTARIO / RECONCILIACION
    concepto = Column(String, nullable=False)
    monto = Column(Float, nullable=False, default=0.0)
    metodo_pago = Column(String, default="Efectivo")
    cuenta_afectada = Column(String, default="CAJA_FISICA", index=True)  # CAJA_FISICA / FONDO_GANANCIAS / BANCO_TRANSFERENCIA / OTRA_CUENTA / CARTERA_CLIENTES / NINGUNA
    destino_cuenta = Column(String, nullable=True)
    saldo_anterior = Column(Float, nullable=True)
    saldo_posterior = Column(Float, nullable=True)
    autorizado_por = Column(String, nullable=True)
    reverso_de_id = Column(Integer, nullable=True)
    usuario = Column(String, nullable=False)
    referencia_origen = Column(String, nullable=True, index=True)
    entidad_origen_id = Column(String, nullable=True, index=True)
    tercero_nombre = Column(String, nullable=True)
    sesion_caja_id = Column(Integer, ForeignKey("sesiones_caja.id"), nullable=True, index=True)
    estado = Column(String, default="Activo")  # Activo / Anulado
    observaciones = Column(String, nullable=True)
    idempotency_key = Column(String, unique=True, index=True, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
