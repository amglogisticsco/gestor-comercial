from app import create_app, db
from app.costos.modelo import calcular
from app.models import Cliente, Cotizacion, ItemCotizacion

from test_flujo import cliente_http, post  # noqa: F401


def _cotizacion(app):
    with app.app_context():
        cli = Cliente(razon_social="CLIENTE PRUEBA")
        db.session.add(cli)
        db.session.flush()
        cot = Cotizacion(numero="COT-9", cliente_id=cli.id, moneda="USD", modalidad="Aéreo", iva_pct=19)
        cot.items = [ItemCotizacion(orden=0, descripcion="Flete", cantidad=2, precio=500),
                     ItemCotizacion(orden=1, descripcion="Aduana", cantidad=1, precio=100, aplica_iva=True)]
        db.session.add(cot)
        db.session.commit()
        return cot.id


def _entrar(c):
    post(c, "/setup", {"nombre": "D", "email": "d@a.co", "clave": "demo12345", "clave2": "demo12345"})


def test_margen_sin_iva_y_con_tasa(cliente_http):
    c = cliente_http
    _entrar(c)
    ident = _cotizacion(c.app)
    html = post(c, f"/costos/{ident}", {"costo_0": "400", "moneda_0": "USD", "costo_1": "200.000", "moneda_1": "COP",
                                       "trm_usd": "4.000", "minimo": "10", "objetivo": "15"}).get_data(as_text=True)
    assert "Costos guardados" in html
    with c.app.app_context():
        cot = db.session.get(Cotizacion, ident)
        r = calcular(cot)
        assert (r["venta"], r["costo"], r["ganancia"], r["ganancia_cop"]) == (1100, 850, 250, 1_000_000)
        assert round(r["margen"], 1) == 22.7
        assert cot.total == 1119  # la cotización no cambia
    assert "CLIENTE PRUEBA" in c.get("/costos/").get_data(as_text=True)


def test_sin_tasa_no_inventa_ganancia(cliente_http):
    c = cliente_http
    _entrar(c)
    ident = _cotizacion(c.app)
    post(c, f"/costos/{ident}", {"costo_0": "400", "moneda_0": "USD", "costo_1": "200000", "moneda_1": "COP"})
    with c.app.app_context():
        r = calcular(db.session.get(Cotizacion, ident))
        assert not r["completa"] and r["ganancia"] is None and r["margen"] is None


def test_modulo_apagado(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "x", "PROGRAMADOR": False, "MODULO_COSTOS": False,
                      "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'a.db'}"})
    assert "costos.ver" not in app.view_functions and not app.jinja_env.globals["costos_activo"]
