"""Guías aéreas (AWB / MAWB / HAWB), BL (BL / MBL / HBL), números de guía y manifiestos de carga."""
import io
from datetime import date

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import or_

from .. import db
from ..models import (DOC_AEREOS, DOC_HIJOS, DOC_MASTER, ESTADOS_DOCUMENTO, TIPOS_DOCUMENTO, DocumentoTransporte,
                      Empresa, NumeroGuia, Operacion, Proveedor, digito_awb, normalizar_awb, numero_hija)
from ..services import pdf
from . import a_fecha, a_numero, obtener

bp = Blueprint("guias", __name__, url_prefix="/guias")

CAMPOS_TEXTO = ["numero", "transportista", "lugar_emision", "embarcador", "embarcador_cuenta", "consignatario",
                "consignatario_cuenta", "notificar", "agente", "agente_iata", "agente_cuenta", "contabilidad",
                "referencia", "origen", "origen_codigo", "destino", "destino_codigo", "ruta", "primer_transportista",
                "vuelo", "vuelo2", "lugar_recibo", "lugar_entrega", "valor_transporte", "valor_aduana", "seguro",
                "manejo", "unidad_peso", "clase_tarifa", "item_mercancia", "descripcion", "marcas", "contenedores",
                "otros_cargos", "notas", "dimensiones"]
CAMPOS_NUMERO = ["peso_bruto", "peso_cobrable", "tarifa", "volumen_m3", "cargos_agente", "cargos_transportista",
                 "cargo_valoracion", "impuesto"]
CONSOLIDADO = {"mawb": "CONSOLIDATION AS PER ATTACHED MANIFEST",
               "mbl": "CONSOLIDATED CARGO AS PER ATTACHED MANIFEST"}


def _transportistas(aereo):
    return Proveedor.query.filter(Proveedor.activo.is_(True), Proveedor.tipo == ("Aerolínea" if aereo else "Naviera")) \
        .order_by(Proveedor.nombre).all()


def _datos_empresa():
    e = Empresa.actual()
    lineas = [e.nombre, e.direccion, ", ".join(x for x in (e.ciudad, "COLOMBIA") if x),
              f"NIT {e.nit}" if e.nit else "", e.telefono]
    return "\n".join(l for l in lineas if l).upper()


def _datos_proveedor(p):
    lineas = [p.nombre, p.direccion, ", ".join(x for x in (p.ciudad, p.pais) if x), f"TAX ID {p.nit}" if p.nit else "",
              p.telefono_empresa or p.telefono]
    return "\n".join(l for l in lineas if l).upper()


def _partes_directorio():
    """Clientes y agentes/proveedores para llenar embarcador, consignatario y notify."""
    from ..models import Cliente

    clientes = [{"grupo": "Clientes", "nombre": c.razon_social, "texto": _datos_cliente(c)}
                for c in Cliente.query.filter_by(activo=True).order_by(Cliente.razon_social)]
    otros = [{"grupo": "Agentes internacionales" if p.es_agente else "Proveedores", "nombre": p.nombre,
              "texto": _datos_proveedor(p)}
             for p in Proveedor.query.filter(Proveedor.activo.is_(True), Proveedor.tipo.notin_(["Aerolínea", "Naviera"]))
             .order_by(Proveedor.nombre)]
    return [{"grupo": "Mi empresa", "nombre": Empresa.actual().nombre, "texto": _datos_empresa()}] + clientes + \
        sorted(otros, key=lambda x: (x["grupo"] != "Agentes internacionales", x["nombre"]))


def _datos_cliente(c):
    lineas = [c.razon_social, c.direccion, ", ".join(x for x in (c.ciudad, c.pais) if x),
              f"NIT {c.nit}" if c.nit else "", c.telefono_empresa or c.telefono]
    return "\n".join(l for l in lineas if l).upper()


# ----------------------------------------------------------------- Lista

