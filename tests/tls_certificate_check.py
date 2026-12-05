from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

from infrastructure.stage_tls_certificate import stage


def make_certificate(host, directory):
    directory.mkdir()
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", f"/CN={host}", "-addext", f"subjectAltName=DNS:{host}",
         "-out", str(directory / "fullchain.pem"), "-keyout", str(directory / "privkey.pem")],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


class CertificateStagingTest(unittest.TestCase):
    def test_only_a_matching_certificate_pair_is_staged(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            host = "meetings.example.test"
            source = root / "source"
            alternate = root / "alternate"
            target = root / "versions"
            target.mkdir()
            make_certificate(host, source)
            make_certificate(host, alternate)
            previous = stage(host, source, target)
            self.assertEqual(stat.S_IMODE(previous.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((previous / "privkey.pem").stat().st_mode), 0o600)

            with self.assertRaises(subprocess.CalledProcessError):
                stage("different.example.test", source, target)
            (source / "privkey.pem").write_bytes((alternate / "privkey.pem").read_bytes())
            with self.assertRaises(ValueError):
                stage(host, source, target)
            self.assertEqual(list(target.iterdir()), [previous])
            self.assertNotEqual((previous / "privkey.pem").read_bytes(), (source / "privkey.pem").read_bytes())
