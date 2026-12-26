"""Prueba de punta a punta: cliente → cotización → PDF → correo → anticipo → cumpleaños."""
import re
from datetime import date
from email import message_from_bytes, policy
from pathlib import Path

import pytest

from app import create_app, db
from app.models import Anticipo, Cliente, Correo, Cotizacion
from app.services import cumpleanos


@pytest.fixture()
def cliente_http(tmp_path):
    app = create_app({
        "TESTING": True, "SECRET_KEY": "prueba", "PROGRAMADOR": False,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'p.db'}",
        "BANDEJA_PRUEBA": str(tmp_path / "bandeja"), "UPLOAD_DIR": str(tmp_path / "up"),
        "SMTP_MODO": "archivo", "SMTP_REMITENTE": "comercial@empresa.test",
    })
    c = app.test_client()
    c.app = app
    c.bandeja = tmp_path / "bandeja"
    return c


def csrf(c, url="/login"):
    html = c.get(url).get_data(as_text=True)
    return re.search(r'name="_csrf" value="([^"]+)"', html).group(1)


def post(c, url, datos, desde=None):
    datos = {**datos, "_csrf": csrf(c, desde or url)}
    return c.post(url, data=datos, follow_redirects=True)


def test_flujo_completo(cliente_http):
    c = cliente_http
    # Primer uso: redirige a crear cuenta
    assert "/setup" in c.get("/").headers["Location"]
    r = post(c, "/setup", {"empresa": "Logística Demo SAS", "nombre": "Ana Pérez",
                           "email": "ana@demo.co", "clave": "clave-segura"})
    assert r.status_code == 200 and "Configuración" in r.get_data(as_text=True)

    # Sin CSRF se rechaza
    assert c.post("/clientes/nuevo", data={"razon_social": "X"}).status_code == 400

    hoy = date.today()
    r = post(c, "/clientes/nuevo", {
        "razon_social": "Importadora Andina SAS", "nit": "900123456-7", "contacto_nombre": "Carlos Gómez",
        "email": "carlos@andina.test", "fecha_nacimiento": hoy.replace(year=1985).isoformat(),
    })
    assert "Cliente CLI-0001 creado" in r.get_data(as_text=True)
    with c.app.app_context():
        cliente = Cliente.query.one()
        cid = cliente.id
        assert cliente.dias_para_cumple() == 0

    # Cotización con dos ítems (uno sin IVA) y montos al estilo colombiano
    r = post(c, "/cotizaciones/nueva", {
        "cliente_id": cid, "fecha": hoy.isoformat(), "validez_dias": "15", "moneda": "COP", "iva_pct": "19",
        "tipo_operacion": "Importación", "modalidad": "Marítima", "origen": "Shanghái", "destino": "Buenaventura",
        "item_servicio": ["", ""], "item_descripcion": ["Agenciamiento aduanero", "Flete internacional marítimo"],
        "item_cantidad": ["1", "2"], "item_unidad": ["Trámite", "Contenedor"],
        "item_precio": ["1.500.000", "4.000.000"], "item_iva": ["1", "0"],
    })
    assert "COT-" in r.get_data(as_text=True)
    with c.app.app_context():
        cot = Cotizacion.query.one()
        assert cot.subtotal == 9_500_000
        assert cot.iva == 285_000
        assert cot.total == 9_785_000
        cot_id = cot.id

    pdf = c.get(f"/cotizaciones/{cot_id}/pdf")
    assert pdf.mimetype == "application/pdf" and pdf.data[:4] == b"%PDF"

    # Preparar correo: queda como borrador, NO se envía
    r = post(c, f"/cotizaciones/{cot_id}/correo", {}, desde=f"/cotizaciones/{cot_id}")
    assert "Revisar y enviar" in r.get_data(as_text=True)
    assert not c.bandeja.exists()
    with c.app.app_context():
        borrador = Correo.query.filter_by(tipo="cotizacion").one()
        assert borrador.estado == "borrador"
        bid = borrador.id

    # Cambiar el idioma del borrador: inglés y de vuelta a español
    r = post(c, f"/correos/{bid}/idioma", {"idioma": "en", "para": "x@y.test"}, desde=f"/correos/{bid}")
    with c.app.app_context():
        b = db.session.get(Correo, bid)
        assert b.idioma == "en" and b.asunto.startswith("Quotation") and "Dear" in b.cuerpo and b.para == "x@y.test"
        assert b.cliente.idioma == "en"
    post(c, f"/correos/{bid}/idioma", {"idioma": "es"}, desde=f"/correos/{bid}")
    with c.app.app_context():
        borrador = db.session.get(Correo, bid)
        assert borrador.asunto.startswith("Cotización") and "Buen día" in borrador.cuerpo

    # Enviar (modo archivo) tras la revisión
    r = post(c, f"/correos/{bid}", {"para": "carlos@andina.test", "cc": "", "asunto": borrador.asunto,
                                    "cuerpo": borrador.cuerpo, "accion": "enviar"})
    assert "guardado en la bandeja de prueba" in r.get_data(as_text=True)
    eml = list(c.bandeja.glob("*.eml"))
    assert len(eml) == 1
    msg = message_from_bytes(eml[0].read_bytes(), policy=policy.default)
    assert msg["To"] == "carlos@andina.test"
    assert "ana@demo.co" in msg["Reply-To"]  # las respuestas van al ejecutivo
    adjuntos = [p.get_filename() for p in msg.iter_attachments()]
    assert adjuntos == [f"{cot.numero}.pdf"]
    with c.app.app_context():
        assert db.session.get(Cotizacion, cot_id).estado == "enviada"

    # Aprobada → solicitud de fondos con tributos (como el Excel de AMG) y conceptos
    post(c, f"/cotizaciones/{cot_id}/estado", {"estado": "aprobada"}, desde=f"/cotizaciones/{cot_id}")
    r = post(c, f"/anticipos/nuevo?cotizacion_id={cot_id}", {
        "cotizacion_id": cot_id, "tipo_operacion": "Importación", "do_numero": "DO-123", "aduana": "Cartagena",
        "fecha": hoy.isoformat(), "fecha_limite": hoy.isoformat(),
        "trm": "3168,57", "fob": "21119,75", "flete": "305", "seguro": "80", "otros_cif": "337",
        "arancel_pct": "0", "iva_tributo_pct": "19",
        "item_grupo": ["Intermediación aduanera", "Gastos aerolínea / puerto", "Otros gastos"],
        "item_descripcion": ["Agenciamiento marítimo", "Liberación", "Movimientos bancarios"],
        "item_valor": ["850.000", "1.100.000", "65.000"],
    })
    assert "SF-" in r.get_data(as_text=True)
    with c.app.app_context():
        ant = Anticipo.query.one()
        assert ant.cif == 21841.75
        assert ant.base_gravable == round(21841.75 * 3168.57)
        assert ant.iva_tributo == round(ant.base_gravable * 0.19)
        assert ant.total == ant.iva_tributo + 2_015_000 == ant.monto
        assert [g for g, _, _ in ant.grupos] == ["Intermediación aduanera", "Gastos aerolínea / puerto", "Otros gastos"]
        assert c.get(f"/anticipos/{ant.id}/pdf").data[:4] == b"%PDF"

    # Cumpleaños: el panel prepara un único borrador (no envía, auto-envío apagado)
    assert c.get("/").status_code == 200
    c.get("/")
    with c.app.app_context():
        saludos = Correo.query.filter_by(tipo="cumpleanos").all()
        assert len(saludos) == 1 and saludos[0].estado == "borrador"
        assert "Carlos" in saludos[0].asunto
        assert cumpleanos.preparar_saludos() == []

    # Todas las páginas cargan
    for url in ["/", "/clientes/", f"/clientes/{cid}", "/clientes/nuevo", "/clientes/importar", "/servicios/",
                "/cotizaciones/", "/cotizaciones/nueva", f"/cotizaciones/{cot_id}/editar", "/anticipos/",
                "/anticipos/nuevo", f"/anticipos/nuevo?cotizacion_id={cot_id}", "/correos/", "/correos/?vista=enviados",
                f"/correos/{bid}", "/configuracion/", "/usuarios/", "/usuarios/nuevo", "/cuenta"]:
        assert c.get(url).status_code == 200, url


def test_cumple_29_febrero():
    cliente = Cliente(razon_social="X", fecha_nacimiento=date(1992, 2, 29))
    assert cliente.cumple_en(2027) == date(2027, 2, 28)
    assert cliente.cumple_en(2028) == date(2028, 2, 29)


def test_usuarios_y_permisos(cliente_http):
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David Zambrano", "email": "admin@amg.test", "clave": "clave-segura"})
    # El administrador crea un usuario
    r = post(c, "/usuarios/nuevo", {"nombre": "Laura Ríos", "email": "laura@amg.test", "cargo": "Comercial",
                                    "rol": "usuario", "activo": "1", "clave": "clave-laura"})
    assert "Usuario guardado" in r.get_data(as_text=True)
    # No se puede quitar el último administrador
    with c.app.app_context():
        from app.models import Usuario
        admin_id = Usuario.query.filter_by(email="admin@amg.test").one().id
        laura_id = Usuario.query.filter_by(email="laura@amg.test").one().id
    r = post(c, f"/usuarios/{admin_id}", {"nombre": "David Zambrano", "email": "admin@amg.test", "rol": "usuario", "activo": "1"})
    assert "al menos un administrador" in r.get_data(as_text=True)

    # El usuario normal entra, pero no ve configuración ni usuarios
    post(c, "/logout", {}, desde="/")
    r = post(c, "/login", {"email": "laura@amg.test", "clave": "clave-laura"})
    assert "Usuarios</a>" not in r.get_data(as_text=True)
    assert c.get("/configuracion/").status_code == 403
    assert c.get("/usuarios/").status_code == 403
    assert c.get("/cotizaciones/nueva").status_code == 200
    # Sin el permiso de finanzas no ve informes ni la rentabilidad del DO
    assert "Informes</a>" not in r.get_data(as_text=True)
    assert c.get("/informes/").status_code == 403
    with c.app.app_context():
        from app.models import Operacion
        cli = Cliente(razon_social="X")
        db.session.add(cli)
        db.session.commit()
        op = Operacion(numero="DO-2026-0500", cliente_id=cli.id)
        db.session.add(op)
        db.session.commit()
        op_id = op.id
    assert 'id="rentabilidad"' not in c.get(f"/do/{op_id}").get_data(as_text=True)
    assert c.post(f"/do/{op_id}/trm", data={"_csrf": csrf(c, f"/do/{op_id}"), "trm": "1"}).status_code == 403
    with c.app.app_context():
        db.session.get(Usuario, laura_id).permiso_finanzas = True
        db.session.commit()
    assert c.get("/informes/").status_code == 200
    assert 'id="rentabilidad"' in c.get(f"/do/{op_id}").get_data(as_text=True)
    # Cambia su propia contraseña
    r = post(c, "/cuenta", {"nombre": "Laura Ríos", "clave_actual": "clave-laura",
                            "clave_nueva": "nueva-clave-1", "clave_confirmar": "nueva-clave-1"})
    assert "Contraseña actualizada" in r.get_data(as_text=True)

    # El admin la desactiva y ya no puede entrar
    post(c, "/logout", {}, desde="/")
    post(c, "/login", {"email": "admin@amg.test", "clave": "clave-segura"})
    post(c, f"/usuarios/{laura_id}", {"nombre": "Laura Ríos", "email": "laura@amg.test", "rol": "usuario", "activo": "0"})
    post(c, "/logout", {}, desde="/")
    r = post(c, "/login", {"email": "laura@amg.test", "clave": "nueva-clave-1"})
    assert "desactivado" in r.get_data(as_text=True)


