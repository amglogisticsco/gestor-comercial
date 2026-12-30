from datetime import date

from app import db
from app.models import Cliente, MovimientoDO, Operacion

from test_flujo import cliente_http, post  # noqa: F401


def test_rentabilidad_mensual_en_pesos(cliente_http):
    c = cliente_http
    post(c, "/setup", {"empresa": "X", "nombre": "D", "email": "d@a.co", "clave": "demo12345"})
    with c.app.app_context():
        cli = Cliente(razon_social="C")
        db.session.add(cli)
        db.session.flush()

        def do(numero, trm, *movs):
            o = Operacion(numero=numero, cliente_id=cli.id, fecha_apertura=date(2026, 3, 1), trm_utilidad=trm)
            o.movimientos = [MovimientoDO(tipo=t, moneda=m, valor=v, concepto="x") for t, m, v in movs]
            db.session.add(o)

        do("DO-A", 4000, ("ingreso", "USD", 1000), ("costo", "COP", 3_000_000))
        do("DO-B", 0, ("ingreso", "USD", 500), ("costo", "COP", 100))
        do("DO-C", 4000, ("ingreso", "EUR", 500))
        db.session.commit()
    html = c.get("/informes/?anio=2026").get_data(as_text=True)
    tarjeta = html.split("Rentabilidad por mes")[1].split("</table>")[0]
    assert "4.000.000" in tarjeta and "1.000.000" in tarjeta and "25 %" in tarjeta
    assert "DO-B" in tarjeta and "DO-C" in tarjeta  # avisa que no entran
