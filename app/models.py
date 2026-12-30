import re
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import current_app
from flask_login import UserMixin
from sqlalchemy import inspect, text
from werkzeug.security import check_password_hash, generate_password_hash

from . import db, login_manager

ESTADOS_COTIZACION = {
    "borrador": "Borrador",
    "enviada": "Enviada",
    "aprobada": "Aceptada",
    "rechazada": "Rechazada",
    "vencida": "Vencida",
    "reemplazada": "Reemplazada",
}
ROLES = {"admin": "Administrador", "usuario": "Usuario"}
TRATAMIENTOS = ["Sr.", "Sra.", "Dr.", "Dra.", "Ing."]
_TRATAMIENTO_EN = {"Sr.": "Mr.", "Sra.": "Ms.", "Dr.": "Dr.", "Dra.": "Dr."}


_PARTICULAS = {"de", "del", "la", "las", "los", "y", "da", "van", "von"}


def nombre_formal(texto):
    """'ABRAHAN GÓMEZ DE LA CRUZ' / 'abrahan gómez' → 'Abrahan Gómez de la Cruz'."""
    palabras = (texto or "").split()
    return " ".join(p.lower() if i and p.lower() in _PARTICULAS else p[:1].upper() + p[1:].lower()
                    for i, p in enumerate(palabras))


def saludo_contacto(contacto, idioma="es"):
    """'Buen día, Sr. Abrahan Gómez:' / 'Dear Mr. Abrahan Gómez,'. Sin contacto: 'Señores EMPRESA'."""
    nombre_contacto = (getattr(contacto, "contacto_nombre", "") or "").strip()
    empresa = (getattr(contacto, "razon_social", None) or getattr(contacto, "nombre", "") or "").strip()
    trat = (getattr(contacto, "tratamiento", "") or "").strip()
    if nombre_contacto:
        nombre = nombre_formal(nombre_contacto)  # nombre y apellido: más formal
        if idioma == "en":
            trat_en = _TRATAMIENTO_EN.get(trat, "")
            return f"Dear {trat_en + ' ' if trat_en else ''}{nombre},"
        return f"Buen día, {trat + ' ' if trat else ''}{nombre}:"
    if idioma == "en":
        return f"Dear {empresa} team," if empresa else "Dear Sir or Madam,"
    return f"Buen día, señores {empresa}:" if empresa else "Buen día:"


ESTADOS_DO = {"abierto": "Abierto", "en_proceso": "En proceso", "cerrado": "Cerrado", "anulado": "Anulado"}
ESTADOS_ANTICIPO = {"pendiente": "Pendiente", "enviada": "Enviada", "pagada": "Pagada", "anulada": "Anulada"}
TIPOS_OPERACION = ["Importación", "Exportación", "Zona Franca", "OTM", "DTA", "Proceso de aduana", "Etiquetado", "Nacional"]
MODALIDADES = ["Marítimo", "Aéreo", "Terrestre", "Multimodal", "Solo servicio (sin transporte)"]
INCOTERMS = ["EXW", "FCA", "FAS", "FOB", "CFR", "CIF", "CPT", "CIP", "DAP", "DPU", "DDP"]
MONEDAS = ["USD", "COP", "EUR"]
CONDICIONES_PAGO = ["Prepago", "Contado", "Crédito 30 días", "Crédito 60 días"]
TIPOS_CARGA = ["Carga general", "Carga suelta", "Perecedera", "Refrigerada", "Peligrosa", "Otra"]
CONTENEDORES = ["20' ST", "20' Reefer", "40' ST", "40' HC", "40' Reefer", "45' HC", "LCL", "FCL", "No aplica"]
UNIDADES = ["Contenedor", "Kg", "CBM", "Pallet", "Viaje", "Servicio", "Día", "Unidad", "Documento", "Trámite"]
TRANSPORTISTAS = ["Maersk", "Hapag-Lloyd", "COSCO", "MSC", "CMA CGM", "Copa", "LATAM", "Avianca", "Air Cargo Pack"]
GRUPOS_ANTICIPO = ["Intermediación aduanera", "Gastos aerolínea / puerto", "Otros gastos"]


class Usuario(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(160), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    cargo = db.Column(db.String(80), default="")
    telefono = db.Column(db.String(60), default="")
    rol = db.Column(db.String(20), default="usuario")  # admin | usuario
    activo = db.Column(db.Boolean, default=True)
    permiso_finanzas = db.Column(db.Boolean, default=False)  # ver rentabilidad e informes
    firma_imagen = db.Column(db.String(120), default="")  # imagen de firma para sus correos (en UPLOAD_DIR)
    creado = db.Column(db.DateTime, default=datetime.now)

    @property
    def es_admin(self):
        return self.rol == "admin"

    @property
    def ve_finanzas(self):
        """El administrador siempre; los demás, solo si se les dio el permiso."""
        return self.es_admin or bool(self.permiso_finanzas)

    @property
    def is_active(self):  # Flask-Login: un usuario desactivado no puede entrar
        return bool(self.activo)

    def set_password(self, clave):
        self.password_hash = generate_password_hash(clave)

    def check_password(self, clave):
        return check_password_hash(self.password_hash, clave)


@login_manager.user_loader
def cargar_usuario(uid):
    return db.session.get(Usuario, int(uid))


class Empresa(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(160), default="Mi Empresa")
    nit = db.Column(db.String(40), default="")
    direccion = db.Column(db.String(200), default="")
    ciudad = db.Column(db.String(80), default="")
    telefono = db.Column(db.String(60), default="")
    email = db.Column(db.String(160), default="")
    web = db.Column(db.String(160), default="")
    eslogan = db.Column(db.String(200), default="")
    logo = db.Column(db.String(200), default="")
    color = db.Column(db.String(9), default="#373435")
    color_acento = db.Column(db.String(9), default="#ED3237")
    moneda = db.Column(db.String(3), default="USD")
    iva_pct = db.Column(db.Float, default=19.0)
    validez_dias = db.Column(db.Integer, default=15)
    anticipo_pct = db.Column(db.Float, default=50.0)
    condiciones = db.Column(db.Text, default="")
    nota_tarifas = db.Column(db.Text, default="")
    datos_bancarios = db.Column(db.Text, default="")
    pie_anticipo = db.Column(db.Text, default="")
    firma_correo = db.Column(db.Text, default="")
    cumple_auto_envio = db.Column(db.Boolean, default=False)
    cumple_asunto = db.Column(db.String(200), default="")
    cumple_mensaje = db.Column(db.Text, default="")
    cot_siguiente = db.Column(db.Integer, default=1)
    do_siguiente = db.Column(db.Integer, default=1)  # para continuar el consecutivo de DO…
    do_anio = db.Column(db.Integer, nullable=True)  # …solo en el año en que se configuró
    hija_numero = db.Column(db.String(12), default="do")
    drive_token = db.Column(db.String(400), default="")  # permiso de Google Drive (solo archivos de la app)
    copia_correo = db.Column(db.String(300), default="")  # a dónde llega la copia de seguridad automática
    copia_frecuencia = db.Column(db.String(12), default="")  # "" desactivada | semanal | quincenal | mensual
    copia_ultima = db.Column(db.DateTime, nullable=True)  # guías hijas/BL hijos: "do" = N.º del DO, "consecutivo" = AMGA-0001  # para continuar la numeración del Excel
    catalogo_version = db.Column(db.Integer, default=0)  # el catálogo inicial se carga una sola vez

    @staticmethod
    def actual():
        empresa = Empresa.query.first()
        if empresa is None:
            empresa = Empresa()
            db.session.add(empresa)
            db.session.commit()
        return empresa


class Cliente(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), default="")  # CLI-0001
    razon_social = db.Column(db.String(160), nullable=False)
    nit = db.Column(db.String(40), default="")
    tratamiento = db.Column(db.String(10), default="")  # Sr., Sra., Dr.…
    contacto_nombre = db.Column(db.String(120), default="")
    cargo = db.Column(db.String(80), default="")
    email = db.Column(db.String(160), default="")
    email_cc = db.Column(db.String(300), default="")
    telefono = db.Column(db.String(60), default="")  # celular / WhatsApp del contacto
    telefono_empresa = db.Column(db.String(60), default="")
    direccion = db.Column(db.String(200), default="")
    ciudad = db.Column(db.String(80), default="")
    pais = db.Column(db.String(80), default="Colombia")
    fecha_nacimiento = db.Column(db.Date, nullable=True)
    idioma = db.Column(db.String(2), default="")  # idioma preferido para correos (es / en)
    agente_id = db.Column(db.Integer, db.ForeignKey("proveedor.id"), nullable=True)  # si es un agente que cotiza
    notas = db.Column(db.Text, default="")
    activo = db.Column(db.Boolean, default=True)
    creado = db.Column(db.DateTime, default=datetime.now)

    cotizaciones = db.relationship("Cotizacion", back_populates="cliente", order_by="desc(Cotizacion.id)")
    anticipos = db.relationship("Anticipo", back_populates="cliente", order_by="desc(Anticipo.id)")
    operaciones = db.relationship("Operacion", back_populates="cliente", order_by="desc(Operacion.id)")
    correos = db.relationship("Correo", back_populates="cliente", order_by="desc(Correo.id)")

    @property
    def nombre_saludo(self):
        """'Sr. Abrahan Gómez' (nombre completo, con tratamiento si lo tiene)."""
        if not (self.contacto_nombre or "").strip():
            return (self.razon_social or "").strip()
        nombre = nombre_formal(self.contacto_nombre)
        return f"{self.tratamiento} {nombre}" if self.tratamiento else nombre

    @property
    def es_exterior(self):
        """Cliente fuera de Colombia: sus cotizaciones arrancan con IVA 0 %."""
        pais = (self.pais or "").strip().lower()
        return bool(pais) and pais not in ("colombia", "co", "col")

    def cumple_en(self, anio):
        """Fecha de cumpleaños en un año dado (29-feb pasa a 28-feb en años no bisiestos)."""
        if not self.fecha_nacimiento:
            return None
        try:
            return self.fecha_nacimiento.replace(year=anio)
        except ValueError:
            return date(anio, 2, 28)

    def proximo_cumple(self, hoy=None):
        hoy = hoy or date.today()
        fecha = self.cumple_en(hoy.year)
        if fecha is None:
            return None
        return fecha if fecha >= hoy else self.cumple_en(hoy.year + 1)

    def dias_para_cumple(self, hoy=None):
        hoy = hoy or date.today()
        proximo = self.proximo_cumple(hoy)
        return None if proximo is None else (proximo - hoy).days


class Servicio(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), default="")  # SER-001
    nombre = db.Column(db.String(160), nullable=False)
    categoria = db.Column(db.String(60), default="")
    descripcion = db.Column(db.String(300), default="")
    unidad = db.Column(db.String(40), default="Servicio")
    precio = db.Column(db.Float, default=0)
    aplica_iva = db.Column(db.Boolean, default=False)
    grupo = db.Column(db.String(40), default="Otros gastos")  # grupo en la solicitud de fondos
    activo = db.Column(db.Boolean, default=True)


