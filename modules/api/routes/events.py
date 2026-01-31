from fastapi import APIRouter, HTTPException
import os
import psycopg

router = APIRouter(tags=["events"])


def db_url() -> str:
    url = os.getenv("RED_DATABASE_URL")
    if not url:
        raise RuntimeError("RED_DATABASE_URL is not set")
    return url


@router.get("/runs/{run_id}/events")
def list_events(run_id: str):
    try:
        with psycopg.connect(db_url()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT created_at, seq, type, payload, prev_hash, hash
                    FROM events
                    WHERE run_id = %s::uuid
                    ORDER BY seq ASC
                    """,
                    (run_id,),
                )
                rows = cur.fetchall()

        return [
            {
                "created_at": str(r[0]),
                "seq": r[1],
                "type": r[2],
                "payload": r[3],
                "prev_hash": r[4],
                "hash": r[5],
            }
            for r in rows
        ]

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
