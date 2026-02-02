FROM python:3.11-slim

WORKDIR /opt/red

RUN pip install --no-cache-dir fastapi uvicorn[standard] psycopg[binary] pydantic

COPY . /opt/red

EXPOSE 7071
CMD ["python", "-m", "app.main"]
