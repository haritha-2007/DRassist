# DRassist

AI-assisted diabetic retinopathy screening platform for rural and community healthcare (Smart India Hackathon problem **SIH26038**).

This is a **screening and decision-support** prototype. It does **not** replace an ophthalmologist and does **not** provide a definitive medical diagnosis. Specialist review is recommended.

## What is in this workspace

The existing `dataset/` folder was inspected and **left in place**. There was no pre-existing `src/` or trained `model/` directory.

### Dataset (inspected, not assumed)

Labeling is **folder-based**. Each split contains folders `0`–`4`, which map directly to DR grades 0–4.

| Grade | Folder | Name used in the app |
| --- | --- | --- |
| 0 | `dataset/*/0` | No DR |
| 1 | `dataset/*/1` | Mild NPDR |
| 2 | `dataset/*/2` | Moderate NPDR |
| 3 | `dataset/*/3` | Severe NPDR |
| 4 | `dataset/*/4` | Proliferative DR |

No CSV/metadata label file was found.

**Counts actually measured on disk:**

| Split | 0 | 1 | 2 | 3 | 4 |
| --- | --- | --- | --- | --- | --- |
| train | 5968 | 5968 | 5968 | 5968 | 5968 |
| val | 1520 | 1305 | 1399 | 1278 | 1294 |
| test | 2650 | 1430 | 1965 | 1280 | 1366 |

File types: **`.jpg` / `.JPG` and `.png`**. Sampled train images were mostly **600×600**, with some **512×512** and a smaller number of larger fundus photographs.

Re-run inspection:

```bash
python scripts/inspect_dataset.py
```

## Architecture

- **Frontend:** React (Vite) + Chart.js
- **Backend:** FastAPI + Pydantic
- **Images:** OpenCV quality gate
- **Model:** TensorFlow / Keras (MobileNetV2 transfer learning)
- **Explainability:** Grad-CAM from the trained model
- **Database:** MongoDB (`patients`, `screenings`, `doctor_reviews`, `users`, `states`, `districts`, `taluks`)
- **Reports:** ReportLab PDF
- **Bulk PDF parsing:** pypdf

```
DRassist/
  dataset/train|val|test/{0,1,2,3,4}/
  model/                 trained Keras model
  backend/app/           FastAPI application
  frontend/              React dashboard
  scripts/               inspect / train / evaluate
  uploads/               screening images + Grad-CAM
  generated_reports/     PDF output
```

## Features

1. Patient registration and history
2. Fundus image upload with validation
3. OpenCV quality check (blur, brightness, contrast, size, visibility)
4. Rejection of poor-quality images **without** running the classifier
5. Grade 0–4 screening with confidence and class probabilities
6. Configurable low-confidence doctor-review flag
7. Real Grad-CAM overlay
8. Doctor review stored separately from the AI result
9. Chart.js grade-over-time plot
10. Downloadable PDF report with disclaimer
11. Multi-page bulk PDF preview and patient-by-patient screening

## Location directory

Sign-up location options come from the three CSV tables in `backend/data/`, built
from the Government of India's Local Government Directory (LGD) snapshot dated
2026-11-29. The snapshot contains 36 states/UTs, 790 districts, and 7,112
sub-districts (taluks/tehsils/mandals). LGD state, district, and sub-district
codes are used as IDs; the frontend loads each level from the backend API.

Two LGD districts (`Mumbai` and `Kolkata`) have no sub-district records in this
snapshot. Sign-up therefore allows those districts without a taluk and stores a
null `taluk_id`; the backend rejects a missing taluk when the selected district
does have sub-districts.

To refresh the snapshot, export the latest LGD `states`, `districts`, and
`subdistricts` datasets as UTF-8 CSVs using the headers in `backend/data/`.
Source and access information: <https://ramseraph.github.io/opendata/lgd/> and
<https://lgdirectory.gov.in/>.

## Environment

Copy `.env.example` to `.env`. Required variables:

| Variable | Example | Purpose |
| --- | --- | --- |
| `MONGODB_URI` | `mongodb://localhost:27017` | MongoDB connection |
| `MONGODB_DATABASE` | `drassist` | Database name |
| `MODEL_PATH` | `model/drassist_mobilenetv2.keras` | Saved Keras model |
| `CONFIDENCE_THRESHOLD` | `0.55` | Prototype review flag (not clinically validated) |
| `QUALITY_MIN_SCORE` | `0.45` | Prototype quality score floor |
| `UPLOAD_DIR` / `REPORT_DIR` | `uploads` / `generated_reports` | File output |
| `BULK_PREVIEW_DIR` | `bulk_preview` | Temporary multi-page PDF preview files |
| `BULK_PDF_MAX_MB` | `25` | Maximum bulk PDF upload size |
| `BULK_PDF_MAX_PAGES` | `100` | Maximum PDF page count |
| `BULK_PREVIEW_EXPIRY_HOURS` | `24` | Abandoned preview expiry |
| `MAX_UPLOAD_MB` | `15` | Upload size limit |
| `CORS_ORIGINS` | `http://localhost:5173,...` | Frontend origins |
| `AUTH_SECRET` | A long random secret | Signs bearer sessions; set permanently in production |
| `AUTH_TOKEN_HOURS` | `8` | Bearer session lifetime |

Python **3.12** is required for TensorFlow (Python 3.14 is not supported by TensorFlow). This repo uses `.venv` created with Python 3.12.

### MongoDB

Install MongoDB Community Server and start the service, **or** run:

```bash
mongod --dbpath <your-data-path>
```

Create no extra collections by hand; the API creates indexes on startup.

Demo users (only if `SEED_DEMO_USERS=true`):

