from datetime import date
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from backend import config
from backend.api import app
from backend.db import AnalysisJob, SessionFactory
from backend.decisions import HistoryDraft, HistorySource, build_history, prepare_history


def test_demo_import_is_isolated_and_repeats_are_idempotent():
    with TestClient(app) as guest:
        assert guest.get("/api/projects").json() == []
        own = guest.post("/api/projects", json={"title": "До демо"}).json()["id"]
        key = {"Idempotency-Key": str(uuid4())}
        initial = guest.post("/api/projects/demo", headers=key)
        assert initial.status_code == 201
        project = initial.json()
        assert (project["demo_package"], project["demo_version"]) == ("pilot-launch", "1.0.0")
        assert guest.post("/api/projects/demo", headers=key).json() == project
        assert len(guest.get("/api/projects").json()) == 2
        project_url = f"/api/projects/{project['id']}"
        initial_documents = guest.get(f"{project_url}/documents").json()
        assert len(initial_documents) == 6
        assert all(item["kind"] not in {"transcript", "minutes_draft"} for item in initial_documents)
        assert any(item["meeting_date"] == "2026-11-06" for item in initial_documents)
        assert guest.get(f"/api/projects/{own}/documents").json() == []
        assert guest.get(f"{project_url}/decisions").json()["status"] == "queued"
        with TestClient(app) as stranger:
            stranger.get("/api/projects")
            assert stranger.get(f"{project_url}/decisions").status_code == 404
            assert stranger.post(f"{project_url}/demo-materials/transcript").status_code == 404
        transcript = guest.post(f"{project_url}/demo-materials/transcript")
        assert transcript.status_code == 202
        assert transcript.json()["meeting_date"] == "2026-11-19"
        assert guest.post(f"{project_url}/demo-materials/transcript").json()["id"] == transcript.json()["id"]
        assert guest.post(f"/api/projects/{own}/demo-materials/transcript").status_code == 404
        draft = guest.post(f"{project_url}/demo-materials/minutes_draft")
        assert draft.status_code == 202
        assert len(guest.get(f"{project_url}/documents").json()) == 8

        with SessionFactory.begin() as db:
            jobs = list(db.scalars(
                select(AnalysisJob)
                .where(AnalysisJob.project_id == UUID(project["id"]), AnalysisJob.step == "history")
                .order_by(AnalysisJob.history_version)
            ))
            assert [len(job.snapshot) for job in jobs] == [5, 6]
            assert next(item["id"] for item in initial_documents if item["kind"] == "task_register") not in jobs[0].snapshot
            assert transcript.json()["id"] not in jobs[0].snapshot
            assert transcript.json()["id"] in jobs[1].snapshot
            jobs[0].status = "complete"
            jobs[0].result = {"topics": []}

        pending = guest.get(f"{project_url}/decisions").json()
        assert pending["status"] == "queued" and pending["from_previous_snapshot"]
        assert pending["history"] == {"topics": [], "partial": False}

        with SessionFactory.begin() as db:
            newest = db.get(AnalysisJob, jobs[1].id)
            newest.status = "complete"
            newest.result = {"topics": [], "partial": True}
        with SessionFactory.begin() as db:
            older = db.get(AnalysisJob, jobs[0].id)
            older.result = {"topics": [], "partial": False}

        ready = guest.get(f"{project_url}/decisions").json()
        assert ready["status"] == "complete" and not ready["from_previous_snapshot"]
        assert ready["history"] == {"topics": [], "partial": True}


def test_only_confirmed_evidence_can_change_the_current_decision():
    contents = [
        "Олег: Согласовали первый город — Тула.",
        "Ирина: Согласовали расширение. Теперь участвуют Тула и Псков.",
        "В обзоре сказано: участвует только Тула. Решение не принимали.",
        "Надя: Предлагаю добавить Астрахань.",
    ]
    inputs = prepare_history(tuple(
        HistorySource(uuid4(), f"source-{number}.txt", "minutes", date(2026, 11, number), content)
        for number, content in enumerate(contents, 1)
    ))

    def event(number, status, statement, approval=None, people=None):
        return {"source": number, "line_from": 1, "line_to": 1, "status": status,
                "statement": statement, "approval": approval, "people": people or []}

    draft = {"topics": [{"title": "География", "events": [
        event(4, "proposed", "Предлагаю добавить Астрахань.", people=["Надя"]),
        event(2, "confirmed", "Теперь участвуют Тула и Псков.", "Согласовали", ["Ирина", "Другой"]),
        event(3, "disputed", "участвует только Тула"),
        event(1, "confirmed", "Согласовали первый город — Тула.", "Согласовали", ["Олег"]),
    ]}]}
    result = build_history(HistoryDraft.model_validate(draft), inputs).topics[0]
    assert result.current.statement == "Теперь участвуют Тула и Псков."
    assert result.current.date == date(2026, 11, 2)
    assert result.current.people == ["Ирина"]
    assert result.current.evidence.quote == contents[1]
    assert [entry.status for entry in result.events] == ["confirmed", "confirmed", "disputed", "proposed"]
    draft["topics"][0]["events"][0].update(status="confirmed", approval="Предлагаю")
    with pytest.raises(ValueError, match="согласования"):
        build_history(HistoryDraft.model_validate(draft), inputs)
    draft["topics"][0]["events"][0].update(status="proposed", statement="Сфабрикованная строка")
    with pytest.raises(ValueError, match="дословно"):
        build_history(HistoryDraft.model_validate(draft), inputs)


def test_analysis_caps_can_be_disabled_independently(monkeypatch):
    with TestClient(app) as guest:
        guest.get("/api/projects")

        def start_demo():
            return guest.post("/api/projects/demo", headers={"Idempotency-Key": str(uuid4())})

        monkeypatch.setattr(config, "HOURLY_ANALYSES", 1)
        monkeypatch.setattr(config, "HOURLY_ANALYSES_PER_SESSION", 0)
        assert start_demo().status_code == 429

        monkeypatch.setattr(config, "HOURLY_ANALYSES", 0)
        # Six source analyses plus history, tasks and claims for each demo.
        monkeypatch.setattr(config, "HOURLY_ANALYSES_PER_SESSION", 18)
        assert [start_demo().status_code for _ in range(3)] == [201, 201, 429]

        monkeypatch.setattr(config, "HOURLY_ANALYSES_PER_SESSION", 0)
        assert start_demo().status_code == 201
