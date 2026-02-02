FROM python:3.11-slim

WORKDIR /opt/red

# Required for psycopg
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
  && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir psycopg[binary]

# Copy EVERYTHING (core/, main.py, runtime/, etc.)
COPY . /opt/red

EXPOSE 7070

CMD ["python", "api/main.py"]
