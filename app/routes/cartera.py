"""Cartera y gastos: lo que deben los clientes, lo que se debe y los gastos de la empresa."""
from datetime import date, timedelta

from flask import Blueprint, Response, flash, redirect, render_template, request, url_for

from .. import db
from ..models import (CATEGORIAS_PAGO, AbonoCartera, Anticipo, AnticipoRecibido, Cliente, CuentaCartera, Operacion,
                      EstadoCuenta, Proveedor)
from . import a_fecha, a_numero, obtener
from .usuarios import con_finanzas

bp = Blueprint("cartera", __name__, url_prefix="/cartera")

PLAZO_DIAS = 30


def resumen():
    """Saldos por moneda, vencidos y gastos del mes."""
    cuentas = CuentaCartera.query.all()
    totales = {t: {} for t in ("cobrar", "cobrar_vencido", "pagar", "pagar_vencido", "gastos_mes", "anticipos")}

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
    for a in AnticipoRecibido.query.all():
        sumar("anticipos", a.moneda, max(a.disponible, 0))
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
            fila = terceros.setdefault((c.tercero or "Sin nombre", c.cliente_id), {})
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
    cuenta = obtener(CuentaCartera, ident)
    return render_template("cartera/ver.html", c=cuenta, anticipos=_anticipos_para(cuenta))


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


# ---------------------------------------------------------------- Anticipos de clientes

def _anticipos_para(cuenta):
    """Anticipos con dinero disponible del mismo cliente y la misma moneda."""
    if cuenta.tipo != "cobrar" or cuenta.saldo <= 0:
        return []
    return [a for a in AnticipoRecibido.query.filter_by(moneda=cuenta.moneda).order_by(AnticipoRecibido.fecha).all()
            if a.disponible > 0 and (a.cliente_id == cuenta.cliente_id if cuenta.cliente_id
                                     else (a.tercero or "").lower() == (cuenta.tercero or "").lower())]


@bp.route("/anticipos")
@con_finanzas
def anticipos():
    ver = request.args.get("ver", "disponibles")
    lista_anticipos = AnticipoRecibido.query.order_by(AnticipoRecibido.fecha.desc(), AnticipoRecibido.id.desc()).all()
    if ver != "todos":
        lista_anticipos = [a for a in lista_anticipos if a.disponible > 0]
    return render_template("cartera/anticipos.html", anticipos=lista_anticipos, ver=ver, totales=resumen())


@bp.route("/anticipos/nuevo", methods=["GET", "POST"])
@con_finanzas
def nuevo_anticipo():
    solicitud = db.session.get(Anticipo, request.values.get("solicitud_id", type=int) or 0)
    anticipo = AnticipoRecibido(fecha=date.today(), moneda="COP", valor=0, devuelto=0,
                                cliente_id=request.args.get("cliente_id", type=int))
    if solicitud and request.method == "GET":
        anticipo.cliente_id, anticipo.do_id = solicitud.cliente_id, solicitud.do_id
        anticipo.moneda, anticipo.valor = solicitud.moneda or "COP", solicitud.total
        anticipo.nota = f"Solicitud de fondos {solicitud.numero}"
    if request.method == "POST":
        eleccion = request.form.get("tercero_id", "")
        cliente = db.session.get(Cliente, int(eleccion)) if eleccion.isdigit() else None
        do = db.session.get(Operacion, request.form.get("do_id", type=int) or 0)
        anticipo.cliente_id = cliente.id if cliente else None
        anticipo.tercero = cliente.razon_social if cliente else request.form.get("tercero", "").strip()
        anticipo.fecha = a_fecha(request.form.get("fecha")) or date.today()
        anticipo.moneda = request.form.get("moneda") if request.form.get("moneda") in ("COP", "USD", "EUR") else "COP"
        anticipo.valor = a_numero(request.form.get("valor"), 0)
        anticipo.do_id = do.id if do else None
        anticipo.solicitud_id = solicitud.id if solicitud else None
        anticipo.nota = request.form.get("nota", "").strip()
        if not anticipo.tercero:
            flash("Elige o escribe el cliente que entregó el anticipo.", "error")
        elif anticipo.valor <= 0:
            flash("Escribe el valor recibido.", "error")
        else:
            db.session.add(anticipo)
            db.session.flush()
            # La solicitud de fondos queda pagada cuando lo recibido la cubre
            if solicitud and solicitud.estado != "anulada":
                recibido = sum(a.valor for a in AnticipoRecibido.query.filter_by(solicitud_id=solicitud.id,
                                                                                 moneda=solicitud.moneda or "COP"))
                if recibido + 0.005 >= solicitud.total:
                    solicitud.estado, solicitud.fecha_pago = "pagada", anticipo.fecha
            db.session.commit()
            flash("Anticipo registrado.", "ok")
            return redirect(url_for("cartera.ver_anticipo", ident=anticipo.id))
    return render_template("cartera/anticipo_form.html", a=anticipo, solicitud=solicitud,
                           clientes=Cliente.query.filter_by(activo=True).order_by(Cliente.razon_social).all(),
                           operaciones=Operacion.query.order_by(Operacion.id.desc()).all())