def test_migra_base_anterior(tmp_path):
    """Una base creada con la versión anterior recibe las columnas nuevas sin perder datos."""
    import sqlite3
    ruta = tmp_path / "vieja.db"
    con = sqlite3.connect(ruta)
    con.execute("CREATE TABLE usuario (id INTEGER PRIMARY KEY, nombre VARCHAR(120) NOT NULL, email VARCHAR(160) NOT NULL UNIQUE, password_hash VARCHAR(255) NOT NULL)")
    con.execute("INSERT INTO usuario (nombre, email, password_hash) VALUES ('Ana', 'ana@x.co', 'x')")
    con.commit(); con.close()
    app = create_app({"TESTING": True, "SECRET_KEY": "x", "PROGRAMADOR": False,
                      "SQLALCHEMY_DATABASE_URI": f"sqlite:///{ruta}", "UPLOAD_DIR": str(tmp_path / "up")})
    with app.app_context():
        from app.models import Usuario
        u = Usuario.query.one()
        assert u.nombre == "Ana" and u.es_admin and u.activo


def test_cliente_exterior_sin_iva(cliente_http):
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "d@amg.test", "clave": "clave-segura"})
    post(c, "/clientes/nuevo", {"razon_social": "MODALUX INC", "pais": "Trinidad y Tobago"})
    post(c, "/clientes/nuevo", {"razon_social": "Local SAS", "pais": "Colombia"})
    with c.app.app_context():
        ext = Cliente.query.filter_by(razon_social="MODALUX INC").one()
        loc = Cliente.query.filter_by(razon_social="Local SAS").one()
        assert ext.es_exterior and not loc.es_exterior
        ext_id, loc_id = ext.id, loc.id
    assert 'name="iva_pct" id="iva_pct" value="0"' in c.get(f"/cotizaciones/nueva?cliente_id={ext_id}").get_data(as_text=True)
    assert 'name="iva_pct" id="iva_pct" value="19"' in c.get(f"/cotizaciones/nueva?cliente_id={loc_id}").get_data(as_text=True)


def test_importar_excel_y_tarifas(cliente_http):
    from pathlib import Path
    from app.models import Cotizacion, Tarifa, numero_cotizacion
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG LOGISTICS SAS", "nombre": "David", "email": "d@amg.test", "clave": "clave-segura"})
    libro = Path(__file__).parent / "datos" / "libro_prueba.xlsx"
    datos = {"_csrf": csrf(c, "/configuracion/importar"), "cotizaciones": "1",
             "archivo": (libro.open("rb"), "libro.xlsx")}
    r = c.post("/configuracion/importar", data=datos, content_type="multipart/form-data", follow_redirects=True)
    texto = r.get_data(as_text=True)
    assert "2 clientes" in texto and "2 tarifas" in texto and "1 cotizaciones" in texto, texto[:400]
    with c.app.app_context():
        assert Cliente.query.filter_by(razon_social="AMG LOGISTICS SAS").count() == 0  # la empresa no es cliente
        caribe = Cliente.query.filter_by(codigo="CLI-0003").one()
        assert caribe.es_exterior
        # El Excel de prueba tiene fechas fijas: el estado esperado depende del día en que se corre
        t1 = Tarifa.query.filter_by(codigo="TAR-0001").one()
        vigente = not t1.vigencia_hasta or t1.vigencia_hasta >= date.today()
        assert {t.codigo: t.estado for t in Tarifa.query} == {"TAR-0001": "vigente" if vigente else "vencida",
                                                             "TAR-0002": "vencida"}
        cot = Cotizacion.query.filter_by(numero="COT-0007").one()
        assert cot.estado == "aprobada" and cot.total == 2699 and cot.iva_pct == 0
        assert numero_cotizacion() == "COT-0008"  # la numeración continúa
    # Reimportar no duplica
    datos["archivo"] = (libro.open("rb"), "libro.xlsx")
    datos["_csrf"] = csrf(c, "/configuracion/importar")
    c.post("/configuracion/importar", data=datos, content_type="multipart/form-data")
    with c.app.app_context():
        assert Cliente.query.count() == 2 and Tarifa.query.count() == 2
    for url in ["/tarifas/", "/tarifas/?estado=vencida", "/tarifas/nueva", "/tarifas/1", "/cotizaciones/nueva", "/servicios/", "/"]:
        assert c.get(url).status_code == 200, url


def test_tarifas_por_cliente_y_proceso(cliente_http):
    from app.models import Servicio, Tarifa, buscar_tarifa
    c = cliente_http
    with c.app.app_context():
        ag = Servicio.query.filter_by(codigo="SER-005").one()  # Agenciamiento aduanero
        a = Cliente(razon_social="Cliente A"); b = Cliente(razon_social="Cliente B")
        db.session.add_all([a, b]); db.session.flush()
        general = Tarifa(codigo="T-GEN", servicio=ag, valor=450, moneda="USD")
        especial = Tarifa(codigo="T-A-EXPO", servicio=ag, valor=380, moneda="USD", cliente_id=a.id, proceso="Exportación")
        impo = Tarifa(codigo="T-IMPO", servicio=ag, valor=600, moneda="USD", proceso="Importación")
        db.session.add_all([general, especial, impo]); db.session.commit()
        # Cliente A exportando: su tarifa especial
        assert buscar_tarifa(ag.id, cliente_id=a.id, proceso="Exportación").codigo == "T-A-EXPO"
        # Cliente B nunca recibe la tarifa especial de A
        assert buscar_tarifa(ag.id, cliente_id=b.id, proceso="Exportación").codigo == "T-GEN"
        # Importación: la tarifa del proceso
        assert buscar_tarifa(ag.id, cliente_id=b.id, proceso="Importación").codigo == "T-IMPO"
        # Cliente A importando: no aplica su tarifa de exportación
        assert buscar_tarifa(ag.id, cliente_id=a.id, proceso="Importación").codigo == "T-IMPO"


def test_directorio_proveedores_y_agentes(cliente_http):
    from app.models import Correo, Proveedor, Servicio, Tarifa
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG LOGISTICS SAS", "nombre": "David", "email": "d@amg.test", "clave": "clave-segura"})
    # Agente internacional
    r = post(c, "/directorio/proveedores/nuevo", {"nombre": "Shanghai Freight Co", "tipo": "Agente internacional",
                                                 "email": "pricing@sfc.test", "pais": "China", "red": "WCA",
                                                 "cobertura": "Shanghái, Ningbo", "servicios_ofrecidos": "FCL, LCL"})
    assert "PRV-0001" in r.get_data(as_text=True)
    with c.app.app_context():
        flete = Servicio.query.filter_by(codigo="SER-001").one().id
        cargue = Servicio.query.filter_by(codigo="SER-009").one().id
        cliente = Cliente(razon_social="MODALUX INC", pais="Panamá"); db.session.add(cliente); db.session.commit()
        cid = cliente.id
    # Tarifas con proveedor nuevo creado desde el formulario
    post(c, "/tarifas/nueva", {"servicio_id": flete, "proveedor_id": "nuevo", "nuevo_proveedor": "MAERSK",
                               "nuevo_tipo": "Naviera", "origen": "CARTAGENA", "destino": "PANAMA", "moneda": "USD",
                               "valor": "1450", "activo": "1"})
    post(c, "/tarifas/nueva", {"servicio_id": cargue, "proveedor_id": "nuevo", "nuevo_proveedor": "Auxiliares de Cargue",
                               "nuevo_tipo": "Otro", "origen": "CARTAGENA", "destino": "PANAMA", "moneda": "USD",
                               "valor": "270", "activo": "1"})
    with c.app.app_context():
        maersk = Proveedor.query.filter_by(nombre="MAERSK").one()
        assert maersk.tipo == "Naviera" and maersk.tarifas[0].es_transportista
        aux = Proveedor.query.filter_by(nombre="Auxiliares de Cargue").one()
        assert not aux.tarifas[0].es_transportista
        t_flete, t_cargue = maersk.tarifas[0].id, aux.tarifas[0].id
        agente_id = Proveedor.query.filter_by(nombre="Shanghai Freight Co").one().id
    # Búsqueda única en el directorio
    texto = c.get("/directorio/?q=shanghai").get_data(as_text=True)
    assert "Shanghai Freight Co" in texto and "MODALUX" not in texto
    assert "MODALUX INC" in c.get("/directorio/?q=modalux").get_data(as_text=True)
    # Cotización: la naviera es la visible; el proveedor del cargue no sale en el PDF
    r = post(c, "/cotizaciones/nueva", {"cliente_id": cid, "moneda": "USD", "iva_pct": "0", "tarifa_id": t_flete,
                                       "transportista": "MAERSK", "origen": "CARTAGENA", "destino": "PANAMA", "modalidad": "Marítimo",
                                       "puerto_origen": "Puerto de Cartagena (COCTG)", "puerto_destino": "Puerto de Colón / Manzanillo – Panamá (PAMIT)",
                                       "item_descripcion": ["Flete marítimo", "Cargue y descargue"], "item_cantidad": ["1", "1"],
                                       "item_unidad": ["Contenedor", "Servicio"], "item_precio": ["1450", "270"],
                                       "item_iva": ["0", "0"], "item_servicio": [str(flete), str(cargue)],
                                       "item_tarifa": [str(t_flete), str(t_cargue)], "item_obs": ["", ""]})
    with c.app.app_context():
        cot = Cotizacion.query.one()
        from app.services.pdf import pdf_cotizacion
        from flask import render_template
        from app.models import Empresa
        html = render_template("pdf/cotizacion.html", c=cot, empresa=Empresa.actual(), logo=None)
        assert "MAERSK" in html and "Auxiliares de Cargue" not in html
        assert "Puerto de origen" in html and "COCTG" in html
        cot_id = cot.id
    # Pedir cotización al agente, en inglés, con los datos de la operación
    r = post(c, f"/directorio/proveedores/{agente_id}/pedir-cotizacion", {"cotizacion_id": cot_id, "idioma": "en"},
             desde=f"/directorio/proveedores/{agente_id}")
    assert "Revisar y enviar" in r.get_data(as_text=True)
    with c.app.app_context():
        m = Correo.query.filter_by(tipo="proveedor").one()
        assert m.para == "pricing@sfc.test" and m.estado == "borrador"
        assert "Rate request" in m.asunto and "CARTAGENA" in m.cuerpo
        assert "Port of loading (POL): Puerto de Cartagena (COCTG)" in m.cuerpo
        assert "Port of discharge (POD): Puerto de Colón" in m.cuerpo
    for url in ["/directorio/", "/directorio/?ver=agentes", "/directorio/?ver=proveedores&tipo=Naviera",
                f"/directorio/proveedores/{agente_id}", f"/directorio/proveedores/{agente_id}/editar",
                "/directorio/proveedores/nuevo?agente=1", "/tarifas/nueva", f"/cotizaciones/{cot_id}/editar", "/correos/"]:
        assert c.get(url).status_code == 200, url


