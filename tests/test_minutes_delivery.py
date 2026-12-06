from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from backend.api import app
from backend.db import AnalysisJob, MinutesShare, SessionFactory
from backend.minutes import MinutesChange, MinutesChecked, MinutesGenerated, MinutesLine
from backend.schemas import DecisionEvidence
from backend.worker import ClaimedJob, publish


def workspace(client):
    client.get('/api/projects').raise_for_status()
    result = client.post('/api/projects', json={'title': 'Личное рабочее пространство'})
    return f"/api/projects/{result.json()['id']}"


def upload(client, project, name, kind, body, meeting_date='2026-10-15'):
    params = {'name': name, 'kind': kind}
    if meeting_date:
        params['meeting_date'] = meeting_date
    result = client.post(f'{project}/documents', params=params,
                         headers={'Idempotency-Key': str(uuid4())}, content=body.encode())
    result.raise_for_status()
    return result.json()['id']


def finish(data, step, result):
    job_id = UUID(data['id'])
    with SessionFactory.begin() as db:
        job = db.get(AnalysisJob, job_id)
        job.status, job.attempts = 'running', 1
        review_id = job.review_id
    publish(ClaimedJob(job_id, 1, None, step=step, review_id=review_id), result=result)


def public_view(client, token):
    return client.get('/api/public/minutes', headers={'Authorization': f'Bearer {token}'})


def test_frozen_minutes_are_read_only_and_link_can_be_rotated_and_revoked():
    with TestClient(app) as owner, TestClient(app) as other, TestClient(app) as anonymous:
        project = workspace(owner)
        workspace(other)
        text = 'Согласовали Тулу.\nВера, отправь отчёт.\nЗакрытый комментарий.'
        transcript = upload(owner, project, 'встреча.txt', 'transcript', text)
        quote, action_quote, _ = [DecisionEvidence(document_id=UUID(transcript), document_name='встреча.txt',
                                                  quote=line, line_from=index, line_to=index)
                                   for index, line in enumerate(text.splitlines(), 1)]
        started = owner.post(f'{project}/minutes', json={'transcript_id': transcript}).json()
        review = f"{project}/minutes/{started['id']}"
        registry = f'{project}/minutes'
        assert owner.get(registry).json()[0]['status'] == 'processing'
        assert owner.post(f'{review}/share').status_code == 409
        assert owner.get(f'{review}/delivery').status_code == 409
        assert owner.post(f'{review}/finalize', json={'version': 1}).status_code == 409

        finish(started['generation'], 'minutes_generate', MinutesGenerated(lines=[
            MinutesLine(text='Согласовали Тулу.', evidence=quote),
        ]))
        finish(started['check'], 'minutes_check', MinutesChecked(changes=[
            MinutesChange(target_line=None, original=None, replacement='Вера отправит отчёт.', kind='action',
                          reason='Поручение пропущено.', evidence=action_quote),
        ]))
        assert owner.get(registry).json()[0]['status'] == 'review'
        assert owner.post(f'{review}/finalize', json={'version': 1}).status_code == 409
        assert owner.post(f'{review}/changes/0', json={'decision': 'accepted', 'version': 1}).status_code == 200
        assert owner.get(registry).json()[0]['status'] == 'ready'
        assert owner.post(f'{review}/finalize', json={'version': 1}).status_code == 409
        final = owner.post(f'{review}/finalize', json={'version': 2}).json()
        assert final['finalized_at']
        row, = owner.get(registry).json()
        assert row['status'] == 'approved' and row['meeting_date'] == '2026-10-15'
        assert other.get(registry).status_code == 404
        assert owner.post(f'{review}/finalize', json={'version': 2}).json() == final
        assert owner.post(f'{review}/changes/0', json={'decision': 'rejected', 'version': 2}).status_code == 409

        published = owner.get(f'{review}/delivery').json()
        assert published['share_active'] is False
        assert other.get(f'{review}/delivery').status_code == 404
        assert other.post(f'{review}/share').status_code == 404
        assert other.delete(f'{review}/share').status_code == 404
        issued = owner.post(f'{review}/share')
        assert issued.status_code == 201
        token = issued.json()['token']
        with SessionFactory() as db:
            assert db.get(MinutesShare, UUID(started['id'])).token_hash != token
        assert owner.get(f'{review}/delivery').json()['share_active'] is True
        assert anonymous.get('/api/public/minutes').status_code == 404
        shared = public_view(anonymous, token)
        assert shared.status_code == 200 and shared.headers['cache-control'] == 'no-store'
        assert shared.json() == published['minutes']
        assert set(shared.json()) == {'finalized_at', 'meeting_date', 'version', 'lines'}
        assert shared.json()['lines'] == [
            {'number': 1, 'text': 'Согласовали Тулу.', 'citation': quote.model_dump(exclude={'document_id'})},
            {'number': 2, 'text': 'Вера отправит отчёт.', 'citation': action_quote.model_dump(exclude={'document_id'})},
        ]
        assert 'Закрытый комментарий' not in shared.text
        assert anonymous.get(f'{project}/documents/{transcript}').status_code == 401
        assert anonymous.post('/api/public/minutes', headers={'Authorization': f'Bearer {token}'}).status_code == 405

        replacement = owner.post(f'{review}/share').json()['token']
        assert public_view(anonymous, token).status_code == 404
        assert public_view(anonymous, replacement).status_code == 200
        assert owner.delete(f'{review}/share').status_code == 204
        assert owner.delete(f'{review}/share').status_code == 204
        assert public_view(anonymous, replacement).status_code == 404
        assert owner.get(f'{review}/delivery').json() == published