@bp.route("/anticipos/<int:ident>")
@con_finanzas
def ver_anticipo(ident):
    anticipo = obtener(AnticipoRecibido, ident)
    facturas = [c for c in CuentaCartera.query.filter_by(tipo="cobrar", moneda=anticipo.moneda)
                .order_by(CuentaCartera.vence).all()
                if c.saldo > 0 and anticipo.disponible > 0 and (
                    c.cliente_id == anticipo.cliente_id if anticipo.cliente_id
                    else (c.tercero or "").lower() == (anticipo.tercero or "").lower())]
    return render_template("cartera/anticipo_ver.html", a=anticipo, facturas=facturas)


@bp.route("/anticipos/<int:ident>/aplicar", methods=["POST"])
@con_finanzas
def aplicar_anticipo(ident):
    """Cruza el anticipo con una factura: se aplica lo que alcance (disponible o saldo)."""
    anticipo = obtener(AnticipoRecibido, ident)
    cuenta = obtener(CuentaCartera, request.form.get("cuenta_id", type=int) or 0)
    valor = min(anticipo.disponible, cuenta.saldo)
    mismo = (anticipo.cliente_id == cuenta.cliente_id if anticipo.cliente_id or cuenta.cliente_id
             else (anticipo.tercero or "").lower() == (cuenta.tercero or "").lower())
    if cuenta.tipo != "cobrar" or cuenta.moneda != anticipo.moneda or not mismo or valor <= 0:
        flash("Ese anticipo no se puede aplicar a esa factura.", "error")
    else:
        cuenta.abonos.append(AbonoCartera(fecha=date.today(), valor=valor, anticipo=anticipo,
                                          nota=f"Anticipo del {anticipo.fecha:%d/%m/%Y}"))
        db.session.commit()
        flash("Anticipo aplicado a la factura.", "ok")
    return redirect(url_for("cartera.ver_cuenta", ident=cuenta.id))


@bp.route("/anticipos/<int:ident>/devolver", methods=["POST"])
@con_finanzas
def devolver_anticipo(ident):
    anticipo = obtener(AnticipoRecibido, ident)
    valor = a_numero(request.form.get("valor"), 0)
    if valor <= 0 or round(valor - anticipo.disponible, 2) > 0:
        flash("El valor a devolver debe ser mayor que cero y no superar lo disponible.", "error")
    else:
        anticipo.devuelto = round((anticipo.devuelto or 0) + valor, 2)
        db.session.commit()
        flash("Devolución registrada.", "ok")
    return redirect(url_for("cartera.ver_anticipo", ident=anticipo.id))


@bp.route("/anticipos/<int:ident>/eliminar", methods=["POST"])
@con_finanzas
def eliminar_anticipo(ident):
    anticipo = obtener(AnticipoRecibido, ident)
    if anticipo.aplicaciones:
        flash("Este anticipo está aplicado a facturas. Quita primero esos abonos.", "error")
        return redirect(url_for("cartera.ver_anticipo", ident=anticipo.id))
    db.session.delete(anticipo)
    db.session.commit()
    flash("Anticipo eliminado.", "ok")
    return redirect(url_for("cartera.anticipos"))


# ---------------------------------------------------------------- Estado de cuenta

@bp.route("/estado/<int:cliente_id>.pdf")
@con_finanzas
def estado_pdf(cliente_id):
    from ..services import pdf

    estado = EstadoCuenta(obtener(Cliente, cliente_id))
    return Response(pdf.pdf_estado_cuenta(estado), mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="estado-de-cuenta-{cliente_id}.pdf"'})


@bp.route("/estado/<int:cliente_id>/correo", methods=["POST"])
@con_finanzas
def estado_correo(cliente_id):
    """Deja un borrador con el PDF adjunto; se envía solo cuando el usuario lo revisa."""
    from ..services import correo as servicio_correo

    borrador = servicio_correo.borrador_estado_cuenta(EstadoCuenta(obtener(Cliente, cliente_id)))
    return redirect(url_for("correos.editar", ident=borrador.id))
