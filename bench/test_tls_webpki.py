#!/usr/bin/env python3
"""Exercise the native TLS 1.3 client with OpenSSL certificates and a local HTTP/1.1 peer."""

import argparse
import os
import select
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
AES128 = "TLS_AES_128_GCM_SHA256"
AES256 = "TLS_AES_256_GCM_SHA384"
CHACHA = "TLS_CHACHA20_POLY1305_SHA256"
IP = "127.0.0.1"
IP6 = "2001:db8::1"
FIXTURES = ROOT / "bench/fixtures"
CLIENT = (FIXTURES / "tls_webpki.qq").read_text()


def vectors():
    import random

    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    rand = random.Random(8446).randbytes
    for key_size in (16, 32):
        for size in (0, 1, 15, 16, 17, 63, 64, 65, 1023, 16384, 16624):
            key, nonce, plain = rand(key_size), rand(12), rand(size)
            for ad_size in (0, 5, 16, 19):
                aad = rand(ad_size)
                ct = AESGCM(key).encrypt(nonce, plain, aad)
                yield 0, (key, nonce, aad, plain, ct[:-16], ct[-16:])

    def signed(kind, sk, msg, method):
        spki = sk.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        sig = sk.sign(msg, *method)
        wrong = sig[:-1] + bytes([sig[-1] ^ 1])
        return kind, (spki, msg, sig, wrong, b"", b"")

    def framed(scheme, sig):
        body = scheme.to_bytes(2, "big") + len(sig).to_bytes(2, "big") + sig
        return b"\x0f" + len(body).to_bytes(3, "big") + body

    def certificate_verify(sk, scheme, digest, transcript):
        spki = sk.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        payload = b" " * 64 + b"TLS 1.3, server CertificateVerify\0" + transcript

        def frame(mgf, salt):
            pad = padding.PSS(mgf=padding.MGF1(mgf), salt_length=salt)
            return framed(scheme, sk.sign(payload, pad, digest))

        n = digest.digest_size
        wrong = hashes.SHA384() if n == 32 else hashes.SHA256()
        return 8, (spki, transcript, frame(digest, n), frame(wrong, n), frame(digest, n - 1), frame(digest, n + 1))

    sha = hashes.SHA256()
    pss = padding.PSS(mgf=padding.MGF1(sha), salt_length=32)
    for exponent, bits in [(3, 2048), (65537, 2049), (65537, 3072), (65537, 4096)]:
        sk = rsa.generate_private_key(exponent, bits)
        for scheme, digest in ((0x0804, sha), (0x0805, hashes.SHA384()), (0x0806, hashes.SHA512())):
            for width in (32, 48):
                yield certificate_verify(sk, scheme, digest, rand(width))
        yield signed(1, sk, rand(130), (pss, sha))
        yield signed(2, sk, rand(1024), (padding.PKCS1v15(), sha))
        yield signed(6, sk, rand(111), (padding.PKCS1v15(), hashes.SHA384()))
        yield signed(7, sk, rand(112), (padding.PKCS1v15(), hashes.SHA512()))
    for kind, curve, digest in [(3, ec.SECP256R1(), sha), (4, ec.SECP384R1(), hashes.SHA384()),
                                (5, ec.SECP256R1(), hashes.SHA384()), (9, ec.SECP384R1(), sha)]:
        sk = ec.generate_private_key(curve)
        for length in (0, 130, 146, 1024):
            yield signed(kind, sk, rand(length), (ec.ECDSA(digest),))
        if kind in (3, 4):
            # CertificateVerify binds each key to a curve and digest, unlike X.509.
            scheme, other = (0x0403, 0x0503) if kind == 3 else (0x0503, 0x0403)
            wrong = hashes.SHA384() if kind == 3 else sha
            spki = sk.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
            for width in (32, 48):
                transcript = rand(width)
                msg = b" " * 64 + b"TLS 1.3, server CertificateVerify\0" + transcript
                sig = sk.sign(msg, ec.ECDSA(digest))
                cross = sk.sign(msg, ec.ECDSA(wrong))
                yield 8, (spki, transcript, framed(scheme, sig), framed(other, cross),
                          framed(scheme, cross), framed(other, sig))


