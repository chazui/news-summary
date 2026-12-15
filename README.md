# NewsSummary

News aggregation and analysis application. Fetches RSS feeds (Bloomberg, NYT, CNBC, MarketWatch), rates each story using a local Ollama model (`gemma4:26b`), generates a market report, and serves results through a FastAPI app that also hosts the web page. The job runs on the host (cron); the API runs in Docker on your LAN.

## Components

- **Job** (`jobs/`) — fetches RSS feeds, rates stories in batches via Ollama, sorts by priority, generates a market report, writes `news.json` and `report.json` to `./data`.
- **API** (`api/`) — FastAPI. Serves `/` (the page in `frontend/`), `/v1/news`, `/v1/report`, `/v1/health`, reading from `./data`.
- **Prompts** (`prompts/`) — Markdown system prompts (`rate_entry.md`, `summarize.md`). Read from disk on each job run.

## Configuration

Copy `.env.example` to `.env` (used by the job):

| Variable                 | Default                  | Description                                        |
|--------------------------|--------------------------|----------------------------------------------------|
| `OLLAMA_HOST`            | `http://localhost:11434` | URL of the Ollama server (Ollama on the same host) |
| `OLLAMA_MODEL`           | `gemma4:26b`             | Model name                                         |
| `OLLAMA_NUM_CTX`         | `16384`                  | Context window (Ollama's default of 4096 truncates)|
| `OLLAMA_TIMEOUT_SECONDS` | `900`                    | Per-request timeout                                |
| `RATE_BATCH_SIZE`        | `15`                     | Stories rated per model call                       |
| `RATE_RETRIES`           | `4`                      | Retries per rating batch after a failed attempt    |
| `DATA_DIR`               | `<repo>/data`            | Where job output and logs are written              |

## Ollama server

Ollama runs on the same server as the job:

```bash
ollama pull gemma4:26b
ollama serve   # default 127.0.0.1:11434 is what the job uses
```

## Setup

The job runs directly on the host in a project-local conda env (`./.conda`, gitignored), so create it on the server once:

```bash
conda create -y -p ./.conda python=3.12
./.conda/bin/pip install -r jobs/requirements.txt
```

Run the job (from the repo root) to populate `data/`:

```bash
./.conda/bin/python -m jobs.job
```

The web page and API run in Docker:

```bash
docker compose up -d --build api      # web page + API on port 8080
```

Then open `http://<server-ip>:8080` from any machine on the LAN. Allow inbound TCP 8080 in the server's firewall if needed.

### Scheduling

Use host cron (set the host timezone to America/Chicago to match the old schedule), hourly 06:00-19:00:

```cron
0 6-19 * * * cd /path/to/NewsSummary && ./.conda/bin/python -m jobs.job >> job.log 2>&1
```

## Updating

```bash
git pull
docker compose up -d --build api   # only needed if api/ or frontend/ changed
```

The job picks up code and prompt changes on its next run; no rebuild.

## Local development

```bash
./.conda/bin/pip install -r jobs/requirements.txt -r api/requirements.txt
./.conda/bin/python -m jobs.job
./.conda/bin/uvicorn main:app --app-dir api --reload --port 8080
```

## Notes

- If the model returns malformed or wrong-length ratings for a batch, that batch is retried up to `RATE_RETRIES` times and then given default ratings (priority 0) rather than failing the job.
- `jobs/readnews.py` logs each fetch to `data/news_logs.jsonl` and tracks `data/current_newsID.json` (alongside the API JSON files).
