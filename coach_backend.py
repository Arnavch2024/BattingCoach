import asyncio
import atexit
import base64
import collections
import json
import logging
import random
import threading
import time
import os
import urllib.error
import urllib.request
import uuid
import ipaddress
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse, urlencode

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Datadog APM & Tracing Initialization (Datadog Pro / GitHub Student Pack)
try:
    os.environ.setdefault("DD_SITE", "us5.datadoghq.com")
    os.environ.setdefault("DD_SERVICE", "batcoach-backend")
    os.environ.setdefault("DD_ENV", os.getenv("APP_ENV", "development"))
    os.environ.setdefault("DD_MAIN_PACKAGE", "coach_backend")
    os.environ.setdefault("DD_GIT_REPOSITORY_URL", "https://github.com/Arnavch2024/BattingCoach")
    import ddtrace.auto
    from ddtrace import tracer
    print(f"[Datadog APM] Auto-instrumentation active | Site: {os.environ.get('DD_SITE')} | Service: {os.environ.get('DD_SERVICE')}")
except Exception as _dd_err:
    try:
        from ddtrace import tracer
    except Exception:
        tracer = None

# Sentry Performance Tracing, Apdex & Crash Diagnostics (GitHub Student Pack)
SENTRY_DSN = os.getenv("SENTRY_DSN")
if SENTRY_DSN:
    try:
        import sentry_sdk
        from sentry_sdk.integrations.fastapi import FastApiIntegration
        from sentry_sdk.integrations.starlette import StarletteIntegration
        from sentry_sdk.integrations.logging import LoggingIntegration
        sentry_sdk.init(
            dsn=SENTRY_DSN,
            traces_sample_rate=1.0,  # 100% of transactions captured for Apdex calculation
            default_integrations=False,
            auto_enabling_integrations=False,
            integrations=[
                StarletteIntegration(transaction_style="endpoint"),
                FastApiIntegration(transaction_style="endpoint"),
                LoggingIntegration(),
            ],
            environment=os.getenv("DD_ENV", "development"),
        )
        print("[Sentry APM] Performance tracing & Apdex monitoring active.")
    except Exception as _sentry_err:
        print(f"[Sentry Notice]: {_sentry_err}")

import cv2
import mediapipe as mp
import numpy as np
import torch
import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request, Response, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from posthog import Posthog, identify_context, set_context_session
from posthog.integrations.asgi import PosthogASGIMiddleware
# Bypass huggingface-hub strict upper-bound check in transformers
import sys
import types
mock_deps = types.ModuleType("transformers.dependency_versions_check")
mock_deps.dep_version_check = lambda *args, **kwargs: None
mock_deps.require_version_core = lambda *args, **kwargs: None
mock_deps.require_version = lambda *args, **kwargs: None
sys.modules["transformers.dependency_versions_check"] = mock_deps

try:
    from transformers import VideoMAEForVideoClassification, VideoMAEImageProcessor
except Exception as e:
    print(f"[Warning] Failed to import transformers VideoMAE: {e}")
    VideoMAEForVideoClassification = None
    VideoMAEImageProcessor = None
from ultralytics import YOLO

# Hugging Face Spaces ZeroGPU Support
try:
    import spaces
    has_zero_gpu = True
    print("[ZeroGPU] Hugging Face Spaces ZeroGPU detected and enabled.")
except (ImportError, Exception):
    has_zero_gpu = False
    spaces = None

def gpu_inference_decorator(func):
    if has_zero_gpu and spaces is not None:
        return spaces.GPU(func)
    return func

# ──────────────────────────────────────────────────────────────────────────────
# System & Thread Limits
# ──────────────────────────────────────────────────────────────────────────────

torch.set_num_threads(2)
cv2.setNumThreads(2)

# ──────────────────────────────────────────────────────────────────────────────
# Configuration
# ──────────────────────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).parent
MODEL_DIR = (
    BASE_DIR
    / "cricket_shot_classifier-20260420T175634Z-3-001"
    / "cricket_shot_classifier"
    / "best_model"
)

CLASS_NAMES = [
    "cover", "defense", "flick", "hook", "late_cut",
    "lofted", "pull", "square_cut", "straight", "sweep",
]

import ws_guard
from biomechanics import (
    COACHING_TIPS,
    SwingTracker,
    calculate_3d_angle,
    extract_biometrics,
    get_coaching_feedback,
)

NUM_FRAMES = 16
IMAGE_SIZE = 224
INFER_EVERY = 24
TARGET_FPS = 24
FRAME_DURATION = 1.0 / TARGET_FPS

# ──────────────────────────────────────────────────────────────────────────────
# AI Model & Hardware Acceleration Setup
# ──────────────────────────────────────────────────────────────────────────────

device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
use_fp16 = torch.cuda.is_available()
print(f"[AI Pipeline] Device: {device} | Mixed Precision FP16: {use_fp16}")

label2id = {name: i for i, name in enumerate(CLASS_NAMES)}
id2label = {i: name for i, name in enumerate(CLASS_NAMES)}

HF_MODEL_ID = "Arnav2005/cricket-videomae-classifier"

if MODEL_DIR.exists() and any(MODEL_DIR.iterdir()):
    print(f"[AI Pipeline] Loading fine-tuned VideoMAE model from local path: {MODEL_DIR}")
    try:
        processor = VideoMAEImageProcessor.from_pretrained(str(MODEL_DIR))
        model = VideoMAEForVideoClassification.from_pretrained(str(MODEL_DIR))
    except Exception as load_err:
        print(f"[AI Pipeline] Local model loading notice: {load_err}, loading from HuggingFace Hub: {HF_MODEL_ID}...")
        processor = VideoMAEImageProcessor.from_pretrained(HF_MODEL_ID)
        model = VideoMAEForVideoClassification.from_pretrained(HF_MODEL_ID)
else:
    print(f"[AI Pipeline] Cloud container mode: Loading fine-tuned VideoMAE model from HuggingFace Hub ({HF_MODEL_ID})...")
    processor = VideoMAEImageProcessor.from_pretrained(HF_MODEL_ID)
    model = VideoMAEForVideoClassification.from_pretrained(HF_MODEL_ID)

model.to(device).eval()

# MediaPipe Pose Engine
try:
    import mediapipe.python.solutions.pose as mp_pose
    import mediapipe.python.solutions.drawing_utils as mp_draw
except (ImportError, AttributeError):
    try:
        import mediapipe as mp
        mp_pose = mp.solutions.pose
        mp_draw = mp.solutions.drawing_utils
    except Exception as e:
        print(f"[MediaPipe] Warning: Unable to load solutions directly ({e})")
        mp_pose = None
        mp_draw = None

