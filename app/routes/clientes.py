import csv
import io
import re
import uuid
import zipfile
from datetime import date
from pathlib import Path

from flask import (Blueprint, Response, abort, current_app, flash, redirect, render_template, request, send_file,
                   url_for)
from flask_login import current_user
from sqlalchemy import or_
from werkzeug.utils import secure_filename

from .. import db
from ..models import CATEGORIAS_CLIENTE, Cliente, DocumentoCliente, asignar_codigos, sumar_un_anio
from . import a_fecha, obtener
from .operaciones import EXTENSIONES_DOC

bp = Blueprint("clientes", __name__, url_prefix="/clientes")

CAMPOS = ["razon_social", "nit", "telefono_empresa", "tratamiento", "contacto_nombre", "cargo", "email", "email_cc", "telefono",
          "direccion", "ciudad", "pais", "notas"]


@bp.route("/")
def lista():
    q = request.args.get("q", "").strip()
    consulta = Cliente.query
    if q:
        patron = f"%{q}%"
        consulta = consulta.filter(or_(Cliente.razon_social.ilike(patron), Cliente.nit.ilike(patron), Cliente.codigo.ilike(patron),
                                       Cliente.contacto_nombre.ilike(patron), Cliente.email.ilike(patron),
                                       Cliente.ciudad.ilike(patron)))
    if request.args.get("inactivos") != "1":
        consulta = consulta.filter(Cliente.activo.is_(True))
    return render_template("clientes/lista.html", clientes=consulta.order_by(Cliente.razon_social).all(), q=q)


def _guardar(cliente):
    for campo in CAMPOS:
        setattr(cliente, campo, request.form.get(campo, "").strip())
    cliente.email = cliente.email.lower()
    cliente.fecha_nacimiento = a_fecha(request.form.get("fecha_nacimiento"))
    cliente.activo = "1" in request.form.getlist("activo") if "activo" in request.form else True  # casilla + campo oculto
    if not cliente.razon_social:
        flash("El nombre o razón social es obligatorio.", "error")
        return False
    return True


@bp.route("/nuevo", methods=["GET", "POST"])
def nuevo():
    cliente = Cliente()
    if request.method == "POST" and _guardar(cliente):
        db.session.add(cliente)
        asignar_codigos()
        db.session.commit()
        flash(f"Cliente {cliente.codigo} creado.", "ok")
        return redirect(url_for("clientes.ver", ident=cliente.id))
    return render_template("clientes/form.html", cliente=cliente)


@bp.route("/<int:ident>/editar", methods=["GET", "POST"])
def editar(ident):
    cliente = obtener(Cliente, ident)
    if request.method == "POST":
        if _guardar(cliente):
            db.session.commit()
            flash("Cambios guardados.", "ok")
            return redirect(url_for("clientes.ver", ident=cliente.id))
        db.session.rollback()
    return render_template("clientes/form.html", cliente=cliente)


@bp.route("/<int:ident>")
def ver(ident):
    return render_template("clientes/ver.html", cliente=obtener(Cliente, ident), categorias_cliente=CATEGORIAS_CLIENTE)


@bp.route("/<int:ident>/eliminar", methods=["POST"])
def eliminar(ident):
    cliente = obtener(Cliente, ident)
    from ..models import Tarifa
    from ..services import borrado

    if request.form.get("confirmar") == "ELIMINAR":
        if not current_user.es_admin:
            abort(403)
        r = borrado.resumen_cliente(cliente)
        nombre = cliente.razon_social
        borrado.eliminar_cliente(cliente)
        db.session.commit()
        flash(f"«{nombre}» eliminado definitivamente junto con {r['DO']} DO, {r['cotizaciones']} cotizaciones, "
              f"{r['anticipos']} solicitudes de fondos, {r['correos']} correos y {r['tarifas']} tarifas especiales.", "ok")
        return redirect(url_for("directorio.inicio"))
    if cliente.operaciones or cliente.cotizaciones or cliente.anticipos or cliente.correos or Tarifa.query.filter_by(cliente_id=cliente.id).count():
        cliente.activo = False
        db.session.commit()
        flash("El cliente tiene historial, así que se marcó como inactivo en lugar de eliminarse.", "ok")
        return redirect(url_for("clientes.ver", ident=cliente.id))
    db.session.delete(cliente)
    db.session.commit()
    flash("Cliente eliminado.", "ok")
    return redirect(url_for("clientes.lista"))


