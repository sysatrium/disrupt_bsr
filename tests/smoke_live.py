"""Exercise the live stack with synthetic data from a clean guest session."""

import argparse
import json
import time
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

SOURCE = """Учебная встреча по открытию пилота.
Согласовали начало пилота в Москве и Казани.
Вера подготовит список тестовых заказов к 18 декабря.
Вопрос про Самару перенесли до получения первых результатов.
"""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.cookie = None
        self.opener = build_opener(NoRedirect())

    def request(self, path: str, data: bytes | None = None, headers: dict | None = None):
        request = Request(self.base + path, data=data, headers=headers or {})
        if self.cookie:
            request.add_header("Cookie", self.cookie)
        try:
            with self.opener.open(request, timeout=10) as response:
                session = response.headers.get("set-cookie")
                if session:
                    assert "HttpOnly" in session and "Secure" in session, "Expected a production session cookie"
                    self.cookie = session.split(";", 1)[0]
                return response.status, json.load(response)
        except HTTPError as error:
            return error.code, None

    def create_project(self, title: str) -> str:
        data = json.dumps({"title": title}, ensure_ascii=False).encode()
        status, project = self.request("/api/projects", data, {"Content-Type": "application/json"})
        assert status == 201, f"Project creation returned {status}"
        return project["id"]


def run(base: str):
    parsed = urlsplit(base)
    if parsed.scheme != "https" and (parsed.scheme, parsed.hostname) != ("http", "127.0.0.1"):
        raise ValueError("Use HTTPS or the server loopback address")

    guest = Client(base)
    assert guest.request("/api/health") == (200, {"status": "ok"})
    assert guest.request("/api/projects") == (200, [])
    pilot = guest.create_project("Учебная проверка · Пилот")
    control = guest.create_project("Учебная проверка · Изоляция")
    parameters = quote("Учебный протокол.txt")
    status, uploaded = guest.request(f"/api/projects/{pilot}/documents?name={parameters}", SOURCE.encode(), {
        "Content-Type": "application/octet-stream", "Idempotency-Key": str(uuid4()),
    })
    assert status == 202, f"Upload returned {status}"
    source_id = uploaded["id"]
    path = f"/api/projects/{pilot}/documents/{source_id}"
    deadline = time.monotonic() + 120
    while True:
        status, detail = guest.request(path)
        assert status == 200, f"Source returned {status}"
        if detail["status"] == "complete":
            break
        assert detail["status"] != "failed", f"Run {detail['run_id']} failed: {detail['failure']}"
        assert time.monotonic() < deadline, f"Run {detail['run_id']} did not finish in time"
        time.sleep(2)

    findings = detail["result"]["findings"]
    lines = SOURCE.split("\n")
    assert detail["content"] == SOURCE
    assert len(findings) >= 2, f"Only {len(findings)} findings"
    for finding in findings:
        first, last = finding["line_from"], finding["line_to"]
        assert 1 <= first <= last <= len(lines)
        assert finding["quote"] == "\n".join(lines[first - 1:last])
    assert guest.request(f"/api/projects/{control}/documents") == (200, [])
    assert guest.request(f"/api/projects/{control}/documents/{source_id}")[0] == 404
    outsider = Client(base)
    assert outsider.request("/api/projects") == (200, [])
    assert outsider.request(path)[0] == 404
    print(json.dumps({"run": detail["run_id"], "model": detail["model"], "exact_quotes": len(findings), "isolated": True}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url")
    run(parser.parse_args().base_url)