class PoseSession:
    """One MediaPipe Pose graph per WebSocket connection.

    The graph tracks the person from frame to frame, so a single shared instance mixed
    the landmarks of different users (and frame timestamps) as soon as two people were
    connected.  Calls are serialised by a lock so close() can never race a frame that is
    still being processed in a worker thread.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._engine = None
        if mp_pose:
            self._engine = mp_pose.Pose(
                static_image_mode=False,
                model_complexity=0,
                min_detection_confidence=0.6,
                min_tracking_confidence=0.6,
            )

    def process(self, rgb_frame):
        with self._lock:
            return self._engine.process(rgb_frame) if self._engine is not None else None

    def close(self):
        with self._lock:
            engine, self._engine = self._engine, None
        if engine is not None:
            try:
                engine.close()
            except Exception:
                pass

# YOLOv8-OBB Bat Orientation & Blade Angle Detector
_bat_model_lock = threading.Lock()  # one shared model: never predict from two threads at once
BAT_MODEL_DIR = BASE_DIR / "runs" / "obb" / "runs" / "bat_detection" / "train" / "weights" / "best.pt"
HF_BAT_MODEL_REPO = "Arnav2005/cricket-yolov8-bat-detection"

bat_model = None
try:
    if BAT_MODEL_DIR.exists():
        print(f"[Bat Detector] Loading local YOLOv8-OBB model from: {BAT_MODEL_DIR}")
        bat_model = YOLO(str(BAT_MODEL_DIR))
    else:
        try:
            from huggingface_hub import hf_hub_download
            print(f"[Bat Detector] Cloud mode: Downloading YOLOv8-OBB model from HF Hub ({HF_BAT_MODEL_REPO})...")
            bat_model_path = hf_hub_download(repo_id=HF_BAT_MODEL_REPO, filename="best.pt")
            bat_model = YOLO(bat_model_path)
        except Exception as hf_err:
            print(f"[Bat Detector] Warning: HuggingFace Hub download notice: {hf_err}")
    if bat_model:
        bat_model.to(device)
        print(f"[Bat Detector] YOLOv8-OBB bat model successfully loaded on {device}.")
except Exception as e:
    print(f"[Bat Detector] Warning: Could not initialize YOLOv8-OBB model ({e})")
    bat_model = None

def _request_ip(request: Request) -> str:
    """Real client address (the ingress proxy's address is not the user)."""
    return ws_guard.client_ip(request.headers, request.client.host if request.client else None)


def _fit_max_side(img: np.ndarray, max_side: int = 320) -> np.ndarray:
    """Downscale so the longer side is `max_side`, KEEPING the aspect ratio.

    Squashing every frame to a fixed 320x240 distorted portrait/phone video and made
    every angle and ratio computed from it wrong.
    """
    h, w = img.shape[:2]
    scale = max_side / float(max(h, w))
    if scale >= 1.0:
        return img
    return cv2.resize(img, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)


def extract_bat_telemetry(frame: np.ndarray, target_shot: str) -> Dict:
    """
    Extracts bat bounding polygon, blade angle, confidence, and stroke alignment using YOLOv8-OBB.
    """
    if bat_model is None:
        return {"detected": False}
    span = tracer.trace("ai.yolo.bat_obb", service="batcoach-backend", resource="YOLOv8-OBB") if tracer else None
    sentry_span = sentry_sdk.start_span(op="ai.yolo.bat_obb", description="YOLOv8-OBB bat blade tracking") if SENTRY_DSN else None
    try:
        h, w = frame.shape[:2]
        with _bat_model_lock:
            results = bat_model.predict(frame, imgsz=320, conf=0.25, verbose=False)
        if not results or len(results) == 0 or results[0].obb is None or len(results[0].obb) == 0:
            return {"detected": False}
        
        obb = results[0].obb
        confs = obb.conf.cpu().numpy()
        best_idx = int(np.argmax(confs))
        conf = float(confs[best_idx])
        
        # xywhr: [x_center, y_center, width, height, rotation_radians]
        xywhr = obb.xywhr[best_idx].cpu().numpy()
        x_c, y_c, bw, bh, rot_rad = xywhr
        rot_deg = float(np.degrees(rot_rad)) % 180.0
        
        # xyxyxyxy: 4 polygon corner points (4, 2)
        corners = obb.xyxyxyxy[best_idx].cpu().numpy()
        norm_corners = [[round(float(pt[0] / w), 4), round(float(pt[1] / h), 4)] for pt in corners]
        
        # Vertical shots vs Horizontal cross-bat shots
        is_vertical = (40.0 <= rot_deg <= 140.0)
        vertical_shots = ["cover", "straight", "defense", "lofted"]
        target_is_vertical = target_shot in vertical_shots
        alignment_match = (is_vertical == target_is_vertical)
        
        return {
            "detected": True,
            "confidence": round(conf, 3),
            "blade_angle": round(rot_deg, 1),
            "is_vertical": bool(is_vertical),
            "alignment_match": bool(alignment_match),
            "polygon": norm_corners,
            "center": [round(float(x_c / w), 4), round(float(y_c / h), 4)],
            "width": round(float(bw / w), 4),
            "height": round(float(bh / h), 4),
        }
    except Exception as e:
        print(f"[Bat Telemetry Error]: {e}")
        return {"detected": False}
    finally:
        if span:
            span.finish()
        if sentry_span:
            sentry_span.finish()


# ──────────────────────────────────────────────────────────────────────────────
# Threaded Camera Grabber
# ──────────────────────────────────────────────────────────────────────────────

class ThreadedCamera:
    """Efficient camera reader synced to webcam frame delivery."""
    def __init__(self, src=0):
        self.cap = cv2.VideoCapture(src, cv2.CAP_DSHOW if cv2.CAP_DSHOW else 0)
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        self.cap.set(cv2.CAP_PROP_FPS, 30)
        self.ret = False
        self.frame = None
        self.stopped = False
        self.lock = threading.Lock()
        
        self.ret, self.frame = self.cap.read()
        self.thread = threading.Thread(target=self._update, daemon=True)
        self.thread.start()

    def _update(self):
        while not self.stopped:
            if not self.cap.isOpened():
                break
            ret, frame = self.cap.read()
            if ret:
                with self.lock:
                    self.ret = ret
                    self.frame = frame
                time.sleep(0.015)  # Cap camera grab to ~35 FPS, eliminates 100% CPU core spinning
            else:
                time.sleep(0.02)

    def read(self) -> Tuple[bool, Optional[np.ndarray]]:
        with self.lock:
            if self.frame is not None:
                return self.ret, self.frame.copy()
            return self.ret, None

    def release(self):
        self.stopped = True
        if self.thread.is_alive():
            self.thread.join(timeout=0.5)
        self.cap.release()

# ──────────────────────────────────────────────────────────────────────────────
# 3D Biometrics & Kinematics engine is imported from biomechanics.py
# ──────────────────────────────────────────────────────────────────────────────

@gpu_inference_decorator
@torch.inference_mode()
def execute_model_inference(frames_rgb_list: List[np.ndarray]) -> Tuple[np.ndarray, float]:
    t0 = time.perf_counter()
    span = tracer.trace("ai.videomae.inference", service="batcoach-backend", resource="VideoMAEForVideoClassification") if tracer else None
    sentry_span = sentry_sdk.start_span(op="ai.inference", description="VideoMAE 16-frame classification") if SENTRY_DSN else None
    try:
        inputs = processor(frames_rgb_list, return_tensors="pt")
        pixel_values = inputs["pixel_values"].to(device)
        
        if use_fp16:
            with torch.autocast(device_type="cuda", dtype=torch.float16):
                outputs = model(pixel_values=pixel_values)
        else:
            outputs = model(pixel_values=pixel_values)
            
        probs = torch.softmax(outputs.logits, dim=-1)[0].cpu().numpy()
        inference_time_ms = (time.perf_counter() - t0) * 1000.0
        return probs, inference_time_ms
    finally:
        if span:
            span.finish()
        if sentry_span:
            sentry_span.finish()

# ──────────────────────────────────────────────────────────────────────────────
# get_coaching_feedback is imported from biomechanics.py
# ──────────────────────────────────────────────────────────────────────────────


# ──────────────────────────────────────────────────────────────────────────────
# Supabase PostgreSQL Database Integration
# ──────────────────────────────────────────────────────────────────────────────

import os
import psycopg2
from psycopg2 import pool
from pydantic import BaseModel

# Read strictly from environment variable (never hardcoded in source)
def _enforce_ssl_url(url: str) -> str:
    """Enforces TLS/SSL in-transit encryption for remote PostgreSQL connections."""
    if not url:
        return ""
    url = url.strip().strip("'\"").strip()
    if "sslmode=" not in url.lower() and "localhost" not in url.lower() and "127.0.0.1" not in url:
        sep = "&" if "?" in url else "?"
        return f"{url}{sep}sslmode=require"
    return url

DATABASE_URL = _enforce_ssl_url(os.getenv("DATABASE_URL", "") or os.getenv("SUPABASE_DB_URL", ""))

db_pool = None
if DATABASE_URL:
    try:
        db_pool = psycopg2.pool.SimpleConnectionPool(1, 10, DATABASE_URL)
        print("[Database] Supabase PostgreSQL connection pool initialized.")
    except Exception as e:
        print(f"[Database] Notice: DB pool init: {e}")

def get_db_conn():
    if db_pool:
        return db_pool.getconn()
    if DATABASE_URL:
        return psycopg2.connect(DATABASE_URL, connect_timeout=5)
    raise ValueError("DATABASE_URL environment variable is not set.")

def release_db_conn(conn):
    if db_pool and conn:
        try:
            db_pool.putconn(conn)
        except Exception:
            pass
    elif conn:
        try:
            conn.close()
        except Exception:
            pass

def init_db():
    if not DATABASE_URL:
        print("[Database] Notice: DATABASE_URL not provided, skipping database schema init.")
        return
    conn = None
    try:
        conn = get_db_conn()
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS athletes (
                id SERIAL PRIMARY KEY,
                email VARCHAR(255) UNIQUE NOT NULL,
                name VARCHAR(255) NOT NULL,
                stance VARCHAR(50) DEFAULT 'Right-Hand Batter',
                experience_level VARCHAR(50) DEFAULT 'Club Cricketer',
                created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS practice_sessions (
                id SERIAL PRIMARY KEY,
                athlete_email VARCHAR(255),
                session_duration_seconds INT DEFAULT 0,
                target_shot VARCHAR(100),
                total_reps INT DEFAULT 0,
                successful_reps INT DEFAULT 0,
                best_streak INT DEFAULT 0,
                avg_confidence FLOAT DEFAULT 0.0,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS stroke_telemetry_logs (
                id SERIAL PRIMARY KEY,
                session_id INT REFERENCES practice_sessions(id) ON DELETE CASCADE,
                athlete_email VARCHAR(255),
                shot_name VARCHAR(100),
                status VARCHAR(50),
                confidence FLOAT,
                elbow_angle FLOAT,
                knee_angle FLOAT,
                coach_feedback TEXT,
                recorded_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS training_schedules (
                id SERIAL PRIMARY KEY,
                schedule_id VARCHAR(100) UNIQUE NOT NULL,
                athlete_email VARCHAR(255),
                title VARCHAR(255) NOT NULL,
                shot_type VARCHAR(100),
                session_type VARCHAR(50) DEFAULT 'net_session',
                scheduled_date VARCHAR(50) NOT NULL,
                start_time VARCHAR(20) NOT NULL,
                duration_minutes INT DEFAULT 45,
                target_reps INT DEFAULT 30,
                location VARCHAR(255) DEFAULT 'Cricket Nets',
                notes TEXT,
                completed BOOLEAN DEFAULT FALSE,
                synced_to_google BOOLEAN DEFAULT FALSE,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
            );

            -- Covering index for the stroke_telemetry_logs.session_id foreign key
            -- so cascade deletes and session lookups stay efficient.
            CREATE INDEX IF NOT EXISTS idx_stroke_telemetry_logs_session_id
                ON stroke_telemetry_logs (session_id);

            -- Row Level Security: backend accesses the DB through a direct
            -- PostgreSQL connection (table owner role), so enabling RLS blocks
            -- PostgREST/anon access to these public tables without policies.
            ALTER TABLE athletes ENABLE ROW LEVEL SECURITY;
            ALTER TABLE practice_sessions ENABLE ROW LEVEL SECURITY;
            ALTER TABLE stroke_telemetry_logs ENABLE ROW LEVEL SECURITY;
            ALTER TABLE training_schedules ENABLE ROW LEVEL SECURITY;
        """)
        conn.commit()
        cur.close()
        print("[Database] Schema verified in Supabase.")
    except Exception as e:
        print(f"[Database] Init schema error: {e}")
    finally:
        release_db_conn(conn)

# Run schema init on startup
init_db()

class AthleteSyncRequest(BaseModel):
    email: str
    name: str
    stance: Optional[str] = "Right-Hand Batter"
    experience_level: Optional[str] = "Club Cricketer"

class ScheduleSyncRequest(BaseModel):
    id: str
    title: str
    shotId: Optional[str] = "cover"
    shotName: Optional[str] = "Cover Drive"
    sessionType: Optional[str] = "net_session"
    date: str
    startTime: str
    durationMinutes: Optional[int] = 45
    targetReps: Optional[int] = 30
    location: Optional[str] = "Cricket Nets"
    notes: Optional[str] = ""
    completed: Optional[bool] = False
    syncedToGoogle: Optional[bool] = False
    athlete_email: Optional[str] = None

class StrokeLogItem(BaseModel):
    shot_name: str
    status: str
    confidence: float
    elbow_angle: Optional[float] = 0.0
    knee_angle: Optional[float] = 0.0
    coach_feedback: Optional[str] = ""

class PracticeSessionSaveRequest(BaseModel):
    athlete_email: str
    session_duration_seconds: int
    target_shot: str
    total_reps: int
    successful_reps: int
    best_streak: int
    avg_confidence: float
    strokes: Optional[List[StrokeLogItem]] = []

def _normalize_origin(origin: str) -> str:
    return origin.strip().rstrip("/")

def _is_local_network_origin(origin: str) -> bool:
    try:
        parsed = urlparse(origin)
        if parsed.scheme not in ("http", "https"):
            return False
        hostname = (parsed.hostname or "").strip().lower()
        if hostname in ("localhost", "127.0.0.1"):
            return True
        ip = ipaddress.ip_address(hostname)
        return ip.is_private
    except Exception:
        return False

def _is_allowed_origin(origin: str) -> bool:
    if not origin:
        return True
    normalized = _normalize_origin(origin)
    if "*" in ALLOWED_ORIGINS:
        return True
    if normalized in {_normalize_origin(o) for o in ALLOWED_ORIGINS}:
        return True
    return _is_local_network_origin(normalized)

def _normalize_email(email: str) -> str:
    return (email or "").strip().lower()

def _validate_email_or_422(email: str, field_name: str = "email") -> str:
    normalized = _normalize_email(email)
    if not normalized or " " in normalized:
        raise HTTPException(status_code=422, detail=f"Invalid {field_name}.")
    local_part, sep, domain_part = normalized.partition("@")
    if sep != "@" or not local_part or not domain_part:
        raise HTTPException(status_code=422, detail=f"Invalid {field_name}.")
    if "." not in domain_part or domain_part.startswith(".") or domain_part.endswith("."):
        raise HTTPException(status_code=422, detail=f"Invalid {field_name}.")
    return normalized

def _enforce_email_scope_or_raise(request_email: str, scope_header_email: Optional[str], field_name: str = "email") -> str:
    scoped = _validate_email_or_422(scope_header_email or "", "X-Athlete-Email header")
    requested = _validate_email_or_422(request_email, field_name)
    if requested != scoped:
        raise HTTPException(status_code=403, detail="Email scope mismatch.")
    return requested

# ──────────────────────────────────────────────────────────────────────────────
# Athlete Authentication: Google ID token -> signed session token
# ──────────────────────────────────────────────────────────────────────────────

import secrets as _secrets
from fastapi import Depends
from auth import create_session_token, verify_session_token

GOOGLE_CLIENT_ID = (os.getenv("GOOGLE_CLIENT_ID") or os.getenv("NEXT_PUBLIC_GOOGLE_CLIENT_ID") or "").strip()
SESSION_SECRET = os.getenv("SESSION_SECRET", "").strip()
if not SESSION_SECRET:
    SESSION_SECRET = _secrets.token_hex(32)
    print("[Auth] WARNING: SESSION_SECRET not set - using an ephemeral secret; all sessions reset on restart.")
# Legacy dev-only mode: trust the X-Athlete-Email header. NEVER enable in production.
ALLOW_INSECURE_EMAIL_AUTH = os.getenv("ALLOW_INSECURE_EMAIL_AUTH", "").strip() == "1"
if ALLOW_INSECURE_EMAIL_AUTH:
    print("[Auth] WARNING: ALLOW_INSECURE_EMAIL_AUTH=1 - X-Athlete-Email is trusted without verification.")

_VALID_STANCES = ("Right-Hand Batter", "Left-Hand Batter")

# PostHog distinct id = athletes.id. Session tokens only carry the email, so map it once.
_athlete_ids: Dict[str, str] = {}

def _lookup_athlete_id(email: str) -> Optional[str]:
    conn = None
    try:
        conn = get_db_conn()
        cur = conn.cursor()
        cur.execute("SELECT id FROM athletes WHERE email = %s;", (email,))
        row = cur.fetchone()
        cur.close()
        return str(row[0]) if row else None
    except Exception as e:
        print(f"[PostHog] Athlete id lookup failed: {type(e).__name__}")
        return None
    finally:
        release_db_conn(conn)

async def _identify_athlete(email: str) -> None:
    """Attributes everything captured during this request, errors included, to the athlete."""
    if posthog_client is None or not DATABASE_URL:
        return
    email = _normalize_email(email)
    athlete_id = _athlete_ids.get(email) or await asyncio.to_thread(_lookup_athlete_id, email)
    if athlete_id:
        _athlete_ids[email] = athlete_id
        identify_context(athlete_id)

def _set_athlete_person(athlete_id: str, properties: Dict) -> None:
    """For routes that create the athlete row, where the identity is only known mid-request."""
    if posthog_client is not None:
        identify_context(athlete_id)
        posthog_client.set(distinct_id=athlete_id, properties=properties)

async def get_authenticated_email(
    authorization: Optional[str] = Header(default=None),
    x_athlete_email: Optional[str] = Header(default=None, alias="X-Athlete-Email"),
) -> str:
    """Resolves the caller's identity from a verified session token."""
    if authorization and authorization.startswith("Bearer "):
        email = verify_session_token(authorization[7:], SESSION_SECRET)
        if email:
            await _identify_athlete(email)
            return email
        raise HTTPException(status_code=401, detail="Invalid or expired session. Please sign in again.")
    if ALLOW_INSECURE_EMAIL_AUTH and x_athlete_email:
        await _identify_athlete(x_athlete_email)
        return x_athlete_email
    raise HTTPException(status_code=401, detail="Authentication required.")

# ──────────────────────────────────────────────────────────────────────────────
# Security: Strict CORS Whitelisting, Rate Limiting & HTTP Security Headers
# ──────────────────────────────────────────────────────────────────────────────

DEFAULT_ALLOWED_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:8888",
    "http://127.0.0.1:8888",
]
env_origins = os.getenv("ALLOWED_ORIGINS", "")
if env_origins:
    ALLOWED_ORIGINS = [orig.strip() for orig in env_origins.split(",") if orig.strip()]
else:
    ALLOWED_ORIGINS = DEFAULT_ALLOWED_ORIGINS

# PostHog product analytics & error tracking. posthog_client is None when unconfigured.
POSTHOG_PROJECT_TOKEN = os.getenv("POSTHOG_PROJECT_TOKEN", "").strip()
posthog_client: Optional[Posthog] = None
if POSTHOG_PROJECT_TOKEN:
    posthog_client = Posthog(
        POSTHOG_PROJECT_TOKEN,
        host=os.getenv("POSTHOG_HOST") or None,
        enable_exception_autocapture=True,
    )
    atexit.register(posthog_client.shutdown)
elif os.getenv("DD_ENV", "development") != "production":
    print(
        "[PostHog] Warning: POSTHOG_PROJECT_TOKEN variable required by PostHog is missing or un-configured, "
        "this causes events to be silently missed. This error stops appearing once POSTHOG_PROJECT_TOKEN is configured"
    )

# PostHog Logs: only records sent through posthog_logger are exported. It does not
# propagate, so the app's existing output and root handlers are unaffected.
posthog_logger = logging.getLogger("batcoach.posthog")
posthog_logger.setLevel(logging.INFO)
posthog_logger.propagate = False
posthog_logger.addHandler(logging.NullHandler())

def _setup_posthog_logs() -> None:
    host = os.getenv("POSTHOG_HOST", "").strip().rstrip("/")
    if not POSTHOG_PROJECT_TOKEN or not host:
        if os.getenv("DD_ENV", "development") != "production":
            missing = "POSTHOG_HOST" if POSTHOG_PROJECT_TOKEN else "POSTHOG_PROJECT_TOKEN"
            print(
                f"[PostHog Logs] Warning: {missing} variable required by PostHog is missing or un-configured, "
                f"this causes events to be silently missed. This error stops appearing once {missing} is configured"
            )
        return
    try:
        from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
        from opentelemetry.instrumentation.logging.handler import LoggingHandler
        from opentelemetry.sdk.logs import LoggerProvider
        from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
        from opentelemetry.sdk.resources import Resource

        # The provider flushes itself at interpreter exit.
        provider = LoggerProvider(resource=Resource.create({"service.name": "batcoach-backend"}))
        provider.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter(
            endpoint=f"{host}/i/v1/logs",
            headers={"Authorization": f"Bearer {POSTHOG_PROJECT_TOKEN}"},
            timeout=3,
        )))
        posthog_logger.addHandler(LoggingHandler(logger_provider=provider))
    except Exception as e:
        print(f"[PostHog Logs] Log export disabled: {type(e).__name__}")

_setup_posthog_logs()

@asynccontextmanager
async def lifespan(app: FastAPI):
    posthog_logger.info("Backend started", extra={
        "device": str(device),
        "bat_detector_loaded": bat_model is not None,
        "database_configured": bool(DATABASE_URL),
    })
    yield
    if posthog_client is not None:
        try:
            await asyncio.to_thread(posthog_client.flush, timeout_seconds=2)
        except Exception as e:
            print(f"[PostHog] Flush on shutdown failed: {type(e).__name__}")

app = FastAPI(title="BatCoach AI Pro Backend", version="2.0.0", lifespan=lifespan)

# Request context + unhandled exception capture for every HTTP/WebSocket request
if posthog_client is not None:
    app.add_middleware(PosthogASGIMiddleware, client=posthog_client)

class GoogleAuthRequest(BaseModel):
    credential: str
    stance: Optional[str] = "Right-Hand Batter"

@app.post("/api/auth/google")
async def auth_google(req: GoogleAuthRequest):
    """Verifies a Google ID token server-side and issues a session token."""
    if not GOOGLE_CLIENT_ID:
        raise HTTPException(status_code=503, detail="Google sign-in is not configured on the server.")
    try:
        from google.oauth2 import id_token
        from google.auth.transport import requests as g_requests
        info = await asyncio.to_thread(
            id_token.verify_oauth2_token, req.credential, g_requests.Request(), GOOGLE_CLIENT_ID
        )
    except Exception as e:
        print(f"[Auth] Google token rejected: {type(e).__name__}")
        raise HTTPException(status_code=401, detail="Invalid Google credential.")
    if not info.get("email_verified"):
        raise HTTPException(status_code=401, detail="Google account email is not verified.")

    email = _normalize_email(info.get("email", ""))
    name = (info.get("name") or info.get("given_name") or email.split("@")[0])[:255]
    stance = req.stance if req.stance in _VALID_STANCES else _VALID_STANCES[0]

    def _db_op():
        conn = get_db_conn()
        try:
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO athletes (email, name, stance)
                VALUES (%s, %s, %s)
                ON CONFLICT (email) DO UPDATE SET name = EXCLUDED.name, stance = EXCLUDED.stance
                RETURNING id, (xmax = 0);
            """, (email, name, stance))
            row = cur.fetchone()
            conn.commit()
            cur.close()
            return str(row[0]), bool(row[1])  # xmax = 0 only for a newly inserted row
        except Exception:
            conn.rollback()
            raise
        finally:
            release_db_conn(conn)

    athlete_id = None
    is_new_athlete = False
    if DATABASE_URL:
        try:
            athlete_id, is_new_athlete = await asyncio.to_thread(_db_op)
        except Exception as e:
            print(f"[Auth] Athlete upsert failed (login continues): {e}")
            # warning, not error: Sentry's logging integration turns error records into events
            posthog_logger.warning("Athlete upsert failed at sign-in", extra={"error_type": type(e).__name__})

    if athlete_id:
        _set_athlete_person(athlete_id, {"email": email, "name": name, "stance": stance})
        if posthog_client:
            posthog_client.capture("athlete_signed_in", properties={
                "method": "google",
                "stance": stance,
                "is_new_athlete": is_new_athlete,
            })

    return {
        "success": True,
        "token": create_session_token(email, SESSION_SECRET),
        "athlete": {"id": athlete_id, "email": email, "name": name, "avatar": info.get("picture"), "stance": stance},
    }

# 1. Strict CORS Whitelisting (RFC Compliant with allow_credentials=True)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# 2. HTTP Security Defense Headers
class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        return response

app.add_middleware(SecurityHeadersMiddleware)

# 3. In-Memory Sliding-Window Rate Limiter
class RateLimiterMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, max_requests: int = 150, window_seconds: int = 60):
        super().__init__(app)
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.requests = collections.defaultdict(list)
        self.lock = asyncio.Lock()

    async def dispatch(self, request: Request, call_next):
        # Exclude real-time WebSocket frames and static health checks from rate limiter
        if request.url.path in ("/health", "/ws"):
            return await call_next(request)

        client_ip = _request_ip(request)
        now = time.time()

        async with self.lock:
            timestamps = self.requests[client_ip]
            cutoff = now - self.window_seconds
            if len(self.requests) > 2000:
                for ip in [k for k, v in self.requests.items() if not v or v[-1] <= cutoff]:
                    del self.requests[ip]
                timestamps = self.requests[client_ip]
            self.requests[client_ip] = [t for t in timestamps if t > cutoff]

            if len(self.requests[client_ip]) >= self.max_requests:
                retry_after = int(self.window_seconds - (now - self.requests[client_ip][0]))
                return JSONResponse(
                    status_code=429,
                    content={"error": "Too Many Requests", "message": "API rate limit reached. Please wait before retrying."},
                    headers={
                        "Retry-After": str(max(1, retry_after)),
                        "X-RateLimit-Limit": str(self.max_requests),
                        "X-RateLimit-Remaining": "0",
                    }
                )

            self.requests[client_ip].append(now)
            remaining = self.max_requests - len(self.requests[client_ip])

        response: Response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(self.max_requests)
        response.headers["X-RateLimit-Remaining"] = str(max(0, remaining))
        return response

app.add_middleware(RateLimiterMiddleware, max_requests=150, window_seconds=60)

@app.get("/health")
async def health():
    db_ok = False
    try:
        conn = get_db_conn()
        cur = conn.cursor()
        cur.execute("SELECT 1;")
        cur.close()
        release_db_conn(conn)
        db_ok = True
    except Exception:
        db_ok = False

    return {
        "status": "online",
        "device": str(device),
        "cuda_available": torch.cuda.is_available(),
        "fp16": use_fp16,
        "database": "connected" if db_ok else "disconnected",
    }

@app.post("/api/athlete/sync")
async def sync_athlete(req: AthleteSyncRequest, x_athlete_email: str = Depends(get_authenticated_email)):
    req.email = _enforce_email_scope_or_raise(req.email, x_athlete_email, "athlete email")
    def _db_op():
        conn = get_db_conn()
        try:
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO athletes (email, name, stance, experience_level)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (email) 
                DO UPDATE SET 
                    name = EXCLUDED.name,
                    stance = EXCLUDED.stance,
                    experience_level = EXCLUDED.experience_level
                RETURNING id, email, name, stance, experience_level, created_at;
            """, (req.email, req.name, req.stance, req.experience_level))
            row = cur.fetchone()
            conn.commit()
            cur.close()
            return {
                "id": row[0],
                "email": row[1],
                "name": row[2],
                "stance": row[3],
                "experience_level": row[4],
                "created_at": str(row[5])
            }
        finally:
            release_db_conn(conn)

    try:
        result = await asyncio.to_thread(_db_op)
        _set_athlete_person(str(result["id"]), {
            "email": result["email"],
            "name": result["name"],
            "stance": result["stance"],
            "experience_level": result["experience_level"],
        })
        return {"success": True, "athlete": result}
    except Exception as e:
        print(f"[API Error] /api/athlete failed: {e}")
        return {"success": False, "error": "Unable to save or fetch athlete profile."}