def test_eliminar_definitivo_y_reactivar(cliente_http):
    from app.models import Anticipo, Correo, Cotizacion, ItemCotizacion, Usuario
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "d@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Cliente de prueba", email="x@test.co")
        db.session.add(cli); db.session.flush()
        cot = Cotizacion(numero="COT-0001", cliente=cli, estado="enviada")
        cot.items = [ItemCotizacion(descripcion="Flete", precio=100)]
        db.session.add(cot); db.session.flush()
        db.session.add(Anticipo(numero="SF-2026-0001", cliente=cli, cotizacion=cot, monto=50, estado="enviada"))
        db.session.add(Correo(cliente=cli, tipo="cotizacion", adjunto_tipo="cotizacion", adjunto_id=cot.id, estado="enviado"))
        u = Usuario(nombre="Laura", email="l@amg.test", rol="usuario"); u.set_password("clave-laura")
        db.session.add(u); db.session.commit()
        cid = cli.id
    # Sin confirmación: solo inactiva
    post(c, f"/clientes/{cid}/eliminar", {}, desde=f"/clientes/{cid}")
    with c.app.app_context():
        assert db.session.get(Cliente, cid).activo is False
    # Reactivar desde el formulario de edición
    post(c, f"/clientes/{cid}/editar", {"razon_social": "Cliente de prueba", "activo": "1"})
    with c.app.app_context():
        assert db.session.get(Cliente, cid).activo is True
    # Un usuario normal no puede borrar definitivamente
    post(c, "/logout", {}, desde="/")
    post(c, "/login", {"email": "l@amg.test", "clave": "clave-laura"})
    datos = {"confirmar": "ELIMINAR", "_csrf": csrf(c, f"/clientes/{cid}")}
    assert c.post(f"/clientes/{cid}/eliminar", data=datos).status_code == 403
    # El administrador sí, y se borra todo lo relacionado
    post(c, "/logout", {}, desde="/")
    post(c, "/login", {"email": "d@amg.test", "clave": "clave-segura"})
    r = post(c, f"/clientes/{cid}/eliminar", {"confirmar": "ELIMINAR"}, desde=f"/clientes/{cid}")
    assert "eliminado definitivamente" in r.get_data(as_text=True)
    with c.app.app_context():
        assert db.session.get(Cliente, cid) is None
        assert Cotizacion.query.count() == Anticipo.query.count() == Correo.query.count() == 0


def test_servicios_duplicados_eliminar_y_fusionar(cliente_http):
    from app.models import ItemCotizacion, Servicio, Tarifa
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "d@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        original = Servicio.query.filter_by(codigo="SER-002").one()  # Flete aéreo
        dup = Servicio(nombre="FLETE AEREO", unidad="Kg"); suelto = Servicio(nombre="Servicio sin uso")
        db.session.add_all([dup, suelto]); db.session.flush()
        db.session.add(Tarifa(servicio_id=dup.id, valor=6, moneda="USD"))
        cli = Cliente(razon_social="X"); db.session.add(cli); db.session.flush()
        cot = Cotizacion(numero="COT-0009", cliente=cli)
        cot.items = [ItemCotizacion(descripcion="Flete", servicio_id=dup.id, precio=6)]
        db.session.add(cot); db.session.commit()
        ids = (original.id, dup.id, suelto.id)
    texto = c.get("/servicios/").get_data(as_text=True)
    assert "Posible duplicado" in texto
    # Sin uso: se elimina directo
    post(c, f"/servicios/{ids[2]}/eliminar", {}, desde="/servicios/")
    # En uso sin destino: no se borra
    r = post(c, f"/servicios/{ids[1]}/eliminar", {}, desde="/servicios/")
    assert "Fusiónalo" in r.get_data(as_text=True)
    # Fusionar: tarifas e ítems pasan al original
    post(c, f"/servicios/{ids[1]}/eliminar", {"destino_id": ids[0]}, desde="/servicios/")
    with c.app.app_context():
        assert db.session.get(Servicio, ids[1]) is None and db.session.get(Servicio, ids[2]) is None
        assert Tarifa.query.one().servicio_id == ids[0]
        assert ItemCotizacion.query.one().servicio_id == ids[0]
    # Un reinicio no vuelve a crear servicios borrados del catálogo inicial
    with c.app.app_context():
        from app.models import sembrar_datos
        db.session.delete(db.session.get(Servicio, ids[0])); db.session.commit()
        Tarifa.query.delete(); ItemCotizacion.query.delete(); db.session.commit()
        sembrar_datos()
        assert Servicio.query.filter_by(codigo="SER-002").count() == 0


def test_revisiones_de_cotizacion(cliente_http):
    from app.models import ItemCotizacion
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "d@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="MODALUX", email="m@x.co"); db.session.add(cli); db.session.flush()
        cot = Cotizacion(numero="COT-0005", cliente=cli, estado="enviada", moneda="USD", origen="CARTAGENA")
        cot.items = [ItemCotizacion(descripcion="Flete", precio=1450)]
        db.session.add(cot); db.session.commit(); cid = cot.id
    # Un borrador no se revisa
    r = post(c, f"/cotizaciones/{cid}/revision", {}, desde=f"/cotizaciones/{cid}")
    assert "revisión COT-0005-R1" in r.get_data(as_text=True)
    with c.app.app_context():
        orig = db.session.get(Cotizacion, cid); r1 = Cotizacion.query.filter_by(numero="COT-0005-R1").one()
        assert orig.estado == "reemplazada" and orig.reemplazada_por_id == r1.id
        assert r1.revision == 1 and r1.estado == "borrador" and r1.items[0].precio == 1450
        assert [v.numero for v in r1.versiones] == ["COT-0005", "COT-0005-R1"]
        r1_id = r1.id
        from app.services import correo as sc
        assert "Revisión 1" in sc.borrador_cotizacion(r1).asunto
        from app.models import numero_cotizacion
        assert numero_cotizacion() == "COT-0006"  # las revisiones no consumen numeración
    # La versión reemplazada no permite cambiar estado
    post(c, f"/cotizaciones/{cid}/estado", {"estado": "aprobada"}, desde=f"/cotizaciones/{cid}")
    with c.app.app_context():
        assert db.session.get(Cotizacion, cid).estado == "reemplazada"
        db.session.get(Cotizacion, r1_id).estado = "enviada"; db.session.commit()
    # R2 a partir de R1
    post(c, f"/cotizaciones/{r1_id}/revision", {}, desde=f"/cotizaciones/{r1_id}")
    with c.app.app_context():
        r2 = Cotizacion.query.filter_by(numero="COT-0005-R2").one(); r2_id = r2.id
    assert "Versiones" in c.get(f"/cotizaciones/{r2_id}").get_data(as_text=True)
    assert c.get(f"/cotizaciones/{r2_id}/pdf").data[:4] == b"%PDF"
    # Borrar R2 (borrador) reabre R1
    post(c, f"/cotizaciones/{r2_id}/eliminar", {}, desde=f"/cotizaciones/{r2_id}")
    with c.app.app_context():
        assert db.session.get(Cotizacion, r1_id).estado == "enviada"


