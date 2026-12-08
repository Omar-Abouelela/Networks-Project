"""Create a short-lived TLS certificate for the Relay demo on local Wi-Fi."""

import argparse
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def common_name(value: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, value)])


def create_certificates(ip: IPv4Address, output: Path) -> str:
    """Issue one server certificate. Keep the CA signing key in memory only."""
    now = datetime.now(timezone.utc)
    starts = now - timedelta(minutes=10)
    expires = now + timedelta(days=7)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = common_name(f"Relay Demo CA ({ip})")
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(starts)
        .not_valid_after(expires)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    server_key = ec.generate_private_key(ec.SECP256R1())
    addresses = dict.fromkeys([ip, IPv4Address("127.0.0.1")])
    names = [x509.IPAddress(address) for address in addresses]
    names.append(x509.DNSName("localhost"))
    server = (
        x509.CertificateBuilder()
        .subject_name(common_name(str(ip)))
        .issuer_name(ca_name)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(starts)
        .not_valid_after(expires)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(True, False, False, False, False, False, False, False, False),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    # Avoid silently replacing a certificate that may already be installed on phones.
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    (output / "relay-demo-ca.cer").write_bytes(ca.public_bytes(serialization.Encoding.DER))
    (output / "relay-demo-ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    (output / "server-cert.pem").write_bytes(server.public_bytes(serialization.Encoding.PEM))
    key = server_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    (output / "server-key.pem").write_bytes(key)
    (output / "server-key.pem").chmod(0o600)
    return ca.fingerprint(hashes.SHA256()).hex(":")


def lan_ipv4(value: str) -> IPv4Address:
    try:
        address = IPv4Address(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Use the laptop's Wi-Fi IPv4 address from ipconfig.") from error
    if not address.is_private or address.is_loopback or address.is_unspecified or address.is_reserved:
        raise argparse.ArgumentTypeError("Use a private LAN address, such as 192.168.1.6.")
    return address


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ip", type=lan_ipv4, required=True, help="Wi-Fi address of the laptop hosting Relay")
    parser.add_argument("--out", type=Path, default=Path(".relay-tls"), help="New directory for the certificate files")
    args = parser.parse_args()
    try:
        fingerprint = create_certificates(args.ip, args.out)
    except FileExistsError:
        parser.error(f"{args.out} already exists. Reuse its certificate or choose a new directory with --out.")
    print(f"Phone certificate: {args.out / 'relay-demo-ca.cer'}")
    print(f"CA SHA-256 fingerprint: {fingerprint}")
    print("The certificate is valid for seven days. Keep server-key.pem on the host laptop.")


if __name__ == "__main__":
    main()