@app.post("/api/sessions/save")
async def save_session(req: PracticeSessionSaveRequest, x_athlete_email: str = Depends(get_authenticated_email)):
    req.athlete_email = _enforce_email_scope_or_raise(req.athlete_email, x_athlete_email, "athlete_email")
    def _db_op():
        conn = get_db_conn()
        try:
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO practice_sessions 
                    (athlete_email, session_duration_seconds, target_shot, total_reps, successful_reps, best_streak, avg_confidence)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id;
            """, (
                req.athlete_email,
                req.session_duration_seconds,
                req.target_shot,
                req.total_reps,
                req.successful_reps,
                req.best_streak,
                req.avg_confidence
            ))
            session_id = cur.fetchone()[0]

            if req.strokes:
                for stroke in req.strokes:
                    cur.execute("""
                        INSERT INTO stroke_telemetry_logs
                            (session_id, athlete_email, shot_name, status, confidence, elbow_angle, knee_angle, coach_feedback)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s);
                    """, (
                        session_id,
                        req.athlete_email,
                        stroke.shot_name,
                        stroke.status,
                        stroke.confidence,
                        stroke.elbow_angle,
                        stroke.knee_angle,
                        stroke.coach_feedback
                    ))

            conn.commit()
            cur.close()
            return session_id
        finally:
            release_db_conn(conn)

    try:
        session_id = await asyncio.to_thread(_db_op)
        return {"success": True, "session_id": session_id}
    except Exception as e:
        print(f"[API Error] /api/sessions/save failed: {e}")
        return {"success": False, "error": "Unable to save practice session."}

@app.get("/api/sessions/history")
async def get_session_history(email: str, x_athlete_email: str = Depends(get_authenticated_email)):
    email = _enforce_email_scope_or_raise(email, x_athlete_email, "email")
    def _db_op():
        conn = get_db_conn()
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT id, session_duration_seconds, target_shot, total_reps, successful_reps, best_streak, avg_confidence, created_at
                FROM practice_sessions
                WHERE athlete_email = %s
                ORDER BY created_at DESC
                LIMIT 20;
            """, (email,))
            rows = cur.fetchall()
            cur.close()
            return [
                {
                    "id": r[0],
                    "duration_seconds": r[1],
                    "target_shot": r[2],
                    "total_reps": r[3],
                    "successful_reps": r[4],
                    "best_streak": r[5],
                    "avg_confidence": round(r[6] or 0.0, 2),
                    "created_at": str(r[7]),
                }
                for r in rows
            ]
        finally:
            release_db_conn(conn)

    try:
        sessions = await asyncio.to_thread(_db_op)
        return {"success": True, "sessions": sessions}
    except Exception as e:
        print(f"[API Error] /api/sessions/history failed: {e}")
        return {"success": False, "error": "Unable to load session history.", "sessions": []}

