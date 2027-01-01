#!/usr/bin/env python3
"""Smoke-test HTTP TLS handshakes through Stage 0 and Selfhost native runs."""
from __future__ import annotations

import argparse
from http.client import parse_headers
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

from test_tls_webpki import AES128, CLIENT, FIXTURES, IP, keypair, server_context, sign

ROOT = Path(__file__).resolve().parents[1]


def make_certificates(tmp: Path) -> None:
    os.chdir(tmp)
    ca = "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign"
    leaf = ("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
            "extendedKeyUsage=serverAuth\nsubjectAltName=IP:" + IP)
    keypair("root", "prime256v1")
    sign("root", None, ca, "sha256")
    keypair("leaf", "prime256v1")
    sign("leaf", "root", leaf, "sha256")


def run_handshake(server: Path, binary: Path, temp: Path, host: str, result: str) -> None:
    config = temp / f"{result}.cnf"
    config.write_text("openssl_conf=app\n[app]\nssl_conf=ssl\n[ssl]\nsystem_default=policy\n"
                      f"[policy]\nCiphersuites={AES128}\n", encoding="utf-8")
    environment = {"PATH": os.environ.get("PATH", os.defpath), "OPENSSL_CONF": str(config)}
    subprocess.run(
        [sys.executable, "-I", "-B", str(server), "--serve", str(binary), AES128,
         "leaf", "root.pem", host, result],
        cwd=temp,
        env=environment,
        check=True,
        timeout=25,
    )


def run_conditional(binary: Path, temp: Path) -> None:
    context = server_context(temp / "leaf", negotiate=True)
    with socket.socket() as listener:
        listener.bind((IP, 0))
        listener.listen(1)
        listener.settimeout(8)
        authority = f"{IP}:{listener.getsockname()[1]}"
        tag = f'"{authority}"'
        length = f"Content-Length: {len(tag)}\r\n"
        replies = (
            ("HEAD", None, f"200 OK\r\nETag: {tag}\r\n\r\n"),
            ("GET", [tag], f"304 Not Modified\r\nETag: {tag}\r\n{length}\r\n"),
            ("GET", None, f"200 OK\r\n{length}Connection: close\r\n\r\n{tag}"),
        )
        child = subprocess.Popen([binary, temp / "root.pem", f"https://{authority}/item"])
        try:
            raw, _ = listener.accept()
            listener.close()
            with raw:
                raw.settimeout(8)
                with context.wrap_socket(raw, server_side=True) as peer, peer.makefile("rb") as src:
                    for method, expected, response in replies:
                        if src.readline(512) != f"{method} /item HTTP/1.1\r\n".encode():
                            raise AssertionError("expected three requests on one connection")
                        headers = parse_headers(src)
                        if (headers.get_all("Host") != [authority]
                                or headers.get_all("If-None-Match") != expected):
                            raise AssertionError("wrong conditional request headers")
                        peer.sendall(f"HTTP/1.1 {response}".encode())
            if status := child.wait(timeout=8):
                raise AssertionError(f"conditional HTTPS client exited with {status}")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target" / "release" / "qqc")
    args = parser.parse_args()
    env = {**os.environ, "QQ_STD": str(ROOT / "std")}
    with tempfile.TemporaryDirectory(prefix="qq_tls_native_") as folder:
        temp = Path(folder)
        source = temp / "client.qq"
        source.write_text(CLIENT, encoding="utf-8")
        server = Path(__import__("test_tls_webpki").__file__).resolve()
        original = Path.cwd()
        try:
            make_certificates(temp)
        finally:
            os.chdir(original)
        for label, compiler in (("Stage 0", args.qqc), ("Selfhost", args.qq)):
            binary = temp / f"{label.lower().replace(' ', '_')}_client"
            conditional = binary.with_name(binary.name + "_conditional")
            for path, output in ((source, binary), (FIXTURES / "http_tls_conditional.qq", conditional)):
                subprocess.run(
                    [str(compiler.resolve()), "build", "--release", "-t", "native", "-o", str(output), str(path)],
                    cwd=ROOT,
                    env=env,
                    check=True,
                    timeout=90,
                )
            run_handshake(server, binary, temp, IP, "accept")
            run_handshake(server, binary, temp, "wrong.example.test", "reject")
            run_conditional(conditional, temp)
            print(f"PASS {label} native HTTP TLS accept and hostname rejection", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
