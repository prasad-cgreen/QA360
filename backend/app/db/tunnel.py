"""SSH local port-forward to the database, built on paramiko.

- Host key is ALWAYS verified against a known_hosts file (RejectPolicy, no auto-add).
- Key-based (preferred) or password auth.
- Keepalives plus a supervisor thread that reconnects with exponential backoff.
- Binds to 127.0.0.1 only, on an ephemeral port.

Written in-house rather than with the `sshtunnel` package, which is unmaintained and
incompatible with paramiko 4.
"""
from __future__ import annotations

import logging
import socket
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import paramiko

log = logging.getLogger(__name__)


@dataclass
class TunnelConfig:
    ssh_host: str
    ssh_port: int
    ssh_user: str
    remote_host: str
    remote_port: int
    known_hosts_path: Path
    private_key_path: Path | None = None
    private_key_passphrase: str | None = None
    password: str | None = None
    keepalive_s: int = 30
    connect_timeout_s: int = 15


@dataclass
class TunnelStatus:
    state: str = "disconnected"  # connected | connecting | disconnected | disabled
    since: datetime | None = None
    reconnects: int = 0
    last_error: str | None = None  # sanitized category only
    extra: dict = field(default_factory=dict)


def _load_private_key(path: Path, passphrase: str | None) -> paramiko.PKey:
    # paramiko 4 dropped DSS; try modern key types.
    errors = []
    for cls in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
        try:
            return cls.from_private_key_file(str(path), password=passphrase)
        except paramiko.PasswordRequiredException:
            raise
        except Exception as exc:  # wrong key type
            errors.append(type(exc).__name__)
    raise ValueError(f"Unsupported or unreadable private key ({', '.join(errors)})")


class SSHTunnel:
    def __init__(self, cfg: TunnelConfig) -> None:
        self.cfg = cfg
        self.status = TunnelStatus()
        self._client: paramiko.SSHClient | None = None
        self._server: socket.socket | None = None
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._connected = threading.Event()
        self._threads: list[threading.Thread] = []
        self.local_port: int | None = None

    # ------------------------------------------------------------ lifecycle --
    def start(self, wait_s: float = 20.0) -> None:
        self._open_listener()
        sup = threading.Thread(target=self._supervise, name="ssh-tunnel-supervisor", daemon=True)
        sup.start()
        self._threads.append(sup)
        acc = threading.Thread(target=self._accept_loop, name="ssh-tunnel-accept", daemon=True)
        acc.start()
        self._threads.append(acc)
        if not self._connected.wait(wait_s):
            log.warning("SSH tunnel not connected after %.0fs; continuing to retry in background", wait_s)

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            if self._server:
                try:
                    self._server.close()
                except OSError:
                    pass
            self._close_client()
        self._set_state("disconnected")

    def is_connected(self) -> bool:
        t = self._client.get_transport() if self._client else None
        return bool(t and t.is_active())

    # -------------------------------------------------------------- internals --
    def _set_state(self, state: str, error: str | None = None) -> None:
        if self.status.state != state:
            self.status.state = state
            self.status.since = datetime.now(timezone.utc)
        self.status.last_error = error

    def _open_listener(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(32)
        self._server = srv
        self.local_port = srv.getsockname()[1]

    def _connect(self) -> None:
        client = paramiko.SSHClient()
        client.load_host_keys(str(self.cfg.known_hosts_path))  # raises if missing
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        pkey = None
        if self.cfg.private_key_path:
            pkey = _load_private_key(self.cfg.private_key_path, self.cfg.private_key_passphrase)
        client.connect(
            hostname=self.cfg.ssh_host,
            port=self.cfg.ssh_port,
            username=self.cfg.ssh_user,
            pkey=pkey,
            password=self.cfg.password if pkey is None else None,
            timeout=self.cfg.connect_timeout_s,
            banner_timeout=self.cfg.connect_timeout_s,
            auth_timeout=self.cfg.connect_timeout_s,
            allow_agent=False,
            look_for_keys=False,
        )
        transport = client.get_transport()
        assert transport is not None
        transport.set_keepalive(self.cfg.keepalive_s)
        try:  # same reason as in _handle(): don't let Nagle delay small packets on the SSH socket
            transport.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # type: ignore[union-attr]
        except (OSError, AttributeError):
            pass
        with self._lock:
            self._close_client()
            self._client = client

    def _close_client(self) -> None:
        if self._client:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    def _supervise(self) -> None:
        backoff = 1.0
        first = True
        while not self._stop.is_set():
            if self.is_connected():
                self._connected.set()
                backoff = 1.0
                self._stop.wait(5)
                continue
            self._connected.clear()
            self._set_state("connecting")
            try:
                self._connect()
                if not first:
                    self.status.reconnects += 1
                first = False
                self._set_state("connected")
                log.info("SSH tunnel connected (local 127.0.0.1:%s)", self.local_port)
                self._connected.set()
                backoff = 1.0
            except paramiko.BadHostKeyException:
                self._set_state("disconnected", "host_key_mismatch")
                log.error("SSH host key MISMATCH. Refusing to connect. Investigate before updating known_hosts.")
                self._stop.wait(60)
            except paramiko.SSHException as exc:
                kind = "host_key_unknown" if "not found in known_hosts" in str(exc) else "ssh_error"
                self._set_state("disconnected", kind)
                log.warning("SSH tunnel connect failed (%s); retrying in %.0fs", kind, backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 60)
            except (OSError, ValueError) as exc:
                self._set_state("disconnected", type(exc).__name__)
                log.warning("SSH tunnel connect failed (%s); retrying in %.0fs", type(exc).__name__, backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 60)

    def _accept_loop(self) -> None:
        assert self._server is not None
        while not self._stop.is_set():
            try:
                local, peer = self._server.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(local, peer), daemon=True).start()

    def _handle(self, local: socket.socket, peer: tuple) -> None:
        # MySQL is chatty with small packets: without TCP_NODELAY, Nagle + delayed ACK adds
        # ~200 ms per round trip on the local hop (measured ~430 ms vs ~30 ms network RTT).
        local.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if not self._connected.wait(self.cfg.connect_timeout_s):
            local.close()
            return
        transport = self._client.get_transport() if self._client else None
        if transport is None or not transport.is_active():
            local.close()
            return
        try:
            chan = transport.open_channel(
                "direct-tcpip", (self.cfg.remote_host, self.cfg.remote_port), peer, timeout=self.cfg.connect_timeout_s
            )
        except Exception as exc:
            log.warning("SSH channel open failed (%s)", type(exc).__name__)
            local.close()
            return

        def pump(src_recv, dst_send, closer) -> None:
            try:
                while True:
                    data = src_recv(65536)
                    if not data:
                        break
                    dst_send(data)
            except Exception:
                pass
            finally:
                closer()

        def close_both() -> None:
            for c in (chan, local):
                try:
                    c.close()
                except Exception:
                    pass

        t1 = threading.Thread(target=pump, args=(local.recv, chan.sendall, close_both), daemon=True)
        t2 = threading.Thread(target=pump, args=(chan.recv, local.sendall, close_both), daemon=True)
        t1.start()
        t2.start()