TIPOS_PROVEEDOR = ["Naviera", "Aerolínea", "Transporte terrestre", "Agencia de aduanas", "Puerto / terminal",
                   "Aseguradora", "Bodega", "Agente internacional", "Servicio propio", "Otro"]
TIPOS_TRANSPORTISTA = ("Naviera", "Aerolínea")  # los únicos que ve el cliente en la cotización
REDES_AGENTES = ["WCA", "JCtrans", "GLA", "FIATA", "Globalink", "X2", "Independiente"]


class Proveedor(db.Model):
    """Proveedores y agentes internacionales (Directorio)."""
    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), default="")  # PRV-0001
    nombre = db.Column(db.String(160), nullable=False)
    tipo = db.Column(db.String(40), default="Otro")
    nit = db.Column(db.String(40), default="")
    tratamiento = db.Column(db.String(10), default="")
    contacto_nombre = db.Column(db.String(120), default="")
    cargo = db.Column(db.String(80), default="")
    email = db.Column(db.String(160), default="")
    email_cc = db.Column(db.String(300), default="")
    telefono = db.Column(db.String(60), default="")
    telefono_empresa = db.Column(db.String(60), default="")
    direccion = db.Column(db.String(200), default="")
    ciudad = db.Column(db.String(80), default="")
    pais = db.Column(db.String(80), default="")
    web = db.Column(db.String(160), default="")
    # Solo agentes internacionales
    red = db.Column(db.String(60), default="")
    cobertura = db.Column(db.String(300), default="")  # países / puertos / rutas que manejan
    servicios_ofrecidos = db.Column(db.String(300), default="")  # Aéreo, FCL, LCL, Courier…
    # Solo aerolíneas y navieras
    codigo_iata = db.Column(db.String(4), default="")  # aerolínea: AV, CM… / naviera: código SCAC (MAEU)
    prefijo_awb = db.Column(db.String(3), default="")  # aerolínea: prefijo de guía (134 Avianca, 230 Copa)
    idioma = db.Column(db.String(2), default="")  # idioma preferido para correos (es / en)
    notas = db.Column(db.Text, default="")
    activo = db.Column(db.Boolean, default=True)
    creado = db.Column(db.DateTime, default=datetime.now)

    tarifas = db.relationship("Tarifa", back_populates="proveedor_ref", order_by="Tarifa.codigo")

    @property
    def es_agente(self):
        return self.tipo == "Agente internacional"

    @property
    def es_transportista(self):
        return self.tipo in TIPOS_TRANSPORTISTA


def cliente_desde_agente(agente):
    """Un agente que pide cotización es también cliente: se reutiliza o se crea su ficha con los mismos datos."""
    cliente = Cliente.query.filter_by(agente_id=agente.id).first()
    if cliente:
        return cliente
    cliente = Cliente(razon_social=agente.nombre, nit=agente.nit, tratamiento=agente.tratamiento,
                      contacto_nombre=agente.contacto_nombre, cargo=agente.cargo, email=agente.email,
                      email_cc=agente.email_cc, telefono=agente.telefono, telefono_empresa=agente.telefono_empresa,
                      direccion=agente.direccion, ciudad=agente.ciudad, pais=agente.pais or "",
                      idioma=agente.idioma or ("en" if agente.es_agente else ""), agente_id=agente.id, activo=True,
                      notas=f"{agente.tipo} del Directorio ({agente.codigo or agente.nombre}).")
    db.session.add(cliente)
    db.session.flush()
    asignar_codigos()
    return cliente


def tipo_proveedor_sugerido(servicio):
    """Tipo probable del proveedor según el servicio de la tarifa."""
    if servicio is None:
        return "Otro"
    texto = _norm(f"{servicio.categoria} {servicio.nombre}")
    if "MARÍTIMO" in texto or "MARITIMO" in texto:
        return "Naviera"
    if "AÉREO" in texto or "AEREO" in texto or "AEROLÍNEA" in texto or "AEROLINEA" in texto:
        return "Aerolínea"
    if "TERRESTRE" in texto or "TRANSPORTE" in texto or "INLAND" in texto:
        return "Transporte terrestre"
    if "ADUAN" in texto or "AGENCIAMIENTO" in texto:
        return "Agencia de aduanas"
    if "PUERTO" in texto or "PORTUARIO" in texto:
        return "Puerto / terminal"
    if "SEGURO" in texto or "PÓLIZA" in texto or "POLIZA" in texto:
        return "Aseguradora"
    if "BODEG" in texto or "ALMACEN" in texto or "DEPÓSITO" in texto:
        return "Bodega"
    return "Otro"


DIAS_AVISO_TARIFA = 15  # se avisa cuando faltan estos días (o menos)
DIAS_TARIFA_VENCIDA = 30  # una vencida sigue avisando este tiempo


def tarifas_por_renovar():
    """Tarifas que vencen pronto o acaban de vencer y aún no tienen reemplazo (misma ruta y proveedor)."""
    def llave(t):
        texto = lambda v: (v or "").strip().lower()
        return (t.servicio_id, t.cliente_id, t.proceso or "", texto(t.origen), texto(t.destino), texto(t.proveedor_nombre))

    hasta = lambda t: t.vigencia_hasta or date.max
    mejor = {}
    for t in Tarifa.query.filter_by(activo=True):
        if t.valor and (llave(t) not in mejor or hasta(t) > hasta(mejor[llave(t)])):
            mejor[llave(t)] = t
    return sorted((t for t in mejor.values()
                   if t.dias_para_vencer is not None and -DIAS_TARIFA_VENCIDA <= t.dias_para_vencer <= DIAS_AVISO_TARIFA),
                  key=lambda t: (t.vigencia_hasta, t.id))


class Tarifa(db.Model):
    """Tarifa por servicio, ruta y proveedor, con vigencia (hoja "Tarifas" del Excel)."""
    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), default="")  # TAR-0001
    servicio_id = db.Column(db.Integer, db.ForeignKey("servicio.id"), nullable=False)
    cliente_id = db.Column(db.Integer, db.ForeignKey("cliente.id"), nullable=True)  # vacío = todos los clientes
    proceso = db.Column(db.String(30), default="")  # Importación, Exportación… vacío = cualquiera
    origen = db.Column(db.String(120), default="")
    destino = db.Column(db.String(120), default="")
    proveedor = db.Column(db.String(120), default="")  # nombre (texto) — se mantiene sincronizado
    proveedor_id = db.Column(db.Integer, db.ForeignKey("proveedor.id"), nullable=True)
    moneda = db.Column(db.String(3), default="USD")
    valor = db.Column(db.Float, default=0)
    vigencia_desde = db.Column(db.Date, nullable=True)
    vigencia_hasta = db.Column(db.Date, nullable=True)
    observaciones = db.Column(db.String(300), default="")
    activo = db.Column(db.Boolean, default=True)

    servicio = db.relationship("Servicio")
    cliente = db.relationship("Cliente")
    proveedor_ref = db.relationship("Proveedor", back_populates="tarifas")
    historial = db.relationship("HistorialTarifa", back_populates="tarifa", cascade="all, delete-orphan",
                                order_by="desc(HistorialTarifa.id)")

    @property
    def proveedor_nombre(self):
        return self.proveedor_ref.nombre if self.proveedor_ref else (self.proveedor or "")

    @property
    def es_transportista(self):
        """La tarifa trae naviera/aerolínea visible para el cliente."""
        return bool(self.proveedor_ref and self.proveedor_ref.es_transportista) or (
            not self.proveedor_ref and self.es_flete and bool(self.proveedor))

    @property
    def aplica_a(self):
        partes = [self.cliente.razon_social if self.cliente else "Todos los clientes"]
        if self.proceso:
            partes.append(self.proceso)
        return " · ".join(partes)

    @property
    def dias_para_vencer(self):
        return (self.vigencia_hasta - date.today()).days if self.vigencia_hasta else None

    @property
    def por_vencer(self):
        return self.estado == "vigente" and self.dias_para_vencer is not None and self.dias_para_vencer <= DIAS_AVISO_TARIFA

    @property
    def estado(self):
        """vigente | vencida | futura | sin_valor | inactiva"""
        hoy = date.today()
        if not self.activo:
            return "inactiva"
        if not self.valor:
            return "sin_valor"
        if self.vigencia_hasta and self.vigencia_hasta < hoy:
            return "vencida"
        if self.vigencia_desde and self.vigencia_desde > hoy:
            return "futura"
        return "vigente"

    @property
    def ruta(self):
        return " → ".join(p for p in (self.origen, self.destino) if p)

    @property
    def es_flete(self):
        """Flete marítimo o aéreo: define la naviera/aerolínea de la cotización."""
        if not self.servicio:
            return False
        categoria, nombre = _norm(self.servicio.categoria), _norm(self.servicio.nombre)
        return categoria in ("MARÍTIMO", "AÉREO", "MARITIMO", "AEREO") or (
            "FLETE" in nombre and "TERRESTRE" not in nombre)

    @property
    def etiqueta(self):
        partes = [self.codigo, self.servicio.nombre if self.servicio else "", self.ruta, self.proveedor_nombre,
                  self.cliente.razon_social if self.cliente else "", self.proceso]
        return " · ".join(p for p in partes if p)


class HistorialTarifa(db.Model):
    """Cada cambio de valor o vigencia de una tarifa."""
    id = db.Column(db.Integer, primary_key=True)
    tarifa_id = db.Column(db.Integer, db.ForeignKey("tarifa.id"), nullable=False)
    fecha = db.Column(db.DateTime, default=datetime.now)
    usuario = db.Column(db.String(120), default="")
    valor_anterior = db.Column(db.Float, default=0)
    valor_nuevo = db.Column(db.Float, default=0)
    moneda_anterior = db.Column(db.String(3), default="")
    moneda = db.Column(db.String(3), default="")
    hasta_anterior = db.Column(db.Date, nullable=True)
    hasta_nuevo = db.Column(db.Date, nullable=True)

    tarifa = db.relationship("Tarifa", back_populates="historial")


def registrar_cambio_tarifa(tarifa, valor, moneda, desde, hasta, usuario=""):
    """Aplica los nuevos valores y guarda el historial si algo cambió."""
    if tarifa.id and (round(tarifa.valor or 0, 2) != round(valor or 0, 2) or tarifa.moneda != moneda
                      or tarifa.vigencia_hasta != hasta):
        db.session.add(HistorialTarifa(tarifa=tarifa, usuario=usuario, valor_anterior=tarifa.valor or 0,
                                       valor_nuevo=valor or 0, moneda_anterior=tarifa.moneda, moneda=moneda,
                                       hasta_anterior=tarifa.vigencia_hasta, hasta_nuevo=hasta))
    tarifa.valor, tarifa.moneda, tarifa.vigencia_desde, tarifa.vigencia_hasta = valor, moneda, desde, hasta


ESTADOS_TARIFA = {"vigente": "Vigente", "vencida": "Vencida", "futura": "Aún no vigente",
                  "sin_valor": "Sin valor", "inactiva": "Inactiva"}


def _norm(texto):
    return " ".join((texto or "").upper().split())


