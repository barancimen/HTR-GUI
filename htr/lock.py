"""Keeps a second copy of the app away from a data folder that is in use. It
would take the running jobs and batches of the first one for interrupted ones."""

import fcntl
import logging

from . import config
from .errors import UserError

log = logging.getLogger(__name__)

_file = None


def take() -> None:
    """Lock the data folder until release() or the end of the process. Does
    nothing when this process has locked it already."""
    global _file
    path = config.data_dir() / "app.lock"
    if _file is not None and _file.name == str(path):
        return
    release()
    path.parent.mkdir(parents=True, exist_ok=True)
    file = path.open("a")
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        file.close()
        raise UserError(f"The app is already running with the data folder {path.parent}. Use that one, "
                        "or stop it before you start the app again.") from None
    except OSError as error:  # some network drives have no locks
        log.warning("The data folder could not be locked: %s", error.strerror)
    _file = file


def release() -> None:
    global _file
    if _file is not None:
        _file.close()
        _file = None
