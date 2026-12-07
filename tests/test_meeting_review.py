import asyncio
from datetime import UTC, datetime
import json
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel
from sqlalchemy import select

from backend import config, worker
from backend.api import app
from backend.db import AnalysisJob, MinutesAction, ResetAnalysisUsage, SessionFactory
from backend.decisions import HistorySource, prepare_history
from backend.minutes import MinutesCheckInput, MinutesDraft, ReviewDraft, build_minutes_agents, ground_changes, ground_minutes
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


def test_worker_recovers_invalid_minutes_and_runs_independent_check(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "isolated-test-key")
    numbers = []

    def respond(messages, _):
        prompt = next(part.content for message in messages for part in message.parts if isinstance(part, UserPromptPart))
        visible = json.loads(prompt)[0]["lines"]
        numbers.append(tuple(line["line"] for line in visible))
        line = 999 if len(visible) == 68 else visible[-1]["line"]
        result = {"lines": [{"text": f"Проверили этап {line}.", "line_from": line, "line_to": line}]}
        return ModelResponse(parts=[TextPart(json.dumps(result, ensure_ascii=False))])

    class WorkerFinished(Exception):
        pass

    generator, checker = build_minutes_agents()
    monkeypatch.setattr(worker, "build_minutes_agents", lambda: (generator, checker))
    with TestClient(app) as owner:
        owner.get("/api/projects").raise_for_status()
        project = owner.post("/api/projects", json={"title": "Восстановление протокола"}).json()["id"]
        content = "\n".join(f"Ирина: Проверили этап {index}." for index in range(1, 69))
        transcript = upload(owner, project, "recovery.txt", "transcript", content)
        path = f"/api/projects/{project}/minutes"
        started = owner.post(path, json={"transcript_id": transcript}).json()
        review = f"{path}/{started['id']}"
        generation_id = UUID(started["generation"]["id"])
        check_id = UUID(started["check"]["id"])
        with SessionFactory.begin() as db:
            db.get(AnalysisJob, generation_id).available_at = datetime(1999, 1, 1, tzinfo=UTC)
            db.get(AnalysisJob, check_id).available_at = datetime(1999, 1, 2, tzinfo=UTC)
        expected = iter([generation_id, generation_id, check_id])

        def claim_test_job():
            target = next(expected, None)
            if target is None:
                raise WorkerFinished
            with SessionFactory.begin() as db:
                job = db.get(AnalysisJob, target)
                if target == generation_id and job.attempts:
                    assert job.status == "queued" and job.failure == "minutes_invalid_citation"
                    job.available_at = datetime(1999, 1, 1, tzinfo=UTC)
                    assert owner.get(review).json()["check"]["status"] == "waiting"
            claimed = claim()
            assert claimed.id == target
            return claimed

        monkeypatch.setattr(worker, "claim", claim_test_job)
        with generator.override(model=FunctionModel(respond)), checker.override(model=TestModel(custom_output_text='{"changes":[]}')):
            with pytest.raises(WorkerFinished):
                asyncio.run(worker.run_worker())
        recovered = owner.get(review).json()
        assert recovered["id"] == started["id"] and recovered["check"]["status"] == "complete"
        assert recovered["draft"] and recovered["generation"]["status"] == "complete"
        assert len(numbers[:2]) == 2 and all(len(window) == 68 for window in numbers[:2])
        assert len(numbers[2:]) == 3 and all(len(window) < 68 for window in numbers[2:])
        quotes = [line["evidence"] for line in recovered["generated"]["lines"]]
        assert [ref["line_from"] for ref in quotes] == [27, 51, 68]
        assert all(ref["quote"] == content.splitlines()[ref["line_from"] - 1] for ref in quotes)


def test_manual_generation_retry_opens_same_review_and_fences_old_result():
    with TestClient(app) as owner, TestClient(app) as outsider:
        owner.get("/api/projects").raise_for_status()
        project = owner.post("/api/projects", json={"title": "Повтор черновика"}).json()["id"]
        transcript = upload(owner, project, "legacy.txt", "transcript", "Вера: Решили начать испытания в пятницу.")
        path = f"/api/projects/{project}/minutes"
        body = {"transcript_id": transcript}
        started = owner.post(path, json=body).json()
        review = f"{path}/{started['id']}"
        old_id = UUID(started["generation"]["id"])
        with SessionFactory.begin() as db:
            previous = db.get(AnalysisJob, old_id)
            previous.status, previous.failure, previous.attempts = "failed", "invalid_output", 1
        assert owner.get(review).json()["generation"]["failure"] == "invalid_output"
        outsider.get("/api/projects").raise_for_status()
        assert outsider.post(f"{review}/retry-generation").status_code == 404

        retried = owner.post(f"{review}/retry-generation")
        assert retried.status_code == 202
        view = retried.json()
        assert view["id"] == started["id"] and view["check"]["id"] == started["check"]["id"]
        assert view["generation"]["id"] != str(old_id) and view["generation"]["status"] == "queued"
        assert owner.post(f"{review}/retry-generation").json() == view
        with SessionFactory() as db:
            assert db.get(AnalysisJob, old_id) is None and db.get(ResetAnalysisUsage, old_id) is not None
        publish(worker.ClaimedJob(old_id, 1, None, step="minutes_generate"), failure="invalid_output")
        assert owner.get(review).json() == view

        with SessionFactory.begin() as db:
            db.get(AnalysisJob, UUID(view["generation"]["id"])).status = "failed"
        saved = owner.post(path, json=body).json()
        assert saved["id"] == started["id"] and saved["generation"]["status"] == "queued"
        assert len(owner.get(path).json()) == 1
