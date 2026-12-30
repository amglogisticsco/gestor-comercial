import io

from PIL import Image

from app import db
from app.gastos.modelo import GastoViaje
from app.models import Cliente, Operacion

from test_flujo import cliente_http, csrf, post  # noqa: F401


def test_gasto_se_suma_al_do_y_se_quita(cliente_http):
    c = cliente_http
    post(c, "/setup", {"empresa": "X", "nombre": "D", "email": "d@a.co", "clave": "demo12345"})
    with c.app.app_context():
        cli = Cliente(razon_social="C")
        db.session.add(cli)
        db.session.flush()
        do = Operacion(numero="DO-1", cliente_id=cli.id)
        db.session.add(do)
        db.session.commit()
        ident = do.id
    foto = io.BytesIO()
    Image.new("RGB", (3000, 2000), "white").save(foto, "JPEG")
    foto.seek(0)
    r = c.post("/gastos/", data={"_csrf": csrf(c, "/gastos/"), "do_id": ident, "tipo": "Comida", "valor": "38.000",
                                 "detalle": "Cartagena", "foto": (foto, "recibo.jpg")}, follow_redirects=True)
    assert "sumado a los costos" in r.get_data(as_text=True)
    with c.app.app_context():
        g = GastoViaje.query.one()
        assert max(Image.open(g.ruta_foto).size) == 1400
        assert db.session.get(Operacion, ident).rentabilidad()[0]["COP"]["costos"] == 38000
        gid, ruta = g.id, g.ruta_foto
    assert c.get(f"/gastos/{gid}/foto").status_code == 200
    post(c, f"/gastos/{gid}/quitar", {}, desde="/gastos/")
    with c.app.app_context():
        assert not GastoViaje.query.count() and not db.session.get(Operacion, ident).movimientos and not ruta.exists()


def test_envio_desde_el_celular_no_duplica(cliente_http):
    c = cliente_http
    assert c.get("/gastos/rapido").status_code == 200 and c.get("/gastos/sw.js").status_code == 200
    assert c.get("/gastos/api/estado").status_code == 302  # los datos piden sesión
    post(c, "/setup", {"empresa": "X", "nombre": "D", "email": "d@a.co", "clave": "demo12345"})
    with c.app.app_context():
        cli = Cliente(razon_social="C")
        db.session.add(cli)
        db.session.flush()
        do = Operacion(numero="DO-1", cliente_id=cli.id)
        db.session.add(do)
        db.session.commit()
        ident = do.id
    estado = c.get("/gastos/api/estado").get_json()
    datos = {"_csrf": estado["csrf"], "uid": "abc1", "do_id": ident, "tipo": "Hotel", "valor": "210000", "fecha": "2026-12-28"}
    assert c.post("/gastos/api/gasto", data=datos).get_json()["ok"]
    assert c.post("/gastos/api/gasto", data=datos).get_json()["ok"]
    assert c.post("/gastos/api/gasto", data={**datos, "uid": "z", "do_id": 999}).status_code == 400
    assert c.get("/gastos/icono.png").status_code == 200
    with c.app.app_context():
        assert GastoViaje.query.count() == 1 and len(db.session.get(Operacion, ident).movimientos) == 1
