# RWD Harmonization Engine (AWS) — Production Architecture Blueprint

## 1) High-level architecture (text diagram)

```text
[Web UI (React)]
      |
      v
[API Gateway + ALB]
      |
      v
[FastAPI Control Plane on ECS/Fargate]
  |        |         |
  |        |         +--> [AuthN/AuthZ + IAM + Cognito (optional)]
  |        +------------> [RDS/Aurora PostgreSQL: metadata, provenance, versions]
  +---------------------> [S3: raw zone, staged zone, harmonized zone, reports zone]
            |
            v
     [SQS Job Queue]
            |
            v
[Workflow Orchestrator (Nextflow on AWS Batch)]
   |            |              |
   |            |              +--> [Container images in ECR]
   |            +-----------------> [Reference assets (genomes, GTF, chain files) in S3]
   +------------------------------> [CloudWatch logs/metrics/events]
            |
            v
[QC + Harmonization Outputs]
  -> expression matrices (pre/post correction)
  -> cleaned clinical tables
  -> data cards + provenance manifests
  -> downloadable reports via signed S3 URLs
```

Design intent:
- **Control plane** (API/UI/metadata) is decoupled from **data plane** (heavy bioinformatics workflows).
- Long-running jobs are asynchronous and observable.
- Every output is versioned and provenance-linked.

---

## 2) Service/module design and interactions

## A. Ingestion & format normalization

**Responsibilities**
- Register project/dataset.
- Accept uploads (FASTQ, BAM, CSV/TXT) via multipart or pre-signed S3 URLs.
- Detect file type using extension + magic bytes + lightweight parsing.
- Run schema validation and content checks.

**Implementation detail**
- API creates `dataset_ingestion_job` record, returns upload manifests.
- Client uploads to `s3://.../raw/<project>/<dataset>/<file>`.
- A validator task emits normalized internal records:
  - `Study`, `Subject`, `Sample`, `AssayRun`, `ClinicalObservation`, `MetadataField`.

**Validation examples**
- FASTQ: read headers, gzip integrity, paired-end consistency.
- BAM: header existence, sort/index status, reference names.
- CSV/TXT: delimiter detection, required columns, type constraints.

---

## B. Reference genome harmonization (hg19/hg38 MVP)

**Responsibilities**
- Determine source build from metadata or chromosome naming heuristics.
- Lift coordinates to canonical build using UCSC chain files.
- Preserve failures and ambiguity.

**Output fields per feature record**
- `source_build`, `target_build`, `liftover_status`, `source_coord`, `target_coord`, `failure_reason`.

**MVP policy**
- Canonical default: **hg38**.
- If source is hg19 and target hg38, liftover required.
- If build unknown, mark dataset `needs_curation` and expose in UI.

---

## C. Annotation & gene nomenclature harmonization

**Responsibilities**
- Map Ensembl/RefSeq/HGNC symbols/probe IDs to canonical namespace.
- Resolve synonyms and retired symbols.
- Record deterministic mapping decision trail.

**Data sources**
- Ensembl biomart snapshots.
- HGNC complete set.
- NCBI gene_info / RefSeq mapping.

**Decision trace fields**
- `input_id`, `input_namespace`, `candidate_ids`, `selected_id`, `rule_applied`, `confidence`, `mapping_version`.

---

## D. Cross-species module (architecture-ready)

MVP remains human-only, but keep API/data structures forward-compatible:

- Add `taxon_id` to subject/sample/feature dimensions.
- Create `ortholog_group` and `ortholog_map` tables supporting one-to-one and many-to-many.
- API supports `target_species` and `ortholog_strategy` parameters, returning mapped matrices with confidence scores.

Future data providers:
- Ensembl Compara, NCBI HomoloGene alternatives, OMA.

---

## E. Experiment abstraction layer

**MVP assay**: bulk RNA-seq + imported count matrices.

**Abstraction contract**
- Input adapter -> QC -> feature harmonization -> matrix assembly -> normalization -> batch diagnostics/correction.
- Standard output object:
  - `feature_matrix` (samples x canonical_gene_id)
  - `feature_metadata`
  - `sample_metadata`
  - `technical_covariates`

**Pluggable processors (future)**
- `microarray_processor`
- `chipseq_processor`
- `scrnaseq_processor`

Each processor must emit the same standardized output contract.

---

## F. Metadata curation & quality

**Minimal required schema**
- Subject-level: `subject_id`, age, sex, diagnosis, site.
- Sample-level: `sample_id`, collection_date, tissue, preservation.
- Assay-level: library_prep, platform, read_length, sequencing_center.
- Technical: run_id, lane, extraction_kit, operator (optional but captured).