def check_vectors(tmp, build):
    # Only the public key, message and signatures leave the Python signing process.
    corpus = tmp / "vectors.bin"
    with corpus.open("wb") as out:
        for count, (kind, fields) in enumerate(vectors(), 1):
            out.write(bytes([kind]))
            for field in fields:
                out.write(len(field).to_bytes(2, "big") + field)
    oracle = build("oracle", (FIXTURES / "tls_vectors.qq").read_text())
    subprocess.run([oracle, corpus], check=True, timeout=60)
    print(f"{count} cryptography vectors and their rejection controls passed", flush=True)


def openssl(*args):
    subprocess.run(["openssl", *args], check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.PIPE, timeout=20)


def keypair(name, curve=None, subject=None):
    spec = ["ec", "-pkeyopt", f"ec_paramgen_curve:{curve}"] if curve else ["rsa:2048"]
    if curve == "ed25519":
        spec = ["ed25519"]
    openssl("req", "-new", "-nodes", "-newkey", *spec, "-subj", f"/CN={subject or name}",
            "-keyout", name + ".key", "-out", name + ".csr")


def sign(name, issuer, usage, digest, pss=False, zero=False, csr=None):
    Path("extensions").write_text(usage + "\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n")
    opts = ["-sigopt", "rsa_padding_mode:pss", "-sigopt", "rsa_pss_saltlen:digest"] if pss else []
    opts += ["-set_serial", "0"] if zero else []
    signer = (["-CA", issuer + ".pem", "-CAkey", issuer + ".key", "-CAcreateserial"] if issuer
              else ["-signkey", name + ".key"])
    openssl("x509", "-req", "-in", (csr or name) + ".csr", "-days", "2", *(["-" + digest] if digest else []),
            *signer, *opts, "-extfile", "extensions", "-out", name + ".pem")


