"""Точка входа Pulse Studio."""

from __future__ import annotations

import logging
import sys


def _setup_logging() -> None:
    from pulse import paths

    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    try:
        handlers.append(logging.FileHandler(paths.log_dir() / "pulse.log", encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers)


def main() -> int:
    from PySide6.QtWidgets import QApplication, QMessageBox

    from pulse import APP_NAME, __version__, bootstrap

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName("Pulse")
    app.setDesktopFileName("pulse")
    _setup_logging()
    log = logging.getLogger("pulse")

    try:
        bootstrap.configure()
    except bootstrap.LibObsNotFound as exc:
        QMessageBox.critical(None, APP_NAME, str(exc))
        return 1

    # libobs и всё, что его импортирует, подключаем только после bootstrap.configure()
    from pulse.config import AppConfig
    from pulse.engine.studio import Studio
    from pulse.ui import theme
    from pulse.ui.main_window import MainWindow

    config = AppConfig.load()
    theme.apply(app, config.general.theme)

    studio = Studio(config)
    try:
        studio.start()
    except Exception as exc:  # noqa: BLE001
        log.exception("Не удалось запустить libobs")
        QMessageBox.critical(None, APP_NAME, f"Не удалось запустить libobs:\n\n{exc}")
        return 1

    try:
        window = MainWindow(studio, app)
        window.show()
        return app.exec()
    finally:
        studio.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