def test_adjuntar_archivos_a_correos(cliente_http):
    import io
    from app.models import ArchivoCorreo, Correo, Proveedor
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "d@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        p = Proveedor(nombre="Agente Shanghai", tipo="Agente internacional", email="pricing@sh.test")
        db.session.add(p); db.session.commit(); pid = p.id
    # Correo libre a un proveedor/agente
    r = post(c, f"/correos/nuevo-proveedor/{pid}", {}, desde=f"/directorio/proveedores/{pid}")
    assert "Revisar y enviar" in r.get_data(as_text=True)
    with c.app.app_context():
        mid = Correo.query.one().id
    datos = {"_csrf": csrf(c, f"/correos/{mid}"), "para": "pricing@sh.test", "asunto": "Documentos embarque",
             "cuerpo": "Adjunto BL", "accion": "adjuntar",
             "archivos": [(io.BytesIO(b"%PDF-1.4 prueba"), "BL MSCU123.pdf"), (io.BytesIO(b"x"), "virus.exe")]}
    r = c.post(f"/correos/{mid}", data=datos, content_type="multipart/form-data", follow_redirects=True)
    texto = r.get_data(as_text=True)
    assert "1 archivo adjuntado" in texto and "no se adjuntó" in texto and "BL MSCU123.pdf" in texto
    with c.app.app_context():
        a = ArchivoCorreo.query.one(); aid, ruta = a.id, a.ruta
        assert ruta.exists() and Correo.query.one().asunto == "Documentos embarque"
    # Descargar
    assert c.get(f"/correos/{mid}/archivos/{aid}").data == b"%PDF-1.4 prueba"
    # Enviar: el archivo viaja en el correo
    r = post(c, f"/correos/{mid}", {"para": "pricing@sh.test", "asunto": "Documentos embarque", "cuerpo": "Adjunto BL",
                                    "accion": "enviar"})
    from email import message_from_bytes, policy
    eml = list(c.bandeja.glob("*.eml"))[0]
    msg = message_from_bytes(eml.read_bytes(), policy=policy.default)
    assert [x.get_filename() for x in msg.iter_attachments()] == ["BL MSCU123.pdf"]
    assert "BL MSCU123.pdf" in c.get(f"/correos/{mid}").get_data(as_text=True)  # registro en enviados
    # Quitar un adjunto de un borrador y borrar el archivo del disco
    r = post(c, f"/correos/nuevo-proveedor/{pid}", {}, desde=f"/directorio/proveedores/{pid}")
    with c.app.app_context():
        mid2 = Correo.query.order_by(Correo.id.desc()).first().id
    datos = {"_csrf": csrf(c, f"/correos/{mid2}"), "accion": "adjuntar", "archivos": [(io.BytesIO(b"abc"), "lista.xlsx")]}
    c.post(f"/correos/{mid2}", data=datos, content_type="multipart/form-data")
    with c.app.app_context():
        a2 = ArchivoCorreo.query.filter_by(correo_id=mid2).one(); a2id, ruta2 = a2.id, a2.ruta
    post(c, f"/correos/{mid2}/archivos/{a2id}/quitar", {}, desde=f"/correos/{mid2}")
    with c.app.app_context():
        assert ArchivoCorreo.query.filter_by(correo_id=mid2).count() == 0
    assert not ruta2.exists()


def test_actualizar_tarifa_con_historial(cliente_http):
    from app.models import HistorialTarifa, ItemCotizacion, Servicio, Tarifa
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "d@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        s = Servicio.query.filter_by(codigo="SER-001").one()
        t = Tarifa(codigo="TAR-0001", servicio=s, valor=1450, moneda="USD", activo=True)
        cli = Cliente(razon_social="X"); db.session.add_all([t, cli]); db.session.flush()
        cot = Cotizacion(numero="COT-0001", cliente=cli)
        cot.items = [ItemCotizacion(descripcion="Flete", precio=1450, tarifa_id=t.id)]
        db.session.add(cot); db.session.commit(); tid = t.id
    r = post(c, f"/tarifas/{tid}/actualizar", {"valor": "1.390", "moneda": "USD", "vigencia_hasta": "2026-12-31"},
             desde="/tarifas/")
    assert "1.390" in r.get_data(as_text=True)
    with c.app.app_context():
        t = db.session.get(Tarifa, tid)
        assert t.valor == 1390 and len(t.historial) == 1
        h = t.historial[0]
        assert h.valor_anterior == 1450 and h.valor_nuevo == 1390 and h.usuario == "David"
        assert Cotizacion.query.one().items[0].precio == 1450  # las cotizaciones hechas no cambian
    assert "Historial de cambios" in c.get(f"/tarifas/{tid}").get_data(as_text=True)
    assert "Actualizar" in c.get("/tarifas/").get_data(as_text=True)



def test_do_consecutivo_y_carpeta(cliente_http):
    """Abrir DO desde una cotización aceptada, consecutivo por año, carpeta y solicitud de fondos ligada."""
    from app.models import Empresa, Operacion

    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Liurisa Investment Limited", pais="Trinidad y Tobago", email="f@x.test")
        db.session.add(cli)
        db.session.commit()
        cot = Cotizacion(numero="COT-0900", cliente_id=cli.id, fecha=date.today(), estado="aprobada",
                         tipo_operacion="Exportación", modalidad="Marítimo", origen="Bogotá", destino="Trinidad",
                         mercancia="Café", moneda="USD")
        db.session.add(cot)
        db.session.commit()
        cot_id = cot.id
    anio = date.today().year
    r = post(c, f"/do/desde-cotizacion/{cot_id}", {}, desde=f"/cotizaciones/{cot_id}")
    html = r.get_data(as_text=True)
    assert f"DO-{anio}-0001 - Liurisa Investment Limited" in html
    # Continuar desde el consecutivo propio
    with c.app.app_context():
        emp = Empresa.actual()
        emp.do_siguiente, emp.do_anio = 25, anio
        db.session.commit()
    r = post(c, "/do/nuevo", {"cliente_id": "", "cotizacion_id": str(cot_id), "tipo_operacion": "Importación",
                              "doc_transporte": "BGA0557109"})
    assert f"DO-{anio}-0025" in r.get_data(as_text=True)
    with c.app.app_context():
        do = Operacion.query.filter_by(numero=f"DO-{anio}-0001").one()
        do_id = do.id
        assert do.mercancia == "Café" and do.cotizacion_id == cot_id
    # La solicitud de fondos toma el DO
    html = c.get(f"/anticipos/nuevo?do_id={do_id}").get_data(as_text=True)
    assert f'value="{do_id}" selected' in html
    for url in ["/do/", f"/do/{do_id}", f"/do/{do_id}/editar", "/do/?q=liurisa", f"/cotizaciones/{cot_id}"]:
        assert c.get(url).status_code == 200, url


def test_do_sigue_consecutivo_entre_anios(cliente_http):
    from app.models import Operacion, numero_do

    c = cliente_http
    with c.app.app_context():
        cli = Cliente(razon_social="X")
        db.session.add(cli)
        db.session.commit()
        db.session.add(Operacion(numero=f"DO-{date.today().year - 1}-0045", cliente_id=cli.id))
        db.session.commit()
        assert numero_do() == f"DO-{date.today().year}-0046"
        from app.models import numero_sf
        db.session.add(Anticipo(numero=f"SF-{date.today().year - 1}-0012", cliente_id=cli.id))
        db.session.commit()
        assert numero_sf() == f"SF-{date.today().year}-0013"


def test_saludo_formal():
    from app.models import Cliente, Proveedor, saludo_contacto

    c = Cliente(razon_social="Solinoff SAS", contacto_nombre="ABRAHAN PÉREZ DE LA CRUZ", tratamiento="Sr.")
    assert saludo_contacto(c) == "Buen día, Sr. Abrahan Pérez de la Cruz:"
    assert saludo_contacto(c, "en") == "Dear Mr. Abrahan Pérez de la Cruz,"
    assert c.nombre_saludo == "Sr. Abrahan Pérez de la Cruz"
    sin = Cliente(razon_social="MODALUX INC")
    assert saludo_contacto(sin) == "Buen día, señores MODALUX INC:"
    assert saludo_contacto(Proveedor(nombre="MSC", contacto_nombre="laura ríos", tratamiento="Sra."), "en") == "Dear Ms. Laura Ríos,"


def test_editar_cliente_no_lo_desactiva(cliente_http):
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Solinoff", activo=True)
        db.session.add(cli)
        db.session.commit()
        ident = cli.id
    # El formulario envía activo=0 (oculto) y activo=1 (casilla marcada)
    datos = {"razon_social": "Solinoff", "tratamiento": "Sr.", "contacto_nombre": "Abrahan", "activo": ["0", "1"]}
    datos["_csrf"] = csrf(c, f"/clientes/{ident}/editar")
    c.post(f"/clientes/{ident}/editar", data=datos)
    with c.app.app_context():
        assert db.session.get(Cliente, ident).activo is True
    datos = {"razon_social": "Solinoff", "activo": ["0"], "_csrf": csrf(c, f"/clientes/{ident}/editar")}
    c.post(f"/clientes/{ident}/editar", data=datos)
    with c.app.app_context():
        assert db.session.get(Cliente, ident).activo is False


