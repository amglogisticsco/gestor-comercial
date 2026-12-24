from datetime import date

from flask import Blueprint, render_template

from flask import current_app
from flask_login import current_user
from ..filtros import moneda as fmt
from ..models import CuentaCartera, DocumentoCliente, documentos_vigentes, tarifas_por_renovar, espacio_usado, Anticipo, Correo, Cotizacion, Operacion

DIAS_SIN_RESPUESTA = 3  # cotización enviada sin respuesta
DIAS_VENCE = 3  # facturas y gastos próximos a vencer
AVISO_DISCO = 70  # % de disco usado a partir del cual se avisa
MAX_TARIFAS = 5  # el resto se resume en una línea
DIAS_ETA = 3  # carga que llega pronto


def _dias(n):
    return "1 día" if n == 1 else f"{n} días"


def recordatorios(hoy):
    """Avisos del panel: lo que necesita seguimiento hoy."""
    avisos = []
    for c in Cotizacion.query.filter_by(estado="enviada").all():
        envio = Correo.query.filter_by(adjunto_tipo="cotizacion", adjunto_id=c.id, estado="enviado") \
            .order_by(Correo.enviado_en.desc()).first()
        desde = envio.enviado_en.date() if envio and envio.enviado_en else c.fecha
        dias = (hoy - desde).days
        if dias >= DIAS_SIN_RESPUESTA:
            avisos.append({"nivel": "alerta" if c.vence >= hoy else "error", "orden": 2,
                           "texto": f"{c.numero} · {c.cliente.razon_social}",
                           "detalle": f"Enviada hace {_dias(dias)} sin respuesta" + ("" if c.vence >= hoy else " · ya venció"),
                           "url": ("cotizaciones.ver", c.id), "accion": "Hacer seguimiento"})
    for a in Anticipo.query.filter(Anticipo.estado.in_(["pendiente", "enviada"])).all():
        if a.vencido:
            avisos.append({"nivel": "error", "orden": 1, "texto": f"{a.numero} · {a.cliente.razon_social}",
                           "detalle": f"Solicitud de fondos vencida hace {_dias((hoy - a.fecha_limite).days)}",
                           "url": ("anticipos.ver", a.id), "accion": "Ver"})
    for o in Operacion.query.filter(Operacion.estado.in_(["abierto", "en_proceso"]), Operacion.eta.isnot(None)).all():
        dias = (o.eta - hoy).days
        if dias <= DIAS_ETA and not o.hito_hecho("arribo"):
            texto = "llega hoy" if dias == 0 else (f"llega en {_dias(dias)}" if dias > 0 else f"ETA vencida hace {_dias(-dias)}")
            avisos.append({"nivel": "info" if dias >= 0 else "alerta", "orden": 3, "texto": f"{o.numero} · {o.cliente.razon_social}",
                           "detalle": f"Carga {texto} ({o.eta:%d/%m})", "url": ("operaciones.ver", o.id), "accion": "Ver DO"})
    if current_user.ve_finanzas:
        for c in CuentaCartera.query.all():
            if c.saldo <= 0 or not c.vence or (c.vence - hoy).days > DIAS_VENCE:
                continue
            dias = (c.vence - hoy).days
            que = "Cobrar" if c.tipo == "cobrar" else "Pagar"
            cuando = "vence hoy" if dias == 0 else (f"vence en {_dias(dias)}" if dias > 0 else f"vencida hace {_dias(-dias)}")
            avisos.append({"nivel": "error" if dias < 0 else "alerta", "orden": 1 if dias < 0 else 2,
                           "texto": f"{que}: {c.tercero}", "detalle": f"{fmt(c.saldo, c.moneda)} · {cuando}",
                           "url": ("cartera.ver_cuenta", c.id), "accion": "Ver"})
    for d in documentos_vigentes(DocumentoCliente.query.all()):
        if d.estado == "vigente" or not d.cliente.activo:
            continue
        cuando = "vence hoy" if d.dias == 0 else (f"vence en {_dias(d.dias)}" if d.dias > 0 else f"venció hace {_dias(-d.dias)}")
        avisos.append({"nivel": "error" if d.dias < 0 else "alerta", "orden": 2,
                       "texto": f"{d.categoria} · {d.cliente.razon_social}", "detalle": f"El documento {cuando}",
                       "url": ("clientes.ver", d.cliente_id), "accion": "Renovar"})
    tarifas = tarifas_por_renovar()
    for t in tarifas[:MAX_TARIFAS]:
        d = t.dias_para_vencer
        cuando = "vence hoy" if d == 0 else (f"vence en {_dias(d)}" if d > 0 else f"venció hace {_dias(-d)}")
        detalle = " · ".join(x for x in (t.ruta, t.proveedor_nombre) if x)
        avisos.append({"nivel": "error" if d < 0 else "alerta", "orden": 2,
                       "texto": f"Tarifa {t.codigo} · {t.servicio.nombre}",
                       "detalle": f"{detalle} — {cuando}" if detalle else f"La tarifa {cuando}",
                       "url": ("tarifas.editar", t.id), "accion": "Actualizar"})
    if len(tarifas) > MAX_TARIFAS:
        avisos.append({"nivel": "alerta", "orden": 2, "texto": f"Hay {len(tarifas) - MAX_TARIFAS} tarifas más por renovar",
                       "detalle": "Revisa la pestaña «Por vencer»", "url": ("tarifas.lista", None), "accion": "Ver tarifas"})
    if current_user.es_admin:
        total = current_app.config["DISCO_GB"] * 1024 ** 3
        pct = round(espacio_usado() / total * 100) if total else 0
        if pct >= AVISO_DISCO:
            avisos.append({"nivel": "error" if pct >= 90 else "alerta", "orden": 1, "texto": "Espacio en el servidor",
                           "detalle": f"Va en {pct} %. Descarga y archiva los DO cerrados.",
                           "url": ("operaciones.lista", None), "accion": "Ver DO"})
    return sorted(avisos, key=lambda x: x["orden"])