def certificates(*, large=False):
    ca = "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign"
    ee = "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n"
    for name, curve in (("rsa", None), ("p256", "prime256v1"), ("p384", "secp384r1")):
        keypair(name, curve)
        sign(name, None, ca, "sha256")
    for name in ("ed", "other-ed"):
        keypair(name, "ed25519", "ed")
        sign(name, None, ca, None)
    # During a CA rollover both roots can have the same subject. Try the signing key second.
    Path("rollover.pem").write_bytes(Path("other-ed.pem").read_bytes() + Path("ed.pem").read_bytes())
    keypair("ed-leaf", "ed25519")
    sign("ed-leaf", "ed", ee + "subjectAltName=IP:" + IP, None)
    openssl("verify", "-purpose", "sslserver", "-CAfile", "ed.pem", "-verify_ip", IP, "ed-leaf.pem")
    # Older locally distributed trust anchors may have a zero serial. Peer leaves may not.
    keypair("legacy", "prime256v1")
    sign("legacy", None, ca, "sha256", zero=True)
    for name in ("current-leaf", "zero-leaf"):
        keypair(name, "prime256v1")
        sign(name, "legacy", ee + "subjectAltName=IP:" + IP, "sha256", zero=name == "zero-leaf")
    openssl("verify", "-purpose", "sslserver", "-CAfile", "legacy.pem", "-verify_ip", IP, "current-leaf.pem")
    keypair("rsa-leaf")
    ip_leaf = ee + "subjectAltName=DNS:localhost,DNS:service.example.test,IP:" + IP
    sign("rsa-leaf", "rsa", ip_leaf, "sha256", pss=True)
    if large:
        # A noncritical extension under the example enterprise number spans at least three TLS records.
        padding = "1.3.6.1.4.1.32473.1=ASN1:UTF8String:" + "x" * 32768
        keypair("large")
        sign("large", "rsa", ip_leaf + "\n" + padding, "sha256", pss=True)
    keypair("ec-leaf", "prime256v1")
    sign("ec-leaf", "p256", ee + "subjectAltName=DNS:localhost,IP:" + IP6, "sha256")
    keypair("cross-curve", "prime256v1")
    sign("cross-curve", "p384", ee + "subjectAltName=IP:" + IP, "sha256")
    openssl("verify", "-purpose", "sslserver", "-CAfile", "p384.pem", "-verify_ip", IP, "cross-curve.pem")
    keypair("p384-leaf", "secp384r1")
    sign("p384-leaf", "p384", ee + "subjectAltName=IP:" + IP, "sha384")
    for digest in ("sha384", "sha512"):
        keypair(digest, "prime256v1")
        sign(digest, "rsa", ee + "subjectAltName=IP:" + IP, digest)
        name = "pss-" + digest
        keypair(name)
        sign(name, "rsa", ee + "subjectAltName=IP:" + IP + ",DNS:*.edge.example", digest, pss=True)
        openssl("verify", "-purpose", "sslserver", "-CAfile", "rsa.pem", "-verify_ip", IP, name + ".pem")
    # Include two P-384 issuer signatures and a P-256 leaf signature.
    keypair("upper", "secp384r1")
    names = "permitted;IP:127.0.0.0/255.0.0.0,permitted;DNS:.example.test,excluded;DNS:blocked.example.test"
    sign("upper", "p384", ca + "\nnameConstraints=critical," + names, "sha384")
    keypair("lower", "prime256v1")
    issuing = ca.replace("CA:TRUE", "CA:TRUE,pathlen:0")
    sign("lower", "upper", issuing, "sha384")
    keypair("chain", "prime256v1")
    sign("chain", "lower", ee + "subjectAltName=DNS:node.example.test,IP:" + IP, "sha256")
    # Same issuing key and subject. Only the intermediate's alternative name is excluded.
    sign("blocked", "upper", issuing + "\nsubjectAltName=DNS:blocked.example.test", "sha384", csr="lower")
    # A second certificate for upper has insufficient path length to issue lower.
    sign("short", "p384", issuing, "sha384", csr="upper")
    keypair("bridge", "prime256v1")
    sign("bridge", "p384", ca, "sha512")
    sign("wide", "bridge", issuing, "sha512", csr="lower")
    leaf = Path("chain.pem").read_bytes()
    for name, order in [("chain", ("lower", "upper")), ("scrambled", ("upper", "p256", "lower")),
                        ("denied", ("blocked", "upper")), ("limited", ("short", "p256", "lower")),
                        ("ec512", ("wide", "bridge"))]:
        extra = b"".join(Path(part + ".pem").read_bytes() for part in order)
        expected = {"limited": b"error 25", "denied": b"error 48"}.get(name)
        Path("issuers.pem").write_bytes(extra)
        Path(name + ".pem").write_bytes(leaf + extra)
        if name != "chain":
            Path(name + ".key").symlink_to("chain.key")
        try:
            openssl("verify", "-purpose", "sslserver", "-CAfile", "p384.pem", "-untrusted", "issuers.pem",
                    "-verify_ip", IP, name + ".pem")
        except subprocess.CalledProcessError as err:
            if expected is None or expected not in err.stderr:
                raise
        else:
            if expected:
                raise AssertionError(f"OpenSSL should reject the {name} path")
    Path("indexed").mkdir()
    Path("indexed/root.pem").write_bytes(b"# Local CA\n" + Path("rsa.pem").read_bytes() + b"# End of CA file\n")
    openssl("rehash", "indexed")
    Path("roots").symlink_to("indexed", target_is_directory=True)
    openssl("verify", "-purpose", "sslserver", "-CApath", "indexed", "-verify_ip", IP, "rsa-leaf.pem")
    openssl("verify", "-purpose", "sslserver", "-CAfile", "p256.pem", "-verify_hostname", "localhost", "ec-leaf.pem")


def server_context(leaf, negotiate=False):
    import ssl

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(leaf.with_suffix(".pem"), leaf.with_suffix(".key"))
    if negotiate:
        context.set_alpn_protocols(["h2", "http/1.1"])
    return context


