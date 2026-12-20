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

```
backend/
├── app/
│   ├── main.py                 # FastAPI app, CORS, lifespan (starts job worker)
│   ├── api/routes/             # HTTP layer
│   │   ├── resumes.py          # upload / analyze / match / optimize
│   │   ├── interviews.py       # mock interview start / answer
│   │   └── jobs.py             # poll async job status
│   ├── core/
│   │   ├── config.py           # Application settings (env variables)
│   │   └── error_templates.py  # User-facing error messages
│   ├── schemas/                # Pydantic request/response schemas
│   └── services/
│       ├── resume_service.py   # Upload + retrieve resume content
│       ├── interview_service.py
│       ├── pdf_service.py      # Markdown → PDF
│       ├── jobs/               # In-memory job queue + result store
│       ├── llm/                # Provider base class, factory, Gemini provider, LLM service
│       ├── parsers/            # PDF / DOCX / DOC / TXT parsing
│       ├── prompt/             # Prompt templates and builders
│       ├── storage/            # GCS helpers
│       └── validators/         # File, session and content moderation checks
├── tests/                      # pytest suite
├── Dockerfile                  # Image used by Cloud Run
├── pyproject.toml / poetry.lock
├── run.py                      # Development server (hot reload)
└── env.example                 # Environment variables template
```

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
| `/api/warmup`             | GET    | Wake the service via Firebase (uncached 204)        |
| `/api/resumes/`           | POST   | Upload resume file, returns `session_id`            |
| `/api/resumes/analyze`    | POST   | Queue analysis job, returns `job_id` (202)          |
| `/api/resumes/match`      | POST   | Queue resume–job match job, returns `job_id` (202)  |
| `/api/resumes/optimize`   | POST   | Queue optimization job, returns `job_id` (202)      |
| `/api/interviews/start`   | POST   | Queue mock interview question generation (202)     |
| `/api/interviews/answer`  | POST   | Queue evaluation of one answer (202)               |
| `/api/jobs/{job_id}`      | GET    | Poll job status / result                            |
| `/health`                 | GET    | Health check                                        |

LLM work runs on a single background worker. The queue and results live in process memory (results kept for 30 minutes), so the service is designed to run as a single instance.

### Directory Responsibilities

| Directory     | Responsibility                                        |
| ------------- | ----------------------------------------------------- |
| `api/routes/` | HTTP routing, request validation, response formatting |
| `core/`       | Application configuration, common dependencies        |
| `schemas/`    | Pydantic request/response schema definitions          |
| `services/`   | Business logic, external service integrations         |
Set JOB_RESULTS_BUCKET to a dedicated private GCS bucket to share job snapshots
across instances. Grant the runtime object read/create/delete permissions there.
Configure lifecycle deletion at age one day and disable versioning and soft delete
for these temporary results. The API enforces RESULT_TTL_SECONDS from submission
independently of physical deletion. Unset the variable for local in-memory use.
The queue stays local. Shared jobs have a ten-minute execution budget including
queue time. On cancellation the active worker records an interruption. After
abrupt termination the first poll past the deadline fences the old snapshot.
The user may explicitly retry within the original TTL. Duplicate retries of
the same parent share a job ID. External model calls may still incur charges
if interrupted after dispatch. Closing the page loses the retry prompt.

## Staged production rollout

1. Provision `resumai-platform-prod-job-results` in `asia-southeast1` with
   uniform access, enforced public access prevention, no soft delete or
   versioning and lifecycle deletion at age one day. Limit object access to
   the production runtime and approved administrators. The deploy identity
   needs bucket metadata read access. Check inherited IAM grants separately.
2. Release backend and frontend with both minimums at 1. Verify all five jobs,
   repeat lookup after an instance change and check interrupted-job recovery.
   Check that a fresh visible page sends one GET to `/api/warmup` and receives
   204. In QA with both minimums at 0, repeat from idle and compare first upload
   latency with and without the warmup request. No periodic requests should follow.
   Pre-rollout jobs held only in memory cannot migrate. Drain work before release.
3. Only after verification, deploy the same release with min_instances set
   to 0 and recovery_verified enabled. Watch failed jobs, early 404s, latency,
   CPU allocation and billing over the next day.
4. To roll back scaling, redeploy with min_instances set to 1. In an emergency
   run `gcloud run services update prod-service --project=resumai-platform --region=asia-southeast1 --min=1 --min-instances=1`.
   Keep the bucket binding and verify traffic and both minimums.
