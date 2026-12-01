"""DO (documento de operación): consecutivo DO-AAAA-0001 para identificar cada proceso y su carpeta."""
from datetime import date

import mimetypes
import uuid
from pathlib import Path

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, send_file,
                   url_for)
from werkzeug.utils import secure_filename
from flask_login import current_user
from sqlalchemy import or_

from .. import db
from ..models import (CATEGORIAS_DOCUMENTO, ESTADOS_DO, MODALIDADES, TIPOS_OPERACION, ArchivoDO, Cliente, Cotizacion,
                      Operacion, espacio_usado, numero_do)
from ..services import carpeta
from .usuarios import con_finanzas
from . import a_fecha, a_numero, obtener

bp = Blueprint("operaciones", __name__, url_prefix="/do")

CAMPOS_TEXTO = ["tipo_operacion", "modalidad", "origen", "destino", "mercancia", "transportista", "doc_transporte",
                "contenedores", "referencia_cliente", "responsable", "notas"]


@bp.route("/")
def lista():
    q = request.args.get("q", "").strip()
    estado = request.args.get("estado", "")
    tipo = request.args.get("tipo", "")
    consulta = Operacion.query.join(Cliente)
    if q:
        patron = f"%{q}%"
        consulta = consulta.filter(or_(Operacion.numero.ilike(patron), Cliente.razon_social.ilike(patron),
                                       Operacion.doc_transporte.ilike(patron), Operacion.origen.ilike(patron),
                                       Operacion.destino.ilike(patron), Operacion.mercancia.ilike(patron),
                                       Operacion.referencia_cliente.ilike(patron),
                                       Operacion.contenedores.ilike(patron)))
    if tipo:
        consulta = consulta.filter(Operacion.tipo_operacion == tipo)
    todas = consulta.order_by(Operacion.id.desc()).all()
    conteo = {k: sum(1 for o in todas if o.estado == k) for k in ESTADOS_DO}
    if estado:
        todas = [o for o in todas if o.estado == estado]
    tipos_usados = [t for (t,) in db.session.query(Operacion.tipo_operacion).distinct() if t]
    return render_template("operaciones/lista.html", operaciones=todas, q=q, estado=estado, tipo=tipo,
                           estados=ESTADOS_DO, conteo=conteo, tipos=tipos_usados, espacio=_espacio())


def _espacio():
    usado = espacio_usado()
    total = current_app.config["DISCO_GB"] * 1024 ** 3
    return {"usado": usado, "total": total, "pct": min(100, round(usado / total * 100, 1)) if total else 0}


def _desde_cotizacion(do, cot):
    do.cotizacion_id, do.cliente_id = cot.id, cot.cliente_id
    do.tipo_operacion = cot.tipo_operacion or "Importación"
    do.modalidad = cot.modalidad
    do.origen, do.destino = cot.origen, cot.destino
    do.mercancia = cot.mercancia
    do.transportista = cot.transportista
    do.contenedores = cot.contenedor if cot.contenedor and cot.contenedor != "No aplica" else ""


def _guardar(do):
    cot = db.session.get(Cotizacion, request.form.get("cotizacion_id", type=int) or 0)
    do.cotizacion_id = cot.id if cot else None
    do.cliente_id = cot.cliente_id if cot else request.form.get("cliente_id", type=int)
    if not do.cliente_id or not db.session.get(Cliente, do.cliente_id):
        flash("Selecciona el cliente del DO.", "error")
        return False
    for campo in CAMPOS_TEXTO:
        setattr(do, campo, request.form.get(campo, "").strip())
    do.fecha_apertura = a_fecha(request.form.get("fecha_apertura")) or date.today()
    do.eta = a_fecha(request.form.get("eta"))
    return True


def _contexto(do):
    return {
        "do": do, "tipos": TIPOS_OPERACION, "modalidades": MODALIDADES,
        "clientes": Cliente.query.filter_by(activo=True).order_by(Cliente.razon_social).all(),
        "cotizaciones": Cotizacion.query.filter(Cotizacion.estado.notin_(["rechazada", "reemplazada"]))
        .order_by(Cotizacion.id.desc()).all(),
    }


