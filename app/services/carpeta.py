"""Carpeta digital del DO: descarga en ZIP (una o varias) y archivo en el PC para liberar espacio."""
import re
import tempfile
import zipfile
from datetime import datetime

from .. import db
from ..models import Correo
from . import pdf


def _limpio(nombre):
    return re.sub(r'[\\/:*?"<>|]+', " ", nombre or "").strip() or "archivo"


def _correos_del_do(do):
    """Correos enviados de la cotización, solicitudes de fondos y guías del DO (por sus adjuntos)."""
    llaves = []
    if do.cotizacion:
        llaves.append(("cotizacion", do.cotizacion.id))
    llaves += [("anticipo", a.id) for a in do.anticipos]
    llaves += [("guia", g.id) for g in do.documentos]
    correos = []
    for tipo, ident in llaves:
        correos += Correo.query.filter_by(adjunto_tipo=tipo, adjunto_id=ident).all()
    return correos


def agregar_do(zipf, do, base=""):
    """Escribe en el ZIP la carpeta completa del DO. Devuelve cuántos archivos agregó."""
    raiz = f"{base}{_limpio(do.carpeta)}/"
    n = 0
    usados = set()

    def escribir(ruta, contenido=None, desde=None):
        nonlocal n
        ruta_final, i = ruta, 2
        while ruta_final in usados:  # nombres repetidos: "factura (2).pdf"
            punto = ruta.rfind(".")
            ruta_final = f"{ruta[:punto]} ({i}){ruta[punto:]}" if punto > ruta.rfind("/") else f"{ruta} ({i})"
            i += 1
        usados.add(ruta_final)
        if desde is not None:
            zipf.write(desde, ruta_final)
        else:
            zipf.writestr(ruta_final, contenido)
        n += 1

    for a in do.archivos:
        if a.en_servidor:
            escribir(f"{raiz}{_limpio(a.categoria)}/{_limpio(a.nombre)}", desde=a.ruta)
    if do.cotizacion:
        escribir(f"{raiz}Cotización/{do.cotizacion.numero}.pdf", pdf.pdf_cotizacion(do.cotizacion))
    for a in do.anticipos:
        escribir(f"{raiz}Solicitudes de fondos/{a.numero}.pdf", pdf.pdf_anticipo(a))
    for g in do.documentos:
        escribir(f"{raiz}Guías y BL/{g.sigla} {_limpio(g.numero)}.pdf", pdf.pdf_guia(g))
        if g.master and g.master.es_master:
            escribir(f"{raiz}Guías y BL/Manifiesto {_limpio(g.master.numero)}.pdf",
                     pdf.generar("pdf/manifiesto.html", d=g.master))
    for c in _correos_del_do(do):
        for adj in c.archivos:
            if adj.ruta.exists():
                escribir(f"{raiz}Adjuntos de correos/{_limpio(adj.nombre)}", desde=adj.ruta)
    # Resumen legible del proceso
    lineas = [f"{do.numero} – {do.cliente.razon_social}", f"Apertura: {do.fecha_apertura:%d/%m/%Y}",
              f"Operación: {do.tipo_operacion} {do.modalidad or ''}".strip(), f"Ruta: {do.ruta or '—'}",
              f"BL / guía: {do.doc_transporte or '—'}", f"Estado: {do.estado}",
              f"Descargado: {datetime.now():%d/%m/%Y %H:%M}", "", "Documentos:"]
    lineas += [f"- [{a.categoria}] {a.nombre}{'' if a.en_servidor else ' (ya archivado en el PC)'}" for a in do.archivos]
    escribir(f"{raiz}Resumen {_limpio(do.numero)}.txt", "\r\n".join(lineas).encode("utf-8"))
    return n


def zip_de(operaciones, nombre_base=""):
    """ZIP en un archivo temporal (no se carga todo en memoria)."""
    tmp = tempfile.TemporaryFile()
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zipf:
        for do in operaciones:
            agregar_do(zipf, do, nombre_base)
    tmp.seek(0)
    return tmp


def archivar(do):
    """Borra del servidor los documentos subidos (se conserva la lista). Devuelve bytes liberados."""
    liberado = 0
    for a in do.archivos:
        if a.en_servidor:
            liberado += a.tamano or 0
            try:
                a.ruta.unlink(missing_ok=True)
            except OSError:
                pass
        a.archivo = ""
    do.archivado_en = datetime.now()
    db.session.commit()
    return liberado
