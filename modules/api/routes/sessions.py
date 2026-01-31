from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
import os
import psycopg

router = APIRouter(tags=["sessions"])


class CreateSessionIn(BaseModel):
    owner: str = Field(..., min_length=1)
    context: dict = Field(default_factory=dict)


class CreateSessionOut(BaseModel):
    session_id: str


def db_url() -> str:
    url = os.getenv("RED_DATABASE_URL")
    if not url:
        raise RuntimeError("RED_DATABASE_URL is not set")
    return url


@router.post("/sessions", response_model=CreateSessionOut)
def create_session(body: CreateSessionIn):
    try:
        with psycopg.connect(db_url()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO sessions (owner, context)
                    VALUES (%s, %s::jsonb)
                    RETURNING session_id
                    """,
                    (body.owner, body.context),
                )
                session_id = cur.fetchone()[0]
            conn.commit()

        return CreateSessionOut(session_id=str(session_id))

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