def pooled(binary, tmp):
    from contextlib import ExitStack

    names = []
    default_ctx = server_context(tmp / "rsa-leaf", negotiate=True)
    override_ctx = server_context(tmp / "ec-leaf")
    for context in (default_ctx, override_ctx):
        context.sni_callback = lambda peer, name, ctx: names.append(name)
    roots = tmp / "pool-ca.pem"
    common_ca = (tmp / "p384.pem").read_bytes()
    default_roots = (tmp / "rsa.pem").read_bytes() + common_ca
    override_roots = common_ca + (tmp / "p256.pem").read_bytes()
    roots.write_bytes(default_roots)
    with ExitStack() as stack:
        listeners = []
        for _ in range(3):
            listener = stack.enter_context(socket.socket())
            listener.bind((IP, 0))
            listener.listen(2)
            listener.settimeout(7)
            listeners.append(listener)
        # Two hosts on one port, two routes to localhost and two more ports on the same IP.
        listeners = [listeners[0]] * 2 + listeners
        hosts = [IP, "localhost", "localhost", IP, IP]
        authorities = [f"{h}:{s.getsockname()[1]}" for h, s in zip(hosts, listeners)]
        urls = [f"https://{a}" for a in authorities]
        escaped = urls[2].replace("localhost", "localhos%74", 1)

        def accept(i):
            raw, _ = listeners[i].accept()
            raw.settimeout(7)
            context = override_ctx if i == 2 else default_ctx
            peer = stack.enter_context(context.wrap_socket(raw, server_side=True))
            if peer.selected_alpn_protocol() != (None if i == 2 else "http/1.1"):
                raise AssertionError("unexpected HTTPS protocol selection")
            return peer

        child = subprocess.Popen([binary, roots, *urls[:2], escaped, *urls[3:], urls[2]])
        try:
            peers = [None] * len(authorities)
            # Reuse the first socket so insertion order and last use select different peers.
            for i in (3, 0, 1, 2, 3, 4):
                if peers[i] is None:
                    peers[i] = accept(i)
                # Only the third peer uses the override CA. The next dial waits for this response.
                if i in (1, 2):
                    pending = roots.with_suffix(".new")
                    pending.write_bytes(override_roots if i == 1 else default_roots)
                    pending.replace(roots)
                one_exchange(peers[i], b"POST", b"/upload", authorities[i].encode())
            ready, _, _ = select.select(peers[:4], [], [], 7)
            if ready != [peers[0]] or peers[0].recv(1):
                raise AssertionError("pool must retire the least recently used connection")
            for i in range(len(peers) - 1, 0, -1):
                one_exchange(peers[i], b"GET", b"/?x=1", authorities[i].encode(), keep=i <= 2)
            for peer in peers[1:]:
                peer.suppress_ragged_eofs = False
                if peer.recv(1):
                    raise AssertionError("unexpected data at pool shutdown")
            peer = accept(0)
            with peer.makefile("rb") as src:
                if src.readline(512) != b"POST / HTTP/1.1\r\n":
                    raise AssertionError("expected POST on a fresh connection")
                while src.readline(4096) not in (b"", b"\r\n"):
                    pass
                if src.read(4) != b"once":
                    raise AssertionError("missing POST payload")
            peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nx")
            peer.close()
            if child.wait(timeout=8) or names != [None, None, "localhost", "localhost", None, None]:
                raise AssertionError(f"unexpected pool SNI {names!r} or client status {child.returncode}")
            if select.select(listeners, [], [], 0)[0]:
                raise AssertionError("unexpected retry after incomplete POST response")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    print("HTTPS origin isolation, CA rotation, eviction, reuse, response framing and no retry passed", flush=True)


def one_exchange(peer, verb, route, authority, keep=False, large=False, reader=None):
    from contextlib import nullcontext

    status, answer = (b"201 Created", b"created") if verb == b"POST" else (b"200 OK", b"verified")
    with nullcontext(reader) if reader is not None else peer.makefile("rb") as src:
        if src.readline(512).split() != [verb, route, b"HTTP/1.1"]:
            raise AssertionError("unexpected method or target")
        headers = {}
        while (line := src.readline(4096)) != b"\r\n":
            name, value = line.split(b":", 1)
            headers[name.lower()] = value.strip()
        if headers.get(b"host") != authority:
            raise AssertionError("connection address replaced the HTTP Host field")
        if verb == b"POST":
            if headers.get(b"connection", b"").lower() != b"keep-alive":
                raise AssertionError("missing keep-alive")
            body = bytes(i % 251 for i in range(65537)) if large else b"hello"
            if (headers.get(b"authorization") != b"Example local"
                    or headers.get(b"content-length") != str(len(body)).encode()):
                raise AssertionError("incorrect POST headers")
            if src.read(len(body)) != body:
                raise AssertionError("incorrect POST body")
            tail = b"Connection: keep-alive\r\n"
            if large:
                # Each HTTP chunk spans multiple TLS records. Reuse the connection after the terminator.
                peer.sendall(b"HTTP/1.1 " + status + b"\r\n" + tail + b"Transfer-Encoding: chunked\r\n\r\n")
                for part in (body[:16385], body[16385:]):
                    peer.sendall(b"%x\r\n%s\r\n" % (len(part), part))
                peer.sendall(b"0\r\n\r\n")
                return
        else:
            if b"authorization" in headers or headers.get(b"x-check") != b"ok":
                raise AssertionError("request headers leaked across exchanges")
            tail = b"" if keep else b"Connection: close\r\nX-Request: 2\r\n"
        peer.sendall(b"HTTP/1.1 " + status + b"\r\n" + tail + b"Content-Length: "
                     + str(len(answer)).encode() + b"\r\n\r\n" + answer)