**Quality checks**
- Missingness score by field.
- Ontology consistency (e.g., tissue terms).
- Date plausibility and temporal ordering.
- Duplicate samples, impossible combinations.

**Curation UX**
- UI flags issues with severity and fix suggestions.
- Manual override persists `curation_action_log` with user/time/rationale.

---

## G. Batch effect diagnostics and correction

**Captured batch variables**
- site, library prep, sequencing platform, processing date, run center.

**Diagnostics**
- PCA/UMAP colored by batch and biology.
- Variance partitioning (R² by covariate).
- Sample-level QC outlier detection.

**Correction methods**
- ComBat/ComBat-seq (where appropriate).
- Linear model residualization with protected biological covariates.

**Output policy**
- Persist both **pre-correction** and **post-correction** matrices.
- Never overwrite raw-derived intermediate artifacts.

---

## H. Provenance, versioning, and data cards

**Provenance model**
- Directed acyclic graph: input artifact -> process step -> output artifact.
- Each step tracks container image digest, tool version, parameters, timestamps, executor.

**Versioning**
- Dataset semantic versions (`v1.0.0`, `v1.1.0`) tied to configuration hash.
- Immutable outputs; new harmonization config creates new version.

**Data card contents**
- Source datasets and access date.
- Included/excluded samples and reasons.
- Build/annotation choices.
- Batch variables and correction method.
- Known limitations and mapping/liftover losses.

---

## 3) API design (example endpoints)

Base path: `/api/v1`

### Project and dataset management
- `POST /projects`
- `GET /projects`
- `POST /projects/{project_id}/datasets`
- `GET /projects/{project_id}/datasets`

### Ingestion
- `POST /datasets/{dataset_id}/uploads/presign`
- `POST /datasets/{dataset_id}/ingestions`
- `GET /ingestions/{ingestion_id}`

### Harmonization jobs
- `POST /harmonizations`
- `GET /harmonizations/{job_id}`
- `GET /harmonizations/{job_id}/logs`

### Outputs
- `GET /harmonizations/{job_id}/outputs`
- `GET /harmonizations/{job_id}/matrix?stage=pre|post&format=parquet|csv`
- `GET /harmonizations/{job_id}/clinical-table`
- `GET /harmonizations/{job_id}/qc-report`
- `GET /harmonizations/{job_id}/data-card`

### Curation and quality
- `GET /datasets/{dataset_id}/metadata/issues`
- `POST /datasets/{dataset_id}/metadata/patch`

### Example: submit harmonization job

```http
POST /api/v1/harmonizations
Content-Type: application/json
```

```json
{
  "project_id": "prj_123",
  "dataset_ids": ["ds_a", "ds_b"],
  "species": "human",
  "target_reference_build": "hg38",
  "canonical_gene_namespace": "ensembl_gene_id",
  "assay_type": "bulk_rnaseq",
  "batch": {
    "variables": ["site", "library_prep", "sequencing_platform"],
    "method": "combat_seq",
    "protect_covariates": ["diagnosis", "sex"]
  }
}
```

---

## 4) Database schema (PostgreSQL/Aurora)

Core entities:
- `projects(project_id, name, owner_id, created_at)`
- `datasets(dataset_id, project_id, name, source_description, status, created_at)`
- `dataset_files(file_id, dataset_id, s3_uri, file_type, checksum, size_bytes, uploaded_at)`
- `subjects(subject_id, dataset_id, external_subject_id, taxon_id, demographics_jsonb)`
- `samples(sample_id, subject_id, external_sample_id, tissue_term, collection_date, site)`
- `assay_runs(assay_run_id, sample_id, assay_type, platform, library_prep, reference_build, metadata_jsonb)`
- `clinical_observations(obs_id, subject_id, variable_name, value_text, value_num, unit, ontology_code)`
- `metadata_quality_flags(flag_id, dataset_id, entity_type, entity_id, severity, rule_id, message, status)`
- `harmonization_jobs(job_id, project_id, config_jsonb, status, created_at, started_at, finished_at)`
- `harmonized_dataset_versions(version_id, job_id, semver, config_hash, created_at)`
- `feature_mappings(map_id, version_id, input_id, input_ns, canonical_id, mapping_rule, confidence, mapping_version)`
- `liftover_records(record_id, version_id, source_build, target_build, source_coord, target_coord, status, reason)`
- `batch_diagnostics(diag_id, version_id, metric_name, metric_value, artifact_uri)`
- `artifacts(artifact_id, version_id, artifact_type, s3_uri, checksum, format, created_at)`
- `provenance_steps(step_id, job_id, step_name, tool, tool_version, container_digest, params_jsonb, started_at, ended_at, status)`
- `provenance_edges(edge_id, from_artifact_id, to_artifact_id, step_id)`
- `ortholog_map(ortholog_id, source_taxon, source_gene_id, target_taxon, target_gene_id, relationship_type, confidence, source_db, db_version)`

