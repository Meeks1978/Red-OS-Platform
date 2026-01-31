from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
import os
import psycopg
import hashlib
import json

router = APIRouter(tags=["execute"])


class ExecuteIn(BaseModel):
    run_id: str
    intent: str = Field(..., min_length=1)
    args: dict = Field(default_factory=dict)


class ExecuteOut(BaseModel):
    accepted: bool = True


def db_url() -> str:
    url = os.getenv("RED_DATABASE_URL")
    if not url:
        raise RuntimeError("RED_DATABASE_URL is not set")
    return url


def hash_event(prev_hash: str | None, event_type: str, payload: dict) -> str:
    h = hashlib.sha256()
    h.update((prev_hash or "").encode("utf-8"))
    h.update(event_type.encode("utf-8"))
    h.update(json.dumps(payload, sort_keys=True).encode("utf-8"))
    return h.hexdigest()


@router.post("/execute", response_model=ExecuteOut)
def execute(body: ExecuteIn):
    payload = {
        "intent": body.intent,
        "args": body.args,
    }

    try:
        with psycopg.connect(db_url()) as conn:
            with conn.cursor() as cur:
                # fetch previous hash for chaining
                cur.execute(
                    """
                    SELECT hash
                    FROM events
                    WHERE run_id = %s::uuid
                    ORDER BY seq DESC
                    LIMIT 1
                    """,
                    (body.run_id,),
                )
                row = cur.fetchone()
                prev_hash = row[0] if row else None

                event_hash = hash_event(prev_hash, "IntentReceived", payload)

                cur.execute(
                    """
                    INSERT INTO events (run_id, type, payload, prev_hash, hash)
                    VALUES (%s::uuid, %s, %s::jsonb, %s, %s)
                    """,
                    (
                        body.run_id,
                        "IntentReceived",
                        payload,
                        prev_hash,
                        event_hash,
                    ),
                )
            conn.commit()

        return ExecuteOut()

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
