import json
from contextvars import ContextVar
from pathlib import Path

LANGUAGES = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in Path(__file__).with_name("locales").glob("*.json")
}
for directory in Path(__file__).parent.glob("*_locales"):
    for path in directory.glob("*.json"):
        LANGUAGES[path.stem].update(json.loads(path.read_text(encoding="utf-8")))
language = ContextVar("language", default="es-ES")
ERRORS = {
    **{text: key for key, text in LANGUAGES["es-ES"].items() if isinstance(text, str)},
    "Destino no válido": "invalidDestination",
    "Una carpeta no puede contenerse a sí misma": "inside",
}


def label(key):
    return LANGUAGES[language.get()][key]


def error_message(message):
    if not message or language.get() == "es-ES":
        return message
    return label(ERRORS.get(message, "failed"))