@bp.route("/nuevo", methods=["GET", "POST"])
def nuevo():
    do = Operacion(fecha_apertura=date.today(), tipo_operacion="Importación", responsable=current_user.nombre,
                   cliente_id=request.args.get("cliente_id", type=int))
    cot = db.session.get(Cotizacion, request.args.get("cotizacion_id", type=int) or 0)
    if cot and request.method == "GET":
        _desde_cotizacion(do, cot)
    if request.method == "POST":
        if _guardar(do):
            do.numero = numero_do()
            db.session.add(do)
            db.session.commit()
            flash(f"{do.numero} abierto. Nombre de la carpeta: {do.carpeta}", "ok")
            return redirect(url_for("operaciones.ver", ident=do.id))
        db.session.expunge_all()
    return render_template("operaciones/form.html", **_contexto(do))


@bp.route("/desde-cotizacion/<int:ident>", methods=["POST"])
def desde_cotizacion(ident):
    """Abre el DO directamente desde una cotización aceptada."""
    cot = obtener(Cotizacion, ident)
    do = Operacion(fecha_apertura=date.today(), responsable=current_user.nombre)
    _desde_cotizacion(do, cot)
    do.numero = numero_do()
    db.session.add(do)
    db.session.commit()
    flash(f"{do.numero} abierto. Nombre de la carpeta: {do.carpeta}", "ok")
    return redirect(url_for("operaciones.ver", ident=do.id))


@bp.route("/<int:ident>/editar", methods=["GET", "POST"])
def editar(ident):
    do = obtener(Operacion, ident)
    if request.method == "POST":
        if _guardar(do):
            for a in do.anticipos:  # mantiene el número visible en las solicitudes de fondos
                a.do_numero = do.numero
            db.session.commit()
            flash(f"{do.numero} actualizado.", "ok")
            return redirect(url_for("operaciones.ver", ident=do.id))
        db.session.rollback()
    return render_template("operaciones/form.html", **_contexto(do))


@bp.route("/<int:ident>")
def ver(ident):
    from ..models import Proveedor, Servicio

    do = obtener(Operacion, ident)
    proveedores = Proveedor.query.filter_by(activo=True).order_by(Proveedor.tipo, Proveedor.nombre).all()
    # Conceptos sugeridos: servicios del catálogo + los de la cotización del DO
    conceptos = [s.nombre for s in Servicio.query.filter_by(activo=True).order_by(Servicio.nombre)]
    if do.cotizacion:
        conceptos = list(dict.fromkeys([i.descripcion for i in do.cotizacion.items] + conceptos))
    return render_template("operaciones/ver.html", do=do, estados=ESTADOS_DO, categorias=CATEGORIAS_DOCUMENTO,
                           espacio=_espacio(), proveedores=proveedores, conceptos=conceptos)


# ----------------------------------------------------------------- Seguimiento

@bp.route("/<int:ident>/seguimiento", methods=["POST"])
def guardar_seguimiento(ident):
    from ..models import HitoDO

    do = obtener(Operacion, ident)
    por_clave = {h.clave: h for h in do.hitos}
    for clave, *_ in do.etapas():
        fecha = a_fecha(request.form.get(f"fecha_{clave}"))
        nota = request.form.get(f"nota_{clave}", "").strip()
        hito = por_clave.get(clave)
        if fecha or nota:
            if not hito:
                hito = HitoDO(do=do, clave=clave)
                db.session.add(hito)
            hito.fecha, hito.nota = fecha, nota
        elif hito:
            db.session.delete(hito)
    do.eta = a_fecha(request.form.get("eta")) or do.eta
    if do.estado == "abierto" and any(h.fecha for h in do.hitos):
        do.estado = "en_proceso"
    db.session.commit()
    flash("Seguimiento actualizado.", "ok")
    if request.form.get("accion") == "correo":
        from ..services import correo as servicio_correo

        borrador = servicio_correo.borrador_seguimiento(do)
        return redirect(url_for("correos.editar", ident=borrador.id))
    return redirect(url_for("operaciones.ver", ident=do.id) + "#seguimiento")


# ----------------------------------------------------------------- Rentabilidad