@bp.route("/exportar.csv")
def exportar():
    salida = io.StringIO()
    escritor = csv.writer(salida, delimiter=";")
    escritor.writerow(CAMPOS + ["fecha_nacimiento", "activo"])
    for c in Cliente.query.order_by(Cliente.razon_social).all():
        escritor.writerow([getattr(c, campo) or "" for campo in CAMPOS]
                          + [c.fecha_nacimiento.isoformat() if c.fecha_nacimiento else "", "1" if c.activo else "0"])
    return Response("﻿" + salida.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=clientes.csv"})


@bp.route("/importar", methods=["GET", "POST"])
def importar():
    if request.method == "POST":
        archivo = request.files.get("archivo")
        if not archivo or not archivo.filename.lower().endswith(".csv"):
            flash("Selecciona un archivo .csv.", "error")
            return redirect(request.url)
        texto = archivo.read().decode("utf-8-sig", errors="replace")
        delimitador = ";" if texto.count(";") >= texto.count(",") else ","
        creados = omitidos = 0
        for fila in csv.DictReader(io.StringIO(texto), delimiter=delimitador):
            fila = {(k or "").strip().lower(): (v or "").strip() for k, v in fila.items()}
            if not fila.get("razon_social"):
                omitidos += 1
                continue
            if fila.get("nit") and Cliente.query.filter_by(nit=fila["nit"]).first():
                omitidos += 1
                continue
            cliente = Cliente(**{campo: fila.get(campo, "") for campo in CAMPOS})
            cliente.pais = cliente.pais or "Colombia"
            cliente.fecha_nacimiento = a_fecha(fila.get("fecha_nacimiento"))
            db.session.add(cliente)
            creados += 1
        db.session.commit()
        flash(f"Importación lista: {creados} clientes creados, {omitidos} omitidos (sin nombre o NIT repetido).", "ok")
        return redirect(url_for("clientes.lista"))
    return render_template("clientes/importar.html", campos=CAMPOS + ["fecha_nacimiento"])


# ----------------------------------------------------------------- Documentos del cliente

@bp.route("/<int:ident>/documentos", methods=["POST"])
def subir_documentos(ident):
    cliente = obtener(Cliente, ident)
    categoria = request.form.get("categoria") if request.form.get("categoria") in CATEGORIAS_CLIENTE else "Otros"
    aprobado = a_fecha(request.form.get("aprobado")) or date.today()
    vence = a_fecha(request.form.get("vence")) or sumar_un_anio(aprobado)
    destino = Path(current_app.config["UPLOAD_DIR"]) / "clientes" / str(cliente.id)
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
        db.session.add(DocumentoCliente(cliente=cliente, categoria=categoria, nombre=nombre,
                                        archivo=f"clientes/{cliente.id}/{guardado}", tamano=len(contenido),
                                        aprobado=aprobado, vence=vence))
        agregados += 1
    db.session.commit()
    if agregados:
        flash(f"{agregados} {'documento subido' if agregados == 1 else 'documentos subidos'}. Vence el {vence:%d/%m/%Y}.", "ok")
    else:
        flash("Elige al menos un archivo.", "error")
    return redirect(url_for("clientes.ver", ident=cliente.id) + "#documentos")


def _documento(ident, doc_id):
    return DocumentoCliente.query.filter_by(id=doc_id, cliente_id=ident).first_or_404()


@bp.route("/<int:ident>/documentos/<int:doc_id>")
def ver_documento(ident, doc_id):
    doc = _documento(ident, doc_id)
    if not doc.en_servidor:
        if doc.drive_url.startswith("https://"):
            return redirect(doc.drive_url)
        abort(404)
    en_linea = doc.ruta.suffix.lower() in {".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp"}
    return send_file(doc.ruta, as_attachment=not en_linea, download_name=doc.nombre)


@bp.route("/<int:ident>/documentos/<int:doc_id>/fechas", methods=["POST"])
def fechas_documento(ident, doc_id):
    doc = _documento(ident, doc_id)
    doc.aprobado = a_fecha(request.form.get("aprobado")) or doc.aprobado
    # Si solo cambia la aprobación, el vencimiento se recalcula a un año
    nuevo = a_fecha(request.form.get("vence"))
    doc.vence = nuevo if nuevo and nuevo != doc.vence else sumar_un_anio(doc.aprobado)
    db.session.commit()
    flash(f"Fechas actualizadas. Vence el {doc.vence:%d/%m/%Y}.", "ok")
    return redirect(url_for("clientes.ver", ident=ident) + "#documentos")


@bp.route("/<int:ident>/documentos/<int:doc_id>/quitar", methods=["POST"])
def quitar_documento(ident, doc_id):
    db.session.delete(_documento(ident, doc_id))
    db.session.commit()
    flash("Documento eliminado.", "ok")
    return redirect(url_for("clientes.ver", ident=ident) + "#documentos")


@bp.route("/<int:ident>/documentos.zip")
def documentos_zip(ident):
    cliente = obtener(Cliente, ident)

    def limpio(texto):
        return re.sub(r'[\\/:*?"<>|]+', " ", texto).strip() or "cliente"

    memoria, usados = io.BytesIO(), set()
    with zipfile.ZipFile(memoria, "w", zipfile.ZIP_DEFLATED) as z:
        for doc in cliente.documentos:
            if not doc.en_servidor:
                continue
            nombre = f"{limpio(doc.categoria)}/{limpio(doc.nombre)}"
            if nombre in usados:
                nombre = f"{limpio(doc.categoria)}/{doc.id}_{limpio(doc.nombre)}"
            usados.add(nombre)
            z.write(doc.ruta, nombre)
    memoria.seek(0)
    return send_file(memoria, mimetype="application/zip", as_attachment=True,
                     download_name=f"Documentos {limpio(cliente.razon_social)}.zip")
