import asyncio
from datetime import UTC, datetime, timedelta
import json
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from pydantic_ai import Agent, PromptedOutput
from pydantic_ai.models.test import TestModel
import pytest
from sqlalchemy import update

from backend.analysis import analyze, has_valid_lines
from backend.api import app
from backend.db import AnalysisJob, SessionFactory
from backend.schemas import AnalysisResult, Extraction
from backend.worker import ClaimedJob, publish

TEST_TEXT = "Встреча\nВера проверит отчёт до 24 ноября.\n"


@pytest.fixture
def guest():
    with TestClient(app) as client:
        start = client.get("/api/projects")
        assert start.status_code == 200 and start.json() == []
        assert "HttpOnly" in start.headers["set-cookie"]
        assert "SameSite=strict" in start.headers["set-cookie"]
        yield client


def project(client, title):
    response = client.post("/api/projects", json={"title": title})
    assert response.status_code == 201
    return response.json()["id"]


def upload(client, project_id, *, content=TEST_TEXT.encode(), key=None, name="Встреча.txt"):
    return client.post(
        f"/api/projects/{project_id}/documents", params={"name": name},
        content=content, headers={"Idempotency-Key": str(key or uuid4())},
    )


def detail(client, project_id, source_id):
    return client.get(f"/api/projects/{project_id}/documents/{source_id}")


def test_sources_are_isolated_between_projects_and_guests(guest):
    first, second = project(guest, "Пилот"), project(guest, "Другой проект")
    accepted = upload(guest, first)
    assert accepted.status_code == 202
    assert accepted.json()["status"] == "queued"
    source_id = accepted.json()["id"]
    assert detail(guest, first, source_id).json()["content"] == TEST_TEXT
    assert detail(guest, second, source_id).status_code == 404
    assert guest.get(f"/api/projects/{second}/documents").json() == []
    with TestClient(app) as outsider:
        assert outsider.get("/api/projects").json() == []
        assert detail(outsider, first, source_id).status_code == 404
        assert upload(outsider, first).status_code == 404


def test_upload_is_idempotent_and_validated(guest):
    workspace = project(guest, "Источники")
    key = uuid4()
    assert upload(guest, workspace, name="bad.pdf").status_code == 415
    assert upload(guest, workspace, content=b"\xff\xfe").status_code == 415
    assert upload(guest, workspace, content=b"X" * 32769).status_code == 413
    assert upload(guest, workspace, content=b"\n").status_code == 422
    first, repeated = upload(guest, workspace, key=key), upload(guest, workspace, key=key)
    assert first.status_code == repeated.status_code == 202
    assert first.json()["id"] == repeated.json()["id"]
    assert upload(guest, workspace, content=b"another source", key=key).status_code == 409
    assert len(guest.get(f"/api/projects/{workspace}/documents").json()) == 1


def test_old_attempt_cannot_replace_newer_result(guest):
    workspace = project(guest, "Проверка очереди")
    source_id = upload(guest, workspace).json()["id"]
    run_id = UUID(detail(guest, workspace, source_id).json()["run_id"])
    with SessionFactory.begin() as db:
        db.execute(update(AnalysisJob).where(AnalysisJob.id == run_id).values(
            attempts=2, status="running", lease_until=datetime.now(UTC) + timedelta(seconds=50),
        ))
    publish(ClaimedJob(run_id, 1, TEST_TEXT), failure="provider")
    assert detail(guest, workspace, source_id).json()["status"] == "running"
    publish(ClaimedJob(run_id, 2, TEST_TEXT), result=AnalysisResult(findings=[]))
    result = detail(guest, workspace, source_id).json()
    assert result["status"] == "complete"
    assert result["result"] == {"findings": []}


def test_quote_is_copied_from_source_and_ranges_have_bounds():
    draft = {"findings": [{"kind": "action", "text": "Вера проверит отчёт", "line_from": 2, "line_to": 2}]}
    agent = Agent(TestModel(custom_output_text=json.dumps(draft)), deps_type=list[str], output_type=PromptedOutput(Extraction))
    result = asyncio.run(analyze(agent, TEST_TEXT))
    assert result.findings[0].quote == "Вера проверит отчёт до 24 ноября."
    assert not has_valid_lines(3, 3, TEST_TEXT.split("\n"))
    assert not has_valid_lines(2, 1, TEST_TEXT.split("\n"))
    assert not has_valid_lines(1, 4, TEST_TEXT.split("\n"))


def test_production_worker_needs_a_key(monkeypatch):
    from backend.analysis import build_agent

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
        build_agent()