def test_guias_consolidado_y_manifiesto(cliente_http):
    """Números de guía de la aerolínea, MAWB con HAWB del DO, PDF y manifiesto."""
    from app.models import DocumentoTransporte, NumeroGuia, Operacion, Proveedor, normalizar_awb

    assert normalizar_awb("045-12345675") == ("045", "12345675")
    assert normalizar_awb("045-12345676") is None  # dígito de control errado
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        av = Proveedor(nombre="AVIANCA CARGO", tipo="Aerolínea", codigo_iata="AV", prefijo_awb="045")
        cli = Cliente(razon_social="Liurisa", pais="Trinidad y Tobago", direccion="Port of Spain")
        db.session.add_all([av, cli])
        db.session.commit()
        op = Operacion(numero="DO-2026-0001", cliente_id=cli.id, tipo_operacion="Exportación", modalidad="Aéreo",
                       mercancia="Muebles")
        db.session.add(op)
        db.session.commit()
        av_id, op_id = av.id, op.id
    r = post(c, "/guias/numeros", {"proveedor_id": str(av_id), "primero": "1234 5675", "cantidad": "3"})  # sin prefijo
    assert "3 números de guía agregados" in r.get_data(as_text=True)
    # Master: toma el siguiente número disponible
    r = post(c, "/guias/nueva?tipo=mawb", {"transportista_id": str(av_id), "numero": "", "origen_codigo": "bog",
                                           "destino_codigo": "pos", "vuelo": "AV 104"}, desde="/guias/nueva?tipo=mawb")
    assert "045-12345675" in r.get_data(as_text=True)
    with c.app.app_context():
        master = DocumentoTransporte.query.filter_by(tipo="mawb").one()
        mid = master.id
        assert master.origen_codigo == "BOG" and master.primer_transportista == "AV"
        assert NumeroGuia.query.filter_by(numero="045-12345675").one().documento_id == mid
    # Hija desde el DO
    html = c.get(f"/guias/nueva?tipo=hawb&do_id={op_id}&master_id={mid}").get_data(as_text=True)
    assert 'name="numero" value="DO-2026-0001"' in html and "LIURISA" in html  # por defecto: N.º del DO
    with c.app.app_context():
        from app.models import Empresa
        Empresa.actual().hija_numero = "consecutivo"
        db.session.commit()
    html = c.get(f"/guias/nueva?tipo=hawb&do_id={op_id}&master_id={mid}").get_data(as_text=True)
    assert 'name="numero" value="AMGA-0001"' in html
    r = post(c, "/guias/nueva?tipo=hawb", {"master_id": str(mid), "numero": "AMGA-0001", "do_id": str(op_id),
                                           "embarcador": "LIURISA", "piezas": "4", "peso_bruto": "120,5",
                                           "descripcion": "MUEBLES"}, desde="/guias/nueva?tipo=hawb")
    assert "AMGA-0001" in r.get_data(as_text=True)
    with c.app.app_context():
        m = db.session.get(DocumentoTransporte, mid)
        assert m.total_piezas == 4 and m.total_peso == 120.5
        assert db.session.get(Operacion, op_id).doc_transporte == "AMGA-0001"
        hid = m.hijas[0].id
    for url in [f"/guias/{mid}/pdf", f"/guias/{hid}/pdf?copia=0", f"/guias/{mid}/manifiesto.pdf"]:
        r = c.get(url)
        assert r.status_code == 200 and r.data[:4] == b"%PDF", url
    assert c.get(f"/guias/{mid}/manifiesto.xlsx").data[:2] == b"PK"
    # Enviar la master al agente: borrador con la guía y el manifiesto adjuntos (no se envía solo)
    with c.app.app_context():
        ag = Proveedor(nombre="CARIBBEAN AGENT", tipo="Agente internacional", email="ops@agent.test", idioma="en")
        db.session.add(ag)
        db.session.commit()
        ag_id = ag.id
    r = post(c, f"/guias/{mid}/correo", {"destino": f"p{ag_id}"}, desde=f"/guias/{mid}")
    html = r.get_data(as_text=True)
    assert "Revisar y enviar" in html and "MAWB 045-12345675.pdf" in html and "Manifiesto 045-12345675.pdf" in html
    assert "Please find attached the air waybill" in html
    with c.app.app_context():
        from app.models import Correo
        from app.services import correo as sc
        borrador = Correo.query.filter_by(tipo="guia").one()
        nombre, contenido = sc.adjunto_pdf(borrador)
        assert contenido[:4] == b"%PDF" and borrador.estado == "borrador"
    for url in ["/guias/", "/guias/?modo=maritimo", "/guias/numeros", f"/guias/{mid}", f"/guias/{hid}/editar",
                f"/do/{op_id}", "/guias/nueva?tipo=bl", "/guias/nueva?tipo=hbl"]:
        assert c.get(url).status_code == 200, url
    # Número de otra aerolínea: se avisa
    r = post(c, "/guias/nueva?tipo=awb", {"transportista_id": str(av_id), "numero": "230-12345675"}, desde="/guias/nueva?tipo=awb")
    assert "sus guías empiezan por 045" in r.get_data(as_text=True)
    # Vista previa sin guardar (HBL sin master) y BL hijo sin master se puede guardar
    with c.app.app_context():
        antes = DocumentoTransporte.query.count()
    for tipo in ("hbl", "hawb", "mawb"):
        r = post(c, f"/guias/vista-previa?tipo={tipo}", {"numero": "X-1", "embarcador": "LIURISA", "piezas": "3"},
                 desde=f"/guias/nueva?tipo={tipo}")
        assert r.data[:4] == b"%PDF", tipo
    r = post(c, f"/guias/vista-previa?tipo=mawb&ident={mid}", {"numero": "045-12345675", "vuelo": "CAMBIO"}, desde=f"/guias/{mid}/editar")
    assert r.data[:4] == b"%PDF"
    with c.app.app_context():
        assert DocumentoTransporte.query.count() == antes
        assert db.session.get(DocumentoTransporte, mid).vuelo != "CAMBIO"  # la vista previa no guarda
    r = post(c, "/guias/nueva?tipo=hbl", {"master_id": "", "do_id": str(op_id), "numero": ""}, desde="/guias/nueva?tipo=hbl")
    assert "BL hijo (HBL) AMGM-0001 creado" in r.get_data(as_text=True)  # la prueba usa el consecutivo
    # BL directo sin número: error claro
    r = post(c, "/guias/nueva?tipo=bl", {"numero": ""}, desde="/guias/nueva?tipo=bl")
    assert "número del BL" in r.get_data(as_text=True)


def test_carpeta_digital_del_do(cliente_http):
    """Subir documentos, descargar la carpeta en ZIP, archivar (libera espacio) y descarga por lotes."""
    import io
    import zipfile

    from app.models import ArchivoDO, Operacion

    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Liurisa Investment Limited")
        db.session.add(cli)
        db.session.commit()
        op = Operacion(numero="DO-2026-0001", cliente_id=cli.id, tipo_operacion="Exportación", fecha_apertura=date.today())
        db.session.add(op)
        db.session.commit()
        ident = op.id
    datos = {"categoria": "Factura comercial", "_csrf": csrf(c, f"/do/{ident}"),
             "documentos": [(io.BytesIO(b"%PDF-1.4 factura"), "Factura 123.pdf"), (io.BytesIO(b"foto"), "foto.jpg")]}
    r = c.post(f"/do/{ident}/documentos", data=datos, content_type="multipart/form-data", follow_redirects=True)
    assert "2 documentos subidos" in r.get_data(as_text=True)
    r = c.get(f"/do/{ident}/carpeta.zip")
    nombres = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    assert "DO-2026-0001 - Liurisa Investment Limited/Factura comercial/Factura 123.pdf" in nombres
    assert any(n.endswith("Resumen DO-2026-0001.txt") for n in nombres)
    # Archivar solo si está cerrado
    r = post(c, f"/do/{ident}/archivar", {}, desde=f"/do/{ident}")
    assert "Solo se archivan" in r.get_data(as_text=True)
    post(c, f"/do/{ident}/estado", {"estado": "cerrado"}, desde=f"/do/{ident}")
    with c.app.app_context():
        rutas = [a.ruta for a in ArchivoDO.query.all()]
        assert all(p.exists() for p in rutas)
    r = post(c, f"/do/{ident}/archivar", {}, desde=f"/do/{ident}")
    assert "archivado: se liberaron" in r.get_data(as_text=True)
    with c.app.app_context():
        assert not any(p.exists() for p in rutas) and ArchivoDO.query.count() == 2  # la lista se conserva
    r = c.get("/do/carpetas.zip?estado=cerrado")
    assert r.status_code == 200 and zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    assert c.get(f"/do/{ident}").status_code == 200 and c.get("/do/").status_code == 200


def test_copia_de_seguridad(cliente_http):
    import io

    import openpyxl

    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        db.session.add(Cliente(razon_social="Solinoff"))
        db.session.commit()
    r = c.get("/configuracion/copia.xlsx")
    libro = openpyxl.load_workbook(io.BytesIO(r.data))
    assert {"Clientes", "Cotizaciones", "DO", "Guías y BL"} <= set(libro.sheetnames)
    assert libro["Clientes"]["B2"].value == "Solinoff"
    r = c.get("/configuracion/copia.db")
    assert r.status_code == 200 and r.data[:15] == b"SQLite format 3"


def test_seguimiento_y_recordatorios(cliente_http):
    from datetime import timedelta

    from app.models import Correo, Operacion

    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Solinoff", contacto_nombre="Abrahan", tratamiento="Sr.", email="a@s.test")
        db.session.add(cli)
        db.session.commit()
        op = Operacion(numero="DO-2026-0009", cliente_id=cli.id, modalidad="Marítimo", tipo_operacion="Importación",
                       eta=date.today() + timedelta(days=2), doc_transporte="MEDU123")
        cot = Cotizacion(numero="COT-0777", cliente_id=cli.id, fecha=date.today() - timedelta(days=5), estado="enviada",
                         validez_dias=15)
        db.session.add_all([op, cot])
        db.session.commit()
        ident = op.id
    html = c.get("/").get_data(as_text=True)
    assert "Recordatorios" in html and "COT-0777" in html and "DO-2026-0009" in html and "llega en 2 días" in html
    r = post(c, f"/do/{ident}/seguimiento", {"fecha_booking": date.today().isoformat(), "nota_booking": "BK-55",
                                             "fecha_salida": date.today().isoformat(), "nota_salida": "MSC ANNA",
                                             "accion": "correo"}, desde=f"/do/{ident}")
    html = r.get_data(as_text=True)
    assert "Revisar y enviar" in html and "Buen día, Sr. Abrahan" in html and "✔ Zarpe en origen" in html and "○ Llegada a puerto en Colombia" in html
    with c.app.app_context():
        assert db.session.get(Operacion, ident).estado == "en_proceso"
        assert Correo.query.filter_by(tipo="seguimiento").one().estado == "borrador"


def test_rentabilidad_do(cliente_http):
    from app.models import Operacion, Proveedor

    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Liurisa")
        nav = Proveedor(nombre="CMA CGM", tipo="Naviera")
        db.session.add_all([cli, nav])
        db.session.commit()
        cot = Cotizacion(numero="COT-0003", cliente_id=cli.id, fecha=date.today(), estado="aprobada", moneda="USD")
        db.session.add(cot)
        db.session.flush()
        from app.models import ItemCotizacion
        db.session.add_all([ItemCotizacion(cotizacion_id=cot.id, descripcion="Flete marítimo", cantidad=1, precio=1450),
                            ItemCotizacion(cotizacion_id=cot.id, descripcion="Handling", cantidad=1, precio=100)])
        op = Operacion(numero="DO-2026-0003", cliente_id=cli.id, cotizacion_id=cot.id)
        db.session.add(op)
        db.session.commit()
        ident, nav_id = op.id, nav.id
    post(c, f"/do/{ident}/movimientos/cotizacion", {}, desde=f"/do/{ident}")
    post(c, f"/do/{ident}/movimientos", {"tipo": "costo", "concepto": "Flete naviera", "proveedor_id": str(nav_id),
                                          "moneda": "USD", "valor": "1.200", "factura": "F-1"}, desde=f"/do/{ident}")
    post(c, f"/do/{ident}/movimientos", {"tipo": "costo", "concepto": "Transporte Bogotá-Cartagena", "moneda": "COP",
                                          "valor": "800.000"}, desde=f"/do/{ident}")
    with c.app.app_context():
        res, total = db.session.get(Operacion, ident).rentabilidad()
        assert res["USD"]["ingresos"] == 1550 and res["USD"]["utilidad"] == 350 and res["COP"]["costos"] == 800000
        assert total is None  # dos monedas sin TRM
    post(c, f"/do/{ident}/trm", {"trm": "4.000"}, desde=f"/do/{ident}")
    with c.app.app_context():
        _, total = db.session.get(Operacion, ident).rentabilidad()
        assert total["utilidad"] == 350 * 4000 - 800000
    assert "Utilidad total" in c.get(f"/do/{ident}").get_data(as_text=True)


