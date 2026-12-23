import mimetypes
import uuid
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from werkzeug.utils import secure_filename

from .. import db
from ..models import ArchivoCorreo, Cliente, Correo, Empresa, Proveedor
from ..services import correo as servicio_correo
from . import obtener

bp = Blueprint("correos", __name__, url_prefix="/correos")

EXTENSIONES = {".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".xlsx", ".xls", ".xlsm", ".csv", ".docx", ".doc",
               ".pptx", ".txt", ".zip", ".rar", ".7z", ".xml", ".eml", ".msg"}
LIMITE_TOTAL = 15 * 1024 * 1024  # lo que aceptan la mayoría de servidores de correo

TIPOS = {"cotizacion": "Cotización", "anticipo": "Solicitud de fondos", "cumpleanos": "Cumpleaños", "libre": "Mensaje", "proveedor": "Solicitud a proveedor", "guia": "Guía / BL", "seguimiento": "Estado de la carga", "estado": "Estado de cuenta"}


@bp.route("/")
def lista():
    vista = request.args.get("vista", "pendientes")
    consulta = Correo.query
    if vista == "enviados":
        consulta = consulta.filter_by(estado="enviado")
    else:
        consulta = consulta.filter(Correo.estado.in_(["borrador", "error"]))
    return render_template("correos/lista.html", correos=consulta.order_by(Correo.id.desc()).all(),
                           vista=vista, tipos=TIPOS)


@bp.route("/nuevo/<int:cliente_id>", methods=["POST"])
def nuevo(cliente_id):
    borrador = servicio_correo.borrador_libre(obtener(Cliente, cliente_id))
    return redirect(url_for("correos.editar", ident=borrador.id))


@bp.route("/nuevo-proveedor/<int:proveedor_id>", methods=["POST"])
def nuevo_proveedor(proveedor_id):
    borrador = servicio_correo.borrador_libre_proveedor(obtener(Proveedor, proveedor_id))
    return redirect(url_for("correos.editar", ident=borrador.id))


def _contactos(correo):
    """[(grupo, [(etiqueta, correos separados por coma)])] para elegir destinatarios sin escribirlos."""
    from ..models import Usuario

    def correos_de(*textos):
        vistos = []
        for t in textos:
            for d in servicio_correo._lista(t):
                if "@" in d and d.lower() not in vistos:
                    vistos.append(d.lower())
        return vistos

    grupos = []
    propio = correo.cliente or correo.proveedor
    if propio is not None:
        nombre = getattr(propio, "razon_social", None) or propio.nombre
        todos = correos_de(propio.email, propio.email_cc)
        if len(todos) > 1:
            grupos.append((f"De este correo ({nombre})", [(f"Todos los contactos de {nombre}", ", ".join(todos))]
                           + [(d, d) for d in todos]))
    clientes, agentes, proveedores = [], [], []
    for c in Cliente.query.filter_by(activo=True).order_by(Cliente.razon_social):
        for d in correos_de(c.email, c.email_cc):
            clientes.append((f"{c.razon_social}{' – ' + c.contacto_nombre if c.contacto_nombre and d == (c.email or '').lower() else ''} · {d}", d))
    for p in Proveedor.query.filter_by(activo=True).order_by(Proveedor.nombre):
        for d in correos_de(p.email, p.email_cc):
            (agentes if p.es_agente else proveedores).append((f"{p.nombre} · {d}", d))
    equipo = [(f"{u.nombre} · {u.email}", u.email) for u in Usuario.query.filter_by(activo=True).order_by(Usuario.nombre)]
    for titulo, lista in (("Clientes", clientes), ("Agentes internacionales", agentes), ("Proveedores", proveedores),
                          ("Mi equipo", equipo)):
        if lista:
            grupos.append((titulo, lista))
    return grupos


CORREO_RE = r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"


