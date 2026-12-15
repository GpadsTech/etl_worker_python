"""Consulta direta à NASA POWER e falhas simuladas (NASA ou banco fora do ar), sem rede."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import date
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse

import psycopg2

from app.connectors.nasa_power_download import (
    NasaPowerDownloader, NasaPowerRequestRefused, NasaPowerUnavailable, query_url,
)
from app.operations.nasa_power import main

FIXTURE = Path("tests/fixtures/nasa_power_recife_20261101_20261107_utc.json")
START, END = "20261101", "20261107"


class FakeResponse:
    def __init__(self, content, status=200, url="https://power.larc.nasa.gov/api/x"):
        self.content, self.status, self.url = content, status, url

    def geturl(self):
        return self.url

    def read(self, size=-1):
        return self.content if size < 0 else self.content[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code, body=b""):
    return urllib.error.HTTPError("https://power.larc.nasa.gov/api/x", code, "erro", {},
                                  io.BytesIO(body))


class FakeOpener:
    """Responde em sequência: exceção para levantar ou FakeResponse para devolver."""

    def __init__(self, *outcomes):
        self.outcomes, self.requests = list(outcomes), []

    def open(self, request, timeout):
        self.requests.append(request.full_url)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class TestNasaPowerDownload(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name) / "nasa"
        self.sleeps = []

    def downloader(self, *outcomes):
        self.opener = FakeOpener(*outcomes)
        return NasaPowerDownloader(self.folder, opener=self.opener, sleep=self.sleeps.append)

    def files(self):
        return sorted(path.name for path in self.folder.iterdir()) if self.folder.exists() else []

    def test_query_url_is_utc_with_only_the_two_variables(self):
        url = query_url(-8.059, -34.951, START, END)
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertTrue(url.startswith("https://power.larc.nasa.gov/api/temporal/daily/point?"))
        self.assertEqual(query["time-standard"], ["UTC"])
        self.assertEqual(query["parameters"], ["PRECTOTCORR,T2M"])
        self.assertEqual((query["start"], query["end"]), ([START], [END]))

    def test_query_limits_are_checked_before_calling_the_api(self):
        today = date(2026, 12, 15)
        for args in ((91, 0, START, END), (0, 181, START, END), (0, 0, "2026-11-01", END),
                     (0, 0, END, START), (0, 0, "20261001", "20261201"),
                     (0, 0, "20261214", "20261216")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                query_url(*args, today=today)

    def test_successful_fetch_saves_the_validated_file(self):
        content = FIXTURE.read_bytes()
        path = self.downloader(FakeResponse(content)).fetch(-8.059, -34.951, START, END)
        self.assertEqual(path.read_bytes(), content)
        self.assertTrue(path.name.startswith("nasa_power_-8.059_-34.951_20261101_20261107_utc_"))
        self.assertEqual(self.files(), [path.name])  # nenhum .part sobrando

    def test_temporary_failure_is_retried_then_succeeds(self):
        downloader = self.downloader(http_error(503), FakeResponse(FIXTURE.read_bytes()))
        path = downloader.fetch(-8.059, -34.951, START, END)
        self.assertTrue(path.exists())
        self.assertEqual((len(self.opener.requests), self.sleeps), (2, [1]))

    def test_unavailable_after_limited_attempts_with_clear_message(self):
        cases = [
            ((http_error(503),) * 3, "HTTP 503, 3 tentativa"),
            ((http_error(429),) * 3, "HTTP 429, 3 tentativa"),
            ((socket.timeout("lento"),) * 3, "tempo esgotado, 3 tentativa"),
            ((urllib.error.URLError(OSError("dns")),) * 3, "sem conexão com o servidor, 3 tentativa"),
        ]
        for outcomes, expected in cases:
            with self.subTest(expected=expected):
                self.sleeps.clear()
                with self.assertRaises(NasaPowerUnavailable) as caught:
                    self.downloader(*outcomes).fetch(-8.059, -34.951, START, END)
                self.assertIn("NASA POWER indisponível agora", str(caught.exception))
                self.assertIn(expected, str(caught.exception))
                self.assertEqual(len(self.opener.requests), 3)
                self.assertEqual(self.files(), [])

    def test_maintenance_page_or_wrong_period_is_not_saved(self):
        other_period = json.loads(FIXTURE.read_text(encoding="utf-8"))
        other_period["header"]["end"] = "20261106"
        for content in (b"<html>Under maintenance</html>", json.dumps(other_period).encode()):
            with self.subTest(content=content[:20]):
                with self.assertRaises(NasaPowerUnavailable) as caught:
                    self.downloader(FakeResponse(content)).fetch(-8.059, -34.951, START, END)
                self.assertIn("NASA POWER indisponível agora", str(caught.exception))
                self.assertEqual(len(self.opener.requests), 1)  # repetir não ajuda
                self.assertEqual(self.files(), [])

    def test_refused_query_shows_nasa_message_without_retry(self):
        body = json.dumps({"messages": ["Start date is after end date"]}).encode()
        with self.assertRaises(NasaPowerRequestRefused) as caught:
            self.downloader(http_error(422, body)).fetch(-8.059, -34.951, START, END)
        self.assertIn("HTTP 422", str(caught.exception))
        self.assertIn("Start date is after end date", str(caught.exception))
        self.assertEqual(len(self.opener.requests), 1)

    def test_failure_keeps_files_already_saved(self):
        self.folder.mkdir(parents=True)
        saved = self.folder / "ja_salvo.json"
        saved.write_bytes(FIXTURE.read_bytes())
        with self.assertRaises(NasaPowerUnavailable):
            self.downloader(*(http_error(503),) * 3).fetch(-8.059, -34.951, START, END)
        self.assertEqual(saved.read_bytes(), FIXTURE.read_bytes())
        self.assertEqual(self.files(), ["ja_salvo.json"])


class TestNasaPowerCommandFailures(unittest.TestCase):
    """O comando mostra uma mensagem curta, termina com código 2 e não toca no que existe."""

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["nasa_power", *argv]), \
                redirect_stdout(out), redirect_stderr(err):
            with self.assertRaises(SystemExit) as caught:
                main()
        return caught.exception.code, out.getvalue(), err.getvalue()

    def test_nasa_unavailable_message_and_database_never_opened(self):
        failing = NasaPowerUnavailable("NASA POWER indisponível agora (HTTP 503, 3 tentativa(s)).")
        with patch("app.operations.nasa_power.NasaPowerDownloader") as downloader, \
                patch("app.database.connection.DatabaseConnection") as database:
            downloader.return_value.fetch.side_effect = failing
            code, _, err = self.run_main("--fetch", "--latitude", "-8.059", "--longitude",
                                         "-34.951", "--start", START, "--end", END, "--load")
        self.assertEqual(code, 2)
        self.assertIn("ERRO: NASA POWER indisponível agora (HTTP 503", err)
        self.assertIn("os dados já salvos continuam disponíveis", err)
        self.assertNotIn("Traceback", err)
        database.assert_not_called()

    def test_database_unavailable_keeps_file_and_explains_how_to_repeat(self):
        down = psycopg2.OperationalError("connection to server failed: tenant/user not found")
        with patch("app.database.connection.DatabaseConnection") as database:
            database.return_value.exclusive.side_effect = down
            database.return_value.connect.side_effect = down
            code, _, err = self.run_main("--file", str(FIXTURE), "--load")
        self.assertEqual(code, 2)
        self.assertIn("ERRO: Banco de dados indisponível", err)
        self.assertIn("tenant/user not found", err)
        self.assertIn("as linhas já gravadas não foram alteradas", err)
        self.assertIn(f'--file "{FIXTURE}" --load', err)
        self.assertNotIn("Traceback", err)
        self.assertTrue(FIXTURE.exists())

    def test_fetched_file_is_kept_when_database_is_down(self):
        down = psycopg2.OperationalError("could not connect to server")
        with patch("app.operations.nasa_power.NasaPowerDownloader") as downloader, \
                patch("app.database.connection.DatabaseConnection") as database:
            downloader.return_value.fetch.return_value = FIXTURE
            database.return_value.exclusive.side_effect = down
            database.return_value.connect.side_effect = down
            code, out, err = self.run_main("--fetch", "--latitude", "-8.059", "--longitude",
                                           "-34.951", "--start", START, "--end", END, "--load")
        self.assertEqual(code, 2)
        self.assertIn(f"Resposta da NASA salva em: {FIXTURE}", out)
        self.assertIn(f"o arquivo continua salvo em: {FIXTURE}", err)

    def test_database_unavailable_on_read(self):
        with patch("app.database.connection.DatabaseConnection") as database:
            database.return_value.connect.side_effect = psycopg2.OperationalError("timeout expired")
            code, _, err = self.run_main("--read")
        self.assertEqual(code, 2)
        self.assertIn("Banco de dados indisponível", err)
        self.assertIn("Nada foi lido", err)

    def test_missing_or_invalid_file_has_short_message(self):
        code, _, err = self.run_main("--file", "nao_existe.json")
        self.assertEqual((code, err.strip()), (2, "ERRO: Arquivo não encontrado: nao_existe.json"))
        with tempfile.TemporaryDirectory() as directory:
            bad = Path(directory) / "bad.json"
            bad.write_text("<html></html>", encoding="utf-8")
            code, _, err = self.run_main("--file", str(bad))
        self.assertEqual(code, 2)
        self.assertIn("fora do formato NASA POWER esperado", err)

    def test_fetch_options_are_validated(self):
        for argv in (["--fetch"], ["--fetch", "--file", str(FIXTURE)],
                     ["--file", str(FIXTURE), "--start", START]):
            with self.subTest(argv=argv):
                code, _, _ = self.run_main(*argv)
                self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
