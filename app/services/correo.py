"""Borradores y envío de correos. Nada se envía sin una acción explícita (salvo el
envío automático de cumpleaños, que viene desactivado por defecto)."""
import smtplib
import ssl
from collections import defaultdict
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

from flask import current_app, render_template

from .. import db
from ..filtros import fecha_larga, moneda
from ..models import Correo, Empresa, saludo_contacto
from . import pdf


class ErrorEnvio(Exception):
    pass


def _rellenar(texto, **datos):
    return (texto or "").format_map(defaultdict(str, datos))


def firma(empresa):
    if empresa.firma_correo:
        return empresa.firma_correo
    from flask_login import current_user
    autenticado = getattr(current_user, "is_authenticated", False)
    nombre = current_user.nombre if autenticado else ""
    cargo = current_user.cargo if autenticado else ""
    telefono = (current_user.telefono if autenticado else "") or empresa.telefono
    lineas = [nombre, cargo, empresa.nombre, telefono, empresa.email, empresa.web]
    return "\n".join(l for l in lineas if l)


IDIOMAS = {"es": "Español", "en": "English"}
_MESES_EN = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
             "November", "December"]
_OPERACION_EN = {"Importación": "import", "Exportación": "export", "Zona Franca": "free trade zone", "OTM": "OTM",
                 "DTA": "DTA", "Proceso de aduana": "customs", "Etiquetado": "labeling", "Nacional": "domestic"}
_MODALIDAD_EN = {"Marítimo": "ocean", "Aéreo": "air", "Terrestre": "land", "Multimodal": "multimodal", "Solo servicio (sin transporte)": "service-only"}


def _moneda_en(valor, codigo):
    simbolo = moneda(0, codigo).split()[0]
    return f"{simbolo} {(valor or 0):,.{0 if codigo == 'COP' else 2}f}"


def _fecha_en(valor):
    return f"{_MESES_EN[valor.month - 1]} {valor.day}, {valor.year}" if valor else "—"


def _resumen_en(cot):
    partes = [_MODALIDAD_EN.get(cot.modalidad, (cot.modalidad or "").lower()),
              _OPERACION_EN.get(cot.tipo_operacion, (cot.tipo_operacion or "").lower())]
    partes = [p for p in partes if p]
    ruta = cot.ruta or (f"{cot.origen} – {cot.destino}" if cot.origen and cot.destino else "")
    if not partes and not ruta:
        return "the requested services"
    return "the " + " ".join(partes + ["shipment"] + ([ruta] if ruta else []))


def _saludo(contacto, idioma):
    return saludo_contacto(contacto, idioma)


def _primer_nombre(texto):
    return texto.split()[0].capitalize() if (texto or "").strip() else ""


def idioma_preferido(contacto):
    """Último idioma usado con el cliente o proveedor; los agentes internacionales arrancan en inglés."""
    if contacto is None:
        return "es"
    if getattr(contacto, "idioma", "") in IDIOMAS:
        return contacto.idioma
    return "en" if getattr(contacto, "es_agente", False) else "es"


def _textos_cotizacion(cot, idioma):
    empresa = Empresa.actual()
    if idioma == "en":
        if cot.revision:
            asunto = f"Quotation {cot.numero_base} – Revision {cot.revision} – {empresa.nombre}"
            intro = (f"We are pleased to send you revision {cot.revision} of quotation {cot.numero_base} "
                     f"({cot.numero}), including the requested adjustments, for ")
        else:
            asunto = f"Quotation {cot.numero} – {empresa.nombre}"
            intro = f"We are pleased to send you quotation {cot.numero} for "
        cuerpo = (f"{_saludo(cot.cliente, 'en')}\n\n{intro}{_resumen_en(cot)}, for a total amount of "
                  f"{_moneda_en(cot.total, cot.moneda)}.\n\n"
                  f"This offer is valid for {cot.validez_dias} days (until {_fecha_en(cot.vence)}). "
                  "Please do not hesitate to contact us with any comments or adjustments you may need.\n\n"
                  "Best regards,")
        return asunto, cuerpo
    if cot.revision:
        asunto = f"Cotización {cot.numero_base} – Revisión {cot.revision} – {empresa.nombre}"
        intro = (f"Reciba un cordial saludo. Adjuntamos la revisión {cot.revision} de la cotización {cot.numero_base} "
                 f"({cot.numero}), con los ajustes solicitados, correspondiente a ")
    else:
        asunto = f"Cotización {cot.numero} – {empresa.nombre}"
        intro = f"Reciba un cordial saludo. Adjuntamos la cotización {cot.numero} correspondiente a "
    cuerpo = (
        f"{_saludo(cot.cliente, 'es')}\n\n"
        f"{intro}"
        f"{cot.resumen}, por un valor total de {moneda(cot.total, cot.moneda)}.\n\n"
        f"La oferta tiene una vigencia de {cot.validez_dias} días (hasta el {fecha_larga(cot.vence)}). "
        "Quedamos atentos a sus comentarios o a cualquier ajuste que requiera.\n\n"
        "Cordial saludo,"
    )
    return asunto, cuerpo