@app.get("/api/stats")
async def get_stats(email: str, x_athlete_email: str = Depends(get_authenticated_email)):
    email = _enforce_email_scope_or_raise(email, x_athlete_email, "email")
    def _db_op():
        conn = get_db_conn()
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT 
                    COALESCE(SUM(total_reps), 0),
                    COALESCE(SUM(successful_reps), 0),
                    COALESCE(MAX(best_streak), 0),
                    COALESCE(AVG(avg_confidence), 0.0),
                    COALESCE(SUM(session_duration_seconds), 0)
                FROM practice_sessions
                WHERE athlete_email = %s;
            """, (email,))
            row = cur.fetchone()
            cur.close()
            return {
                "total_reps": int(row[0]),
                "successful_reps": int(row[1]),
                "best_streak": int(row[2]),
                "avg_confidence": round(float(row[3]), 2),
                "total_practice_time_seconds": int(row[4]),
            }
        finally:
            release_db_conn(conn)

    try:
        stats = await asyncio.to_thread(_db_op)
        return {"success": True, "stats": stats}
    except Exception as e:
        print(f"[API Error] /api/stats failed: {e}")
        return {"success": False, "error": "Unable to load player statistics."}

@app.post("/api/schedule/sync")
async def sync_schedule(req: ScheduleSyncRequest, x_athlete_email: str = Depends(get_authenticated_email)):
    if req.athlete_email is None:
        raise HTTPException(status_code=422, detail="athlete_email is required.")
    req.athlete_email = _enforce_email_scope_or_raise(req.athlete_email, x_athlete_email, "athlete_email")
    def _db_op():
        conn = get_db_conn()
        try:
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO training_schedules
                    (schedule_id, athlete_email, title, shot_type, session_type, scheduled_date, start_time, duration_minutes, target_reps, location, notes, completed, synced_to_google)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (schedule_id)
                DO UPDATE SET
                    title = EXCLUDED.title,
                    shot_type = EXCLUDED.shot_type,
                    session_type = EXCLUDED.session_type,
                    scheduled_date = EXCLUDED.scheduled_date,
                    start_time = EXCLUDED.start_time,
                    duration_minutes = EXCLUDED.duration_minutes,
                    target_reps = EXCLUDED.target_reps,
                    location = EXCLUDED.location,
                    notes = EXCLUDED.notes,
                    completed = EXCLUDED.completed,
                    synced_to_google = EXCLUDED.synced_to_google
                RETURNING id;
            """, (
                req.id, req.athlete_email, req.title, req.shotName or req.shotId,
                req.sessionType, req.date, req.startTime, req.durationMinutes,
                req.targetReps, req.location, req.notes, req.completed, req.syncedToGoogle
            ))
            sched_id = cur.fetchone()[0]
            conn.commit()
            cur.close()
            return sched_id
        finally:
            release_db_conn(conn)
    try:
        res_id = await asyncio.to_thread(_db_op)
        return {"success": True, "schedule_id": res_id}
    except Exception as e:
        print(f"[API Error] /api/schedule/sync failed: {e}")
        return {"success": False, "error": "Unable to sync training schedule."}

