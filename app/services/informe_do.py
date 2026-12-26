"""Informe de un DO: lo cotizado, los gastos y los saldos por cobrar y por pagar.

Un mismo gasto puede estar en la rentabilidad del DO y en Cartera; se cuenta una sola vez cuando coincide
el número de factura o, si no lo hay, la moneda y el valor.
"""
import io
from collections import defaultdict
from datetime import date

from ..models import AnticipoRecibido, CuentaCartera


def _sumar(pares):
    total = defaultdict(float)
    for moneda, valor in pares:
        total[moneda or "COP"] += valor or 0
    return {m: round(v, 2) for m, v in sorted(total.items()) if round(v, 2)}


def _emparejar(costos, pagos):
    """{id del movimiento: cuenta por pagar que es el mismo gasto}."""
    libres = list(pagos)
    pareja = {}
    numero = lambda t: (t or "").strip().lower()
    reglas = [lambda m, c: numero(m.factura) and numero(m.factura) == numero(c.numero) and m.moneda == c.moneda,
              lambda m, c: not (numero(m.factura) and numero(c.numero)) and m.moneda == c.moneda
              and round(m.valor or 0, 2) == round(c.valor or 0, 2)]
    for regla in reglas:
        for m in costos:
            if m.id in pareja:
                continue
            cuenta = next((c for c in libres if regla(m, c)), None)
            if cuenta:
                pareja[m.id] = cuenta
                libres.remove(cuenta)
    return pareja


def _anticipos(do, facturas):
    """Anticipos del DO y los que se aplicaron a sus facturas (de estos, solo la parte usada aquí)."""
    usados = defaultdict(float)
    for c in facturas:
        for abono in c.abonos:
            if abono.anticipo_id:
                usados[abono.anticipo_id] += abono.valor or 0
    filas = []
    for a in AnticipoRecibido.query.order_by(AnticipoRecibido.fecha, AnticipoRecibido.id):
        propio = a.do_id == do.id
        if not propio and a.id not in usados:
            continue
        filas.append({"fecha": a.fecha, "detalle": a.nota, "moneda": a.moneda or "COP",
                      "recibido": a.valor if propio else usados[a.id], "aplicado": a.aplicado if propio else usados[a.id],
                      "devuelto": (a.devuelto or 0) if propio else 0, "disponible": a.disponible if propio else 0})
    return filas


def informe(do):
    cuentas = CuentaCartera.query.filter_by(do_id=do.id).order_by(CuentaCartera.fecha, CuentaCartera.id).all()
    cobrar = [c for c in cuentas if c.tipo == "cobrar"]
    pagar = [c for c in cuentas if c.tipo == "pagar"]
    costos = [m for m in do.movimientos if m.tipo == "costo"]
    ingresos = [m for m in do.movimientos if m.tipo == "ingreso"]
    pareja = _emparejar(costos, pagar)
    repetidas = {c.id for c in pareja.values()}

    def fila(fecha, concepto, tercero, factura, moneda, valor, saldo):
        return {"fecha": fecha, "concepto": concepto, "tercero": tercero, "factura": factura,
                "moneda": moneda or "COP", "valor": valor or 0, "saldo": saldo}

    gastos = []
    for m in costos:
        c = pareja.get(m.id)
        saldo = max(c.saldo, 0) if c else (0 if m.liquidado else m.valor or 0)
        gastos.append(fila(m.fecha, m.concepto, m.tercero, m.factura or (c.numero if c else ""), m.moneda, m.valor, saldo))
    gastos += [fila(c.fecha, c.concepto or c.categoria, c.tercero, c.numero, c.moneda, c.valor, max(c.saldo, 0))
               for c in pagar if c.id not in repetidas]

    # Lo que debe el cliente: manda Cartera; si no hay facturas allí, los ingresos sin cobrar del DO
    if cobrar:
        por_cobrar = [fila(c.fecha, c.concepto, c.tercero, c.numero, c.moneda, c.valor, c.saldo)
                      for c in cobrar if c.saldo > 0]
    else:
        por_cobrar = [fila(m.fecha, m.concepto, m.tercero, m.factura, m.moneda, m.valor, m.valor)
                      for m in ingresos if not m.liquidado]
    anticipos = _anticipos(do, cobrar)

    cot = do.cotizacion
    facturado = ingresos or cobrar
    totales = {
        "cotizado": {cot.moneda or "COP": cot.total_servicios} if cot and cot.total_servicios else {},
        "anticipo": _sumar((a["moneda"], a["recibido"]) for a in anticipos),
        "ingresos": _sumar((x.moneda, x.valor) for x in facturado),
        "gastos": _sumar((g["moneda"], g["valor"]) for g in gastos),
        "por_cobrar": _sumar((x["moneda"], x["saldo"]) for x in por_cobrar),
        "por_pagar": _sumar((g["moneda"], g["saldo"]) for g in gastos),
        "a_favor": _sumar((a["moneda"], a["disponible"]) for a in anticipos),
    }
    # Positivo: a favor del cliente (hay que devolverle). Negativo: el cliente debe.
    saldo_cliente = _sumar([(m, v) for m, v in totales["a_favor"].items()]
                           + [(m, -v) for m, v in totales["por_cobrar"].items()])
    monedas = sorted(set(totales["ingresos"]) | set(totales["gastos"]))
    utilidad = {m: round(totales["ingresos"].get(m, 0) - totales["gastos"].get(m, 0), 2) for m in monedas}
    utilidad_cop = None
    if do.trm_utilidad and set(monedas) - {"COP"} and set(monedas) <= {"COP", "USD"}:
        utilidad_cop = round(sum(v if m == "COP" else v * do.trm_utilidad for m, v in utilidad.items()))
    return {"do": do, "cot": cot, "gastos": gastos, "por_cobrar": por_cobrar, "anticipos": anticipos,
            "totales": totales, "saldo_cliente": saldo_cliente, "utilidad": utilidad, "utilidad_cop": utilidad_cop}