def buscar_tarifa(servicio_id, origen="", destino="", proveedor="", cliente_id=None, proceso=""):
    """La mejor tarifa activa para un servicio. Nunca usa la tarifa especial de otro cliente.
    Prioridad: vigente > del cliente > del proceso > misma ruta > mismo proveedor > vence más tarde."""
    candidatas = [t for t in Tarifa.query.filter_by(servicio_id=servicio_id, activo=True)
                  if t.cliente_id in (None, cliente_id) and (not t.proceso or not proceso or t.proceso == proceso)]
    if not candidatas:
        return None

    def puntaje(t):
        return (
            t.estado == "vigente",
            cliente_id is not None and t.cliente_id == cliente_id,
            bool(proceso) and t.proceso == proceso,
            _norm(t.origen) == _norm(origen) and _norm(t.destino) == _norm(destino) and bool(origen or destino),
            bool(proveedor) and _norm(t.proveedor) == _norm(proveedor),
            t.vigencia_hasta or date.min,
        )
    return max(candidatas, key=puntaje)


class Cotizacion(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero = db.Column(db.String(30), unique=True, nullable=False)
    cliente_id = db.Column(db.Integer, db.ForeignKey("cliente.id"), nullable=False)
    revision = db.Column(db.Integer, default=0)  # 0 = original; 1 = R1…
    revisa_a_id = db.Column(db.Integer, nullable=True)  # versión anterior
    reemplazada_por_id = db.Column(db.Integer, nullable=True)  # versión siguiente
    fecha = db.Column(db.Date, default=date.today)
    validez_dias = db.Column(db.Integer, default=15)
    estado = db.Column(db.String(20), default="borrador")
    ejecutivo = db.Column(db.String(120), default="")
    tarifa_id = db.Column(db.Integer, db.ForeignKey("tarifa.id"), nullable=True)  # tarifa base
    condicion_pago = db.Column(db.String(30), default="")
    tipo_operacion = db.Column(db.String(30), default="")
    modalidad = db.Column(db.String(30), default="")
    incoterm = db.Column(db.String(5), default="")
    origen = db.Column(db.String(120), default="")
    destino = db.Column(db.String(120), default="")
    puerto_origen = db.Column(db.String(120), default="")  # puerto o aeropuerto de carga (POL / AOD)
    puerto_destino = db.Column(db.String(120), default="")  # puerto o aeropuerto de descarga (POD / AOA)
    ruta = db.Column(db.String(200), default="")
    mercancia = db.Column(db.String(200), default="")
    tipo_carga = db.Column(db.String(40), default="")
    contenedor = db.Column(db.String(40), default="")
    transportista = db.Column(db.String(80), default="")
    bultos = db.Column(db.String(40), default="")  # piezas
    peso_kg = db.Column(db.String(40), default="")
    peso_vol = db.Column(db.String(40), default="")
    volumen_m3 = db.Column(db.String(40), default="")
    dimensiones = db.Column(db.String(120), default="")
    tiempo_transito = db.Column(db.String(40), default="")
    dias_libres_origen = db.Column(db.String(20), default="")
    dias_libres_destino = db.Column(db.String(20), default="")
    # Estimado de tributos aduaneros (solo importación): valores en USD, resultado en pesos
    trib_fob = db.Column(db.Float, default=0)
    trib_flete = db.Column(db.Float, default=0)
    trib_seguro = db.Column(db.Float, default=0)
    trib_otros = db.Column(db.Float, default=0)
    trib_trm = db.Column(db.Float, default=0)
    trib_arancel_pct = db.Column(db.Float, default=0)
    trib_iva_pct = db.Column(db.Float, default=19)
    trib_partida = db.Column(db.String(20), default="")  # partida arancelaria (ej. 6403.99.90.00)
    trib_en_total = db.Column(db.Boolean, default=True)  # sumar los tributos estimados al total de la cotización
    moneda = db.Column(db.String(3), default="USD")
    iva_pct = db.Column(db.Float, default=19.0)
    notas = db.Column(db.Text, default="")
    condiciones = db.Column(db.Text, default="")
    nota_tarifas = db.Column(db.Text, default="")
    creado = db.Column(db.DateTime, default=datetime.now)

    cliente = db.relationship("Cliente", back_populates="cotizaciones")
    tarifa_base = db.relationship("Tarifa")
    items = db.relationship(
        "ItemCotizacion", back_populates="cotizacion", cascade="all, delete-orphan", order_by="ItemCotizacion.orden"
    )
    anticipos = db.relationship("Anticipo", back_populates="cotizacion")
    operaciones = db.relationship("Operacion", back_populates="cotizacion", order_by="Operacion.id")

    @property
    def subtotal(self):
        return round(sum(i.total for i in self.items), 2)

    # --- Estimado de tributos (DIAN), en pesos
    @property
    def trib_cif(self):
        return round((self.trib_fob or 0) + (self.trib_flete or 0) + (self.trib_seguro or 0) + (self.trib_otros or 0), 2)

    @property
    def trib_base(self):
        return round(self.trib_cif * (self.trib_trm or 0))

    @property
    def trib_arancel(self):
        return round(self.trib_base * (self.trib_arancel_pct or 0) / 100)

    @property
    def trib_iva(self):
        return round((self.trib_base + self.trib_arancel) * (self.trib_iva_pct or 0) / 100)

    @property
    def trib_total(self):
        return self.trib_arancel + self.trib_iva

    @property
    def incluye_tributos(self):
        return self.tipo_operacion == "Importación" and self.trib_cif > 0 and (self.trib_trm or 0) > 0

    @property
    def iva(self):
        return round(sum(i.impuesto(self.iva_pct) for i in self.items), 2)

    @property
    def total_servicios(self):
        """Lo que cobra AMG (servicios + su IVA), sin tributos aduaneros: para informes y rentabilidad."""
        return round(self.subtotal + self.iva, 2)

    @property
    def trib_en_moneda(self):
        """Tributos estimados en la moneda de la cotización (en dólares: pesos ÷ TRM)."""
        if not self.incluye_tributos:
            return 0.0
        if (self.moneda or "COP") == "COP":
            return float(self.trib_total)
        return round(self.trib_total / self.trib_trm, 2)

    @property
    def suma_tributos(self):
        return self.incluye_tributos and self.trib_en_total is not False

    @property
    def total(self):
        """Total de la cotización: servicios + IVA, más los tributos estimados si se eligió sumarlos."""
        return round(self.total_servicios + (self.trib_en_moneda if self.suma_tributos else 0), 2)

    @property
    def vence(self):
        return self.fecha + timedelta(days=self.validez_dias or 0)

    @property
    def estado_actual(self):
        if self.estado in ("borrador", "enviada") and self.vence < date.today():
            return "vencida"
        return self.estado

    @property
    def numero_base(self):
        """COT-0005-R2 → COT-0005"""
        return self.numero.split("-R")[0]

    @property
    def versiones(self):
        """Original y todas sus revisiones, de la más antigua a la más reciente."""
        base = self.numero_base
        todas = Cotizacion.query.filter((Cotizacion.numero == base) | Cotizacion.numero.like(f"{base}-R%")).all()
        return sorted(todas, key=lambda c: c.revision or 0)

    @property
    def reemplazada_por(self):
        return db.session.get(Cotizacion, self.reemplazada_por_id) if self.reemplazada_por_id else None

    @property
    def puede_revisarse(self):
        return self.estado not in ("borrador", "reemplazada")

    @property
    def asunto(self):
        """Ej.: 'Exportación · Marítima FCL'."""
        return " · ".join(p for p in (self.tipo_operacion, self.modalidad) if p)

    @property
    def peso_volumen(self):
        partes = []
        if self.peso_kg:
            partes.append(f"{self.peso_kg} kg")
        if self.peso_vol:
            partes.append(f"{self.peso_vol} kg vol.")
        if self.volumen_m3:
            partes.append(f"{self.volumen_m3} m³")
        return " / ".join(partes)

    @property
    def terminal(self):
        """'Aeropuerto', 'Puerto' o 'Puerto / aeropuerto' según la modalidad."""
        modalidad = _norm(self.modalidad)
        if modalidad.startswith("AÉREO") or modalidad.startswith("AEREO"):
            return "Aeropuerto"
        if modalidad.startswith("MARÍTIMO") or modalidad.startswith("MARITIMO"):
            return "Puerto"
        return "Puerto / aeropuerto"

    @property
    def datos_servicio(self):
        """Pares (etiqueta, valor) con datos, en el orden del formato de AMG."""
        pares = [
            ("Origen", self.origen), ("Destino", self.destino),
            (f"{self.terminal} de origen", self.puerto_origen), (f"{self.terminal} de destino", self.puerto_destino),
            ("Modalidad", self.modalidad), ("Incoterm", self.incoterm),
            ("Tipo de carga", self.tipo_carga), ("Contenedor", self.contenedor),
            ("Peso / Volumen", self.peso_volumen), ("Tiempo tránsito", f"{self.tiempo_transito} días" if self.tiempo_transito else ""),
            ("Naviera / Aerolínea", self.transportista), ("Piezas", self.bultos),
            ("Días libres origen", self.dias_libres_origen), ("Días libres destino", self.dias_libres_destino),
            ("Mercancía", self.mercancia), ("Dimensiones", self.dimensiones), ("Ruta", self.ruta),
        ]
        return [(k, v) for k, v in pares if v]

    @property
    def tiene_operacion(self):
        return bool(self.datos_servicio)

    @property
    def resumen(self):
        partes = [p.lower() for p in (self.tipo_operacion, self.modalidad) if p]
        ruta = self.ruta or (f"{self.origen} – {self.destino}" if self.origen and self.destino else "")
        if ruta:
            partes.append(ruta)
        return "la operación de " + " ".join(partes) if partes else "los servicios solicitados"


class ItemCotizacion(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cotizacion_id = db.Column(db.Integer, db.ForeignKey("cotizacion.id"), nullable=False)
    servicio_id = db.Column(db.Integer, db.ForeignKey("servicio.id"), nullable=True)
    orden = db.Column(db.Integer, default=0)
    descripcion = db.Column(db.String(300), nullable=False)
    cantidad = db.Column(db.Float, default=1)
    unidad = db.Column(db.String(40), default="Servicio")
    precio = db.Column(db.Float, default=0)
    aplica_iva = db.Column(db.Boolean, default=False)
    observacion = db.Column(db.String(120), default="")
    tarifa_id = db.Column(db.Integer, db.ForeignKey("tarifa.id"), nullable=True)

    cotizacion = db.relationship("Cotizacion", back_populates="items")
    tarifa = db.relationship("Tarifa")

    @property
    def total(self):
        return round((self.cantidad or 0) * (self.precio or 0), 2)

    def impuesto(self, pct):
        return round(self.total * (pct or 0) / 100, 2) if self.aplica_iva else 0.0


class Anticipo(db.Model):
    """Solicitud de fondos: tributos aduaneros + conceptos agrupados."""
    id = db.Column(db.Integer, primary_key=True)
    numero = db.Column(db.String(30), unique=True, nullable=False)
    cliente_id = db.Column(db.Integer, db.ForeignKey("cliente.id"), nullable=False)
    cotizacion_id = db.Column(db.Integer, db.ForeignKey("cotizacion.id"), nullable=True)
    fecha = db.Column(db.Date, default=date.today)
    fecha_limite = db.Column(db.Date, nullable=True)
    tipo_operacion = db.Column(db.String(30), default="Importación")
    modalidad = db.Column(db.String(30), default="")
    do_numero = db.Column(db.String(40), default="")
    do_id = db.Column(db.Integer, db.ForeignKey("operacion.id"), nullable=True)
    aduana = db.Column(db.String(80), default="")
    origen = db.Column(db.String(120), default="")
    destino = db.Column(db.String(120), default="")
    tipo_mercancia = db.Column(db.String(200), default="")
    doc_transporte = db.Column(db.String(80), default="")
    partida_arancelaria = db.Column(db.String(40), default="")
    trm = db.Column(db.Float, default=0)
    fob = db.Column(db.Float, default=0)
    flete = db.Column(db.Float, default=0)
    seguro = db.Column(db.Float, default=0)
    otros_cif = db.Column(db.Float, default=0)
    arancel_pct = db.Column(db.Float, default=0)
    iva_tributo_pct = db.Column(db.Float, default=19)
    porcentaje = db.Column(db.Float, nullable=True)  # compatibilidad con la versión anterior
    monto = db.Column(db.Float, default=0)  # total calculado al guardar
    moneda = db.Column(db.String(3), default="COP")
    concepto = db.Column(db.String(300), default="")
    estado = db.Column(db.String(20), default="pendiente")
    fecha_pago = db.Column(db.Date, nullable=True)
    notas = db.Column(db.Text, default="")
    creado = db.Column(db.DateTime, default=datetime.now)

    cliente = db.relationship("Cliente", back_populates="anticipos")
    cotizacion = db.relationship("Cotizacion", back_populates="anticipos")
    do = db.relationship("Operacion", back_populates="anticipos")
    items = db.relationship(
        "ItemAnticipo", back_populates="anticipo", cascade="all, delete-orphan", order_by="ItemAnticipo.orden"
    )

    @property
    def cif(self):
        return round((self.fob or 0) + (self.flete or 0) + (self.seguro or 0) + (self.otros_cif or 0), 2)

    @property
    def en_pesos(self):
        return (self.moneda or "COP") == "COP"

    def _redondear(self, valor):
        return round(valor) if self.en_pesos else round(valor, 2)

    @property
    def base_gravable(self):
        """En pesos: CIF × TRM. En dólares: el mismo CIF."""
        return self._redondear(self.cif * (self.trm or 0)) if self.en_pesos else self.cif

    @property
    def arancel(self):
        return self._redondear(self.base_gravable * (self.arancel_pct or 0) / 100)

    @property
    def base_iva(self):
        return self._redondear(self.base_gravable + self.arancel)

    @property
    def iva_tributo(self):
        return self._redondear(self.base_iva * (self.iva_tributo_pct or 0) / 100)

    @property
    def tributos(self):
        return self._redondear(self.arancel + self.iva_tributo)

    @property
    def incluye_tributos(self):
        return self.cif > 0 and (not self.en_pesos or (self.trm or 0) > 0)

    @property
    def total_conceptos(self):
        return round(sum(i.valor or 0 for i in self.items), 2)

    @property
    def total(self):
        return round(self.tributos + self.total_conceptos, 2)

    @property
    def grupos(self):
        """[(grupo, [items], subtotal)] en el orden estándar."""
        salida = []
        orden = GRUPOS_ANTICIPO + sorted({i.grupo for i in self.items} - set(GRUPOS_ANTICIPO))
        for grupo in orden:
            items = [i for i in self.items if i.grupo == grupo]
            if items:
                salida.append((grupo, items, round(sum(i.valor or 0 for i in items), 2)))
        return salida

    @property
    def vencido(self):
        return self.estado in ("pendiente", "enviada") and self.fecha_limite and self.fecha_limite < date.today()


class ItemAnticipo(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    anticipo_id = db.Column(db.Integer, db.ForeignKey("anticipo.id"), nullable=False)
    grupo = db.Column(db.String(40), default="Otros gastos")
    orden = db.Column(db.Integer, default=0)
    descripcion = db.Column(db.String(300), nullable=False)
    valor = db.Column(db.Float, default=0)

    anticipo = db.relationship("Anticipo", back_populates="items")


class Operacion(db.Model):
    """DO: documento de operación con consecutivo DO-AAAA-0001. Identifica la carpeta del proceso."""
    id = db.Column(db.Integer, primary_key=True)
    numero = db.Column(db.String(30), unique=True, nullable=False)
    cliente_id = db.Column(db.Integer, db.ForeignKey("cliente.id"), nullable=False)
    cotizacion_id = db.Column(db.Integer, db.ForeignKey("cotizacion.id"), nullable=True)
    fecha_apertura = db.Column(db.Date, default=date.today)
    tipo_operacion = db.Column(db.String(30), default="Importación")
    modalidad = db.Column(db.String(30), default="")
    origen = db.Column(db.String(120), default="")
    destino = db.Column(db.String(120), default="")
    mercancia = db.Column(db.String(200), default="")
    transportista = db.Column(db.String(120), default="")  # naviera / aerolínea / transportador
    doc_transporte = db.Column(db.String(80), default="")  # BL / guía aérea / remesa
    contenedores = db.Column(db.String(200), default="")
    referencia_cliente = db.Column(db.String(80), default="")  # pedido / orden de compra del cliente
    eta = db.Column(db.Date, nullable=True)
    responsable = db.Column(db.String(120), default="")
    estado = db.Column(db.String(20), default="abierto")
    fecha_cierre = db.Column(db.Date, nullable=True)
    notas = db.Column(db.Text, default="")
    drive_url = db.Column(db.String(300), default="")  # ZIP de la carpeta en Google Drive
    archivado_en = db.Column(db.DateTime, nullable=True)  # documentos descargados al PC y borrados del servidor
    trm_utilidad = db.Column(db.Float, default=0)  # para sumar USD y COP en la rentabilidad
    creado = db.Column(db.DateTime, default=datetime.now)

    cliente = db.relationship("Cliente", back_populates="operaciones")
    archivos = db.relationship("ArchivoDO", back_populates="do", cascade="all, delete-orphan",
                               order_by="ArchivoDO.categoria, ArchivoDO.id")
    hitos = db.relationship("HitoDO", back_populates="do", cascade="all, delete-orphan")
    movimientos = db.relationship("MovimientoDO", back_populates="do", cascade="all, delete-orphan",
                                  order_by="desc(MovimientoDO.tipo), MovimientoDO.id")

    def rentabilidad(self):
        """{moneda: {ingresos, costos, utilidad, margen}} y, si hay TRM, el total en pesos."""
        res = {}
        for m in self.movimientos:
            r = res.setdefault(m.moneda or "COP", {"ingresos": 0.0, "costos": 0.0})
            r["ingresos" if m.tipo == "ingreso" else "costos"] += m.valor or 0
        for r in res.values():
            r["utilidad"] = round(r["ingresos"] - r["costos"], 2)
            r["margen"] = round(r["utilidad"] / r["ingresos"] * 100, 1) if r["ingresos"] else None
        total = None
        # La TRM del DO es del dólar: con euros u otras monedas no hay total en pesos
        if res and (set(res) == {"COP"} or self.trm_utilidad and set(res) <= {"COP", "USD"}):
            def a_cop(moneda, valor):
                return valor if moneda == "COP" else valor * (self.trm_utilidad or 0)
            ing = sum(a_cop(k, v["ingresos"]) for k, v in res.items())
            cos = sum(a_cop(k, v["costos"]) for k, v in res.items())
            total = {"ingresos": round(ing), "costos": round(cos), "utilidad": round(ing - cos),
                     "margen": round((ing - cos) / ing * 100, 1) if ing else None}
        return res, total

    @property
    def es_aereo(self):
        return (self.modalidad or "").lower() in ("aéreo", "aereo")

    def etapas(self):
        """[(clave, nombre_es, nombre_en, hito o None)] según la modalidad."""
        por_clave = {h.clave: h for h in self.hitos}
        if self.tipo_operacion == "Importación":
            nombres = HITOS_IMPO_AEREO if self.es_aereo else HITOS_IMPO_MARITIMO
        else:
            nombres = HITOS_AEREO if self.es_aereo else HITOS_MARITIMO
        return [(k, es, en, por_clave.get(k)) for k, es, en in nombres]

    def hito_hecho(self, clave):
        return any(h.clave == clave and h.fecha for h in self.hitos)

    @property
    def etapa_actual(self):
        hechas = [nombre for _, nombre, _, h in self.etapas() if h and h.fecha]
        return hechas[-1] if hechas else ""
    cotizacion = db.relationship("Cotizacion", back_populates="operaciones")
    anticipos = db.relationship("Anticipo", back_populates="do", order_by="desc(Anticipo.id)")
    documentos = db.relationship("DocumentoTransporte", back_populates="do", order_by="DocumentoTransporte.id")

    @property
    def carpeta(self):
        """Nombre sugerido para la carpeta del proceso."""
        nombre = re.sub(r'[\\/:*?"<>|]+', " ", self.cliente.razon_social if self.cliente else "").strip()
        return f"{self.numero} - {nombre}"

    @property
    def ruta(self):
        return f"{self.origen} → {self.destino}" if self.origen and self.destino else (self.origen or self.destino or "")


def numero_continuo(modelo, prefijo, minimo=1):
    """PREFIJO-AAAA-NNNN: el año cambia, pero el consecutivo sigue (DO-2026-0045 → DO-2027-0046)."""
    numeros = [int(m.group(1)) for (valor,) in db.session.query(modelo.numero)
               if valor and (m := re.match(rf"^{prefijo}-\d{{4}}-(\d+)$", valor))]
    consecutivo = max([minimo - 1, *numeros]) + 1
    return f"{prefijo}-{date.today().year}-{consecutivo:04d}"


def numero_do():
    return numero_continuo(Operacion, "DO", Empresa.actual().do_siguiente or 1)


def numero_sf():
    return numero_continuo(Anticipo, "SF")


# ---------------------------------------------------------------- Guías aéreas y BL
TIPOS_DOCUMENTO = {
    "awb": "Guía aérea directa (AWB)", "mawb": "Guía master (MAWB)", "hawb": "Guía hija (HAWB)",
    "bl": "BL directo", "mbl": "BL master (MBL)", "hbl": "BL hijo (HBL)",
}
DOC_AEREOS = ("awb", "mawb", "hawb")
DOC_MASTER = ("mawb", "mbl")
DOC_HIJOS = {"hawb": "mawb", "hbl": "mbl"}  # hija → tipo de master
ESTADOS_DOCUMENTO = {"borrador": "Borrador", "emitido": "Emitido", "anulado": "Anulado"}
PREFIJO_HIJAS = {"hawb": "AMGA", "hbl": "AMGM"}


def digito_awb(serial7):
    """Dígito de control IATA: los 7 primeros dígitos del serial módulo 7."""
    return int(serial7) % 7


def normalizar_awb(texto):
    """'045 1234 5675' / '04512345675' → ('045', '12345675') o None si no es válido."""
    digitos = re.sub(r"\D", "", texto or "")
    if len(digitos) != 11:
        return None
    prefijo, serial = digitos[:3], digitos[3:]
    if digito_awb(serial[:7]) != int(serial[7]):
        return None
    return prefijo, serial


class PartidaArancelaria(db.Model):
    """Base propia de partidas: al escribirla en la cotización se llenan el arancel y el IVA."""
    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), unique=True, nullable=False)  # 6403.99.90.00
    descripcion = db.Column(db.String(250), default="")
    arancel_pct = db.Column(db.Float, default=0)
    iva_pct = db.Column(db.Float, default=19)
    notas = db.Column(db.String(250), default="")
    actualizado = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)