def _textos_anticipo(ant, idioma):
    empresa = Empresa.actual()
    do = f", D.O. {ant.do_numero}" if ant.do_numero else ""
    pie = f"\n\n{empresa.pie_anticipo}" if empresa.pie_anticipo else ""
    if idioma == "en":
        referencia = f" (quotation {ant.cotizacion.numero})" if ant.cotizacion else ""
        limite = f", preferably before {_fecha_en(ant.fecha_limite)}" if ant.fecha_limite else ""
        banco = f"\n\nPayment can be made to:\n{empresa.datos_bancarios}" if empresa.datos_bancarios else ""
        asunto = f"Funds request {ant.numero}{do} – {empresa.nombre}"
        cuerpo = (f"{_saludo(ant.cliente, 'en')}\n\nIn order to proceed with the operation{referencia}{do}, please find "
                  f"attached funds request {ant.numero} for {_moneda_en(ant.total, ant.moneda or 'COP')}{limite}.{banco}{pie}\n\n"
                  "Kindly send us the proof of payment by replying to this email.\n\nBest regards,")
        return asunto, cuerpo
    referencia = f" (cotización {ant.cotizacion.numero})" if ant.cotizacion else ""
    limite = f", preferiblemente antes del {fecha_larga(ant.fecha_limite)}" if ant.fecha_limite else ""
    banco = f"\n\nPuede realizar la consignación a:\n{empresa.datos_bancarios}" if empresa.datos_bancarios else ""
    asunto = f"Solicitud de fondos {ant.numero}{do} – {empresa.nombre}"
    cuerpo = (
        f"{_saludo(ant.cliente, 'es')}\n\n"
        f"Reciba un cordial saludo. Para dar continuidad a la operación{referencia}{do}, adjuntamos la "
        f"solicitud de fondos {ant.numero} por valor de {moneda(ant.total, ant.moneda or 'COP')}{limite}.{banco}{pie}\n\n"
        "Le agradecemos enviarnos el soporte de pago respondiendo a este correo.\n\n"
        "Cordial saludo,"
    )
    return asunto, cuerpo


def _textos_cumpleanos(cliente, idioma):
    from ..models import CUMPLE_ASUNTO_EN, CUMPLE_MENSAJE_EN

    empresa = Empresa.actual()
    nombre = cliente.nombre_saludo
    if idioma == "en":  # 'Dear Mr. Abrahan,' → 'Mr. Abrahan'
        nombre = saludo_contacto(cliente, "en").removeprefix("Dear ").removesuffix(",").removesuffix(" team")
    datos = {"nombre": nombre, "empresa": empresa.nombre, "cliente": cliente.razon_social}
    if idioma == "en":
        return _rellenar(CUMPLE_ASUNTO_EN, **datos), _rellenar(CUMPLE_MENSAJE_EN, **datos)
    return _rellenar(empresa.cumple_asunto, **datos), _rellenar(empresa.cumple_mensaje, **datos)


def _textos_libre(contacto, idioma, asunto=""):
    cierre = "Best regards," if idioma == "en" else "Cordial saludo,"
    return asunto, f"{_saludo(contacto, idioma)}\n\n\n\n{cierre}"


