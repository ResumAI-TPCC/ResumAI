# ResumAI

ResumAI is an AI-powered resume optimization assistant (monorepo containing backend and frontend).

Users upload a resume and can:

- **Analyze** it and get prioritized improvement suggestions
- **Match** it against a job description (or job title / company) and get a score breakdown
- **Optimize** it into a rewritten resume, downloadable as PDF
- **Practice a mock interview** with questions tailored to the resume and JD, with per-answer feedback

## Architecture

The browser sends a request to FastAPI, which reads the uploaded resume from
Cloud Storage, calls Gemini through LangChain, and returns the completed result
in that same HTTP response. All LLM operations run inside the active request;
there is no background job queue or process-local result store.

- **Backend** (`backend/`): FastAPI, Python 3.11+, Poetry. Uploads go to GCS keyed by a `session_id` (no user accounts; sessions expire after 24 h). LLM endpoints await `services/request_executor.py` and return `200 OK` with the business result in `data`.
- **Frontend** (`frontend/`): React 18, Vite, Tailwind CSS 3. Single-page layout; state lives in `pages/ResumeAnalysisPage.jsx` and is persisted to `localStorage`. Production calls the Cloud Run URL directly; QA retains its configured API route.
- **Docs** (`doc/`): design doc and QA reports.

### API overview

Application endpoints are under `/api` and successful responses contain
`{ code, status, data }`. Interactive docs are served at `/api/docs`; the health
check is at `/health`.

| Method | Path | Description |
| ------ | ---- | ----------- |
| POST | `/api/resumes/` | Upload a resume (PDF/DOCX/DOC/TXT, max 5 MB); `201` with `session_id` |
| POST | `/api/resumes/analyze` | `200` with completed improvement suggestions |
| POST | `/api/resumes/match` | `200` with match score, breakdown, and suggestions |
| POST | `/api/resumes/optimize` | `200` with the optimized PDF encoded as base64 |
| POST | `/api/interviews/start` | `200` with generated mock interview questions |
| POST | `/api/interviews/answer` | `200` with evaluation of one interview answer |
| GET | `/health` | Health check |

The executor admits one LLM operation per process by default. Excess requests
receive `429` with `Retry-After`; an operation that exceeds its configured
deadline receives `504`. The frontend presents the error without automatically
resubmitting the POST. The new backend does not expose a job-polling endpoint.

## Getting started (for collaborators)

### Backend (development)

1. Create and activate a Python virtualenv inside `backend/`.

```bash
cd backend
python -m venv venv
# Windows
venv\Scripts\activate
# macOS/Linux
source venv/bin/activate
```

2. Install dependencies and configure env

```bash
pip install poetry
poetry install --no-root
cp env.example .env
```

Fill in `GEMINI_API_KEY`, `GCP_PROJECT_ID` and `GCS_BUCKET_NAME` in `.env`. For local GCS access, set up Application Default Credentials:

```bash
gcloud auth application-default login
```

3. Start the backend (development, hot reload on http://localhost:8000)

```bash
python run.py
```

### Frontend (development)

```bash
cd frontend
npm ci
cp .env.example .env
npm run dev
```

## Testing & linting

Run these before pushing; CI runs the same checks on every PR to `develop` / `main`.

| | Lint | Tests |
| - | ---- | ----- |
| Backend (`backend/`) | `ruff check .` | `pytest` |
| Frontend (`frontend/`) | `npm run lint` | `npm test` |

## Deployment

Pushing to `develop` deploys to the QA environment automatically (Cloud Run `test-service` + Firebase `platform_site`). Production (`prod-service` + `app_site`) is deployed by manually running the **Production CD** workflow on `main`. See `.github/workflows/`.

Both backend workflows explicitly use request-based billing, automatic scaling
from zero, a one-instance ceiling, and a 300-second Cloud Run request timeout.
Application deadlines differ by route:

| Environment | API route | Application deadline |
| --- | --- | --- |
| QA | Existing `VITE_API_BASE_URL`; retains the current invocation policy | 50 seconds, below Firebase Hosting's 60-second rewrite limit |
| Production | Cloud Run `status.url` plus `/api`, resolved during frontend CD | 240 seconds; browser deadline is 270 seconds |

Publish the frontend compatible with both old `202` responses and new `200`
results before the backend. Production CD enforces that order when both deploy
inputs are selected. Backend-only production deployment requires that frontend
to be live already. QA's backend CD waits for successful frontend CI and CD for
the same source commit and CI attempt; failure, cancellation, or a 15-minute wait
timeout blocks the backend. The gate matches source identity in the frontend CD
run name rather than that workflow's own default-branch SHA.

Before the backend cutover, let accepted legacy jobs finish and have users
reload already-open tabs: publishing the compatible frontend does not replace
JavaScript that is already running in a browser. The deployment gate checks the
published bundle, not active clients or pending in-memory jobs. Ensure production CORS allows
the actual Firebase/custom origins before switching its frontend to the direct
Cloud Run URL.

Follow the [request-based billing rollout runbook](https://github.com/ResumAI-TPCC/ResumAI-infra/blob/develop/docs/runbook-request-based-billing.md)
for release order, CORS, old revision tags, and billing verification. Terraform's
recovery settings ignore changes to live revision templates, so changing the
infrastructure repository alone does not apply these settings to running services.

## Contributing

- Branch from `develop` and open PRs against `develop`.
- Fill in the PR template (`.github/pull_request_template.md`), including the Jira ticket number (`RA-xxx`).
- Add dependencies with `poetry add <pkg>` / `npm install <pkg>` so lockfiles stay in sync.
- Follow existing code style and run linters/tests before pushing.

## More info

- Backend details: [`backend/README.md`](backend/README.md)
- Frontend details: [`frontend/README.md`](frontend/README.md)
- Design doc: [`doc/design.md`](doc/design.md)