@bp.route("/")
def lista():
    modo = request.args.get("modo", "aereo")
    q = request.args.get("q", "").strip()
    estado = request.args.get("estado", "")
    tipos = DOC_AEREOS if modo == "aereo" else ("bl", "mbl", "hbl")
    consulta = DocumentoTransporte.query.filter(DocumentoTransporte.tipo.in_(tipos))
    if q:
        patron = f"%{q}%"
        consulta = consulta.filter(or_(DocumentoTransporte.numero.ilike(patron),
                                       DocumentoTransporte.embarcador.ilike(patron),
                                       DocumentoTransporte.consignatario.ilike(patron),
                                       DocumentoTransporte.transportista.ilike(patron),
                                       DocumentoTransporte.destino.ilike(patron),
                                       DocumentoTransporte.vuelo.ilike(patron),
                                       DocumentoTransporte.do.has(Operacion.numero.ilike(patron))))
    if estado:
        consulta = consulta.filter(DocumentoTransporte.estado == estado)
    documentos = consulta.order_by(DocumentoTransporte.id.desc()).all()
    disponibles = NumeroGuia.query.filter(NumeroGuia.documento_id.is_(None), NumeroGuia.anulado.is_(False)).count()
    return render_template("guias/lista.html", documentos=documentos, modo=modo, q=q, estado=estado,
                           estados=ESTADOS_DOCUMENTO, tipos=TIPOS_DOCUMENTO, disponibles=disponibles)


# ----------------------------------------------------------------- Crear / editar

def _prellenar(doc, op, master):
    e = Empresa.actual()
    doc.agente = f"{e.nombre}\n{e.ciudad or 'BOGOTA'}".upper()
    doc.lugar_emision = (e.ciudad or "BOGOTA").upper()
    if master:
        doc.master_id = master.id
        for campo in ("transportista_id", "transportista", "origen", "origen_codigo", "destino", "destino_codigo",
                      "ruta", "primer_transportista", "vuelo", "vuelo2", "lugar_recibo", "lugar_entrega", "moneda"):
            setattr(doc, campo, getattr(master, campo))
    if op:
        doc.do_id = op.id
        cliente = _datos_cliente(op.cliente)
        if op.tipo_operacion == "Importación":
            doc.consignatario = cliente
        else:
            doc.embarcador = cliente
        doc.descripcion = (op.mercancia or "").upper()
        doc.contenedores = op.contenedores or ""
        if not master:
            doc.origen, doc.destino = (op.origen or "").upper(), (op.destino or "").upper()
            if op.transportista:
                tipo_prov = "Aerolínea" if doc.es_aereo else "Naviera"
                prov = Proveedor.query.filter(Proveedor.nombre.ilike(op.transportista), Proveedor.tipo == tipo_prov).first()
                doc.transportista_id = prov.id if prov else None
                doc.transportista = (prov.nombre if prov else op.transportista).upper()
                if prov and prov.codigo_iata and doc.es_aereo:
                    doc.primer_transportista = prov.codigo_iata
    if doc.es_master:
        doc.embarcador = doc.embarcador or _datos_empresa()
        doc.descripcion = CONSOLIDADO[doc.tipo]
    if doc.tipo in DOC_HIJOS:
        doc.numero = numero_hija(doc.tipo, op)


def _numero_guia(doc):
    """Valida el número de AWB/MAWB o toma el siguiente disponible de la aerolínea. Devuelve error o None."""
    if doc.tipo not in ("awb", "mawb"):
        return None
    if doc.numero:
        partes = normalizar_awb(doc.numero)
        if not partes:
            return ("El número de guía no es válido: deben ser 11 dígitos (prefijo de la aerolínea + 8) "
                    "y el último es el dígito de control. Revísalo.")
        doc.numero = f"{partes[0]}-{partes[1]}"
        prov = db.session.get(Proveedor, doc.transportista_id) if doc.transportista_id else None
        if prov and prov.prefijo_awb and prov.prefijo_awb != partes[0]:
            return (f"El número {doc.numero} no es de {prov.nombre}: sus guías empiezan por {prov.prefijo_awb}. "
                    "Revisa la aerolínea o el número.")
    elif doc.transportista_id:
        libre = NumeroGuia.query.filter_by(proveedor_id=doc.transportista_id, documento_id=None, anulado=False) \
            .order_by(NumeroGuia.numero).first()
        if not libre:
            return (f"No hay números de guía disponibles para {doc.transportista}. "
                    "Regístralos en «Números de guía» o escribe el número.")
        doc.numero = libre.numero
    else:
        return "Elige la aerolínea o escribe el número de guía."
    otro = DocumentoTransporte.query.filter(DocumentoTransporte.numero == doc.numero,
                                            DocumentoTransporte.id != (doc.id or 0),
                                            DocumentoTransporte.estado != "anulado").first()
    if otro:
        return f"La guía {doc.numero} ya está usada en otro documento."
    return None


