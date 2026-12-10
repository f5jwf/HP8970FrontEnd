from __future__ import annotations

import logging

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QDockWidget, QTextEdit


class QtLogEmitter(QObject):
    message_emitted = Signal(str)


class QtLogHandler(logging.Handler):
    def __init__(self, emitter: QtLogEmitter) -> None:
        super().__init__()
        self.emitter = emitter
        self.setFormatter(
            logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
        )

    def emit(self, record: logging.LogRecord) -> None:
        self.emitter.message_emitted.emit(self.format(record))


class LogDockWidget(QDockWidget):
    def __init__(self, parent=None) -> None:
        super().__init__("Communication Log", parent)
        self.setObjectName("CommunicationLogDock")
        self.viewer = QTextEdit(self)
        self.viewer.setReadOnly(True)
        self.setWidget(self.viewer)

        self.emitter = QtLogEmitter()
        self.emitter.message_emitted.connect(self.viewer.append)

        self.handler = QtLogHandler(self.emitter)
        logging.getLogger().addHandler(self.handler)

