"""Checking the values of a settings request."""

import math
import re
from pathlib import Path

from . import config, defaults, imaging
from .errors import UserError

_SPEC = {entry["key"]: entry for entry in defaults.SETTINGS_SPEC}


def check_settings(changes: dict, current: dict) -> dict:
    """Return the values to store, or raise a UserError that names the setting."""
    checked = {}
    for key, value in changes.items():
        if key == "preprocess":
            if not isinstance(value, dict):
                raise UserError('The setting "preprocess" must be a set of image processing values.')
            checked[key] = imaging.normalize_params({**current["preprocess"], **value})
        elif key in _SPEC:
            checked[key] = _check(_SPEC[key], value)
        else:
            raise UserError(f'There is no setting called "{key}".')
    return checked


def _check(spec: dict, value):
    name = f'"{spec["label"]}"'
    kind = spec["type"]
    if value is None:
        if spec.get("nullable"):
            return None
        raise UserError(f"{name} cannot be empty.")
    if kind == "bool":
        if not isinstance(value, bool):
            raise UserError(f"{name} must be on or off.")
        return value
    if kind == "choice":
        if value not in spec["choices"]:
            choices = ", ".join(str(choice) or "empty" for choice in spec["choices"])
            raise UserError(f"{name} must be one of these: {choices}.")
        return value
    if kind in ("int", "float"):
        return _check_number(spec, name, value)
    if not isinstance(value, str):
        raise UserError(f"{name} must be text.")
    return _check_text(spec["key"], name, value)


def _check_number(spec: dict, name: str, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise UserError(f"{name} must be a number.")
    if spec["type"] == "int":
        if value != int(value):
            raise UserError(f"{name} must be a whole number.")
        value = int(value)
    if not spec["min"] <= value <= spec["max"]:
        raise UserError(f"{name} must be between {spec['min']} and {spec['max']}.")
    return value


def _check_text(key: str, name: str, value: str) -> str:
    if key == "uncertain_regex":
        try:
            pattern = re.compile(value)
        except re.error as error:
            raise UserError(f"{name} is not a valid regular expression: {error}.") from None
        if pattern.search(""):
            raise UserError(f"{name} must not match empty text.")
        return value
    value = value.strip()
    if key == "model" and not value:
        raise UserError(f"{name} cannot be empty.")
    if key == "library_dir" and value:
        try:
            folder = (config.ROOT / Path(value).expanduser()).resolve()
            is_file = folder.exists() and not folder.is_dir()
        except (OSError, ValueError, RuntimeError):
            raise UserError(f"{name} is not a folder that can be used.") from None
        if is_file:
            raise UserError(f"{name} is a file. Enter the path of a folder.")
    return value