def _llenar(doc):
    """Pasa los datos del formulario al documento (sin validar)."""
    for campo in CAMPOS_TEXTO:
        if campo in request.form:
            setattr(doc, campo, request.form.get(campo, "").strip())
    for campo in CAMPOS_NUMERO:
        if campo in request.form:
            setattr(doc, campo, a_numero(request.form.get(campo), 0))
    doc.piezas = int(a_numero(request.form.get("piezas"), 0))
    doc.originales = int(a_numero(request.form.get("originales"), 3)) or 3
    doc.fecha = a_fecha(request.form.get("fecha")) or date.today()
    doc.moneda = request.form.get("moneda") if request.form.get("moneda") in ("USD", "COP", "EUR") else "USD"
    doc.pago = "CC" if request.form.get("pago") == "CC" else "PP"
    for campo in ("origen_codigo", "destino_codigo"):
        setattr(doc, campo, (getattr(doc, campo) or "").upper()[:5])
    prov = db.session.get(Proveedor, request.form.get("transportista_id", type=int) or 0)
    doc.transportista_id = prov.id if prov else None
    if prov:
        doc.transportista = prov.nombre
        if doc.es_aereo and not doc.primer_transportista and prov.codigo_iata:
            doc.primer_transportista = prov.codigo_iata
    op = db.session.get(Operacion, request.form.get("do_id", type=int) or 0)
    doc.do_id = op.id if op else None
    return op


def _guardar(doc):
    op = _llenar(doc)
    if doc.tipo in DOC_HIJOS:
        # La master es opcional: muchas veces su número llega después y se asigna con «Editar»
        master = db.session.get(DocumentoTransporte, request.form.get("master_id", type=int) or 0)
        if master and master.tipo != DOC_HIJOS[doc.tipo]:
            master = None
        doc.master_id = master.id if master else None
        if not doc.numero:
            doc.numero = numero_hija(doc.tipo, op)
    error = _numero_guia(doc)
    if error:
        flash(error, "error")
        return False
    if doc.tipo in ("bl", "mbl") and not doc.numero:
        flash("Escribe el número del BL que te dio la naviera.", "error")
        return False
    return True


def _vincular(doc):
    """Marca el número de guía como usado y lo deja en el DO."""
    if doc.tipo in ("awb", "mawb"):
        NumeroGuia.query.filter(NumeroGuia.documento_id == doc.id, NumeroGuia.numero != doc.numero) \
            .update({"documento_id": None})
        stock = NumeroGuia.query.filter_by(numero=doc.numero).first()
        if stock:
            stock.documento_id = doc.id
    if doc.do and doc.tipo not in DOC_MASTER:
        doc.do.doc_transporte = doc.numero


def _contexto(doc):
    aereo = doc.es_aereo
    masters = []
    if doc.tipo in DOC_HIJOS:
        masters = DocumentoTransporte.query.filter(DocumentoTransporte.tipo == DOC_HIJOS[doc.tipo],
                                                   (DocumentoTransporte.estado != "anulado")
                                                   | (DocumentoTransporte.id == (doc.master_id or 0))) \
            .order_by(DocumentoTransporte.id.desc()).all()
    operaciones = Operacion.query.filter(Operacion.estado.notin_(["anulado"])).order_by(Operacion.id.desc()).all()
    stock = {}
    for n in NumeroGuia.query.filter_by(documento_id=None, anulado=False).all():
        stock[n.proveedor_id] = stock.get(n.proveedor_id, 0) + 1
    return {"d": doc, "tipos": TIPOS_DOCUMENTO, "transportistas": _transportistas(aereo), "masters": masters,
            "operaciones": operaciones, "stock": stock, "partes": _partes_directorio(),
            "numero_do": (Empresa.actual().hija_numero or "do") == "do"}


