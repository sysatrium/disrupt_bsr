from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

from backend.api import app
from backend.documents import MAX_XML_BYTES


WORD = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
PRESENTATION = 'http://schemas.openxmlformats.org/presentationml/2006/main'
DRAWING = 'http://schemas.openxmlformats.org/drawingml/2006/main'
RELATIONSHIPS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'


def office_archive(parts):
    storage = BytesIO()
    with ZipFile(storage, 'w') as archive:
        for path, content in parts.items():
            archive.writestr(path, content)
    return storage.getvalue()


def word_file(paragraphs):
    return office_archive({'word/document.xml': f'<w:document xmlns:w="{WORD}"><w:body>{paragraphs}</w:body></w:document>'})


def presentation_file():
    content = {
        'ppt/presentation.xml': f'<p:presentation xmlns:p="{PRESENTATION}" xmlns:r="{RELATIONSHIPS}">'
        '<p:sldIdLst><p:sldId r:id="rId9"/><p:sldId r:id="rId3"/></p:sldIdLst></p:presentation>',
        'ppt/_rels/presentation.xml.rels': '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId3" Type="{RELATIONSHIPS}/slide" Target="slides/slide3.xml"/>'
        f'<Relationship Id="rId9" Type="{RELATIONSHIPS}/slide" Target="slides/slide9.xml"/></Relationships>',
    }
    for number, text in [(3, 'Итог встречи'), (9, 'Начало встречи')]:
        content[f'ppt/slides/slide{number}.xml'] = (
            f'<p:sld xmlns:p="{PRESENTATION}" xmlns:a="{DRAWING}">'
            f'<p:cSld><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:cSld></p:sld>'
        )
    return office_archive(content)


@pytest.mark.parametrize('name,payload,expected', [
    ('a.md', '# Итог\r\nСогласовали запуск.'.encode(), '# Итог\nСогласовали запуск.'),
    ('Реестр.csv', 'Кто;Срок\nВера;24 ноября\n'.encode('utf-8-sig'), 'Кто;Срок\nВера;24 ноября\n'),
    ('Встреча.DOCX', word_file('<w:p><w:r><w:t>Согласовали запуск.</w:t></w:r></w:p>'
                              '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Отчёт Веры</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'),
     'Согласовали запуск.\nОтчёт Веры'),
    ('Встреча.pptx', presentation_file(), 'Слайд 1\nНачало встречи\nСлайд 2\nИтог встречи'),
    ('Встреча.xls', (Path(__file__).parent / 'fixtures' / 'pilot.xls').read_bytes(),
     'Лист: Поручения\nСтрока 1: Исполнитель\tЗадача\tПриоритет\nСтрока 2: Вера\tПроверить выгрузку\t2\n'
     'Лист: Второй лист\nСтрока 1: Казань участвует в пилоте'),
])
def test_upload_office_and_text_documents(name, payload, expected):
    with TestClient(app) as guest:
        guest.get('/api/projects')
        project = guest.post('/api/projects', json={'title': 'Документы'}).json()['id']
        path = f'/api/projects/{project}/documents'
        headers = {'Idempotency-Key': str(uuid4())}
        response = guest.post(path, params={'name': name}, content=payload, headers=headers)
        assert response.status_code == 202, response.text
        saved = response.json()
        assert saved['kind'] == 'document'
        assert guest.post(path, params={'name': name}, content=payload, headers=headers).json() == saved
        detail = guest.get(f"{path}/{saved['id']}").json()
        assert detail['content'] == expected


def test_invalid_and_oversized_office_sources_are_rejected_before_enqueue():
    with TestClient(app) as guest:
        guest.get('/api/projects')
        project = guest.post('/api/projects', json={'title': 'Проверка формата'}).json()['id']
        path = f'/api/projects/{project}/documents'

        def upload(content):
            return guest.post(path, params={'name': 'draft.docx'}, content=content,
                              headers={'Idempotency-Key': str(uuid4())})

        assert upload(b'plain text').status_code == 422
        assert upload(word_file('<w:p/>')).status_code == 422
        assert upload(office_archive({'word/document.xml': b' ' * (MAX_XML_BYTES + 1)})).status_code == 413
        assert guest.get(path).json() == []
