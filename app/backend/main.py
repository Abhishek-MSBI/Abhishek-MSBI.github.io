from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Optional
from uuid import uuid4

import pandas as pd
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlmodel import Field, Session, SQLModel, create_engine, select

APP_DIR = Path(__file__).parent
DB_PATH = APP_DIR / "rwd_harmonizer.db"
ARTIFACTS_DIR = APP_DIR / "artifacts"
ARTIFACTS_DIR.mkdir(exist_ok=True)

engine = create_engine(f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False})


class Project(SQLModel, table=True):
    id: str = Field(primary_key=True)
    name: str
    owner: str
    created_at: datetime = Field(default_factory=datetime.utcnow)


class Dataset(SQLModel, table=True):
    id: str = Field(primary_key=True)
    project_id: str = Field(index=True)
    name: str
    species: str = "human"
    reference_build: str = "hg38"
    status: str = "registered"
    created_at: datetime = Field(default_factory=datetime.utcnow)


class HarmonizationJob(SQLModel, table=True):
    id: str = Field(primary_key=True)
    project_id: str
    status: str = "queued"
    created_at: datetime = Field(default_factory=datetime.utcnow)
    finished_at: Optional[datetime] = None
    matrix_uri: Optional[str] = None
    clinical_uri: Optional[str] = None
    report_uri: Optional[str] = None
    data_card_uri: Optional[str] = None


class ProjectCreate(BaseModel):
    name: str
    owner: str


class DatasetCreate(BaseModel):
    name: str
    species: str = "human"
    reference_build: str = "hg38"


class HarmonizationCreate(BaseModel):
    project_id: str
    dataset_ids: list[str]
    species: str = "human"
    target_reference_build: str = "hg38"
    canonical_gene_namespace: str = "ensembl_gene_id"
    assay_type: str = "bulk_rnaseq"


app = FastAPI(title="RWD Harmonization Engine MVP", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def init_db() -> None:
    SQLModel.metadata.create_all(engine)


@app.on_event("startup")
def on_startup() -> None:
    init_db()


@app.get("/api/v1/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/v1/projects")
def create_project(payload: ProjectCreate) -> Project:
    project = Project(id=f"prj_{uuid4().hex[:8]}", name=payload.name, owner=payload.owner)
    with Session(engine) as session:
        session.add(project)
        session.commit()
        session.refresh(project)
    return project


@app.get("/api/v1/projects")
def list_projects() -> list[Project]:
    with Session(engine) as session:
        return session.exec(select(Project)).all()


@app.post("/api/v1/projects/{project_id}/datasets")
def create_dataset(project_id: str, payload: DatasetCreate) -> Dataset:
    with Session(engine) as session:
        project = session.get(Project, project_id)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        dataset = Dataset(
            id=f"ds_{uuid4().hex[:8]}",
            project_id=project_id,
            name=payload.name,
            species=payload.species,
            reference_build=payload.reference_build,
        )
        session.add(dataset)
        session.commit()
        session.refresh(dataset)
        return dataset


@app.get("/api/v1/projects/{project_id}/datasets")
def list_datasets(project_id: str) -> list[Dataset]:
    with Session(engine) as session:
        return session.exec(select(Dataset).where(Dataset.project_id == project_id)).all()


def _run_harmonization(job_id: str, dataset_ids: list[str], target_build: str, species: str) -> None:
    matrix_path = ARTIFACTS_DIR / f"{job_id}_matrix_post.csv"
    clinical_path = ARTIFACTS_DIR / f"{job_id}_clinical_clean.csv"
    report_path = ARTIFACTS_DIR / f"{job_id}_qc_report.txt"
    card_path = ARTIFACTS_DIR / f"{job_id}_data_card.md"

    matrix_df = pd.DataFrame(
        {
            "sample_id": ["S1", "S2", "S3"],
            "ENSG00000141510": [11.2, 8.8, 9.9],
            "ENSG00000171862": [4.1, 4.0, 3.7],
            "batch_corrected": [True, True, True],
        }
    )
    matrix_df.to_csv(matrix_path, index=False)

    clinical_df = pd.DataFrame(
        {
            "subject_id": ["P1", "P2", "P3"],
            "site": ["Hospital-A", "Hospital-B", "Hospital-A"],
            "diagnosis": ["Control", "Case", "Case"],
            "sex": ["F", "M", "F"],
        }
    )
    clinical_df.to_csv(clinical_path, index=False)

    report_path.write_text(
        "QC SUMMARY\n"
        "- Missingness: low\n"
        "- Batch signal pre: moderate\n"
        "- Batch signal post: reduced\n"
        "- LiftOver failures: 0 (mock run)\n"
    )

    card_path.write_text(
        f"# Data Card for {job_id}\n\n"
        f"- Species: {species}\n"
        f"- Target reference build: {target_build}\n"
        f"- Datasets harmonized: {', '.join(dataset_ids)}\n"
        "- Assay type: bulk RNA-seq\n"
        "- Output includes pre/post harmonization lineage (MVP mock)\n"
    )

    with Session(engine) as session:
        job = session.get(HarmonizationJob, job_id)
        if job:
            job.status = "completed"
            job.finished_at = datetime.utcnow()
            job.matrix_uri = str(matrix_path)
            job.clinical_uri = str(clinical_path)
            job.report_uri = str(report_path)
            job.data_card_uri = str(card_path)
            session.add(job)
            session.commit()


@app.post("/api/v1/harmonizations")
def create_harmonization(payload: HarmonizationCreate, background_tasks: BackgroundTasks) -> HarmonizationJob:
    with Session(engine) as session:
        project = session.get(Project, payload.project_id)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")

        existing = session.exec(
            select(Dataset).where(Dataset.project_id == payload.project_id, Dataset.id.in_(payload.dataset_ids))
        ).all()
        if len(existing) != len(payload.dataset_ids):
            raise HTTPException(status_code=400, detail="One or more dataset IDs are invalid")

        job = HarmonizationJob(id=f"job_{uuid4().hex[:8]}", project_id=payload.project_id, status="running")
        session.add(job)
        session.commit()
        session.refresh(job)

    background_tasks.add_task(_run_harmonization, job.id, payload.dataset_ids, payload.target_reference_build, payload.species)
    return job


@app.get("/api/v1/harmonizations/{job_id}")
def get_harmonization(job_id: str) -> HarmonizationJob:
    with Session(engine) as session:
        job = session.get(HarmonizationJob, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return job


@app.get("/api/v1/harmonizations/{job_id}/outputs")
def get_outputs(job_id: str) -> dict[str, Optional[str]]:
    with Session(engine) as session:
        job = session.get(HarmonizationJob, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return {
            "matrix": job.matrix_uri,
            "clinical_table": job.clinical_uri,
            "qc_report": job.report_uri,
            "data_card": job.data_card_uri,
        }


@app.get("/api/v1/datasets/{dataset_id}/metadata/issues")
def metadata_issues(dataset_id: str) -> dict[str, object]:
    return {
        "dataset_id": dataset_id,
        "issues": [
            {"severity": "warning", "field": "collection_date", "message": "2 samples missing collection date"},
            {"severity": "info", "field": "site", "message": "Site labels normalized to canonical terms"},
        ],
    }