@bp.route("/nueva", methods=["GET", "POST"])
def nueva():
    tipo = request.args.get("tipo", "awb")
    if tipo not in TIPOS_DOCUMENTO:
        abort(404)
    doc = DocumentoTransporte(tipo=tipo, fecha=date.today(), moneda="USD", pago="PP", unidad_peso="K",
                              clase_tarifa="Q", valor_transporte="NVD", valor_aduana="NCV", seguro="XXX",
                              originales=3, estado="borrador")
    if request.method == "GET":
        op = db.session.get(Operacion, request.args.get("do_id", type=int) or 0)
        master = db.session.get(DocumentoTransporte, request.args.get("master_id", type=int) or 0)
        _prellenar(doc, op, master if master and DOC_HIJOS.get(tipo) == master.tipo else None)
    if request.method == "POST":
        if _guardar(doc):
            db.session.add(doc)
            db.session.flush()
            _vincular(doc)
            db.session.commit()
            flash(f"{doc.nombre_tipo} {doc.numero} creada." if doc.es_aereo else f"{doc.nombre_tipo} {doc.numero} creado.", "ok")
            return redirect(url_for("guias.ver", ident=doc.id))
        db.session.expunge_all()
    return render_template("guias/form.html", **_contexto(doc))


@bp.route("/<int:ident>/editar", methods=["GET", "POST"])
def editar(ident):
    doc = obtener(DocumentoTransporte, ident)
    if request.method == "POST":
        if _guardar(doc):
            _vincular(doc)
            db.session.commit()
            flash("Cambios guardados.", "ok")
            return redirect(url_for("guias.ver", ident=doc.id))
        db.session.rollback()
    return render_template("guias/form.html", **_contexto(doc))


@bp.route("/<int:ident>")
def ver(ident):
    from ..models import Cliente

    doc = obtener(DocumentoTransporte, ident)
    agentes = Proveedor.query.filter(Proveedor.activo.is_(True), Proveedor.tipo.notin_(["Aerolínea", "Naviera"])) \
        .order_by(Proveedor.tipo != "Agente internacional", Proveedor.nombre).all()
    clientes = Cliente.query.filter_by(activo=True).order_by(Cliente.razon_social).all()
    return render_template("guias/ver.html", d=doc, estados=ESTADOS_DOCUMENTO, tipos=TIPOS_DOCUMENTO,
                           agentes=agentes, clientes=clientes)


@bp.route("/<int:ident>/correo", methods=["POST"])
def preparar_correo(ident):
    """Borrador con el PDF adjunto para el cliente del DO o para un agente / proveedor. No se envía solo."""
    from ..models import Cliente
    from ..services import correo as servicio_correo

    doc = obtener(DocumentoTransporte, ident)
    destino = request.form.get("destino", "")
    cliente = proveedor = None
    if destino.startswith("c"):
        cliente = db.session.get(Cliente, int(destino[1:] or 0))
    elif destino.startswith("p"):
        proveedor = db.session.get(Proveedor, int(destino[1:] or 0))
    if not cliente and not proveedor:
        flash("Elige a quién va el correo.", "error")
        return redirect(url_for("guias.ver", ident=doc.id))
    borrador = servicio_correo.borrador_guia(doc, cliente=cliente, proveedor=proveedor)
    return redirect(url_for("correos.editar", ident=borrador.id))


@bp.route("/<int:ident>/pesos", methods=["POST"])
def actualizar_pesos(ident):
    """Datos que da la aerolínea / el puerto al recibir la carga: piezas, peso real, dimensiones y volumen."""
    doc = obtener(DocumentoTransporte, ident)
    doc.piezas = int(a_numero(request.form.get("piezas"), doc.piezas or 0))
    doc.peso_bruto = a_numero(request.form.get("peso_bruto"), doc.peso_bruto or 0)
    doc.dimensiones = request.form.get("dimensiones", "").strip()
    doc.volumen_m3 = a_numero(request.form.get("volumen_m3"), 0)
    if doc.es_aereo:
        doc.peso_cobrable = a_numero(request.form.get("peso_cobrable"), 0) or max(doc.peso_bruto, doc.peso_volumetrico)
    if request.form.get("emitir") == "1" and doc.estado == "borrador":
        doc.estado = "emitido"
    db.session.commit()
    flash(f"Pesos de {doc.numero} actualizados" + (" y guía emitida." if doc.estado == "emitido" and request.form.get("emitir") == "1" else "."), "ok")
    return redirect(url_for("guias.ver", ident=doc.id))


