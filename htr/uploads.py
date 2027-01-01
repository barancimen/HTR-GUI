"""Saving uploaded scans into the library folder."""

import os
import shutil
from pathlib import Path

from fastapi import UploadFile

from . import imaging, library
from .errors import UserError

ALLOWED_EXTS = {".pdf"} | imaging.IMAGE_EXTS


def save(files: list[UploadFile], folder: str) -> dict:
    """Save all files, or none when one of them is refused. Then scan."""
    names = [_check_file_name(file.filename or "") for file in files]
    folder = folder.strip()
    if folder:
        _check_name(folder, "folder")
    with library.lock:
        root = library.library_dir().resolve()
        target = (root / folder).resolve()
        if not target.is_relative_to(root):
            raise UserError("This folder is outside the scans folder. Choose another name.")
        written: list[Path] = []
        try:
            target.mkdir(parents=True, exist_ok=True)
            for file, name in zip(files, names):
                written.append(_save_one(file, target, name))
        except OSError as error:
            for path in written:
                path.unlink(missing_ok=True)
            raise UserError(f"The files could not be saved in the scans folder: {error.strerror}.") from error
        return library.scan(root)


def _check_name(name: str, what: str) -> None:
    if "/" in name or "\\" in name or "\0" in name or name in (".", ".."):
        raise UserError(f'The {what} name "{name}" cannot be used. Use a plain name without slashes.')
    if name.startswith("."):
        raise UserError(f'The {what} name "{name}" starts with a dot, so it would stay hidden. '
                        "Choose another name.")


def _check_file_name(name: str) -> str:
    if not name.strip():
        raise UserError("One of the files has no name. Give it a name and upload it again.")
    _check_name(name, "file")
    if os.path.splitext(name)[1].lower() not in ALLOWED_EXTS:
        allowed = ", ".join(sorted(ext[1:] for ext in ALLOWED_EXTS))
        raise UserError(f'"{name}" is not a scan that can be used. Upload files of these types: {allowed}.')
    return name


def _save_one(file: UploadFile, folder: Path, name: str) -> Path:
    """Never overwrites: "page.png" becomes "page (2).png" when it exists."""
    stem, suffix = os.path.splitext(name)
    number = 1
    while True:
        path = folder / (name if number == 1 else f"{stem} ({number}){suffix}")
        try:
            with open(path, "xb") as output:
                try:
                    shutil.copyfileobj(file.file, output)
                except BaseException:
                    path.unlink(missing_ok=True)
                    raise
            return path
        except FileExistsError:
            number += 1