def normalizar_partida(texto):
    """'6403999000' / '6403.99.90.00' / '6403 99 90 00' → '6403.99.90.00' (10 dígitos); otro largo se deja limpio."""
    digitos = re.sub(r"\D", "", texto or "")
    if len(digitos) == 10:
        return f"{digitos[:4]}.{digitos[4:6]}.{digitos[6:8]}.{digitos[8:]}"
    return (texto or "").strip()


class NumeroGuia(db.Model):
    """Números de guía aérea que entrega cada aerolínea (stock)."""
    id = db.Column(db.Integer, primary_key=True)
    proveedor_id = db.Column(db.Integer, db.ForeignKey("proveedor.id"), nullable=False)
    numero = db.Column(db.String(12), unique=True, nullable=False)  # 045-12345675
    documento_id = db.Column(db.Integer, db.ForeignKey("documento_transporte.id"), nullable=True)
    anulado = db.Column(db.Boolean, default=False)
    creado = db.Column(db.DateTime, default=datetime.now)

    aerolinea = db.relationship("Proveedor")
    documento = db.relationship("DocumentoTransporte", foreign_keys=[documento_id])

    @property
    def estado(self):
        return "anulado" if self.anulado else ("usado" if self.documento_id else "disponible")


class DocumentoTransporte(db.Model):
    """AWB / MAWB / HAWB y BL / MBL / HBL. Las hijas cuelgan de una master (consolidado)."""
    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(5), nullable=False)
    numero = db.Column(db.String(40), default="")
    estado = db.Column(db.String(12), default="borrador")
    master_id = db.Column(db.Integer, db.ForeignKey("documento_transporte.id"), nullable=True)
    do_id = db.Column(db.Integer, db.ForeignKey("operacion.id"), nullable=True)
    transportista_id = db.Column(db.Integer, db.ForeignKey("proveedor.id"), nullable=True)  # aerolínea / naviera
    transportista = db.Column(db.String(120), default="")
    fecha = db.Column(db.Date, default=date.today)
    lugar_emision = db.Column(db.String(80), default="")
    # Partes
    embarcador = db.Column(db.Text, default="")  # nombre y dirección
    embarcador_cuenta = db.Column(db.String(40), default="")
    consignatario = db.Column(db.Text, default="")
    consignatario_cuenta = db.Column(db.String(40), default="")
    notificar = db.Column(db.Text, default="")  # notify party (BL)
    agente = db.Column(db.Text, default="")  # agente emisor: nombre y ciudad
    agente_iata = db.Column(db.String(20), default="")
    agente_cuenta = db.Column(db.String(40), default="")
    contabilidad = db.Column(db.Text, default="")  # accounting information
    referencia = db.Column(db.String(60), default="")
    # Ruta
    origen = db.Column(db.String(120), default="")  # aeropuerto / puerto de salida
    origen_codigo = db.Column(db.String(5), default="")  # BOG
    destino = db.Column(db.String(120), default="")
    destino_codigo = db.Column(db.String(5), default="")
    ruta = db.Column(db.String(120), default="")  # to/by: "MIA AV / POS AV"
    primer_transportista = db.Column(db.String(40), default="")
    vuelo = db.Column(db.String(60), default="")  # vuelo/fecha o buque/viaje
    vuelo2 = db.Column(db.String(60), default="")
    lugar_recibo = db.Column(db.String(120), default="")  # BL: place of receipt
    lugar_entrega = db.Column(db.String(120), default="")  # BL: place of delivery
    # Valores
    moneda = db.Column(db.String(3), default="USD")
    pago = db.Column(db.String(2), default="PP")  # PP prepagado / CC al cobro
    valor_transporte = db.Column(db.String(20), default="NVD")
    valor_aduana = db.Column(db.String(20), default="NCV")
    seguro = db.Column(db.String(20), default="XXX")
    manejo = db.Column(db.Text, default="")  # handling information
    # Carga
    piezas = db.Column(db.Integer, default=0)
    peso_bruto = db.Column(db.Float, default=0)
    unidad_peso = db.Column(db.String(2), default="K")
    clase_tarifa = db.Column(db.String(2), default="Q")
    item_mercancia = db.Column(db.String(10), default="")
    peso_cobrable = db.Column(db.Float, default=0)
    tarifa = db.Column(db.Float, default=0)
    volumen_m3 = db.Column(db.Float, default=0)
    dimensiones = db.Column(db.Text, default="")  # "3 x 120x80x90" (piezas x largo x ancho x alto en cm), una por línea
    descripcion = db.Column(db.Text, default="")  # naturaleza y cantidad de la mercancía
    marcas = db.Column(db.Text, default="")  # BL: marcas y números
    contenedores = db.Column(db.Text, default="")  # BL: contenedor / precinto
    otros_cargos = db.Column(db.Text, default="")  # "AWC 25,00 / MYC 120,00"
    cargos_agente = db.Column(db.Float, default=0)
    cargos_transportista = db.Column(db.Float, default=0)
    cargo_valoracion = db.Column(db.Float, default=0)
    impuesto = db.Column(db.Float, default=0)
    originales = db.Column(db.Integer, default=3)  # BL
    notas = db.Column(db.Text, default="")
    creado = db.Column(db.DateTime, default=datetime.now)

    master = db.relationship("DocumentoTransporte", remote_side=[id], back_populates="hijas")
    hijas = db.relationship("DocumentoTransporte", back_populates="master", order_by="DocumentoTransporte.id")
    do = db.relationship("Operacion", back_populates="documentos")
    transportista_ref = db.relationship("Proveedor")

    @property
    def es_aereo(self):
        return self.tipo in DOC_AEREOS

    @property
    def es_master(self):
        return self.tipo in DOC_MASTER

    @property
    def es_hija(self):
        return self.tipo in DOC_HIJOS

    @property
    def nombre_tipo(self):
        return TIPOS_DOCUMENTO.get(self.tipo, self.tipo)

    @property
    def sigla(self):
        return self.tipo.upper()

    @property
    def peso_volumetrico(self):
        """Aéreo IATA: 1 m³ = 167 kg (cm³ / 6.000)."""
        return round((self.volumen_m3 or 0) * 167, 2)

    @property
    def total_flete(self):
        return round((self.peso_cobrable or 0) * (self.tarifa or 0), 2)

    @property
    def total_prepagado(self):
        return self._total("PP")

    @property
    def total_cobro(self):
        return self._total("CC")

    def _total(self, pago):
        if (self.pago or "PP") != pago:
            return 0.0
        return round(self.total_flete + (self.cargo_valoracion or 0) + (self.impuesto or 0)
                     + (self.cargos_agente or 0) + (self.cargos_transportista or 0), 2)

    # Totales de un consolidado (master): suma de sus hijas activas
    @property
    def hijas_activas(self):
        return [h for h in self.hijas if h.estado != "anulado"]

    @property
    def total_piezas(self):
        return sum(h.piezas or 0 for h in self.hijas_activas) if self.es_master else (self.piezas or 0)

    @property
    def total_peso(self):
        return round(sum(h.peso_bruto or 0 for h in self.hijas_activas), 2) if self.es_master else (self.peso_bruto or 0)

    @property
    def total_volumen(self):
        return round(sum(h.volumen_m3 or 0 for h in self.hijas_activas), 3) if self.es_master else (self.volumen_m3 or 0)

    @property
    def numero_awb(self):
        """'045-12345675' → ('045', '1234 5675') para el encabezado IATA."""
        partes = normalizar_awb(self.numero) if self.es_aereo and self.tipo != "hawb" else None
        if not partes:
            return ("", self.numero)
        return partes[0], f"{partes[1][:4]} {partes[1][4:]}"