@bp.route("/<int:ident>/estado", methods=["POST"])
def cambiar_estado(ident):
    doc = obtener(DocumentoTransporte, ident)
    estado = request.form.get("estado")
    if estado in ESTADOS_DOCUMENTO:
        doc.estado = estado
        stock = NumeroGuia.query.filter_by(documento_id=doc.id).first()
        if stock:
            stock.anulado = estado == "anulado"  # una guía anulada no se vuelve a usar
        db.session.commit()
        flash(f"{doc.numero}: {ESTADOS_DOCUMENTO[estado].lower()}.", "ok")
    return redirect(url_for("guias.ver", ident=doc.id))


@bp.route("/<int:ident>/eliminar", methods=["POST"])
def eliminar(ident):
    """Solo administradores. El número de guía vuelve a quedar disponible."""
    if not current_user.es_admin:
        abort(403)
    doc = obtener(DocumentoTransporte, ident)
    if doc.hijas:
        flash("Primero elimina o mueve las guías hijas de esta master.", "error")
        return redirect(url_for("guias.ver", ident=doc.id))
    if request.form.get("confirmar") != "ELIMINAR":
        return redirect(url_for("guias.ver", ident=doc.id))
    NumeroGuia.query.filter_by(documento_id=doc.id).update({"documento_id": None})
    modo, numero = ("aereo" if doc.es_aereo else "maritimo"), doc.numero
    db.session.delete(doc)
    db.session.commit()
    flash(f"{numero} eliminado.", "ok")
    return redirect(url_for("guias.lista", modo=modo))


# ----------------------------------------------------------------- PDF y manifiesto

COPIAS_AWB = ["ORIGINAL 3 (FOR SHIPPER)", "COPY 6 (FOR AGENT)", "ORIGINAL 1 (FOR ISSUING CARRIER)",
              "ORIGINAL 2 (FOR CONSIGNEE)", "COPY 4 (DELIVERY RECEIPT)", "COPY 5 (FOR AIRPORT OF DESTINATION)"]


def _condiciones():
    from pathlib import Path

    import re

    carpeta = Path(__file__).resolve().parent.parent / "static" / "documentos"
    salida = {}
    for k in ("en", "es"):
        texto = (carpeta / f"condiciones_awb_{k}.txt").read_text(encoding="utf-8")
        # Une las líneas cortadas; solo los numerales (1., 2.2, 7./7.1) y los títulos empiezan renglón
        texto = re.sub(r"\n(?!\d+\.|[A-ZÁÉÍÓÚ ]{12,}\n)", " ", texto)
        salida[k] = re.sub(r"(\d+(?:\.\d+)*\.?(?:/\d+(?:\.\d+)*)?) +\n?", r"\1 ", texto)
    return salida


@bp.route("/<int:ident>/pdf")
def ver_pdf(ident):
    doc = obtener(DocumentoTransporte, ident)
    if doc.es_aereo:
        una = request.args.get("copia", type=int)
        copias = [COPIAS_AWB[una]] if una is not None and 0 <= una < len(COPIAS_AWB) else COPIAS_AWB
        contenido = pdf.generar("pdf/awb.html", d=doc, copias=copias, reverso=request.args.get("reverso") != "0",
                                condiciones=_condiciones())
    else:
        contenido = pdf.generar("pdf/bl.html", d=doc)
    nombre = f"{doc.sigla} {doc.numero}.pdf"
    return Response(contenido, mimetype="application/pdf", headers={"Content-Disposition": f'inline; filename="{nombre}"'})


