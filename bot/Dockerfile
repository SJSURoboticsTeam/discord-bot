FROM python:3.12-slim
WORKDIR /app
# SQLite runs inside the bot process (Python already includes the library).
# This adds the `sqlite3` shell for inspecting and editing the database.
RUN apt-get update && apt-get install -y --no-install-recommends sqlite3 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py schema.sql ./
COPY .env .
# Keep the database on a volume so it survives replacing the container.
ENV DATABASE_PATH=/data/team-tracker.db
VOLUME /data
# Dashboard API. Put an HTTPS reverse proxy or tunnel in front of it.
ENV API_HOST=0.0.0.0
EXPOSE 8080
CMD ["python", "-u", "bot.py"]
