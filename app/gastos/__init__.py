"""Módulo aparte «Gastos de viaje»: taxis, comidas, hoteles… anotados desde el celular.

Cada gasto se suma como costo en pesos (ya pagado) en la Rentabilidad de su DO.
Apagarlo: variable MODULO_GASTOS=0 (los costos ya sumados a los DO se conservan). Quitarlo del todo: borrar
esta carpeta, tests/test_gastos.py, la llamada a registrar() en app/__init__.py y los enlaces `gastos_activo`.
"""
import os


def registrar(app):
    activo = app.config.get("MODULO_GASTOS", os.getenv("MODULO_GASTOS", "1") == "1")
    app.jinja_env.globals["gastos_activo"] = activo
    if activo:
        from .vistas import bp  # importa también el modelo, antes de db.create_all()

        app.register_blueprint(bp)