@app.get("/api/schedule/list")
async def list_schedule(email: str, x_athlete_email: str = Depends(get_authenticated_email)):
    email = _enforce_email_scope_or_raise(email, x_athlete_email, "email")
    def _db_op():
        conn = get_db_conn()
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT schedule_id, title, shot_type, session_type, scheduled_date, start_time, duration_minutes, target_reps, location, notes, completed, synced_to_google, created_at
                FROM training_schedules
                WHERE athlete_email = %s
                ORDER BY scheduled_date ASC, start_time ASC;
            """, (email,))
            rows = cur.fetchall()
            cur.close()
            return [
                {
                    "id": r[0],
                    "title": r[1],
                    "shotName": r[2],
                    "sessionType": r[3],
                    "date": r[4],
                    "startTime": r[5],
                    "durationMinutes": r[6],
                    "targetReps": r[7],
                    "location": r[8],
                    "notes": r[9],
                    "completed": r[10],
                    "syncedToGoogle": r[11],
                    "createdAt": str(r[12]),
                }
                for r in rows
            ]
        finally:
            release_db_conn(conn)
    try:
        items = await asyncio.to_thread(_db_op)
        return {"success": True, "schedules": items}
    except Exception as e:
        print(f"[API Error] /api/schedule/list failed: {e}")
        return {"success": False, "error": "Unable to load training schedule list.", "schedules": []}

@app.delete("/api/schedule/{schedule_id}")
async def delete_schedule(schedule_id: str, email: str, x_athlete_email: str = Depends(get_authenticated_email)):
    email = _enforce_email_scope_or_raise(email, x_athlete_email, "email")
    def _db_op():
        conn = get_db_conn()
        try:
            cur = conn.cursor()
            cur.execute("DELETE FROM training_schedules WHERE schedule_id = %s AND athlete_email = %s;", (schedule_id, email))
            conn.commit()
            cur.close()
            return True
        finally:
            release_db_conn(conn)
    try:
        await asyncio.to_thread(_db_op)
        return {"success": True}
    except Exception as e:
        print(f"[API Error] /api/schedule/delete failed: {e}")
        return {"success": False, "error": "Unable to delete schedule item."}

# ──────────────────────────────────────────────────────────────────────────────
# Admin Dashboard Security: Token Authentication & Brute-Force Protection
# ──────────────────────────────────────────────────────────────────────────────

import admin_auth
from admin_auth import AdminAuthError, AdminIdentity

# Admin console access (see admin_auth.py): a Google session whose verified email is in
# ADMIN_EMAILS, or the break-glass ADMIN_API_TOKEN. With neither set the console is locked.
ADMIN_API_TOKEN = os.getenv("ADMIN_API_TOKEN", "").strip()
ADMIN_EMAILS = admin_auth.parse_admin_emails(os.getenv("ADMIN_EMAILS"))
try:
    _admin_hours = float(os.getenv("ADMIN_SESSION_MAX_HOURS", "24"))
except ValueError:
    _admin_hours = 24.0
ADMIN_SESSION_MAX_AGE = (_admin_hours if _admin_hours > 0 else 24.0) * 3600
if not ADMIN_API_TOKEN and not ADMIN_EMAILS:
    print("[Admin Security] WARNING: neither ADMIN_EMAILS nor ADMIN_API_TOKEN is set - admin endpoints reject every request.")
else:
    print(f"[Admin Security] Admin access: google_admins={len(ADMIN_EMAILS)} access_key={'on' if ADMIN_API_TOKEN else 'off'}")

# Failed access-key attempts only (never missing credentials or non-admin Google users).
_admin_failures = admin_auth.FailureTracker()


def _admin_audit(event: str, **fields) -> None:
    """One JSON line per admin request/denial, so the container logs show who did what."""
    print("[Admin Audit] " + json.dumps({"event": event, **fields}, default=str))


def _admin_authenticate(request: Request, authorization: Optional[str]) -> AdminIdentity:
    ip = _request_ip(request)
    if not ADMIN_API_TOKEN and not ADMIN_EMAILS:
        raise HTTPException(status_code=503, detail="Admin access is not configured on the server.")
    try:
        identity = admin_auth.authenticate_admin(
            authorization,
            client_key=ip,
            session_secret=SESSION_SECRET,
            admin_emails=ADMIN_EMAILS,
            static_token=ADMIN_API_TOKEN,
            tracker=_admin_failures,
            max_session_age=ADMIN_SESSION_MAX_AGE,
        )
    except AdminAuthError as exc:
        _admin_audit("deny", status=exc.status, ip=ip, path=request.url.path, reason=exc.detail)
        headers = {"Retry-After": str(_admin_failures.retry_after(ip))} if exc.status == 429 else None
        raise HTTPException(status_code=exc.status, detail=exc.detail, headers=headers)
    _admin_audit("allow", method=identity.method, who=identity.who, ip=ip,
                 verb=request.method, path=request.url.path)
    return identity


async def require_admin(
    request: Request,
    response: Response,
    authorization: Optional[str] = Header(default=None),
) -> AdminIdentity:
    """FastAPI dependency that enforces admin authentication on protected endpoints."""
    response.headers["Cache-Control"] = "no-store"   # athlete emails / PII: never cache
    identity = _admin_authenticate(request, authorization)
    if identity.method == "google":
        await _identify_athlete(identity.who)
    return identity


@app.post("/api/admin/verify")
async def admin_verify_token(request: Request, authorization: Optional[str] = Header(default=None)):
    """Tells the console whether the presented credential grants admin access."""
    try:
        identity = _admin_authenticate(request, authorization)
    except HTTPException as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"success": False, "error": exc.detail},
            headers=exc.headers,
        )
    return {
        "success": True,
        "method": identity.method,
        "email": identity.who if identity.method == "google" else None,
    }


async def _admin_query(name: str, db_op):
    """Run a DB read for the console. A failure is a 503 - never a quiet 'success' with zeros."""
    try:
        return await asyncio.to_thread(db_op)
    except Exception as e:
        print(f"[Admin Error] {name} failed: {type(e).__name__}: {e}")
        raise HTTPException(status_code=503, detail=f"Unable to load {name}.")


# ──────────────────────────────────────────────────────────────────────────────
# Admin Dashboard Aggregation API Endpoints (Protected by Bearer Token)
# ──────────────────────────────────────────────────────────────────────────────

@app.get("/api/admin/overview")
async def admin_overview(_admin: AdminIdentity = Depends(require_admin)):
    """Global KPIs for the Head Coach cockpit: total athletes, sessions, reps, accuracy, avg confidence."""
    def _db_op():
        conn = get_db_conn()
        try:
            cur = conn.cursor()
            # Athlete count
            cur.execute("SELECT COUNT(*) FROM athletes;")
            athlete_count = cur.fetchone()[0] or 0

            # Session aggregates
            cur.execute("""
                SELECT
                    COUNT(*),
                    COALESCE(SUM(total_reps), 0),
                    COALESCE(SUM(successful_reps), 0),
                    COALESCE(MAX(best_streak), 0),
                    COALESCE(AVG(avg_confidence), 0.0),
                    COALESCE(SUM(session_duration_seconds), 0)
                FROM practice_sessions;
            """)
            row = cur.fetchone()
            total_sessions = int(row[0])
            total_reps = int(row[1])
            successful_reps = int(row[2])
            best_streak = int(row[3])
            avg_confidence = round(float(row[4]), 2)
            total_practice_seconds = int(row[5])
            accuracy = round((successful_reps / total_reps * 100), 1) if total_reps > 0 else 0.0

            cur.close()
            return {
                "athlete_count": athlete_count,
                "total_sessions": total_sessions,
                "total_reps": total_reps,
                "successful_reps": successful_reps,
                "accuracy": accuracy,
                "best_streak": best_streak,
                "avg_confidence": avg_confidence,
                "total_practice_hours": round(total_practice_seconds / 3600, 1),
            }
        finally:
            release_db_conn(conn)
    data = await _admin_query("overview", _db_op)
    return {"success": True, "overview": data}


@app.get("/api/admin/shot-distribution")
async def admin_shot_distribution(_admin: AdminIdentity = Depends(require_admin)):
    """Shot popularity matrix: how many sessions per target_shot, with accuracy."""
    def _db_op():
        conn = get_db_conn()
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT
                    target_shot,
                    COUNT(*) as session_count,
                    COALESCE(SUM(total_reps), 0) as total_reps,
                    COALESCE(SUM(successful_reps), 0) as successful_reps,
                    COALESCE(AVG(avg_confidence), 0.0) as avg_conf,
                    COALESCE(MAX(best_streak), 0) as max_streak
                FROM practice_sessions
                GROUP BY target_shot
                ORDER BY session_count DESC;
            """)
            rows = cur.fetchall()
            cur.close()
            return [
                {
                    "shot": r[0],
                    "sessions": int(r[1]),
                    "total_reps": int(r[2]),
                    "successful_reps": int(r[3]),
                    "accuracy": round((int(r[3]) / int(r[2]) * 100), 1) if int(r[2]) > 0 else 0.0,
                    "avg_confidence": round(float(r[4]), 2),
                    "max_streak": int(r[5]),
                }
                for r in rows
            ]
        finally:
            release_db_conn(conn)
    data = await _admin_query("shot distribution", _db_op)
    return {"success": True, "distribution": data}