def test_informes(cliente_http):
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        from app.models import Operacion
        cli = Cliente(razon_social="Solinoff")
        db.session.add(cli)
        db.session.commit()
        db.session.add_all([Cotizacion(numero="COT-0100", cliente_id=cli.id, fecha=date.today(), estado="aprobada", moneda="USD"),
                            Operacion(numero="DO-2026-0100", cliente_id=cli.id, tipo_operacion="Exportación",
                                      modalidad="Aéreo", fecha_apertura=date.today())])
        db.session.commit()
    html = c.get("/informes/").get_data(as_text=True)
    assert "Clientes que más compran" in html and "Solinoff" in html and "Exportación" in html
    assert c.get(f"/informes/?anio={date.today().year - 1}").status_code == 200


def test_copia_automatica_por_correo(cliente_http):
    from datetime import datetime, timedelta

    from app.models import Empresa
    from app.services import respaldo

    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    r = post(c, "/configuracion/copia/automatica", {"copia_correo": "Copias@Gmail.test", "copia_frecuencia": "quincenal"},
             desde="/configuracion/")
    assert "Copia automática activada: cada 15 días a copias@gmail.test" in r.get_data(as_text=True)
    with c.app.app_context():
        emp = Empresa.actual()
        assert respaldo.toca_enviar(emp)  # nunca se ha enviado
        respaldo.enviar_si_toca()
        assert emp.copia_ultima is not None and not respaldo.toca_enviar(emp)
        assert respaldo.toca_enviar(emp, datetime.now() + timedelta(days=15))
    eml = list(c.bandeja.glob("*-copia.eml"))
    assert len(eml) == 1
    msg = message_from_bytes(eml[0].read_bytes(), policy=policy.default)
    nombres = [a.get_filename() for a in msg.iter_attachments()]
    assert msg["To"] == "copias@gmail.test" and any(n.endswith(".xlsx") for n in nombres) and any(n.endswith(".db") for n in nombres)
    r = post(c, "/configuracion/copia/enviar", {}, desde="/configuracion/")
    assert "Copia de seguridad enviada a copias@gmail.test" in r.get_data(as_text=True)


def test_revisar_ortografia(cliente_http, monkeypatch):
    import io
    import json
    import urllib.parse

    from app.services import ortografia

    def falso(pedido, timeout=0):
        texto = urllib.parse.parse_qs(pedido.data.decode())["text"][0]
        i = texto.find("envio")
        return io.BytesIO(json.dumps({"matches": [{"offset": i, "length": 5, "message": "Falta la tilde.",
                                                   "replacements": [{"value": "envío"}]}] if i >= 0 else []}).encode())

    monkeypatch.setattr(ortografia.urllib.request, "urlopen", falso)
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Solinoff", email="a@s.test")
        db.session.add(cli)
        db.session.commit()
        from app.services import correo as sc
        bid = sc.borrador_libre(cli).id
    r = c.post(f"/correos/{bid}/ortografia", data={"_csrf": csrf(c, f"/correos/{bid}"), "asunto": "Hola",
                                                    "cuerpo": "Línea uno\r\nadjunto envio"})
    datos = r.get_json()
    assert datos["ok"] and datos["cuerpo"][0]["palabra"] == "envio" and datos["cuerpo"][0]["sugerencias"] == ["envío"]
    assert datos["cuerpo"][0]["inicio"] == len("Línea uno\nadjunto ")  # posiciones como en pantalla


