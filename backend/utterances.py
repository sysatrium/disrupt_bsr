import re


_TIMESTAMP = re.compile(r"^\s*\[\d{1,2}:\d{2}(?::\d{2})?\]\s*")
_SPEAKER = re.compile(r"^[А-ЯЁ][а-яё-]+(?: [А-ЯЁ][а-яё-]+){0,2}:\s*")
_EXPLICIT_TASK = re.compile(
    r"^(?:[а-яё-]+(?:\s+[а-яё-]+){0,2},\s*)?"
    r"(?:подготовь(?:те)?|собери(?:те)?|пришли(?:те)?|отправь(?:те)?|сделай(?:те)?|"
    r"проверь(?:те)?|размести(?:те)?|назначь(?:те)?|закажи(?:те)?|оформи(?:те)?|"
    r"добавь(?:те)?|предоставь(?:те)?|уточни(?:те)?|обнови(?:те)?|согласуй(?:те)?|"
    r"заверши(?:те)?|закончи(?:те)?|сверь(?:те)?)\b",
    re.I,
)
_TASK_COMMITMENT = re.compile(
    r"\b(?:поруча(?:ю|ем)|поручил[аи]?|попросил[аи]?|обязу(?:юсь|ется)|берусь)\s+\S",
    re.I,
)
_TASK_LABEL = re.compile(r"^\s*(?:поручение|задача)\s*[:—-]\s*\S", re.I)
_OUTCOME = re.compile(
    r"\b(?:назначил[аи]?|назначен[аы]?|одобрил[аи]?|одобрен[аоы]?|"
    r"утвердил[аи]?|утвержд[её]н[аоы]?|выделил[аи]?|выделен[аоы]?|"
    r"согласовал[аи]?|согласован[аоы]?|оплатил[аи]?|оплачен[аоы]?)\b",
    re.I,
)
_REPORTED_CONTEXT = re.compile(
    r"\b(?:решени[еяюим]\w*|протокол\w*|комитет\w*|комисси\w*|совет\w*|"
    r"ранее|уже|вчера|в прошл\w+|насколько помню|по данным|по итогам)\b",
    re.I,
)
_APPOINTMENT = re.compile(r"\bназнач(?:ил[аи]?|ен[аы]?)\b", re.I)
_ACTION_INFINITIVE = re.compile(
    r"\b(?:подготовить|собрать|проверить|сделать|отправить|разместить|обновить|согласовать|"
    r"сверить|предоставить|завершить|передать|провести|уточнить|разослать|оформить)\b",
    re.I,
)
_PAST_FACT = re.compile(
    r"\b(?:получил[аи]?|подписал[аи]?|опубликовал[аи]?|завершил[аи]?|закрыл[аи]?|"
    r"отправил[аи]?|передал[аи]?|вступил[аи]?|потратил[аи]?|составля(?:ет|ют)|"
    r"действу(?:ет|ют)|финансиру(?:ется|ются)|остал(?:ся|ась|ось|ись))\b",
    re.I,
)
_HYPOTHETICAL = re.compile(r"^(?:предлага(?:ю|ем)|может быть|возможно|было бы неплохо)\b", re.I)


def utterance_text(line: str) -> str:
    return _SPEAKER.sub("", _TIMESTAMP.sub("", line.strip())).strip()


def has_explicit_assignment(quote: str) -> bool:
    for line in quote.splitlines():
        text = utterance_text(line)
        if "?" in text:
            continue
        if _EXPLICIT_TASK.match(text) or _TASK_COMMITMENT.search(text):
            return True
        if _TASK_LABEL.match(_TIMESTAMP.sub("", line)) and _ACTION_INFINITIVE.search(text):
            return True
    return False


def is_reported_outcome(quote: str) -> bool:
    lines = [text for line in quote.splitlines() if (text := utterance_text(line))]
    return bool(lines) and all(
        (_APPOINTMENT.search(text) or (_REPORTED_CONTEXT.search(text) and (_OUTCOME.search(text) or _PAST_FACT.search(text))))
        and not _ACTION_INFINITIVE.search(text)
        for text in lines
    ) and not has_explicit_assignment(quote)


def is_prior_fact_candidate(line: str) -> bool:
    text = utterance_text(line)
    if "?" in text or has_explicit_assignment(line):
        return False
    return is_reported_outcome(line)


def has_only_discussion(quote: str) -> bool:
    lines = [text for line in quote.splitlines() if (text := utterance_text(line))]
    return bool(lines) and all(text.endswith("?") or _HYPOTHETICAL.match(text) for text in lines)
