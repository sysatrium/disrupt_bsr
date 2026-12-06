import asyncio
from datetime import UTC, date, datetime, timedelta
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from backend.api import app
from backend.claim_checks import BoardClaimsDraft, analyze_claim_board, ground_board_claims
from backend.db import AnalysisJob, ProjectQuestion, ProjectTask, SessionFactory
from backend.decisions import HistorySource, add_source_decisions, prepare_history
from backend.project_boards import queue_scheduled_tasks, scheduled_tasks, store_tasks, visible_task_rows
from backend.questions import QuestionsDraft, ground_questions
from backend.schemas import DecisionEvent, DecisionEvidence, DecisionHistory, DecisionTopic, Finding
from backend.task_checks import MatchedAction, TaskDraft, TaskInputs, TaskResult, add_source_tasks, ground_actions
from backend.worker import ClaimedJob, publish


def project_for(client):
    client.get('/api/projects').raise_for_status()
    identifier = client.post('/api/projects', json={'title': 'Контроль S5'}).json()['id']
    return f'/api/projects/{identifier}', UUID(identifier)


def upload(client, project, name, kind, content, day, key=None):
    response = client.post(f'{project}/documents', params={'name': name, 'kind': kind, 'meeting_date': day.isoformat()},
                           headers={'Idempotency-Key': str(key or uuid4())}, content=content.encode())
    assert response.status_code == 202, response.text
    return HistorySource(UUID(response.json()['id']), name, kind, day, content)


def finish(run_id, result, *, repeat_expired_attempt=False):
    with SessionFactory.begin() as db:
        job = db.get(AnalysisJob, UUID(run_id))
        step = job.step
        job.status = 'running'
        job.attempts = 2 if repeat_expired_attempt else 1
    if repeat_expired_attempt:
        publish(ClaimedJob(UUID(run_id), 1, None, step=step), result=result)
        with SessionFactory() as db:
            assert db.get(AnalysisJob, UUID(run_id)).status == 'running'
    publish(ClaimedJob(UUID(run_id), 2 if repeat_expired_attempt else 1, None, step=step), result=result)


def action_result(sources, *, highlights_last=False):
    primary = len(sources) if highlights_last else 1
    action = {
        'source': primary, 'line_from': 1, 'line_to': 1, 'assignee': 'Вера', 'due_quote': 'до 2 декабря 2026 года',
        'action': 'Подготовить сводку отклонений' if highlights_last else 'Собрать сводку отклонений',
        'mentions': [{'source': index, 'line_from': 1, 'line_to': 1} for index in range(1, len(sources) + 1) if index != primary],
    }
    return ground_actions(TaskDraft.model_validate({'actions': [action]}), TaskInputs(prepare_history(tuple(sources)), None, {}))


def test_automatic_workflow_preserves_assignment_status_and_daily_check():
    with TestClient(app) as owner, TestClient(app) as participant, TestClient(app) as outsider:
        project, project_id = project_for(owner)
        first = upload(owner, project, 'meeting.txt', 'transcript', 'Вера, собери сводку отклонений до 2 декабря 2026 года.', date(2026, 12, 1))
        pending = owner.get(f'{project}/tasks').json()
        assert pending['status'] == 'queued'
        assert pending['registry_name'] is None
        result = action_result([first])
        finish(pending['run_id'], result, repeat_expired_attempt=True)
        card = owner.get(f'{project}/tasks').json()['result']['actions'][0]
        assert card['state'] == 'new' and card['due_on'] == '2026-12-02'

        invite = owner.post(f'{project}/team', json={'name': 'Вера'}).json()
        patch = owner.patch(f"{project}/tasks/{card['id']}", json={'member_id': invite['id'], 'state': 'in_progress'})
        assert patch.status_code == 200
        participant.get('/api/projects')
        assert participant.get('/api/my-tasks').json() == []
        assert participant.post('/api/team/accept', json={'token': invite['token']}).status_code == 200
        assert participant.post('/api/team/accept', json={'token': invite['token']}).status_code == 404
        assert participant.get(f'{project}/tasks').status_code == 404
        assert participant.get(f'{project}/documents/{first.document_id}').status_code == 404
        outsider.get('/api/projects')
        assert outsider.get('/api/my-tasks').json() == []
        assigned = participant.get('/api/my-tasks').json()
        assert [(item['id'], item['state']) for item in assigned] == [(card['id'], 'in_progress')]

        other = upload(owner, project, 'reminder.txt', 'correspondence', 'Вера, напоминание: подготовь сводку отклонений до 2 декабря 2026 года.', date(2026, 12, 2))
        next_run = owner.get(f'{project}/tasks').json()['run_id']
        assert pending['run_id'] != next_run
        finish(next_run, action_result([first, other], highlights_last=True))
        cards = owner.get(f'{project}/tasks').json()['result']['actions']
        assert len(cards) == 1
        assert (cards[0]['id'], cards[0]['state'], cards[0]['member_id']) == (card['id'], 'in_progress', invite['id'])
        assert cards[0]['mentions'][0]['document_id'] == str(other.document_id)
        assert owner.get(f'{project}/documents/{other.document_id}').json()['task_marks'][0]['action_id'] == card['id']

        now = datetime.now(UTC) + timedelta(days=2)
        with SessionFactory.begin() as db:
            queue_scheduled_tasks(db, now)
            queue_scheduled_tasks(db, now)
            runs = list(db.scalars(select(AnalysisJob).where(AnalysisJob.project_id == project_id, AnalysisJob.step == 'task_schedule')))
            assert len(runs) == 1 and runs[0].snapshot == [card['id']]
            assert scheduled_tasks(db, project_id, runs[0].snapshot, now).overdue_ids == [UUID(card['id'])]


