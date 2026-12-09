# 审计：记录主体/租户/动作/资源/结果/来源。绝不落 Token、口令或原始敏感值。
import datetime as dt
import json

from enterprise import db as idb


def _iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def write(action: str, *, tenant_id: str | None = None, actor_id: str | None = None,
          resource: str | None = None, resource_id: str | None = None,
          result: str = "ok", ip: str | None = None, request_id: str | None = None,
          detail=None) -> None:
    try:
        if detail is not None:
            from enterprise import redact
            detail = redact.redact_obj(detail)
            detail = json.dumps(detail, ensure_ascii=False)[:2000]
        with idb.conn() as c:
            c.execute("INSERT INTO audit_log(ts,tenant_id,actor_id,action,resource,resource_id,"
                      "result,ip,request_id,detail) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (_iso(), tenant_id, actor_id, action, resource, resource_id,
                       result, ip, request_id, detail))
    except Exception:
        pass