def numero_hija(tipo, operacion=None):
    """Número de la guía hija / BL hijo: el mismo del DO (si así está configurado) o el consecutivo AMGA-0001."""
    if operacion is not None and (Empresa.actual().hija_numero or "do") == "do":
        usados = {n for (n,) in db.session.query(DocumentoTransporte.numero)
                  .filter(DocumentoTransporte.tipo == tipo, DocumentoTransporte.numero.like(f"{operacion.numero}%"))}
        numero, extra = operacion.numero, 1
        while numero in usados:  # un DO con dos hijas: DO-2026-0001-2
            extra += 1
            numero = f"{operacion.numero}-{extra}"
        return numero
    prefijo = PREFIJO_HIJAS[tipo]
    numeros = [int(m.group(1)) for (valor,) in db.session.query(DocumentoTransporte.numero)
               .filter(DocumentoTransporte.tipo == tipo)
               if valor and (m := re.match(rf"^{prefijo}-(\d+)$", valor))]
    return f"{prefijo}-{max([0, *numeros]) + 1:04d}"


class Correo(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey("cliente.id"), nullable=True)
    tipo = db.Column(db.String(20), default="libre")  # cotizacion | anticipo | cumpleanos | libre
    para = db.Column(db.String(300), default="")
    cc = db.Column(db.String(300), default="")
    asunto = db.Column(db.String(250), default="")
    cuerpo = db.Column(db.Text, default="")
    adjunto_tipo = db.Column(db.String(20), nullable=True)
    adjunto_id = db.Column(db.Integer, nullable=True)
    estado = db.Column(db.String(20), default="borrador")  # borrador | enviado | error
    error = db.Column(db.Text, default="")
    creado = db.Column(db.DateTime, default=datetime.now)
    enviado_en = db.Column(db.DateTime, nullable=True)
    idioma = db.Column(db.String(2), default="es")
    plantilla = db.Column(db.String(20), default="")  # solicitud | libre (correos a proveedores)
    ref_id = db.Column(db.Integer, nullable=True)  # cotización usada en una solicitud de tarifa

    cliente = db.relationship("Cliente", back_populates="correos")
    proveedor_id = db.Column(db.Integer, db.ForeignKey("proveedor.id"), nullable=True)
    proveedor = db.relationship("Proveedor")
    archivos = db.relationship("ArchivoCorreo", back_populates="correo", cascade="all, delete-orphan",
                               order_by="ArchivoCorreo.id")

    @property
    def tamano_archivos(self):
        return sum(a.tamano or 0 for a in self.archivos)

    @property
    def destinatario_nombre(self):
        if self.cliente:
            return self.cliente.razon_social
        if self.proveedor:
            return self.proveedor.nombre
        return self.para

    @property
    def adjunto(self):
        if self.adjunto_tipo == "cotizacion":
            return db.session.get(Cotizacion, self.adjunto_id)
        if self.adjunto_tipo == "anticipo":
            return db.session.get(Anticipo, self.adjunto_id)
        if self.adjunto_tipo == "guia":
            return db.session.get(DocumentoTransporte, self.adjunto_id)
        if self.adjunto_tipo == "estado":
            cliente = db.session.get(Cliente, self.adjunto_id)
            return EstadoCuenta(cliente) if cliente else None
        return None

    @property
    def adjunto_nombre(self):
        doc = self.adjunto
        if doc is None:
            return ""
        return f"{doc.sigla} {doc.numero}.pdf" if self.adjunto_tipo == "guia" else f"{doc.numero}.pdf"


