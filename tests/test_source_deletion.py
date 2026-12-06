from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.api import app
from backend.claim_checks import BoardClaim, BoardClaimsResult
from backend.db import AnalysisJob, MinutesReview, Project, ProjectTask, ResetAnalysisUsage, SessionFactory, TeamMember
from backend.questions import Answer, Question, QuestionsResult
from backend.schemas import DecisionEvent, DecisionEvidence, DecisionHistory, DecisionTopic
from backend.task_checks import MatchedAction, TaskResult
from backend.task_registry import read_registry
from backend.worker import ClaimedJob, publish


def new_project(client):
    client.get('/api/projects').raise_for_status()
    project = client.post('/api/projects', json={'title': 'Удаление источника'}).json()
    return f"/api/projects/{project['id']}", UUID(project['id'])


def upload(client, path, name, text, kind='minutes'):
    response = client.post(f'{path}/documents', params={'name': name, 'kind': kind},
                           headers={'Idempotency-Key': str(uuid4())}, content=text.encode())
    assert response.status_code == 202, response.text
    return DecisionEvidence(document_id=UUID(response.json()['id']), document_name=name,
                            quote=text, line_from=1, line_to=1)


def job_for(project_id, step):
    with SessionFactory() as db:
        return db.scalar(select(AnalysisJob.id).where(AnalysisJob.project_id == project_id, AnalysisJob.step == step)
                         .order_by(AnalysisJob.history_version.desc()).limit(1))


def finish(job_id, step, result):
    with SessionFactory.begin() as db:
        job = db.get(AnalysisJob, job_id)
        job.status, job.attempts = 'running', 1
    publish(ClaimedJob(job_id, 1, None, step=step), result=result)


def decision(evidence, status='confirmed'):
    return DecisionEvent(statement=evidence.quote, date=None, people=[], status=status, evidence=evidence)


def test_delete_removes_old_history_and_fences_the_running_snapshot():
    with TestClient(app) as owner, TestClient(app) as outsider:
        path, project_id = new_project(owner)
        kept = upload(owner, path, 'confirmed.txt', 'Утвердили пилот в Москве и Казани.')
        removed = upload(owner, path, 'disputed.txt', 'В пересказе упомянута только Москва.')
        active = decision(kept)
        prior = DecisionHistory(topics=[DecisionTopic(title='География', current=active,
                                                      events=[active, decision(removed, 'disputed')])])
        finish(job_for(project_id, 'history'), 'history', prior)
        with SessionFactory.begin() as db:
            job = AnalysisJob(project_id=project_id, step='history', history_version=3,
                              snapshot=[str(kept.document_id), str(removed.document_id)], status='running', attempts=1)
            db.add(job)
            db.flush()
            stale_id = job.id
        url = f'{path}/documents/{removed.document_id}'
        outsider.get('/api/projects').raise_for_status()
        assert outsider.delete(url).status_code == 404
        result = owner.delete(url)
        assert result.status_code == 202, result.text
        rebuild = {item['step']: UUID(item['id']) for item in result.json()['rebuilds']}
        assert set(rebuild) == {'history', 'tasks', 'questions', 'claim_board'}
        assert owner.get(url).status_code == 404
        assert owner.delete(url).status_code == 404
        queued = owner.get(f'{path}/decisions').json()
        assert queued['status'] == 'queued' and queued['history'] is None
        publish(ClaimedJob(stale_id, 1, None, step='history'), result=prior)
        with SessionFactory() as db:
            assert db.get(AnalysisJob, stale_id) is None
            assert db.get(AnalysisJob, rebuild['history']).snapshot == [str(kept.document_id)]
        fresh = DecisionHistory(topics=[DecisionTopic(title='География', current=active, events=[active])])
        finish(rebuild['history'], 'history', fresh)
        history = owner.get(f'{path}/decisions').json()['history']
        assert len(history['topics'][0]['events']) == 1
        assert history['topics'][0]['current']['statement'] == kept.quote
        journal = owner.get(f'{path}/runs').json()
        assert any(run['step'] == 'source_delete' and run['source_name'] == 'disputed.txt' for run in journal)


