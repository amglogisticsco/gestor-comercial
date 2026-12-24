from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import or_

from .. import db
from ..models import (ESTADOS_TARIFA, MONEDAS, TIPOS_OPERACION, TIPOS_PROVEEDOR, Cliente, Proveedor, Servicio, Tarifa,
                      asignar_codigos, obtener_proveedor, registrar_cambio_tarifa)
from . import a_fecha, a_numero, obtener

bp = Blueprint("tarifas", __name__, url_prefix="/tarifas")


@bp.route("/")
def lista():
    q = request.args.get("q", "").strip()
    estado = request.args.get("estado", "")
    consulta = Tarifa.query.join(Servicio)
    if q:
        patron = f"%{q}%"
        consulta = consulta.filter(or_(Tarifa.codigo.ilike(patron), Tarifa.origen.ilike(patron),
                                       Tarifa.destino.ilike(patron), Tarifa.proveedor.ilike(patron),
                                       Servicio.nombre.ilike(patron), Servicio.codigo.ilike(patron),
                                       Tarifa.proceso.ilike(patron),
                                       Tarifa.cliente.has(Cliente.razon_social.ilike(patron))))
    tarifas = consulta.order_by(Tarifa.codigo).all()
    conteo = {k: sum(1 for t in tarifas if t.estado == k) for k in ESTADOS_TARIFA}
    por_vencer = sum(1 for t in tarifas if t.por_vencer)
    if estado == "por_vencer":
        tarifas = sorted((t for t in tarifas if t.por_vencer), key=lambda t: t.vigencia_hasta)
    elif estado:
        tarifas = [t for t in tarifas if t.estado == estado]
    return render_template("tarifas/lista.html", tarifas=tarifas, q=q, estado=estado, estados=ESTADOS_TARIFA,
                           conteo=conteo, por_vencer=por_vencer)


@bp.route("/nueva", methods=["GET", "POST"])
@bp.route("/<int:ident>", methods=["GET", "POST"])
def editar(ident=None):
    tarifa = obtener(Tarifa, ident) if ident else Tarifa(activo=True, moneda="USD",
                                                         servicio_id=request.args.get("servicio_id", type=int),
                                                         proveedor_id=request.args.get("proveedor_id", type=int))
    if request.method == "POST":
        servicio = db.session.get(Servicio, request.form.get("servicio_id", type=int) or 0)
        if servicio is None:
            flash("Selecciona el servicio de la tarifa.", "error")
        else:
            tarifa.servicio = servicio
            cliente = db.session.get(Cliente, request.form.get("cliente_id", type=int) or 0)
            tarifa.cliente_id = cliente.id if cliente else None
            tarifa.proceso = request.form.get("proceso") if request.form.get("proceso") in TIPOS_OPERACION else ""
            eleccion = request.form.get("proveedor_id", "")
            if eleccion == "nuevo" and request.form.get("nuevo_proveedor", "").strip():
                proveedor = obtener_proveedor(request.form["nuevo_proveedor"], servicio)
                if request.form.get("nuevo_tipo") in TIPOS_PROVEEDOR:
                    proveedor.tipo = request.form["nuevo_tipo"]
            else:
                proveedor = db.session.get(Proveedor, int(eleccion)) if eleccion.isdigit() else None
            tarifa.proveedor_id = proveedor.id if proveedor else None
            tarifa.proveedor = proveedor.nombre if proveedor else ""
            for campo in ("origen", "destino", "observaciones"):
                setattr(tarifa, campo, request.form.get(campo, "").strip())
            registrar_cambio_tarifa(
                tarifa, a_numero(request.form.get("valor")),
                request.form.get("moneda") if request.form.get("moneda") in MONEDAS else "USD",
                a_fecha(request.form.get("vigencia_desde")), a_fecha(request.form.get("vigencia_hasta")),
                current_user.nombre)
            tarifa.activo = request.form.get("activo", "1") == "1"
            if not tarifa.id:
                db.session.add(tarifa)
            asignar_codigos()
            db.session.commit()
            flash(f"Tarifa {tarifa.codigo} guardada.", "ok")
            return redirect(url_for("tarifas.lista"))
    servicios = Servicio.query.filter_by(activo=True).order_by(Servicio.nombre).all()
    clientes = Cliente.query.filter_by(activo=True).order_by(Cliente.razon_social).all()
    proveedores = Proveedor.query.filter(Proveedor.activo.is_(True), Proveedor.tipo != "Agente internacional") \
        .order_by(Proveedor.tipo, Proveedor.nombre).all()
    return render_template("tarifas/form.html", t=tarifa, servicios=servicios, monedas=MONEDAS, clientes=clientes,
                           procesos=TIPOS_OPERACION, proveedores=proveedores, tipos_proveedor=TIPOS_PROVEEDOR)


@bp.route("/<int:ident>/duplicar", methods=["POST"])
def duplicar(ident):
    t = obtener(Tarifa, ident)
    copia = Tarifa(servicio_id=t.servicio_id, cliente_id=t.cliente_id, proceso=t.proceso, origen=t.origen,
                   destino=t.destino, proveedor=t.proveedor, proveedor_id=t.proveedor_id,
                   moneda=t.moneda, valor=t.valor, observaciones=t.observaciones, activo=True)
    db.session.add(copia)
    asignar_codigos()
    db.session.commit()
    flash(f"Se creó {copia.codigo} como copia de {t.codigo}. Actualiza el valor y la vigencia.", "ok")
    return redirect(url_for("tarifas.editar", ident=copia.id))


@bp.route("/<int:ident>/actualizar", methods=["POST"])
def actualizar(ident):
    """Actualización rápida desde la lista: nuevo valor y vigencia, con historial."""
    t = obtener(Tarifa, ident)
    valor = a_numero(request.form.get("valor"), t.valor)
    moneda = request.form.get("moneda") if request.form.get("moneda") in MONEDAS else t.moneda
    desde = a_fecha(request.form.get("vigencia_desde")) or t.vigencia_desde
    hasta = a_fecha(request.form.get("vigencia_hasta")) or t.vigencia_hasta
    anterior = t.valor
    registrar_cambio_tarifa(t, valor, moneda, desde, hasta, current_user.nombre)
    t.activo = True
    db.session.commit()
    from ..filtros import moneda as fmt

    cambio = f"{fmt(anterior, moneda)} → {fmt(valor, moneda)}" if round(anterior or 0, 2) != round(valor, 2) else "vigencia actualizada"
    flash(f"Tarifa {t.codigo} actualizada: {cambio}.", "ok")
    return redirect(url_for("tarifas.lista", q=request.args.get("q", ""), estado=request.args.get("estado", "")) + f"#t{t.id}")