@bp.route("/<int:ident>/movimientos", methods=["POST"])
@con_finanzas
def agregar_movimiento(ident):
    from ..models import MovimientoDO, Proveedor

    do = obtener(Operacion, ident)
    valor = a_numero(request.form.get("valor"), 0)
    concepto = request.form.get("concepto", "").strip()
    if not concepto or not valor:
        flash("Escribe el concepto y el valor.", "error")
        return redirect(url_for("operaciones.ver", ident=do.id) + "#rentabilidad")
    tipo = "ingreso" if request.form.get("tipo") == "ingreso" else "costo"
    prov = db.session.get(Proveedor, request.form.get("proveedor_id", type=int) or 0) if tipo == "costo" else None
    db.session.add(MovimientoDO(
        do=do, tipo=tipo, concepto=concepto, proveedor_id=prov.id if prov else None,
        tercero=prov.nombre if prov else (request.form.get("tercero", "").strip() or (do.cliente.razon_social if tipo == "ingreso" else "")),
        moneda=request.form.get("moneda") if request.form.get("moneda") in ("USD", "COP", "EUR") else "COP",
        valor=valor, factura=request.form.get("factura", "").strip(),
        fecha=a_fecha(request.form.get("fecha")) or date.today()))
    db.session.commit()
    flash(f"{'Ingreso' if tipo == 'ingreso' else 'Costo'} agregado.", "ok")
    return redirect(url_for("operaciones.ver", ident=do.id) + "#rentabilidad")


@bp.route("/<int:ident>/movimientos/cotizacion", methods=["POST"])
@con_finanzas
def ingresos_de_cotizacion(ident):
    """Trae como ingresos los servicios de la cotización (sin IVA)."""
    from ..models import MovimientoDO

    do = obtener(Operacion, ident)
    if not do.cotizacion:
        abort(404)
    for i in do.cotizacion.items:
        db.session.add(MovimientoDO(do=do, tipo="ingreso", concepto=i.descripcion, tercero=do.cliente.razon_social,
                                    moneda=do.cotizacion.moneda, valor=i.total, fecha=date.today()))
    db.session.commit()
    flash(f"Se agregaron {len(do.cotizacion.items)} ingresos de {do.cotizacion.numero}. Ajústalos si cambió algo.", "ok")
    return redirect(url_for("operaciones.ver", ident=do.id) + "#rentabilidad")


@bp.route("/<int:ident>/movimientos/<int:mid>/<accion>", methods=["POST"])
@con_finanzas
def cambiar_movimiento(ident, mid, accion):
    from ..models import MovimientoDO

    m = MovimientoDO.query.filter_by(id=mid, do_id=ident).first_or_404()
    if accion == "quitar":
        db.session.delete(m)
    elif accion == "liquidar":
        m.liquidado = not m.liquidado
    db.session.commit()
    return redirect(url_for("operaciones.ver", ident=ident) + "#rentabilidad")


@bp.route("/<int:ident>/trm", methods=["POST"])
@con_finanzas
def guardar_trm(ident):
    do = obtener(Operacion, ident)
    do.trm_utilidad = a_numero(request.form.get("trm"), 0)
    db.session.commit()
    return redirect(url_for("operaciones.ver", ident=do.id) + "#rentabilidad")


# ----------------------------------------------------------------- Carpeta digital

EXTENSIONES_DOC = {".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".xlsx", ".xls", ".xlsm", ".csv",
                   ".docx", ".doc", ".pptx", ".txt", ".zip", ".rar", ".7z", ".xml", ".eml", ".msg"}


@bp.route("/<int:ident>/documentos", methods=["POST"])
def subir_documentos(ident):
    do = obtener(Operacion, ident)
    categoria = request.form.get("categoria") if request.form.get("categoria") in CATEGORIAS_DOCUMENTO else "Otros"
    destino = Path(current_app.config["UPLOAD_DIR"]) / "do" / str(do.id)
    agregados = 0
    for archivo in request.files.getlist("documentos"):
        if not archivo or not archivo.filename:
            continue
        nombre = archivo.filename.replace("/", "_").replace("\\", "_").strip()
        extension = Path(nombre).suffix.lower()
        if extension not in EXTENSIONES_DOC:
            flash(f"«{nombre}» no se subió: tipo de archivo no permitido.", "error")
            continue
        contenido = archivo.read()
        destino.mkdir(parents=True, exist_ok=True)
        guardado = f"{uuid.uuid4().hex[:10]}_{secure_filename(nombre) or 'documento' + extension}"
        (destino / guardado).write_bytes(contenido)
        db.session.add(ArchivoDO(do=do, categoria=categoria, nombre=nombre, archivo=f"do/{do.id}/{guardado}",
                                 tipo=archivo.mimetype or mimetypes.guess_type(nombre)[0] or "application/octet-stream",
                                 tamano=len(contenido), usuario=current_user.nombre))
        agregados += 1
    db.session.commit()
    if agregados:
        flash(f"{agregados} {'documento subido' if agregados == 1 else 'documentos subidos'} a {categoria}.", "ok")
    return redirect(url_for("operaciones.ver", ident=do.id) + "#documentos")


