"""FastAPI service for the existing Quality PostgreSQL database."""
from __future__ import annotations

import os
import hmac
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

load_dotenv(os.getenv("QUALITY_ENV_FILE") or Path(__file__).with_name(".env"))
APP_MODE = os.getenv("APP_MODE", "local").strip().lower()
if APP_MODE not in {"local", "public"}:
    raise RuntimeError("APP_MODE must be 'local' or 'public'")
PUBLIC_WRITES = os.getenv("PUBLIC_WRITES", "false").strip().lower() in {"1", "true", "yes"}

required = ("DB_USER", "DB_PASSWORD", "DB_HOST", "DB_PORT", "DB_NAME")
missing = [key for key in required if not os.getenv(key)]
if missing:
    raise RuntimeError("Missing required database settings: " + ", ".join(missing))

database_url = URL.create(
    "postgresql+psycopg",
    username=os.environ["DB_USER"],
    password=os.environ["DB_PASSWORD"],
    host=os.environ["DB_HOST"],
    port=int(os.environ["DB_PORT"]),
    database=os.environ["DB_NAME"],
)
engine = create_engine(database_url, pool_pre_ping=True, pool_size=5, max_overflow=5)

app = FastAPI(title="Quality Management API", version="1.0.0", debug=False)
cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "http://localhost:5500,http://127.0.0.1:5500").split(",")
    if origin.strip()
]
github_pages_origin = os.getenv("GITHUB_PAGES_ORIGIN", "").strip()
if github_pages_origin:
    cors_origins.append(github_pages_origin)
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_origin_regex=None,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-Token"],
)

MAX_REQUEST_BYTES = 64 * 1024


