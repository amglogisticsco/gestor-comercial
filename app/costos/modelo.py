"""Tablas propias del módulo y el cálculo del margen (sin IVA ni tributos)."""
from collections import Counter

from .. import db


class CostoCotizacion(db.Model):
    """Tasas y costos de una cotización. `marca` evita heredar datos si se reutiliza el id."""
    __tablename__ = "costo_cotizacion"
    cotizacion_id = db.Column(db.Integer, primary_key=True)
    marca = db.Column(db.String(40), default="")
    trm_usd = db.Column(db.Float, default=0)
    trm_eur = db.Column(db.Float, default=0)
    lineas = db.Column(db.JSON, default=list)  # [{clave, costo, moneda, proveedor}]


class CostoAjuste(db.Model):
    __tablename__ = "costo_ajuste"
    id = db.Column(db.Integer, primary_key=True)
    minimo = db.Column(db.Float, default=10)
    objetivo = db.Column(db.Float, default=15)


def ajuste():
    return db.session.get(CostoAjuste, 1) or CostoAjuste(id=1, minimo=10, objetivo=15)


def marca(cot):
    return cot.creado.isoformat() if cot.creado else ""


def guardado(cot):
    fila = db.session.get(CostoCotizacion, cot.id)
    return fila if fila and fila.marca == marca(cot) else None


def claves(items):
    """Cada línea se reconoce por su descripción (y el número de vez, si se repite)."""
    veces = Counter()
    salida = []
    for i in items:
        d = (i.descripcion or "").strip().lower()
        veces[d] += 1
        salida.append(f"{d}#{veces[d]}")
    return salida


def calcular(cot, datos=None):
    datos = datos or guardado(cot)
    costos = {x["clave"]: x for x in (datos.lineas or [])} if datos else {}
    pesos = {"COP": 1, "USD": datos.trm_usd if datos else 0, "EUR": datos.trm_eur if datos else 0}
    moneda = cot.moneda or "COP"
    lineas = []
    for item, clave in zip(cot.items, claves(cot.items)):
        x = costos.get(clave, {})
        costo, m = x.get("costo"), x.get("moneda") or moneda
        total = None
        if costo is not None:
            if m == moneda:
                total = costo * (item.cantidad or 0)
            elif pesos.get(m) and pesos.get(moneda):
                total = costo * (item.cantidad or 0) * pesos[m] / pesos[moneda]
        ganancia = None if total is None else round(item.total - total, 2)
        lineas.append({"item": item, "clave": clave, "costo": costo, "moneda": m, "proveedor": x.get("proveedor", ""),
                       "costo_total": total, "ganancia": ganancia,
                       "margen": ganancia / item.total * 100 if ganancia is not None and item.total else None})
    completa = bool(lineas) and all(x["costo_total"] is not None for x in lineas)
    venta = cot.subtotal
    costo = round(sum(x["costo_total"] or 0 for x in lineas), 2)
    ganancia = round(venta - costo, 2) if completa else None
    return {"cot": cot, "lineas": lineas, "completa": completa, "venta": venta, "costo": costo, "ganancia": ganancia,
            "ganancia_cop": round(ganancia * pesos[moneda]) if completa and pesos.get(moneda) else None,
            "margen": ganancia / venta * 100 if completa and venta else None,
            "pesos": pesos, "moneda": moneda}
