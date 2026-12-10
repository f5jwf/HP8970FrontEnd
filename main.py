from __future__ import annotations

import logging
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox
from PySide6.QtGui import QFont

from config.settings_service import SettingsService
from logging_config import setup_logging
from ui.main_window import MainWindow


def main() -> int:
    root = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
    setup_logging(root / "logs")
    app = QApplication(sys.argv)
    app.setApplicationName("HP8970 Frontend")
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    service = SettingsService(
        root / "config" / "app_settings.json",
        root.parent / "ENR_Loader" / "config" / "app_settings.json",
    )
    try:
        settings = service.load()
        window = MainWindow(service, settings)
    except (OSError, ValueError, TypeError) as exc:
        logging.getLogger(__name__).exception("Startup failed")
        QMessageBox.critical(None, "HP8970 Frontend", str(exc))
        return 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