def test_demo_owner_can_assign_to_their_session_without_an_invitation():
    with TestClient(app) as owner, TestClient(app) as participant:
        owner.get('/api/projects').raise_for_status()
        demo = owner.post('/api/projects/demo', headers={'Idempotency-Key': str(uuid4())})
        demo.raise_for_status()
        project = f"/api/projects/{demo.json()['id']}"
        members = owner.get(f'{project}/team').json()
        me = next(member for member in members if member['name'] == 'Вы (владелец)')
        vera = next(member for member in members if member['name'] == 'Вера')
        first = upload(owner, project, 'self.txt', 'note', 'Вера, собери сводку отклонений до 2 декабря 2026 года.', date(2026, 12, 1))
        finish(owner.get(f'{project}/tasks').json()['run_id'], action_result([first]))
        card = owner.get(f'{project}/tasks').json()['result']['actions'][0]
        path = f"{project}/tasks/{card['id']}"
        owner.patch(path, json={'member_id': me['id']}).raise_for_status()
        assert [item['id'] for item in owner.get('/api/my-tasks').json()] == [card['id']]
        participant.get('/api/projects').raise_for_status()
        assert participant.get('/api/my-tasks').json() == []
        invite = owner.post(f"{project}/team/{vera['id']}/invitation").json()
        assert invite['invited'] and not invite['joined']
        assert owner.post('/api/team/accept', json={'token': invite['token']}).status_code == 409
        participant.post('/api/team/accept', json={'token': invite['token']}).raise_for_status()
        owner.patch(path, json={'member_id': vera['id']}).raise_for_status()
        assert owner.get('/api/my-tasks').json() == []
        assert [item['id'] for item in participant.get('/api/my-tasks').json()] == [card['id']]


