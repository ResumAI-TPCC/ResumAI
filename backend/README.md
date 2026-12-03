# ResumAI Backend

ResumAI Backend Service - An AI-powered resume optimization assistant API built with FastAPI.

## Tech Stack

- **Framework**: FastAPI + Uvicorn
- **Configuration**: Pydantic Settings (`app/core/config.py`, read from `.env`)
- **LLM**: Google Gemini via LangChain (`langchain-google-genai`)
- **Storage**: Google Cloud Storage
- **Document parsing**: pypdf, python-docx
- **Tooling**: Poetry, Ruff, pytest (+ pytest-asyncio)

## Project Structure

Paths below are relative to `backend/`.

| Path | Responsibility |
| --- | --- |
| `app/main.py` | FastAPI application, CORS, and lifecycle; no background worker |
| `app/api/routes/resumes.py` | Upload, analyze, match, and optimize endpoints |
| `app/api/routes/interviews.py` | Mock interview questions and answer evaluation |
| `app/core/config.py` | Environment settings, request deadline, and concurrency limit |
| `app/core/error_templates.py` | User-facing error messages |
| `app/schemas/` | Pydantic request and completed-response schemas |
| `app/services/request_executor.py` | Admission control and execution within the HTTP request deadline |
| `app/services/resume_service.py` | Upload and retrieve resume content |
| `app/services/interview_service.py` | Interview generation and evaluation |
| `app/services/pdf_service.py` | Convert optimized Markdown to PDF |
| `app/services/llm/` | Provider interface, factory, Gemini provider, and LLM service |
| `app/services/rag/` | Lazy retrieval initialized within an analysis request |
| `app/services/parsers/`, `prompt/`, `storage/`, `validators/` | Parsing, prompt construction, GCS access, and validation |
| `tests/` | pytest suite |
| `Dockerfile` | Cloud Run container image |
| `pyproject.toml`, `poetry.lock` | Python dependencies and tool configuration |
| `run.py`, `env.example` | Development server and environment template |

## Quick Start

### 1. Create Virtual Environment

```bash
cd backend
python3 -m venv venv
source venv/bin/activate  # macOS/Linux
# or venv\Scripts\activate  # Windows
```

### 2. Install Dependencies

```bash
pip install poetry
poetry install --no-root # Install dependencies from poetry.lock file
```

### 3. Configure Environment Variables

Rename the `env.example` file to `.env` file or run below command
```bash
cp env.example .env
```

GCS upload requires additional variables:

- `GCP_PROJECT_ID`
- `GCS_BUCKET_NAME`
- `GCS_OBJECT_PREFIX` (default: `resumes`)

### 4. Authentication for Local Development (Google Cloud)

Team members need to set up Application Default Credentials (ADC) on their local machines:

1. Install [Google Cloud SDK](https://cloud.google.com/sdk/docs/install).
2. Run the following command in your terminal:
   ```bash
   gcloud auth application-default login
   ```
3. Follow the browser prompts to log in with your Google account.

This allows the backend to securely access GCS without sharing JSON key files.

### 5. Start Server

```bash
python run.py
```

Server runs at http://localhost:8000 by default.

### 6. Add a new package

If any new package needs to be added to this project, please
```bash
poetry add <package-name>
# this will automatically update poetry.lock and pyproject.toml
# and also install the package to your environment
```

## Running Tests and Lint

```bash
pytest          # all tests
ruff check .    # lint
```

## API Endpoints

Interactive docs: http://localhost:8000/api/docs

| Endpoint                  | Method | Description                                         |
| ------------------------- | ------ | --------------------------------------------------- |
| `/api/resumes/`           | POST   | Upload resume file, returns `session_id`            |
| `/api/resumes/analyze`    | POST   | Return completed suggestions (`200`)              |
| `/api/resumes/match`      | POST   | Return match score, breakdown, and suggestions (`200`) |
| `/api/resumes/optimize`   | POST   | Return optimized PDF as base64 (`200`)             |
| `/api/interviews/start`   | POST   | Return generated interview questions (`200`)       |
| `/api/interviews/answer`  | POST   | Return answer evaluation and feedback (`200`)      |
| `/health`                 | GET    | Health check                                        |

Successful LLM responses have `code: 200`, `status: "ok"`, and the completed
business result in `data`. Resume upload returns `201`. Errors use the HTTP
status and a readable `detail` message. The current backend has no job submission
or polling API.

### Request Execution and Limits

Each LLM endpoint awaits `RequestExecutor.execute()` before responding. Resume
validation, storage reads, optional RAG, provider retries, and PDF generation
share the same operation deadline. RAG initializes lazily within an active
request. There is no startup worker, pending queue, or process-local result store.

| Setting | Default | Deployment behavior |
| --- | --- | --- |
| `LLM_REQUEST_TIMEOUT_SECONDS` | `240` | Must be greater than 0 and less than 300; QA CD sets `50`, production CD sets `240` |
| `LLM_MAX_CONCURRENT_REQUESTS` | `1` | Maximum active LLM operations per process; excess requests fail immediately with `429` and `Retry-After: 5` |

An expired deadline produces `504`. The frontend does not automatically retry
a failed analysis POST. The admission counter is per Uvicorn worker, so raising
worker or Cloud Run instance counts also increases total possible concurrency.

Client-disconnect cancellation is best effort: it depends on the proxy forwarding
the disconnect to the ASGI server, so the independent application deadline is
still required. Cancelling a Python coroutine cannot instantly stop synchronous
thread work. Blocking RPCs therefore have finite timeouts, and PDF/RAG work uses
bounded workers; a timed-out PDF keeps its worker slot until the real operation
finishes, so later requests cannot build an unbounded backlog.

### Cloud Run Deployment

Backend CD deploys automatic scaling with service and revision minima of zero,
service and revision maxima of one, `--cpu-throttling`, and `--timeout=300s`.
These flags must ship with this request-bound implementation; switching only
the flags on an old background-worker image would interrupt its job processing.

Production frontend CD resolves the Cloud Run URL and calls it directly, with
a 270-second browser deadline around the 240-second operation budget. Production
`ALLOWED_ORIGINS` must contain the exact frontend origins. The deploy flags use
a custom dictionary delimiter so comma-separated origin lists remain one
environment variable value.

QA keeps its configured API URL and current Cloud Run invocation policy. Its
50-second operation budget leaves headroom below the 60-second Firebase Hosting
rewrite timeout; the route still needs verification for cold-start overhead.

Deploy the frontend that accepts both legacy `202` responses and new `200`
results before deploying this backend. Production CD enforces that order when
both components are selected. QA's backend CD waits for frontend CI and CD to
succeed for the same source commit and CI attempt, blocking on failure,
cancellation, or a 15-minute timeout. Let accepted legacy jobs finish before
the cutover and require already-open browser tabs to reload the compatible
bundle; a successful frontend deployment cannot update those tabs automatically.
See the
[request-based billing rollout runbook](https://github.com/ResumAI-TPCC/ResumAI-infra/blob/develop/docs/runbook-request-based-billing.md)
for recovery settings, safe release order, and post-deployment verification.

### Directory Responsibilities

| Directory     | Responsibility                                        |
| ------------- | ----------------------------------------------------- |
| `api/routes/` | HTTP routing, request validation, response formatting |
| `core/`       | Application configuration, common dependencies        |
| `schemas/`    | Pydantic request/response schema definitions          |
| `services/`   | Business logic, external service integrations         |
