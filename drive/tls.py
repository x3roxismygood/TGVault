import os
import secrets
import ssl
import tempfile
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address, ip_network
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from .database import local_key

PEM = serialization.Encoding.PEM


def certificate(subject, key, now, days):
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, subject)])
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=days))
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False
        )
    )


def private_key(key, password):
    return key.private_bytes(
        PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(password),
    )


def authority(directory, now, networks):
    path = directory / "authority.key"
    password = local_key(directory, create=not path.exists()).encode()
    if path.exists():
        pem = path.read_bytes()
        ca = x509.load_pem_x509_certificate(pem)
        key = serialization.load_pem_private_key(pem, password)
        if ca.public_key() != key.public_key() or ca.not_valid_after_utc <= now:
            raise ValueError
        return ca, key

    key = ec.generate_private_key(ec.SECP256R1())
    name = "TGVault " + secrets.token_hex(6)
    allowed = [x509.DNSName("localhost"), x509.IPAddress(ip_network("::1/128"))]
    allowed.extend(x509.IPAddress(net) for net in networks)
    ca = (
        certificate(name, key, now, 3650)
        .issuer_name(x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)]))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False),
            True,
        )
        .add_extension(x509.NameConstraints(allowed, None), True)
        .sign(key, hashes.SHA256())
    )
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as file:
        file.write(ca.public_bytes(PEM))
        file.write(private_key(key, password))
    os.replace(file.name, path)
    return ca, key


def context(directory, setup, ips, networks):
    now = datetime.now(UTC)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if setup == "manual":
        path = directory / "cert.pem"
        cert = x509.load_pem_x509_certificate(path.read_bytes())
        if not cert.not_valid_before_utc <= now < cert.not_valid_after_utc:
            raise ValueError
        ctx.load_cert_chain(path, directory / "key.pem", password=b"")
        return ctx, None
    if setup != "auto":
        raise ValueError
    directory.mkdir(mode=0o700, exist_ok=True)
    ca, signing = authority(directory, now, networks)
    key = ec.generate_private_key(ec.SECP256R1())
    names = [x509.DNSName("localhost")]
    names.extend(
        x509.IPAddress(ip) for ip in (ip_address("127.0.0.1"), ip_address("::1"), *ips)
    )
    cert = (
        certificate("TGVault", key, now, 90)
        .issuer_name(ca.subject)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(signing.public_key()),
            False,
        )
        .add_extension(x509.SubjectAlternativeName(names), False)
        .add_extension(
            x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]), False
        )
        .sign(signing, hashes.SHA256())
    )
    password = secrets.token_bytes(32).hex().encode()
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as file:
        file.write(cert.public_bytes(PEM))
        file.write(private_key(key, password))
    try:
        ctx.load_cert_chain(file.name, password=password)
    finally:
        Path(file.name).unlink()
    return ctx, ca.public_bytes(PEM)