def serve(binary, suite, leaf, ca, host, expected, group="", mode="dial", alpn=""):
    import ssl
    expected_sni = [None if host in (IP, IP6) else host.removesuffix(".")]
    context = server_context(Path(leaf), negotiate=expected != "missing")
    alerts = [] if hasattr(context, "_msg_callback") else None
    if expected == "missing" and alerts is not None:
        def trace(peer, direction, version, content, kind, data):
            if direction == "read" and content == 21:
                alerts.append(data)
        context._msg_callback = trace
    if expected == "optional":
        context.verify_mode = ssl.CERT_OPTIONAL
    names = []
    context.sni_callback = lambda peer, name, ctx: names.append(name)
    with socket.socket() as listener:
        listener.bind((IP, 0))
        listener.listen(1)
        listener.settimeout(8)
        port = str(listener.getsockname()[1])
        if expected == "missing" and mode == "dial":
            for path in (ca, "absent.pem"):
                subprocess.run([binary, host, port, path, "oversized", mode, "x" * 256], check=True, timeout=8)
            if select.select([listener], [], [], 0)[0]:
                raise AssertionError("oversized ALPN triggered a TCP connection")
        child = subprocess.Popen([binary, host, port, ca, expected, mode, alpn])
        try:
            raw, _ = listener.accept()
            with raw:
                raw.settimeout(8)
                try:
                    peer = context.wrap_socket(raw, server_side=True)
                except (ssl.SSLError, ConnectionError) as exc:
                    if expected == "missing":
                        fatal = alerts == [bytes((2, 40))] if alerts is not None else (
                            getattr(exc, "reason", "") or "").endswith("ALERT_HANDSHAKE_FAILURE")
                        if not fatal:
                            raise AssertionError("expected fatal handshake_failure") from exc
                    elif expected != "reject":
                        raise
                else:
                    with peer:
                        if peer.selected_alpn_protocol() != (alpn or None):
                            raise AssertionError("ALPN selection differs from the requested protocol")
                        if expected in ("reject", "missing") or peer.cipher()[0] != suite:
                            raise AssertionError(f"unexpected TLS handshake with {peer.cipher()[0]}")
                        if expected == "optional" and peer.getpeercert(binary_form=True) is not None:
                            raise AssertionError("the client should send an empty certificate list")
                        if not alpn:
                            name = f"[{host}]" if host == IP6 else host
                            authority = f"{name}:{port}".encode()
                            with peer.makefile("rb") as src:
                                one_exchange(peer, b"POST", b"/upload", authority, large=mode == "connected", reader=src)
                                one_exchange(peer, b"GET", b"/status", authority, reader=src)
            if child.wait(timeout=8) or names != expected_sni * (2 if group == "P-256" else 1):
                raise AssertionError(f"unexpected SNI {names!r} or client status {child.returncode}")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    print(suite if mode == "dial" else f"{mode} {suite}", leaf, ca, host, expected, *([alpn] if alpn else []), "ok")