def solo_correos(texto):
    """'Juan Pérez <juan@x.com>; ops@x.com, JUAN@x.com' → 'juan@x.com, ops@x.com' (sin nombres ni repetidos)."""
    import re

    vistos = []
    for d in re.findall(CORREO_RE, texto or ""):
        if d.lower() not in vistos:
            vistos.append(d.lower())
    return ", ".join(vistos)


def _guardar_campos(correo):
    for campo in ("para", "cc", "asunto", "cuerpo"):
        if campo in request.form:
            valor = request.form.get(campo, "").strip()
            setattr(correo, campo, solo_correos(valor) if campo in ("para", "cc") else valor)
    # Lo que está en Para no se repite en CC
    en_para = set(correo.para.split(", ")) if correo.para else set()
    correo.cc = ", ".join(d for d in (correo.cc or "").split(", ") if d and d not in en_para)


def _guardar_en_ficha(correo):
    """Agrega a «Correos en copia» del cliente o proveedor los correos nuevos de este envío."""
    contacto = correo.cliente or correo.proveedor
    if contacto is None:
        return 0
    conocidos = set(solo_correos(f"{contacto.email or ''}, {contacto.email_cc or ''}").split(", ")) - {""}
    nuevos = [d for d in solo_correos(f"{correo.para}, {correo.cc}").split(", ") if d and d not in conocidos]
    if nuevos:
        contacto.email_cc = ", ".join(x for x in [contacto.email_cc.strip(", ") if contacto.email_cc else "", *nuevos] if x)
    return len(nuevos)


def _guardar_archivos(correo):
    """Guarda los archivos subidos; devuelve cuántos se agregaron."""
    carpeta = Path(current_app.config["UPLOAD_DIR"]) / "adjuntos" / str(correo.id)
    total, agregados = correo.tamano_archivos, 0
    for archivo in request.files.getlist("archivos"):
        if not archivo or not archivo.filename:
            continue
        nombre = archivo.filename.replace("/", "_").replace("\\", "_").strip()
        extension = Path(nombre).suffix.lower()
        if extension not in EXTENSIONES:
            flash(f"«{nombre}» no se adjuntó: tipo de archivo no permitido.", "error")
            continue
        contenido = archivo.read()
        if total + len(contenido) > LIMITE_TOTAL:
            flash(f"«{nombre}» no se adjuntó: los adjuntos superarían 15 MB.", "error")
            continue
        carpeta.mkdir(parents=True, exist_ok=True)
        guardado = f"{uuid.uuid4().hex[:10]}_{secure_filename(nombre) or 'archivo' + extension}"
        (carpeta / guardado).write_bytes(contenido)
        db.session.add(ArchivoCorreo(correo=correo, nombre=nombre, archivo=f"adjuntos/{correo.id}/{guardado}",
                                     tipo=archivo.mimetype or mimetypes.guess_type(nombre)[0] or "application/octet-stream",
                                     tamano=len(contenido)))
        total += len(contenido)
        agregados += 1
    return agregados


