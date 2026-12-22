"""Informes: cotizaciones por mes, aceptación, clientes, DO por tipo y rentabilidad."""
from collections import Counter, defaultdict
from datetime import date

from flask import Blueprint, render_template, request

from ..models import Cotizacion, Operacion
from .usuarios import con_finanzas

bp = Blueprint("informes", __name__, url_prefix="/informes")

MESES_CORTOS = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]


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

    # Rentabilidad por mes (según la fecha de apertura del DO), por moneda
    rent = []
    for m in range(1, 13):
        sumas = defaultdict(lambda: {"ingresos": 0.0, "costos": 0.0})
        n = 0
        for o in ops:
            if o.fecha_apertura.month != m or not o.movimientos:
                continue
            n += 1
            res, _ = o.rentabilidad()
            for mon, r in res.items():
                sumas[mon]["ingresos"] += r["ingresos"]
                sumas[mon]["costos"] += r["costos"]
        if n:
            rent.append({"mes": MESES_CORTOS[m - 1], "do": n,
                         "monedas": {k: {**v, "utilidad": v["ingresos"] - v["costos"]} for k, v in sorted(sumas.items())}})
    rent_total = defaultdict(lambda: {"ingresos": 0.0, "costos": 0.0, "utilidad": 0.0})
    for fila in rent:
        for mon, v in fila["monedas"].items():
            for k in ("ingresos", "costos", "utilidad"):
                rent_total[mon][k] += v[k]

    anios = sorted({c.fecha.year for c in Cotizacion.query.all()} | {hoy.year}, reverse=True)
    return render_template("informes.html", anio=anio, anios=anios, meses=meses, top=top, por_tipo=por_tipo,
                           por_modalidad=por_modalidad, rent=rent, rent_total=dict(rent_total),
                           kpi={"cotizaciones": len(cots), "aceptadas": len(aceptadas), "decididas": len(decididas),
                                "tasa": round(len(aceptadas) / len(decididas) * 100) if decididas else None,
                                "usd": sum(c.total_servicios for c in aceptadas if c.moneda == "USD"),
                                "cop": sum(c.total_servicios for c in aceptadas if c.moneda == "COP"), "do": len(ops)})
