from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import config
from backend.api import app
from backend.db import AnalysisJob, MinutesAction, SessionFactory
from backend.decisions import HistorySource, prepare_history
from backend.minutes import MinutesCheckInput, MinutesDraft, ReviewDraft, ground_changes, ground_minutes
from backend.repeats import RepeatDrafts, ground_repeats
from backend.worker import claim, publish


def upload(client, project, name, kind, body):
    response = client.post(
        f"/api/projects/{project}/documents",
        params={"name": name, "kind": kind, "meeting_date": "2026-10-15"},
        content=body.encode(), headers={"Idempotency-Key": str(uuid4())},
    )
    assert response.status_code == 202
    return response.json()["id"]


def test_minutes_jobs_are_separate_and_actions_use_current_version():
    text = "Ирина: Вера, отправь отчёт к пятнице, если получишь выгрузку.\nОлег: Согласовали первый этап в Туле."
    with TestClient(app) as guest:
        guest.get("/api/projects")
        project = guest.post("/api/projects", json={"title": "Сверка"}).json()["id"]
        other = guest.post("/api/projects", json={"title": "Соседний проект"}).json()["id"]
        transcript = upload(guest, project, "meeting.txt", "transcript", text)
        path = f"/api/projects/{project}/minutes"
        body = {"transcript_id": transcript}
        started = guest.post(path, json=body).json()
        assert guest.post(path, json=body).json()["id"] == started["id"]
        assert guest.post(f"/api/projects/{other}/minutes", json=body).status_code == 404
        assert started["generation"]["status"] == "queued" and started["check"]["status"] == "waiting"
        generator_id = UUID(started["generation"]["id"])
        checker_id = UUID(started["check"]["id"])
        with SessionFactory.begin() as db:
            db.get(AnalysisJob, checker_id).available_at = datetime(2000, 1, 1, tzinfo=UTC)
            db.get(AnalysisJob, generator_id).available_at = datetime(2001, 1, 1, tzinfo=UTC)
        job = claim()
        assert job.id == generator_id
        inputs = prepare_history(job.sources)
        publish(job, ground_minutes(MinutesDraft.model_validate({"lines": [
            {"text": "Лена отправит отчёт.", "line_from": 1, "line_to": 1},
            {"text": "Согласовали первый этап в Москве.", "line_from": 2, "line_to": 2},
        ]}), inputs))
        job = claim()
        assert job.id == checker_id and job.draft == ["Лена отправит отчёт.", "Согласовали первый этап в Москве."]
        publish(job, ground_changes(ReviewDraft.model_validate({"changes": [
            {"target_line": 1, "excerpt": "Лена отправит отчёт.", "line_from": 1, "line_to": 1, "kind": "assignee",
             "reason": "Исполнитель и условие", "replacement": "Вера отправит отчёт к пятнице, если получит выгрузку."},
            {"target_line": 2, "excerpt": "в Москве", "line_from": 2, "line_to": 2, "kind": "decision",
             "reason": "Перепутан город", "replacement": "Первый этап согласовали в Туле."},
        ]}), MinutesCheckInput(inputs, job.draft)))
        review = f"{path}/{started['id']}"
        accept = {"decision": "accepted", "version": 1}
        saved = guest.post(f"{review}/changes/0", json=accept).json()
        assert saved["version"] == 2 and saved["draft"][0].startswith("Вера")
        assert guest.post(f"{review}/changes/0", json=accept).json() == saved
        assert guest.post(f"{review}/changes/1", json={"decision": "rejected", "version": 1}).status_code == 409
        rejected = guest.post(f"{review}/changes/1", json={"decision": "rejected", "version": 2}).json()
        assert rejected["version"] == 2 and len(rejected["actions"]) == 2
        assert guest.get(review).json() == rejected
        with SessionFactory() as db:
            revisions = list(db.scalars(select(MinutesAction).where(MinutesAction.review_id == UUID(started["id"]))))
            assert [item.revision for item in revisions if item.decision == "accepted"] == [saved["draft"]]
        with TestClient(app) as stranger:
            stranger.get("/api/projects")
            assert stranger.get(review).status_code == 404
            assert stranger.post(f"{review}/changes/0", json=accept).status_code == 404


def test_repeat_snapshot_deduplicates_and_requires_different_sources():
    with TestClient(app) as guest:
        guest.get("/api/projects")
        project = guest.post("/api/projects", json={"title": "Повторы"}).json()["id"]
        path = f"/api/projects/{project}/repeats"
        upload(guest, project, "one.txt", "minutes", "Какой минимум часов держит батарея?")
        assert guest.post(path).status_code == 422
        upload(guest, project, "two.txt", "minutes", "Решили использовать батареи с автономностью восемь часов.")
        first = guest.post(path).json()
        assert guest.post(path).json() == first
        upload(guest, project, "three.txt", "transcript", "Нужно уточнить срок ремонта.")
        assert guest.post(path).json()["run_id"] != first["run_id"]

    inputs = prepare_history((HistorySource(uuid4(), "source.txt", "note", None, "Строка 1\nСтрока 2"),))
    wrong = RepeatDrafts.model_validate({"topics": [{"question": "Есть повтор?", "mentions": [
        {"source": 1, "line_from": 1, "line_to": 1}, {"source": 1, "line_from": 2, "line_to": 2},
    ]}]})
    with pytest.raises(ValueError, match="двух разных"):
        ground_repeats(wrong, inputs)


def test_minutes_batch_creates_one_review_per_selected_source_and_reuses_it(monkeypatch):
    monkeypatch.setattr(config, "HOURLY_ANALYSES_PER_SESSION", 0)
    with TestClient(app) as guest:
        guest.get("/api/projects").raise_for_status()
        project = guest.post("/api/projects", json={"title": "Несколько встреч"}).json()["id"]
        other = guest.post("/api/projects", json={"title": "Другой проект"}).json()["id"]
        first = upload(guest, project, "первая.txt", "transcript", "Команда согласовала первый этап.")
        second = upload(guest, project, "вторая.txt", "transcript", "Вера подготовит отчёт к пятнице.")
        note = upload(guest, project, "заметки.txt", "note", "Анна: Согласовали выпуск в следующий вторник.")
        foreign = upload(guest, other, "соседняя.txt", "transcript", "Команда завершила подготовку.")
        path = f"/api/projects/{project}/minutes"

        def start(*items):
            return guest.post(f"{path}/batch", json={"items": list(items)})

        choice = {"transcript_id": first}
        assert start(choice, choice).status_code == 422
        assert start(choice, {"transcript_id": foreign}).status_code == 404
        assert start(choice, {"transcript_id": note}).status_code == 404
        assert guest.get(path).json() == []

        inputs = [choice, {"transcript_id": second}, {"transcript_id": note, "use_source_as_transcript": True}]
        response = start(*inputs)
        assert response.status_code == 202
        reviews = response.json()
        assert [review["transcript_id"] for review in reviews] == [first, second, note]
        assert len({review["id"] for review in reviews}) == 3
        assert start(*inputs).json() == reviews
        assert {review["id"] for review in guest.get(path).json()} == {review["id"] for review in reviews}
        for review in reviews:
            detail = guest.get(f"{path}/{review['id']}").json()
            assert detail["generation"]["status"] == "queued" and detail["check"]["status"] == "waiting"
        assert guest.get(f"/api/projects/{project}/documents/{note}").json()["kind"] == "note"