def _textos_solicitud(proveedor, cot, idioma):
    empresa = Empresa.actual()
    datos = []
    if cot:
        etiquetas_en = {"Origen": "Origin", "Destino": "Destination", "Modalidad": "Mode", "Incoterm": "Incoterm",
                        "Tipo de carga": "Cargo type", "Contenedor": "Equipment", "Peso / Volumen": "Weight / Volume",
                        "Piezas": "Pieces", "Mercancía": "Commodity", "Dimensiones": "Dimensions", "Ruta": "Routing",
                        "Puerto de origen": "Port of loading (POL)", "Puerto de destino": "Port of discharge (POD)",
                        "Aeropuerto de origen": "Airport of departure", "Aeropuerto de destino": "Airport of destination",
                        "Puerto / aeropuerto de origen": "Port / airport of loading",
                        "Puerto / aeropuerto de destino": "Port / airport of discharge"}
        omitir = {"Naviera / Aerolínea", "Tiempo tránsito", "Días libres origen", "Días libres destino"}
        for k, v in cot.datos_servicio:
            if k not in omitir:
                datos.append(f"- {etiquetas_en.get(k, k) if idioma == 'en' else k}: {v}")
        if cot.tipo_operacion:
            if idioma == "en":
                datos.insert(0, f"- Operation: {_OPERACION_EN.get(cot.tipo_operacion, cot.tipo_operacion)}")
            else:
                datos.insert(0, f"- Operación: {cot.tipo_operacion}")
    if idioma == "en":
        bloque = ("\n".join(datos) + "\n\n") if datos else (
            "- Origin:\n- Destination:\n- Port / airport of loading:\n- Port / airport of discharge:\n"
            "- Commodity:\n- Weight / volume:\n- Incoterm:\n\n")
        asunto = "Rate request" + (f" – {cot.origen} to {cot.destino}" if cot and cot.origen and cot.destino else "") + f" – {empresa.nombre}"
        cuerpo = (f"{_saludo(proveedor, 'en')}\n\nGood day. We kindly request your best rates for the following shipment:\n\n"
                  f"{bloque}Please include validity, transit time, free days and any local charges.\n\n"
                  "Thank you in advance for your prompt reply.\n\nBest regards,")
        return asunto, cuerpo
    bloque = ("\n".join(datos) + "\n\n") if datos else (
        "- Origen:\n- Destino:\n- Puerto / aeropuerto de origen:\n- Puerto / aeropuerto de destino:\n"
        "- Mercancía:\n- Peso / volumen:\n- Incoterm:\n\n")
    asunto = "Solicitud de tarifa" + (f" – {cot.origen} → {cot.destino}" if cot and cot.origen and cot.destino else "") + f" – {empresa.nombre}"
    cuerpo = (f"{_saludo(proveedor, 'es')}\n\nReciba un cordial saludo. Le agradecemos cotizarnos la siguiente operación:\n\n"
              f"{bloque}Por favor indíquenos vigencia, tiempo de tránsito, días libres y gastos adicionales si aplican.\n\n"
              "Quedamos atentos.\n\nCordial saludo,")
    return asunto, cuerpo


def _textos_guia(doc, contacto, idioma):
    """Envío de la guía aérea o del BL (PDF adjunto) al cliente o al agente."""
    empresa = Empresa.actual()
    do = f" – DO {doc.do.numero}" if doc.do else ""
    ruta = " – ".join(x for x in (doc.origen_codigo or doc.origen, doc.destino_codigo or doc.destino) if x)
    if doc.es_aereo:
        nombre_en, nombre_es = f"air waybill {doc.sigla} {doc.numero}", f"la guía aérea {doc.sigla} {doc.numero}"
        transporte_en = f"Flight: {doc.vuelo}\n" if doc.vuelo else ""
        transporte_es = f"Vuelo: {doc.vuelo}\n" if doc.vuelo else ""
    else:
        nombre_en, nombre_es = f"bill of lading {doc.sigla} {doc.numero}", f"el BL {doc.sigla} {doc.numero}"
        transporte_en = f"Vessel / voyage: {doc.vuelo}\n" if doc.vuelo else ""
        transporte_es = f"Buque / viaje: {doc.vuelo}\n" if doc.vuelo else ""
    carga = f"{doc.total_piezas or 0} pcs / {doc.total_peso or 0:,.2f} kg"
    if idioma == "en":
        asunto = f"{doc.sigla} {doc.numero}{' · ' + ruta if ruta else ''}{do} – {empresa.nombre}"
        cuerpo = (f"{_saludo(contacto, 'en')}\n\nPlease find attached the {nombre_en}"
                  f"{' (' + ruta + ')' if ruta else ''}.\n\n"
                  f"Carrier: {doc.transportista or '-'}\n{transporte_en}Cargo: {carga}\n\n"
                  "Please let us know if you need any further information.\n\nBest regards,")
        return asunto, cuerpo
    asunto = f"{doc.sigla} {doc.numero}{' · ' + ruta if ruta else ''}{do} – {empresa.nombre}"
    cuerpo = (f"{_saludo(contacto, 'es')}\n\nReciba un cordial saludo. Adjuntamos {nombre_es}"
              f"{' (' + ruta + ')' if ruta else ''}.\n\n"
              f"Transportista: {doc.transportista or '-'}\n{transporte_es}Carga: {carga.replace('pcs', 'piezas')}\n\n"
              "Quedamos atentos a cualquier inquietud.\n\nCordial saludo,")
    return asunto, cuerpo