def test_firma_con_imagen(cliente_http):
    import io

    from PIL import Image

    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    grande = io.BytesIO()
    Image.new("RGB", (1280, 400), (230, 30, 40)).save(grande, "JPEG")
    grande.seek(0)
    r = c.post("/cuenta", data={"_csrf": csrf(c, "/cuenta"), "nombre": "David", "firma_imagen": (grande, "firma.jpg")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "Tus datos se guardaron" in r.get_data(as_text=True)
    with c.app.app_context():
        from app.models import Usuario
        u = Usuario.query.filter_by(email="admin@amg.test").one()
        assert u.firma_imagen.endswith(".jpg")
        uid = u.id
    img = Image.open(io.BytesIO(c.get(f"/firma/{uid}").data))
    assert img.width == 600  # se ajusta a un tamaño liviano
    # El correo enviado lleva la imagen dentro del HTML (cid), no como adjunto
    with c.app.app_context():
        cli = Cliente(razon_social="Solinoff", email="a@s.test", contacto_nombre="Abrahan Gómez")
        db.session.add(cli)
        db.session.commit()
        from app.services import correo as sc
        b = sc.borrador_libre(cli)
        b.asunto = "Prueba"
        db.session.commit()
        bid = b.id
    post(c, f"/correos/{bid}", {"para": "a@s.test", "cc": "", "asunto": "Prueba", "cuerpo": "Hola", "accion": "enviar"})
    msg = message_from_bytes(next(c.bandeja.glob("*.eml")).read_bytes(), policy=policy.default)
    html = msg.get_body(("html",)).get_content()
    imagenes = [p for p in msg.walk() if p.get_content_maintype() == "image"]
    assert len(imagenes) == 1 and imagenes[0]["Content-ID"].strip("<>") in html and "cid:" in html
    assert not list(msg.iter_attachments())
    assert "David" not in html  # con imagen, la firma de texto no se repite en el correo
    assert "David" in msg.get_body(("plain",)).get_content()  # pero sigue en la versión de solo texto


def test_pegar_destinatarios_y_guardar_en_ficha(cliente_http):
    from app.routes.correos import solo_correos

    assert solo_correos('Juan Pérez <Juan@Cliente.com>; "Ops" <ops@cliente.com>, juan@cliente.com') == \
        "juan@cliente.com, ops@cliente.com"
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Activos y Gastronomía SAS", email="gerencia@ag.test")
        db.session.add(cli)
        db.session.commit()
        cid = cli.id
        from app.services import correo as sc
        bid = sc.borrador_libre(cli).id
    r = post(c, f"/correos/{bid}", {"para": "Gerencia <gerencia@ag.test>",
                                    "cc": "Ana Ruiz <ana@ag.test>; Luis <luis@ag.test>; gerencia@ag.test",
                                    "asunto": "Hola", "cuerpo": "x", "accion": "guardar", "guardar_ficha": "1"})
    assert "2 correos guardados en la ficha" in r.get_data(as_text=True)
    with c.app.app_context():
        from app.models import Correo
        b = db.session.get(Correo, bid)
        assert b.para == "gerencia@ag.test" and b.cc == "ana@ag.test, luis@ag.test"
        assert db.session.get(Cliente, cid).email_cc == "ana@ag.test, luis@ag.test"


def test_cotizar_a_un_agente(cliente_http):
    from app.models import Proveedor

    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        ag = Proveedor(nombre="CARIBBEAN FREIGHT LTD", tipo="Agente internacional", pais="Trinidad y Tobago",
                       email="ops@cf.test", contacto_nombre="John Smith", tratamiento="Sr.")
        db.session.add(ag)
        db.session.commit()
        ag_id = ag.id
    assert f'value="a{ag_id}"' in c.get("/cotizaciones/nueva").get_data(as_text=True)
    datos = {"cliente_id": f"a{ag_id}", "fecha": date.today().isoformat(), "validez_dias": "15", "moneda": "USD",
             "iva_pct": "0", "item_servicio": [""], "item_descripcion": ["Flete"], "item_cantidad": ["1"],
             "item_unidad": ["Servicio"], "item_precio": ["100"], "item_iva": ["0"]}
    assert "COT-" in post(c, "/cotizaciones/nueva", datos).get_data(as_text=True)
    with c.app.app_context():
        cli = Cliente.query.filter_by(agente_id=ag_id).one()
        assert cli.razon_social == "CARIBBEAN FREIGHT LTD" and cli.email == "ops@cf.test" and cli.idioma == "en"
        assert cli.es_exterior and Cotizacion.query.one().cliente_id == cli.id
    # Ya tiene ficha: ahora sale como cliente y no se duplica
    html = c.get("/cotizaciones/nueva").get_data(as_text=True)
    assert f'value="a{ag_id}"' not in html and "CARIBBEAN FREIGHT LTD" in html


def test_tributos_en_cotizacion_importacion(cliente_http):
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Grupo DLM")
        db.session.add(cli)
        db.session.commit()
        cid = cli.id
    base = {"cliente_id": str(cid), "fecha": date.today().isoformat(), "validez_dias": "15", "moneda": "USD",
            "iva_pct": "0", "item_servicio": [""], "item_descripcion": ["Agenciamiento"], "item_cantidad": ["1"],
            "item_unidad": ["Servicio"], "item_precio": ["300"], "item_iva": ["0"],
            "trib_fob": "10.000", "trib_flete": "1.200", "trib_seguro": "100", "trib_trm": "4.000",
            "trib_arancel_pct": "10", "trib_iva_pct": "19"}
    post(c, "/cotizaciones/nueva", {**base, "tipo_operacion": "Importación"})
    post(c, "/cotizaciones/nueva", {**base, "tipo_operacion": "Exportación"})
    with c.app.app_context():
        impo, expo = Cotizacion.query.order_by(Cotizacion.id).all()
        assert impo.trib_cif == 11300 and impo.trib_base == 45_200_000 and impo.trib_arancel == 4_520_000
        assert impo.trib_iva == round((45_200_000 + 4_520_000) * 0.19) and impo.incluye_tributos
        assert impo.total == 300  # casilla sin marcar: los tributos van aparte del total
        assert not expo.incluye_tributos and expo.trib_fob == 0  # en exportación no se guardan
        impo_id = impo.id
    html = c.get(f"/cotizaciones/{impo_id}").get_data(as_text=True)
    assert "Estimado de tributos (DIAN)" in html
    assert c.get(f"/cotizaciones/{impo_id}/pdf").data[:4] == b"%PDF"
    # La solicitud de fondos hereda el estimado
    html = c.get(f"/anticipos/nuevo?cotizacion_id={impo_id}").get_data(as_text=True)
    assert 'name="fob" class="trib" value="10000"' in html


def test_base_de_partidas(cliente_http):
    from app.models import PartidaArancelaria

    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Grupo DLM")
        db.session.add(cli)
        db.session.commit()
        cid = cli.id
    datos = {"cliente_id": str(cid), "fecha": date.today().isoformat(), "validez_dias": "15", "moneda": "USD",
             "iva_pct": "0", "tipo_operacion": "Importación", "mercancia": "Calzado deportivo",
             "item_servicio": [""], "item_descripcion": ["Agenciamiento"], "item_cantidad": ["1"], "item_unidad": ["Servicio"],
             "item_precio": ["300"], "item_iva": ["0"], "trib_partida": "6404 11 10 00", "trib_fob": "1000",
             "trib_trm": "4000", "trib_arancel_pct": "15", "trib_iva_pct": "19"}
    post(c, "/cotizaciones/nueva", datos)
    with c.app.app_context():
        p = PartidaArancelaria.query.one()
        assert p.codigo == "6404.11.10.00" and p.arancel_pct == 15 and p.descripcion == "Calzado deportivo"
        assert Cotizacion.query.one().trib_partida == "6404.11.10.00"
    html = c.get("/cotizaciones/nueva").get_data(as_text=True)
    assert '<option value="6404.11.10.00">' in html
    # Base de partidas: agregar, buscar y quitar
    post(c, "/partidas/", {"codigo": "8471300000", "descripcion": "Computadores portátiles", "arancel_pct": "0", "iva_pct": "0"})
    assert "8471.30.00.00" in c.get("/partidas/?q=portátil").get_data(as_text=True)



def test_tributos_sumados_al_total(cliente_http):
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Tutto Mare")
        db.session.add(cli)
        db.session.commit()
        cid = cli.id
    datos = {"cliente_id": str(cid), "fecha": date.today().isoformat(), "validez_dias": "15", "moneda": "USD",
             "iva_pct": "0", "tipo_operacion": "Importación", "item_servicio": [""], "item_descripcion": ["Agenciamiento"],
             "item_cantidad": ["1"], "item_unidad": ["Servicio"], "item_precio": ["850.000"], "item_iva": ["0"],
             "trib_fob": "1000", "trib_trm": "4000", "trib_arancel_pct": "10", "trib_iva_pct": "19", "trib_en_total": "1"}
    post(c, "/cotizaciones/nueva", datos)
    with c.app.app_context():
        cot = Cotizacion.query.one()
        assert cot.moneda == "COP"  # en importación siempre en pesos, aunque llegue USD
        # 1.000 USD × 4.000 = 4.000.000; arancel 400.000; IVA 19 % de 4.400.000 = 836.000 → 1.236.000 COP
        assert cot.trib_total == 1_236_000 and cot.trib_en_moneda == 1_236_000 and cot.total == 850_000 + 1_236_000
        assert cot.total_servicios == 850_000  # informes y rentabilidad solo cuentan lo de AMG
        cid_cot = cot.id
    assert "Tributos aduaneros (DIAN) estimados" in c.get(f"/cotizaciones/{cid_cot}").get_data(as_text=True)


def test_cartera_y_gastos(cliente_http):
    from datetime import timedelta

    from app.models import CuentaCartera

    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Tutto Mare")
        db.session.add(cli)
        db.session.commit()
        cid = cli.id
    hace = (date.today() - timedelta(days=40)).isoformat()
    vence = (date.today() - timedelta(days=10)).isoformat()
    factura = {"tipo": "cobrar", "tercero_id": f"c{cid}", "numero": "FV-100", "fecha": hace, "vence": vence,
               "moneda": "COP", "valor": "1.500.000"}
    assert "Registrado." in post(c, "/cartera/nueva", factura).get_data(as_text=True)
    assert "ya está registrada" in post(c, "/cartera/nueva", factura).get_data(as_text=True)
    post(c, "/cartera/nueva?tipo=pagar", {"tipo": "pagar", "tercero": "Arrendador", "categoria": "Arriendo",
                                          "valor": "2.000.000", "moneda": "COP", "ya_pagada": "1"})
    with c.app.app_context():
        cobrar = CuentaCartera.query.filter_by(tipo="cobrar").one()
        assert cobrar.tercero == "Tutto Mare" and cobrar.saldo == 1_500_000 and cobrar.dias_mora == 10
        assert CuentaCartera.query.filter_by(tipo="pagar").one().estado == "pagada"
        ident = cobrar.id
    assert "Cobrar: Tutto Mare" in c.get("/").get_data(as_text=True)
    url = f"/cartera/{ident}"
    assert "mayor que el saldo" in post(c, url + "/abonos", {"valor": "9.000.000"}, desde=url).get_data(as_text=True)
    post(c, url + "/abonos", {"valor": "500.000"}, desde=url)
    with c.app.app_context():
        assert db.session.get(CuentaCartera, ident).saldo == 1_000_000
    assert "quedó pagada" in post(c, url + "/abonos", {"valor": "1.000.000"}, desde=url).get_data(as_text=True)
    for ruta in ["/cartera/", "/cartera/?ver=pagadas", "/cartera/?tipo=pagar&ver=todas", url, url + "/editar"]:
        assert c.get(ruta).status_code == 200, ruta
    assert c.get("/configuracion/copia.xlsx").status_code == 200
    # Sin permiso de finanzas no entra
    post(c, "/usuarios/nuevo", {"nombre": "Laura", "email": "l@amg.test", "rol": "usuario", "activo": "1",
                                "clave": "clave-laura"})
    post(c, "/logout", {}, desde="/")
    post(c, "/login", {"email": "l@amg.test", "clave": "clave-laura"})
    assert c.get("/cartera/").status_code == 403
    # Al borrar el cliente, la factura se conserva con su nombre
    with c.app.app_context():
        db.session.delete(db.session.get(Cliente, cid))
        db.session.commit()
        cuenta = db.session.get(CuentaCartera, ident)
        assert cuenta.cliente_id is None and cuenta.tercero == "Tutto Mare"


def test_anticipos_de_clientes(cliente_http):
    from app.models import Anticipo, AnticipoRecibido, CuentaCartera

    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli, otro = Cliente(razon_social="Tutto Mare"), Cliente(razon_social="Otro")
        db.session.add_all([cli, otro])
        db.session.commit()
        sf = Anticipo(numero="SF-2026-0009", cliente_id=cli.id, moneda="COP", estado="enviada", fob=0)
        from app.models import ItemAnticipo
        sf.items = [ItemAnticipo(descripcion="Fletes", valor=1_000_000)]
        db.session.add(sf)
        db.session.commit()
        cid, oid, sid = cli.id, otro.id, sf.id
    assert 'value="1000000"' in c.get(f"/cartera/anticipos/nuevo?solicitud_id={sid}").get_data(as_text=True).replace(".", "")
    r = post(c, f"/cartera/anticipos/nuevo?solicitud_id={sid}", {"solicitud_id": str(sid), "tercero_id": str(cid),
                                                              "valor": "1.000.000", "moneda": "COP"})
    assert "Anticipo registrado." in r.get_data(as_text=True)
    with c.app.app_context():
        assert db.session.get(Anticipo, sid).estado == "pagada"
        aid = AnticipoRecibido.query.one().id
    post(c, "/cartera/nueva", {"tipo": "cobrar", "tercero_id": f"c{cid}", "numero": "FV-1", "valor": "600.000"})
    post(c, "/cartera/nueva", {"tipo": "cobrar", "tercero_id": f"c{oid}", "numero": "FV-2", "valor": "600.000"})
    with c.app.app_context():
        f1 = CuentaCartera.query.filter_by(numero="FV-1").one().id
        f2 = CuentaCartera.query.filter_by(numero="FV-2").one().id
    assert "tiene anticipos disponibles" in c.get(f"/cartera/{f1}").get_data(as_text=True)
    url = f"/cartera/anticipos/{aid}"
    assert "no se puede aplicar" in post(c, url + "/aplicar", {"cuenta_id": str(f2)}, desde=url).get_data(as_text=True)
    post(c, url + "/aplicar", {"cuenta_id": str(f1)}, desde=url)
    with c.app.app_context():
        assert db.session.get(CuentaCartera, f1).saldo == 0
        assert db.session.get(AnticipoRecibido, aid).disponible == 400_000
    assert "Quita primero" in post(c, url + "/eliminar", {}, desde=url).get_data(as_text=True)
    post(c, url + "/devolver", {"valor": "100.000"}, desde=url)
    # Al borrar la factura, el dinero vuelve a estar disponible
    post(c, f"/cartera/{f1}/eliminar", {}, desde=f"/cartera/{f1}")
    with c.app.app_context():
        assert db.session.get(AnticipoRecibido, aid).disponible == 900_000
    for ruta in ["/cartera/", "/cartera/anticipos", url, f"/anticipos/{sid}", "/configuracion/copia.xlsx"]:
        assert c.get(ruta).status_code == 200, ruta


def test_estado_de_cuenta(cliente_http):
    from app.models import Correo, EstadoCuenta
    from app.services import correo as servicio_correo

    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Tutto Mare", email="pagos@tutto.test")
        db.session.add(cli)
        db.session.commit()
        cid = cli.id
    post(c, "/cartera/nueva", {"tipo": "cobrar", "tercero_id": f"c{cid}", "numero": "FV-1", "valor": "600.000"})
    pdf = c.get(f"/cartera/estado/{cid}.pdf")
    assert pdf.data[:4] == b"%PDF"
    assert "Estado de cuenta" in c.get("/cartera/").get_data(as_text=True)
    r = post(c, f"/cartera/estado/{cid}/correo", {}, desde="/cartera/")
    html = r.get_data(as_text=True)
    assert "Revisar y enviar" in html and "600.000" in html and "Estado de cuenta Tutto Mare.pdf" in html
    with c.app.test_request_context():
        borrador = Correo.query.filter_by(tipo="estado").one()
        assert borrador.estado == "borrador"  # no se envía solo
        nombre, contenido = servicio_correo.adjunto_pdf(borrador)
        assert nombre.endswith(".pdf") and contenido[:4] == b"%PDF"
        bid = borrador.id
    assert c.get(f"/clientes/{cid}").status_code == 200
    post(c, "/usuarios/nuevo", {"nombre": "Laura", "email": "l@amg.test", "rol": "usuario", "activo": "1",
                                "clave": "clave-laura"})
    post(c, "/logout", {}, desde="/")
    post(c, "/login", {"email": "l@amg.test", "clave": "clave-laura"})
    assert c.get(f"/correos/{bid}").status_code == 403
    assert c.get(f"/cartera/estado/{cid}.pdf").status_code == 403


def test_aviso_de_espacio(cliente_http):
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    assert "Espacio en el servidor" not in c.get("/").get_data(as_text=True)
    c.app.config["DISCO_GB"] = 0.00001  # disco diminuto para forzar el aviso
    assert "Espacio en el servidor" in c.get("/").get_data(as_text=True)


def test_documentos_del_cliente(cliente_http):
    import io
    import zipfile
    from datetime import timedelta

    from app.models import DocumentoCliente, sumar_un_anio

    assert sumar_un_anio(date(2028, 2, 29)) == date(2029, 2, 28)
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Tutto Mare")
        db.session.add(cli)
        db.session.commit()
        cid = cli.id
    url = f"/clientes/{cid}"

    def subir(aprobado, nombre="rut.pdf"):
        datos = {"categoria": "RUT", "aprobado": aprobado.isoformat(), "documentos": (io.BytesIO(b"%PDF-1"), nombre),
                 "_csrf": csrf(c, url)}
        return c.post(url + "/documentos", data=datos, content_type="multipart/form-data", follow_redirects=True)

    hace_un_anio = date.today() - timedelta(days=350)
    assert "documento subido" in subir(hace_un_anio).get_data(as_text=True)
    with c.app.app_context():
        doc = DocumentoCliente.query.one()
        assert doc.vence == sumar_un_anio(hace_un_anio) and doc.estado == "por_vencer"
        ruta, did = doc.ruta, doc.id
    assert "RUT · Tutto Mare" in c.get("/").get_data(as_text=True)
    z = zipfile.ZipFile(io.BytesIO(c.get(url + "/documentos.zip").data))
    assert z.namelist() == ["RUT/rut.pdf"]
    subir(date.today(), "rut-nuevo.pdf")  # la renovación apaga el aviso del anterior
    assert "RUT · Tutto Mare" not in c.get("/").get_data(as_text=True)
    assert c.get(url + f"/documentos/{did}").status_code == 200
    post(c, url + f"/documentos/{did}/fechas", {"aprobado": date.today().isoformat(), "vence": ""}, desde=url)
    with c.app.app_context():
        assert db.session.get(DocumentoCliente, did).vence == sumar_un_anio(date.today())
    post(c, url + f"/documentos/{did}/quitar", {}, desde=url)
    assert not ruta.exists()
    assert c.get("/configuracion/copia.xlsx").status_code == 200


def test_google_drive(cliente_http, monkeypatch):
    import io
    import json
    import sqlite3
    import urllib.parse

    from app.models import DocumentoCliente, Empresa
    from app.services import drive, respaldo

    subidos = []

    def falso(metodo, url, cuerpo=None, cabeceras=None):
        if url == drive.TOKEN:
            return {}, json.dumps({"access_token": "a", "refresh_token": "permiso-secreto"}).encode()
        if metodo == "GET":
            return {}, b'{"files": []}'
        if "uploadType=resumable" in url:
            return {"Location": "https://subida.test/1"}, b""
        if metodo == "PUT":
            subidos.append(cuerpo)
            return {}, json.dumps({"id": f"f{len(subidos)}", "webViewLink": "https://drive.google.com/x"}).encode()
        return {}, b'{"id": "carpeta"}'

    monkeypatch.setattr(drive, "_pedir", falso)
    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    assert "Faltan las claves de Google" in c.get("/configuracion/").get_data(as_text=True)
    c.app.config.update(GOOGLE_CLIENT_ID="id", GOOGLE_CLIENT_SECRET="secreto")
    r = c.post("/drive/conectar", data={"_csrf": csrf(c, "/configuracion/")})
    estado = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["Location"]).query)["state"][0]
    assert "no corresponde" in c.get("/drive/respuesta?code=x&state=otro", follow_redirects=True).get_data(as_text=True)
    r = c.post("/drive/conectar", data={"_csrf": csrf(c, "/configuracion/")})
    estado = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["Location"]).query)["state"][0]
    assert "Google Drive conectado" in c.get(f"/drive/respuesta?code=x&state={estado}", follow_redirects=True).get_data(as_text=True)

    with c.app.app_context():
        cli = Cliente(razon_social="Tutto Mare")
        db.session.add(cli)
        db.session.commit()
        cid = cli.id
    url = f"/clientes/{cid}"
    datos = {"categoria": "RUT", "documentos": (io.BytesIO(b"%PDF-1"), "rut.pdf"), "_csrf": csrf(c, url)}
    c.post(url + "/documentos", data=datos, content_type="multipart/form-data")
    with c.app.app_context():
        ruta = DocumentoCliente.query.one().ruta
        did = DocumentoCliente.query.one().id
    r = post(c, f"/drive/clientes/{cid}", {"liberar": "1"}, desde=url)
    assert "1 documento(s) subido(s)" in r.get_data(as_text=True) and subidos == [b"%PDF-1"] and not ruta.exists()
    assert c.get(url + f"/documentos/{did}").headers["Location"] == "https://drive.google.com/x"
    assert c.get(url + "/documentos.zip").status_code == 200
    # El permiso no sale en la copia de la base de datos
    with c.app.app_context():
        assert Empresa.actual().drive_token == "permiso-secreto"
        _, contenido = respaldo.base_de_datos()
    assert b"permiso-secreto" not in contenido