def test_open_questions_group_mentions_and_only_close_when_answer_is_confirmed():
    with TestClient(app) as owner, TestClient(app) as outsider:
        project, _ = project_for(owner)
        outsider.get('/api/projects').raise_for_status()
        first = upload(owner, project, 'question.txt', 'transcript', 'Кто утверждает смены поддержки?', date(2026, 12, 1))
        initial = owner.get(f'{project}/questions').json()
        assert initial['status'] == 'queued'
        one = {'question': 'Кто утверждает смены поддержки?', 'mentions': [{'source': 1, 'line_from': 1, 'line_to': 1}]}
        finish(initial['run_id'], ground_questions(QuestionsDraft.model_validate({'questions': [one]}), prepare_history((first,))))
        question = owner.get(f'{project}/questions').json()['result']['questions'][0]
        path = f"{project}/questions/{question['id']}"
        assert question['state'] == 'open'
        assert question['created_at'] and question['source_uploaded_at']
        assert outsider.get(f'{project}/questions').status_code == 404
        assert owner.post(f'{path}/confirm', json={}).status_code == 422
        saved = owner.post(f'{path}/task', json={}).json()
        linked = saved['result']['questions'][0]
        assert linked['state'] == 'waiting'
        task_id = linked['task_id']
        assert owner.post(f'{path}/task', json={}).json()['result']['questions'][0]['task_id'] == task_id
        task = owner.get(f'{project}/tasks').json()['result']['actions'][0]
        assert task['id'] == task_id and task['created_at'] and task['source_uploaded_at']
        assert saved['tasks']['actions'][0]['created_at'] == task['created_at']
        owner.patch(f'{project}/tasks/{task_id}', json={'state': 'done'}).raise_for_status()
        assert owner.get(f'{project}/questions').json()['result']['questions'][0]['state'] == 'waiting'
        assert owner.get(f'{project}/tasks').json()['result']['actions'][0]['created_at'] == task['created_at']

        second = upload(owner, project, 'followup.txt', 'note', 'Кто согласовывает график смен поддержки?', date(2026, 12, 2))
        answer = upload(owner, project, 'approval.txt', 'decision', 'Смены поддержки утверждает Марина.', date(2026, 12, 3))
        run = owner.get(f'{project}/questions').json()['run_id']
        combined = {**one, 'question': 'Кто согласовывает график смен поддержки?',
                    'mentions': [*one['mentions'], {'source': 2, 'line_from': 1, 'line_to': 1}],
                    'answer': {'source': 3, 'line_from': 1, 'line_to': 1, 'answer': answer.content}}
        finish(run, ground_questions(QuestionsDraft.model_validate({'questions': [combined]}), prepare_history((first, second, answer))))
        result = owner.get(f'{project}/questions').json()['result']['questions']
        assert len(result) == 1 and (result[0]['id'], result[0]['state']) == (question['id'], 'waiting')
        assert len(result[0]['mentions']) == 2
        assert result[0]['created_at'] == question['created_at']
        assert owner.get(f'{project}/documents/{second.document_id}').json()['question_marks'][0]['action_id'] == question['id']
        suggestion = result[0]['suggested_answer']
        assert owner.post(f'{path}/confirm', json={'suggestion': {**suggestion, 'text': 'Другой ответ'}}).status_code == 409
        closed = owner.post(f'{path}/confirm', json={'suggestion': suggestion}).json()['result']['questions'][0]
        assert closed['state'] == 'closed' and closed['confirmed_answer']['text'] == answer.content

        another = upload(owner, project, 'more.txt', 'transcript', 'Кто утверждает смены поддержки?\nГде храним шаблон плана?', date(2026, 12, 4))
        run = owner.get(f'{project}/questions').json()['run_id']
        new = {'question': 'Где храним шаблон плана?', 'mentions': [{'source': 4, 'line_from': 2, 'line_to': 2}]}
        output = QuestionsDraft.model_validate({'questions': [combined, new]})
        finish(run, ground_questions(output, prepare_history((first, second, answer, another))))
        current = owner.get(f'{project}/questions').json()['result']['questions']
        assert next(item for item in current if item['id'] == question['id'])['confirmed_answer'] == closed['confirmed_answer']
        other = next(item for item in current if item['id'] != question['id'])
        other_path = f"{project}/questions/{other['id']}"
        result = owner.post(f'{other_path}/task', json={'task_id': task_id}).json()['result']['questions']
        assert next(item for item in result if item['id'] == other['id'])['task_id'] == task_id
        owner.post(f'{other_path}/confirm', json={'text': 'В папке проекта'}).raise_for_status()
        with SessionFactory.begin() as db:
            db.get(ProjectTask, UUID(task_id)).created_at = None
            db.get(ProjectQuestion, UUID(other['id'])).created_at = None
        legacy = owner.get(f'{project}/questions').json()
        assert legacy['tasks']['actions'][0]['created_at'] is None
        assert legacy['tasks']['actions'][0]['source_uploaded_at'] == task['source_uploaded_at']
        legacy_question = next(item for item in legacy['result']['questions'] if item['id'] == other['id'])
        assert legacy_question['created_at'] is None and legacy_question['source_uploaded_at'] == other['source_uploaded_at']


