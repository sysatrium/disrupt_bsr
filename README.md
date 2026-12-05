# Meeting Intelligence Agent

Рабочее пространство проекта, где можно загружать документы, получать выводы DeepSeek и сверять их с точными цитатами. Рабочие пространства изолированы. Свежие документы обрабатывает серверный worker, поэтому можно закрыть вкладку и вернуться к результату позже.

## Локальный запуск

Нужен Docker Compose и локальный файл `.env` с `DEEPSEEK_API_KEY`. Формат есть в [`.env.example`](.env.example). Для файла вне рабочей папки передай его путь через `docker compose --env-file`. Ключ получает только worker.

```bash
docker compose --project-name meeting-intelligence up --build -d
```

Открой [рабочее пространство](http://127.0.0.1:8787). Создай проект, возьми учебный файл или выбери свой UTF-8 `.txt`, затем нажми «Загрузить и проанализировать». В результатах открой цитату и проверь выделенную строку исходника. Для проверки изоляции создай второй проект, вернись к первому и сравни списки источников. До 32 КБ и 400 строк на файл. Гостевой сеанс сохраняется в этом браузере до 30 дней.

Внешний DeepSeek обрабатывает загруженный текст. Для демонстрации используй учебные материалы. Публичный запуск через HTTPS отслеживается в [плане](docs/DEVELOPMENT_PLAN.md).

## Проверки

Интеграционные тесты используют отдельный Compose-проект и обходятся без ключа DeepSeek.

```bash
docker compose --project-name meeting-intelligence-ci build web
docker compose --project-name meeting-intelligence-ci --profile test run --build --rm tests
```

[Архитектура](docs/ARCHITECTURE.md) · [Продукт](docs/PRODUCT_DESIGN.md) · [Демокомплект](demo/pilot-launch/README.md) · [План](docs/DEVELOPMENT_PLAN.md)
