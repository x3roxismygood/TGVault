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
    tab = rb'\{label:t\("application:setting.security"\),value:"security",icon:e.jsx\([\w$]+,\{\}\)\}'
    view = b'i=="security"&&e.jsx(wi,{setting:u,setSetting:p})'
    history = b"[i,o]=jn(_t)"
    if (
        len(re.findall(tab, content)) == 1
        and content.count(view) == 1
        and content.count(history) == 1
    ):
        content = content.replace(history, b'[i,o]=jn(_t,{history:"push"})')
        content = re.sub(
            tab,
            b'{label:t("application:tgvault.about"),value:"about",icon:e.jsx("svg",{'
            b'width:20,height:20,viewBox:"0 0 24 24",fill:"currentColor","aria-hidden":true,'
            b'children:e.jsx("path",{d:"M11 17h2v-6h-2v6zm1-15a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm0 18a8 8 0 1 1 0-16 8 8 0 0 1 0 16zM11 9h2V7h-2z"})})}',
            content,
        ).replace(
            view, b'i=="about"&&e.jsx("tgv-about",{},t("application:tgvault.about"))'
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


def adapt_menu(content):
    api = b"function Ee(e,t,n=$e){return async(r,o)=>"
    menu = b"p.showDelete&&l.jsxs(jt,{hoverColor:r.palette.error.light,onClick:()=>n(e5(e,u))"
    if content.count(api) != 1:
        raise ValueError("Ha cambiado el cliente HTTP de la interfaz")
    content = content.replace(
        api,
        b'window.tgvAboutCall=(method,data,license)=>lc.dispatch(Ee("/site/about",{method,data,params:license?{license}:undefined},{...$e,bypassSnackbar:()=>true}));'
        b'window.tgvIntegrityCall=(method,data)=>lc.dispatch(Ee("/file/integrity",{method,data},{...$e,bypassSnackbar:()=>true}));'
        + api,
    )
    if content.count(menu) != 1:
        return content
    return content.replace(
        menu,
        b'u.length>0&&p.showDelete&&l.jsxs(jt,{onClick:()=>{h();window.tgvVerify(u.map(f=>f.id))},children:[l.jsx(xt,{children:l.jsx(U2,{fontSize:"small"})}),l.jsx(dt,{children:t("application:tgvault.verifyFiles")})]}),'
        + menu,
    )