ETIQUETAS = [("cotizado", "Cotizado (servicios)"), ("anticipo", "Anticipo recibido"), ("ingresos", "Facturado / ingresos"), ("gastos", "Gastos"),
             ("por_cobrar", "Por cobrar"), ("por_pagar", "Por pagar"), ("a_favor", "Anticipo sin usar")]


def _libro():
    import openpyxl

    libro = openpyxl.Workbook()
    libro.remove(libro.active)
    return libro


def _guardar(libro):
    for hoja in libro.worksheets:
        for fila in hoja.iter_rows(min_row=2):
            for celda in fila:
                if isinstance(celda.value, float):
                    celda.number_format = "#,##0.00"
                elif isinstance(celda.value, date):
                    celda.number_format = "dd/mm/yyyy"
                elif isinstance(celda.value, str) and celda.value.startswith("="):
                    celda.data_type = "s"  # un concepto que empiece por "=" no es una fórmula
    salida = io.BytesIO()
    libro.save(salida)
    salida.seek(0)
    return salida


def excel_do(inf):
    from .respaldo import _hoja

    do, t = inf["do"], inf["totales"]
    libro = _libro()
    resumen = [[nombre, m, float(v)] for clave, nombre in ETIQUETAS for m, v in t[clave].items()]
    resumen += [["SALDO A FAVOR DEL CLIENTE" if v > 0 else "SALDO QUE DEBE EL CLIENTE", m, float(abs(v))]
                for m, v in inf["saldo_cliente"].items()]
    if len(inf["utilidad"]) == 1:
        resumen += [["Utilidad", m, float(v)] for m, v in inf["utilidad"].items()]
    elif inf["utilidad_cop"] is not None:
        resumen.append([f"Utilidad en pesos (TRM {do.trm_utilidad:,.2f})", "COP", float(inf["utilidad_cop"])])
    elif inf["utilidad"]:
        resumen.append(["Utilidad: falta la TRM del banco (DO → Rentabilidad)", "", ""])
    _hoja(libro, "Resumen", [f"{do.numero} · {do.cliente.razon_social}", "Moneda", "Valor"], resumen)
    libro["Resumen"].column_dimensions["A"].width = 52
    cot = inf["cot"]
    _hoja(libro, "Cotizado", ["Cotización", "Concepto", "Moneda", "Valor sin IVA"],
          [[cot.numero, i.descripcion, cot.moneda, float(i.total)] for i in cot.items] if cot else [])
    columnas = ["Fecha", "Concepto", "Tercero", "Factura", "Moneda", "Valor", "Saldo pendiente"]
    filas = lambda lista: [[x["fecha"], x["concepto"], x["tercero"], x["factura"], x["moneda"], float(x["valor"]),
                            float(x["saldo"])] for x in lista]
    _hoja(libro, "Gastos", columnas, filas(inf["gastos"]))
    _hoja(libro, "Por cobrar", columnas, filas(inf["por_cobrar"]))
    _hoja(libro, "Anticipos", ["Fecha", "Detalle", "Moneda", "Recibido", "Aplicado a facturas", "Devuelto", "Sin usar"],
          [[a["fecha"], a["detalle"], a["moneda"], float(a["recibido"]), float(a["aplicado"]), float(a["devuelto"]),
            float(a["disponible"])] for a in inf["anticipos"]])
    return _guardar(libro)


def excel_resumen(informes):
    from .respaldo import _hoja

    libro = _libro()
    filas = []
    for inf in informes:
        do, t = inf["do"], inf["totales"]
        monedas = sorted({m for v in t.values() for m in v}) or ["COP"]
        for m in monedas:
            filas.append([do.numero, do.cliente.razon_social, do.fecha_apertura, m]
                         + [float(t[clave].get(m, 0)) for clave, _ in ETIQUETAS]
                         + [float(inf["utilidad"][m]) if len(inf["utilidad"]) == 1 and m in inf["utilidad"] else None,
                            float(inf["utilidad_cop"]) if inf["utilidad_cop"] is not None and m == monedas[0] else None,
                            float(inf["saldo_cliente"].get(m, 0))])
    _hoja(libro, "Informe por DO", ["DO", "Cliente", "Apertura", "Moneda"] + [n for _, n in ETIQUETAS] + ["Utilidad", "Utilidad en pesos (con TRM)", "Saldo cliente (+ a favor, - debe)"],
          filas)
    return _guardar(libro)
