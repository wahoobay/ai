"""Single source of truth for every worker env var.

The worker reads its config from environment variables only — no
config files, no CLI args. This module defines:

  * Type-coerced readers (`_bool`, `_int`, `_float`, `_str`).
  * A frozen `Config` dataclass that lists every field the worker
    cares about, with the precise type annotation.
  * `Config.from_env()` — the canonical "build a Config from current
    env" entry point used by `main.py` at startup. Every env var the
    worker reads is named exactly once here, so this file is the
    authoritative inventory of "what knobs exist."

Adding a new knob: add the field to the `Config` dataclass + the
matching `_xxx("ENV_NAME", default)` line in `from_env()` + an entry
in `.env.example` so it's documented externally. The
`config_hash` provenance column hashes every Config field that isn't
explicitly excluded (see `provenance.py`), so adding a new field
ensures rows produced under different settings are distinguishable.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote

from common.storage import as_url


def _bool(key: str, default: bool = False) -> bool:
    v = os.environ.get(key)
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def _int(key: str, default: int) -> int:
    return int(os.environ.get(key, default))


def _float(key: str, default: float) -> float:
    return float(os.environ.get(key, default))


def _str(key: str, default: str) -> str:
    return os.environ.get(key, default)


def database_url_from_env(env: Mapping[str, str] = os.environ) -> str:
    """DATABASE_URL, or the same URL assembled from DB_HOST, DB_PORT (5432),
    DB_NAME, DB_USER and DB_PASSWORD. App Runner and Lambda inject the password
    as its own variable straight from Secrets Manager, so the parts form is
    what the cloud uses; compose and the bare-metal launchers pass one URL."""
    url = env.get("DATABASE_URL", "").strip()
    if url:
        return url
    missing = [k for k in ("DB_HOST", "DB_NAME", "DB_USER") if not env.get(k)]
    if missing:
        raise RuntimeError(
            "set DATABASE_URL, or DB_HOST/DB_NAME/DB_USER (+ DB_PASSWORD, DB_PORT) "
            f"(missing: {', '.join(missing)})"
        )
    user = quote(env["DB_USER"], safe="")
    password = quote(env.get("DB_PASSWORD", ""), safe="")
    auth = f"{user}:{password}" if password else user
    port = env.get("DB_PORT", "5432")
    return f"postgresql://{auth}@{env['DB_HOST']}:{port}/{env['DB_NAME']}"


@dataclass(frozen=True)
class Config:
    # site (nothing site-specific is written into the code; see .env.example)
    location_id: str

    # video source
    video_source: str
    video_loop: bool
    playlist_shuffle: bool
    realtime_pacing: bool

    # models
    # Which classifier backend to instantiate in the inference subprocess:
    #   "v2"      — DINOv2 ViT-S/14 trained from scratch on Wahoo Bay crops
    #               + iNaturalist supplements (223 classes). Default.
    #   "fishial" — vendored Fishial v0.10.2 ArcFace + sub-centre + KNN
    #               (866 classes). Kept available for one-flag revert.
    classifier_backend: str
    detector_path: str
    classifier_path: str
    classifier_inference_module_dir: str
    # v2-specific (ignored when classifier_backend != "v2"):
    classifier_v2_checkpoint: str
    classifier_v2_classes_json: str
    classifier_v2_arch: str
    classifier_v2_input_size: int
    classifier_v2_compile: bool

    # Per-camera no-fish-zone polygons: NEGATIVE_REGIONS_URL (s3:// on AWS, where the dashboard's admin page
    # saves them), else the file at NEGATIVE_REGIONS_PATH as a file:// URL; see
    # data/camera_negative_regions.json for the format. Empty disables.
    negative_regions_url: str
    device: str
    det_imgsz: int
    det_conf_threshold: float
    det_iou_threshold: float
    classifier_topk: int
    classifier_method: str
    classifier_input_h: int
    classifier_input_w: int
    min_accept_accuracy: float
    # The live picture's label: a box whose best species scores below this reads "Unknown";
    # above it, the species' common name (box_label.py; Dan, 2026-12-03). Display only.
    label_min_accuracy: float
    # Skip the classifier on detections below this det_conf — they get
    # persisted as bbox-only events with an empty top-K (UI shows
    # "unknown species"). Trades species-coverage on shaky detections
    # for inference throughput.
    min_classify_det_conf: float
    # Mixed-precision autocast on the classifier forward. "off" = fp32,
    # "float16" = fp16 autocast, "bfloat16" = bf16 autocast (preferred
    # on H100/H200: same throughput as fp16 but the dynamic range of
    # fp32, so numerically safer).
    classifier_autocast: str

    # persistence
    persist_enabled: bool  # false: detections are drawn on the live stream, never recorded (a replayed recording)
    database_url: str
    events_log_dir: str
    frames_dir: str  # legacy spelling; frames_url is what the saver uses
    frames_url: str  # file:///data/frames locally, s3://<bucket>/ on AWS
    save_timelapse_seconds: int
    save_per_detection: bool
    save_interesting_only: bool
    save_interesting_quiet_seconds: int
    save_interesting_min_conf: float
    save_min_track_gap_seconds: float  # rate-limit: at most one save per track per N seconds

    # http
    worker_http_host: str
    worker_http_port: int
    log_level: str
    jpeg_quality: int
    live_stream_max_fps: int

    # drift monitor cadence (frames between frame_stats samples; ~1 Hz at 30 fps = 30)
    frame_stats_every_n_frames: int

    # sliding-window tracker for the live overlay (raw detections still flow to DB)
    tracker_enabled: bool
    tracker_window: int
    tracker_iou_threshold: float
    tracker_max_age: int
    tracker_min_hits: int
    tracker_center_alpha: float  # 0..1, higher = more responsive, less smooth
    tracker_velocity_alpha: float  # 0..1, EMA weight on new velocity measurement
    tracker_velocity_decay: float  # 0..1, per-frame velocity decay while coasting

    # Auto-switch to a fallback source when primary goes dark (sunset/camera off)
    fallback_video_source: str
    autoswitch_dark_threshold: float
    autoswitch_light_threshold: float
    autoswitch_sample_every_n_frames: int
    autoswitch_window_samples: int

    # Friendly source labels (kept out of public surfaces for IP privacy):
    # detection_events.source_name and /stats.current_source use these instead
    # of the URL hostname. Empty falls back to the URL's hostname.
    source_label_primary: str
    source_label_fallback: str

    # PTZ poller (off by default; when on, writes pan/tilt/zoom to ptz_states)
    ptz_poll_enabled: bool
    ptz_poll_url: str  # full URL incl. userinfo; empty = idle
    ptz_poll_backend: str  # 'vapix' | 'onvif'
    ptz_source_name: str  # label written to ptz_states.source_name
    ptz_poll_interval_s: float
    ptz_poll_timeout_s: float

    @classmethod
    def from_env(cls) -> Config:
        return cls(
            location_id=_str("LOCATION_ID", "wahoobay"),
            video_source=_str("VIDEO_SOURCE", "file:///data/test_videos"),
            video_loop=_bool("VIDEO_LOOP", True),
            playlist_shuffle=_bool("PLAYLIST_SHUFFLE", False),
            realtime_pacing=_bool("REALTIME_PACING", True),
            classifier_backend=_str("CLASSIFIER_BACKEND", "v2"),
            detector_path=_str("DETECTOR_PATH", "/data/models/detector_v26/model.pt"),
            classifier_path=_str("CLASSIFIER_PATH", "/data/models/classifier_v0_10_2/model.pt"),
            classifier_inference_module_dir=_str(
                "CLASSIFIER_INFERENCE_MODULE_DIR",
                "/data/models/classifier_v0_10_2",
            ),
            classifier_v2_checkpoint=_str(
                "CLASSIFIER_V2_CHECKPOINT",
                "/data/models/classifier_v2/checkpoint_best.pt",
            ),
            classifier_v2_classes_json=_str(
                "CLASSIFIER_V2_CLASSES_JSON",
                "/data/models/classifier_v2/classes.json",
            ),
            classifier_v2_arch=_str("CLASSIFIER_V2_ARCH", "vit_small_patch14_dinov2"),
            classifier_v2_input_size=_int("CLASSIFIER_V2_INPUT_SIZE", 224),
            classifier_v2_compile=_bool("CLASSIFIER_V2_COMPILE", True),
            negative_regions_url=_str("NEGATIVE_REGIONS_URL", "").strip()
            or as_url(_str("NEGATIVE_REGIONS_PATH", "/data/camera_negative_regions.json")),
            device=_str("DEVICE", "cuda:0"),
            det_imgsz=_int("DET_IMGSZ", 640),
            det_conf_threshold=_float("DET_CONF_THRESHOLD", 0.25),
            det_iou_threshold=_float("DET_IOU_THRESHOLD", 0.45),
            classifier_topk=_int("CLASSIFIER_TOPK", 3),
            classifier_method=_str("CLASSIFIER_METHOD", "natural_centroid"),
            classifier_input_h=_int("CLASSIFIER_INPUT_H", 154),
            classifier_input_w=_int("CLASSIFIER_INPUT_W", 434),
            min_accept_accuracy=_float("MIN_ACCEPT_ACCURACY", 0.0),
            label_min_accuracy=_float("LABEL_MIN_ACCURACY", 0.51),
            min_classify_det_conf=_float("MIN_CLASSIFY_DET_CONF", 0.40),
            classifier_autocast=_str("CLASSIFIER_AUTOCAST", "bfloat16"),
            persist_enabled=_bool("PERSIST_ENABLED", True),
            database_url=database_url_from_env(),
            events_log_dir=_str("EVENTS_LOG_DIR", "/data/logs/events"),
            frames_dir=_str("FRAMES_DIR", "/data/frames"),
            frames_url=_str("FRAMES_URL", "") or "file://" + _str("FRAMES_DIR", "/data/frames"),
            save_timelapse_seconds=_int("SAVE_TIMELAPSE_SECONDS", 0),
            save_per_detection=_bool("SAVE_PER_DETECTION", False),
            save_interesting_only=_bool("SAVE_INTERESTING_ONLY", True),
            save_interesting_quiet_seconds=_int("SAVE_INTERESTING_QUIET_SECONDS", 300),
            save_interesting_min_conf=_float("SAVE_INTERESTING_MIN_CONF", 0.5),
            # 1.0 s default ≈ 30x reduction vs every-frame for a fish lingering
            # in front of the camera. Set to 0 to disable rate-limiting.
            save_min_track_gap_seconds=_float("SAVE_MIN_TRACK_GAP_SECONDS", 1.0),
            worker_http_host=_str("WORKER_HTTP_HOST", "0.0.0.0"),
            worker_http_port=_int("WORKER_HTTP_PORT", 8081),
            log_level=_str("LOG_LEVEL", "INFO"),
            jpeg_quality=_int("JPEG_QUALITY", 80),
            live_stream_max_fps=_int("LIVE_STREAM_MAX_FPS", 15),
            frame_stats_every_n_frames=_int("FRAME_STATS_EVERY_N_FRAMES", 30),
            tracker_enabled=_bool("TRACKER_ENABLED", True),
            tracker_window=_int("TRACKER_WINDOW_FRAMES", 5),
            tracker_iou_threshold=_float("TRACKER_IOU_THRESHOLD", 0.3),
            tracker_max_age=_int("TRACKER_MAX_AGE", 1),
            tracker_min_hits=_int("TRACKER_MIN_HITS", 1),
            tracker_center_alpha=_float("TRACKER_CENTER_ALPHA", 0.6),
            tracker_velocity_alpha=_float("TRACKER_VELOCITY_ALPHA", 0.5),
            tracker_velocity_decay=_float("TRACKER_VELOCITY_DECAY", 0.8),
            fallback_video_source=_str("FALLBACK_VIDEO_SOURCE", ""),
            autoswitch_dark_threshold=_float("AUTOSWITCH_DARK_THRESHOLD", 25.0),
            autoswitch_light_threshold=_float("AUTOSWITCH_LIGHT_THRESHOLD", 50.0),
            autoswitch_sample_every_n_frames=_int("AUTOSWITCH_SAMPLE_EVERY_N_FRAMES", 15),
            autoswitch_window_samples=_int("AUTOSWITCH_WINDOW_SAMPLES", 60),
            source_label_primary=_str("SOURCE_LABEL_PRIMARY", ""),
            source_label_fallback=_str("SOURCE_LABEL_FALLBACK", ""),
            ptz_poll_enabled=_bool("PTZ_POLL_ENABLED", False),
            ptz_poll_url=_str("PTZ_POLL_URL", ""),
            ptz_poll_backend=_str("PTZ_POLL_BACKEND", "vapix"),
            ptz_source_name=_str("PTZ_SOURCE_NAME", "camera"),
            ptz_poll_interval_s=_float("PTZ_POLL_INTERVAL_S", 1.0),
            ptz_poll_timeout_s=_float("PTZ_POLL_TIMEOUT_S", 4.0),
        )
