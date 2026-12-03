import signal
from threading import Event

from .app import run
from .config import Settings
from .display import Display
from .logs import kiosk_logging


def main():
    settings = Settings.load()
    stop = Event()
    art_revision = 0

    def reload_art(*_):
        nonlocal art_revision
        art_revision += 1

    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, reload_art)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    with kiosk_logging(settings):
        run(settings, Display(settings.rotation, settings.hdmi_port), stop, lambda: art_revision)


if __name__ == "__main__":
    main()
