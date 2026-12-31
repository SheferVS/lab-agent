"""Молчащий клиент не запирает приём соединений (11466): LAB-VLAD 30.12.2026, 17:44–17:53.

Сервер — тот же, что поднимает main() (`agent.make_server`), TLS настоящий, клиенты — обычные сокеты. Контроль
`test_old_wrapping_is_blocked_by_one_silent` поднимает сервер по-старому и обязан показать запирание: не покажет —
молчун в этих тестах не тот, и остальные зелёные ничего не доказывают.
"""
import datetime as dt
import hashlib
import json
import logging
import os
import socket
import ssl
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import agent

TOKEN = "t" * 40


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "lab-agent-test")])
    now = dt.datetime.now(dt.timezone.utc)
    crt = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
           .serial_number(1).not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=1))
           .sign(key, hashes.SHA256()))
    d = tmp_path_factory.mktemp("cert")
    (d / "c.pem").write_bytes(crt.public_bytes(serialization.Encoding.PEM))
    (d / "k.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                serialization.NoEncryption()))
    return str(d / "c.pem"), str(d / "k.pem")


@pytest.fixture
def data(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setattr(agent, "CONFIG", {"token": TOKEN, "data_roots": str(root), "name": "ТЕСТ",
                                          "_config_path": str(tmp_path / "agent.ini")})
    return root


def run(server):
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return server.server_address[1]


@pytest.fixture
def port(cert, data):
    server = agent.make_server("127.0.0.1", 0, *cert)
    yield run(server)
    server.shutdown()
    server.server_close()


@pytest.fixture
def silent():
    """silent(port, n) — n клиентов открыли соединение и молчат."""
    opened = []

    def add(port, n=1):
        for _ in range(n):
            opened.append(socket.create_connection(("127.0.0.1", port), timeout=5))
        time.sleep(0.3)                                  # сервер успел их принять
        return opened
    yield add
    for s in opened:
        s.close()


def connect(port, timeout=5.0):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    return ctx.wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=timeout))


def ask(port, route, timeout=5.0, token=TOKEN):
    """(код, тело, секунды)"""
    t0 = time.monotonic()
    with connect(port, timeout) as s:
        s.sendall(f"GET {route} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {token}\r\n\r\n".encode())
        with s.makefile("rb") as f:
            raw = f.read()
    head, _, body = raw.partition(b"\r\n\r\n")
    return int(head.split()[1]), body, time.monotonic() - t0


def health(port):
    code, body, sec = ask(port, "/health")
    assert code == 200, body
    return json.loads(body), sec


def wait_for(cond, sec=5.0):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_old_wrapping_is_blocked_by_one_silent(cert, data, silent):
    server = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(*cert)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    port = run(server)
    assert health(port)[1] < 1
    opened = silent(port)
    with pytest.raises(OSError):                         # TimeoutError: рукопожатия никто не ведёт
        ask(port, "/health", timeout=2)
    opened[0].close()
    assert health(port)[1] < 3, "молчун ушёл — приём ожил"
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("n", [1, 20])
def test_health_is_fast_while_clients_are_silent(port, silent, n):
    silent(port, n)
    for _ in range(5):
        h, sec = health(port)
        assert sec < 1, f"{n} молчунов: /health за {sec:.2f} с"
    c = h["connections"]
    assert c["handshaking"] == n
    assert c["now"] == n + 1, "молчуны и сам этот запрос"
    assert c["handshake_failed"] == 0 and c["last_failed"] is None


def test_silent_client_is_dropped_by_deadline(port, silent, monkeypatch, caplog):
    monkeypatch.setattr(agent, "HANDSHAKE_TIMEOUT_SEC", 0.7)
    with caplog.at_level(logging.WARNING, logger="lab_agent"):
        s = silent(port)[0]
        assert s.recv(1) == b"", "сервер обязан закрыть соединение сам"
        assert wait_for(lambda: health(port)[0]["connections"]["now"] == 1)
    c = health(port)[0]["connections"]
    assert c["handshake_failed"] == 1 and c["handshaking"] == 0
    assert c["last_failed"]["reason"] == "клиент молчит"
    assert 0.6 <= c["last_failed"]["waited_sec"] <= 2
    lines = [r for r in caplog.records if "рукопожатие не состоялось" in r.getMessage()]
    assert len(lines) == 1 and lines[0].exc_info is None
    assert f"127.0.0.1:{s.getsockname()[1]}" in lines[0].getMessage()