@app.get("/api/admin/flaw-hotspots")
async def admin_flaw_hotspots(_admin: AdminIdentity = Depends(require_admin)):
    """Biomechanical flaw frequency from stroke_telemetry_logs where status != 'success'."""
    def _db_op():
        conn = get_db_conn()
        try:
            cur = conn.cursor()
            # Count errors by feedback/status
            cur.execute("""
                SELECT
                    coach_feedback,
                    status,
                    shot_name,
                    COUNT(*) as occurrence_count,
                    COALESCE(AVG(elbow_angle), 0.0) as avg_elbow,
                    COALESCE(AVG(knee_angle), 0.0) as avg_knee
                FROM stroke_telemetry_logs
                WHERE status != 'success' AND status IS NOT NULL AND coach_feedback IS NOT NULL AND coach_feedback != ''
                GROUP BY coach_feedback, status, shot_name
                ORDER BY occurrence_count DESC
                LIMIT 20;
            """)
            rows = cur.fetchall()
            cur.close()
            return [
                {
                    "feedback": r[0] or "Unknown",
                    "status": r[1],
                    "shot": r[2],
                    "count": int(r[3]),
                    "avg_elbow": round(float(r[4]), 1),
                    "avg_knee": round(float(r[5]), 1),
                }
                for r in rows
            ]
        finally:
            release_db_conn(conn)
    data = await _admin_query("flaw hotspots", _db_op)
    return {"success": True, "hotspots": data}


@app.get("/api/admin/athletes")
async def admin_athletes(
    limit: int = Query(500, ge=1, le=2000),
    _admin: AdminIdentity = Depends(require_admin),
):
    """Athlete roster (most active first, capped at `limit`) with aggregated practice stats."""
    def _db_op():
        conn = get_db_conn()
        try:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM athletes;")
            total = int(cur.fetchone()[0] or 0)
            cur.execute("""
                SELECT
                    a.id, a.email, a.name, a.stance, a.experience_level, a.created_at,
                    COALESCE(COUNT(ps.id), 0) as session_count,
                    COALESCE(SUM(ps.total_reps), 0) as total_reps,
                    COALESCE(SUM(ps.successful_reps), 0) as successful_reps,
                    COALESCE(MAX(ps.best_streak), 0) as best_streak,
                    COALESCE(AVG(ps.avg_confidence), 0.0) as avg_confidence,
                    COALESCE(SUM(ps.session_duration_seconds), 0) as total_time
                FROM athletes a
                LEFT JOIN practice_sessions ps ON a.email = ps.athlete_email
                GROUP BY a.id, a.email, a.name, a.stance, a.experience_level, a.created_at
                ORDER BY session_count DESC, a.id
                LIMIT %s;
            """, (limit,))
            rows = cur.fetchall()
            cur.close()
            return total, [
                {
                    "id": r[0],
                    "email": r[1],
                    "name": r[2],
                    "stance": r[3],
                    "experience": r[4],
                    "joined": str(r[5]),
                    "sessions": int(r[6]),
                    "total_reps": int(r[7]),
                    "successful_reps": int(r[8]),
                    "accuracy": round((int(r[8]) / int(r[7]) * 100), 1) if int(r[7]) > 0 else 0.0,
                    "best_streak": int(r[9]),
                    "avg_confidence": round(float(r[10]), 2),
                    "practice_hours": round(int(r[11]) / 3600, 1),
                }
                for r in rows
            ]
        finally:
            release_db_conn(conn)
    total, data = await _admin_query("athlete roster", _db_op)
    return {"success": True, "athletes": data, "total": total, "truncated": total > len(data)}


