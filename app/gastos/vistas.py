import io
import json
import secrets
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import (Blueprint, Response, abort, current_app, flash, jsonify, redirect, render_template, request,
                   send_file, session, url_for)
from PIL import Image, ImageOps

from .. import db
from ..models import Empresa, MovimientoDO, Operacion
from ..routes import a_fecha, a_numero, obtener
from ..routes.usuarios import con_finanzas
from .modelo import TIPOS, GastoViaje, del_do

bp = Blueprint("gastos", __name__, url_prefix="/gastos", template_folder="templates")


def _hoy():
    return datetime.now(ZoneInfo(current_app.config["ZONA_HORARIA"])).date()


def _guardar_foto(archivo):
    """Guarda la foto reducida (para no llenar el disco). Devuelve el nombre."""
    imagen = Image.open(archivo.stream)
    imagen = ImageOps.exif_transpose(imagen).convert("RGB")
    imagen.thumbnail((1400, 1400))
    carpeta = Path(current_app.config["UPLOAD_DIR"]) / "gastos"
    carpeta.mkdir(parents=True, exist_ok=True)
    nombre = f"{secrets.token_hex(12)}.jpg"
    imagen.save(carpeta / nombre, "JPEG", quality=70)
    return nombre


def _registrar(do, tipo, valor, foto="", uid=""):
    """Guarda el gasto y lo suma como costo (ya pagado) del DO."""
    gasto = GastoViaje(do_id=do.id, tipo=tipo, detalle=request.form.get("detalle", "").strip()[:150],
                       valor=valor, fecha=a_fecha(request.form.get("fecha")) or _hoy(), foto=foto, uid=uid)
    db.session.add(gasto)
    db.session.flush()
    concepto = f"Gasto de viaje · {tipo}" + (f": {gasto.detalle}" if gasto.detalle else "")
    db.session.add(MovimientoDO(do=do, tipo="costo", concepto=concepto[:200], tercero="Gasto de viaje",
                                moneda="COP", valor=valor, factura=gasto.referencia, fecha=gasto.fecha,
                                liquidado=True))
    db.session.commit()


# ------------------------------------------------- Sin señal: pantalla que se guarda en el celular

@bp.route("/rapido")
def rapido():
    return render_template("gastos/rapido.html", tipos=TIPOS)


@bp.route("/sw.js")
def sw():
    return Response(render_template("gastos/sw.js"), mimetype="text/javascript")


@bp.route("/app.webmanifest")
def manifiesto():
    return Response(json.dumps({
        "name": "Gastos de viaje", "short_name": "Gastos", "start_url": url_for("gastos.rapido"), "scope": "/",
        "display": "standalone", "background_color": "#F4F6FA", "theme_color": "#363334",
        "icons": [{"src": url_for("gastos.icono"), "sizes": "512x512", "type": "image/png"}],
    }), mimetype="application/manifest+json")


@bp.route("/icono.png")
def icono():
    """El logo de la empresa centrado sobre blanco, para el ícono del celular."""
    lienzo = Image.new("RGB", (512, 512), "white")
    emp = Empresa.actual()
    ruta = Path(current_app.config["UPLOAD_DIR"]) / emp.logo if emp.logo else None
    try:
        logo = Image.open(ruta).convert("RGBA")
        logo.thumbnail((420, 420))
        lienzo.paste(logo, ((512 - logo.width) // 2, (512 - logo.height) // 2), logo)
    except Exception:  # noqa: BLE001 - sin logo (o ilegible): un cuadro del color de la marca
        lienzo = Image.new("RGB", (512, 512), "#E8333A")
    salida = io.BytesIO()
    lienzo.save(salida, "PNG")
    return Response(salida.getvalue(), mimetype="image/png")


@bp.route("/api/estado")
@con_finanzas
def api_estado():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return jsonify(csrf=session["_csrf"], operaciones=[
        {"id": o.id, "nombre": f"{o.numero} · {o.cliente.razon_social}"}
        for o in Operacion.query.order_by(Operacion.id.desc()) if o.estado != "anulado"])


@bp.route("/api/gasto", methods=["POST"])
@con_finanzas
def api_gasto():
    uid = request.form.get("uid", "").strip()[:40]
    if uid and GastoViaje.query.filter_by(uid=uid).first():
        return jsonify(ok=True)  # ya había llegado
    do = db.session.get(Operacion, request.form.get("do_id", type=int) or 0)
    valor = a_numero(request.form.get("valor"), 0)
    if not uid or not do or do.estado == "anulado" or valor <= 0:
        return jsonify(ok=False, error="El DO ya no existe o el valor no es válido."), 400
    tipo = request.form.get("tipo") if request.form.get("tipo") in dict(TIPOS) else "Otro"
    _registrar(do, tipo, valor, uid=uid)
    return jsonify(ok=True)


@bp.route("/", methods=["GET", "POST"])
@con_finanzas
def inicio():
    operaciones = [o for o in Operacion.query.order_by(Operacion.id.desc()) if o.estado != "anulado"]
    if request.method == "POST":
        do = obtener(Operacion, request.form.get("do_id", type=int) or 0)
        valor = a_numero(request.form.get("valor"), 0)
        if valor <= 0:
            flash("Escribe el valor del gasto.", "error")
            return redirect(url_for("gastos.inicio", do=do.id))
        tipo = request.form.get("tipo") if request.form.get("tipo") in dict(TIPOS) else "Otro"
        foto, archivo = "", request.files.get("foto")
        if archivo and archivo.filename:
            try:
                foto = _guardar_foto(archivo)
            except Exception:  # noqa: BLE001 - no es una imagen válida
                flash("No pude leer la foto. Guarda el gasto sin ella o toma otra.", "error")
                return redirect(url_for("gastos.inicio", do=do.id))
        _registrar(do, tipo, valor, foto=foto)
        flash("Gasto guardado y sumado a los costos del DO.", "ok")
        return redirect(url_for("gastos.inicio", do=do.id))

    elegido = request.args.get("do", type=int)
    do = next((o for o in operaciones if o.id == elegido), operaciones[0] if operaciones else None)
    gastos = del_do(do.id) if do else []
    return render_template("gastos/inicio.html", operaciones=operaciones, do=do, gastos=gastos, tipos=TIPOS,
                           iconos=dict(TIPOS), total=sum(g.valor for g in gastos), hoy=_hoy())


@bp.route("/<int:ident>/foto")
@con_finanzas
def foto(ident):
    gasto = obtener(GastoViaje, ident)
    if not gasto.foto or not gasto.ruta_foto.exists():
        abort(404)
    return send_file(gasto.ruta_foto, mimetype="image/jpeg")


@bp.route("/<int:ident>/quitar", methods=["POST"])
@con_finanzas
def quitar(ident):
    gasto = obtener(GastoViaje, ident)
    movimiento, do_id = gasto.movimiento(), gasto.do_id
    if movimiento:
        db.session.delete(movimiento)
    if gasto.foto:
        gasto.ruta_foto.unlink(missing_ok=True)
    db.session.delete(gasto)
    db.session.commit()
    flash("Gasto quitado, también de los costos del DO.", "ok")
    return redirect(url_for("gastos.inicio", do=do_id))