Indexes/constraints:
- Unique `(project_id, dataset name)`.
- Unique `config_hash` per project for idempotency.
- GIN indexes on JSONB config/provenance params.

---

## 5) Recommended tech stack

- **Backend API**: Python 3.11, FastAPI, Pydantic v2, SQLAlchemy, Alembic.
- **Workflow engine**: Nextflow (DSL2) on AWS Batch.
- **Bioinformatics tools** (MVP):
  - fastp / FastQC, samtools, featureCounts/salmon (as needed), MultiQC.
  - limma/edgeR/sva (R modules invoked in workflow tasks).
- **Data processing**: Pandas/Polars + PyArrow (Parquet-first outputs).
- **Frontend**: React + TypeScript + Vite, Plotly for QC charts.
- **Queueing**: SQS + optional EventBridge for event fan-out.
- **Auth**: Cognito or OIDC via existing IdP.
- **Observability**: CloudWatch Logs/Metrics + X-Ray (optional).

---

## 6) AWS deployment blueprint

## Core services
- S3 buckets:
  - `rwd-raw-data`
  - `rwd-staged-data`
  - `rwd-harmonized-data`
  - `rwd-reports`
- ECR repositories:
  - `rwd-api`, `rwd-worker`, `rwd-nextflow-modules`
- Compute:
  - ECS Fargate service for API and lightweight workers.
  - AWS Batch compute environment for heavy workflows (Spot + On-Demand mix).
- Database:
  - Aurora PostgreSQL (or RDS PostgreSQL for smaller MVP).
- Networking/security:
  - VPC with public (ALB) and private subnets (ECS, Batch, DB).
  - SGs restricting DB access to API/worker SG only.
  - IAM task roles per service with least privilege S3 prefixes.
  - Secrets Manager for DB credentials/API secrets.
- Edge/access:
  - API Gateway (optional) + ALB.
  - CloudFront for frontend static hosting (S3 website origin or Amplify).

## IaC layout (Terraform modules)
- `network/` (VPC, subnets, route tables, NAT)
- `security/` (IAM, KMS, SGs, secrets)
- `data/` (S3, lifecycle, RDS/Aurora)
- `compute/` (ECS services, Batch, ECR)
- `platform/` (ALB, API Gateway, CloudWatch alarms, dashboards)

## CI/CD path
1. GitHub Actions: test/lint/build containers.
2. Push images to ECR.
3. Terraform apply for infra drift-managed changes.
4. Deploy API service (rolling/blue-green).
5. Promote Nextflow module versions with tagged releases.

## Cost/scaling controls
- S3 lifecycle policies:
  - Raw: infrequent access / glacier after policy window.
  - Derived intermediate: expiration where reproducible.
- Batch autoscaling by queue depth.
- Use Spot where retry-safe, On-Demand for critical steps.
- Partition big cohorts into shards and merge downstream.

---

## 7) 4–6 sprint MVP roadmap (prioritized)

### Sprint 1: Platform skeleton + ingestion foundation
- Stand up VPC, S3, RDS, ECS API, ECR, CI/CD baseline.
- Implement projects/datasets APIs.
- Add pre-signed upload and file manifest validation.
- Basic UI for project creation and file upload.

### Sprint 2: Metadata model + validation + curation UI
- Implement core schema (subjects/samples/assays/clinical).
- Metadata rules engine and issue flagging.
- Curation screen for manual fixes and audit logging.

### Sprint 3: Bulk RNA-seq harmonization pipeline (MVP path)
- Nextflow pipeline for count-matrix ingestion and normalization.
- Build harmonized matrix contract + output artifacts.
- Persist provenance steps and artifact catalog.

### Sprint 4: Genome build and annotation harmonization
- Add hg19<->hg38 liftover module and unmapped reporting.
- Add canonical gene ID mapping service + versioned mapping tables.
- Integrate into job orchestration end-to-end.

### Sprint 5: Batch diagnostics/correction + QC reporting
- PCA/UMAP, variance partitioning, outlier detection.
- ComBat-seq + protected covariates flow.
- Store pre/post outputs; generate downloadable QC report + data card.

### Sprint 6: Hardening and release
- Access control, quotas, retries, idempotency, alarms.
- Performance tests on larger cohorts.
- Documentation, runbooks, and release checklist.

---

## 8) Notes on extensibility beyond MVP

- Add ortholog mapping by plugging in `ortholog_map` population jobs and enabling cross-species API options.
- Add assay processors as separate Nextflow modules implementing the standard output contract.
- Add ontology services (MONDO, UBERON, NCIT) for stronger semantic harmonization.
