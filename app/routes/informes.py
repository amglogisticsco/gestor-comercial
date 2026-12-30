"""Informes: cotizaciones por mes, aceptación, clientes, DO por tipo y rentabilidad."""
from collections import Counter, defaultdict
from datetime import date

from flask import Blueprint, Response, render_template, request, send_file

from ..models import Cotizacion, Operacion
from ..services import informe_do
from . import obtener
from .usuarios import con_finanzas

bp = Blueprint("informes", __name__, url_prefix="/informes")

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _del_anio(anio):
    ops = [o for o in Operacion.query.all() if o.fecha_apertura and o.fecha_apertura.year == anio and o.estado != "anulado"]
    return [informe_do.informe(o) for o in sorted(ops, key=lambda o: o.numero)]


MESES_CORTOS = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]


def _rentabilidad_en_pesos(ops):
    """(filas por mes de apertura, total del año, DO que no se pueden convertir a pesos)."""
    def fila(mes, totales):
        ingresos, costos = sum(t["ingresos"] for t in totales), sum(t["costos"] for t in totales)
        return {"mes": mes, "do": len(totales), "ingresos": ingresos, "costos": costos, "utilidad": ingresos - costos,
                "margen": round((ingresos - costos) / ingresos * 100, 1) if ingresos else None}

    por_mes, sin_pesos = defaultdict(list), []
    for o in sorted(ops, key=lambda o: o.numero):
        if not o.movimientos:
            continue
        _, total = o.rentabilidad()
        if total:
            por_mes[o.fecha_apertura.month].append(total)
        else:
            sin_pesos.append(o)
    filas = [fila(MESES_CORTOS[m - 1], por_mes[m]) for m in sorted(por_mes)]
    return filas, fila("Total", [t for m in por_mes for t in por_mes[m]]), sin_pesos


@bp.route("/")
@con_finanzas
def inicio():
    hoy = date.today()
    anio = request.args.get("anio", type=int) or hoy.year
    cots = [c for c in Cotizacion.query.all() if c.fecha.year == anio and c.estado != "reemplazada"]
    ops = [o for o in Operacion.query.all() if o.fecha_apertura and o.fecha_apertura.year == anio and o.estado != "anulado"]

    meses = []
    for m in range(1, 13):
        del_mes = [c for c in cots if c.fecha.month == m]
        meses.append({
            "nombre": MESES_CORTOS[m - 1], "cotizaciones": len(del_mes),
            "aceptadas": sum(1 for c in del_mes if c.estado == "aprobada"),
            "usd": sum(c.total_servicios for c in del_mes if c.moneda == "USD"),
            "cop": sum(c.total_servicios for c in del_mes if c.moneda == "COP"),
            "do": sum(1 for o in ops if o.fecha_apertura.month == m),
            "futuro": anio == hoy.year and m > hoy.month,
        })
    decididas = [c for c in cots if c.estado not in ("borrador",)]
    aceptadas = [c for c in cots if c.estado == "aprobada"]

    clientes = defaultdict(lambda: {"cotizaciones": 0, "aceptadas": 0, "usd": 0.0, "cop": 0.0, "do": 0})
    for c in cots:
        r = clientes[c.cliente.razon_social]
        r["cotizaciones"] += 1
        if c.estado == "aprobada":
            r["aceptadas"] += 1
            r["usd" if c.moneda == "USD" else "cop"] += c.total_servicios
    for o in ops:
        clientes[o.cliente.razon_social]["do"] += 1
    top = sorted(clientes.items(), key=lambda x: (x[1]["aceptadas"], x[1]["usd"], x[1]["cop"], x[1]["cotizaciones"]),
                 reverse=True)[:8]

    por_tipo = Counter(o.tipo_operacion or "Sin tipo" for o in ops).most_common()
    por_modalidad = Counter(o.modalidad or "Sin modalidad" for o in ops).most_common()

    rent, rent_total, sin_pesos = _rentabilidad_en_pesos(ops)

    anios = sorted({c.fecha.year for c in Cotizacion.query.all()} | {hoy.year}, reverse=True)
    return render_template("informes.html", por_do=_del_anio(anio), anio=anio, anios=anios, meses=meses, top=top, por_tipo=por_tipo,
                           por_modalidad=por_modalidad, rent=rent, rent_total=rent_total, sin_pesos=sin_pesos,
                           kpi={"cotizaciones": len(cots), "aceptadas": len(aceptadas), "decididas": len(decididas),
                                "tasa": round(len(aceptadas) / len(decididas) * 100) if decididas else None,
                                "usd": sum(c.total_servicios for c in aceptadas if c.moneda == "USD"),
                                "cop": sum(c.total_servicios for c in aceptadas if c.moneda == "COP"), "do": len(ops)})


@bp.route("/do.xlsx")
@con_finanzas
def resumen_excel():
    anio = request.args.get("anio", type=int) or date.today().year
    return send_file(informe_do.excel_resumen(_del_anio(anio)), mimetype=XLSX, as_attachment=True,
                     download_name=f"Informe por DO {anio}.xlsx")


@bp.route("/do/<int:ident>.pdf")
@con_finanzas
def do_pdf(ident):
    from ..services.pdf import pdf_informe_do

    do = obtener(Operacion, ident)
    contenido = pdf_informe_do(informe_do.informe(do))
    return Response(contenido, mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="Informe {do.numero}.pdf"'})


@bp.route("/do/<int:ident>.xlsx")
@con_finanzas
def do_excel(ident):
    do = obtener(Operacion, ident)
    return send_file(informe_do.excel_do(informe_do.informe(do)), mimetype=XLSX, as_attachment=True,
                     download_name=f"Informe {do.numero}.xlsx")