def test_decision_date_distinguishes_event_from_source_upload():
    with TestClient(app) as owner:
        project, project_id = project_for(owner)
        first = upload(owner, project, 'dated.txt', 'minutes', 'Согласовали проверку.', date(2026, 12, 1))
        written = owner.post(f'{project}/documents', params={'name': 'undated.txt', 'kind': 'minutes'},
                             headers={'Idempotency-Key': str(uuid4())}, content='Согласовали сверку.'.encode()).json()
        events = [DecisionEvent(status='confirmed', date=day, statement=text, people=[], evidence=DecisionEvidence(
            document_id=doc_id, document_name=name, line_from=1, line_to=1, quote=text,
        )) for doc_id, name, day, text in [(first.document_id, first.name, first.day, first.content),
                                          (UUID(written['id']), written['name'], None, 'Согласовали сверку.')]]
        with SessionFactory() as db:
            run = db.scalar(select(AnalysisJob).where(AnalysisJob.project_id == project_id, AnalysisJob.step == 'history')
                            .order_by(AnalysisJob.history_version.desc()).limit(1))
        finish(str(run.id), DecisionHistory(topics=[DecisionTopic(title='Контроль сверки', current=events[1], events=events)]))
        topic = owner.get(f'{project}/decisions').json()['history']['topics'][0]
        assert topic['events'][0]['date'] == '2026-12-01'
        assert 'source_uploaded_at' not in topic['events'][0]
        assert topic['events'][1]['date'] is None
        assert topic['events'][1]['source_uploaded_at'] == written['created_at'] == topic['current']['source_uploaded_at']


def test_verified_source_actions_and_decisions_fill_gaps_without_using_a_question_as_a_task():
    lines = ['Вера, собери сводку отклонений.', 'Согласовали ежедневный отчёт до 17:00.', 'Кто отвечает за отчёт?']
    findings = tuple(Finding(kind=kind, text=quote, line_from=index, line_to=index, quote=quote)
                     for index, (kind, quote) in enumerate(zip(['action', 'decision', 'question'], lines, strict=True), 1))
    source = HistorySource(uuid4(), 'meeting.txt', 'transcript', date(2026, 12, 1), '\n'.join(lines), findings)
    actions = add_source_tasks(TaskResult(actions=[]), (source,))
    assert len(actions.actions) == 1 and actions.actions[0].evidence.line_from == 1
    assert len(add_source_tasks(actions, (source,)).actions) == 1
    history = add_source_decisions(DecisionHistory(topics=[]), (source,))
    assert len(history.topics) == 1 and history.topics[0].current.evidence.line_from == 2


def test_source_finding_does_not_duplicate_a_previously_published_action():
    with TestClient(app) as owner:
        project, project_id = project_for(owner)
        first = upload(owner, project, 'meeting.txt', 'transcript', 'Вера, собери сводку отклонений до 2 декабря 2026 года.', date(2026, 12, 1))
        full = action_result([first])
        existing = full.actions[0].action_id()
        finding = Finding(kind='action', text='Сводка расхождений', line_from=1, line_to=1, quote=first.content)
        source = HistorySource(first.document_id, first.name, first.kind, first.day, first.content, (finding,))
        fallback = add_source_tasks(TaskResult(actions=[]), (source,))
        duplicate = fallback.actions[0]
        with SessionFactory.begin() as db:
            store_tasks(db, project_id, full)
            db.flush()
            store_tasks(db, project_id, fallback)
            assert db.get(ProjectTask, duplicate.action_id()) is None
            old_duplicate = ProjectTask(id=duplicate.action_id(), project_id=project_id, data=duplicate.model_dump(mode='json'))
            db.add(old_duplicate)
            db.flush()
            assert [row.id for row in visible_task_rows(db, project_id)] == [existing]
            old_duplicate.state = 'in_progress'
            assert {row.id for row in visible_task_rows(db, project_id)} == {existing, old_duplicate.id}


def verdict_result(sources, verdict, *, mentions=(), witnesses=()):
    return ground_board_claims(BoardClaimsDraft.model_validate({'claims': [{
        'source': 1, 'line_from': 1, 'line_to': 1, 'assertion': sources[0].content,
        'fact': 'ДК-21 назначил владельца запуска', 'period': 'ДК-21', 'verdict': verdict,
        'explanation': 'Документ о назначении найден.' if verdict == 'supported' else 'Нужно решение о назначении владельца.',
        'mentions': list(mentions), 'related': list(witnesses),
    }]}), prepare_history(tuple(sources)))