def _textos_seguimiento(do, idioma):
    """Correo de estado de la carga: etapas cumplidas y pendientes del DO."""
    empresa = Empresa.actual()
    en = idioma == "en"
    lineas = []
    for _, es_txt, en_txt, hito in do.etapas():
        nombre = en_txt if en else es_txt
        if hito and hito.fecha:
            fecha = _fecha_en(hito.fecha) if en else fecha_larga(hito.fecha)
            lineas.append(f"✔ {nombre}: {fecha}" + (f" ({hito.nota})" if hito.nota else ""))
        elif hito and hito.nota:
            lineas.append(f"○ {nombre}: {hito.nota}")
        else:
            lineas.append(f"○ {nombre}: {'pending' if en else 'pendiente'}")
    datos = [x for x in (do.ruta, f"{'B/L / AWB' if en else 'BL / guía'}: {do.doc_transporte}" if do.doc_transporte else "",
                         (f"Containers: {do.contenedores}" if en else f"Contenedores: {do.contenedores}") if do.contenedores else "") if x]
    eta = ""
    if do.eta and not do.hito_hecho("arribo"):
        eta = (f"\nEstimated arrival (ETA): {_fecha_en(do.eta)}" if en else f"\nFecha estimada de arribo (ETA): {fecha_larga(do.eta)}")
    ref = f" – {do.referencia_cliente}" if do.referencia_cliente else ""
    if en:
        asunto = f"Shipment status {do.numero}{ref} – {empresa.nombre}"
        cuerpo = (f"{_saludo(do.cliente, 'en')}\n\nPlease find below the status of your shipment {do.numero}"
                  f"{' (' + ' · '.join(datos) + ')' if datos else ''}:\n\n" + "\n".join(lineas) + f"\n{eta}\n\n"
                  "We will keep you informed. Please let us know if you have any questions.\n\nBest regards,")
    else:
        asunto = f"Estado de su carga {do.numero}{ref} – {empresa.nombre}"
        cuerpo = (f"{_saludo(do.cliente, 'es')}\n\nReciba un cordial saludo. Le compartimos el estado de su operación {do.numero}"
                  f"{' (' + ' · '.join(datos) + ')' if datos else ''}:\n\n" + "\n".join(lineas) + f"\n{eta}\n\n"
                  "Le mantendremos informado. Quedamos atentos a cualquier inquietud.\n\nCordial saludo,")
    return asunto, cuerpo.replace("\n\n\n\n", "\n\n").replace("\n\n\n", "\n\n")


def borrador_seguimiento(do):
    idioma = idioma_preferido(do.cliente)
    asunto, cuerpo = _textos_seguimiento(do, idioma)
    correo = _crear(do.cliente, "seguimiento", asunto, cuerpo, idioma=idioma)
    correo.ref_id = do.id
    db.session.commit()
    return correo


def borrador_guia(doc, cliente=None, proveedor=None):
    contacto = cliente or proveedor
    idioma = idioma_preferido(contacto)
    asunto, cuerpo = _textos_guia(doc, contacto, idioma)
    correo = Correo(cliente=cliente, proveedor=proveedor, tipo="guia", idioma=idioma,
                    para=(contacto.email or "") if contacto else "", cc=(contacto.email_cc or "") if contacto else "",
                    asunto=asunto, cuerpo=cuerpo, adjunto_tipo="guia", adjunto_id=doc.id)
    db.session.add(correo)
    db.session.commit()
    if doc.es_master and doc.hijas_activas:  # el consolidado va con su manifiesto
        import uuid

        from ..models import ArchivoCorreo

        contenido = pdf.generar("pdf/manifiesto.html", d=doc)
        carpeta = Path(current_app.config["UPLOAD_DIR"]) / "adjuntos" / str(correo.id)
        carpeta.mkdir(parents=True, exist_ok=True)
        guardado = f"{uuid.uuid4().hex[:10]}_manifiesto.pdf"
        (carpeta / guardado).write_bytes(contenido)
        db.session.add(ArchivoCorreo(correo=correo, nombre=f"Manifiesto {doc.numero}.pdf",
                                     archivo=f"adjuntos/{correo.id}/{guardado}", tipo="application/pdf",
                                     tamano=len(contenido)))
        db.session.commit()
    return correo