@bp.route("/vista-previa", methods=["POST"])
def vista_previa():
    """PDF con los datos del formulario, sin guardar nada."""
    from types import SimpleNamespace

    tipo = request.args.get("tipo", "awb")
    if tipo not in TIPOS_DOCUMENTO:
        abort(404)
    ident = request.args.get("ident", type=int)
    with db.session.no_autoflush:
        doc = db.session.get(DocumentoTransporte, ident) if ident else DocumentoTransporte(tipo=tipo)
        _llenar(doc)
        datos = {c.name: getattr(doc, c.name) for c in DocumentoTransporte.__table__.columns}
        op = db.session.get(Operacion, doc.do_id) if doc.do_id else None
        master = db.session.get(DocumentoTransporte, request.form.get("master_id", type=int) or 0)
        hijas = list(doc.hijas) if ident else []
    db.session.rollback()  # nada queda guardado
    # Copia de solo lectura con las mismas propiedades que usa la plantilla
    vista = DocumentoTransporte(**{k: v for k, v in datos.items() if k != "id"})
    db.session.expunge(vista) if vista in db.session else None
    previa = SimpleNamespace(**{k: getattr(vista, k) for k in datos}, master=master, do=op, hijas=hijas)
    for prop in ("es_aereo", "es_master", "es_hija", "nombre_tipo", "sigla", "total_flete", "total_prepagado",
                 "total_cobro", "numero_awb"):
        setattr(previa, prop, getattr(vista, prop))
    activas = [h for h in hijas if h.estado != "anulado"]
    previa.hijas_activas = activas
    if previa.es_master:
        previa.total_piezas = sum(h.piezas or 0 for h in activas)
        previa.total_peso = round(sum(h.peso_bruto or 0 for h in activas), 2)
        previa.total_volumen = round(sum(h.volumen_m3 or 0 for h in activas), 3)
    else:
        previa.total_piezas, previa.total_peso, previa.total_volumen = vista.piezas or 0, vista.peso_bruto or 0, vista.volumen_m3 or 0
    previa.numero = previa.numero or "(sin número)"
    if previa.es_aereo:
        contenido = pdf.generar("pdf/awb.html", d=previa, copias=COPIAS_AWB[:1], reverso=False, condiciones=_condiciones())
    else:
        contenido = pdf.generar("pdf/bl.html", d=previa)
    return Response(contenido, mimetype="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="Vista previa.pdf"'})


@bp.route("/<int:ident>/manifiesto.pdf")
def manifiesto_pdf(ident):
    doc = obtener(DocumentoTransporte, ident)
    if not doc.es_master:
        abort(404)
    contenido = pdf.generar("pdf/manifiesto.html", d=doc)
    return Response(contenido, mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="Manifiesto {doc.numero}.pdf"'})


@bp.route("/<int:ident>/manifiesto.xlsx")
def manifiesto_excel(ident):
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    doc = obtener(DocumentoTransporte, ident)
    if not doc.es_master:
        abort(404)
    empresa = Empresa.actual()
    libro = openpyxl.Workbook()
    hoja = libro.active
    hoja.title = "Manifiesto"
    hija = "HAWB" if doc.es_aereo else "HBL"
    hoja.append([f"MANIFIESTO DE CARGA · CARGO MANIFEST — {empresa.nombre}"])
    hoja.append([f"{doc.sigla}: {doc.numero}", f"Transportista: {doc.transportista}",
                 f"{'Vuelo' if doc.es_aereo else 'Buque / viaje'}: {doc.vuelo}", f"Fecha: {doc.fecha:%d/%m/%Y}"])
    hoja.append([f"Origen: {doc.origen} {doc.origen_codigo}".strip(), f"Destino: {doc.destino} {doc.destino_codigo}".strip()])
    hoja.append([])
    encabezado = [hija, "DO", "Embarcador / Shipper", "Consignatario / Consignee", "Destino", "Piezas", "Peso (kg)",
                  "Volumen (m³)", "Mercancía / Description", "Pago"]
    hoja.append(encabezado)
    fila_cab = hoja.max_row
    for celda in hoja[fila_cab]:
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor=(empresa.color or "#373435").lstrip("#"))
    for h in doc.hijas_activas:
        hoja.append([h.numero, h.do.numero if h.do else "", h.embarcador, h.consignatario,
                     h.destino_codigo or h.destino, h.piezas or 0, h.peso_bruto or 0, h.volumen_m3 or 0,
                     h.descripcion, "Prepaid" if h.pago == "PP" else "Collect"])
    hoja.append(["TOTAL", "", "", "", "", doc.total_piezas, doc.total_peso, doc.total_volumen, f"{len(doc.hijas_activas)} {hija}", ""])
    for celda in hoja[hoja.max_row]:
        celda.font = Font(bold=True)
    hoja["A1"].font = Font(bold=True, size=13)
    anchos = [14, 14, 36, 36, 10, 9, 11, 12, 40, 10]
    for i, ancho in enumerate(anchos):
        hoja.column_dimensions[chr(65 + i)].width = ancho
    for fila in hoja.iter_rows(min_row=fila_cab + 1):
        for celda in fila:
            celda.alignment = Alignment(wrap_text=True, vertical="top")
    salida = io.BytesIO()
    libro.save(salida)
    return Response(salida.getvalue(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="Manifiesto {doc.numero}.xlsx"'})


# ----------------------------------------------------------------- Números de guía (stock)

@bp.route("/numeros", methods=["GET", "POST"])
def numeros():
    if request.method == "POST":
        prov = db.session.get(Proveedor, request.form.get("proveedor_id", type=int) or 0)
        if not prov:
            flash("Elige la aerolínea.", "error")
            return redirect(url_for("guias.numeros"))
        nuevos, errores = [], []
        lista_txt = request.form.get("lista", "").strip()
        if lista_txt:  # números pegados, uno por línea o separados por coma
            import re

            for trozo in re.split(r"[,;\n]+", lista_txt):
                if not trozo.strip():
                    continue
                digitos = "".join(ch for ch in trozo if ch.isdigit())
                partes = normalizar_awb(prov.prefijo_awb + digitos if len(digitos) == 8 and prov.prefijo_awb else trozo)
                (nuevos if partes else errores).append(f"{partes[0]}-{partes[1]}" if partes else trozo.strip())
        else:  # primer número + cantidad: se generan los siguientes con su dígito de control
            primero = "".join(ch for ch in request.form.get("primero", "") if ch.isdigit())
            if len(primero) == 8 and prov.prefijo_awb:  # sin prefijo: se toma el de la aerolínea
                primero = prov.prefijo_awb + primero
            partes = normalizar_awb(primero)
            cantidad = min(max(request.form.get("cantidad", type=int) or 1, 1), 500)
            if not partes:
                flash("El primer número no es válido (11 dígitos con dígito de control).", "error")
                return redirect(url_for("guias.numeros"))
            prefijo, base = partes[0], int(partes[1][:7])
            for i in range(cantidad):
                serial = f"{base + i:07d}"
                nuevos.append(f"{prefijo}-{serial}{digito_awb(serial)}")
        existentes = {n for (n,) in db.session.query(NumeroGuia.numero).filter(NumeroGuia.numero.in_(nuevos))}
        agregados = 0
        for numero in dict.fromkeys(nuevos):
            if numero not in existentes:
                db.session.add(NumeroGuia(proveedor_id=prov.id, numero=numero))
                agregados += 1
        db.session.commit()
        mensaje = f"{agregados} números de guía agregados para {prov.nombre}."
        if existentes:
            mensaje += f" {len(existentes)} ya estaban registrados."
        flash(mensaje, "ok")
        if errores:
            flash(f"No válidos (revisa el dígito de control): {', '.join(errores[:10])}", "error")
        return redirect(url_for("guias.numeros", aerolinea=prov.id))
    aerolinea = request.args.get("aerolinea", type=int)
    consulta = NumeroGuia.query
    if aerolinea:
        consulta = consulta.filter_by(proveedor_id=aerolinea)
    registros = consulta.order_by(NumeroGuia.proveedor_id, NumeroGuia.numero).all()
    resumen = {}
    for n in NumeroGuia.query.all():
        r = resumen.setdefault(n.aerolinea, {"disponible": 0, "usado": 0, "anulado": 0})
        r[n.estado] += 1
    return render_template("guias/numeros.html", registros=registros, resumen=resumen, aerolinea=aerolinea,
                           aerolineas=_transportistas(True))


@bp.route("/numeros/<int:ident>/anular", methods=["POST"])
def anular_numero(ident):
    n = obtener(NumeroGuia, ident)
    if n.documento_id:
        flash("Ese número ya está en una guía; anula la guía.", "error")
    else:
        n.anulado = not n.anulado
        db.session.commit()
        flash(f"{n.numero} {'anulado' if n.anulado else 'disponible otra vez'}.", "ok")
    return redirect(url_for("guias.numeros", aerolinea=n.proveedor_id))
