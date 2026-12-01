from pathlib import Path

from flask import Blueprint, current_app, flash, redirect, render_template, request, send_from_directory, url_for

from .. import db
from ..models import MONEDAS, Empresa
from . import a_numero
from .usuarios import solo_admin

bp = Blueprint("configuracion", __name__, url_prefix="/configuracion")

EXTENSIONES_LOGO = {".png", ".jpg", ".jpeg", ".svg"}
CAMPOS = ["nombre", "nit", "direccion", "ciudad", "telefono", "email", "web", "eslogan", "condiciones",
          "nota_tarifas", "datos_bancarios", "pie_anticipo", "firma_correo", "cumple_asunto", "cumple_mensaje"]


@bp.route("/", methods=["GET", "POST"])
@solo_admin
def empresa():
    emp = Empresa.actual()
    if request.method == "POST":
        for campo in CAMPOS:
            setattr(emp, campo, request.form.get(campo, "").strip())
        emp.moneda = request.form.get("moneda", "COP")
        emp.iva_pct = a_numero(request.form.get("iva_pct"), 19)
        emp.validez_dias = request.form.get("validez_dias", type=int) or 15
        emp.anticipo_pct = a_numero(request.form.get("anticipo_pct"), 50)
        for campo, defecto in (("color", "#373435"), ("color_acento", "#ED3237")):
            color = request.form.get(campo, "").strip()
            setattr(emp, campo, color if color.startswith("#") and len(color) in (4, 7) else defecto)
        emp.cumple_auto_envio = request.form.get("cumple_auto_envio") == "1"
        emp.cot_siguiente = max(1, request.form.get("cot_siguiente", type=int) or 1)
        emp.hija_numero = "consecutivo" if request.form.get("hija_numero") == "consecutivo" else "do"
        do_siguiente = max(1, request.form.get("do_siguiente", type=int) or 1)
        if do_siguiente != (emp.do_siguiente or 1) or emp.do_anio is None:
            from datetime import date

            emp.do_siguiente, emp.do_anio = do_siguiente, date.today().year

        logo = request.files.get("logo")
        if logo and logo.filename:
            extension = Path(logo.filename).suffix.lower()
            if extension not in EXTENSIONES_LOGO:
                flash("El logo debe ser PNG, JPG o SVG.", "error")
            else:
                nombre = f"logo{extension}"
                logo.save(Path(current_app.config["UPLOAD_DIR"]) / nombre)
                emp.logo = nombre
        if request.form.get("quitar_logo") == "1":
            emp.logo = ""
        db.session.commit()
        flash("Configuración guardada.", "ok")
        return redirect(url_for("configuracion.empresa"))

    cfg = current_app.config
    smtp = {
        "modo": cfg["SMTP_MODO"], "host": cfg["SMTP_HOST"], "puerto": cfg["SMTP_PORT"],
        "usuario": cfg["SMTP_USUARIO"], "remitente": cfg["SMTP_REMITENTE"] or emp.email,
        "seguridad": cfg["SMTP_SEGURIDAD"], "bandeja": cfg["BANDEJA_PRUEBA"],
    }
    return render_template("configuracion.html", e=emp, monedas=MONEDAS, smtp=smtp,
                           hora=cfg["CUMPLE_HORA"], zona=cfg["ZONA_HORARIA"])


@bp.route("/logo")
def logo():
    emp = Empresa.actual()
    return send_from_directory(current_app.config["UPLOAD_DIR"], emp.logo) if emp.logo else ("", 404)


@bp.route("/importar", methods=["GET", "POST"])
@solo_admin
def importar():
    if request.method == "POST":
        archivo = request.files.get("archivo")
        if not archivo or Path(archivo.filename or "").suffix.lower() not in (".xlsx", ".xlsm"):
            flash("Selecciona un archivo .xlsx o .xlsm.", "error")
            return redirect(request.url)
        from ..services.importar_excel import importar as importar_libro

        try:
            r = importar_libro(archivo.stream, incluir_cotizaciones=request.form.get("cotizaciones") == "1")
        except Exception as exc:  # archivo dañado o con otro formato
            db.session.rollback()
            current_app.logger.exception("Error importando Excel")
            flash(f"No se pudo leer el archivo: {exc}", "error")
            return redirect(request.url)
        flash(f"Importación lista: {r['clientes']} clientes, {r['servicios']} servicios, {r['tarifas']} tarifas y "
              f"{r['cotizaciones']} cotizaciones nuevas (lo existente se actualizó).", "ok")
        if r["omitidas"]:
            flash("Omitidas: " + ", ".join(r["omitidas"][:10]), "error")
        return redirect(url_for("tarifas.lista"))
    return render_template("importar_excel.html")


# ----------------------------------------------------------------- Copia de seguridad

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


@bp.route("/copia.xlsx")
@solo_admin
def copia_excel():
    """Toda la información en un Excel legible (una hoja por módulo)."""
    import io
    from datetime import datetime

    import openpyxl
    from flask import Response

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
    salida = io.BytesIO()
    libro.save(salida)
    nombre = f"Copia {Empresa.actual().nombre} {datetime.now():%Y-%m-%d}.xlsx"
    return Response(salida.getvalue(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


@bp.route("/copia.db")
@solo_admin
def copia_base():
    """Copia exacta de la base de datos (para restaurar la app tal cual)."""
    import sqlite3
    import tempfile
    from datetime import datetime

    from flask import send_file

    origen = db.engine.url.database
    if not origen or db.engine.url.get_backend_name() != "sqlite":
        flash("La copia completa solo está disponible con base de datos SQLite.", "error")
        return redirect(url_for("configuracion.empresa"))
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    with sqlite3.connect(origen) as fuente, sqlite3.connect(tmp.name) as destino:
        fuente.backup(destino)  # copia consistente aunque la app esté en uso
    return send_file(tmp.name, as_attachment=True,
                     download_name=f"gestor-comercial {datetime.now():%Y-%m-%d}.db", mimetype="application/octet-stream")
