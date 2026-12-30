from pathlib import Path

from flask import current_app

from .. import db
from ..models import MovimientoDO

TIPOS = [("Transporte", "🚕"), ("Comida", "🍽️"), ("Hotel", "🏨"), ("Peaje", "🛣️"), ("Tiquete", "✈️"), ("Otro", "➕")]


class GastoViaje(db.Model):
    __tablename__ = "gasto_viaje"
    id = db.Column(db.Integer, primary_key=True)
    do_id = db.Column(db.Integer, nullable=False)
    tipo = db.Column(db.String(20), default="Otro")
    detalle = db.Column(db.String(150), default="")
    valor = db.Column(db.Float, default=0)
    fecha = db.Column(db.Date)
    foto = db.Column(db.String(80), default="")
    uid = db.Column(db.String(40), default="")  # evita duplicar un envío hecho desde el celular sin señal

    @property
    def referencia(self):
        return f"GV-{self.id}"

    def movimiento(self):
        """El costo que este gasto dejó en el DO (None si lo quitaron desde el DO)."""
        return MovimientoDO.query.filter_by(do_id=self.do_id, factura=self.referencia).first()

    @property
    def ruta_foto(self):
        return Path(current_app.config["UPLOAD_DIR"]) / "gastos" / self.foto if self.foto else None


def del_do(do_id):
    """Gastos vigentes de un DO (los que siguen en sus costos), del más reciente al más antiguo."""
    filas = GastoViaje.query.filter_by(do_id=do_id).order_by(GastoViaje.fecha.desc(), GastoViaje.id.desc())
    return [g for g in filas if g.movimiento()]