@app.get("/api/admin/sessions/recent")
async def admin_recent_sessions(_admin: AdminIdentity = Depends(require_admin)):
    """Most recent practice sessions across all athletes (for the session feed)."""
    def _db_op():
        conn = get_db_conn()
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT
                    ps.id, ps.athlete_email, ps.target_shot, ps.total_reps, ps.successful_reps,
                    ps.best_streak, ps.avg_confidence, ps.session_duration_seconds, ps.created_at,
                    COALESCE(a.name, ps.athlete_email) as athlete_name
                FROM practice_sessions ps
                LEFT JOIN athletes a ON ps.athlete_email = a.email
                ORDER BY ps.created_at DESC
                LIMIT 50;
            """)
            rows = cur.fetchall()
            cur.close()
            return [
                {
                    "id": r[0],
                    "email": r[1],
                    "shot": r[2],
                    "total_reps": int(r[3]),
                    "successful_reps": int(r[4]),
                    "accuracy": round((int(r[4]) / int(r[3]) * 100), 1) if int(r[3]) > 0 else 0.0,
                    "best_streak": int(r[5]),
                    "avg_confidence": round(float(r[6] or 0), 2),
                    "duration_seconds": int(r[7]),
                    "created_at": str(r[8]),
                    "athlete_name": r[9],
                }
                for r in rows
            ]
        finally:
            release_db_conn(conn)
    data = await _admin_query("recent sessions", _db_op)
    return {"success": True, "sessions": data}


@app.get("/api/admin/timeline")
async def admin_timeline(_admin: AdminIdentity = Depends(require_admin)):
    """Daily aggregated metrics for time-series charts (last 30 days)."""
    def _db_op():
        conn = get_db_conn()
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT
                    DATE(created_at) as day,
                    COUNT(*) as sessions,
                    COALESCE(SUM(total_reps), 0) as reps,
                    COALESCE(SUM(successful_reps), 0) as clean_reps,
                    COALESCE(AVG(avg_confidence), 0.0) as avg_conf
                FROM practice_sessions
                WHERE created_at >= CURRENT_DATE - INTERVAL '30 days'
                GROUP BY DATE(created_at)
                ORDER BY day ASC;
            """)
            rows = cur.fetchall()
            cur.close()
            return [
                {
                    "date": str(r[0]),
                    "sessions": int(r[1]),
                    "reps": int(r[2]),
                    "clean_reps": int(r[3]),
                    "accuracy": round((int(r[3]) / int(r[2]) * 100), 1) if int(r[2]) > 0 else 0.0,
                    "avg_confidence": round(float(r[4]), 2),
                }
                for r in rows
            ]
        finally:
            release_db_conn(conn)
    data = await _admin_query("timeline", _db_op)
    return {"success": True, "timeline": data}


def _monitoring_json(url: str, headers: dict) -> object:
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=8) as response:
        return json.loads(response.read().decode("utf-8"))


async def _monitoring_provider(name: str, url: str, headers: dict, items_key: str):
    try:
        payload = await asyncio.to_thread(_monitoring_json, url, headers)
        items = payload if isinstance(payload, list) else payload.get(items_key, []) if isinstance(payload, dict) else []
        return {"provider": name, "status": "connected", "items": items[:10]}
    except urllib.error.HTTPError as exc:
        return {"provider": name, "status": "error", "message": f"Provider returned HTTP {exc.code}.", "items": []}
    except Exception:
        return {"provider": name, "status": "error", "message": "Could not fetch data from provider.", "items": []}


MONITORING_TTL_SECONDS = float(os.getenv("ADMIN_MONITORING_TTL_SECONDS", "60") or 60)
_monitoring_cache = {"at": 0.0, "data": None}
_monitoring_lock = asyncio.Lock()


@app.get("/api/admin/observability")
async def admin_observability(_admin: AdminIdentity = Depends(require_admin)):
    """Recent monitoring data from server-only provider credentials, cached briefly.

    The dashboard polls; without the cache every open tab fanned out to Sentry, Datadog and
    PostHog each time and could exhaust their rate limits.
    """
    async with _monitoring_lock:
        if _monitoring_cache["data"] is not None and time.monotonic() - _monitoring_cache["at"] < MONITORING_TTL_SECONDS:
            return {"providers": _monitoring_cache["data"], "cached": True}
        providers = await _fetch_monitoring_providers()
        _monitoring_cache.update(at=time.monotonic(), data=providers)
    return {"providers": providers}


async def _fetch_monitoring_providers():
    jobs = []
    if os.getenv("SENTRY_AUTH_TOKEN") and os.getenv("SENTRY_ORG") and os.getenv("SENTRY_PROJECT"):
        url = f"https://sentry.io/api/0/projects/{os.getenv('SENTRY_ORG')}/{os.getenv('SENTRY_PROJECT')}/issues/?statsPeriod=24h&limit=10"
        jobs.append(_monitoring_provider("Sentry", url, {"Authorization": f"Bearer {os.getenv('SENTRY_AUTH_TOKEN')}"}, "issues"))
    else:
        jobs.append(asyncio.sleep(0, result={"provider": "Sentry", "status": "not_configured", "message": "Set SENTRY_AUTH_TOKEN, SENTRY_ORG, and SENTRY_PROJECT.", "items": []}))

    if os.getenv("DD_API_KEY"):
        from datetime import datetime, timedelta, timezone
        start = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        site = os.getenv("DD_SITE", "us5.datadoghq.com")
        url = f"https://api.{site}/api/v1/events?{urlencode({'start': start, 'sources': 'error'})}"
        jobs.append(_monitoring_provider("Datadog", url, {"DD-API-KEY": os.getenv("DD_API_KEY", "")}, "events"))
    else:
        jobs.append(asyncio.sleep(0, result={"provider": "Datadog", "status": "not_configured", "message": "Set DD_API_KEY to fetch recent events.", "items": []}))

    ph_host = os.getenv("POSTHOG_HOST", "https://us.i.posthog.com").rstrip("/")
    ph_key, ph_project = os.getenv("POSTHOG_PERSONAL_API_KEY"), os.getenv("POSTHOG_PROJECT_ID")
    if ph_key and ph_project:
        url = f"{ph_host}/api/projects/{ph_project}/events/?limit=10"
        jobs.append(_monitoring_provider("PostHog", url, {"Authorization": f"Bearer {ph_key}"}, "results"))
    else:
        jobs.append(asyncio.sleep(0, result={"provider": "PostHog", "status": "not_configured", "message": "Set POSTHOG_PERSONAL_API_KEY and POSTHOG_PROJECT_ID to fetch recent events.", "items": []}))
    return list(await asyncio.gather(*jobs))


ws_limiter = ws_guard.ConnectionLimiter()


