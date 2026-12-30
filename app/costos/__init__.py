"""Módulo aparte «Costos y margen»: cuánto se gana en cada cotización. Solo lee las cotizaciones.

Apagarlo: variable MODULO_COSTOS=0. Quitarlo del todo: borrar esta carpeta, tests/test_costos.py,
la llamada a registrar() en app/__init__.py y los dos enlaces marcados con `costos_activo` en las plantillas.
Sus tablas (costo_*) son propias y no afectan a las demás.
"""
import os


def registrar(app):
    activo = app.config.get("MODULO_COSTOS", os.getenv("MODULO_COSTOS", "1") == "1")
    app.jinja_env.globals["costos_activo"] = activo
    if activo:
        from .vistas import bp  # importa también los modelos, antes de db.create_all()

        app.register_blueprint(bp)
