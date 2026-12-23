"""Google Drive: copia de los documentos a la cuenta del dueño.

Permiso usado: drive.file, así que la app solo ve las carpetas y archivos que ella misma crea.
Las claves (GOOGLE_CLIENT_ID y GOOGLE_CLIENT_SECRET) van en las variables del servidor, nunca en el código.
"""
import json
import mimetypes
import urllib.error
import urllib.parse
import urllib.request

from flask import current_app

from .. import db
from ..models import Empresa

PERMISO = "https://www.googleapis.com/auth/drive.file"
AUTORIZAR = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3"
SUBIDA = "https://www.googleapis.com/upload/drive/v3/files"
CARPETA = "application/vnd.google-apps.folder"
RAIZ = "AMG Gestor"


class ErrorDrive(Exception):
    pass


def configurado():
    return bool(current_app.config.get("GOOGLE_CLIENT_ID") and current_app.config.get("GOOGLE_CLIENT_SECRET"))


def conectado():
    return configurado() and bool(Empresa.actual().drive_token)


def _pedir(metodo, url, cuerpo=None, cabeceras=None):
    """Devuelve (cabeceras, bytes). Es el único punto que habla con Google."""
    pedido = urllib.request.Request(url, data=cuerpo, method=metodo, headers=cabeceras or {})
    try:
        with urllib.request.urlopen(pedido, timeout=60) as r:
            return r.headers, r.read()
    except urllib.error.HTTPError as exc:
        detalle = exc.read().decode("utf-8", "replace")[:300]
        current_app.logger.warning("Google Drive %s %s: %s", metodo, exc.code, detalle)
        if "invalid_grant" in detalle or exc.code == 401:
            raise ErrorDrive("Google retiró el permiso. Vuelve a conectar Drive en Configuración.") from exc
        raise ErrorDrive(f"Google Drive respondió con un error ({exc.code}).") from exc
    except OSError as exc:
        raise ErrorDrive("No se pudo conectar con Google Drive. Intenta de nuevo.") from exc


def url_de_permiso(redireccion, estado):
    return AUTORIZAR + "?" + urllib.parse.urlencode({
        "client_id": current_app.config["GOOGLE_CLIENT_ID"], "redirect_uri": redireccion, "response_type": "code",
        "scope": PERMISO, "access_type": "offline", "prompt": "consent", "state": estado})


def _token(datos):
    datos = {**datos, "client_id": current_app.config["GOOGLE_CLIENT_ID"],
             "client_secret": current_app.config["GOOGLE_CLIENT_SECRET"]}
    _, cuerpo = _pedir("POST", TOKEN, urllib.parse.urlencode(datos).encode(),
                       {"Content-Type": "application/x-www-form-urlencoded"})
    return json.loads(cuerpo)


def conectar(codigo, redireccion):
    respuesta = _token({"grant_type": "authorization_code", "code": codigo, "redirect_uri": redireccion})
    if not respuesta.get("refresh_token"):
        raise ErrorDrive("Google no entregó el permiso permanente. Intenta conectar de nuevo.")
    empresa = Empresa.actual()
    empresa.drive_token = respuesta["refresh_token"]
    db.session.commit()


def desconectar():
    empresa = Empresa.actual()
    empresa.drive_token = ""
    db.session.commit()


class Sesion:
    """Un permiso temporal para varias subidas seguidas."""

    def __init__(self):
        if not conectado():
            raise ErrorDrive("Primero conecta Google Drive en Configuración.")
        acceso = _token({"grant_type": "refresh_token", "refresh_token": Empresa.actual().drive_token})
        self.cabeceras = {"Authorization": f"Bearer {acceso['access_token']}"}
        self._carpetas = {}

    def _json(self, metodo, url, datos=None):
        cabeceras = {**self.cabeceras, "Content-Type": "application/json; charset=UTF-8"}
        _, cuerpo = _pedir(metodo, url, json.dumps(datos).encode() if datos is not None else None, cabeceras)
        return json.loads(cuerpo)

    def carpeta(self, *ruta):
        """Id de la carpeta AMG Gestor/…, creándola si no existe."""
        padre = "root"
        for nombre in (RAIZ, *ruta):
            llave = (padre, nombre)
            if llave not in self._carpetas:
                seguro = nombre.replace("\\", " ").replace("'", "\\'")
                consulta = f"name = '{seguro}' and '{padre}' in parents and mimeType = '{CARPETA}' and trashed = false"
                hallados = self._json("GET", f"{API}/files?" + urllib.parse.urlencode({"q": consulta, "fields": "files(id)"}))
                if hallados.get("files"):
                    self._carpetas[llave] = hallados["files"][0]["id"]
                else:
                    nueva = self._json("POST", f"{API}/files?fields=id",
                                       {"name": nombre, "mimeType": CARPETA, "parents": [padre]})
                    self._carpetas[llave] = nueva["id"]
            padre = self._carpetas[llave]
        return padre

    def subir(self, nombre, contenido, ruta):
        """Sube un archivo y devuelve (id, enlace)."""
        tipo = mimetypes.guess_type(nombre)[0] or "application/octet-stream"
        cabeceras = {**self.cabeceras, "Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Type": tipo}
        inicio, _ = _pedir("POST", f"{SUBIDA}?uploadType=resumable&fields=id,webViewLink",
                           json.dumps({"name": nombre, "parents": [self.carpeta(*ruta)]}).encode(), cabeceras)
        _, cuerpo = _pedir("PUT", inicio["Location"], contenido, {**self.cabeceras, "Content-Type": tipo})
        datos = json.loads(cuerpo)
        return datos["id"], datos.get("webViewLink", "")
