"""Base propia de partidas arancelarias con su arancel e IVA."""
from flask import Blueprint, flash, redirect, render_template, request, url_for
from sqlalchemy import or_

from .. import db
from ..models import PartidaArancelaria, normalizar_partida
from . import a_numero, obtener

bp = Blueprint("partidas", __name__, url_prefix="/partidas")


@bp.route("/", methods=["GET", "POST"])
def lista():
    if request.method == "POST":
        codigo = normalizar_partida(request.form.get("codigo", ""))
        if not codigo:
            flash("Escribe el número de la partida.", "error")
            return redirect(url_for("partidas.lista"))
        p = PartidaArancelaria.query.filter_by(codigo=codigo).first() or PartidaArancelaria(codigo=codigo)
        p.descripcion = request.form.get("descripcion", "").strip()
        p.arancel_pct = a_numero(request.form.get("arancel_pct"), 0)
        p.iva_pct = a_numero(request.form.get("iva_pct"), 19)
        p.notas = request.form.get("notas", "").strip()
        if not p.id:
            db.session.add(p)
        db.session.commit()
        flash(f"Partida {codigo} guardada.", "ok")
        return redirect(url_for("partidas.lista"))
    q = request.args.get("q", "").strip()
    consulta = PartidaArancelaria.query
    if q:
        patron = f"%{q}%"
        consulta = consulta.filter(or_(PartidaArancelaria.codigo.ilike(patron), PartidaArancelaria.descripcion.ilike(patron),
                                       PartidaArancelaria.codigo.ilike(f"%{normalizar_partida(q)}%")))
    editar = db.session.get(PartidaArancelaria, request.args.get("editar", type=int) or 0)
    return render_template("partidas.html", partidas=consulta.order_by(PartidaArancelaria.codigo).all(), q=q,
                           editar=editar)


@bp.route("/<int:ident>/eliminar", methods=["POST"])
def eliminar(ident):
    p = obtener(PartidaArancelaria, ident)
    codigo = p.codigo
    db.session.delete(p)
    db.session.commit()
    flash(f"Partida {codigo} eliminada de la base.", "ok")
    return redirect(url_for("partidas.lista"))