def test_deletion_preserves_supported_task_and_invalidates_claim_and_question():
    with TestClient(app) as owner:
        path, project_id = new_project(owner)
        kept = upload(owner, path, 'meeting.txt', 'Нужно сверить список. Бюджет согласован?')
        removed = upload(owner, path, 'approval.txt', 'Бюджет согласован. Подготовить сводку.')
        task = MatchedAction(action='Сверить список', evidence=removed, mentions=[kept], date=None,
                             assignee=None, due_quote=None, card=None)
        finish(job_for(project_id, 'tasks'), 'tasks', TaskResult(actions=[task]))
        claim = BoardClaim(assertion='Бюджет согласован', fact='согласование бюджета', period='ноябрь',
                           stated_on=None, evidence=kept, verdict='supported', explanation='Подтверждено документом.',
                           related=[removed])
        finish(job_for(project_id, 'claim_board'), 'claim_board', BoardClaimsResult(claims=[claim]))
        answer = Answer(text='Бюджет согласован.', evidence=removed)
        question = Question(question='Бюджет согласован?', mentions=[kept], suggested_answer=answer)
        finish(job_for(project_id, 'questions'), 'questions', QuestionsResult(questions=[question]))
        task_id = task.action_id()
        question_id = owner.get(f'{path}/questions').json()['result']['questions'][0]['id']
        with SessionFactory.begin() as db:
            owner_id = db.get(Project, project_id).owner_id
            member = TeamMember(project_id=project_id, name='Вера', guest_id=owner_id)
            db.add(member)
            db.flush()
            member_id = member.id
        owner.patch(f'{path}/tasks/{task_id}', json={'state': 'in_progress', 'member_id': str(member_id)}).raise_for_status()
        owner.post(f'{path}/questions/{question_id}/task', json={'task_id': str(task_id)}).raise_for_status()
        owner.post(f'{path}/questions/{question_id}/confirm', json={'suggestion': answer.model_dump(mode='json')}).raise_for_status()
        claim_id = owner.get(f'{path}/claim-board').json()['result']['claims'][0]['id']
        owner.delete(f'{path}/documents/{removed.document_id}').raise_for_status()
        saved = owner.get(f'{path}/tasks').json()['result']['actions'][0]
        assert (saved['id'], saved['state'], saved['member_id']) == (str(task_id), 'in_progress', str(member_id))
        assert saved['evidence']['document_id'] == str(kept.document_id) and not saved['mentions']
        claims = owner.get(f'{path}/claim-board').json()['result']['claims']
        assert (claims[0]['id'], claims[0]['verdict'], claims[0]['related']) == (claim_id, 'insufficient_evidence', [])
        assert not claims[0]['history']
        question = owner.get(f'{path}/questions').json()['result']['questions'][0]
        assert question['id'] == question_id and question['task_id'] == str(task_id)
        assert question['requires_review'] and question['state'] == 'waiting'
        assert question['confirmed_answer'] is None and question['suggested_answer'] is None


def test_delete_last_source_retires_minutes_and_keeps_reviewable_manual_task():
    with TestClient(app) as owner:
        path, project_id = new_project(owner)
        removed = upload(owner, path, 'transcript.txt', 'Вера, подготовь сводку.', 'transcript')
        owner.post(f'{path}/minutes', json={'transcript_id': str(removed.document_id)}).raise_for_status()
        owned = MatchedAction(action='Подготовить сводку', evidence=removed, date=None,
                              assignee='Вера', due_quote=None, card=None)
        automatic = owned.model_copy(update={'action': 'Записать сроки'})
        finish(job_for(project_id, 'tasks'), 'tasks', TaskResult(actions=[owned, automatic]))
        owner.patch(f'{path}/tasks/{owned.action_id()}', json={'state': 'in_progress'}).raise_for_status()
        with SessionFactory() as db:
            source_job = db.scalar(select(AnalysisJob.id).where(AnalysisJob.document_id == removed.document_id))
        deleted = owner.delete(f'{path}/documents/{removed.document_id}').json()
        assert deleted['invalidated_reviews'] == 1 and deleted['rebuilds'] == []
        assert owner.get(f'{path}/documents').json() == []
        assert owner.get(f'{path}/minutes').json() == []
        actions = owner.get(f'{path}/tasks').json()['result']['actions']
        assert len(actions) == 1 and actions[0]['id'] == str(owned.action_id())
        assert actions[0]['state'] == 'in_progress' and actions[0]['requires_review'] and actions[0]['evidence'] is None
        with SessionFactory() as db:
            assert db.get(ProjectTask, automatic.action_id()) is None
            assert db.get(ResetAnalysisUsage, source_job) is not None
            assert db.scalar(select(MinutesReview).where(MinutesReview.project_id == project_id)) is None


def test_delete_current_registry_rebuilds_against_previous_registry():
    with TestClient(app) as owner:
        path, project_id = new_project(owner)
        source = upload(owner, path, 'meeting.txt', 'Вера, сверь график доставок.')
        columns = 'task_id,title,status,assignee,due_at,updated_at\n'
        older = upload(owner, path, 'previous.csv', columns + 'T-1,Сверить график,open,Вера,,', 'task_register')
        current = upload(owner, path, 'current.csv', columns + 'T-2,Сверить график,done,Вера,,', 'task_register')
        card, = read_registry(current.quote, current.document_id, current.document_name)
        action = MatchedAction(action='Сверить график', evidence=source, date=None,
                               assignee='Вера', due_quote=None, card=card)
        finish(job_for(project_id, 'tasks'), 'tasks',
               TaskResult(actions=[action], registry_id=current.document_id, registry_name=current.document_name))
        task_id = action.action_id()
        owner.patch(f'{path}/tasks/{task_id}', json={'state': 'done'}).raise_for_status()
        response = owner.delete(f'{path}/documents/{current.document_id}')
        assert response.status_code == 202, response.text
        job, = response.json()['rebuilds']
        assert job['step'] == 'tasks'
        with SessionFactory() as db:
            assert db.get(AnalysisJob, UUID(job['id'])).snapshot == [str(source.document_id), str(older.document_id)]
        before = owner.get(f'{path}/tasks').json()
        assert before['registry_name'] == older.document_name
        assert before['result']['actions'][0]['card'] is None
        card, = read_registry(older.quote, older.document_id, older.document_name)
        finish(UUID(job['id']), 'tasks', TaskResult(actions=[action.model_copy(update={'card': card})],
                                                   registry_id=older.document_id, registry_name=older.document_name))
        saved, = owner.get(f'{path}/tasks').json()['result']['actions']
        assert saved['id'] == str(task_id) and saved['state'] == 'done' and saved['card']['task_id'] == 'T-1'