def test_dripping_client_does_not_outlive_the_deadline(port, monkeypatch):
    """Предел — на всё рукопожатие: по байту раз в 0,2 с его не продлить."""
    monkeypatch.setattr(agent, "HANDSHAKE_TIMEOUT_SEC", 1.0)
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    t0 = time.monotonic()
    try:
        for b in b"\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03" + bytes(60):
            s.sendall(bytes([b]))
            time.sleep(0.2)
    except OSError:
        pass
    finally:
        s.close()
    assert time.monotonic() - t0 < 4


@pytest.mark.parametrize("n", [1, 20])
def test_running_download_survives(port, data, silent, monkeypatch, n):
    """Отдача идёт дольше обоих пределов, клиент читает с паузой — файл приходит целиком."""
    monkeypatch.setattr(agent, "HANDSHAKE_TIMEOUT_SEC", 0.5)
    monkeypatch.setattr(agent, "REQUEST_WAIT_SEC", 0.5)
    blob = os.urandom(1024 * 1024) * 48                  # больше буферов сокета: отдача встаёт на паузе клиента
    (data / "big.bin").write_bytes(blob)
    from urllib.parse import quote
    with connect(port, 20) as s:
        s.sendall(f"GET /file?path={quote(str(data / 'big.bin'))} HTTP/1.1\r\nHost: x\r\n"
                  f"Authorization: Bearer {TOKEN}\r\n\r\n".encode())
        with s.makefile("rb") as f:
            while f.readline() not in (b"\r\n", b""):
                pass
            got = f.read(1024 * 1024)
            silent(port, n)
            time.sleep(1.5)
            assert health(port)[1] < 1
            got += f.read()
    assert hashlib.sha256(got).digest() == hashlib.sha256(blob).digest()


def test_silent_after_handshake_is_dropped_too(port, monkeypatch):
    monkeypatch.setattr(agent, "REQUEST_WAIT_SEC", 0.7)
    with connect(port) as s:
        assert s.recv(1) == b""
    assert wait_for(lambda: health(port)[0]["connections"]["now"] == 1)
    assert health(port)[0]["connections"]["handshake_failed"] == 0


def test_log_lines_are_rate_limited(port, monkeypatch, caplog):
    def junk(n):
        for _ in range(n):
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(b"GET / HTTP/1.0\r\n\r\n")
                try:
                    while s.recv(1000):
                        pass
                except OSError:
                    pass
    with caplog.at_level(logging.WARNING, logger="lab_agent"):
        junk(12)
        assert wait_for(lambda: health(port)[0]["connections"]["handshake_failed"] == 12)
        lines = [r.getMessage() for r in caplog.records if "рукопожатие не состоялось" in r.getMessage()]
        assert len(lines) == 1, lines
        assert "не TLS" in lines[0]
        monkeypatch.setattr(agent, "HANDSHAKE_LOG_EVERY_SEC", 0)
        junk(1)
        assert wait_for(lambda: health(port)[0]["connections"]["handshake_failed"] == 13)
    last = [r.getMessage() for r in caplog.records if "рукопожатие не состоялось" in r.getMessage()][-1]
    assert "без строки: 11" in last and last.endswith("всего с запуска: 13")


def test_foreign_address_still_gets_403(port):
    """По этому ответу сервер узнаёт, что станция держит старый список адресов (lab_station_alive.ip_refused)."""
    agent.CONFIG["allow_ips"] = "203.0.113.10"
    code, body, _ = ask(port, "/station")
    assert (code, json.loads(body)) == (403, {"error": "forbidden"})
    assert ask(port, "/health")[0] == 200, "обновлятор ходит с этой же машины мимо списка"


def test_root_without_volume_is_absent_not_a_crash(port, data, monkeypatch):
    """LAB-2, 31.12.2026: буква M: без тома — WinError 87, /health отвечал 500 на каждый запрос."""
    real = Path.exists

    def exists(self, **kw):
        if self.name == "bez_toma":
            raise OSError(22, "Параметр задан неверно", str(self), 87)
        return real(self, **kw)
    monkeypatch.setattr(Path, "exists", exists)
    agent.CONFIG["data_roots"] = f"{data};{data.parent / 'bez_toma'}"
    roots = health(port)[0]["roots"]
    assert [r["exists"] for r in roots] == [True, False]
    assert "error" not in roots[0] and "Параметр задан неверно" in roots[1]["error"]
