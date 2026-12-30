from collections import defaultdict

from flask import Blueprint, flash, redirect, render_template, request, url_for

from .. import db
from ..models import MONEDAS, Cotizacion
from ..routes import a_numero, obtener
from ..routes.usuarios import con_finanzas
from .modelo import CostoAjuste, CostoCotizacion, ajuste, calcular, claves, guardado, marca

bp = Blueprint("costos", __name__, url_prefix="/costos", template_folder="templates")


@bp.route("/<int:ident>", methods=["GET", "POST"])
@con_finanzas
def ver(ident):
    cot = obtener(Cotizacion, ident)
    datos = guardado(cot)
    if request.method == "POST":
        fila = db.session.get(CostoCotizacion, cot.id) or CostoCotizacion(cotizacion_id=cot.id)
        fila.marca = marca(cot)
        fila.trm_usd = a_numero(request.form.get("trm_usd"), 0)
        fila.trm_eur = a_numero(request.form.get("trm_eur"), 0)
        lineas = []
        for n, clave in enumerate(claves(cot.items)):
            costo = a_numero(request.form.get(f"costo_{n}"), None)
            moneda = request.form.get(f"moneda_{n}")
            lineas.append({"clave": clave, "costo": costo, "moneda": moneda if moneda in MONEDAS else cot.moneda,
                           "proveedor": request.form.get(f"proveedor_{n}", "").strip()[:160]})
        fila.lineas = lineas
        a = ajuste()
        minimo = a_numero(request.form.get("minimo"), a.minimo)
        objetivo = a_numero(request.form.get("objetivo"), a.objetivo)
        a.minimo, a.objetivo = min(max(minimo, 0), 90), min(max(objetivo, 0), 90)
        db.session.add_all([fila, a])
        db.session.commit()
        flash("Costos guardados. La cotización no cambió.", "ok")
        return redirect(url_for("costos.ver", ident=cot.id))

    heredado = None
    if not datos:  # una revisión nueva arranca con los costos de la versión anterior
        for anterior in reversed([v for v in cot.versiones if v.id != cot.id]):
            datos = guardado(anterior)
            if datos:
                heredado = anterior.numero
                break
    return render_template("costos/ver.html", r=calcular(cot, datos), datos=datos, ajuste=ajuste(),
                           monedas=MONEDAS, heredado=heredado)


@bp.route("/")
@con_finanzas
def lista():
    ids = {f.cotizacion_id for f in CostoCotizacion.query.all()}
    filas = [calcular(c) for c in Cotizacion.query.order_by(Cotizacion.id.desc()).all()
             if c.id in ids and c.estado != "reemplazada" and guardado(c)]
    completas = [f for f in filas if f["margen"] is not None]

    def promedio(nombre):
        grupos = defaultdict(list)
        for f in completas:
            grupos[nombre(f["cot"]) or "—"].append(f["margen"])
        return sorted((k, len(v), sum(v) / len(v)) for k, v in grupos.items())

    resumenes = [("Por modalidad", promedio(lambda c: c.modalidad)),
                 ("Por cliente", promedio(lambda c: c.cliente.razon_social)),
                 ("Por ruta", promedio(lambda c: " → ".join(x for x in (c.origen, c.destino) if x)))]
    return render_template("costos/lista.html", filas=filas, resumenes=resumenes, ajuste=ajuste())
