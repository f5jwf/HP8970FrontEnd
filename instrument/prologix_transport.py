from __future__ import annotations

import logging
import socket
import time
from collections.abc import Callable

from instrument.exceptions import TransportError


SocketFactory = Callable[[tuple[str, int], float], socket.socket]


class PrologixEthernetTransport:
    def __init__(
        self,
        timeout_ms: int = 1000,
        gpib_address: int = 10,
        socket_factory: SocketFactory | None = None,
    ) -> None:
        self.logger = logging.getLogger(self.__class__.__name__)
        self.timeout_ms = timeout_ms
        self.gpib_address = gpib_address
        self.socket_factory = socket_factory or (
            lambda address, timeout: socket.create_connection(address, timeout)
        )
        self._socket: socket.socket | None = None
        self._buffer = bytearray()

    @property
    def connected(self) -> bool:
        return self._socket is not None

    def _socket_timeout_seconds(self) -> float:
        return max(self.timeout_ms / 1000 + 0.25, 1.0)

    def connect(self, ip: str, port: int = 1234) -> None:
        self.logger.info(
            "Connecting to Prologix ip=%s port=%s gpib=%s timeout_ms=%s",
            ip,
            port,
            self.gpib_address,
            self.timeout_ms,
        )
        try:
            socket_timeout = self._socket_timeout_seconds()
            self._socket = self.socket_factory((ip, port), socket_timeout)
            self._socket.settimeout(socket_timeout)
            self.write("++mode 1")
            self.write("++auto 0")
            self.write("++eos 3")
            self.write("++eoi 1")
            self.write("++eot_enable 0")
            self.write(f"++addr {self.gpib_address}")
            self.write(f"++read_tmo_ms {min(self.timeout_ms, 3000)}")
        except (OSError, TransportError) as exc:
            self.disconnect()
            raise TransportError(f"Unable to connect to Prologix at {ip}:{port}") from exc

    def disconnect(self) -> None:
        self._buffer.clear()
        if self._socket is not None:
            self.logger.info("Disconnecting Prologix transport")
            try:
                self._socket.close()
            finally:
                self._socket = None

    def write(self, cmd: str) -> None:
        if self._socket is None:
            raise TransportError("Transport is not connected.")
        try:
            payload = f"{cmd}\n".encode("ascii")
            self.logger.info("TX [GPIB %s] %s", self.gpib_address, cmd)
            self._socket.sendall(payload)
        except OSError as exc:
            self.disconnect()
            raise TransportError(f"Write failed for command: {cmd}") from exc

    def read(self) -> str:
        if self._socket is None:
            raise TransportError("Transport is not connected.")
        deadline = time.monotonic() + self._socket_timeout_seconds()
        try:
            while b"\n" not in self._buffer:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or len(self._buffer) >= 65536:
                    raise TimeoutError("Missing complete line")
                self._socket.settimeout(remaining)
                data = self._socket.recv(4096)
                if not data:
                    raise ConnectionError("Prologix closed the connection")
                self._buffer.extend(data)
        except TimeoutError as exc:
            self.disconnect()
            raise TransportError("Read timeout from Prologix transport.") from exc
        except OSError as exc:
            self.disconnect()
            raise TransportError("Read failed from Prologix transport.") from exc
        self._socket.settimeout(self._socket_timeout_seconds())
        end = self._buffer.index(b"\n") + 1
        text = bytes(self._buffer[:end]).decode("ascii", errors="replace").strip()
        del self._buffer[:end]
        self.logger.info("RX [GPIB %s] %s", self.gpib_address, text)
        return text

    def query(self, cmd: str) -> str:
        self.write(cmd)
        if cmd.startswith("++"):
            return self.read()
        return self.read_instrument()

    def read_instrument(self) -> str:
        self.write("++read eoi")
        return self.read()

    def set_gpib_address(self, addr: int) -> None:
        self.gpib_address = addr
        self.write(f"++addr {addr}")

    def set_timeout(self, timeout_ms: int) -> None:
        self.timeout_ms = timeout_ms
        if self._socket is not None:
            self._socket.settimeout(self._socket_timeout_seconds())
            self.write(f"++read_tmo_ms {min(timeout_ms, 3000)}")
