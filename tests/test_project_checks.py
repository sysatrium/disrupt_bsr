from datetime import UTC, datetime
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from backend.api import app
from backend.claim_checks import ClaimsDraft, ground_claims
from backend.db import AnalysisJob, SessionFactory
from backend.decisions import HistorySource, prepare_history
from backend.task_checks import TaskDraft, TaskInputs, ground_actions
from backend.task_registry import read_registry, task_issues


HEADER = 'task_id,title,status,assignee,due_at,updated_at\n'


def test_registry_dates_and_csv_reference_use_project_timezone():
    text = HEADER + 'K-1,"Сверить\nведомость",open,Ирина,2026-11-17,2026-11-10T00:00:00+03:00\n' \
        'K-2,Закрыть счёт,done,Пётр,2026-11-05,2026-11-05\n'
    card, closed = read_registry(text, uuid4(), 'registry.csv')
    zone = ZoneInfo('Europe/Moscow')
    assert (card.row, card.evidence.line_from, card.evidence.line_to) == (2, 2, 3)
    assert card.evidence.quote == text.split('\n')[1] + '\n' + text.split('\n')[2]
    during = datetime(2026, 11, 17, 20, 59, tzinfo=UTC)
    after = datetime(2026, 11, 17, 21, 0, tzinfo=UTC)
    assert task_issues(card, during, zone, 7) == ['stale']
    assert task_issues(card, after, zone, 7) == ['overdue', 'stale']
    exact_age = datetime(2026, 11, 16, 21, tzinfo=UTC)
    assert task_issues(card, exact_age, zone, 7) == []
    assert task_issues(closed, after, zone, 7) == []
    assert task_issues(None, after, zone, 7) == ['missing']
    with pytest.raises(ValueError, match='повторяется'):
        read_registry(HEADER + 'K,Задача,open,,,\nK,Другая,done,,,\n', uuid4(), 'registry.csv')
    with pytest.raises(ValueError, match='часовым поясом'):
        read_registry(HEADER + 'K,Задача,open,,,2026-11-15T12:00:00\n', uuid4(), 'registry.csv')


def test_new_checks_use_scoped_idempotent_snapshots_and_validate_registry():
    with TestClient(app) as guest:
        guest.get('/api/projects')
        project = guest.post('/api/projects', json={'title': 'S4'}).json()['id']
        other = guest.post('/api/projects', json={'title': 'Второй проект'}).json()['id']
        path = f'/api/projects/{project}'

        def upload(name, kind, content):
            return guest.post(path + '/documents', params={'name': name, 'kind': kind},
                              headers={'Idempotency-Key': str(uuid4())}, content=content.encode())

        assert guest.post(path + '/tasks').status_code == 422
        assert upload('wrong.csv', 'task_register', 'task_id,title\nK,Задача\n').status_code == 422
        assert upload('wrong.txt', 'task_register', HEADER).status_code == 415
        first_registry = upload('registry.csv', 'task_register', HEADER + 'K,Задача,open,,,\n').json()['id']
        assert guest.get(path + '/tasks').json()['registry_name'] == 'registry.csv'
        assert guest.post(path + '/tasks').status_code == 422
        transcript = upload('meeting.txt', 'transcript', 'Согласовали провести проверку.').json()['id']
        original = upload('policy.txt', 'document', 'Решение о проверке сохранено.').json()['id']
        tasks = guest.post(path + '/tasks').json()
        assert guest.post(path + '/tasks').json() == tasks
        claims_uri = path + '/claims'
        scope = {'transcript_id': transcript}
        claims = guest.post(claims_uri, params=scope).json()
        assert guest.post(claims_uri, params=scope).json() == claims
        assert guest.get(f'/api/projects/{other}/claims', params=scope).status_code == 404
        assert guest.post(claims_uri, params={'transcript_id': original}).status_code == 404
        assert guest.get(path + '/decisions').json()['status'] == 'queued'
        with SessionFactory.begin() as db:
            db.get(AnalysisJob, UUID(tasks['run_id'])).status = 'running'
        second_registry = upload('registry-new.csv', 'task_register', HEADER + 'K,Задача,done,,,\n').json()['id']
        next_tasks = guest.get(path + '/tasks').json()
        assert next_tasks['run_id'] != tasks['run_id']

        with SessionFactory() as db:
            jobs = {str(job.id): job.snapshot for job in db.scalars(select(AnalysisJob).where(
                AnalysisJob.project_id == UUID(project), AnalysisJob.step.in_(['tasks', 'claims']),
            ))}
        assert jobs[tasks['run_id']] == [transcript, original, first_registry]
        assert jobs[next_tasks['run_id']] == [transcript, original, second_registry]
        assert jobs[claims['run_id']] == [transcript, original]


