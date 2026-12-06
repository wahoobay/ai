# Wahoo Bay · Real-time Fish ID

Real-time fish detection and species identification for the underwater
cameras at Wahoo Bay (Pompano Beach, FL). A YOLOv26 object detector
finds fish in each camera frame; a DINOv2 ViT-S/14 classifier
(trained from random init on Wahoo Bay community footage + iNaturalist
supplements) names the species. Everything is persisted to Postgres
and surfaced through a FastAPI dashboard that doubles as a reviewer
queue — humans correct mis-identifications and those corrections feed
the next training cycle.

Runs on AWS, in stacks defined by the sibling repository `wahoobay/infra`:
the dashboard on App Runner behind CloudFront, the worker on a GPU host (one
NVIDIA L4), Aurora PostgreSQL and a few Lambdas. Staging
(<https://staging-ai.wahoobay.net>) is the environment running today;
production (`ai.wahoobay.net`) is defined but not deployed. Until 2026-11-15
it ran on an NVIDIA H200 in FAU's lab DGX
([`docs/dgx-history.md`](docs/dgx-history.md)).

---

## Table of contents

- [What this project does](#what-this-project-does)
- [System diagram](#system-diagram)
- [Repository layout](#repository-layout)
- [Quick start](#quick-start)
- [Environment contract](#environment-contract)
- [Deploying (AWS)](#deploying-aws)
- [What's currently running](#whats-currently-running)
- [Component map](#component-map)
- [Operating glossary](#operating-glossary)
- [Documentation](#documentation)
- [License + attribution](#license--attribution)
- [Citation](#citation)

---

## What this project does

End-to-end, in one paragraph: the underwater camera's RTSP stream reaches
a worker process on the GPU host's L4 (the DGX also ran a second worker, for
the pier camera). Every frame goes through a
YOLO object detector. Each detected fish box gets cropped, classified
into one of 223 species by a from-scratch DINOv2 classifier, smoothed
across consecutive frames by a constant-velocity tracker, and persisted
to Postgres. The dashboard reads from Postgres, plays the live video
(HLS through CloudFront on AWS, the worker's annotated MJPEG elsewhere), and
exposes a reviewer UI for
humans to correct anything that looks wrong. Corrections accumulate in
their own table and are the seed corpus for the next training run.

**Six things this repo is also doing along the way:**

| Concern | How it's handled |
|---|---|
| Stationary reef geometry (the SEAHIVE "holes") producing false-positive boxes | Per-camera polygon mask (`data/camera_negative_regions.json`); drop detections whose bbox-IoU with a polygon clears `min_iou`. Configurable via the admin UI at `/admin/regions.html`. |
| Water-quality + weather sensor ingest | A separate poller pulls from the Wahoo Bay public API (sonde + WXT-536 weather), with fallback chains documented in [`docs/data_pipeline.md`](docs/data_pipeline.md). |
| Named recurring animals (Bobby the Blue Tang, Marty the Black Margate) | "Celebrities" feature: parsed from the Google Sheet, surfaced as a Reports tab, reviewers tag detections during the correction flow. |
| Source-of-truth species list maintained outside the codebase | Daily polling of the Wahoo Bay Google Sheet refreshes `assets/species.xlsx` + downstream JSON catalogues + hot-reloads the dashboard. |
| Reviewer ROI quality | Modal lets reviewers redraw the bbox, switch ROI/full-frame views, pick from top-K alternatives, and tag celebrities — all of which feed back into the training set. |
| Backend reversibility | Both v2 (DINOv2) and legacy Fishial classifiers are fetched into the worker at start (`MODELS_URL`); `CLASSIFIER_BACKEND=fishial` rolls back without a rebuild |

---

## System diagram

```
                                                                       ┌───────────────────────────────────────────┐
                                                                       │  Reviewer queue (humans correct labels)   │
                                                                       │  · ROI lightbox + bbox editor             │
                                                                       │  · Top-K species autocomplete             │
                                                                       │  · Tag-as-celebrity dropdown              │
                                                                       └───────────────────┬───────────────────────┘
                                                                                           │
                                                                                           ▼
   ┌─────────────────┐                                                  ┌──────────────────────────────────────────┐
   │ SEAHIVECAM      │──RTSP──┐                                         │ FastAPI dashboard  (services/dashboard/) │
   │ (Axis PTZ in    │        │                                         │  · live MJPEG proxy                      │
   │ VITB Octopus)   │        │                                         │  · /api/events, /api/species_counts, ... │
   └─────────────────┘        │                                         │  · CSV / Parquet exports                 │
                              ▼                                         │  · Reports tabs (Overview, Fish Explorer,│
                ┌─────────────────────────────────────┐                  │    Celebrities, Water, Weather,         │
                │ Worker process (parent)             │                  │    Insights, Data Notes)                │
                │  · FrameTap thread reads frames     │                  │  · /admin/regions.html, /admin/...      │
                │  · Raw MJPEG + raw snapshot         │                  └────────────┬─────────────────────────────┘
                │  · Pickle-free shm hand-off ───────┐│                               │
                └─────────────────┬──────────────────┘│                               ▼
                                  │                   │              ┌──────────────────────────────────────────┐
                                  ▼                   │              │ Postgres                                  │
                ┌─────────────────────────────────────┘              │  · detection_events                      │
                │ Inference subprocess                                │  · detection_corrections                 │
                │  · YOLO detector (v26 nano)                         │  · saved_frames                          │
                │  · Negative-regions filter (IoU)                    │  · frame_stats                           │
                │  · v2 classifier (DINOv2 ViT-S/14)                  │  · sensor_readings, weather_readings     │
                │      OR Fishial legacy (one env flag)               │  · alerts, ptz_states                    │
                │  · Velocity smoother + track IDs                    │  · species_sightings_mat (refreshed 60s) │
                │  · Persistence (events, frames, stats)              └────────────┬─────────────────────────────┘
                │  · Annotate + JPEG encode → parent                               │
                └─────────────────────────────────────┘                            │
                                                                                   ▲
                                                                                   │
   ┌─────────────────┐                              ┌──────────────────────────────┴──────────┐
   │ Pier cam        │──RTSP──── (second worker)    │ SenseStream poller (water + weather)    │
   │ (Axis PTZ,      │                              │  · Wahoo Bay API (primary)              │
   │  CoP cam)       │                              │  · SenseStream direct (fallback 1)      │
   └─────────────────┘                              │  · Synthetic data (fallback 2, banner)  │
                                                    │  · Open-Meteo + NWS METAR (forecast)    │
   ┌─────────────────┐                              └─────────────────────────────────────────┘
   │ YSI EXO2 sonde  │
   │ (via Wahoo Bay  │
   │ API → poller)   │
   └─────────────────┘
```

[`docs/architecture.md`](docs/architecture.md) breaks each box down. The
diagram has the DGX's two workers; on AWS one worker reads the SEAHIVE
camera through MediaMTX on the GPU host, and viewers get HLS through
CloudFront ([`deploy/gpu-host/README.md`](deploy/gpu-host/README.md)).

---

## Repository layout

```
.
├── README.md                       ← you are here
├── PLAN.md                         original week-1 plan (some details have drifted; defer to docs/)
├── .env.example                    every env var the system reads, with comments
├── docker-compose.yml              profiles: web (postgres + migrate + dashboard + poller), gpu, cpu — Quick start B
├── Makefile                        make up / seed / up-gpu / up-cpu / test / lint
│
├── services/
│   ├── worker/                     GPU inference loop (one process per camera; runs on the GPU host)
│   │   ├── app/
│   │   │   ├── main.py             FastAPI + lifecycle; spawns inference subprocess + frame_tap
│   │   │   ├── pipeline.py         FrameTap + InferenceClient + shared-memory frame pool wiring
│   │   │   ├── inference_proc.py   Subprocess entry point: detector + classifier + smoother + persistence + JPEG encode
│   │   │   ├── frame_shm.py        Zero-copy frame hand-off (/dev/shm pool) parent ↔ subprocess
│   │   │   ├── pipeline_types.py   Shared FishDetection / Prediction dataclasses
│   │   │   ├── classifier_v2.py    DINOv2 ViT-S/14 classifier (the default backend)
│   │   │   ├── fishial.py          Legacy 866-class Fishial classifier (revert path; CLASSIFIER_BACKEND=fishial)
│   │   │   ├── negative_regions.py Per-camera polygon mask (drops detector false-positives)
│   │   │   ├── tracker.py          Constant-velocity smoother + track ID assignment
│   │   │   ├── overlay.py          Bbox drawing for the annotated MJPEG stream
│   │   │   ├── persistence.py      ImageSaver (frames under FRAMES_URL by key), EventLog (JSONL), PgWriter
│   │   │   ├── provenance.py       SHA256 per checkpoint + canonical config hash → stamped on every row
│   │   │   ├── sources.py          RTSPSource / PlaylistSource / AutoswitchSource
│   │   │   ├── ptz.py              VAPIX/ONVIF pan-tilt-zoom poller (currently off)
│   │   │   └── config.py           All env-var defaults; single source of truth
│   │   ├── Dockerfile              targets cuda (default) and cpu; no weights inside — fetched at start from MODELS_URL
│   │   ├── entrypoint.sh           scripts/fetch_models.py, then the worker
│   │   └── requirements*.txt       requirements.txt = everything but torch; -cuda / -cpu pick the torch wheels
│   │
│   ├── dashboard/                  FastAPI web UI + REST API + reviewer queue
│   │   ├── app/
│   │   │   ├── main.py             All HTTP endpoints (≈ 3k lines); stateless per request
│   │   │   ├── config.py           settings(): the site and the database from the environment
│   │   │   ├── jobs.py             Periodic work as jobs: matview refresh, alert rules, migrate, seed (CLI + Lambda)
│   │   │   ├── lambda_entry.py     The jobs / migrate Lambda handler
│   │   │   ├── migrate.py          alembic upgrade head (python -m app.migrate; the migrate Lambda)
│   │   │   ├── seed.py             Load data/sample (or SAMPLE_URL) into an empty database
│   │   │   ├── frames.py           Frames by key through FRAMES_URL (legacy absolute paths still open)
│   │   │   ├── common_names.py     Latin→common-name lookup (curated dict + manifest fallback)
│   │   │   ├── exports.py          CSV/Parquet streamers (events, water, weather, sightings, ...)
│   │   │   ├── alerts.py           SLO rules (run by jobs.py; worker rules skipped without a worker)
│   │   │   ├── matviews.py         REFRESH MATERIALIZED VIEW for species_sightings_mat (run by jobs.py)
│   │   │   ├── stats.py            Wilson confidence intervals etc. for /api/species_counts_ci
│   │   │   ├── sheet_poller.py     Daily Google Sheet refresh → rebuild manifests → hot-reload
│   │   │   ├── templates/          index.html + regions_admin.html (Jinja2)
│   │   │   ├── static/             app.js (≈ 3k lines) + style.css
│   │   │   └── data/               README.md served alongside CSV downloads
│   │   ├── Dockerfile
│   │   └── requirements.txt
│   │
│   ├── sensestream_poller/         Pulls water + weather, writes to Postgres
│   │   └── app/                    main.py (source chain + fetch/write sinks), lambda_entry.py (fetch + write Lambdas), config.py
│   │
│   └── common/                     storage.py: frames and models behind file:// and s3:// URLs (shared by worker + dashboard)
│
├── scripts/                        Data + training scripts; not run in production
│   ├── build_species_manifest.py        species.xlsx → species_manifest.{json,csv}
│   ├── build_celebrities.py             species.xlsx → celebrities.json
│   ├── build_finetune_dataset_from_clips.py  Drive clips + iNat photos → cropped training set
│   ├── download_species_clips.py        Drive bulk download w/ virus-scan handling
│   ├── download_inat_photos.py          iNaturalist API harvest (licence-filtered)
│   ├── enrich_taxonomy_from_worms.py    WoRMS API → taxonomy.csv (AphiaID, accepted name, ranks; keyed by raw_name)
│   ├── train_baseline.py                DINOv2 ViT-S/14 from-scratch trainer (3 split modes)
│   ├── gen_synthetic_sensor_data.py     Diurnal-pattern synthetic sonde for offline demos
│   ├── make_sample_dataset.py           Generates data/sample (drawn frames, invented detections, synthetic readings)
│   ├── fetch_models.py                  <MODELS_URL>/<model>/<version>/ → /data/models, verified against SHA256SUMS
│   └── dev/                             bare-metal launchers (how the DGX ran): start_all.sh, start_postgres.sh (runs the migrations), run_worker.sh, run_worker_pier.sh,
│                                        run_dashboard.sh, run_poller.sh, run_jobs.sh, stop_postgres.sh
│
├── deploy/gpu-host/                What runs on the AWS GPU host: compose (worker, MediaMTX, encoder, Caddy), boot.sh, update.sh, replay.conf
│
├── db/                             Alembic: alembic.ini + migrations/versions/ (0001_baseline.sql = all tables, indexes, matviews)
│
├── data/                           Gitignored or partially gitignored — see .gitignore
│   ├── models/
│   │   ├── detector_v26/                YOLO v26 nano (Fishial.ai)
│   │   ├── classifier_v0_10_2/          Legacy Fishial classifier (revert path)
│   │   └── classifier_v2/               DINOv2 ViT-S/14 (default)
│   ├── sample/                          Committed sample dataset: 40 drawn frames, 320 detections, four days of readings (make seed)
│   ├── camera_metadata.json             lat/lng/depth/heading per camera (committed)
│   ├── camera_negative_regions.json     per-camera no-fish-zone polygons (committed format, no polygons; /admin/regions.html saves to NEGATIVE_REGIONS_URL)
│   ├── test_videos/                     fallback playlist (gitignored)
│   └── baseline_runs/                   train_baseline output dirs
│
├── assets/                         Source-of-truth catalogues + training data
│   ├── species.xlsx                     Wahoo Bay Google Sheet snapshot (auto-refreshed daily)
│   ├── species_manifest.{json,csv}      Derived: per-species rows from the sheet (gitignored)
│   ├── celebrities.json                 Derived: 25 named recurring animals (committed)
│   ├── taxonomy.csv                     WoRMS ranks per species (committed)
│   ├── inat_manifest.json               iNat photos w/ attribution + licence (committed)
│   ├── inat_photos/<binomial>/*.jpg     Downloaded iNat photos (gitignored; large)
│   ├── community_clips/                 Cropped fish from Drive (gitignored)
│   └── LICENSES_AND_CREDITS.md          Source-by-source licence picture
│
├── eval/                           Frozen eval harness (placeholder; populated as labelled clips land)
├── docs/                           Long-form docs — see Documentation section below
└── logs/app/                       Runtime logs (gitignored)
```

---

## Quick start

### A. The running system (AWS)

Staging is at <https://staging-ai.wahoobay.net> (sign in; an admin approves
new accounts). It follows `main`: every push deploys it ("Deploying (AWS)"
below). To check on it, restart a piece of it or read its logs, see
[`docs/operations.md`](docs/operations.md). Briefly:

```bash
curl -s https://staging-ai.wahoobay.net/healthz
aws logs tail /ai/wahoobay/staging/gpu-host --region us-east-1 --since 1h   # the worker, MediaMTX, the encoder
```

Right now staging plays a recording of the pier camera in the live camera's
place and records nothing (`deploy/gpu-host/replay.conf`; since 2026-12-06,
while the SeaHIVE camera is unreachable).

### B. Fresh machine (Docker Compose)

The web stack needs no GPU and no AWS:

```bash
cp .env.example .env     # optional; every variable is documented there
make up                  # postgres + migrations + dashboard + jobs loop + poller (compose profile `web`)
make seed                # the committed sample: 40 frames, 320 detections, four days of sensors and weather
```

Dashboard at <http://localhost:18080> (sign in: register, then approve the
first account as described in `docs/operations.md`). The sample's timestamps
are shifted to "now" when seeded, so the page shows it at once; seeding a
database that already has detections is a no-op.

Add a worker when you want live inference:

```bash
./scripts/fetch_models.sh        # once: the two public Fishial bundles; classifier_v2 comes from the models bucket
./scripts/fetch_test_videos.sh   # once: 18 Wahoo Bay clips for the playlist
make up-gpu                      # the CUDA image on the host's NVIDIA GPU (Docker + NVIDIA Container Toolkit)
make up-cpu                      # or the CPU build (`--target cpu`) over data/test_videos — slow, fine for development;
                                 # it runs the public Fishial classifier (the v2 weights live in the models bucket)
```

`make test` and `make lint` run what CI runs (`TEST_DATABASE_URL=...` for
the database tests; the migration tests start their own PostgreSQL from local
binaries when it is unset).

### C. Bare metal (conda, no Docker — how the DGX ran until 2026-11-15)

```bash
# One-time env setup (only if the wahoobay env doesn't already exist):
conda create -n wahoobay python=3.11
conda activate wahoobay
pip install -r services/worker/requirements-cuda.txt   # torch for CUDA 12.4 (requirements-cpu.txt on a CPU box)
pip install -r services/worker/requirements.txt
pip install -r services/dashboard/requirements.txt
pip install -r services/sensestream_poller/requirements.txt

# Make sure assets/species.xlsx + data/models/* are populated (see Layout).

# Start services (./scripts/dev/start_all.sh does all of this)
./scripts/dev/start_postgres.sh                                              # local pgdata cluster on :5432; runs the migrations
nohup ./scripts/dev/run_worker.sh      > logs/app/worker.log      2>&1 &     # SEAHIVECAM on :8081
nohup ./scripts/dev/run_worker_pier.sh > logs/app/worker_pier.log 2>&1 &     # pier cam   on :8083
nohup ./scripts/dev/run_dashboard.sh   > logs/app/dashboard.log   2>&1 &     # dashboard on :18080
nohup ./scripts/dev/run_poller.sh      > logs/app/poller.log      2>&1 &     # sensestream poller on :8082
nohup ./scripts/dev/run_jobs.sh        > logs/app/jobs.log        2>&1 &     # matview refresh + alert rules, every 60 s
```

The launchers export the Wahoo Bay values the code no longer assumes
(`SENSESTREAM_DEPLOYMENT_URI=wahoo_2`, `TZ=America/New_York`,
`FEATURE_REVIEW_TOOL=true`, `FRAMES_URL=file://<repo>/frames`); a `.env`
overrides them (see the site block in `.env.example`).

First-boot caveats:

- The v2 classifier does a `torch.compile(mode="reduce-overhead")` warmup
  at subprocess startup; expect ~25-30 s before the worker is ready.
- The MJPEG stream may show "fallback playlist" until the RTSP source
  connects (~3-5 s after worker ready).
- The matview `species_sightings_mat` is empty until the jobs loop
  (`run_jobs.sh`, every `JOBS_INTERVAL_S` = 60 s) refreshes it; the
  dashboard itself holds no refreshers. `python -m app.seed` refreshes it
  too, after loading the sample.

---

## Environment contract

The code assumes no site: the environment names it. The same variables are
read by the bare-metal launchers (`scripts/dev/*.sh` export the Wahoo Bay values),
by compose (`docker-compose.yml` names a `demo` site; `.env` overrides) and by
the AWS stacks (`wahoobay/infra`, `locations/<name>.yaml`). `.env.example`
documents every variable; these are the ones that make a deployment a site.

| Variable | Default | Meaning |
|---|---|---|
| `LOCATION_ID` | `wahoobay` | Short id stamped on every row, export file names, object prefixes |
| `SENSESTREAM_DEPLOYMENT_URI` | *required* | The SenseStream deployment readings are tagged with; the dashboard's default query |
| `TZ` | `UTC` | IANA zone the dashboard renders in (`America/New_York` at Wahoo Bay) |
| `DATABASE_URL` or `DB_HOST`/`DB_PORT`/`DB_NAME`/`DB_USER`/`DB_PASSWORD` | *required* | The database; the parts form is what the cloud injects |
| `FRAMES_URL` | `file:///data/frames` | Frames, as `<location>/YYYY/MM/DD/HH/<name>.jpg` under here (`s3://…` on AWS) |
| `MODELS_URL` | `file:///data/models` | Weights, as `<model>/<version>/` + `SHA256SUMS`; fetched at worker start |
| `LIVE_HLS_BASE_URL` | empty | Empty = the MJPEG `<img>` from `STREAM_BASE_URL`. `/hls` on AWS: an hls.js `<video>` playing `/hls/<path>/index.m3u8`, variants `seahive` / `seahive_boxes` |
| `STREAM_BASE_URL` | `/api` | Where the browser fetches the MJPEG stream: the dashboard's own proxy, or `/stream` on AWS (CloudFront → the GPU host, since App Runner cuts requests at 120 s) |
| `WORKER_URL` | (unset) | Unset or empty = no camera pipeline: live video is the embed, worker routes and alerts are off. On AWS the stack sets the GPU host's address; the bare-metal launchers set `http://127.0.0.1:8081`; `make up-gpu` / `up-cpu` set the compose worker |
| `LIVE_VIDEO_EMBED_URL` | empty | With no worker, the video panel shows this embed |
| `FEATURE_REVIEW_TOOL` | `false` | The volunteer review tool (routes, pool task, admin link) |
| `MAIL_BACKEND` | `console` | `console` (the message, link included, goes to the log), `smtp` (`MAIL_SMTP_*`), `ses` (Amazon SES through the process's own AWS role; `MAIL_FROM` required; what AWS uses), `manual` (held) |
| `ROBOTS` | `disallow` | `/robots.txt`; `allow` only on the public production site |
| `ORIGIN_VERIFY_SECRET` | empty | Set behind CloudFront: requests must carry `X-Origin-Verify` |
| `PERSIST_ENABLED` | `true` | The worker records what it sees (detections, frame stats, saved frames, the event log). `false`: detections are drawn on the live stream only; the GPU host sets it while a recording plays (`deploy/gpu-host/README.md` "Replay") |
| `SENSESTREAM_SYNTHETIC` | `false` | Write synthetic readings when no live source answers (local demos only) |
| `JOBS_INTERVAL_S` | `60` | `run_jobs.sh`'s cadence (bare metal) |
| `EXPORT_PREFIX`, `CAMERA_METADATA_PATH`, `NEGATIVE_REGIONS_PATH` | `LOCATION_ID`, `/data/…` | Export file names; the two per-camera JSON files |
| `NEGATIVE_REGIONS_URL` | empty (= the file at `NEGATIVE_REGIONS_PATH`) | Where the no-fish zones live, the same for the dashboard (the admin page writes them) and the worker (reads them at start and every minute). On AWS `s3://<frames bucket>/config/camera_negative_regions.json`, set by the infra stack and `boot.sh` |

Two shapes run the same code: AWS (App Runner for the dashboard, Lambdas
for jobs, migrate, fetch and write, a GPU host for the worker; see
`wahoobay/infra`) and a laptop (`make up`, compose profiles `web` / `gpu` /
`cpu`). The bare-metal launchers in `scripts/dev` are how the DGX ran it
until 2026-11-15. Every image CI builds carries `GIT_SHA`, which the
worker stamps on its rows.

---

## Deploying (AWS)

- **Staging follows `main`.** CI builds the six images, pushes them to ECR as
  `sha-<12>` (`-lambda`, `-cpu`) and, when the repository variables are set,
  runs `scripts/deploy_env.sh staging <sha12>`: `scripts/promote.sh` points the
  `staging` tags at the build (App Runner auto-deploys the dashboard), the four
  Lambdas are updated, the migrate Lambda runs (a failure stops the deploy
  before the dashboard rolls), the GPU host checks out the build and restarts
  its worker (`deploy/gpu-host/update.sh`, through SSM), App Runner's deployment
  is awaited, and the hostname is smoked (`/healthz`, `/login`, `/robots.txt`;
  the direct App Runner URL must answer 403). Every push restarts the worker,
  so even a docs-only merge briefly interrupts the live picture.
- **Production is by hand:** Actions → `deploy-prod` → the full SHA (it must be
  on `main`) and `confirm=deploy`. Same steps against `prod`; a release
  `ai-prod-<date>-<sha7>` records it.
- **Rollback** is the same dispatch with the previous SHA; ECR keeps the last
  twenty builds of each image.
- **Seeding staging:** Actions → `seed-staging` invokes the jobs Lambda with
  `{"job": "seed"}`: the sample dataset from the models bucket's `sample/`
  prefix, and the first admin account from the app secret's `admin_password`.
  Never offered for production.
- The variables (`STAGING_*`, `PROD_*`: role ARN, function names, App Runner
  service ARN, hostname, service URL) come from the `AiStack` outputs; the
  infra repository's README ("AI system") says how to set them.
- **Running one job on staging:** Actions → `run-job-staging` → the job
  (`status`, `import_legacy`) hands staging's jobs Lambda `{"job": "<job>"}`
  asynchronously (the import outlasts a synchronous call). The result is a JSON
  line in the Lambda's log group, `/aws/lambda/<jobs function>`; the workflow
  prints the `aws logs tail` command that follows it.

### Importing the Java database's sensor history

The old site's backend (MySQL, `wahoobay-db`) holds the sonde's and the weather
station's readings since 2025; this database has them only since its poller
started. Only measured readings come across: the sonde's `water_quality` and the
weather station's `sitedata`, never Tomorrow.io's modelled `weatherdata`. Once,
from a shell that has the Java database's read-only URL, in this checkout
(`pip install '.[legacy]'` first: the MySQL driver):

```bash
# the Java database's read-only URL from a hidden prompt: mysql://user:password@host:3306/database,
# with any : / ? # @ in the password percent-encoded (%3A %2F %3F %23 %40); -r keeps backslashes
read -rs LEGACY_MYSQL_URL && export LEGACY_MYSQL_URL
python scripts/export_legacy_sensors.py --inspect    # first: the JSON keys (never values) against WEATHER_FIELDS
python scripts/export_legacy_sensors.py --out legacy/
AWS_PROFILE=cdk aws s3 cp legacy/ s3://platform-wahoobay-models/legacy/ --recursive
gh workflow run run-job-staging.yml --repo wahoobay/ai -f job=import_legacy
```

`--inspect` prints `water_quality`'s row count per `datasource_id` (the export
takes the sonde's, `--water-datasource`, default 3) and, for the weather
station's `sitedata` rows and for `weatherdata`, the keys and array lengths of
the newest 50 rows (counts, keys and lengths only); if they differ from the
`WEATHER_FIELDS` table in the script, the table changes before the export
(`docs/data_pipeline.md`, "Legacy history"). The export prints each file's row
count and first and last `ts`; `legacy/` is git-ignored. The job inserts only
rows older than each table's first non-legacy reading for the site's deployment,
tagged `source = 'legacy'`; running it again inserts nothing. It works within a
time budget (840 s, inside the Lambda's timeout). Its result (`read`, `inserted`,
`partial`) is the line the workflow tells you to follow in the jobs Lambda's log
group: if the job reports `partial: true`, dispatch it again, and it carries on
where it stopped.

---

## What's currently running

Staging, in AWS us-east-1 (stack `ai-wahoobay-staging`; "Where it runs" in
[`docs/operations.md`](docs/operations.md) has the full list):

| Piece | Where | Role |
|---|---|---|
| CloudFront | `staging-ai.wahoobay.net` | The only public entry: the dashboard, and the live video from the GPU host |
| Dashboard | App Runner `ai-wahoobay-staging-dashboard` | FastAPI + reviewer queue + admin pages |
| Worker, MediaMTX, encoder, Caddy | GPU host `ai-wahoobay-staging-gpu` (`g6.xlarge`, one NVIDIA L4) | The camera pipeline and the live stream (`deploy/gpu-host/`) |
| Jobs, migrate, fetch, write | Lambdas `ai-wahoobay-staging-*` | Matview refresh, alert rules and the label archive every 30 minutes; schema migrations at deploy; water and weather readings |
| Postgres | Aurora Serverless v2 `ai-wahoobay-staging-db` | Everything the dashboard shows |
| Frames, weights | S3 `ai-wahoobay-staging-frames`, `platform-wahoobay-models` | Saved frames; weights, sample data, recordings |

Staging plays a recording of the pier camera instead of the live camera and
records nothing while it does (`deploy/gpu-host/replay.conf`; 2026-11-04 to
2026-12-03, and again since 2026-12-06 while the SeaHIVE camera is
unreachable). Production
(`ai-wahoobay-prod`, `ai.wahoobay.net`) is defined but not deployed. Until
2026-11-15 everything ran on an NVIDIA H200 in FAU's lab DGX, public through
a Cloudflare quick tunnel ([`docs/dgx-history.md`](docs/dgx-history.md)).

---

## Component map

Pointers from "I want to change X" to "edit Y." Keep this table fresh
as the system evolves.

| To change... | Touch... |
|---|---|
| Which classifier the worker runs | `CLASSIFIER_BACKEND` env (default `v2`; set to `fishial` for the legacy rollback) |
| The v2 classifier's checkpoint or class set | Publish a new version to the models bucket (infra `scripts/publish_models.py`) and have the worker fetch it (`scripts/fetch_models.py`); locally, drop the files into `data/models/classifier_v2/` and restart the worker |
| Detector confidence floor / NMS threshold | `DET_CONF_THRESHOLD`, `DET_IOU_THRESHOLD` in `.env` (see [`docs/operations.md`](docs/operations.md)) |
| When the classifier runs vs is skipped | `MIN_CLASSIFY_DET_CONF` (default 0.25 — runs on every detector emit) |
| When a softmax result is "unknown" | `MIN_ACCEPT_ACCURACY` (default 0.55 — top-1 below this → topk=[]) |
| What the live picture writes on a box | `LABEL_MIN_ACCURACY` (default 0.51): below it the box reads "Unknown", otherwise the species' common name ([`box_label.py`](services/worker/app/box_label.py); names from [`services/common/common_names.py`](services/common/common_names.py) and the species sheet). Display only: the detection keeps its species and scores |
| Camera resolution / Axis compression / JPEG quality | `VIDEO_SOURCE` URL (`resolution=`, `compression=`), `JPEG_QUALITY` |
| Inter-process frame buffer count | `SHM_NUM_SLOTS` in `services/worker/app/frame_shm.py` (default 3) |
| What's in the reviewer queue | `services/dashboard/app/main.py` `/api/events` SQL (filters at the source — already excludes reviewed events by default) |
| Adding a CSV / Parquet export | Add a generator in `services/dashboard/app/exports.py`, an endpoint in `main.py`, and a button in `templates/index.html` |
| The species list / common-name catalogue | Edit the Google Sheet (sheet poller refreshes daily; `POST /api/admin/refresh_sheets` forces it immediately) |
| The celebrities list | Edit the "Fish named by Chatters" tab of the same sheet; same refresh path |
| Which site this is | `LOCATION_ID`, `SENSESTREAM_DEPLOYMENT_URI`, `TZ` (see "Environment contract") — never the code |
| Where frames and weights live | `FRAMES_URL`, `MODELS_URL` (`file://` locally, `s3://` on AWS); `scripts/fetch_models.py` brings weights in |
| How often the fish counter and alerts refresh | the jobs runner: `JOBS_INTERVAL_S` for `run_jobs.sh`; the platform's cadence for the jobs Lambda |
| Live video on a site without a worker | `LIVE_VIDEO_EMBED_URL` (an embed replaces the MJPEG panel when `WORKER_URL` is empty) |
| Sign-in mail | `MAIL_BACKEND` (`ses` on AWS, `console` logs it, `smtp` sends it) + `MAIL_SMTP_*`, `MAIL_FROM` |
| The database schema | a new Alembic revision in `db/migrations/versions/`; `python -m app.migrate` / `make migrate` applies it |
| Per-camera no-fish-zone polygons | `/admin/regions.html` in the dashboard; the worker applies a save within a minute. Kept at `NEGATIVE_REGIONS_URL` (the frames bucket on AWS); on a laptop hand-editing `data/camera_negative_regions.json` works too (`docs/operations.md`, "Polygon mask") |
| Curated Latin→common-name overrides | `services/dashboard/app/common_names.py` `COMMON_NAMES` dict (no restart hot-reload yet for the curated layer) |
| Reviewer flow / correction modal | `services/dashboard/app/static/app.js` (`correctionFormHtml`, `submitCorrection`, `_enterBboxEdit`) |
| Postgres schema | Alembic revisions in `db/migrations/versions/`: `alembic -c db/alembic.ini upgrade head` (see docs/operations.md, "Applying a schema change to the live database") |

---

## Operating glossary

Terms that appear all over the codebase + docs:

- **SEAHIVECAM** — the camera at Wahoo Bay's SEAHIVE artificial reef
  (Axis PTZ inside a View Into The Blue "Octopus" housing). Source label
  in the database = `seahivecam`.
- **Pier cam** — the City of Pompano Beach pier-mounted Axis camera.
  Source label = `pier_cam`.
- **v2 classifier** — our from-scratch DINOv2 ViT-S/14 on 223 species.
  `data/models/classifier_v2/`. Default backend.
- **Fishial / Fishial v0.10.2** — the legacy 866-class community
  classifier we used before v2. `data/models/classifier_v0_10_2/`. Still
  bundled as the one-env-var rollback path.
- **Reviewer / Reviewer queue** — the human-in-the-loop correction
  flow. Events show up in the dashboard's Recent Events list and the
  ROI modal; reviewers endorse / correct / mark "not a fish" / redraw
  bbox / tag a celebrity. Corrections land in `detection_corrections`.
- **Review tool** — `/review` — the reviewer annotation tool (reviewer
  or admin role): a queue of boxes to verify, whole-frame mode, and
  browse. See docs/operations.md, "Review tool".
- **Celebrity** — a named recurring animal from the "Fish named by
  Chatters" sheet (Bobby, Marty, Stumpy, …). Optional `celebrity_id`
  field on each correction.
- **Smoother** — the constant-velocity track-association layer in
  `tracker.py`. Smooths the live overlay; the **raw** detections (not
  the smoothed ones) are what get persisted.
- **Autoswitch** — when the primary camera goes dark (rolling-window
  brightness crosses the threshold), the worker falls over to the
  fallback playlist of test videos. **No data is collected** during
  fallback — the banner on the dashboard tells viewers what's happening.
- **Negative region** — a per-camera polygon where detector
  false-positives reliably appear (the SEAHIVE holes are the canonical
  case). Detections whose bbox-IoU with the polygon clears `min_iou`
  get dropped before the classifier runs.
- **Provenance** — the four columns (`model_version`,
  `detector_sha256`, `classifier_sha256`, `config_hash`,
  `pipeline_git_sha`) stamped on every detection row. Given any row you
  can reconstruct which weights + which code + which config produced it.
- **Matview** — Postgres materialised views (`species_sightings_mat`,
  `species_sightings_hourly_mat`) refreshed by the `refresh_matviews`
  job (every 30 minutes on AWS staging; every 60 s by `run_jobs.sh` on
  bare metal). They back the user-facing aggregate endpoints.

---

## Documentation

- [`docs/architecture.md`](docs/architecture.md) — system overview,
  components, data flow, smoother + autoswitch + provenance design,
  shared-memory frame hand-off, backend abstraction (v2 vs fishial).
- [`docs/operations.md`](docs/operations.md) — runbook for the system on
  AWS: where each piece runs, health checks, deploys and restarts, logs,
  common failures, every env var grouped by concern.
- [`deploy/gpu-host/README.md`](deploy/gpu-host/README.md) — what runs on
  the AWS GPU host: the worker, MediaMTX, the encoder, Caddy, replaying a
  recording, and the streaming-cost knob.
- [`docs/dgx-history.md`](docs/dgx-history.md) — the DGX install's runbook,
  kept for the bare-metal launchers in `scripts/dev` (retired 2026-11-15).
- [`docs/data_pipeline.md`](docs/data_pipeline.md) — exactly what gets
  stored where (every table, every JSONL log, every disk artifact), the
  autoswitch fallback isolation rules, retention guidance.
- [`docs/finetune_workflow.md`](docs/finetune_workflow.md) — end-to-end
  playbook from the Wahoo Bay spreadsheet to a fine-tuned v2 classifier
  checkpoint going live, including the iNat supplement + WoRMS taxonomy
  + the three split-mode honest-eval strategies.
- [`docs/reviewer_guide.md`](docs/reviewer_guide.md) — non-technical
  guide for the humans submitting corrections: the ROI modal, top-K
  alternatives, bbox redraw, "not a fish," celebrity tagging.
- [`assets/LICENSES_AND_CREDITS.md`](assets/LICENSES_AND_CREDITS.md) —
  source-by-source dataset provenance, licence breakdown, attribution
  obligations, and what the trained v2 checkpoint may / may not be used
  for. Read before any public release or commercial use of the model.
- [`PLAN.md`](PLAN.md) — original architecture / deployment plan from
  the first week of the project. Some details have evolved (notably the
  classifier swap and shared-memory frame hop); defer to the `docs/`
  files for the current state.

---

## License + attribution

- **This project's source code:** MIT.
- **Detector weights** (`data/models/detector_v26`): Fishial.ai, MIT —
  see the `info.json` next to the checkpoint.
- **Legacy classifier weights** (`data/models/classifier_v0_10_2`):
  Fishial.ai, MIT — available as the `CLASSIFIER_BACKEND=fishial`
  fallback.
- **v2 classifier weights** (`data/models/classifier_v2`): this project,
  MIT for the architecture and training code, but the trained
  parameters inherit non-commercial / no-derivatives constraints from
  a subset of the training data. See
  [`assets/LICENSES_AND_CREDITS.md`](assets/LICENSES_AND_CREDITS.md)
  for the exact picture and what's required before publication or
  commercial release.
- **Training data sources:** Wahoo Bay community Drive contributors
  (internal-use grant), [iNaturalist](https://www.inaturalist.org/)
  (mixed CC licences — see credits file), and the
  [WoRMS](https://www.marinespecies.org/) editorial board for taxonomy.
- **Hardware references:** VITB Octopus camera (SEAHIVECAM hardware) —
  View Into The Blue. SpotAI is the camera-management platform Wahoo
  Bay uses; this project bypasses SpotAI and connects to the cameras
  directly.

---

## Citation

If you use this data or code in a publication:

> [1] D. Zimmerman, "Wahoo Bay SEAHIVE Artificial Reef dataset,"
> Shipwreck Park, Pompano Beach, FL, USA; FAU Center for Connected
> Autonomy & AI, Florida Atlantic University, Boca Raton, FL, USA,
> 2026. [Online]. Available: https://wahoobay.org

Updates and corrections: dzimmerman2021@fau.edu.