def _textos_estado(estado, idioma):
    empresa = Empresa.actual()
    en = idioma == "en"
    escribir = _moneda_en if en else moneda
    saldo = ", ".join(escribir(v, m) for m, v in estado.saldos.items())
    vencido = ", ".join(escribir(v, m) for m, v in estado.vencidos.items())
    if en:
        detalle = f"The outstanding balance is {saldo}." if saldo else "There are no outstanding invoices."
        detalle += f" Of this amount, {vencido} is overdue." if vencido else ""
        return (f"Statement of account – {empresa.nombre}",
                f"{_saludo(estado.cliente, 'en')}\n\nPlease find attached your statement of account. {detalle}\n\n"
                "If you have already made a payment that is not reflected, kindly send us the proof.\n\nBest regards,")
    detalle = f"El saldo pendiente es de {saldo}." if saldo else "A la fecha no hay facturas pendientes."
    detalle += f" De ese valor, {vencido} está vencido." if vencido else ""
    return (f"Estado de cuenta – {empresa.nombre}",
            f"{_saludo(estado.cliente, 'es')}\n\nReciba un cordial saludo. Adjuntamos su estado de cuenta. {detalle}\n\n"
            "Si ya realizó algún pago que no aparece reflejado, le agradecemos enviarnos el soporte.\n\nCordial saludo,")


def borrador_estado_cuenta(estado):
    idioma = idioma_preferido(estado.cliente)
    asunto, cuerpo = _textos_estado(estado, idioma)
    return _crear(estado.cliente, "estado", asunto, cuerpo, "estado", estado.cliente.id, idioma)


def textos(correo, idioma):
    """Asunto y mensaje del borrador en el idioma pedido (para cambiar de idioma sin rehacerlo)."""
    from ..models import Cotizacion

    if correo.tipo == "cotizacion" and correo.adjunto:
        return _textos_cotizacion(correo.adjunto, idioma)
    if correo.tipo == "anticipo" and correo.adjunto:
        return _textos_anticipo(correo.adjunto, idioma)
    if correo.tipo == "seguimiento" and correo.ref_id:
        from ..models import Operacion

        do = db.session.get(Operacion, correo.ref_id)
        if do:
            return _textos_seguimiento(do, idioma)
    if correo.tipo == "estado" and correo.adjunto:
        return _textos_estado(correo.adjunto, idioma)
    if correo.tipo == "guia" and correo.adjunto:
        return _textos_guia(correo.adjunto, correo.cliente or correo.proveedor, idioma)
    if correo.tipo == "cumpleanos" and correo.cliente:
        return _textos_cumpleanos(correo.cliente, idioma)
    if correo.tipo == "proveedor" and correo.proveedor and correo.plantilla == "solicitud":
        cot = db.session.get(Cotizacion, correo.ref_id) if correo.ref_id else None
        return _textos_solicitud(correo.proveedor, cot, idioma)
    if correo.proveedor:
        return _textos_libre(correo.proveedor, idioma, correo.asunto)
    return _textos_libre(correo.cliente, idioma, correo.asunto)


def cambiar_idioma(correo, idioma):
    correo.idioma = idioma
    correo.asunto, correo.cuerpo = textos(correo, idioma)
    contacto = correo.cliente or correo.proveedor
    if contacto is not None:
        contacto.idioma = idioma  # se recuerda para el próximo correo
    db.session.commit()


def firma_imagen(usuario=None):
    """(ruta, subtipo) de la imagen de firma de quien envía, o None."""
    from flask_login import current_user

    usuario = usuario or (current_user if getattr(current_user, "is_authenticated", False) else None)
    if usuario is None or not usuario.firma_imagen:
        return None
    ruta = Path(current_app.config["UPLOAD_DIR"]) / "firmas" / usuario.firma_imagen
    if not ruta.exists():
        return None
    return ruta, "png" if ruta.suffix.lower() == ".png" else "jpeg"


