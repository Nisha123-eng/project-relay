"""Optional ASGI entrypoint placeholder.

Project Relay is a CLI-first system; the queue worker is the long-running
process. This module exists so `python -m app.main` gives a clear message.
"""

from app.cli.main import app


def main() -> None:
    app()


if __name__ == "__main__":
    main()
