"""Validate and stage a certificate pair for the isolated HTTPS service."""

import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile


def openssl(*arguments: str) -> bytes:
    return subprocess.check_output(["openssl", *arguments], stderr=subprocess.PIPE)


def stage(host: str, source: Path, destination: Path) -> Path:
    directory = Path(tempfile.mkdtemp(prefix="tls-", dir=destination.resolve(strict=True)))
    certificate = directory / "fullchain.pem"
    private_key = directory / "privkey.pem"
    try:
        for target in (certificate, private_key):
            shutil.copyfile(source / target.name, target)
            target.chmod(0o644 if target == certificate else 0o600)

        # Check the hostname and expiry here. Public trust is checked at the HTTPS endpoint.
        openssl(
            "verify", "-partial_chain", "-trusted", str(certificate),
            "-purpose", "sslserver", "-verify_hostname", host, str(certificate),
        )
        certificate_key = openssl("x509", "-in", str(certificate), "-pubkey", "-noout")
        key_public_part = openssl("pkey", "-in", str(private_key), "-passin", "pass:", "-pubout")
        if certificate_key != key_public_part:
            raise ValueError("The certificate and private key do not match")
    except Exception:
        shutil.rmtree(directory)
        raise
    return directory


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hostname")
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        candidate = stage(args.hostname, args.source, args.destination)
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"Certificate validation failed: {error.stderr.decode(errors='replace').strip()}\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"Certificate staging failed: {error}\n")
    print(candidate)