def borrador_cotizacion(cot):
    idioma = idioma_preferido(cot.cliente)
    asunto, cuerpo = _textos_cotizacion(cot, idioma)
    return _crear(cot.cliente, "cotizacion", asunto, cuerpo, "cotizacion", cot.id, idioma)


def borrador_anticipo(ant):
    idioma = idioma_preferido(ant.cliente)
    asunto, cuerpo = _textos_anticipo(ant, idioma)
    return _crear(ant.cliente, "anticipo", asunto, cuerpo, "anticipo", ant.id, idioma)


def borrador_cumpleanos(cliente):
    idioma = idioma_preferido(cliente)
    asunto, cuerpo = _textos_cumpleanos(cliente, idioma)
    return _crear(cliente, "cumpleanos", asunto, cuerpo, idioma=idioma)


def borrador_libre_proveedor(proveedor):
    idioma = idioma_preferido(proveedor)
    asunto, cuerpo = _textos_libre(proveedor, idioma)
    correo = Correo(proveedor=proveedor, tipo="proveedor", plantilla="libre", idioma=idioma,
                    para=proveedor.email or "", cc=proveedor.email_cc or "", asunto=asunto, cuerpo=cuerpo)
    db.session.add(correo)
    db.session.commit()
    return correo


def borrador_libre(cliente):
    idioma = idioma_preferido(cliente)
    asunto, cuerpo = _textos_libre(cliente, idioma)
    return _crear(cliente, "libre", asunto, cuerpo, idioma=idioma)


def borrador_solicitud_tarifa(proveedor, cot=None, idioma="es"):
    """Pide tarifa a un proveedor o agente, con los datos de la operación si hay cotización."""
    asunto, cuerpo = _textos_solicitud(proveedor, cot, idioma)
    proveedor.idioma = idioma
    correo = Correo(proveedor=proveedor, tipo="proveedor", plantilla="solicitud", ref_id=cot.id if cot else None,
                    idioma=idioma, para=proveedor.email or "", cc=proveedor.email_cc or "",
                    asunto=asunto, cuerpo=cuerpo)
    db.session.add(correo)
    db.session.commit()
    return correo


def _crear(cliente, tipo, asunto, cuerpo, adjunto_tipo=None, adjunto_id=None, idioma="es"):
    correo = Correo(
        cliente=cliente, tipo=tipo, idioma=idioma, para=cliente.email or "", cc=cliente.email_cc or "",
        asunto=asunto, cuerpo=cuerpo, adjunto_tipo=adjunto_tipo, adjunto_id=adjunto_id,
    )
    db.session.add(correo)
    db.session.commit()
    return correo


def _lista(texto):
    import re

    return [d for d in re.split(r"[,;\s]+", texto or "") if d]


def adjunto_pdf(correo):
    doc = correo.adjunto
    if doc is None:
        return None
    if correo.adjunto_tipo == "guia":
        contenido = pdf.pdf_guia(doc)
    elif correo.adjunto_tipo == "estado":
        contenido = pdf.pdf_estado_cuenta(doc)
    else:
        contenido = pdf.pdf_cotizacion(doc) if correo.adjunto_tipo == "cotizacion" else pdf.pdf_anticipo(doc)
    return correo.adjunto_nombre, contenido


def _responder_a(empresa, remitente):
    """Las respuestas del cliente le llegan al ejecutivo que envió el correo
    (o al correo general de la empresa si el envío fue automático)."""
    from flask_login import current_user

    if getattr(current_user, "is_authenticated", False) and current_user.email:
        return formataddr((current_user.nombre, current_user.email))
    if empresa.email and empresa.email.lower() != remitente.lower():
        return formataddr((empresa.nombre, empresa.email))
    return None


