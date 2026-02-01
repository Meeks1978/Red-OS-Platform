from fastapi import FastAPI

from red.modules.api.routes.sessions import router as sessions_router
from red.modules.api.routes.runs import router as runs_router
from red.modules.api.routes.execute import router as execute_router
from red.modules.api.routes.events import router as events_router

app = FastAPI(
    title="Red Platform",
    version="0.1.0",
    description="Governed execution platform (sessions, runs, events)",
)

app.include_router(sessions_router, prefix="/v1")
app.include_router(runs_router, prefix="/v1")
app.include_router(execute_router, prefix="/v1")
app.include_router(events_router, prefix="/v1")
