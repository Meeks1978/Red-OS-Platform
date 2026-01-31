from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
import os
import psycopg

router = APIRouter(tags=["runs"])


class CreateRunIn(BaseModel):
    session_id: str
    goal: str = Field(..., min_length=1)
    labels: dict = Field(default_factory=dict)


class CreateRunOut(BaseModel):
    run_id: str


def db_url() -> str:
    url = os.getenv("RED_DATABASE_URL")
    if not url:
        raise RuntimeError("RED_DATABASE_URL is not set")
    return url


@router.post("/runs", response_model=CreateRunOut)
def create_run(body: CreateRunIn):
    try:
        with psycopg.connect(db_url()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO runs (session_id, goal, labels)
                    VALUES (%s::uuid, %s, %s::jsonb)
                    RETURNING run_id
                    """,
                    (body.session_id, body.goal, body.labels),
                )
                run_id = cur.fetchone()[0]
            conn.commit()

        return CreateRunOut(run_id=str(run_id))

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