def test_claim_board_rechecks_keeps_history_and_marks_every_mention():
    with TestClient(app) as owner:
        project, _ = project_for(owner)
        first = upload(owner, project, 'meeting.txt', 'transcript', 'На ДК-21 уже назначили владельца запуска.', date(2026, 11, 24))
        first_run = owner.get(f'{project}/claim-board').json()['run_id']
        finish(first_run, verdict_result([first], 'insufficient_evidence'))
        as_saved = owner.get(f'{project}/claim-board').json()['result']['claims'][0]
        assert as_saved['verdict'] == 'insufficient_evidence' and len(as_saved['history']) == 1

        repeat = upload(owner, project, 'message.txt', 'correspondence', 'Владелец запуска был назначен на ДК-21.', date(2026, 11, 25))
        new_run = owner.get(f'{project}/claim-board').json()['run_id']
        mention = {'source': 2, 'line_from': 1, 'line_to': 1}
        finish(new_run, verdict_result([first, repeat], 'insufficient_evidence', mentions=[mention]))
        confirmed = upload(owner, project, 'approval.txt', 'document',
                           'Владелец запуска назначен 22 ноября 2026 года решением ДК-21.', date(2026, 11, 28))
        witness = {'source': 3, 'line_from': 1, 'line_to': 1, 'effective_on': '2026-11-22'}
        newest_run = owner.get(f'{project}/claim-board').json()['run_id']
        finish(newest_run, verdict_result([first, repeat, confirmed], 'supported', mentions=[mention], witnesses=[witness]))

        cards = owner.get(f'{project}/claim-board').json()['result']['claims']
        assert len(cards) == 1 and cards[0]['id'] == as_saved['id']
        assert [event['verdict'] for event in cards[0]['history']] == ['insufficient_evidence', 'supported']
        assert cards[0]['related'][0]['document_id'] == str(confirmed.document_id)
        for source in [first, repeat]:
            document = owner.get(f'{project}/documents/{source.document_id}').json()
            assert document['claim_marks'][0]['action_id'] == as_saved['id']
        late = HistorySource(uuid4(), 'later.txt', 'document', date(2026, 11, 28), 'Назначили владельца 28 ноября 2026 года.')
        with pytest.raises(ValueError, match='позднего документа'):
            verdict_result([first, repeat, late], 'supported', mentions=[mention], witnesses=[{**witness, 'effective_on': '2026-11-28'}])


def test_a_repeated_statement_cannot_be_its_own_corroborating_document():
    first = HistorySource(uuid4(), 'first.txt', 'transcript', date(2026, 11, 24), 'Владельца запуска назначили на ДК-21.')
    repeat = HistorySource(uuid4(), 'repeat.txt', 'correspondence', date(2026, 11, 25), 'На ДК-21 был назначен владелец запуска.')
    mention = {'source': 2, 'line_from': 1, 'line_to': 1}
    output = BoardClaimsDraft.model_validate({'claims': [{
        'source': 1, 'line_from': 1, 'line_to': 1, 'assertion': first.content,
        'fact': 'ДК-21 назначил владельца запуска', 'verdict': 'supported', 'explanation': 'Упоминается в переписке.',
        'mentions': [mention], 'related': [mention],
    }]})
    report = ground_board_claims(output, prepare_history((first, repeat)), strict=False)
    assert report.claims[0].verdict == 'insufficient_evidence'
    assert report.claims[0].related == []
    assert report.claims[0].mentions[0].document_id == repeat.document_id


def test_a_direct_assignment_is_not_shown_as_a_fact():
    line = 'Вера, подготовь сводку отклонений к понедельнику.'
    source = HistorySource(uuid4(), 'first.txt', 'transcript', date(2026, 11, 24), line)
    output = BoardClaimsDraft.model_validate({'claims': [{
        'source': 1, 'line_from': 1, 'line_to': 1, 'assertion': line,
        'fact': 'Сводку отклонений подготовит Вера', 'verdict': 'insufficient_evidence', 'explanation': 'Упоминается в расшифровке.',
    }]})
    assert ground_board_claims(output, prepare_history((source,))).claims == []


