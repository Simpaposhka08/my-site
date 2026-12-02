Великолепный ВЕК — сайт с данными из существующей PostgreSQL базы quality.

Архитектура
  Frontend — статические HTML/CSS/JS файлы; GitHub Pages не содержит секретов.
  Backend — FastAPI в отдельной папке quality-backend.
  PostgreSQL остаётся локальным; публикуется только HTTP API через CloudPub.

Локальная разработка
  В quality-backend/.env сохраните параметры подключения к quality.
  Из папки quality-backend запустите:
    py -m pip install -r requirements.txt
    $env:APP_MODE='local'
    py -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
  Из папки сайта запустите статический сервер:
    py -m http.server 5500
  Откройте http://127.0.0.1:5500. Локальные изменения не требуют API-токена.
  /docs и /redoc остаются доступны только через localhost.

Публичная демонстрация через CloudPub
  CloudPub должен публиковать только http://127.0.0.1:8000. Порт PostgreSQL
  5433 наружу не публикуйте. CloudPub URL API задаётся в js/config.js.
  В quality-backend и новом окне PowerShell выполните:
    Remove-Item Env:APP_MODE -ErrorAction SilentlyContinue
    py -m uvicorn main:app --host 127.0.0.1 --port 8000
  В backend/.env настроен APP_MODE=public и PUBLIC_WRITES=true. Записи POST/PATCH
  доступны без токена: любой посетитель может добавлять дефекты и менять статусы
  мероприятий. Это публичная демонстрация без авторизации; CORS не мешает прямым
  HTTP-клиентам. Для локальной разработки задавайте APP_MODE=local перед запуском.
  CORS разрешает только точный GitHub Pages origin:
    GITHUB_PAGES_ORIGIN=https://simpaposhka08.github.io
  Не переносите параметры .env в JavaScript или GitHub Pages.

Защитные ограничения API
  CORS разрешает локальные origins и только точный GitHub Pages origin из
  GITHUB_PAGES_ORIGIN. Если origin пуст, публичная страница не сможет читать API.
  Публичные /docs, /redoc, /openapi.json и /docs-info отвечают 404.
  Размер тела запроса ограничен 64 КБ, выдача дефектов — 1000 строк.
  Публичная запись включена осознанно параметром PUBLIC_WRITES=true. Ошибки не
  возвращают traceback, SQL или строку подключения. SQL значения параметризованы.
  Часы дефекта вводятся с точностью до 0.1, как задано существующим столбцом БД.

GET API для разделов: /api/health, /api/overview, /api/defects, /api/causes,
/api/measures, /api/references. Изменения: POST /api/defects и PATCH
/api/measures/{id}/status. Вкладка мероприятий поддерживает отдельное создание
через POST /api/measures только с явным выбором причины. Автоматически создавать
мероприятие после POST дефекта нельзя: дефект связан с набором возможных причин
через defect_type_causes, а мероприятие — с явно выбранной причиной через
measure_causes; отдельной связи конкретного дефекта с причиной в схеме нет.

Для создания мероприятий пользователь БД quality_app должен иметь INSERT на
measures и measure_causes и USAGE/SELECT на measures_id_seq. Шаблон точечных
GRANT находится в quality-backend/grant_measure_create.sql. В исходной базе
этих прав пока нет; без их выдачи API безопасно вернёт 503.