class ArchivoCorreo(db.Model):
    """Archivo que el usuario adjunta a un correo (BL, factura, lista de empaque…)."""
    id = db.Column(db.Integer, primary_key=True)
    correo_id = db.Column(db.Integer, db.ForeignKey("correo.id"), nullable=False)
    nombre = db.Column(db.String(200), nullable=False)  # nombre original
    archivo = db.Column(db.String(260), nullable=False)  # ruta relativa dentro de UPLOAD_DIR
    tipo = db.Column(db.String(120), default="application/octet-stream")
    tamano = db.Column(db.Integer, default=0)
    creado = db.Column(db.DateTime, default=datetime.now)

    correo = db.relationship("Correo", back_populates="archivos")

    @property
    def ruta(self):
        return Path(current_app.config["UPLOAD_DIR"]) / self.archivo


# Etapas del proceso en orden. Las claves "booking", "recibido", "salida", "arribo", "aduana" y "entrega"
# se conservan de la versión anterior para no perder lo ya registrado.
HITOS_MARITIMO = [("booking", "Booking confirmado", "Booking confirmed"),
                  ("retiro", "Retiro de la unidad (contenedor)", "Empty container picked up"),
                  ("recibido", "Cargue", "Cargo loaded"),
                  ("transporte", "Transporte terrestre", "Inland transport"),
                  ("puerto", "Entrega en puerto", "Delivered at port"),
                  ("aduana", "Trámite aduanero", "Customs clearance"),
                  ("antinarcoticos", "Revisión antinarcóticos", "Anti-narcotics inspection"),
                  ("embarque", "Embarque", "Loaded on board"),
                  ("salida", "Zarpe", "Vessel departed"),
                  ("arribo", "Llegada a destino", "Arrived at destination"),
                  ("liberacion", "Liberación en destino", "Released at destination"),
                  ("entrega", "Entrega al cliente", "Delivered to consignee")]
HITOS_AEREO = [("booking", "Reserva confirmada", "Booking confirmed"),
               ("retiro", "Recogida de la carga", "Cargo picked up"),
               ("transporte", "Transporte terrestre", "Inland transport"),
               ("recibido", "Entrega en aerolínea", "Delivered to airline"),
               ("aduana", "Trámite aduanero", "Customs clearance"),
               ("antinarcoticos", "Revisión antinarcóticos", "Anti-narcotics inspection"),
               ("salida", "Salida del vuelo", "Flight departed"),
               ("arribo", "Llegada a destino", "Arrived at destination"),
               ("liberacion", "Liberación en destino", "Released at destination"),
               ("entrega", "Entrega al cliente", "Delivered to consignee")]
# Importación: la carga viene de afuera, el orden cambia
HITOS_IMPO_MARITIMO = [("booking", "Booking / reserva en origen", "Booking confirmed at origin"),
                       ("salida", "Zarpe en origen", "Vessel departed from origin"),
                       ("arribo", "Llegada a puerto en Colombia", "Arrived at port in Colombia"),
                       ("liberacion", "Liberación de documentos (naviera)", "Documents released by carrier"),
                       ("aduana", "Trámite aduanero (declaración de importación)", "Customs entry filed"),
                       ("antinarcoticos", "Inspección (DIAN / antinarcóticos)", "Customs / anti-narcotics inspection"),
                       ("levante", "Levante", "Customs release"),
                       ("retiro", "Retiro del contenedor del puerto", "Container picked up at port"),
                       ("transporte", "Transporte terrestre", "Inland transport"),
                       ("entrega", "Entrega al cliente", "Delivered to consignee"),
                       ("devolucion", "Devolución del contenedor vacío", "Empty container returned")]
HITOS_IMPO_AEREO = [("booking", "Reserva en origen", "Booking confirmed at origin"),
                    ("salida", "Salida del vuelo en origen", "Flight departed from origin"),
                    ("arribo", "Llegada a Colombia", "Arrived in Colombia"),
                    ("liberacion", "Liberación de la guía (aerolínea)", "Air waybill released by airline"),
                    ("aduana", "Trámite aduanero (declaración de importación)", "Customs entry filed"),
                    ("antinarcoticos", "Inspección (DIAN / antinarcóticos)", "Customs / anti-narcotics inspection"),
                    ("levante", "Levante", "Customs release"),
                    ("retiro", "Retiro de la carga del depósito", "Cargo picked up at warehouse"),
                    ("transporte", "Transporte terrestre", "Inland transport"),
                    ("entrega", "Entrega al cliente", "Delivered to consignee")]


class MovimientoDO(db.Model):
    """Ingreso (lo que se cobra al cliente) o costo (lo que se paga a proveedores) del DO."""
    id = db.Column(db.Integer, primary_key=True)
    do_id = db.Column(db.Integer, db.ForeignKey("operacion.id"), nullable=False)
    tipo = db.Column(db.String(8), default="costo")  # ingreso | costo
    concepto = db.Column(db.String(200), default="")
    proveedor_id = db.Column(db.Integer, db.ForeignKey("proveedor.id"), nullable=True)
    tercero = db.Column(db.String(160), default="")
    moneda = db.Column(db.String(3), default="COP")
    valor = db.Column(db.Float, default=0)
    factura = db.Column(db.String(60), default="")
    fecha = db.Column(db.Date, default=date.today)
    liquidado = db.Column(db.Boolean, default=False)  # cobrado (ingreso) / pagado (costo)

    do = db.relationship("Operacion", back_populates="movimientos")
    proveedor = db.relationship("Proveedor")


# ---------------------------------------------------------------- Cartera y gastos (la facturación se hace en Siigo)
CATEGORIAS_PAGO = ["Proveedor de operación", "Arriendo", "Servicios públicos", "Nómina y honorarios", "Impuestos",
                   "Bancos y financieros", "Papelería y tecnología", "Otros gastos"]


class CuentaCartera(db.Model):
    """Factura por cobrar (a un cliente) o por pagar (proveedor o gasto de la empresa), con sus abonos."""
    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(6), default="cobrar")  # cobrar | pagar
    numero = db.Column(db.String(60), default="")  # N.º de factura (en ventas, el de Siigo)
    tercero = db.Column(db.String(160), default="")
    cliente_id = db.Column(db.Integer, db.ForeignKey("cliente.id"), nullable=True)
    proveedor_id = db.Column(db.Integer, db.ForeignKey("proveedor.id"), nullable=True)
    do_id = db.Column(db.Integer, db.ForeignKey("operacion.id"), nullable=True)
    categoria = db.Column(db.String(40), default="")
    concepto = db.Column(db.String(250), default="")
    fecha = db.Column(db.Date, default=date.today)
    vence = db.Column(db.Date, nullable=True)
    moneda = db.Column(db.String(3), default="COP")
    valor = db.Column(db.Float, default=0)
    creado = db.Column(db.DateTime, default=datetime.now)

    do = db.relationship("Operacion")
    abonos = db.relationship("AbonoCartera", back_populates="cuenta", cascade="all, delete-orphan",
                             order_by="AbonoCartera.fecha, AbonoCartera.id")

    @property
    def abonado(self):
        return round(sum(a.valor or 0 for a in self.abonos), 2)

    @property
    def saldo(self):
        return round((self.valor or 0) - self.abonado, 2)

    @property
    def dias_mora(self):
        if self.saldo <= 0 or not self.vence:
            return 0
        return max(0, (date.today() - self.vence).days)

    @property
    def estado(self):
        if self.saldo <= 0:
            return "pagada"
        if self.dias_mora:
            return "vencida"
        return "parcial" if self.abonos else "pendiente"


