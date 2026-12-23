"""Copias de seguridad: Excel legible + base de datos completa, y envío automático por correo."""
import io
import sqlite3
import tempfile
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

from flask import current_app

from .. import db
from ..models import Empresa

LIMITE_ADJUNTOS = 20 * 1024 * 1024  # lo que aceptan la mayoría de servidores de correo
FRECUENCIAS = {"": "Desactivada", "semanal": "Cada semana", "quincenal": "Cada 15 días", "mensual": "Cada mes"}
DIAS = {"semanal": 7, "quincenal": 14, "mensual": 30}


def _hoja(libro, titulo, encabezado, filas):
    from openpyxl.styles import Font, PatternFill

    hoja = libro.create_sheet(titulo)
    hoja.append(encabezado)
    for celda in hoja[1]:
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor="373435")
    for fila in filas:
        hoja.append([("" if v is None else v) for v in fila])
    for i, _ in enumerate(encabezado):
        letra = hoja.cell(row=1, column=i + 1).column_letter
        hoja.column_dimensions[letra].width = 18
    hoja.freeze_panes = "A2"


def excel():
    """(nombre, bytes) del Excel con toda la información."""
    import openpyxl

    from ..models import (Anticipo, Cliente, Correo, Cotizacion, DocumentoTransporte, Operacion, Proveedor, Servicio,
                          Tarifa)

    libro = openpyxl.Workbook()
    libro.remove(libro.active)
    _hoja(libro, "Clientes", ["Código", "Razón social", "NIT", "Tratamiento", "Contacto", "Cargo", "Correo", "CC",
                              "Celular", "Tel. empresa", "Dirección", "Ciudad", "País", "Cumpleaños", "Activo", "Notas"],
          [[c.codigo, c.razon_social, c.nit, c.tratamiento, c.contacto_nombre, c.cargo, c.email, c.email_cc, c.telefono,
            c.telefono_empresa, c.direccion, c.ciudad, c.pais, c.fecha_nacimiento, "Sí" if c.activo else "No", c.notas]
           for c in Cliente.query.order_by(Cliente.codigo)])
    _hoja(libro, "Directorio", ["Código", "Nombre", "Tipo", "NIT", "Código IATA/SCAC", "Prefijo guía", "Contacto",
                                "Correo", "Celular", "Dirección", "Ciudad", "País", "Red", "Cobertura", "Activo"],
          [[p.codigo, p.nombre, p.tipo, p.nit, p.codigo_iata, p.prefijo_awb, p.contacto_nombre, p.email, p.telefono,
            p.direccion, p.ciudad, p.pais, p.red, p.cobertura, "Sí" if p.activo else "No"]
           for p in Proveedor.query.order_by(Proveedor.codigo)])
    _hoja(libro, "Servicios", ["Código", "Nombre", "Categoría", "Grupo", "Unidad", "Precio", "IVA", "Activo"],
          [[s.codigo, s.nombre, s.categoria, s.grupo, s.unidad, s.precio, "Sí" if s.aplica_iva else "No",
            "Sí" if s.activo else "No"] for s in Servicio.query.order_by(Servicio.codigo)])
    _hoja(libro, "Tarifas", ["Código", "Servicio", "Cliente", "Proceso", "Origen", "Destino", "Proveedor", "Moneda",
                             "Valor", "Desde", "Hasta", "Estado"],
          [[t.codigo, t.servicio.nombre if t.servicio else "", t.cliente.razon_social if t.cliente else "Todos", t.proceso,
            t.origen, t.destino, t.proveedor, t.moneda, t.valor, t.vigencia_desde, t.vigencia_hasta, t.estado]
           for t in Tarifa.query.order_by(Tarifa.codigo)])
    cots = Cotizacion.query.order_by(Cotizacion.id).all()
    _hoja(libro, "Cotizaciones", ["Número", "Fecha", "Cliente", "Estado", "Operación", "Modalidad", "Origen", "Destino",
                                  "Moneda", "Subtotal", "Impuestos", "Total", "Ejecutivo"],
          [[c.numero, c.fecha, c.cliente.razon_social, c.estado, c.tipo_operacion, c.modalidad, c.origen, c.destino,
            c.moneda, c.subtotal, c.iva, c.total, c.ejecutivo] for c in cots])
    _hoja(libro, "Ítems cotización", ["Cotización", "Descripción", "Cantidad", "Unidad", "Precio", "Total", "IVA"],
          [[c.numero, i.descripcion, i.cantidad, i.unidad, i.precio, i.total, "Sí" if i.aplica_iva else "No"]
           for c in cots for i in c.items])
    _hoja(libro, "DO", ["Número", "Apertura", "Cliente", "Cotización", "Tipo", "Modalidad", "Origen", "Destino",
                        "Mercancía", "Transportista", "BL / guía", "Contenedores", "ETA", "Estado", "Cierre", "Responsable"],
          [[o.numero, o.fecha_apertura, o.cliente.razon_social, o.cotizacion.numero if o.cotizacion else "",
            o.tipo_operacion, o.modalidad, o.origen, o.destino, o.mercancia, o.transportista, o.doc_transporte,
            o.contenedores, o.eta, o.estado, o.fecha_cierre, o.responsable] for o in Operacion.query.order_by(Operacion.id)])
    _hoja(libro, "Solicitudes de fondos", ["Número", "Fecha", "Cliente", "DO", "Cotización", "Moneda", "Total",
                                           "Fecha límite", "Estado"],
          [[a.numero, a.fecha, a.cliente.razon_social, a.do_numero, a.cotizacion.numero if a.cotizacion else "",
            a.moneda, a.monto, a.fecha_limite, a.estado] for a in Anticipo.query.order_by(Anticipo.id)])
    _hoja(libro, "Guías y BL", ["Tipo", "Número", "Master", "DO", "Transportista", "Origen", "Destino", "Vuelo / buque",
                                "Piezas", "Peso kg", "Volumen m³", "Embarcador", "Consignatario", "Estado"],
          [[g.sigla, g.numero, g.master.numero if g.master else "", g.do.numero if g.do else "", g.transportista,
            g.origen_codigo or g.origen, g.destino_codigo or g.destino, g.vuelo, g.piezas, g.peso_bruto, g.volumen_m3,
            g.embarcador, g.consignatario, g.estado] for g in DocumentoTransporte.query.order_by(DocumentoTransporte.id)])
    _hoja(libro, "Correos enviados", ["Fecha", "Para", "Asunto", "Tipo"],
          [[c.enviado_en, c.para, c.asunto, c.tipo] for c in Correo.query.filter_by(estado="enviado").order_by(Correo.id)])
    from ..models import CuentaCartera

    cuentas = CuentaCartera.query.order_by(CuentaCartera.id).all()
    _hoja(libro, "Cartera y gastos", ["Tipo", "A quién", "Factura", "Categoría", "Concepto", "DO", "Fecha", "Vence",
                                      "Moneda", "Valor", "Abonado", "Saldo", "Estado"],
          [["Por cobrar" if c.tipo == "cobrar" else "Por pagar", c.tercero, c.numero, c.categoria, c.concepto,
            c.do.numero if c.do else "", c.fecha, c.vence, c.moneda, c.valor, c.abonado, c.saldo, c.estado]
           for c in cuentas])
    _hoja(libro, "Abonos", ["A quién", "Factura", "Fecha", "Valor", "Moneda", "Nota"],
          [[c.tercero, c.numero, a.fecha, a.valor, c.moneda, a.nota] for c in cuentas for a in c.abonos])
    from ..models import AnticipoRecibido

    _hoja(libro, "Anticipos recibidos", ["Cliente", "Fecha", "Moneda", "Recibido", "Aplicado", "Devuelto",
                                         "Disponible", "DO", "Detalle"],
          [[a.tercero, a.fecha, a.moneda, a.valor, a.aplicado, a.devuelto, a.disponible, a.do.numero if a.do else "", a.nota]
           for a in AnticipoRecibido.query.order_by(AnticipoRecibido.id)])
    from ..models import DocumentoCliente

    _hoja(libro, "Documentos de clientes", ["Cliente", "Tipo", "Archivo", "Aprobado", "Vence", "Estado"],
          [[d.cliente.razon_social, d.categoria, d.nombre, d.aprobado, d.vence, d.estado]
           for d in DocumentoCliente.query.order_by(DocumentoCliente.cliente_id)])
    salida = io.BytesIO()
    libro.save(salida)
    return f"Copia {Empresa.actual().nombre} {datetime.now():%Y-%m-%d}.xlsx", salida.getvalue()


