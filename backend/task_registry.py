import csv
from datetime import UTC, date, datetime, time, timedelta
from io import StringIO
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from .schemas import DecisionEvidence


REQUIRED_FIELDS = {"task_id", "title", "status", "assignee", "due_at", "updated_at"}
TaskIssue = Literal["missing", "overdue", "stale"]


class TaskCard(BaseModel):
    task_id: str
    title: str
    status: Literal["open", "done"]
    assignee: str | None
    due_at: str | None
    updated_at: str | None
    row: int
    evidence: DecisionEvidence


def parse_date_value(value: str) -> date | datetime:
    if len(value) == 10:
        return date.fromisoformat(value)
    moment = datetime.fromisoformat(value)
    if moment.utcoffset() is None:
        raise ValueError("У времени нужен часовой пояс.")
    return moment


def registry_reader(text: str):
    for delimiter in (",", ";", "\t"):
        reader = csv.reader(StringIO(text), delimiter=delimiter, strict=True)
        try:
            header = next(reader, [])
        except csv.Error:
            continue
        columns = [field.lstrip("\ufeff").strip().casefold() for field in header]
        if REQUIRED_FIELDS <= set(columns) and len(set(columns)) == len(columns):
            return reader, columns
    raise ValueError("В реестре CSV нужны столбцы task_id, title, status, assignee, due_at, updated_at.")


def read_registry(content: str, document_id: UUID, name: str) -> list[TaskCard]:
    reader, columns = registry_reader(content)
    raw_lines = content.split("\n")
    cards = []
    ids = set()
    end = reader.line_num
    try:
        for fields in reader:
            start, end = end + 1, reader.line_num
            if not any(value.strip() for value in fields):
                continue
            row = len(cards) + 2
            if len(fields) != len(columns):
                raise ValueError(f"В записи {row} число значений не совпадает с заголовком CSV.")
            values = dict(zip(columns, map(str.strip, fields), strict=True))
            task_id, title = values['task_id'], values['title']
            if not task_id or not title:
                raise ValueError(f"В записи {row} нужны идентификатор и название карточки.")
            if task_id in ids:
                raise ValueError(f"В записи {row} повторяется идентификатор карточки.")
            ids.add(task_id)
            status = values['status'].casefold()
            if status not in {"open", "done"}:
                raise ValueError(f"Допустимые статусы записи {row} в CSV: open и done.")
            due, updated = values['due_at'], values['updated_at']
            for field, value in [("due_at", due), ("updated_at", updated)]:
                if value:
                    try:
                        parse_date_value(value)
                    except ValueError as error:
                        raise ValueError(f"В записи {row} поле {field} должно быть датой YYYY-MM-DD или временем с часовым поясом.") from error
            cards.append(TaskCard(
                task_id=task_id, title=title, status=status, assignee=values['assignee'] or None,
                due_at=due or None, updated_at=updated or None, row=row,
                evidence=DecisionEvidence(
                    document_id=document_id, document_name=name, line_from=start, line_to=end,
                    quote="\n".join(raw_lines[start - 1:end]),
                ),
            ))
    except csv.Error as error:
        raise ValueError("Не удалось прочитать строку CSV. Проверьте разделители и кавычки.") from error
    return cards


def calendar_instant(value: str, timezone: ZoneInfo, *, end_of_day: bool = False) -> datetime:
    parsed = parse_date_value(value)
    if isinstance(parsed, datetime):
        return parsed.astimezone(UTC)
    day = parsed + timedelta(days=1) if end_of_day else parsed
    return datetime.combine(day, time.min, tzinfo=timezone).astimezone(UTC)


def task_issues(card: TaskCard | None, now: datetime, timezone: ZoneInfo, stale_after_days: int) -> list[TaskIssue]:
    if card is None:
        return ["missing"]
    if card.status == "done":
        return []
    flags: list[TaskIssue] = []
    if card.due_at and now >= calendar_instant(card.due_at, timezone, end_of_day=True):
        flags.append("overdue")
    if card.updated_at and now - calendar_instant(card.updated_at, timezone) > timedelta(days=stale_after_days):
        flags.append("stale")
    return flags