async def _ws_close(websocket: WebSocket, code: int, reason: str) -> None:
    try:
        await websocket.close(code=code, reason=reason)
    except Exception:
        pass  # peer already gone


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    # Cross-Site WebSocket Hijacking (CSWSH) Origin Validation
    origin = websocket.headers.get("origin", "")
    if origin and not _is_allowed_origin(origin):
        print(f"[WebSocket Security] Blocked connection from unauthorized origin: {origin}")
        await websocket.close(code=1008)
        return

    client_ip = ws_guard.client_ip(websocket.headers, websocket.client.host if websocket.client else None)

    await websocket.accept()
    # Capacity limits. Accept first so the browser receives a real close code/reason
    # (a refusal before accept is an opaque HTTP 403).
    refusal = ws_limiter.acquire(client_ip)
    if refusal:
        print(f"[WebSocket] Refused {client_ip}: {refusal} ({ws_limiter.active} active)")
        posthog_logger.warning("Practice connection refused", extra={
            "reason": refusal,
            "active_connections": ws_limiter.active,
        })
        await _ws_close(websocket, ws_guard.CLOSE_TRY_LATER, refusal)
        return
    print(f"[WebSocket] Client connected ({ws_limiter.active} active)")
    posthog_logger.info("Practice connection opened", extra={"active_connections": ws_limiter.active})

    # The machine's own webcam is only for local development; a remote client must never
    # be able to make the server open (or spam logs trying to open) a camera.
    # ALLOW_SERVER_CAMERA=1 forces it on, =0 forces it off; unset means "loopback clients only".
    camera_override = os.getenv("ALLOW_SERVER_CAMERA")
    allow_server_camera = (camera_override == "1") or (camera_override != "0" and ws_guard.is_loopback(client_ip))
    started_at = time.monotonic()
    last_activity = started_at
    bad_frames = 0
    pose_session = None
    reader_task = None

    # One task owns websocket.receive_text() and feeds this queue. Wrapping receive in
    # asyncio.wait_for(..., 0.005) cancelled it every few ms, and on this stack that silently
    # dropped the client's disconnect event, so dead sockets kept their slot and their pose
    # engine until a send happened to fail. The bounded queue also gives back-pressure.
    inbox: "asyncio.Queue[Optional[str]]" = asyncio.Queue(maxsize=8)

    async def _reader():
        try:
            while True:
                try:
                    text = await websocket.receive_text()
                except KeyError:        # binary frame: counted as an invalid message
                    text = ""
                await inbox.put(text)
        except Exception:               # WebSocketDisconnect, or the socket broke
            await inbox.put(None)

    camera = None
    target_shot = "cover"
    practice_mode = "no_bat"  # "no_bat" (shadow practice) or "with_bat" (live willow)
    stance = "Right-Hand Batter"  # decides the lead side; sent by the client
    frame_buffer = collections.deque(maxlen=NUM_FRAMES)
    smooth_probs = np.ones(len(CLASS_NAMES)) / len(CLASS_NAMES)

    # Swing detection, per-user calibration and per-swing judging (see biomechanics.py)
    tracker = SwingTracker()

    last_infer_time_ms = 12.0
    frame_idx = 0
    
    fps_start_time = time.time()
    fps_counter = 0
    current_fps = float(TARGET_FPS)

    inference_task = None

    try:
        pose_session = PoseSession()   # own tracking state for this connection only
        reader_task = asyncio.create_task(_reader())
        while True:
            loop_start = time.perf_counter()
            client_frame = None

            # 0. Lifetime limits
            mono = time.monotonic()
            if mono - started_at > ws_guard.WS_MAX_SESSION_SECONDS:
                await _ws_close(websocket, ws_guard.CLOSE_GOING_AWAY, "session_time_limit")
                return
            if mono - last_activity > ws_guard.WS_IDLE_TIMEOUT_SECONDS:
                await _ws_close(websocket, ws_guard.CLOSE_POLICY, "idle")
                return

            # 1. Control & Client Image Messages (queued by the reader task)
            #    Drain everything that arrived: controls apply in order, but only the NEWEST
            #    frame is decoded, so a slow server never builds up a backlog of stale frames.
            latest_image = None
            while True:
                try:
                    msg = inbox.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if msg is None:
                    raise WebSocketDisconnect()
                try:
                    if len(msg) > ws_guard.WS_MAX_MESSAGE_BYTES:
                        await _ws_close(websocket, ws_guard.CLOSE_TOO_BIG, "message_too_large")
                        return
                    data = json.loads(msg)
                    if not isinstance(data, dict):
                        raise ValueError("message must be a JSON object")
                    # Browsers cannot set WebSocket headers, so the PostHog ids arrive in a
                    # message. Client-controlled: analytics context only, never authentication.
                    ph_distinct_id = data.get("posthog_distinct_id")
                    if isinstance(ph_distinct_id, str) and 0 < len(ph_distinct_id) <= 200:
                        identify_context(ph_distinct_id)
                    ph_session_id = data.get("posthog_session_id")
                    if isinstance(ph_session_id, str) and 0 < len(ph_session_id) <= 200:
                        set_context_session(ph_session_id)
                    if "target" in data:
                        requested_target = str(data["target"]).strip().lower()
                        if requested_target in CLASS_NAMES:
                            target_shot = requested_target
                    if "practice_mode" in data:
                        requested_mode = str(data["practice_mode"]).strip().lower()
                        if requested_mode in ("no_bat", "with_bat"):
                            practice_mode = requested_mode
                    if "stance" in data:
                        requested_stance = str(data["stance"]).strip()
                        if requested_stance in ("Right-Hand Batter", "Left-Hand Batter"):
                            stance = requested_stance
                    if data.get("image"):
                        if not isinstance(data["image"], str):
                            raise ValueError("image must be a base64 string")
                        latest_image = data["image"]
                except (ValueError, TypeError):
                    # malformed JSON (JSONDecodeError is a ValueError), wrong types, or a binary
                    # frame (queued as ""). Tolerate a glitch; drop a misbehaving client.
                    bad_frames += 1
                    if bad_frames >= ws_guard.WS_MAX_BAD_FRAMES:
                        await _ws_close(websocket, ws_guard.CLOSE_POLICY, "too_many_invalid_messages")
                        return

            # Cloud mode: decode the client stream from browser / phone
            if latest_image is not None:
                try:
                    img_data = latest_image.split(",", 1)[1] if "," in latest_image else latest_image
                    img_bytes = base64.b64decode(img_data)
                    ws_guard.check_frame_header(img_bytes)   # refuse oversized frames before decoding
                    client_frame = cv2.imdecode(np.frombuffer(img_bytes, np.uint8), cv2.IMREAD_COLOR)
                    if client_frame is None:
                        raise ValueError("undecodable frame")
                    bad_frames = 0
                    last_activity = time.monotonic()
                except ValueError:   # bad base64 (binascii.Error), oversize or corrupt image
                    client_frame = None
                    bad_frames += 1
                    if bad_frames >= ws_guard.WS_MAX_BAD_FRAMES:
                        await _ws_close(websocket, ws_guard.CLOSE_POLICY, "too_many_invalid_messages")
                        return

            # 2. Acquire Frame (Client stream or Local Hardware Camera)
            if client_frame is not None:
                if camera is not None:
                    try:
                        camera.release()
                    except Exception:
                        pass
                    camera = None
                frame = client_frame
            else:
                if camera is None and allow_server_camera:
                    try:
                        camera = ThreadedCamera(0)
                    except Exception as cam_err:
                        print(f"[Camera Notice]: {cam_err}")
                        allow_server_camera = False   # do not retry (and spam the log) every frame

                if camera is not None:
                    ret, frame = camera.read()
                    if not ret or frame is None:
                        await asyncio.sleep(0.01)
                        continue
                    last_activity = time.monotonic()
                else:
                    await asyncio.sleep(0.02)
                    continue

            frame_idx += 1
            fps_counter += 1
            now = time.time()
            if now - fps_start_time >= 1.0:
                current_fps = round(fps_counter / (now - fps_start_time), 1)
                fps_counter = 0
                fps_start_time = now

            # 3. Downsampled RGB frame
            rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            small_pose_frame = _fit_max_side(rgb_frame, 320)
            pose_h, pose_w = small_pose_frame.shape[:2]
            tracker.configure(target_shot, practice_mode)   # no-op unless the drill changed

            # 4. Bat Orientation & Blade Angle (Live Willow Mode Only - 0% overhead in No Bat Mode)
            bat_data = None
            if practice_mode == "with_bat":
                bat_data = await asyncio.to_thread(extract_bat_telemetry, small_pose_frame, target_shot)

            # 5. MediaPipe Pose & Relative Biomechanics
            # Off the event loop, so one user's frame never stalls everyone else's socket.
            pose_results = await asyncio.to_thread(pose_session.process, small_pose_frame)
            bio_data = None

            if pose_results and pose_results.pose_landmarks:
                world_lms = pose_results.pose_world_landmarks.landmark if pose_results.pose_world_landmarks else None
                bio_data = extract_biometrics(
                    pose_results.pose_landmarks.landmark,
                    target_shot,
                    world_landmarks=world_lms,
                    bat_data=bat_data,
                    practice_mode=practice_mode,
                    stance=stance,
                    frame_size=(pose_w, pose_h),
                    baseline=tracker.baseline,
                )

                if bio_data and bio_data.get("body_detected") and mp_draw and mp_pose:
                    # Draw skeleton only when batter is genuinely standing in view
                    mp_draw.draw_landmarks(
                        frame,
                        pose_results.pose_landmarks,
                        mp_pose.POSE_CONNECTIONS,
                        mp_draw.DrawingSpec(color=(16, 185, 129), thickness=2, circle_radius=2),
                        mp_draw.DrawingSpec(color=(59, 130, 246), thickness=2)
                    )

            # 5. Buffer frame for VideoMAE
            small_frame = cv2.resize(rgb_frame, (IMAGE_SIZE, IMAGE_SIZE))
            frame_buffer.append(small_frame)

            # 6. Non-blocking Asynchronous Inference
            if len(frame_buffer) == NUM_FRAMES and frame_idx % INFER_EVERY == 0:
                if inference_task is None or inference_task.done():
                    frames_snapshot = list(frame_buffer)
                    inference_task = asyncio.create_task(
                        asyncio.to_thread(execute_model_inference, frames_snapshot)
                    )

            if inference_task is not None and inference_task.done() and not inference_task.cancelled():
                try:
                    raw_probs, infer_ms = inference_task.result()
                    last_infer_time_ms = round(infer_ms, 1)
                    smooth_probs = 0.4 * raw_probs + 0.6 * smooth_probs
                except Exception as e:
                    print(f"[Inference Error]: {e}")
                inference_task = None

            top_idx = int(smooth_probs.argmax())
            top_shot = CLASS_NAMES[top_idx]
            target_conf = float(smooth_probs[CLASS_NAMES.index(target_shot)])

            # 7. Swing detection (fps/scale independent) + judged-over-the-swing feedback
            new_stroke_event = None
            swing_summary = tracker.update(bio_data, now)
            if swing_summary is not None:
                new_stroke_event = get_coaching_feedback(
                    top_shot, target_shot, target_conf, swing_summary,
                    bat_data=bat_data, practice_mode=practice_mode,
                    top_confidence=float(np.max(smooth_probs)),
                )
                # Show the judged-swing metrics (not a single noisy frame) in the HUD.
                bio_data = swing_summary

            # 8. JPEG Compression (only needed when client does not have local camera)
            frame_base64 = None
            if client_frame is None:
                _, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 60])
                frame_base64 = base64.b64encode(buffer).decode('utf-8')

            # 9. Dispatch Payload
            payload = {
                "frame": frame_base64,
                "probs": {CLASS_NAMES[i]: float(smooth_probs[i]) for i in range(len(CLASS_NAMES))},
                "topShot": top_shot,
                "confidence": float(np.max(smooth_probs)),
                "targetShot": target_shot,
                "targetConfidence": target_conf,
                "feedback": new_stroke_event,
                "biometrics": bio_data,
                "bat": bat_data,
                "practiceMode": practice_mode,
                "telemetry": {
                    "fps": current_fps,
                    "inference_ms": last_infer_time_ms,
                    "device": str(device),
                    "fp16": use_fp16,
                    "bat_detector": practice_mode == "with_bat" and bat_model is not None
                }
            }

            await websocket.send_text(json.dumps(payload))
            
            elapsed = time.perf_counter() - loop_start
            sleep_time = max(0.005, FRAME_DURATION - elapsed)
            await asyncio.sleep(sleep_time)

    except WebSocketDisconnect:
        print("[WebSocket] Client disconnected")
    except Exception as e:
        print(f"[WebSocket Loop Exception]: {e}")
    finally:
        ws_limiter.release(client_ip)
        posthog_logger.info("Practice connection closed", extra={
            "duration_seconds": round(time.monotonic() - started_at, 1),
            "frames_processed": frame_idx,
            "practice_mode": practice_mode,
        })
        if reader_task is not None:
            reader_task.cancel()
        if pose_session is not None:
            pose_session.close()
        if camera is not None:
            try:
                camera.release()
            except Exception:
                pass
        if inference_task and not inference_task.done():
            inference_task.cancel()

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8888)