def base_de_datos():
    """(nombre, bytes) de la copia exacta de la base SQLite, o None si no es SQLite."""
    if db.engine.url.get_backend_name() != "sqlite" or not db.engine.url.database:
        return None
    with tempfile.TemporaryDirectory() as carpeta:
        destino_ruta = Path(carpeta) / "copia.db"
        with sqlite3.connect(db.engine.url.database) as fuente, sqlite3.connect(destino_ruta) as destino:
            fuente.backup(destino)  # copia consistente aunque la app esté en uso
            destino.execute("UPDATE empresa SET drive_token = ''")  # el permiso de Drive no viaja en la copia
            destino.commit()
            destino.execute("VACUUM")
        contenido = destino_ruta.read_bytes()
    return f"gestor-comercial {datetime.now():%Y-%m-%d}.db", contenido


def toca_enviar(empresa, ahora=None):
    if not empresa.copia_frecuencia or not empresa.copia_correo:
        return False
    if not empresa.copia_ultima:
        return True
    return ((ahora or datetime.now()) - empresa.copia_ultima).days >= DIAS.get(empresa.copia_frecuencia, 14)


def enviar_por_correo():
    """Envía la copia al correo configurado. Devuelve (ok, mensaje)."""
    from . import correo as servicio_correo

    empresa = Empresa.actual()
    destinos = servicio_correo._lista(empresa.copia_correo)
    if not destinos:
        return False, "Escribe primero el correo al que llega la copia."
    cfg = current_app.config
    remitente = cfg["SMTP_REMITENTE"] or empresa.email
    adjuntos = [excel()]
    base = base_de_datos()
    nota = ""
    if base and len(base[1]) + len(adjuntos[0][1]) <= LIMITE_ADJUNTOS:
        adjuntos.append(base)
    elif base:
        nota = ("\n\nLa copia completa de la base de datos supera el tamaño permitido por correo: "
                "descárgala desde Configuración → Copia de seguridad.")
    msg = EmailMessage()
    msg["From"] = formataddr((empresa.nombre, remitente))
    msg["To"] = ", ".join(destinos)
    msg["Subject"] = f"Copia de seguridad {empresa.nombre} – {datetime.now():%d/%m/%Y}"
    msg.set_content(
        f"Copia de seguridad automática del Gestor comercial ({datetime.now():%d/%m/%Y %H:%M}).\n\n"
        "Adjuntos:\n- Excel con clientes, directorio, tarifas, cotizaciones, DO, solicitudes de fondos y guías.\n"
        + ("- Base de datos completa (.db), para restaurar la app si hiciera falta.\n" if len(adjuntos) > 1 else "")
        + nota + "\n\nGuarda este correo; no lo borres.")
    for nombre, contenido in adjuntos:
        tipo = ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet") if nombre.endswith(".xlsx") \
            else ("application", "octet-stream")
        msg.add_attachment(contenido, maintype=tipo[0], subtype=tipo[1], filename=nombre)
    try:
        if cfg["SMTP_MODO"] == "smtp":
            servicio_correo._enviar_smtp(msg, [])
        else:
            bandeja = Path(cfg["BANDEJA_PRUEBA"])
            bandeja.mkdir(parents=True, exist_ok=True)
            (bandeja / f"{datetime.now():%Y%m%d-%H%M%S}-copia.eml").write_bytes(bytes(msg))
    except Exception as exc:  # noqa: BLE001 - se informa en pantalla y en el registro
        current_app.logger.error("No se pudo enviar la copia de seguridad: %s", exc)
        return False, f"No se pudo enviar la copia: {exc}"
    empresa.copia_ultima = datetime.now()
    db.session.commit()
    return True, f"Copia de seguridad enviada a {', '.join(destinos)}."


def enviar_si_toca():
    """Tarea diaria: envía la copia cuando se cumple la frecuencia elegida."""
    empresa = Empresa.actual()
    if toca_enviar(empresa):
        enviar_por_correo()