class BodySizeLimitMiddleware:
    """Bound both Content-Length and streamed/chunked request bodies."""
    def __init__(self, app, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if scope.get("method") not in {"POST", "PATCH", "PUT"}:
            return await self.app(scope, receive, send)
        total = 0
        buffered = []
        while True:
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
            buffered.append(message)
            if total > self.max_bytes:
                body = b'{"detail":"Request body too large"}'
                await send({"type": "http.response.start", "status": 413,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
            if message["type"] != "http.request" or not message.get("more_body", False):
                break
        async def replay():
            return buffered.pop(0) if buffered else await receive()
        await self.app(scope, replay, send)


app.add_middleware(BodySizeLimitMiddleware, max_bytes=MAX_REQUEST_BYTES)


@app.middleware("http")
async def request_safety(request: Request, call_next):
    # Local docs remain available for development, but never through a public host.
    hostname = (request.url.hostname or "").lower()
    local_request = hostname in {"localhost", "127.0.0.1", "::1"}
    if (APP_MODE == "public" or not local_request) and request.url.path in {
        "/docs", "/redoc", "/openapi.json", "/docs-info"
    }:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    is_write = request.method in {"POST", "PATCH"} and (
        request.url.path == "/api/defects"
        or (request.method == "PATCH" and request.url.path.startswith("/api/measures/") and request.url.path.endswith("/status"))
    )
    if is_write and not (APP_MODE == "public" and PUBLIC_WRITES) and (
        APP_MODE == "public" or not local_request
    ):
        expected = os.getenv("WRITE_API_TOKEN", "")
        supplied = request.headers.get("X-API-Token", "")
        if not expected:
            return JSONResponse({"detail": "Публичная запись не настроена на сервере."}, status_code=503)
        if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
            return JSONResponse({"detail": "Для изменения данных введите API-токен."}, status_code=401)
    raw_length = request.headers.get("content-length")
    if raw_length:
        try:
            if int(raw_length) > MAX_REQUEST_BYTES:
                return JSONResponse({"detail": "Request body too large"}, status_code=413)
        except ValueError:
            return JSONResponse({"detail": "Invalid Content-Length"}, status_code=400)
    response = await call_next(request)
    if request.method == "GET" and request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.exception_handler(Exception)
async def safe_unexpected_error(request: Request, exc: Exception):
    # Never send exception messages, SQL, connection strings, or tracebacks to clients.
    return JSONResponse({"detail": "Внутренняя ошибка сервера."}, status_code=500)


@app.exception_handler(RequestValidationError)
async def safe_validation_error(request: Request, exc: RequestValidationError):
    # Pydantic's default response echoes submitted values; keep error bodies generic.
    return JSONResponse({"detail": "Некорректные входные данные."}, status_code=422)


def require_write_access(request: Request) -> None:
    """Allow explicitly enabled public demo writes, otherwise require a token."""
    hostname = (request.url.hostname or "").lower()
    if APP_MODE == "public" and PUBLIC_WRITES:
        return
    if APP_MODE == "local" and hostname in {"localhost", "127.0.0.1", "::1"}:
        return
    expected = os.getenv("WRITE_API_TOKEN", "")
    if not expected:
        raise HTTPException(503, "Публичная запись не настроена на сервере.")
    supplied = request.headers.get("X-API-Token", "")
    if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(401, "Для изменения данных введите API-токен.")


class DefectInput(BaseModel):
    defect_type_id: int = Field(gt=0)
    operation_id: int = Field(gt=0)
    part_code: str = Field(min_length=1, max_length=100)
    hours_lost: Decimal = Field(ge=Decimal("0.1"), le=100000, max_digits=10, decimal_places=1)
    is_repeat: bool = False
    reops_count: int | None = Field(default=None, ge=0, le=100000)
    defect_date: date | None = None


class StatusInput(BaseModel):
    status_id: int = Field(gt=0)


class MeasureInput(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    cause_id: int = Field(gt=0)
    area_id: int = Field(gt=0)
    role_id: int = Field(gt=0)
    due_date: date
    status_id: int = Field(gt=0)


def db_error() -> HTTPException:
    return HTTPException(status_code=503, detail="База данных временно недоступна.")


def jsonable(row: Any) -> dict[str, Any]:
    result = dict(row)
    for key, value in result.items():
        if isinstance(value, (date, Decimal)):
            result[key] = str(value) if isinstance(value, date) else float(value)
        elif key == "is_repeat":
            result[key] = bool(value)
    return result


def fetch_defects(conn, *, defect_type_id=None, repeat=None, date_from=None, date_to=None, limit=1000, offset=0):
    clauses, params = [], {"limit": limit, "offset": offset}
    if defect_type_id is not None:
        clauses.append("d.defect_type_id = :defect_type_id")
        params["defect_type_id"] = defect_type_id
    if repeat is not None:
        clauses.append("d.is_repeat = :repeat")
        params["repeat"] = int(repeat)
    if date_from:
        clauses.append("d.defect_date >= :date_from")
        params["date_from"] = date_from
    if date_to:
        clauses.append("d.defect_date <= :date_to")
        params["date_to"] = date_to
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(text(f"""
        SELECT d.id, d.code, d.defect_date, d.defect_type_id, dt.name AS type,
               dt.short_name AS type_short, d.area_id, a.name AS area,
               d.operation_id, o.name AS operation, d.part_id, p.code AS part,
               d.hours_lost, d.is_repeat, d.reops_count
        FROM defects d
        JOIN defect_types dt ON dt.id=d.defect_type_id
        JOIN areas a ON a.id=d.area_id
        JOIN operations o ON o.id=d.operation_id
        JOIN parts p ON p.id=d.part_id
        {where}
        ORDER BY d.defect_date DESC, d.id DESC
        LIMIT :limit OFFSET :offset
    """), params).mappings().all()
    return [jsonable(row) for row in rows]


@app.get("/")
def home():
    return {"message": "Quality Management API работает"}


@app.get("/db-check")
@app.get("/api/health")
def db_check(request: Request):
    try:
        with engine.connect() as conn:
            row = conn.execute(text("SELECT current_database() AS database, version() AS postgresql_version")).mappings().one()
        if APP_MODE == "local" and (request.url.hostname or "").lower() in {"localhost", "127.0.0.1", "::1"}:
            return {"status": "connected", **dict(row)}
        return {"status": "connected"}
    except SQLAlchemyError:
        raise db_error()


@app.get("/defects")
@app.get("/api/defects")
def get_defects(
    defect_type_id: int | None = Query(default=None, gt=0),
    repeat: bool | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = Query(default=1000, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "date_from не может быть позже date_to")
    try:
        with engine.connect() as conn:
            return fetch_defects(conn, defect_type_id=defect_type_id, repeat=repeat, date_from=date_from, date_to=date_to, limit=limit, offset=offset)
    except SQLAlchemyError:
        raise db_error()


@app.get("/api/defects/{defect_id}")
def get_defect(defect_id: int):
    try:
        with engine.connect() as conn:
            row = conn.execute(text("""
                SELECT d.id, d.code, d.defect_date, d.defect_type_id, dt.name AS type,
                       dt.short_name AS type_short, d.area_id, a.name AS area,
                       d.operation_id, o.name AS operation, d.part_id, p.code AS part,
                       d.hours_lost, d.is_repeat, d.reops_count
                FROM defects d JOIN defect_types dt ON dt.id=d.defect_type_id
                JOIN areas a ON a.id=d.area_id JOIN operations o ON o.id=d.operation_id
                JOIN parts p ON p.id=d.part_id WHERE d.id=:id
            """), {"id": defect_id}).mappings().first()
            if not row:
                raise HTTPException(404, "Дефект не найден")
            return jsonable(row)
    except SQLAlchemyError:
        raise db_error()


@app.post("/api/defects", status_code=201)
def create_defect(payload: DefectInput, request: Request):
    require_write_access(request)
    part_code = payload.part_code.strip()
    if not part_code:
        raise HTTPException(422, "Укажите код детали")
    try:
        with engine.begin() as conn:
            type_row = conn.execute(text("SELECT id, area_id, part_prefix FROM defect_types WHERE id=:id"), {"id": payload.defect_type_id}).mappings().first()
            if not type_row:
                raise HTTPException(422, "Неизвестный тип дефекта")
            operation = conn.execute(text("SELECT id FROM operations WHERE id=:id AND defect_type_id=:type_id"), {"id": payload.operation_id, "type_id": payload.defect_type_id}).first()
            if not operation:
                raise HTTPException(422, "Операция не соответствует выбранному типу дефекта")
            conn.execute(text("INSERT INTO parts (code) VALUES (:code) ON CONFLICT (code) DO NOTHING"), {"code": part_code})
            part_id = conn.execute(text("SELECT id FROM parts WHERE code=:code"), {"code": part_code}).scalar_one()
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('quality:defect-code'))"))
            next_num = conn.execute(text("SELECT COALESCE(MAX(id),0)+1001 FROM defects")).scalar_one()
            code = f"Д-{next_num}"
            defect_id = conn.execute(text("""
                INSERT INTO defects (code, defect_date, defect_type_id, area_id, operation_id,
                                     part_id, hours_lost, is_repeat, reops_count)
                VALUES (:code, :defect_date, :type_id, :area_id, :operation_id,
                        :part_id, :hours, :repeat, :reops)
                RETURNING id
            """), {
                "code": code, "defect_date": payload.defect_date or date.today(),
                "type_id": payload.defect_type_id, "area_id": type_row["area_id"],
                "operation_id": payload.operation_id, "part_id": part_id,
                "hours": payload.hours_lost, "repeat": int(payload.is_repeat),
                "reops": payload.reops_count if payload.reops_count is not None else int(payload.is_repeat),
            }).scalar_one()
            row = conn.execute(text("""
                SELECT d.id, d.code, d.defect_date, d.defect_type_id, dt.name AS type,
                       dt.short_name AS type_short, d.area_id, a.name AS area,
                       d.operation_id, o.name AS operation, d.part_id, p.code AS part,
                       d.hours_lost, d.is_repeat, d.reops_count
                FROM defects d JOIN defect_types dt ON dt.id=d.defect_type_id
                JOIN areas a ON a.id=d.area_id JOIN operations o ON o.id=d.operation_id
                JOIN parts p ON p.id=d.part_id WHERE d.id=:id
            """), {"id": defect_id}).mappings().one()
            return jsonable(row)
    except IntegrityError:
        raise HTTPException(409, "Запись конфликтует с ограничением базы данных")
    except SQLAlchemyError:
        raise db_error()


@app.get("/api/overview")
def overview(date_from: date | None = None, date_to: date | None = None):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "date_from не может быть позже date_to")
    try:
        with engine.connect() as conn:
            defects = fetch_defects(conn, date_from=date_from, date_to=date_to)
            total = len(defects)
            repeated = [d for d in defects if d["is_repeat"]]
            by_day: dict[str, dict[str, int]] = {}
            by_type: dict[str, dict[str, Any]] = {}
            ops: dict[tuple[int, int], dict[str, Any]] = {}
            for d in defects:
                day = d["defect_date"]
                by_day.setdefault(day, {"date": day, "defects": 0, "reops": 0})
                by_day[day]["defects"] += 1
                by_day[day]["reops"] += d["reops_count"]
                t = by_type.setdefault(d["type"], {"type": d["type"], "short_name": d["type_short"], "hours": 0.0, "count": 0})
                t["hours"] += d["hours_lost"]
                t["count"] += 1
                if d["is_repeat"]:
                    key = (d["operation_id"], d["defect_type_id"])
                    op = ops.setdefault(key, {"operation_id": d["operation_id"], "operation": d["operation"], "defect_type_id": d["defect_type_id"], "type": d["type"], "repeats": 0, "hours": 0.0})
                    op["repeats"] += 1
                    op["hours"] += d["hours_lost"]
            pending = conn.execute(text("""
                SELECT m.id, m.code, m.text, s.name AS status
                FROM measures m JOIN measure_statuses s ON s.id=m.status_id
                WHERE s.name='Проверка эффекта' ORDER BY m.id
            """)).mappings().all()
        return {
            "total": total, "repeats": len(repeated),
            "reops": sum(d["reops_count"] for d in defects),
            "hours": round(sum(d["hours_lost"] for d in defects), 2),
            "series": sorted(by_day.values(), key=lambda x: x["date"]),
            "types": sorted(by_type.values(), key=lambda x: x["hours"], reverse=True),
            "operations": sorted(ops.values(), key=lambda x: (-x["repeats"], -x["hours"]))[:8],
            "pending_measures": [dict(row) for row in pending],
        }
    except SQLAlchemyError:
        raise db_error()


@app.get("/api/causes")
def get_causes(operation_id: int | None = None, defect_type_id: int | None = None):
    try:
        with engine.connect() as conn:
            ops = conn.execute(text("""
                SELECT o.id AS operation_id, o.name AS operation, dt.id AS defect_type_id,
                       dt.name AS type, COUNT(*) FILTER (WHERE d.is_repeat=1) AS repeats,
                       COALESCE(SUM(d.hours_lost) FILTER (WHERE d.is_repeat=1),0) AS hours
                FROM operations o JOIN defect_types dt ON dt.id=o.defect_type_id
                LEFT JOIN defects d ON d.operation_id=o.id
                GROUP BY o.id,o.name,dt.id,dt.name
                HAVING COUNT(*) FILTER (WHERE d.is_repeat=1)>0
                ORDER BY repeats DESC,hours DESC LIMIT 8
            """)).mappings().all()
            selected = next((dict(x) for x in ops if (operation_id is None or x["operation_id"] == operation_id) and (defect_type_id is None or x["defect_type_id"] == defect_type_id)), None)
            if selected is None and (operation_id is not None or defect_type_id is not None):
                raise HTTPException(404, "Для выбранной операции или типа нет повторных дефектов")
            if selected is None and ops:
                selected = dict(ops[0])
            selected_type = defect_type_id or (selected["defect_type_id"] if selected else None)
            causes, why = [], []
            if selected_type:
                causes = conn.execute(text("""
                    SELECT c.id,c.code,c.text,c.corrective_action,g.id AS group_id,
                           g.letter,g.title AS group_title,dtc.sort_order
                    FROM defect_type_causes dtc JOIN causes c ON c.id=dtc.cause_id
                    JOIN cause_groups g ON g.id=c.group_id
                    WHERE dtc.defect_type_id=:id ORDER BY dtc.sort_order
                """), {"id": selected_type}).mappings().all()
                why = conn.execute(text("SELECT step_no,answer FROM defect_type_why WHERE defect_type_id=:id ORDER BY step_no"), {"id": selected_type}).mappings().all()
            return {"selected": selected, "operations": [jsonable(x) for x in ops], "causes": [jsonable(x) for x in causes], "why": [dict(x) for x in why]}
    except SQLAlchemyError:
        raise db_error()


@app.get("/api/measures")
def get_measures():
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT m.id,m.code,m.text,m.area_id,a.name AS area,m.role_id,r.name AS role,
                       m.due_date,m.status_id,s.name AS status,s.description AS status_description,
                       COALESCE(json_agg(json_build_object('id',c.id,'code',c.code,'text',c.text))
                         FILTER (WHERE c.id IS NOT NULL),'[]'::json) AS causes
                FROM measures m JOIN areas a ON a.id=m.area_id JOIN roles r ON r.id=m.role_id
                JOIN measure_statuses s ON s.id=m.status_id
                LEFT JOIN measure_causes mc ON mc.measure_id=m.id LEFT JOIN causes c ON c.id=mc.cause_id
                GROUP BY m.id,a.name,r.name,s.name,s.description ORDER BY m.id
            """)).mappings().all()
        return [jsonable(row) for row in rows]
    except SQLAlchemyError:
        raise db_error()


@app.post("/api/measures", status_code=201)
def create_measure(payload: MeasureInput, request: Request):
    """Create a measure only after the user explicitly selects its cause."""
    require_write_access(request)
    measure_text = payload.text.strip()
    if not measure_text:
        raise HTTPException(422, "Укажите описание мероприятия")
    try:
        with engine.begin() as conn:
            if not conn.execute(text("SELECT 1 FROM causes WHERE id=:id"), {"id": payload.cause_id}).first():
                raise HTTPException(422, "Неизвестная причина")
            if not conn.execute(text("SELECT 1 FROM areas WHERE id=:id"), {"id": payload.area_id}).first():
                raise HTTPException(422, "Неизвестный участок")
            if not conn.execute(text("SELECT 1 FROM roles WHERE id=:id"), {"id": payload.role_id}).first():
                raise HTTPException(422, "Неизвестная ответственная роль")
            if not conn.execute(text("SELECT 1 FROM measure_statuses WHERE id=:id"), {"id": payload.status_id}).first():
                raise HTTPException(422, "Неизвестный статус мероприятия")
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('quality:measure-code'))"))
            next_code = conn.execute(text("""
                SELECT COALESCE(MAX(CASE WHEN code ~ '^[0-9]+$' THEN code::integer END),0)+1
                FROM measures
            """)).scalar_one()
            code = f"{next_code:03d}"
            measure_id = conn.execute(text("""
                INSERT INTO measures (code,text,area_id,role_id,due_date,status_id)
                VALUES (:code,:text,:area_id,:role_id,:due_date,:status_id)
                RETURNING id
            """), {
                "code": code, "text": measure_text, "area_id": payload.area_id,
                "role_id": payload.role_id, "due_date": payload.due_date,
                "status_id": payload.status_id,
            }).scalar_one()
            conn.execute(text("""
                INSERT INTO measure_causes (measure_id,cause_id)
                VALUES (:measure_id,:cause_id)
            """), {"measure_id": measure_id, "cause_id": payload.cause_id})
            return {"id": measure_id, "code": code}
    except IntegrityError:
        raise HTTPException(409, "Мероприятие конфликтует с ограничением базы данных")
    except SQLAlchemyError as exc:
        if getattr(getattr(exc, "orig", None), "sqlstate", None) == "42501":
            raise HTTPException(503, "У пользователя приложения не настроены права создания мероприятий.")
        raise db_error()


@app.patch("/api/measures/{measure_id}/status")
def change_measure_status(measure_id: int, payload: StatusInput, request: Request):
    require_write_access(request)
    try:
        with engine.begin() as conn:
            if not conn.execute(text("SELECT 1 FROM measures WHERE id=:id"), {"id": measure_id}).first():
                raise HTTPException(404, "Мероприятие не найдено")
            if not conn.execute(text("SELECT 1 FROM measure_statuses WHERE id=:id"), {"id": payload.status_id}).first():
                raise HTTPException(422, "Неизвестный статус мероприятия")
            conn.execute(text("UPDATE measures SET status_id=:status_id WHERE id=:id"), {"status_id": payload.status_id, "id": measure_id})
            row = conn.execute(text("""
                SELECT m.id,m.code,m.status_id,s.name AS status
                FROM measures m JOIN measure_statuses s ON s.id=m.status_id WHERE m.id=:id
            """), {"id": measure_id}).mappings().one()
            return dict(row)
    except SQLAlchemyError:
        raise db_error()


@app.get("/api/references")
def get_references():
    try:
        with engine.connect() as conn:
            def rows(query):
                return [jsonable(r) for r in conn.execute(text(query)).mappings().all()]
            return {
                "types": rows("SELECT dt.id,dt.name,dt.short_name,dt.area_id,a.name AS area,dt.part_prefix,dt.avg_hours,dt.share_pct FROM defect_types dt JOIN areas a ON a.id=dt.area_id ORDER BY dt.id"),
                "areas": rows("SELECT id,name FROM areas ORDER BY id"),
                "operations": rows("SELECT o.id,o.name,o.defect_type_id FROM operations o ORDER BY o.defect_type_id,o.id"),
                "parts": rows("SELECT id,code FROM parts ORDER BY id"),
                "causes": rows("SELECT c.id,c.code,c.group_id,g.letter,g.title AS group_title,c.text,c.corrective_action FROM causes c JOIN cause_groups g ON g.id=c.group_id ORDER BY c.group_id,c.id"),
                "cause_groups": rows("SELECT id,letter,title FROM cause_groups ORDER BY id"),
                "why": rows("SELECT defect_type_id,step_no,answer FROM defect_type_why ORDER BY defect_type_id,step_no"),
                "type_causes": rows("SELECT defect_type_id,cause_id,sort_order FROM defect_type_causes ORDER BY defect_type_id,sort_order"),
                "statuses": rows("SELECT id,name,description,sort_order FROM measure_statuses ORDER BY sort_order"),
                "roles": rows("SELECT id,name,duties FROM roles ORDER BY id"),
                "abbreviations": rows("SELECT abbr,meaning FROM abbreviations ORDER BY abbr"),
            }
    except SQLAlchemyError:
        raise db_error()


@app.get("/docs-info")
def docs_info():
    return {"openapi": "/openapi.json", "note": "Interactive API documentation is available locally only"}
