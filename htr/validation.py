"""Checking the values of a settings request."""

import math
from pathlib import Path

from . import config, db, defaults, imaging, patterns
from .errors import UserError

_SPEC = {entry["key"]: entry for entry in defaults.SETTINGS_SPEC}
_IMAGE_SPEC = {entry["key"]: entry for entry in defaults.PREPROCESS_SPEC}


def check_settings(changes: dict, current: dict) -> dict:
    """Return the checked values, or raise a UserError that names the setting.
    "preprocess" holds only the values that were sent."""
    checked = {}
    for key, value in changes.items():
        if key == "preprocess":
            if not isinstance(value, dict):
                raise UserError('The setting "preprocess" must be a set of image processing values.')
            checked[key] = check_image_settings(value)
        elif key in _SPEC:
            checked[key] = _check(_SPEC[key], value)
            if key == "uncertain_regex" and value not in (current[key], defaults.UNCERTAIN_REGEX):
                _try_pattern(f'"{_SPEC[key]["label"]}"', value)
        else:
            raise UserError(f'There is no setting called "{key}".')
    return checked


def check_image_settings(values: dict) -> dict:
    """The values in the form in which they are stored, or a UserError that
    names the setting."""
    for key, value in values.items():
        if key not in _IMAGE_SPEC:
            raise UserError(f'There is no image setting called "{key}".')
        _check(_IMAGE_SPEC[key], value)
    complete = imaging.normalize_params(values)  # makes some sizes odd
    return {key: complete[key] for key in values}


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
        if isinstance(value, bool) or value not in spec["choices"]:
            choices = ", ".join(str(choice) or "empty" for choice in spec["choices"])
            raise UserError(f"{name} must be one of these: {choices}.")
        return value
    if kind in ("int", "float"):
        return _check_number(spec, name, value)
    if not isinstance(value, str):
        raise UserError(f"{name} must be text.")
    return _check_text(spec["key"], name, value)


def _try_pattern(name: str, pattern: str) -> None:
    """Refuse a pattern that does not compile, matches empty text or takes too
    long on the stored texts."""
    texts = [row["text"] for row in db.all_rows(
        "SELECT text FROM versions UNION ALL "
        "SELECT original_text FROM versions WHERE original_text != text")]
    try:
        matches_nothing = patterns.check_marks(pattern, texts)
    except patterns.InvalidPattern as error:
        raise UserError(f"{name} is not a valid regular expression: {error}.") from None
    except patterns.TooSlow:
        raise UserError(f"{name} takes too long on the stored transcriptions. "
                        "Use a simpler pattern.") from None
    if matches_nothing:
        raise UserError(f"{name} must not match empty text.")


def _check_number(spec: dict, name: str, value):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or isinstance(value, float) and not math.isfinite(value)):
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
