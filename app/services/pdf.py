from pathlib import Path

from flask import current_app, render_template
from weasyprint import HTML

from ..models import Empresa


def logo_uri(empresa):
    if not empresa.logo:
        return None
    ruta = Path(current_app.config["UPLOAD_DIR"]) / empresa.logo
    return ruta.resolve().as_uri() if ruta.exists() else None


def generar(plantilla, **contexto):
    empresa = Empresa.actual()
    html = render_template(plantilla, empresa=empresa, logo=logo_uri(empresa), **contexto)
    return HTML(string=html, base_url=current_app.root_path).write_pdf()


def pdf_cotizacion(cotizacion):
    return generar("pdf/cotizacion.html", c=cotizacion)


def pdf_estado_cuenta(estado):
    return generar("pdf/estado_cuenta.html", e=estado)


def pdf_informe_do(informe):
    from .informe_do import ETIQUETAS

    return generar("pdf/informe_do.html", i=informe, etiquetas=ETIQUETAS)


def pdf_guia(doc):
    """Para enviar por correo: guía aérea en una copia (Original 3) sin reverso; BL completo."""
    if doc.es_aereo:
        from ..routes.guias import COPIAS_AWB, _condiciones

        return generar("pdf/awb.html", d=doc, copias=COPIAS_AWB[:1], reverso=False, condiciones=_condiciones())
    return generar("pdf/bl.html", d=doc)


def pdf_anticipo(anticipo):
    return generar("pdf/anticipo.html", a=anticipo)