@bp.route("/<int:ident>", methods=["GET", "POST"])
def editar(ident):
    correo = obtener(Correo, ident)
    if correo.tipo == "estado" and not current_user.ve_finanzas:
        abort(403)
    if correo.estado == "enviado":
        return render_template("correos/ver.html", correo=correo, tipos=TIPOS,
                               firma=servicio_correo.firma(Empresa.actual()))
    if request.method == "POST":
        _guardar_campos(correo)
        agregados = _guardar_archivos(correo)
        guardados = _guardar_en_ficha(correo) if request.form.get("guardar_ficha") == "1" else 0
        db.session.commit()
        if guardados:
            contacto = correo.cliente or correo.proveedor
            nombre = getattr(contacto, "razon_social", None) or contacto.nombre
            flash(f"{guardados} {'correo guardado' if guardados == 1 else 'correos guardados'} en la ficha de {nombre}.", "ok")
        if request.form.get("accion") == "adjuntar":
            if agregados:
                flash(f"{agregados} {'archivo adjuntado' if agregados == 1 else 'archivos adjuntados'}.", "ok")
            return redirect(url_for("correos.editar", ident=correo.id) + "#adjuntos")
        if request.form.get("accion") == "enviar":
            if servicio_correo.enviar(correo):
                destino = "guardado en la bandeja de prueba" if current_app.config["SMTP_MODO"] != "smtp" else "enviado"
                flash(f"Correo {destino} a {correo.para}.", "ok")
                return redirect(url_for("correos.lista", vista="enviados"))
            flash(f"No se pudo enviar: {correo.error}", "error")
        else:
            flash("Borrador guardado.", "ok")
        return redirect(url_for("correos.editar", ident=correo.id))
    return render_template("correos/editar.html", correo=correo, tipos=TIPOS, contactos=_contactos(correo),
                           firma=servicio_correo.firma(Empresa.actual()), idiomas=servicio_correo.IDIOMAS,
                           modo_prueba=current_app.config["SMTP_MODO"] != "smtp")


@bp.route("/<int:ident>/archivos/<int:archivo_id>/quitar", methods=["POST"])
def quitar_archivo(ident, archivo_id):
    correo = obtener(Correo, ident)
    archivo = obtener(ArchivoCorreo, archivo_id)
    if archivo.correo_id != correo.id or correo.estado == "enviado":
        abort(404)
    _guardar_campos(correo)
    db.session.delete(archivo)
    db.session.commit()
    flash(f"Se quitó «{archivo.nombre}».", "ok")
    return redirect(url_for("correos.editar", ident=correo.id) + "#adjuntos")


@bp.route("/<int:ident>/archivos/<int:archivo_id>")
def descargar_archivo(ident, archivo_id):
    archivo = obtener(ArchivoCorreo, archivo_id)
    if archivo.correo_id != ident or not archivo.ruta.exists():
        abort(404)
    return send_file(archivo.ruta, download_name=archivo.nombre, as_attachment=True, mimetype=archivo.tipo)


@bp.route("/<int:ident>/ortografia", methods=["POST"])
def ortografia(ident):
    """Revisa asunto y mensaje (los textos llegan del formulario, sin guardar)."""
    from flask import jsonify

    from ..services import ortografia as corrector

    correo = obtener(Correo, ident)
    idioma = correo.idioma or "es"
    try:
        # El navegador envía los saltos de línea como \r\n; en pantalla son \n (las posiciones deben coincidir)
        texto = {k: request.form.get(k, "").replace("\r\n", "\n") for k in ("asunto", "cuerpo")}
        return jsonify({"ok": True, "asunto": corrector.revisar(texto["asunto"], idioma),
                        "cuerpo": corrector.revisar(texto["cuerpo"], idioma)})
    except corrector.ErrorRevision as exc:
        return jsonify({"ok": False, "error": str(exc)})


@bp.route("/<int:ident>/idioma", methods=["POST"])
def idioma(ident):
    correo = obtener(Correo, ident)
    nuevo = request.form.get("idioma")
    if correo.estado != "enviado" and nuevo in servicio_correo.IDIOMAS:
        for campo in ("para", "cc"):  # conserva los destinatarios que ya se escribieron
            if campo in request.form:
                setattr(correo, campo, request.form.get(campo, "").strip())
        servicio_correo.cambiar_idioma(correo, nuevo)
        flash("Borrador en inglés." if nuevo == "en" else "Borrador en español.", "ok")
    return redirect(url_for("correos.editar", ident=correo.id))


@bp.route("/<int:ident>/eliminar", methods=["POST"])
def eliminar(ident):
    correo = obtener(Correo, ident)
    if correo.estado != "enviado":
        db.session.delete(correo)
        db.session.commit()
        flash("Borrador descartado.", "ok")
    return redirect(url_for("correos.lista"))
