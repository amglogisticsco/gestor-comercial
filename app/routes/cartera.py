"""Cartera y gastos: lo que deben los clientes, lo que se debe y los gastos de la empresa."""
from datetime import date, timedelta

from flask import Blueprint, flash, redirect, render_template, request, url_for

from .. import db
from ..models import CATEGORIAS_PAGO, AbonoCartera, Cliente, CuentaCartera, Operacion, Proveedor
from . import a_fecha, a_numero, obtener
from .usuarios import con_finanzas

bp = Blueprint("cartera", __name__, url_prefix="/cartera")

PLAZO_DIAS = 30


def resumen():
    """Saldos por moneda, vencidos y gastos del mes."""
    cuentas = CuentaCartera.query.all()
    totales = {t: {} for t in ("cobrar", "cobrar_vencido", "pagar", "pagar_vencido", "gastos_mes")}

    def sumar(clave, moneda, valor):
        if valor:
            totales[clave][moneda] = totales[clave].get(moneda, 0) + valor

    inicio_mes = date.today().replace(day=1)
    for c in cuentas:
        sumar(c.tipo, c.moneda, max(c.saldo, 0))
        if c.dias_mora:
            sumar(c.tipo + "_vencido", c.moneda, c.saldo)
        if c.tipo == "pagar" and c.fecha and c.fecha >= inicio_mes and c.categoria != "Proveedor de operación":
            sumar("gastos_mes", c.moneda, c.valor)
    return totales


@bp.route("/")
@con_finanzas
def lista():
    tipo = "pagar" if request.args.get("tipo") == "pagar" else "cobrar"
    ver = request.args.get("ver", "pendientes")
    q = request.args.get("q", "").strip()
    cuentas = CuentaCartera.query.filter_by(tipo=tipo).all()
    if ver == "vencidas":
        cuentas = [c for c in cuentas if c.estado == "vencida"]
    elif ver == "pagadas":
        cuentas = [c for c in cuentas if c.estado == "pagada"]
    elif ver != "todas":
        cuentas = [c for c in cuentas if c.saldo > 0]
    if q:
        aguja = q.lower()
        cuentas = [c for c in cuentas if aguja in " ".join(
            [c.tercero or "", c.numero or "", c.concepto or "", c.categoria or "", c.do.numero if c.do else ""]).lower()]
    # Primero lo que vence antes; las pagadas, de la más reciente a la más antigua
    cuentas.sort(key=lambda c: (c.vence or date.max, c.id), reverse=ver == "pagadas")
    terceros = {}
    for c in cuentas:
        if c.saldo > 0:
            fila = terceros.setdefault(c.tercero or "Sin nombre", {})
            fila[c.moneda] = fila.get(c.moneda, 0) + c.saldo
    return render_template("cartera/lista.html", cuentas=cuentas, tipo=tipo, ver=ver, q=q, totales=resumen(),
                           terceros=sorted(terceros.items(), key=lambda x: -sum(x[1].values())))


def _guardar(cuenta):
    cuenta.tipo = "pagar" if request.form.get("tipo") == "pagar" else "cobrar"
    cuenta.cliente_id = cuenta.proveedor_id = None
    eleccion = request.form.get("tercero_id", "")
    nombre = request.form.get("tercero", "").strip()
    if cuenta.tipo == "cobrar" and eleccion.startswith("c") and eleccion[1:].isdigit():
        cliente = db.session.get(Cliente, int(eleccion[1:]))
        if cliente:
            cuenta.cliente_id, nombre = cliente.id, cliente.razon_social
    elif cuenta.tipo == "pagar" and eleccion.startswith("p") and eleccion[1:].isdigit():
        proveedor = db.session.get(Proveedor, int(eleccion[1:]))
        if proveedor:
            cuenta.proveedor_id, nombre = proveedor.id, proveedor.nombre
    cuenta.tercero = nombre
    cuenta.numero = request.form.get("numero", "").strip()
    cuenta.concepto = request.form.get("concepto", "").strip()
    categoria = request.form.get("categoria", "")
    cuenta.categoria = categoria if cuenta.tipo == "pagar" and categoria in CATEGORIAS_PAGO else ""
    cuenta.fecha = a_fecha(request.form.get("fecha")) or date.today()
    cuenta.vence = a_fecha(request.form.get("vence")) or cuenta.fecha + timedelta(days=PLAZO_DIAS)
    cuenta.moneda = request.form.get("moneda") if request.form.get("moneda") in ("COP", "USD", "EUR") else "COP"
    cuenta.valor = a_numero(request.form.get("valor"), 0)
    do = db.session.get(Operacion, request.form.get("do_id", type=int) or 0)
    cuenta.do_id = do.id if do else None
    if not cuenta.tercero:
        return "Elige o escribe a quién corresponde."
    if cuenta.valor <= 0:
        return "Escribe el valor de la factura o el gasto."
    if cuenta.valor < cuenta.abonado:
        return "El valor no puede ser menor que lo ya abonado."
    if cuenta.numero:
        with db.session.no_autoflush:
            otra = CuentaCartera.query.filter(CuentaCartera.tipo == cuenta.tipo, CuentaCartera.numero == cuenta.numero,
                                              CuentaCartera.tercero == cuenta.tercero,
                                              CuentaCartera.id != (cuenta.id or 0)).first()
        if otra:
            return f"La factura {cuenta.numero} de {cuenta.tercero} ya está registrada."
    return None


