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
  APP_MODE=public в .env выбирает публичный режим: Swagger закрыт и публичные
  POST/PATCH требуют токен даже если прокси передаёт backend локальный Host.
  Добавьте в настоящий quality-backend/.env точный frontend origin:
    GITHUB_PAGES_ORIGIN=https://<ваш-проект>.github.io
  Установите APP_MODE=public в этом .env.
  Сгенерируйте серверный ключ командой:
    py -c "import secrets; print(secrets.token_urlsafe(32))"
  Сохраните результат в quality-backend/.env как WRITE_API_TOKEN=... . Не
  коммитьте .env и никогда не копируйте этот ключ в JavaScript/GitHub Pages.
  При первой публичной записи сайт попросит ключ и держит его только в памяти
  текущей вкладки. В публичном режиме ключ нужен также при работе с localhost;
  для обычной локальной разработки задайте APP_MODE=local перед запуском.

  В панели CloudPub дополнительно включите авторизацию публикации, если сайт
  предназначен только для ограниченного круга лиц. Это защищает весь API на
  внешнем периметре; API-токен отдельно защищает операции записи. Для публичной
  демонстрации с GitHub Pages, которая должна загружать данные без входа,
  оставьте чтение API доступным и используйте токен для изменений.

Защитные ограничения API
  CORS разрешает локальные origins и настроенный GitHub Pages origin; пока
  GITHUB_PAGES_ORIGIN не задан, используется fallback на HTTPS *.github.io.
  Публичные /docs, /redoc, /openapi.json и /docs-info отвечают 404.
  Размер тела запроса ограничен 64 КБ, выдача дефектов — 1000 строк.
  Публичные записи закрыты без WRITE_API_TOKEN. Ошибки не возвращают traceback,
  SQL или строку подключения. Все переменные SQL параметризованы.

GET API для разделов: /api/health, /api/overview, /api/defects, /api/causes,
/api/measures, /api/references. Изменения: POST /api/defects и PATCH
/api/measures/{id}/status.