def build_fixture(name, source, qq, target, std, cwd):
    path = cwd / f"{name}.qq"
    path.write_text(source)
    binary = cwd / name
    env = {"PATH": os.environ.get("PATH", os.defpath), "QQ_STD": str(std.resolve()), "QQ_NO_CACHE": "1"}
    if target == "native":
        subprocess.run([qq.resolve(), "build", "--release", "-t", target, "-o", binary, path],
                       cwd=cwd, env=env, check=True, timeout=90)
    else:
        # The isolated server runs with Python -I and never imports build helpers.
        from direct_host import build_verified, canonical_target
        build_verified(qq.resolve(), canonical_target(target), path, binary, "--release",
                       cwd=cwd, env=env, timeout=90)
    return binary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--target", default="native")
    parser.add_argument("--cryptography", action="store_true", help="also compare fresh AES-GCM, RSA and ECDSA vectors")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="tls-http-") as folder:
        tmp = Path(folder)

        def build(name, source):
            return build_fixture(name, source, args.qq, args.target, ROOT / "std", tmp)

        if args.cryptography:
            check_vectors(tmp, build)
        binary = build("client", CLIENT)
        here = Path.cwd()
        try:
            os.chdir(tmp)
            certificates()
        finally:
            os.chdir(here)
        pooled(build("pooled", (FIXTURES / "http_tls_pool.qq").read_text()), tmp)
        for suite, leaf, ca, host, result, *group in [
            (AES256, "ed-leaf", "ed.pem", IP, "accept"),
            (AES128, "ed-leaf", "other-ed.pem", IP, "reject"),
            (AES256, "ed-leaf", "rollover.pem", IP, "accept"),
            (AES128, "scrambled", "p384.pem", IP, "accept"),
            (AES128, "scrambled", "p256.pem", IP, "reject"),
            (AES128, "limited", "p384.pem", IP, "reject"),
            (AES256, "rsa-leaf", "roots", IP, "accept"),
            (AES256, "cross-curve", "p384.pem", IP, "accept"),
            (AES128, "current-leaf", "legacy.pem", IP, "accept"),
            (AES128, "zero-leaf", "legacy.pem", IP, "reject"),
            (AES128, "ec-leaf", "p256.pem", "localhost", "optional"),
            (AES256, "rsa-leaf", "rsa.pem", IP, "optional"),
            (AES128, "pss-sha384", "rsa.pem", IP, "accept"),
            (AES256, "pss-sha512", "rsa.pem", IP, "accept"),
            (AES128, "p384-leaf", "p384.pem", IP, "accept"),
            (AES256, "p384-leaf", "p384.pem", IP, "accept"),
            (AES128, "sha384", "rsa.pem", IP, "accept"),
            (CHACHA, "sha512", "rsa.pem", IP, "accept"),
            (AES128, "rsa-leaf", "rsa.pem", IP, "accept", "X25519"),
            (AES128, "rsa-leaf", "rsa.pem", IP, "accept", "P-256"),
            (AES128, "ec-leaf", "p256.pem", "localhost", "accept", "X25519", "h2"),
            (AES256, "ec-leaf", "p256.pem", "localhost", "accept", "P-256", "h2"),
            (AES128, "ec-leaf", "p256.pem", "localhost", "missing", "P-256", "h2"),
            # Both sockets use IPv4 loopback. Only the EC leaf covers the IPv6 identity.
            (AES256, "ec-leaf", "p256.pem", IP6, "accept", "P-256"),
            (AES128, "rsa-leaf", "rsa.pem", IP6, "reject"),
            (AES256, "rsa-leaf", "rsa.pem", "service.example.test", "accept", "P-256"),
            (AES256, "pss-sha512", "rsa.pem", "node.edge.example.", "accept", "P-256"),
            (AES128, "rsa-leaf", "p256.pem", IP, "reject", "P-256"),
            (AES256, "rsa-leaf", "indexed", IP, "accept"),
            (AES128, "rsa-leaf", "rsa.pem", "service.example.test", "accept"),
            (AES128, "rsa-leaf", "rsa.pem", "other.example.test", "reject"),
            (CHACHA, "ec-leaf", "p256.pem", "localhost", "accept"),
            (AES256, "chain", "p384.pem", IP, "accept"),
            (AES128, "ec512", "p384.pem", IP, "accept"),
            (AES128, "denied", "p384.pem", IP, "reject"),
            (AES128, "rsa-leaf", "p256.pem", IP, "reject"),
            (AES256, "ec-leaf", "p256.pem", IP, "reject"),
        ]:
            # Python's ssl module has no portable TLS 1.3 cipher setter. Start a fresh OpenSSL context.
            conf = tmp / "tls.cnf"
            conf.write_text("openssl_conf=app\n[app]\nssl_conf=ssl\n[ssl]\nsystem_default=policy\n"
                            f"[policy]\nCiphersuites={suite}\n" + (f"Groups={group[0]}\n" if group else ""))
            if leaf.startswith("pss-"):
                with conf.open("a") as policy:
                    policy.write(f"SignatureAlgorithms=rsa_pss_rsae_{leaf[4:]}\n")
            modes = ("dial", "connected") if group or host == "other.example.test" else ("dial",)
            for mode in modes:
                subprocess.run([sys.executable, "-I", "-B", "-S", Path(__file__).resolve(), "--serve",
                                binary, suite, leaf, ca, host, result, group[0] if group else "", mode, *group[1:]], cwd=tmp, timeout=25, check=True,
                               env={"PATH": os.environ.get("PATH", os.defpath), "OPENSSL_CONF": str(conf)})


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        serve(*sys.argv[2:])
    else:
        main()
