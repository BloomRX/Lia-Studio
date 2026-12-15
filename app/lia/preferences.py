"""Preferências da aba Geral. A leitura usa padrões sem criar arquivos."""
from .storage import PREFERENCES_FILE, Storage, StorageError

DEFAULTS = {"theme": "dark", "scale": 100}


def validate(data: dict) -> None:
    if not isinstance(data, dict) or data.keys() != DEFAULTS.keys():
        raise StorageError("informe somente tema e escala em Geral")
    if data["theme"] not in ("dark", "light", "auto"):
        raise StorageError("tema inválido nas preferências gerais")
    if type(data["scale"]) is not int or data["scale"] not in (90, 100, 110, 125):
        raise StorageError("escala inválida nas preferências gerais")


def read(store: Storage) -> dict:
    with store.stage_lock:
        return store.read_structured_global(PREFERENCES_FILE) or DEFAULTS.copy()


def save(store: Storage, data: dict) -> dict:
    validate(data)
    store.write_structured_global(PREFERENCES_FILE, data)
    return data


def recover(store: Storage, data: dict) -> dict:
    if data != {"confirm": True} or data["confirm"] is not True:
        raise StorageError("confirme a recuperação das preferências gerais")
    with store.stage_lock:
        store.recover_json(PREFERENCES_FILE, confirm=True, preferences_defaults=True)
        return read(store)
