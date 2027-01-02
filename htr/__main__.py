"""Start the app: python -m htr"""

import sys

import uvicorn

from . import config, lock
from .errors import UserError


def main() -> None:
    config.load_env()
    try:
        lock.take()
    except UserError as error:
        sys.exit(error.message)
    print(f"Open http://{config.host()}:{config.port()} in your browser. Press Ctrl+C to stop.",
          flush=True)
    uvicorn.run("htr.app:app", host=config.host(), port=config.port(), log_level="warning",
                timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
