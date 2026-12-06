"""Read the versioned demo dataset for the project bootstrap workflow."""

import argparse
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path


DEFAULT_MANIFEST = Path(__file__).with_name("pilot-launch") / "manifest.json"
SEED_KINDS = {"minutes", "decision", "correspondence", "task_register"}
UPLOAD_KINDS = {"transcript", "minutes_draft"}
MEETING_KINDS = {"minutes", "transcript", "minutes_draft"}


@dataclass(frozen=True)
class DemoDocument:
    path: str
    kind: str
    content: str
    meeting_key: str | None
    meeting_date: date | None


@dataclass(frozen=True)
class DemoPackage:
    package_id: str
    version: str
    title: str
    timezone: str
    stale_after_days: int
    seed: tuple[DemoDocument, ...]
    manual_upload: tuple[DemoDocument, ...]
    owner_name: str | None = None
    participants: tuple[str, ...] = ()


def _read_documents(root: Path, entries: list[dict], kinds: set[str]) -> tuple[DemoDocument, ...]:
    documents = []
    for entry in entries:
        relative = Path(entry["path"])
        path = (root / relative).resolve()
        if relative.is_absolute() or not path.is_relative_to(root):
            raise ValueError(f"Путь выходит за пределы пакета: {relative}")
        kind = entry["kind"]
        if kind not in kinds:
            raise ValueError(f"Недопустимый тип для этой группы: {kind}")
        suffix = ".csv" if kind == "task_register" else ".txt"
        if path.suffix != suffix:
            raise ValueError(f"Ожидался файл {suffix}: {relative}")
        content = path.read_text(encoding="utf-8")
        if not content.strip():
            raise ValueError(f"Пустой документ: {relative}")
        meeting_key = entry.get("meeting_key")
        meeting_date = entry.get("meeting_date")
        if kind in MEETING_KINDS and not (meeting_key and meeting_date):
            raise ValueError(f"Укажите идентификатор и дату встречи: {relative}")
        documents.append(DemoDocument(
            path=path.relative_to(root).as_posix(),
            kind=kind,
            content=content,
            meeting_key=meeting_key,
            meeting_date=date.fromisoformat(meeting_date) if meeting_date else None,
        ))
    return tuple(documents)


def load_demo_package(manifest_path: Path = DEFAULT_MANIFEST) -> DemoPackage:
    manifest_path = manifest_path.resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["schema_version"] != 1:
        raise ValueError(f"Неподдерживаемая версия манифеста: {manifest['schema_version']}")
    project = manifest["project"]
    seed = _read_documents(manifest_path.parent, manifest["seed"], SEED_KINDS)
    manual = _read_documents(manifest_path.parent, manifest["manual_upload"], UPLOAD_KINDS)
    paths = [document.path for document in (*seed, *manual)]
    if len(set(paths)) != len(paths):
        raise ValueError("Документ указан в манифесте несколько раз")
    team = manifest.get("team")
    owner_name = None
    participants = ()
    if team is not None:
        if not isinstance(team["participants"], list) or not all(
            isinstance(name, str) for name in [team["owner"], *team["participants"]]
        ):
            raise ValueError("Укажите имя владельца и список имён участников")
        names = [name.strip() for name in [team["owner"], *team["participants"]]]
        if any(not name or len(name) > 100 for name in names) or len(names) > 50:
            raise ValueError("Нужно от 1 до 50 имён участников длиной до 100 знаков")
        if len({name.casefold() for name in names}) != len(names):
            raise ValueError("Имена участников в демокомплекте не должны повторяться")
        owner_name, *other_names = names
        participants = tuple(other_names)
    return DemoPackage(
        package_id=manifest["package_id"],
        version=manifest["version"],
        title=project["title"],
        timezone=project["timezone"],
        stale_after_days=project["stale_after_days"],
        seed=seed,
        manual_upload=manual,
        owner_name=owner_name,
        participants=participants,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Загрузить и проверить демокомплект")
    parser.add_argument("manifest", type=Path, nargs="?", default=DEFAULT_MANIFEST)
    args = parser.parse_args()
    try:
        package = load_demo_package(args.manifest)
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(1, f"Ошибка демокомплекта: {error}\n")
    print(f"{package.title} · {package.package_id}@{package.version}")
    print(f"Начальные источники: {len(package.seed)}. Для ручной загрузки: {len(package.manual_upload)}.")
