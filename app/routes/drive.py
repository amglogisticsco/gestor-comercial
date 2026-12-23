"""Conexión con Google Drive y archivo de documentos."""
import re
import secrets

from flask import Blueprint, flash, redirect, request, session, url_for

from .. import db
from ..models import Cliente, Operacion
from ..services import drive
from . import obtener
from .usuarios import solo_admin

bp = Blueprint("drive", __name__, url_prefix="/drive")


def _redireccion():
    """La misma dirección que se registra en Google (https, salvo en pruebas locales)."""
    url = url_for("drive.respuesta", _external=True)
    if not re.match(r"http://(localhost|127\.0\.0\.1)[:/]", url):
        url = url.replace("http://", "https://", 1)
    return url


def _volver():
    return url_for("configuracion.empresa") + "#drive"


def _limpio(texto):
    return re.sub(r'[\\/:*?"<>|]+', " ", texto).strip() or "Sin nombre"


@bp.route("/conectar", methods=["POST"])
@solo_admin
def conectar():
    if not drive.configurado():
        flash("Faltan las claves de Google en el servidor.", "error")
        return redirect(_volver())
    session["drive_estado"] = secrets.token_urlsafe(24)
    return redirect(drive.url_de_permiso(_redireccion(), session["drive_estado"]))


@bp.route("/respuesta")
@solo_admin
def respuesta():
    estado = session.pop("drive_estado", None)
    if not estado or request.args.get("state") != estado:
        flash("La respuesta de Google no corresponde a esta sesión. Intenta conectar de nuevo.", "error")
    elif request.args.get("error") or not request.args.get("code"):
        flash("No se dio el permiso a Google Drive.", "error")
    else:
        try:
            drive.conectar(request.args["code"], _redireccion())
            flash("Google Drive conectado.", "ok")
        except drive.ErrorDrive as exc:
            flash(str(exc), "error")
    return redirect(_volver())


@bp.route("/desconectar", methods=["POST"])
@solo_admin
def desconectar():
    drive.desconectar()
    flash("Google Drive desconectado. Los archivos ya subidos siguen en tu Drive.", "ok")
    return redirect(_volver())


@bp.route("/clientes/<int:ident>", methods=["POST"])
@solo_admin
def cliente(ident):
    """Sube los documentos del cliente; si se pide, los quita del servidor (queda el enlace a Drive)."""
    c = obtener(Cliente, ident)
    liberar = request.form.get("liberar") == "1"
    subidos = liberados = 0
    try:
        sesion = drive.Sesion()
        for doc in c.documentos:
            if not doc.en_servidor:
                continue
            if not doc.drive_id:
                doc.drive_id, doc.drive_url = sesion.subir(doc.nombre, doc.ruta.read_bytes(),
                                                           ["Clientes", _limpio(c.razon_social), _limpio(doc.categoria)])
                db.session.commit()  # si falla la siguiente, lo ya subido queda anotado
                subidos += 1
            if liberar:
                ruta = doc.ruta
                doc.archivo = ""
                db.session.commit()
                ruta.unlink(missing_ok=True)
                liberados += 1
        flash(f"{subidos} documento(s) subido(s) a Drive" + (f"; {liberados} quitado(s) del servidor." if liberar else "."), "ok")
    except drive.ErrorDrive as exc:
        flash(str(exc), "error")
    return redirect(url_for("clientes.ver", ident=c.id) + "#documentos")


@bp.route("/do/<int:ident>", methods=["POST"])
@solo_admin
def operacion(ident):
    """Sube la carpeta completa del DO en un ZIP."""
    from ..services import carpeta

    do = obtener(Operacion, ident)
    try:
        sesion = drive.Sesion()
        with carpeta.zip_de([do]) as zipf:
            _, do.drive_url = sesion.subir(f"{_limpio(do.carpeta)}.zip", zipf.read(), ["DO"])
        db.session.commit()
        flash(f"Carpeta de {do.numero} guardada en Drive.", "ok")
    except drive.ErrorDrive as exc:
        flash(str(exc), "error")
    return redirect(url_for("operaciones.ver", ident=do.id) + "#documentos")
