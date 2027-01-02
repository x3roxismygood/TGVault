"""Puntos de integración con la distribución web de Cloudreve."""

import json
import re
import zipfile
from pathlib import Path

from .catalog import LEGACY_SCHEME

WEB = Path(__file__).resolve().parents[1] / "vendor/cloudreve-ui/web.zip"
HOME_ROUTES = (
    "/shares",
    "/downloads",
    "/tasks",
    "/connect",
    "/session/signup",
    "/session/reset",
    "/profile/owner",
)


def version(archive):
    info = json.loads(archive.read("version.json"))
    if (
        not isinstance(info, dict)
        or info.get("name") != LEGACY_SCHEME + "-frontend"
        or not isinstance(info.get("version"), str)
        or not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][\w.+-]+)?", info["version"])
    ):
        raise ValueError("No se reconoce la versión de la interfaz")
    return info["version"]


def installed_version():
    # El asistente inicial y la recuperación no dependen de la interfaz.
    try:
        with zipfile.ZipFile(WEB) as archive:
            return version(archive)
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return None


def entry_script(shell):
    if shell.count(b"{siteScript}") != 1:
        raise ValueError("Se esperaba un único punto de extensión {siteScript}")
    entries = re.findall(rb'<script [^>]*src="/(assets/index-[^"/]+\.js)"', shell)
    if len(entries) != 1:
        raise ValueError("Se esperaba un único módulo principal en index.html")
    return entries[0].decode()


def replace_once(source, old, new, component):
    count = source.count(old)
    if count != 1:
        raise ValueError(
            f"{component}: se esperaba 1 aparición de {old[:55]!r}, hay {count}"
        )
    return source.replace(old, new, 1)


def login(content):
    field = b'id:"email",type:"email",name:"email"'
    if field not in content:
        raise ValueError("Ha cambiado el usuario en la pantalla de acceso")
    content = content.replace(field, b'id:"username",type:"text",name:"username"')
    content = content.replace(b'"login.email"', b'"setting.userName"')
    content = content.replace(
        b'icon:l.jsx(P2,{}),autoComplete:"username webauthn"',
        b'icon:l.jsx(aSe,{}),autoComplete:"username webauthn"',
    )
    content = replace_once(
        content,
        b'"/session/prepare",{params:{email:',
        b'"/session/prepare",{params:{username:',
        "Preparación del acceso",
    )
    return replace_once(
        content,
        b'autoComplete:"true"}),l.jsx(Mo,{sx:{mt:1},underline:"hover",variant:"body2",href:"#",onClick:i,children:u("login.forgetPassword")})',
        b'autoComplete:"current-password"}),l.jsx("tgv-otp",{})',
        "Verificación en dos pasos del acceso",
    )


def settings(content):
    # Montar los componentes en React evita buscar un ancestro de la sección
    # de tema o depender de la posición de las pestañas en la vista móvil.
    language = b'e.jsx(T,{title:i("setting.language"),'
    content = replace_once(
        content, language, b'e.jsx("tgv-privacy",{}),' + language, "Preferencias"
    )
    # Estas opciones no están disponibles en TGVault. No identificar filas
    # por el orden en la cuadrícula ni por los textos traducidos.
    for key in (
        "login.email",
        "setting.uid",
        "setting.regTime",
        "setting.group",
        "setting.profilePage",
        "setting.themeColor",
        "setting.versionRetention",
    ):
        content = re.sub(
            rb'e\.jsxs?\(T,\{title:i\("' + re.escape(key.encode()) + rb'"\)',
            rb"false&&\g<0>",
            content,
        )
    return content