from ..services import cumpleanos

bp = Blueprint("panel", __name__)


@bp.route("/")
def inicio():
    # Respaldo de la tarea diaria: si el servidor estuvo apagado, se preparan al abrir el panel.
    cumpleanos.preparar_saludos()

    hoy = date.today()
    inicio_mes = hoy.replace(day=1)
    cotizaciones = [c for c in Cotizacion.query.order_by(Cotizacion.id.desc()).all() if c.estado != "reemplazada"]
    del_mes = [c for c in cotizaciones if c.fecha >= inicio_mes]
    en_espera = [c for c in cotizaciones if c.estado_actual == "enviada"]
    aprobadas_mes = [c for c in del_mes if c.estado == "aprobada"]
    por_cobrar = Anticipo.query.filter(Anticipo.estado.in_(["pendiente", "enviada"])).order_by(Anticipo.fecha_limite).all()
    borradores = Correo.query.filter(Correo.estado.in_(["borrador", "error"])).order_by(Correo.id.desc()).all()

    return render_template(
        "panel.html",
        kpi={
            "cotizado_mes_usd": sum(c.total_servicios for c in del_mes if c.moneda == "USD"),
            "cotizado_mes_cop": sum(c.total_servicios for c in del_mes if c.moneda == "COP"),
            "aceptadas": sum(1 for c in cotizaciones if c.estado == "aprobada"),
            "decididas": sum(1 for c in cotizaciones if c.estado != "borrador"),
            "cotizaciones_mes": len(del_mes),
            "aprobadas_mes": len(aprobadas_mes),
            "en_espera": len(en_espera),
            "por_cobrar": sum(a.monto for a in por_cobrar if (a.moneda or "COP") == "COP"),
            "por_cobrar_usd": sum(a.monto for a in por_cobrar if a.moneda == "USD"),
            "anticipos_pendientes": len(por_cobrar),
        },
        recientes=cotizaciones[:6],
        do_activos=Operacion.query.filter(Operacion.estado.in_(["abierto", "en_proceso"]))
        .order_by(Operacion.id.desc()).all(),
        en_espera=en_espera[:6],
        por_cobrar=por_cobrar[:6],
        borradores=borradores[:6],
        cumples=cumpleanos.proximos(30),
        avisos=recordatorios(hoy),
    )
