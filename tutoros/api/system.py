from datetime import date
from io import BytesIO
import json
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field

from tutoros.api.workspace import Local
from tutoros.database import backup_database, backup_directory, connection
from tutoros.jobs import worker_alive
from tutoros.library_jobs import _client
from tutoros.llm import usage_summary
from tutoros.portable_update import backup_scope, prune_snapshots

router = APIRouter(prefix="/system", tags=["system"])


def daily_snapshot(database):
    # An atomic hard link publishes one complete online backup per database and day.
    folder = backup_directory(database)
    scope = backup_scope(database)
    prefix = f"daily-{scope}-"
    today = folder / f"{prefix}{date.today().isoformat()}.sqlite3"
    if not today.exists():
        temp = backup_database(database, prefix="snapshot-pending")
        try:
            try:
                today.hardlink_to(temp)
            except FileExistsError:
                pass
            except OSError:
                # Removable drives may not support hard links. Both snapshots are consistent.
                temp.replace(today)
        finally:
            temp.unlink(missing_ok=True)
    prune_snapshots(database, keep=today)


@router.get("/health")
def health(ws: Local):
    with connection(ws.database) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    return {"status": "ok", "workspace_id": ws.workspace_id, "schema_version": version}


@router.post("/connection-test")
def connection_test(ws: Local):
    client = _client(ws.database)
    client.chat([{"role": "user", "content": "请只回复连接成功。"}], purpose="connection_test",
                json_mode=False, max_tokens=10, temperature=0)
    return {"ok": True}


class CostSettings(BaseModel):
    input_per_million_cny: float | None = Field(None, ge=0, allow_inf_nan=False)
    output_per_million_cny: float | None = Field(None, ge=0, allow_inf_nan=False)
    daily_limit_cny: float | None = Field(None, gt=0, allow_inf_nan=False)
    monthly_limit_cny: float | None = Field(None, gt=0, allow_inf_nan=False)


def cost_file(database):
    return database.with_suffix(database.suffix + ".costs.json")


@router.put("/cost-settings")
def configure(body: CostSettings, ws: Local):
    path = cost_file(ws.database)
    temp = path.with_name(path.name + "." + uuid4().hex)
    try:
        temp.write_text(body.model_dump_json(), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return body


@router.get("/usage")
def usage(ws: Local):
    path = cost_file(ws.database)
    rates = CostSettings.model_validate_json(path.read_bytes()) if path.exists() else CostSettings()
    # The existing usage log timestamps and aggregation use UTC.
    from datetime import datetime, timezone

    today = datetime.now(timezone.utc).date().isoformat()
    result = {"settings": rates, "timezone": "UTC"}
    for key, prefix, limit in (("day", today, rates.daily_limit_cny), ("month", today[:7], rates.monthly_limit_cny), ("total", "", None)):
        counts = usage_summary(ws.database.parent / "llm_usage.jsonl", prefix)
        estimate = None
        if rates.input_per_million_cny is not None and rates.output_per_million_cny is not None:
            estimate = (counts["prompt_tokens"] * rates.input_per_million_cny +
                        counts["completion_tokens"] * rates.output_per_million_cny) / 1_000_000
        result[key] = {**counts, "estimated_cny": estimate,
                       "limit_reached": bool(counts["calls"]) and limit is not None and estimate is not None and estimate >= limit}
    return result


@router.post("/backups", status_code=201)
def backup(ws: Local):
    return {"filename": backup_database(ws.database).name}


@router.get("/diagnostics")
def diagnostics(ws: Local):
    with connection(ws.database) as conn:
        status_counts = {row[0]: row[1] for row in conn.execute("SELECT status,count(*) FROM jobs GROUP BY status")}
    # Only aggregate fields are exported. No arbitrary log, path, credential or student text.
    data = {**health(ws), "worker_online": worker_alive(ws.database), "jobs": status_counts}
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        archive.writestr("diagnostics.json", json.dumps(data, indent=2))
    return Response(stream.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="tutoros-diagnostics.zip"'})