def _formulario(cuenta):
    return render_template(
        "cartera/form.html", c=cuenta, categorias=CATEGORIAS_PAGO,
        clientes=Cliente.query.filter_by(activo=True).order_by(Cliente.razon_social).all(),
        proveedores=Proveedor.query.filter_by(activo=True).order_by(Proveedor.nombre).all(),
        operaciones=Operacion.query.order_by(Operacion.id.desc()).all())


@bp.route("/nueva", methods=["GET", "POST"])
@con_finanzas
def nueva():
    tipo = "pagar" if request.args.get("tipo") == "pagar" else "cobrar"
    cuenta = CuentaCartera(tipo=tipo, moneda="COP", fecha=date.today(), valor=0,
                           vence=date.today() + timedelta(days=PLAZO_DIAS),
                           do_id=request.args.get("do_id", type=int))
    if request.method == "POST":
        error = _guardar(cuenta)
        if not error:
            if request.form.get("ya_pagada") == "1":
                cuenta.abonos.append(AbonoCartera(fecha=cuenta.fecha, valor=cuenta.valor, nota="Pagado al registrar"))
            db.session.add(cuenta)
            db.session.commit()
            flash("Registrado.", "ok")
            return redirect(url_for("cartera.ver_cuenta", ident=cuenta.id))
        flash(error, "error")
    return _formulario(cuenta)


@bp.route("/<int:ident>/editar", methods=["GET", "POST"])
@con_finanzas
def editar(ident):
    cuenta = obtener(CuentaCartera, ident)
    if request.method == "POST":
        error = _guardar(cuenta)
        if not error:
            db.session.commit()
            flash("Cambios guardados.", "ok")
            return redirect(url_for("cartera.ver_cuenta", ident=cuenta.id))
        flash(error, "error")
        pagina = _formulario(cuenta)
        db.session.rollback()
        return pagina
    return _formulario(cuenta)


@bp.route("/<int:ident>")
@con_finanzas
def ver_cuenta(ident):
    return render_template("cartera/ver.html", c=obtener(CuentaCartera, ident))


@bp.route("/<int:ident>/abonos", methods=["POST"])
@con_finanzas
def abonar(ident):
    cuenta = obtener(CuentaCartera, ident)
    valor = a_numero(request.form.get("valor"), 0)
    if valor <= 0:
        flash("Escribe el valor del abono.", "error")
    elif round(valor - cuenta.saldo, 2) > 0:
        flash("El abono es mayor que el saldo.", "error")
    else:
        cuenta.abonos.append(AbonoCartera(fecha=a_fecha(request.form.get("fecha")) or date.today(), valor=valor,
                                          nota=request.form.get("nota", "").strip()))
        db.session.commit()
        flash("Abono registrado." + (" La cuenta quedó pagada." if cuenta.saldo <= 0 else ""), "ok")
    return redirect(url_for("cartera.ver_cuenta", ident=cuenta.id))


@bp.route("/<int:ident>/abonos/<int:abono_id>/quitar", methods=["POST"])
@con_finanzas
def quitar_abono(ident, abono_id):
    abono = AbonoCartera.query.filter_by(id=abono_id, cuenta_id=ident).first_or_404()
    db.session.delete(abono)
    db.session.commit()
    flash("Abono quitado.", "ok")
    return redirect(url_for("cartera.ver_cuenta", ident=ident))


@bp.route("/<int:ident>/eliminar", methods=["POST"])
@con_finanzas
def eliminar(ident):
    cuenta = obtener(CuentaCartera, ident)
    tipo = cuenta.tipo
    db.session.delete(cuenta)
    db.session.commit()
    flash("Registro eliminado.", "ok")
    return redirect(url_for("cartera.lista", tipo=tipo))