def construir_mensaje(correo):
    cfg = current_app.config
    empresa = Empresa.actual()
    remitente = cfg["SMTP_REMITENTE"] or empresa.email
    if not remitente:
        raise ErrorEnvio("Falta el correo remitente. Configúralo en el archivo .env (SMTP_REMITENTE).")
    destinatarios = _lista(correo.para)
    if not destinatarios:
        raise ErrorEnvio("El correo no tiene destinatario.")
    if not correo.asunto.strip():
        raise ErrorEnvio("El correo no tiene asunto.")

    msg = EmailMessage()
    msg["From"] = formataddr((empresa.nombre, remitente))
    msg["To"] = ", ".join(destinatarios)
    if _lista(correo.cc):
        msg["Cc"] = ", ".join(_lista(correo.cc))
    msg["Subject"] = correo.asunto
    msg["Message-ID"] = make_msgid(domain=remitente.split("@")[-1])
    responder = _responder_a(empresa, remitente)
    if responder:
        msg["Reply-To"] = responder

    texto_firma = firma(empresa)
    msg.set_content(f"{correo.cuerpo}\n\n{texto_firma}")
    imagen = firma_imagen()
    cid = make_msgid(domain=remitente.split("@")[-1]) if imagen else None
    msg.add_alternative(
        render_template("email/correo.html", correo=correo, empresa=empresa, firma=texto_firma,
                        firma_cid=cid[1:-1] if cid else None), subtype="html"
    )
    if imagen:  # la imagen va dentro del correo (no como adjunto)
        ruta, subtipo = imagen
        msg.get_payload()[1].add_related(ruta.read_bytes(), maintype="image", subtype=subtipo, cid=cid)
    import mimetypes

    for archivo in correo.archivos:
        if archivo.ruta.exists():
            principal, _, secundario = (archivo.tipo or mimetypes.guess_type(archivo.nombre)[0]
                                        or "application/octet-stream").partition("/")
            msg.add_attachment(archivo.ruta.read_bytes(), maintype=principal, subtype=secundario or "octet-stream",
                               filename=archivo.nombre)
    adjunto = adjunto_pdf(correo)
    if adjunto:
        nombre, contenido = adjunto
        msg.add_attachment(contenido, maintype="application", subtype="pdf", filename=nombre)
    return msg


def enviar(correo):
    """Envía un correo ya revisado. Devuelve True si salió; guarda el error si falla."""
    cfg = current_app.config
    try:
        msg = construir_mensaje(correo)
        copia_oculta = _lista(cfg["SMTP_COPIA_OCULTA"])
        if cfg["SMTP_MODO"] == "smtp":
            if not cfg["SMTP_HOST"]:
                raise ErrorEnvio("El servidor SMTP no está configurado (archivo .env).")
            _enviar_smtp(msg, copia_oculta)
        else:
            bandeja = Path(cfg["BANDEJA_PRUEBA"])
            bandeja.mkdir(parents=True, exist_ok=True)
            (bandeja / f"{datetime.now():%Y%m%d-%H%M%S}-{correo.id}.eml").write_bytes(bytes(msg))
    except (ErrorEnvio, smtplib.SMTPException, OSError) as exc:
        correo.estado = "error"
        correo.error = str(exc)
        db.session.commit()
        return False

    correo.estado = "enviado"
    correo.error = ""
    correo.enviado_en = datetime.now()
    _actualizar_documento(correo)
    db.session.commit()
    return True


def _enviar_smtp(msg, copia_oculta):
    cfg = current_app.config
    contexto = ssl.create_default_context()
    if cfg["SMTP_SEGURIDAD"] == "ssl":
        servidor = smtplib.SMTP_SSL(cfg["SMTP_HOST"], cfg["SMTP_PORT"], context=contexto, timeout=30)
    else:
        servidor = smtplib.SMTP(cfg["SMTP_HOST"], cfg["SMTP_PORT"], timeout=30)
    with servidor:
        if cfg["SMTP_SEGURIDAD"] == "tls":
            servidor.starttls(context=contexto)
        if cfg["SMTP_USUARIO"]:
            servidor.login(cfg["SMTP_USUARIO"], cfg["SMTP_CLAVE"])
        destinos = _lista(msg["To"]) + _lista(msg.get("Cc", "")) + copia_oculta
        servidor.send_message(msg, to_addrs=destinos)


def _actualizar_documento(correo):
    doc = correo.adjunto
    if correo.adjunto_tipo == "cotizacion" and doc and doc.estado == "borrador":
        doc.estado = "enviada"
    if correo.adjunto_tipo == "guia" and doc and doc.estado == "borrador":
        doc.estado = "emitido"
    if correo.adjunto_tipo == "anticipo" and doc and doc.estado == "pendiente":
        doc.estado = "enviada"