def test_tasks_without_registry_group_all_source_kinds_and_mark_original_lines():
    with TestClient(app) as guest:
        guest.get('/api/projects')
        project = guest.post('/api/projects', json={'title': 'Сбор поручений'}).json()['id']
        path = f'/api/projects/{project}'
        types = ['note', 'minutes', 'transcript', 'decision', 'correspondence']
        text = 'Вера, подготовь сводку до 8 декабря.'
        sources = []
        for index, kind in enumerate(types, 1):
            name = f'source-{kind}.txt'
            saved = guest.post(
                path + '/documents', params={'name': name, 'kind': kind},
                headers={'Idempotency-Key': str(uuid4())}, content=text.encode(),
            )
            assert saved.status_code == 202
            sources.append(HistorySource(UUID(saved.json()['id']), name, kind, None, text))

        queued = guest.post(path + '/tasks')
        assert queued.status_code == 202 and queued.json()['registry_name'] is None
        job_id = UUID(queued.json()['run_id'])
        assert UUID(guest.post(path + '/tasks').json()['run_id']) == job_id
        positions = [{'source': index, 'line_from': 1, 'line_to': 1} for index in range(1, 6)]
        draft = TaskDraft.model_validate({'actions': [
            {**positions[0], 'action': 'Подготовить сводку', 'assignee': 'Вера',
             'due_quote': 'до 8 декабря', 'mentions': positions[1:4]},
            {**positions[4], 'action': 'Подготовить сводку.', 'assignee': 'Вера',
             'due_quote': 'до 8 декабря'},
        ]})
        result = ground_actions(draft, TaskInputs(prepare_history(tuple(sources)), None, {}))
        assert len(result.actions) == 1
        with SessionFactory.begin() as db:
            job = db.get(AnalysisJob, job_id)
            assert set(job.snapshot) == {str(source.document_id) for source in sources}
            job.status = 'complete'
            job.result = result.model_dump(mode='json')
        report = guest.get(path + '/tasks').json()
        assert report['outdated'] is False
        action, = report['result']['actions']
        assert action['issues'] == [] and action['card'] is None
        assert len(action['mentions']) == 4
        for source in sources:
            detail = guest.get(f"{path}/documents/{source.document_id}").json()
            mark, = detail['task_marks']
            assert mark['action_id'] == action['id']
            assert (mark['line_from'], mark['line_to']) == (1, 1)

        with SessionFactory.begin() as db:
            legacy = db.get(AnalysisJob, job_id)
            legacy.result = result.model_dump(mode='json', exclude={'schema_version'})
        assert guest.get(path + '/tasks').json()['outdated'] is True
        refreshed = guest.post(path + '/tasks')
        assert refreshed.status_code == 202 and refreshed.json()['run_id'] != str(job_id)


def test_claim_verdict_requires_exact_visible_utterance_and_separate_evidence():
    transcript = HistorySource(uuid4(), 'meeting.txt', 'transcript', None, 'Отчёт был согласован.')
    document = HistorySource(uuid4(), 'decision.txt', 'decision', None, 'Отчёт согласован 14 ноября.')
    inputs = prepare_history((transcript, document))
    claim = {
        'assertion': transcript.content, 'line_from': 1, 'line_to': 1,
        'subject': 'external_fact', 'verdict': 'supported', 'explanation': 'Документ фиксирует согласование отчёта.',
        'related': [{'source': 2, 'line_from': 1, 'line_to': 1}],
    }
    result = ground_claims(ClaimsDraft.model_validate({'claims': [claim]}), inputs)
    assert result.claims[0].related[0].quote == document.content
    claim['related'][0]['source'] = 1
    with pytest.raises(ValueError, match='отличаться'):
        ground_claims(ClaimsDraft.model_validate({'claims': [claim]}), inputs)
    claim['related'] = []
    with pytest.raises(ValueError, match='цитата'):
        ground_claims(ClaimsDraft.model_validate({'claims': [claim]}), inputs)
    claim.update(verdict='insufficient_evidence', assertion='Отчёт отклонён.')
    with pytest.raises(ValueError, match='дословно'):
        ground_claims(ClaimsDraft.model_validate({'claims': [claim]}), inputs)

    announcement = HistorySource(uuid4(), 'next.txt', 'transcript', None, 'Согласен, фиксируем десять заказов на точку.')
    executing = prepare_history((announcement, document))
    claim['assertion'] = announcement.content
    result = ground_claims(ClaimsDraft.model_validate({'claims': [claim]}), executing)
    assert result.claims == []

    announcement = HistorySource(uuid4(), 'next.txt', 'transcript', None, 'Согласовали новый порог допуска.')
    executing = prepare_history((announcement, document))
    claim.update(assertion=announcement.content, subject='new_decision')
    assert ground_claims(ClaimsDraft.model_validate({'claims': [claim]}), executing).claims == []