def test_uploaded_draft_keeps_only_accepted_citations_and_deletion_revokes_access():
    with TestClient(app) as owner, TestClient(app) as recipient:
        project = workspace(owner)
        source_text = 'Согласовали Тулу.\nВера, отправь отчёт.'
        source = upload(owner, project, 'источник.txt', 'transcript', source_text, meeting_date=None)
        draft = upload(owner, project, 'черновик.txt', 'minutes_draft', 'Согласовали Москву.\nОтчёт отправит Лена.')
        review_body = {'transcript_id': source, 'draft_document_id': draft}
        started = owner.post(f'{project}/minutes', json=review_body).json()
        review = f"{project}/minutes/{started['id']}"
        assert owner.get(f'{project}/minutes').json()[0]['meeting_date'] == '2026-10-15'
        proposals = [
            MinutesChange(target_line=number, original=original, replacement=replacement, kind='other',
                          reason='Уточнение по расшифровке.', evidence=DecisionEvidence(
                              document_id=UUID(source), document_name='источник.txt', quote=quote,
                              line_from=number, line_to=number))
            for number, (original, replacement, quote) in enumerate(zip(
                started['draft'], ['Согласовали Тулу.', 'Вера отправит отчёт.'], source_text.splitlines(), strict=True,
            ), 1)
        ]
        finish(started['check'], 'minutes_check', MinutesChecked(changes=proposals))
        owner.post(f'{review}/changes/0', json={'decision': 'rejected', 'version': 1}).raise_for_status()
        owner.post(f'{review}/changes/1', json={'decision': 'accepted', 'version': 1}).raise_for_status()
        owner.post(f'{review}/finalize', json={'version': 2}).raise_for_status()
        token = owner.post(f'{review}/share').json()['token']
        published = public_view(recipient, token).json()
        assert published['meeting_date'] == '2026-10-15'
        lines = published['lines']
        assert lines[0] == {'number': 1, 'text': 'Согласовали Москву.', 'citation': None}
        assert lines[1]['citation']['quote'] == 'Вера, отправь отчёт.'
        assert owner.delete(f'{project}/documents/{draft}').status_code == 202
        assert public_view(recipient, token).status_code == 404
        assert owner.get(f'{review}/delivery').status_code == 404