@bp.route("/<int:ident>/documentos/<int:doc_id>")
def ver_documento(ident, doc_id):
    doc = ArchivoDO.query.filter_by(id=doc_id, do_id=ident).first_or_404()
    if not doc.en_servidor:
        flash("Ese documento ya se archivó en el PC: búscalo en la carpeta descargada.", "error")
        return redirect(url_for("operaciones.ver", ident=ident) + "#documentos")
    en_linea = doc.tipo.startswith("image/") or doc.tipo == "application/pdf"
    return send_file(doc.ruta, mimetype=doc.tipo, as_attachment=not en_linea, download_name=doc.nombre)


@bp.route("/<int:ident>/documentos/<int:doc_id>/quitar", methods=["POST"])
def quitar_documento(ident, doc_id):
    doc = ArchivoDO.query.filter_by(id=doc_id, do_id=ident).first_or_404()
    nombre = doc.nombre
    db.session.delete(doc)
    db.session.commit()
    flash(f"«{nombre}» eliminado de la carpeta.", "ok")
    return redirect(url_for("operaciones.ver", ident=ident) + "#documentos")


@bp.route("/<int:ident>/carpeta.zip")
def descargar_carpeta(ident):
    do = obtener(Operacion, ident)
    zipf = carpeta.zip_de([do])
    return send_file(zipf, mimetype="application/zip", as_attachment=True, download_name=f"{do.carpeta}.zip")


@bp.route("/carpetas.zip")
def descargar_varias():
    """Varios DO en un solo ZIP (por periodo y estado)."""
    desde, hasta = a_fecha(request.args.get("desde")), a_fecha(request.args.get("hasta"))
    estado = request.args.get("estado", "cerrado")
    consulta = Operacion.query
    if estado in ESTADOS_DO:
        consulta = consulta.filter(Operacion.estado == estado)
    if desde:
        consulta = consulta.filter(Operacion.fecha_apertura >= desde)
    if hasta:
        consulta = consulta.filter(Operacion.fecha_apertura <= hasta)
    operaciones = consulta.order_by(Operacion.numero).all()
    if not operaciones:
        flash("No hay DO con esos filtros.", "error")
        return redirect(url_for("operaciones.lista"))
    nombre = f"DO {ESTADOS_DO.get(estado, 'todos').lower()}s" + (f" {desde:%Y-%m-%d}" if desde else "") + \
        (f" a {hasta:%Y-%m-%d}" if hasta else "")
    zipf = carpeta.zip_de(operaciones)
    return send_file(zipf, mimetype="application/zip", as_attachment=True, download_name=f"{nombre}.zip")


@bp.route("/<int:ident>/archivar", methods=["POST"])
def archivar(ident):
    do = obtener(Operacion, ident)
    if do.estado not in ("cerrado", "anulado"):
        flash("Solo se archivan los DO cerrados o anulados.", "error")
        return redirect(url_for("operaciones.ver", ident=do.id))
    liberado = carpeta.archivar(do)
    from ..filtros import tamano

    flash(f"{do.numero} archivado: se liberaron {tamano(liberado)} del servidor. La lista de documentos se conserva.", "ok")
    return redirect(url_for("operaciones.ver", ident=do.id) + "#documentos")


@bp.route("/<int:ident>/estado", methods=["POST"])
def cambiar_estado(ident):
    do = obtener(Operacion, ident)
    estado = request.form.get("estado")
    if estado in ESTADOS_DO:
        do.estado = estado
        do.fecha_cierre = date.today() if estado == "cerrado" else None
        db.session.commit()
        flash(f"{do.numero}: {ESTADOS_DO[estado].lower()}.", "ok")
    return redirect(url_for("operaciones.ver", ident=do.id))


@bp.route("/<int:ident>/eliminar", methods=["POST"])
def eliminar(ident):
    """Solo administradores. Las solicitudes de fondos se conservan, sin DO asignado."""
    if not current_user.es_admin:
        abort(403)
    do = obtener(Operacion, ident)
    if request.form.get("confirmar") != "ELIMINAR":
        return redirect(url_for("operaciones.ver", ident=do.id))
    numero = do.numero
    for a in do.anticipos:
        a.do_id = None
    for g in do.documentos:  # las guías y BL se conservan
        g.do_id = None
    db.session.delete(do)
    db.session.commit()
    flash(f"{numero} eliminado. Ojo: ese número no se vuelve a usar si ya hay DO posteriores.", "ok")
    return redirect(url_for("operaciones.lista"))