- `worker` / `worker123` (healthcare worker)
- `doctor` / `doctor123` (reviewer)

Change these before any real deployment.

## Setup

```bash
# from DRassist root
python -m venv .venv
.venv\Scripts\activate
pip install -r backend/requirements.txt

cd frontend
npm install
```

## Model training

The API **does not** retrain on startup. Train once and save under `model/`.

Faster prototype training (subset):

```bash
.venv\Scripts\python scripts/train.py --max-per-class 80 --epochs 3 --fine-tune-epochs 0
```

Full training on the real train/val splits:

```bash
.venv\Scripts\python scripts/train.py --epochs 8 --fine-tune-epochs 3
```

Evaluate on `dataset/test` (reports the accuracy of **this** run only; not a clinical claim):

```bash
.venv\Scripts\python scripts/evaluate.py
```

## Run the prototype

Terminal 1 — API (Swagger at http://127.0.0.1:8000/docs):

```bash
cd backend
..\ .venv\Scripts\python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Terminal 2 — UI (http://localhost:5173):

```bash
cd frontend
npm run dev
```

## API endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/health` | Process + MongoDB + model status |
| POST | `/api/auth/login` | Demo login |
| POST | `/api/auth/register` | Authorized healthcare worker registration |
| GET | `/api/locations/states` | List states and union territories |
| GET | `/api/locations/districts/{state_id}` | List districts in a state |
| GET | `/api/locations/taluks/{district_id}` | List sub-districts in a district |
| GET | `/api/stats` | Dashboard counts from MongoDB |
| POST/GET | `/api/patients` | Create / list |
| GET | `/api/patients/{patient_id}` | Patient |
| GET | `/api/patients/{patient_id}/history` | History for Chart.js |
| POST | `/api/screenings/upload` | Image upload |
| POST | `/api/screenings/{id}/analyze` | Quality + model + Grad-CAM |
| GET | `/api/screenings/{id}` | Screening record |
| GET | `/api/screenings/{id}/gradcam` | Grad-CAM PNG |
| POST | `/api/screenings/{id}/doctor-review` | Clinician review |
| GET | `/api/screenings/{id}/report` | PDF |
| GET | `/api/reviews/queue` | Review queue |
| POST | `/api/bulk/preview` | Preview a digital multi-page bulk PDF |
| GET | `/api/bulk/{batch_id}` | Get bulk batch preview or result summary |
| GET | `/api/bulk/{batch_id}/preview-image/{page_number}` | Authorized extracted-page image |
| POST | `/api/bulk/{batch_id}/confirm` | Atomically confirm and screen a bulk batch |

## Grad-CAM

Grad-CAM is computed from the trained Keras graph (MobileNetV2 feature map + classification head). The overlay is **not** a lesion detector. UI copy:

> Highlighted regions represent image areas that contributed to the model prediction.

## Demo workflow

1. Sign in as healthcare worker.
2. Register a patient.
3. New screening → upload a fundus image.
4. If rejected, recapture (quality message is shown, no grade).
5. If accepted, inspect grade, confidence, probabilities, and Grad-CAM.
6. Sign in as doctor and complete review.
7. Open patient details for the Chart.js timeline and download the PDF.

## Bulk PDF screening

Bulk screening is a separate option on the New Screening page. It does not replace
or modify individual screening.

Patients must already be registered through the existing patient-registration
workflow. Bulk PDFs use the existing 12-character hexadecimal MongoDB Patient ID,
for example:

```text
a18fb88bc419
```

Each PDF page must contain:

- Exactly one extractable text line in the format `Patient ID: <12-character-ID>`
- Exactly one embedded retinal fundus image

Example two-page PDF structure:

```text
Page 1
Patient ID: a18fb88bc419
[Retinal fundus image for patient A]

Page 2
Patient ID: dc02c1115696
[Retinal fundus image for patient B]
```

The preview stage extracts page text and images, looks up registered patients,
detects duplicate IDs, and identifies missing or ambiguous IDs/images. The
healthcare worker must review the preview before confirming.

Only eligible pages run the existing retinal validator, OpenCV quality check,
MobileNetV2 prediction, Grad-CAM and ReportLab PDF pipeline. Invalid, poor-quality
and otherwise failed patients do not receive fabricated grades or reports.

Supported input is a digitally generated PDF with extractable text and embedded
images. Scanned PDFs and arbitrary OCR are not supported in this version.

Bulk preview files are temporary. The application cleans completed batches
immediately, marks expired unconfirmed previews for cleanup, skips active
`PROCESSING` batches, and removes orphaned preview directories after the configured
expiry period.

## Tests

```bash
cd backend
..\ .venv\Scripts\python -m pytest -q
```

Tests use `mongomock` so they can run without a live MongoDB. End-to-end prediction/Grad-CAM/PDF tests run when `model/drassist_mobilenetv2.keras` exists.

## Troubleshooting

- **Model not loaded:** train with `scripts/train.py` and confirm `MODEL_PATH`.
- **Mongo ping failed:** start MongoDB and check `MONGODB_URI`.
- **TensorFlow install fails:** use Python 3.12, not 3.14.
- **Quality always failing:** thresholds in `.env` are prototype defaults; relax them only for demo hardware, and do not present them as clinical standards.
- **CORS errors:** add the UI origin to `CORS_ORIGINS`.

## Limitations

- Not clinically validated.
- Dataset mix of image sizes/sources; performance will vary.
- Confidence and quality thresholds are engineering defaults.
- Demo login is not a production identity system.
- Training on the full 29k+ train images can take many hours on CPU.

## Medical disclaimer

This report / application is generated as part of an AI-assisted screening workflow and is not a definitive medical diagnosis. Clinical interpretation by a qualified healthcare professional is recommended.
