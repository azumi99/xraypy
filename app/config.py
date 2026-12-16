"""Application configuration (pydantic-settings).

Every tunable lives here; nothing is hardcoded in the modules.
Secrets come from environment variables only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import SecretStr, BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel
from pydantic_settings import BaseSettings, SettingsConfigDict

EmbeddingModelName = Literal["resnet18", "resnet50", "dinov2_small", "dinov2_base"]
BgMode = Literal["black", "keep", "mean"]
ResizeMode = Literal["fill", "contain", "cover"]
DedupScope = Literal["batch", "day", "all"]
StoreBackend = Literal["pgvector", "sqlite"]
DetectorBackend = Literal["yolo", "motion"]
CaptureSourceKind = Literal["device", "file", "synthetic"]


class EmbeddingConfig(BaseModel):
    model: EmbeddingModelName = "dinov2_small"
    pooling: Literal["cls", "mean", "cls_mean"] = "cls"
    device: str = "cpu"
    half: bool = False
    bg_mode: BgMode = "black"
    resize_mode: ResizeMode = "fill"
    img_size: int = 224
    multi_orientation: bool = False
    queue_max: int = 50
    inference_timeout_s: float = 10.0


class ShapeFilterConfig(BaseModel):
    area_tol: float = 0.25
    aspect_tol: float = 0.15
    hu_max_dist: float = 0.5


class DedupConfig(BaseModel):
    # PROVISIONAL thresholds — must be calibrated with real scanner crops
    # (tools/calibrate_threshold.py) before production use.
    t_high: float = 0.92
    t_low: float = 0.80
    scope: DedupScope = "batch"
    top_k: int = 5
    shape_filter: ShapeFilterConfig = Field(default_factory=ShapeFilterConfig)
    store: StoreBackend = "pgvector"


class HnswConfig(BaseModel):
    m: int = 16
    ef_construction: int = 64


class DbConfig(BaseModel):
    dsn_env: str = "CV_DATABASE_URL"
    hnsw: HnswConfig = Field(default_factory=HnswConfig)


class CaptureConfig(BaseModel):
    source_kind: CaptureSourceKind = "synthetic"
    # device index for HDMI capture card (e.g. "0" for cv2.VideoCapture(0)),
    # or a video file path when source_kind=file.
    source: str = "0"
    width: int = 1920
    height: int = 1080
    fps: int = 20
    # per-POV source: "screen" (share dari browser) | "camera:<index>" | "synthetic"
    # (lapangan: tampak atas & samping masing-masing dari 1 kamera HDMI capture)
    top_source: str = "screen"
    side_source: str = "screen"
    # Minimum distance of the top bounding box from the incoming frame edge.
    top_capture_left_margin: float = Field(default=0.10, ge=0, lt=0.5, allow_inf_nan=False)
    # Side capture time minus top capture time, in seconds; calibrate per installation.
    pairing_side_delay_s: float = Field(default=0.0, allow_inf_nan=False)
    pairing_max_skew_s: float = Field(default=0.5, gt=0, allow_inf_nan=False)


class StripConfigModel(BaseModel):
    # ROI of the X-ray strip inside the captured frame (pixels). Defaults tuned
    # on the HiTraX sample (640x360): strip area y<308, x in [2, 638); the
    # bottom UI bar (HiTraX / clock / thumbnails) is excluded.
    roi_x: int = 2
    roi_y: int = 0
    roi_w: int = 636  # 0 => frame width - roi_x
    roi_h: int = 308  # 0 => frame height - roi_y
    # column-profile segmentation. Background of the HiTraX screen is ~222
    # gray, so "occupied" means darker than 200 (NOT white-paged 235).
    # 0 => AUTO: background estimated per frame (median + MAD margin) — objects
    # may be darker OR brighter than the background (screen-share videos).
    white_thr: int = 200
    min_gap: int = 6
    min_w: int = 25
    left_margin: int = 8
    min_clear_gap: int = 4
    overlap: float = 0.5
    # phase-correlation guards
    max_dx: float = 120.0
    min_response: float = 0.15
    # pita baris aktif: profiling hanya pada baris yang bergerak — chrome
    # statis (bar UI pemutar video / HiTraX / bodi mesin) tereksklusi otomatis.
    auto_band: bool = False
    motion_thr: int = 15
    band_min_rows: int = 16
    band_window: int = 60
    band_min_ratio: float = 0.1
    # contour crop inside each segment: foreground = gray < crop_thr
    # 0 => AUTO (Otsu, polarity dari warna border patch)
    crop_thr: int = 200
    min_crop_side_px: int = 32


PipelineMode = Literal["strip", "track"]


class TrackRoiConfig(BaseModel):
    top_start: float = Field(default=0.03, ge=0, le=1, allow_inf_nan=False)
    top_end: float = Field(default=0.86, ge=0, le=1, allow_inf_nan=False)
    side_start: float = Field(default=0.25, ge=0, le=1, allow_inf_nan=False)
    side_end: float = Field(default=0.88, ge=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_bounds(self):
        if self.top_start >= self.top_end or self.side_start >= self.side_end:
            raise ValueError("track ROI start must be less than end")
        return self


class DetectorConfig(BaseModel):
    backend: DetectorBackend = "motion"
    merge_diagnostics: bool = False
    reference_top: Path | None = None
    reference_side: Path | None = None
    side_reference_merge: bool = False
    top_reference_merge: bool = False
    reference_weak_delta: int = Field(default=6, ge=1, le=254)
    reference_strong_delta: int = Field(default=18, ge=2, le=255)

    @model_validator(mode="after")
    def validate_reference_deltas(self):
        if self.reference_weak_delta >= self.reference_strong_delta:
            raise ValueError("reference weak delta must be less than strong delta")
        return self

    # yolo backend — YOLO26-seg (terbaru) + ByteTrack. Untuk produksi X-ray,
    # fine-tune model parcel lalu set weights + classes, mis:
    #   CV_DETECTOR__WEIGHTS=parcel_yolo12s.pt  CV_DETECTOR__CLASSES=parcel
    weights: str = "yolo26n-seg.pt"
    conf: float = 0.3
    iou: float = 0.5
    # filter kelas: "all" (class-agnostic) atau daftar dipisah koma, mis
    # "suitcase,backpack,handbag" (COCO) atau "parcel" (model custom).
    classes: str = "all"
    # track stabil seberapa lama sebelum di-capture (frame)
    min_track_hits: int = 5
    # motion backend
    bg_history: int = 300
    min_area_px: int = 2500
    # tracker
    finalize_missed_frames: int = 12
    min_crop_side_px: int = 32
    # Optional exclusive bottom as a fraction of the detector input (track ROI).
    viewport_bottom: float | None = Field(default=None, gt=0, le=1)


class AwbConfig(BaseModel):
    # AWB numbers inserted here go into the waiting queue; pairing is FIFO by
    # created_at within the session batch.
    require_for_new: bool = False  # if True, NEW parcel without waiting AWB -> REVIEW


class PhotoSyncConfig(BaseModel):
    enabled: bool = False
    base_url: str = ""  # mis. https://example.com
    interval_s: float = 15.0



class XrayMachineConfig(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid", allow_inf_nan=False)

    flag_gambar_rpm: bool = True
    flag_rpm_alarm: bool = False
    kode_cara_angkut: int = Field(1, ge=0)
    entry_lane: str = Field("1", min_length=1, max_length=128)
    entry_speed: float = Field(12.5, ge=0)
    entry_id_image: str = Field("101", min_length=1, max_length=128)
    entry_sn_image: str = Field("SN-XRAY-001", min_length=1, max_length=128)
    gross_weight: float = Field(15000.5, ge=0)
    weight_xray: float = Field(14950.2, ge=0)
    entry_gate: str = Field("GATE-A1", min_length=1, max_length=128)
    entry_speed_view: str = Field("12.5 km/h", min_length=1, max_length=128)
    capture_direction: Literal["left_to_right", "right_to_left"] = "left_to_right"


class LiveMirrorConfig(BaseModel):
    mode: Literal["off", "publish", "monitor"] = "off"
    publish_url: str = ""
    bgd_token: SecretStr | None = None
    cas_token: SecretStr | None = None

    def token_for(self, warehouse: str) -> str:
        token = {"bgd": self.bgd_token, "cas": self.cas_token}.get(warehouse)
        return token.get_secret_value() if token else ""


class WhatsAppConfig(BaseModel):
    """Live X-ray notifications over WhatsApp (neonize); runs only in Live Monitor mode on PostgreSQL."""

    enabled: bool = False
    session_path: Path = Path("data/whatsapp-session.sqlite3")
    poll_seconds: float = Field(10, ge=2, le=300)
    # Startup grace while publishers reconnect; their first frames are not a "live started".
    warmup_seconds: float = Field(60, ge=0, le=900)
    # A machine counts as stopped (and may announce a new start) after this long without frames.
    offline_minutes: float = Field(5, ge=1, le=240)
    send_interval_seconds: float = Field(4, ge=1, le=60)
    # Undelivered notices older than this are dropped instead of arriving late.
    max_age_minutes: float = Field(30, ge=1, le=1440)
    public_url: str = ""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CV_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    live_mirror: LiveMirrorConfig = Field(default_factory=LiveMirrorConfig)
    whatsapp: WhatsAppConfig = Field(default_factory=WhatsAppConfig)

    database_url: str = "postgresql://ilhambintang@localhost:5432/object_cv"
    # only used when dedup.store=sqlite (dev/test fallback)
    sqlite_path: str = "data/cv.sqlite"
    host: str = "127.0.0.1"
    port: int = 8100
    # Shared operator token for WebSocket + review endpoints. None => open
    # access (dev only). Issue one per operator deployment in production.
    stream_token: str | None = None
    login_password: str | None = None
    jwt_secret: str | None = None
    mfa_secret: str | None = None
    bc_bgd_password: str | None = None
    bc_cas_password: str | None = None
    label_print_bgd_password: str | None = None
    label_print_cas_password: str | None = None
    turnstile_site_key: str | None = None
    turnstile_secret_key: str | None = None
    admin_email: str | None = None
    admin_password: str | None = None
    bootstrap_password: str | None = None
    fcm_enabled: bool = False
    fcm_project: str = "xray-cas-bgd"
    fcm_credentials_file: Path | None = None
    fcm_web_api_key: str = ""
    fcm_web_sender_id: str = ""
    fcm_web_app_id: str = ""
    fcm_web_vapid_key: str = ""
    photo_sync_enabled: bool = False
    photo_obs_endpoint: str = ""
    photo_obs_bucket: str = ""
    photo_obs_access_key: str = ""
    photo_obs_secret_key: str = ""
    photo_sync_url: str = ""
    photo_sync_outbox_path: Path = Path("data/photo-sync-outbox.sqlite3")
    photo_sync_bgd_token: str = ""
    photo_sync_cas_token: str = ""
    photo_sync_devices_json: str = ""
    # Physical camera indices must be explicitly assigned to one warehouse.
    warehouse_bgd_cameras: str = ""
    warehouse_cas_cameras: str = ""
    crop_dir: Path = Path("data/crops")
    photo_sync: PhotoSyncConfig = Field(default_factory=PhotoSyncConfig)
    embedding: EmbeddingConfig = Field(default_factory=EmbeddingConfig)
    dedup: DedupConfig = Field(default_factory=DedupConfig)
    db: DbConfig = Field(default_factory=DbConfig)
    capture: CaptureConfig = Field(default_factory=CaptureConfig)
    strip: StripConfigModel = Field(default_factory=StripConfigModel)
    pipeline_mode: PipelineMode = "strip"  # strip (default) | track (YOLO/ByteTrack alt.)
    track_roi: TrackRoiConfig = Field(default_factory=TrackRoiConfig)
    detector: DetectorConfig = Field(default_factory=DetectorConfig)
    awb: AwbConfig = Field(default_factory=AwbConfig)
    xray_machine_dir: Path = Path("data/xray-machine")
    xray_machine: XrayMachineConfig = Field(default_factory=XrayMachineConfig)


def load_settings() -> Settings:
    return Settings()
