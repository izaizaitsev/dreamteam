# DreamTeam

Приложение для обработки обращений управляющей компании: импорт JSON, поиск похожих решённых кейсов, создание черновика через GigaChat и проверка ответа сотрудником.

## Запуск

1. Скопируйте `.env.example` в `.env` и настройте ключи в файле или позже в разделе «Настройки» приложения.
2. Запустите из корня репозитория:

   ```powershell
   docker compose up --build -d
   docker compose ps
   ```

3. Откройте `http://localhost:8000`. Backend доступен на `http://localhost:8001`, Qdrant — на `http://localhost:6333` при значениях портов по умолчанию.

Для остановки с сохранением данных используйте `docker compose down`. PostgreSQL хранится в томе `postgres-data`, документы и настройки — в `app-data`, а векторный индекс — в томе Qdrant.

При первом запуске с PostgreSQL backend переносит записи из прежнего файла `/data/appeals.sqlite3`, если он есть в сохранённом томе `app-data`. Перенос выполняется одной транзакцией и повторно не запускается. Исходный файл сохраняется. Для запуска Python без Compose можно задать `DATABASE_URL` или использовать прежний локальный файл `DATABASE_PATH`.

## Состав проекта

- `frontend/` — Next.js, React и TypeScript, отдельный Dockerfile.
- `backend/app/api/` — HTTP-маршруты FastAPI.
- `backend/app/services/` — обработка обращений, импорт, индексация и проверка черновиков.
- `backend/app/repositories/` — хранилище PostgreSQL и перенос записей из SQLite.
- `backend/app/integrations/` — Cloud.ru Embedding API, GigaChat и Qdrant.
- `compose.yaml` — контейнеры `frontend`, `backend`, `postgres`, `qdrant` и постоянные тома.

## Данные и обработка

Новые обращения импортируются из JSON с обязательными `external_id` и `text`; для решённых кейсов обязательны `external_id` и `appeal_text`. Поле `decision_text` содержит итоговый ответ, а не шаблон. Для существующего решённого кейса можно загрузить `.docx`: его текст извлекается в `decision_text`, файл сохраняется, а индекс строится по `appeal_text`.

Кнопка «Создать черновик» подбирает в Qdrant до двух шаблонов и пяти похожих обращений. GigaChat пишет один черновик ответа в стиле шаблонов. Затем, если Гарант подключён, приложение ищет действующие нормы по правовым утверждениям из черновика и отмечает подтверждённые фрагменты и вопросы для юриста. Сотрудник проверяет и одобряет текст, после чего может экспортировать Word-файл и отметить обращение решённым.

Актуальные решения и отличия от исходного ТЗ описаны в [спецификации](docs/ai_agent_incoming_appeals_module_spec.md#актуальное-состояние-проекта-04112026). Образцы JSON находятся в `examples/`.

## Авторизация и развёртывание

Перед запуском задайте в .env ADMIN_USERNAME (по умолчанию admin) и ADMIN_PASSWORD длиной от 12 символов. Регистрации нет.

Локальный запуск использует compose.yaml и .env.example. Боевой запуск использует самостоятельный compose.production.yaml и .env.production.example, скопированный в .env.production:

```sh
docker compose --env-file .env.production -f compose.production.yaml up --build -d
```

В боевых настройках заполните ADMIN_PASSWORD, POSTGRES_PASSWORD, QDRANT_API_KEY и фиксированный QDRANT_IMAGE. Интерфейс доступен по HTTP на порту 80 через nginx. Для новой базы Qdrant с текущим адаптером используйте `qdrant/qdrant:v1.18.3`. При переносе существующего тома сохраните прежнюю совместимую версию Qdrant.

nginx разрешает имена backend и frontend при запуске. Если эти контейнеры пересоздали отдельно, перезапустите nginx командой `docker compose --env-file .env.production -f compose.production.yaml restart nginx`.

Подробные локальные инструкции: [развёртывание](docs/DEPLOYMENT.md), [обработка обращений](docs/WORKFLOW.md). Все Markdown-файлы проекта, кроме README.md, хранятся в docs/ и не включаются в коммиты.
