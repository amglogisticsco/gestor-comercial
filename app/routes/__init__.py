from datetime import date, datetime

from flask import abort

from .. import db


def obtener(modelo, ident):
    objeto = db.session.get(modelo, ident)
    if objeto is None:
        abort(404)
    return objeto


def a_fecha(texto):
    try:
        return datetime.strptime(texto, "%Y-%m-%d").date() if texto else None
    except ValueError:
        return None


def a_numero(texto, defecto=0.0):
    """Lee números escritos a la colombiana o a la estadounidense:
    6.309.504 · 6,309,504 · 1.250.000,50 · 1,250,000.50 · 2,5 · 2.5 · $ 1.500 · US$ 1,500."""
    if texto is None or str(texto).strip() == "":
        return defecto
    import re

    limpio = re.sub(r"[^\d,.\-]", "", str(texto))
    comas, puntos = limpio.count(","), limpio.count(".")
    if comas and puntos:  # el separador que va de último es el decimal
        if limpio.rfind(",") > limpio.rfind("."):
            limpio = limpio.replace(".", "").replace(",", ".")
        else:
            limpio = limpio.replace(",", "")
    elif comas > 1:  # 6,309,504
        limpio = limpio.replace(",", "")
    elif comas == 1:  # 2,5 → decimal
        limpio = limpio.replace(",", ".")
    elif puntos > 1 or (puntos == 1 and len(limpio.split(".")[1]) == 3):
        limpio = limpio.replace(".", "")  # 6.309.504 · 1.500 = mil quinientos
    try:
        return float(limpio)
    except ValueError:
        return defecto


def hoy():
    return date.today()
