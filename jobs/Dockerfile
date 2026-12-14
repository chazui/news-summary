FROM python:3.11-slim

WORKDIR /app

COPY jobs/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY jobs/ jobs/
COPY prompts/ prompts/

ENV DATA_DIR=/data

CMD ["python", "-m", "jobs.job"]
