from datetime import date
from uuid import UUID, uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from backend import config
from backend.api import app, store_upload
from backend.db import AnalysisJob, Project, ProjectClaim, ProjectQuestion, ProjectTask, ResetAnalysisUsage, SessionFactory
from backend.decisions import HistoryDraft, HistorySource, build_history, prepare_history
from backend.schemas import DecisionHistory
from backend.worker import ClaimedJob, publish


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
        team = guest.get(f"{project_url}/team").json()
        assert {member["name"] for member in team} == {"Вы (владелец)", "Ирина", "Олег", "Вера", "Марина", "Денис"}
        assert [member["name"] for member in team if member["joined"]] == ["Вы (владелец)"]
        assert guest.get(f"/api/projects/{own}/team").json() == []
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


def test_reset_replaces_one_demo_generation_and_old_jobs_cannot_publish(monkeypatch):
    monkeypatch.setattr(config, "HOURLY_ANALYSES_PER_SESSION", 0)
    with TestClient(app) as guest, TestClient(app) as stranger:
        guest.get("/api/projects").raise_for_status()
        key = {"Idempotency-Key": str(uuid4())}
        project = guest.post("/api/projects/demo", headers=key).json()
        other = guest.post("/api/projects/demo", headers={"Idempotency-Key": str(uuid4())}).json()
        own = guest.post("/api/projects", json={"title": "Рабочий проект"}).json()
        url = f"/api/projects/{project['id']}"
        reset_url = f"{url}/demo-reset"
        generation = {"generation": 1}
        stranger.get("/api/projects").raise_for_status()
        assert stranger.post(reset_url, json=generation).status_code == 404
        assert guest.post(f"/api/projects/{own['id']}/demo-reset", json=generation).status_code == 404
        transcript = guest.post(f"{url}/demo-materials/transcript").json()
        draft = guest.post(f"{url}/demo-materials/minutes_draft").json()
        review = guest.post(f"{url}/minutes", json={"transcript_id": transcript["id"], "draft_document_id": draft["id"]}).json()
        member = guest.post(f"{url}/team", json={"name": "Тестовый участник"}).json()
        initial_team = guest.get(f"{url}/team").json()
        documents = guest.get(f"{url}/documents").json()
        other_documents = guest.get(f"/api/projects/{other['id']}/documents").json()
        history_before = guest.get(f"{url}/decisions").json()
        with SessionFactory.begin() as db:
            run = db.scalar(select(AnalysisJob).where(AnalysisJob.project_id == UUID(project["id"]), AnalysisJob.step == "history")
                            .order_by(AnalysisJob.history_version.desc()).limit(1))
            run.status, run.attempts = "running", 1
            claim = ClaimedJob(run.id, 1, None, step="history")
            db.add_all([ProjectTask(project_id=UUID(project["id"]), member_id=UUID(member["id"]), data={}),
                        ProjectClaim(project_id=UUID(project["id"]), data={}, history=[]),
                        ProjectQuestion(project_id=UUID(project["id"]), data={})])

        with SessionFactory() as stale_session:
            stale_project = stale_session.get(Project, UUID(project["id"]))
            restored = guest.post(reset_url, json=generation)
            assert restored.status_code == 200, restored.text
            assert restored.json() == {**project, "generation": 2}
            with pytest.raises(HTTPException, match="Проект обновился"):
                store_upload(stale_session, stale_project, uuid4(), "before-reset.txt", "Запоздавшая загрузка.")

        publish(claim, result=DecisionHistory(topics=[]))
        ready = guest.get(f"{url}/documents").json()
        assert {item["name"] for item in ready} == {item["name"] for item in documents if item["kind"] not in {"transcript", "minutes_draft"}}
        assert {item["id"] for item in ready}.isdisjoint(item["id"] for item in documents)
        assert guest.get(f"{url}/decisions").json() == {**history_before, "history": None, "from_previous_snapshot": False}
        team = guest.get(f"{url}/team").json()
        assert [(entry["name"], entry["joined"]) for entry in team] == [
            (entry["name"], entry["joined"]) for entry in initial_team if entry["id"] != member["id"]
        ]
        assert {entry["id"] for entry in team}.isdisjoint(entry["id"] for entry in initial_team)
        assert not any(entry["invited"] for entry in team)
        assert stranger.post("/api/team/accept", json={"token": member["token"]}).status_code == 404
        assert guest.get(f"{url}/minutes/{review['id']}").status_code == 404
        assert guest.get(f"{url}/documents/{transcript['id']}").status_code == 404
        assert guest.get(f"/api/projects/{other['id']}/documents").json() == other_documents
        assert guest.post(reset_url, json=generation).json() == restored.json()
        assert guest.get(f"{url}/documents").json() == ready
        with SessionFactory() as db:
            assert db.get(AnalysisJob, claim.id) is None
            assert db.get(ResetAnalysisUsage, claim.id) is not None
            for table in (ProjectTask, ProjectClaim, ProjectQuestion):
                assert db.scalar(select(table).where(table.project_id == UUID(project["id"]))) is None


def test_reset_respects_analysis_quota_and_preserves_state_on_failure(monkeypatch):
    with TestClient(app) as guest:
        guest.get("/api/projects").raise_for_status()
        project = guest.post("/api/projects/demo", headers={"Idempotency-Key": str(uuid4())}).json()
        url = f"/api/projects/{project['id']}"
        docs = guest.get(f"{url}/documents").json()
        monkeypatch.setattr(config, "HOURLY_ANALYSES_PER_SESSION", 19)
        assert guest.post(f"{url}/demo-reset", json={"generation": 1}).status_code == 429
        assert guest.get(f"{url}/documents").json() == docs
        monkeypatch.setattr(config, "HOURLY_ANALYSES_PER_SESSION", 20)
        assert guest.post(f"{url}/demo-reset", json={"generation": 1}).status_code == 200
        assert guest.post(f"{url}/demo-reset", json={"generation": 2}).status_code == 429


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
        # Six source analyses plus history, tasks, claims and questions for each demo.
        monkeypatch.setattr(config, "HOURLY_ANALYSES_PER_SESSION", 20)
        assert [start_demo().status_code for _ in range(3)] == [201, 201, 429]

        monkeypatch.setattr(config, "HOURLY_ANALYSES_PER_SESSION", 0)
        assert start_demo().status_code == 201
