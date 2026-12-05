"""Extract stable, line-addressable text from uploaded sources."""

from collections.abc import Iterable
from io import BytesIO
from pathlib import PurePosixPath
import posixpath
from struct import error as StructError
from xml.etree.ElementTree import Element, ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
import xlrd
from xlrd.compdoc import CompDocError

from . import config

EXTENSIONS = {".txt", ".md", ".csv", ".docx", ".pptx", ".xls"}
TEXT_EXTENSIONS = {".txt", ".md", ".csv"}
MAX_XML_BYTES = 2 * 1024 * 1024
MAX_TOTAL_XML_BYTES = 8 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 2000

WORD_NAMESPACES = {
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
}
PRESENTATION_NAMESPACES = {
    "http://schemas.openxmlformats.org/presentationml/2006/main",
    "http://purl.oclc.org/ooxml/presentationml/main",
}
DRAWING_NAMESPACES = {
    "http://schemas.openxmlformats.org/drawingml/2006/main",
    "http://purl.oclc.org/ooxml/drawingml/main",
}
RELATIONSHIP_IDS = (
    "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id",
    "{http://purl.oclc.org/ooxml/officeDocument/relationships}id",
)


class SourceError(ValueError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def source_extension(name: str) -> str:
    suffix = PurePosixPath(name).suffix.lower()
    if suffix not in EXTENSIONS or not name.isprintable() or "/" in name or "\\" in name:
        raise SourceError(415, "Выберите файл .txt, .md, .csv, .docx, .pptx или .xls с обычным именем.")
    return suffix


def upload_limit(extension: str) -> tuple[int, str]:
    if extension == ".txt":
        return config.MAX_UPLOAD_BYTES, "32 КБ"
    if extension in TEXT_EXTENSIONS:
        return config.MAX_DOCUMENT_TEXT_BYTES, "128 КБ"
    return config.MAX_DOCUMENT_UPLOAD_BYTES, "5 МБ"


def normalized(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def collected_text(lines: Iterable[str]) -> str:
    output = []
    total = 0
    for part in lines:
        for line in normalized(part).split("\n"):
            total += len(line.encode("utf-8")) + bool(output)
            if total > config.MAX_DOCUMENT_TEXT_BYTES:
                raise SourceError(413, "В документе больше 128 КБ текста. Загрузите нужный фрагмент.")
            if len(output) >= config.MAX_LINES:
                raise SourceError(413, "В документе больше 400 строк текста. Загрузите нужный фрагмент.")
            output.append(line)
    return "\n".join(output)


class OfficeXml:
    def __init__(self, archive: ZipFile):
        self.archive = archive
        self.total_xml = 0
        if len(archive.infolist()) > MAX_ARCHIVE_ENTRIES:
            raise SourceError(413, "В документе слишком много частей. Загрузите нужный фрагмент.")

    def read(self, path: str) -> Element:
        part = self.archive.getinfo(path)
        self.total_xml += part.file_size
        if part.file_size > MAX_XML_BYTES or self.total_xml > MAX_TOTAL_XML_BYTES:
            raise SourceError(413, "Структура документа слишком велика для обработки. Загрузите нужный фрагмент.")
        return fromstring(self.archive.read(part), forbid_dtd=True)


def qualified(namespace: str, tag: str) -> str:
    return f"{{{namespace}}}{tag}"


def root_namespace(root: Element, names: set[str], tag: str) -> str:
    namespace = root.tag.partition("}")[0].removeprefix("{")
    if namespace not in names or root.tag != qualified(namespace, tag):
        raise ValueError("Unexpected Office XML part")
    return namespace


def word_lines(office: OfficeXml) -> Iterable[str]:
    root = office.read("word/document.xml")
    word = root_namespace(root, WORD_NAMESPACES, "document")
    body = root.find(qualified(word, "body"))
    if body is None:
        return
    paragraph_tag = qualified(word, "p")
    text_tag = qualified(word, "t")
    separators = {qualified(word, tag) for tag in ("tab", "br", "cr")}

    def paragraph_parts(node: Element) -> Iterable[str]:
        for child in node:
            if child.tag == text_tag:
                yield child.text or ""
            elif child.tag in separators:
                yield " "
            elif child.tag != paragraph_tag:
                yield from paragraph_parts(child)

    for paragraph in body.iter(paragraph_tag):
        text = "".join(paragraph_parts(paragraph)).strip()
        if text:
            yield text


def presentation_lines(office: OfficeXml) -> Iterable[str]:
    presentation = office.read("ppt/presentation.xml")
    namespace = root_namespace(presentation, PRESENTATION_NAMESPACES, "presentation")
    slide_list = presentation.find(qualified(namespace, "sldIdLst"))
    if slide_list is None:
        return
    relationships = office.read("ppt/_rels/presentation.xml.rels")
    slides = {
        relation.get("Id"): relation.get("Target", "")
        for relation in relationships
        if relation.get("Type", "").endswith("/slide") and relation.get("TargetMode") != "External"
    }
    paragraph_tags = {qualified(name, "p") for name in DRAWING_NAMESPACES}
    text_tags = {qualified(name, "t") for name in DRAWING_NAMESPACES}
    breaks = {qualified(name, "br") for name in DRAWING_NAMESPACES}
    for number, item in enumerate(slide_list.findall(qualified(namespace, "sldId")), 1):
        reference = next((item.attrib[key] for key in RELATIONSHIP_IDS if key in item.attrib), None)
        target = slides.get(reference, "")
        path = posixpath.normpath(target.lstrip("/") if target.startswith("/") else f"ppt/{target}")
        if not path.startswith("ppt/slides/") or not path.endswith(".xml"):
            raise ValueError("Invalid slide relationship")
        slide = office.read(path)
        root_namespace(slide, PRESENTATION_NAMESPACES, "sld")
        title_pending = True
        for paragraph in slide.iter():
            if paragraph.tag not in paragraph_tags:
                continue
            parts = []
            for node in paragraph.iter():
                if node.tag in text_tags:
                    parts.append(node.text or "")
                elif node.tag in breaks:
                    parts.append(" ")
            text = "".join(parts).strip()
            if text:
                if title_pending:
                    yield f"Слайд {number}"
                    title_pending = False
                yield text


def cell_text(cell, date_mode: int) -> str:
    if cell.ctype == xlrd.XL_CELL_DATE:
        return xlrd.xldate_as_datetime(cell.value, date_mode).isoformat(sep=" ")
    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
        return "TRUE" if cell.value else "FALSE"
    if cell.ctype == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(cell.value, "#ERROR")
    if cell.ctype == xlrd.XL_CELL_NUMBER and cell.value.is_integer():
        return str(int(cell.value))
    return normalized(str(cell.value)).replace("\n", " ").replace("\t", " ")


def spreadsheet_lines(data: bytes) -> Iterable[str]:
    book = xlrd.open_workbook(file_contents=data, on_demand=True, ragged_rows=True)
    try:
        for index in range(book.nsheets):
            sheet = book.sheet_by_index(index)
            name_pending = True
            for number, row in enumerate(sheet.get_rows(), 1):
                values = [cell_text(cell, book.datemode) for cell in row]
                if any(value.strip() for value in values):
                    if name_pending:
                        yield f"Лист: {sheet.name}"
                        name_pending = False
                    yield f"Строка {number}: " + "\t".join(values).rstrip("\t")
            book.unload_sheet(index)
    finally:
        book.release_resources()


def extract_text(data: bytes, extension: str) -> str:
    if extension in TEXT_EXTENSIONS:
        try:
            content = normalized(data.decode("utf-8-sig"))
        except UnicodeDecodeError as error:
            raise SourceError(415, "Сохраните файл в кодировке UTF-8.") from error
        if len(content.split("\n")) > config.MAX_LINES:
            raise SourceError(413, "В источнике должно быть не больше 400 строк.")
    else:
        try:
            if extension == ".xls":
                content = collected_text(spreadsheet_lines(data))
            else:
                with ZipFile(BytesIO(data)) as archive:
                    office = OfficeXml(archive)
                    reader = word_lines if extension == ".docx" else presentation_lines
                    content = collected_text(reader(office))
        except SourceError:
            raise
        except (BadZipFile, DefusedXmlException, ParseError, xlrd.XLRDError, CompDocError, StructError,
                ValueError, RuntimeError, NotImplementedError, KeyError, IndexError, AssertionError, OverflowError) as error:
            raise SourceError(422, f"Не удалось прочитать файл {extension}. Проверьте формат и сохраните файл заново.") from error
    if not content.strip() or "\0" in content:
        raise SourceError(422, "В файле не найден доступный для анализа текст.")
    return content