def test_reported_appointment_is_not_published_by_any_task_path():
    lines = [
        '[00:01] Вера: Подготовь отчёт к пятнице.',
        '[00:02] Марина: ДК-21 назначил ответственного за склад.',
        '[00:03] Ирина: Кто согласует отчёт?',
    ]
    with TestClient(app) as owner:
        project, project_id = project_for(owner)
        document = upload(owner, project, 'mixed.txt', 'transcript', '\n'.join(lines), date(2026, 12, 1))
        findings = tuple(Finding(kind='action', text=line, line_from=index, line_to=index, quote=line)
                         for index, line in enumerate(lines, start=1))
        source = HistorySource(document.document_id, document.name, document.kind, document.day, document.content, findings)
        draft = TaskDraft.model_validate({'actions': [
            {'source': 1, 'line_from': index, 'line_to': index, 'action': line}
            for index, line in enumerate(lines, start=1)
        ]})
        inputs = prepare_history((source,))
        assert [item.evidence.line_from for item in ground_actions(draft, TaskInputs(inputs, None, {})).actions] == [1]
        assert [item.evidence.line_from for item in add_source_tasks(TaskResult(actions=[]), (source,)).actions] == [1]
        false_evidence = DecisionEvidence(document_id=source.document_id, document_name=source.name,
                                          line_from=2, line_to=2, quote=lines[1])
        old = MatchedAction(action='ДК-21 назначил ответственного за склад', assignee=None, due_quote=None,
                            date=source.day, evidence=false_evidence, card=None, origin='source_finding')
        run = owner.get(f'{project}/tasks').json()['run_id']
        with SessionFactory.begin() as db:
            db.add(ProjectTask(id=old.action_id(), project_id=project_id, data=old.model_dump(mode='json')))
            result = db.get(AnalysisJob, UUID(run))
            result.status = 'complete'
            result.result = TaskResult(actions=[old]).model_dump(mode='json')
        assert owner.get(f'{project}/tasks').json()['result']['actions'] == []
        assert owner.patch(f'{project}/tasks/{old.action_id()}', json={'state': 'done'}).status_code == 404
        assert owner.get(f'{project}/documents/{source.document_id}').json()['task_marks'] == []


@pytest.mark.parametrize('recover', [True, False])
def test_claim_board_rechecks_missing_transcript_lines(recover):
    assertions = ['Решением ДК-21 на пилот одобрили 480 тысяч рублей.',
                  'Комитет назначил ответственного за склад.']
    first = HistorySource(uuid4(), 'meeting.txt', 'transcript', date(2026, 11, 24), '\n'.join(assertions))
    approval = HistorySource(uuid4(), 'approval.txt', 'document', date(2026, 11, 22),
                             'ДК-21 одобрил 480 тысяч рублей на пилот.')
    witness = {'source': 2, 'line_from': 1, 'line_to': 1}
    known = {'source': 1, 'line_from': 1, 'line_to': 2, 'assertion': assertions[1],
             'fact': assertions[1], 'verdict': 'insufficient_evidence',
             'explanation': 'Нужен документ о назначении ответственного.', 'related': [witness]}
    restored = {'source': 1, 'line_from': 1, 'line_to': 1, 'assertion': assertions[0],
                'fact': assertions[0], 'verdict': 'supported',
                'explanation': 'Решение ДК-21 подтверждает сумму на пилот.', 'related': [witness]}

    class Agent:
        calls = 0

        async def run(self, payload, *, deps):
            self.calls += 1
            data = json.loads(payload)
            if self.calls == 1:
                assert isinstance(data, list)
                return SimpleNamespace(output=BoardClaimsDraft.model_validate({'claims': [known]}))
            assert data['focused_lines'] == [{'source': 1, 'line': 1}]
            return SimpleNamespace(output=BoardClaimsDraft.model_validate({'claims': [restored] if recover else []}))

    agent = Agent()
    board = asyncio.run(analyze_claim_board(agent, (first, approval)))
    assert agent.calls == 2
    assert board.claims[0].related == []
    if recover:
        assert not board.partial and board.unchecked == []
        assert board.claims[1].related[0].document_id == approval.document_id
    else:
        assert board.partial
        assert [item.line_from for item in board.unchecked] == [1]