class AbonoCartera(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cuenta_id = db.Column(db.Integer, db.ForeignKey("cuenta_cartera.id"), nullable=False)
    fecha = db.Column(db.Date, default=date.today)
    valor = db.Column(db.Float, default=0)
    nota = db.Column(db.String(160), default="")
    anticipo_id = db.Column(db.Integer, db.ForeignKey("anticipo_recibido.id"), nullable=True)  # si salió de un anticipo

    cuenta = db.relationship("CuentaCartera", back_populates="abonos")
    anticipo = db.relationship("AnticipoRecibido", back_populates="aplicaciones")


class AnticipoRecibido(db.Model):
    """Dinero que el cliente entrega antes de la factura; se aplica después a sus facturas o se devuelve."""
    id = db.Column(db.Integer, primary_key=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey("cliente.id"), nullable=True)
    tercero = db.Column(db.String(160), default="")
    fecha = db.Column(db.Date, default=date.today)
    moneda = db.Column(db.String(3), default="COP")
    valor = db.Column(db.Float, default=0)
    devuelto = db.Column(db.Float, default=0)
    do_id = db.Column(db.Integer, db.ForeignKey("operacion.id"), nullable=True)
    solicitud_id = db.Column(db.Integer, db.ForeignKey("anticipo.id"), nullable=True)  # solicitud de fondos
    nota = db.Column(db.String(200), default="")

    do = db.relationship("Operacion")
    solicitud = db.relationship("Anticipo")
    aplicaciones = db.relationship("AbonoCartera", back_populates="anticipo", order_by="AbonoCartera.fecha")

    @property
    def aplicado(self):
        return round(sum(a.valor or 0 for a in self.aplicaciones), 2)

    @property
    def disponible(self):
        return round((self.valor or 0) - self.aplicado - (self.devuelto or 0), 2)


def _soltar_de_cartera(campo, modelo=None):
    """Al borrar un cliente, proveedor o DO, sus cuentas y anticipos se conservan (con el nombre como texto)."""
    def soltar(_mapper, conexion, objeto):
        tabla = (modelo or CuentaCartera).__table__
        conexion.execute(tabla.update().where(tabla.c[campo] == objeto.id).values({campo: None}))
    return soltar


db.event.listen(Cliente, "after_delete", _soltar_de_cartera("cliente_id"))
db.event.listen(Proveedor, "after_delete", _soltar_de_cartera("proveedor_id"))
db.event.listen(Operacion, "after_delete", _soltar_de_cartera("do_id"))
db.event.listen(Cliente, "after_delete", _soltar_de_cartera("cliente_id", AnticipoRecibido))
db.event.listen(Operacion, "after_delete", _soltar_de_cartera("do_id", AnticipoRecibido))
db.event.listen(Anticipo, "after_delete", _soltar_de_cartera("solicitud_id", AnticipoRecibido))


# ---------------------------------------------------------------- Documentos del cliente (con vencimiento)
CATEGORIAS_CLIENTE = ["RUT", "Cámara de Comercio", "Mandato aduanero", "Cédula representante legal",
                      "Estados financieros", "Referencias comerciales y bancarias", "Póliza", "Registro o visto bueno",
                      "Otros"]
DIAS_AVISO_DOCUMENTO = 30


def sumar_un_anio(fecha):
    try:
        return fecha.replace(year=fecha.year + 1)
    except ValueError:  # 29 de febrero
        return fecha.replace(year=fecha.year + 1, day=28)


class DocumentoCliente(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey("cliente.id"), nullable=False)
    categoria = db.Column(db.String(60), default="Otros")
    nombre = db.Column(db.String(200), nullable=False)
    archivo = db.Column(db.String(260), nullable=False)  # ruta relativa dentro de UPLOAD_DIR
    tamano = db.Column(db.Integer, default=0)
    aprobado = db.Column(db.Date, default=date.today)
    vence = db.Column(db.Date, nullable=True)
    drive_id = db.Column(db.String(120), default="")
    drive_url = db.Column(db.String(300), default="")
    creado = db.Column(db.DateTime, default=datetime.now)

    cliente = db.relationship("Cliente", backref=db.backref(
        "documentos", cascade="all, delete-orphan", order_by="DocumentoCliente.categoria, DocumentoCliente.id"))

    @property
    def ruta(self):
        return Path(current_app.config["UPLOAD_DIR"]) / self.archivo

    @property
    def en_servidor(self):
        return bool(self.archivo) and self.ruta.is_file()

    @property
    def dias(self):
        return (self.vence - date.today()).days if self.vence else None

    @property
    def estado(self):
        if self.dias is None:
            return "vigente"
        if self.dias < 0:
            return "vencido"
        return "por_vencer" if self.dias <= DIAS_AVISO_DOCUMENTO else "vigente"


def documentos_vigentes(documentos):
    """El más reciente de cada tipo por cliente: al subir la renovación, el anterior deja de avisar."""
    ultimos = {}
    for d in documentos:
        llave = (d.cliente_id, d.categoria, d.nombre if d.categoria == "Otros" else "")
        actual = ultimos.get(llave)
        if actual is None or (d.vence or date.max, d.id) > (actual.vence or date.max, actual.id):
            ultimos[llave] = d
    return list(ultimos.values())


@db.event.listens_for(DocumentoCliente, "after_delete")
def _borrar_documento_cliente(_mapper, _conexion, doc):
    try:
        doc.ruta.unlink(missing_ok=True)
    except (OSError, RuntimeError):
        pass


class EstadoCuenta:
    """Foto al día de lo que un cliente debe y de sus anticipos sin aplicar."""

    def __init__(self, cliente):
        self.cliente = cliente
        self.facturas = sorted((c for c in CuentaCartera.query.filter_by(tipo="cobrar", cliente_id=cliente.id)
                                if c.saldo > 0), key=lambda c: (c.vence or date.max, c.id))
        self.anticipos = [a for a in AnticipoRecibido.query.filter_by(cliente_id=cliente.id)
                          .order_by(AnticipoRecibido.fecha) if a.disponible > 0]

    @property
    def numero(self):
        nombre = re.sub(r'[\\/:*?"<>|]+', " ", self.cliente.razon_social).strip()
        return f"Estado de cuenta {nombre}"

    def _sumar(self, pares):
        total = {}
        for moneda, valor in pares:
            total[moneda] = round(total.get(moneda, 0) + valor, 2)
        return total

    @property
    def saldos(self):
        return self._sumar((c.moneda, c.saldo) for c in self.facturas)

    @property
    def vencidos(self):
        return self._sumar((c.moneda, c.saldo) for c in self.facturas if c.dias_mora)

    @property
    def por_aplicar(self):
        return self._sumar((a.moneda, a.disponible) for a in self.anticipos)


class HitoDO(db.Model):
    """Etapa cumplida (o estimada) del proceso, para el seguimiento al cliente."""
    id = db.Column(db.Integer, primary_key=True)
    do_id = db.Column(db.Integer, db.ForeignKey("operacion.id"), nullable=False)
    clave = db.Column(db.String(20), nullable=False)
    fecha = db.Column(db.Date, nullable=True)  # fecha real; vacía = pendiente
    nota = db.Column(db.String(200), default="")

    do = db.relationship("Operacion", back_populates="hitos")


CATEGORIAS_DOCUMENTO = ["Booking", "Factura comercial", "Lista de empaque", "BL / Guía", "DEX / Declaración", "Certificados",
                        "Fotos", "Pagos y soportes", "Otros"]


class ArchivoDO(db.Model):
    """Documento de la carpeta digital del DO."""
    id = db.Column(db.Integer, primary_key=True)
    do_id = db.Column(db.Integer, db.ForeignKey("operacion.id"), nullable=False)
    categoria = db.Column(db.String(40), default="Otros")
    nombre = db.Column(db.String(200), nullable=False)
    archivo = db.Column(db.String(260), default="")  # vacío si ya se archivó en el PC
    tipo = db.Column(db.String(120), default="application/octet-stream")
    tamano = db.Column(db.Integer, default=0)
    usuario = db.Column(db.String(120), default="")
    creado = db.Column(db.DateTime, default=datetime.now)

    do = db.relationship("Operacion", back_populates="archivos")

    @property
    def ruta(self):
        return Path(current_app.config["UPLOAD_DIR"]) / self.archivo if self.archivo else None

    @property
    def en_servidor(self):
        return bool(self.archivo) and self.ruta.exists()


@db.event.listens_for(ArchivoDO, "after_delete")
def _borrar_documento_del_disco(_mapper, _conexion, doc):
    try:
        if doc.ruta:
            doc.ruta.unlink(missing_ok=True)
    except (OSError, RuntimeError):
        pass


def espacio_usado():
    """Bytes que ocupa todo lo que vive en el disco: base de datos, documentos, adjuntos, logo y firmas."""
    carpeta = Path(current_app.config["UPLOAD_DIR"]).parent
    if not carpeta.exists():
        return 0
    return sum(f.stat().st_size for f in carpeta.rglob("*") if f.is_file())


@db.event.listens_for(ArchivoCorreo, "after_delete")
def _borrar_archivo_del_disco(_mapper, _conexion, adjunto):
    try:
        adjunto.ruta.unlink(missing_ok=True)
    except (OSError, RuntimeError):
        pass


def siguiente_numero(modelo, prefijo, digitos=4, por_anio=True, minimo=1, campo="numero"):
    """Consecutivo siguiente: COT-0001 (global) o SF-2026-0001 (por año)."""
    columna = getattr(modelo, campo)
    base = f"{prefijo}-{date.today().year}-" if por_anio else f"{prefijo}-"
    patron = rf"^{base}(\d+)$"
    import re

    numeros = [int(m.group(1)) for (valor,) in db.session.query(columna).filter(columna.like(f"{base}%"))
               if valor and (m := re.match(patron, valor))]
    consecutivo = max([minimo - 1, *numeros]) + 1
    return f"{base}{consecutivo:0{digitos}d}"


def numero_cotizacion():
    return siguiente_numero(Cotizacion, "COT", por_anio=False, minimo=Empresa.actual().cot_siguiente or 1)


# ---------------------------------------------------------------------------
# Datos iniciales (tomados de los formatos de AMG Logistics)
# ---------------------------------------------------------------------------
IA, PU, OG = GRUPOS_ANTICIPO
# (nombre, unidad, aplica IVA, grupo en la solicitud de fondos)
CATALOGO_INICIAL = [
    ("Agenciamiento aéreo CIF 0,35% mín. 650.000", "Trámite", True, IA),
    ("Agenciamiento marítimo CIF 0,35% mín. 850.000", "Trámite", True, IA),
    ("Proceso de aduana aérea", "Trámite", True, IA),
    ("Proceso de aduana marítima", "Trámite", True, IA),
    ("Reconocimiento de la mercancía", "Servicio", True, IA),
    ("Elaboración declaración de importación (valor c/u)", "Unidad", True, IA),
    ("Elaboración certificados de origen", "Unidad", True, IA),
    ("Elaboración criterios de origen", "Unidad", True, IA),
    ("Documentación y fotocopias", "Servicio", True, IA),
    ("Gastos consolidados", "Servicio", False, IA),
    ("Descargue directo", "Servicio", False, IA),
    ("Desconsolidación 2,5% kg", "Kg", False, IA),
    ("Licencia de importación", "Trámite", False, IA),
    ("Vistos buenos otras dependencias", "Trámite", False, IA),
    ("Registro", "Trámite", False, IA),
    ("Formularios", "Unidad", False, IA),
    ("Creación clientes VUCE", "Trámite", True, IA),
    ("Flete aéreo", "Kg", False, PU),
    ("Flete marítimo", "Contenedor", False, PU),
    ("Flete terrestre", "Viaje", False, PU),
    ("Inland", "Viaje", False, PU),
    ("Cargue y descargue", "Servicio", False, PU),
    ("Liberación", "Servicio", False, PU),
    ("Manejo + liberación naviera", "Servicio", False, PU),
    ("Manejo aerolínea 6% kg", "Kg", False, PU),
    ("Manejos en puerto", "Servicio", False, PU),
    ("Gastos portuarios", "Servicio", False, PU),
    ("Gastos naviera", "Servicio", False, PU),
    ("Gastos en origen", "Servicio", False, PU),
    ("Gastos en destino", "Servicio", False, PU),
    ("Gastos operativos Cartagena", "Servicio", False, PU),
    ("Handling", "Servicio", False, PU),
    ("Bodegajes", "Día", False, PU),
    ("Depósito aduanero autorizado", "Día", False, PU),
    ("Depósito contenedor", "Día", False, PU),
    ("Traslado a depósito", "Viaje", False, PU),
    ("Uso instalaciones", "Servicio", False, PU),
    ("Día adicional en destino", "Día", False, PU),
    ("Emisión BL", "Unidad", False, PU),
    ("ENS + ACD", "Servicio", False, PU),
    ("Revisión antinarcóticos", "Servicio", False, PU),
    ("Entrega POD Manzanillo – Panamá", "Servicio", False, PU),
    ("Manejos DAP Panamá", "Servicio", False, PU),
    ("Póliza de seguro", "Servicio", False, OG),
    ("Logística y coordinación", "Servicio", True, OG),
    ("Movimientos bancarios", "Servicio", False, OG),
    ("Movimientos", "Servicio", False, OG),
    ("Endoso", "Servicio", False, OG),
    ("Papelería", "Servicio", False, OG),
    ("Etiquetado termofijado", "Unidad", True, OG),
    ("Tributos aduaneros DIAN", "Servicio", False, OG),
    ("Sanciones", "Servicio", False, OG),
]

DATOS_EMPRESA = {
    "nombre": "AMG LOGISTICS SAS",
    "nit": "901100033-0",
    "web": "https://amglogisticsco.com/",
    "direccion": "Transversal 42 No. 3-14 Piso 1",
    "ciudad": "Bogotá D.C.",
    "telefono": "+57 310 800 0481",
    "email": "comercial@amglogisticsco.com",
    "eslogan": "Soluciones integrales de transporte y logística",
    "datos_bancarios": "Cuenta de ahorros Davivienda N.º 108900181331\nA nombre de AMG LOGISTICS SAS",
    "pie_anticipo": "En el momento de realizar la transferencia, favor comunicarse con nosotros "
                    "para suministrarle el tipo de cambio del día.",
}

CONDICIONES_INICIALES = (
    "Esta cotización está sujeta a disponibilidad y confirmación de los proveedores al momento de la aceptación.\n"
    "Las tarifas de fletes internacionales pueden estar sujetas a cambios por parte de las navieras, aerolíneas o proveedores.\n"
    "Los tiempos de tránsito son estimados y pueden variar por condiciones operativas, climáticas o aduaneras.\n"
    "Los servicios no incluidos en esta cotización serán cotizados por separado.\n"
    "Gastos, impuestos, aranceles, bodegajes, demoras, inspecciones u otros conceptos no especificados serán asumidos según corresponda.\n"
    "Se tomará el mayor peso entre el peso físico y el peso volumétrico; cualquier fracción de kg se aproximará.\n"
    "Sujeta a cambios según peso físico, peso volumétrico, tipo de servicio, fecha del envío, origen, destino y tasa de cambio (TRM). "
    "El porcentaje del cargo por combustible varía cada mes.\n"
    "El cliente es responsable de diligenciar en la guía de transporte la descripción y posición arancelaria de la mercancía.\n"
    "Pueden causarse cargos adicionales si el origen o destino es considerado área remota; se liquidarán en destino.\n"
    "Las exportaciones con valor declarado superior a USD 5.000 requieren proceso de exportación ordinaria con agente de aduanas, "
    "con costos adicionales no incluidos.\n"
    "Las tarifas no incluyen costos de aduana, liberación o impuestos en destino en caso de presentarse."
)

NOTA_TARIFAS = (
    "Las tarifas NO incluyen IVA. Nuestros servicios están gravados con IVA del 19% y los pagos a terceros "
    "con el gravamen a movimientos financieros del 4x1000."
)

CUMPLE_ASUNTO = "¡Feliz cumpleaños, {nombre}!"
CUMPLE_MENSAJE = (
    "Estimado(a) {nombre}:\n\n"
    "En nombre de todo el equipo de {empresa}, le deseamos un muy feliz cumpleaños. "
    "Que este nuevo año esté lleno de salud, éxitos y grandes logros.\n\n"
    "Gracias por su confianza. Es un gusto acompañarle en cada operación.\n\n"
    "Cordial saludo,"
)
CUMPLE_ASUNTO_EN = "Happy birthday, {nombre}!"
CUMPLE_MENSAJE_EN = (
    "Dear {nombre},\n\n"
    "On behalf of the whole {empresa} team, we wish you a very happy birthday. "
    "May this new year bring you health, success and great achievements.\n\n"
    "Thank you for your trust. It is a pleasure to support you in every shipment.\n\n"
    "Best regards,"
)

LOGO_INICIAL = Path(__file__).parent / "static" / "marca" / "logo.png"


def asegurar_columnas():
    """Agrega a SQLite las columnas nuevas de los modelos (migración simple, sin borrar datos)."""
    inspector = inspect(db.engine)
    for tabla in db.metadata.sorted_tables:
        if not inspector.has_table(tabla.name):
            continue
        existentes = {c["name"] for c in inspector.get_columns(tabla.name)}
        for columna in tabla.columns:
            if columna.name in existentes:
                continue
            tipo = columna.type.compile(db.engine.dialect)
            defecto = ""
            if columna.default is not None and columna.default.is_scalar:
                valor = columna.default.arg
                valor = int(valor) if isinstance(valor, bool) else valor
                defecto = f" DEFAULT {valor!r}" if isinstance(valor, str) else f" DEFAULT {valor}"
            with db.engine.begin() as conexion:
                conexion.execute(text(f'ALTER TABLE "{tabla.name}" ADD COLUMN "{columna.name}" {tipo}{defecto}'))


# Servicios de la hoja "Servicios" del Excel de AMG: (código, nombre, categoría, unidad, descripción, IVA, grupo)
SERVICIOS_AMG = [
    ("SER-001", "Flete marítimo", "Marítimo", "Contenedor", "Transporte marítimo internacional", False, PU),
    ("SER-002", "Flete aéreo", "Aéreo", "Kg", "Transporte aéreo internacional", False, PU),
    ("SER-003", "Transporte terrestre", "Terrestre", "Viaje", "Transporte nacional", False, PU),
    ("SER-004", "Manejo / documentación", "Logística", "Servicio", "Gastos de manejo y documentación", True, OG),
    ("SER-005", "Agenciamiento aduanero", "Aduanas", "Servicio", "Servicios de aduana", True, IA),
    ("SER-006", "Almacenamiento", "Almacenamiento", "Día", "Almacenamiento de mercancía", False, PU),
    ("SER-007", "Etiquetado SIC", "Cumplimiento", "Unidad", "Etiquetado para cumplimiento", True, OG),
    ("SER-008", "Certificado de origen", "Comercio exterior", "Documento", "Elaboración de criterios/certificados", True, IA),
    ("SER-009", "Cargue y descargue", "Procesos logísticos", "Servicio", "Llenado y vaciado de contenedores o camiones", False, PU),
    ("SER-010", "Manejos en puerto", "Gastos portuarios", "Servicio", "Manejos de movilización y bodegajes", True, PU),
    ("SER-011", "Pólizas de seguro", "Logística", "Documento", "Póliza de seguro", False, OG),
    ("SER-012", "Revisión antinarcóticos", "Policía antinarcóticos", "Servicio", "Revisión por parte de la Policía Antinarcóticos", False, PU),
    ("SER-013", "Reconocimiento de mercancía", "Agencia de aduanas", "Servicio", "Inspección previa a la exportación", True, IA),
    ("SER-014", "Acompañamiento inspección DIAN", "Agencia de aduanas", "Servicio", "Inspección física DIAN", True, IA),
    ("SER-015", "Acompañamiento inspección narcóticos", "Agencia de aduanas", "Servicio", "Inspección física Policía Antinarcóticos", True, IA),
    ("SER-016", "Fuel surcharge", "Aerolínea", "Servicio", "Recargo por combustible", False, PU),
    ("SER-017", "Security surcharge", "Aerolínea", "Servicio", "Recargo por seguridad", False, PU),
    ("SER-018", "Emisión guía aérea", "Agente de carga", "Servicio", "Elaboración de la guía aérea", False, PU),
    ("SER-019", "Recolección", "Agente de carga", "Servicio", "Transporte de recogida", False, PU),
    ("SER-020", "Manejos origen", "Agente de carga", "Servicio", "Manejos en origen", False, PU),
    ("SER-021", "Collect fee", "Aerolínea", "Servicio", "Manejos aerolínea", False, PU),
    ("SER-022", "Trámites aduana", "Agencia de aduanas", "Servicio", "Trámites de aduana en origen", False, IA),
    ("SER-023", "Gastos destino", "Aerolínea", "Servicio", "Manejos aerolínea en destino", False, PU),
]


def _clave(texto):
    import unicodedata
    sin_tildes = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    return " ".join(sin_tildes.lower().split())


def asignar_codigos():
    """Da código a clientes (CLI-0001), servicios (SER-001) y tarifas (TAR-0001) que no lo tengan."""
    for modelo, prefijo, digitos in ((Cliente, "CLI", 4), (Servicio, "SER", 3), (Tarifa, "TAR", 4),
                                     (Proveedor, "PRV", 4)):
        for objeto in modelo.query.filter((modelo.codigo == "") | (modelo.codigo.is_(None))).order_by(modelo.id):
            objeto.codigo = siguiente_numero(modelo, prefijo, digitos=digitos, por_anio=False, campo="codigo")
            db.session.flush()


def asegurar_servicios_amg():
    existentes = {_clave(s.nombre): s for s in Servicio.query.all()}
    codigos = {s.codigo for s in existentes.values() if s.codigo}
    for codigo, nombre, categoria, unidad, descripcion, iva, grupo in SERVICIOS_AMG:
        servicio = existentes.get(_clave(nombre))
        if servicio is None:
            servicio = Servicio(nombre=nombre, unidad=unidad, descripcion=descripcion, aplica_iva=iva, grupo=grupo)
            db.session.add(servicio)
        if not servicio.codigo and codigo not in codigos:
            servicio.codigo = codigo
            codigos.add(codigo)
        servicio.categoria = servicio.categoria or categoria
    db.session.flush()


def obtener_proveedor(nombre, servicio=None):
    """Proveedor por nombre (sin distinguir mayúsculas/tildes); lo crea si no existe."""
    nombre = " ".join((nombre or "").split())
    if not nombre:
        return None
    clave = _clave(nombre)
    for p in Proveedor.query.all():
        if _clave(p.nombre) == clave:
            return p
    empresa = Empresa.query.first()
    tipo = "Servicio propio" if empresa and _clave(empresa.nombre) == clave else tipo_proveedor_sugerido(servicio)
    proveedor = Proveedor(nombre=nombre, tipo=tipo)
    db.session.add(proveedor)
    db.session.flush()
    return proveedor


def vincular_proveedores():
    """Convierte el texto de proveedor de las tarifas en fichas del Directorio."""
    for tarifa in Tarifa.query.filter(Tarifa.proveedor_id.is_(None), Tarifa.proveedor != "").all():
        proveedor = obtener_proveedor(tarifa.proveedor, tarifa.servicio)
        if proveedor:
            tarifa.proveedor_id = proveedor.id
    db.session.flush()


def sembrar_datos():
    # Si hay usuarios pero ningún administrador (bases anteriores), el primero pasa a serlo.
    if Usuario.query.count() and not Usuario.query.filter_by(rol="admin").count():
        Usuario.query.order_by(Usuario.id).first().rol = "admin"
    empresa = Empresa.actual()
    if not empresa.direccion and not empresa.nit:
        for campo, valor in DATOS_EMPRESA.items():
            if campo == "nombre" and empresa.nombre not in ("", "Mi Empresa"):
                continue
            setattr(empresa, campo, valor)
    for campo, valor in (("condiciones", CONDICIONES_INICIALES), ("nota_tarifas", NOTA_TARIFAS),
                         ("cumple_asunto", CUMPLE_ASUNTO), ("cumple_mensaje", CUMPLE_MENSAJE)):
        if not getattr(empresa, campo):
            setattr(empresa, campo, valor)
    if not empresa.logo and LOGO_INICIAL.exists():
        destino = Path(current_app.config["UPLOAD_DIR"]) / "logo.png"
        shutil.copyfile(LOGO_INICIAL, destino)
        empresa.logo = "logo.png"
    if Servicio.query.count() == 0:
        for nombre, unidad, iva, grupo in CATALOGO_INICIAL:
            db.session.add(Servicio(nombre=nombre, unidad=unidad, aplica_iva=iva, grupo=grupo))
        db.session.flush()
    if (empresa.catalogo_version or 0) < 1:
        asegurar_servicios_amg()
        empresa.catalogo_version = 1
    vincular_proveedores()
    asignar_codigos()
    db.session.commit()