def test_privacidad_es_publica(cliente_http):
    r = cliente_http.get("/privacidad")
    assert r.status_code == 200 and "drive.file" in r.get_data(as_text=True)


def test_aviso_de_tarifas_por_vencer(cliente_http):
    from datetime import timedelta

    from app.models import Servicio, Tarifa

    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    hoy = date.today()
    with c.app.app_context():
        s = Servicio(codigo="FL-1", nombre="Flete aéreo")
        db.session.add(s)
        db.session.flush()
        comun = dict(servicio_id=s.id, valor=10, proveedor="Avianca", origen="BOG", destino="MIA", activo=True)
        db.session.add(Tarifa(codigo="TAR-1", vigencia_hasta=hoy + timedelta(days=5), **comun))
        db.session.add(Tarifa(codigo="TAR-9", vigencia_hasta=hoy - timedelta(days=90), servicio_id=s.id, valor=1, activo=True))
        db.session.commit()
    panel = c.get("/").get_data(as_text=True)
    assert "Tarifa TAR-1" in panel and "vence en 5 días" in panel and "TAR-9" not in panel
    assert "Vence en 5 d" in c.get("/tarifas/?estado=por_vencer").get_data(as_text=True)
    with c.app.app_context():  # la renovación apaga el aviso
        db.session.add(Tarifa(codigo="TAR-2", vigencia_hasta=hoy + timedelta(days=90), **comun))
        db.session.commit()
    assert "Tarifa TAR-1" not in c.get("/").get_data(as_text=True)


def test_informe_por_do(cliente_http):
    import io

    import openpyxl

    from app.models import AbonoCartera, AnticipoRecibido, CuentaCartera, MovimientoDO, Operacion
    from app.services.informe_do import informe

    c = cliente_http
    post(c, "/setup", {"empresa": "AMG", "nombre": "David", "email": "admin@amg.test", "clave": "clave-segura"})
    with c.app.app_context():
        cli = Cliente(razon_social="Liurisa")
        db.session.add(cli)
        db.session.flush()
        do = Operacion(numero="DO-2026-0001", cliente=cli)
        db.session.add(do)
        db.session.flush()
        db.session.add_all([
            MovimientoDO(do=do, tipo="ingreso", concepto="Flete", moneda="USD", valor=1000),
            MovimientoDO(do=do, tipo="costo", concepto="Transporte", moneda="COP", valor=500000, factura="F-1"),
            MovimientoDO(do=do, tipo="costo", concepto="=Bodega", moneda="COP", valor=100000, liquidado=True),
            CuentaCartera(tipo="pagar", numero="F-1", do_id=do.id, moneda="COP", valor=500000,
                          abonos=[AbonoCartera(valor=200000)]),
            CuentaCartera(tipo="cobrar", numero="AMG-1", do_id=do.id, cliente_id=cli.id, moneda="USD", valor=1000,
                          abonos=[AbonoCartera(valor=400)]),
            AnticipoRecibido(cliente_id=cli.id, do_id=do.id, moneda="USD", valor=150),
        ])
        db.session.commit()
        did = do.id
        t = informe(do)["totales"]
        assert t["gastos"] == {"COP": 600000}  # el gasto en los dos lados se cuenta una vez
        assert t["por_pagar"] == {"COP": 300000} and t["por_cobrar"] == {"USD": 600} and t["a_favor"] == {"USD": 150}
        assert t["ingresos"] == {"USD": 1000} and t["anticipo"] == {"USD": 150}
        assert informe(do)["saldo_cliente"] == {"USD": -450}  # debe 600 y tiene 150 sin usar
        # Un anticipo de otro DO aplicado a esta factura cuenta solo por lo usado aquí
        factura = CuentaCartera.query.filter_by(numero="AMG-1").one()
        otro = AnticipoRecibido(cliente_id=cli.id, moneda="USD", valor=1000)
        db.session.add(otro)
        db.session.flush()
        factura.abonos.append(AbonoCartera(valor=600, anticipo_id=otro.id))
        db.session.commit()
        inf = informe(do)
        assert inf["totales"]["anticipo"] == {"USD": 750} and inf["saldo_cliente"] == {"USD": 150}
    assert c.get(f"/informes/do/{did}.pdf").data.startswith(b"%PDF")
    libro = openpyxl.load_workbook(io.BytesIO(c.get(f"/informes/do/{did}.xlsx").data))
    assert libro.sheetnames == ["Resumen", "Cotizado", "Gastos", "Por cobrar", "Anticipos"]
    assert libro["Gastos"]["B3"].data_type == "s"
    assert c.get("/informes/do.xlsx?anio=2026").status_code == 200
    pagina = c.get("/informes/?anio=2026").get_data(as_text=True)
    assert "Informe por DO" in pagina and "DO-2026-0001" in pagina
    assert "Informe PDF" in c.get(f"/do/{did}").get_data(as_text=True)
