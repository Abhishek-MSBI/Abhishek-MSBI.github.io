# RWD Harmonization Engine MVP (Working Scaffold)

This folder contains a runnable MVP scaffold implementing the architecture blueprint with:

- FastAPI backend (`app/backend/main.py`)
- SQLite metadata store
- Mock harmonization job execution with generated artifacts
- Minimal web UI (`app/frontend/index.html`)

## Run locally

### 1) Backend

```bash
cd app/backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

### 2) Frontend

In a second shell:

```bash
cd app/frontend
python -m http.server 5173
```

Open `http://localhost:5173`.

## Implemented endpoints (MVP)

- `GET /api/v1/health`
- `POST /api/v1/projects`
- `GET /api/v1/projects`
- `POST /api/v1/projects/{project_id}/datasets`
- `GET /api/v1/projects/{project_id}/datasets`
- `POST /api/v1/harmonizations`
- `GET /api/v1/harmonizations/{job_id}`
- `GET /api/v1/harmonizations/{job_id}/outputs`
- `GET /api/v1/datasets/{dataset_id}/metadata/issues`
