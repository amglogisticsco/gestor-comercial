"""Revisión de ortografía y gramática con LanguageTool (solo cuando el usuario pulsa el botón)."""
import json
import urllib.parse
import urllib.request

API = "https://api.languagetool.org/v2/check"
IDIOMAS = {"es": "es", "en": "en-US"}
LIMITE = 18000  # el servicio gratuito acepta hasta ~20 KB por consulta


class ErrorRevision(Exception):
    pass


def revisar(texto, idioma="es"):
    """Devuelve [{inicio, largo, mensaje, sugerencias, palabra}] con los errores encontrados."""
    texto = texto or ""
    if not texto.strip():
        return []
    if len(texto) > LIMITE:
        raise ErrorRevision("El texto es muy largo para revisarlo de una vez.")
    datos = urllib.parse.urlencode({"text": texto, "language": IDIOMAS.get(idioma, "es")}).encode()
    pedido = urllib.request.Request(API, data=datos, headers={"Accept": "application/json",
                                                              "User-Agent": "gestor-comercial"})
    try:
        with urllib.request.urlopen(pedido, timeout=15) as respuesta:
            resultado = json.loads(respuesta.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - sin conexión, límite de uso, etc.
        raise ErrorRevision("No se pudo conectar con el corrector. Intenta de nuevo en un momento.") from exc
    return [{"inicio": m.get("offset", 0), "largo": m.get("length", 0),
             "mensaje": m.get("message", ""), "palabra": texto[m.get("offset", 0):m.get("offset", 0) + m.get("length", 0)],
             "sugerencias": [r.get("value", "") for r in m.get("replacements", [])[:4]]}
            for m in resultado.get("matches", [])]
