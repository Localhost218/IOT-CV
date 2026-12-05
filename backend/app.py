"""Web GCS backend — lắp ráp, không logic.

Từ Phase 05 file này chỉ làm bốn việc: tạo app, gắn router REST, gắn WebSocket,
và chạy/dọn các task nền. Logic nằm ở `api.py`, `ws.py`, `mavlink/`.

Chạy được ngay mà KHÔNG cần SITL: chưa có link MAVLink thì `/api/status` trả
`connected: false` chứ không crash, đúng nguyên tắc "mất một subsystem không
được kéo cả hệ thống chết".

    uvicorn backend.app:app --reload

Endpoint:
    GET  /api/health              - backend còn sống
    GET  /api/status              - y hệt `status.data` của WebSocket
    GET  /api/config              - ngưỡng an toàn, endpoint, phiên bản
    GET  /api/mission             - mission hiện tại (+ nguồn: readback/local/none)
    POST /api/mission             - nạp mission (chung đường với cmd.mission.upload)
    GET  /api/events?limit=100    - lịch sử sự kiện
    GET  /api/video/stream        - MJPEG, fan-out từ MỘT kết nối tới nguồn;
                                    ?variant=enhanced = luồng "Ảnh rõ" (503 khi chưa có enhancer)
    GET  /api/video/fake-source   - nguồn MJPEG giả (CAMERA_FAKE=1)
    GET  /api/telemetry/history   - lịch sử telemetry backend giữ (biểu đồ web)
    GET  /api/system              - thông tin vận hành (trang Hệ thống)
    GET  /api/recording           - bộ ghi video camera về laptop (đèn REC)
    POST /api/recording/start     - bật ghi (thư mục mới trong logs/recordings)
    POST /api/recording/stop      - tắt ghi, đóng file AVI
    POST /api/flights/enhance-offline?rec=… - dựng ảnh rõ offline ×2 cho một lần ghi (nền)
    GET  /api/flights/enhance-offline?rec=… - tiến độ job đó
    WS   /ws                      - hai chiều, theo Hợp đồng WebSocket (schemas.py)
    /                             - frontend tĩnh đã build (frontend/dist), kể cả
                                    các đường dẫn trang của web (/mission, /3d…)
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend import __version__, config
from backend.api import build_router
from backend.mavlink.control import FlightControl
from backend.mavlink.deadman import DeadmanLoop
from backend.mavlink.mission import MissionManager
from backend.mavlink.safety import SafetyState
from backend.mavlink.telemetry import TelemetryReader, TelemetryState, build_telemetry
from backend.ws import WebSocketHub, websocket_endpoint

log = logging.getLogger(__name__)

# State dùng chung cho cả HTTP và WebSocket.
STATE = TelemetryState()
SAFETY = SafetyState()
READER = TelemetryReader(state=STATE)
# Dùng CHUNG một `MavlinkConnection` với reader: đó là cửa ghi duy nhất, và
# cái khoá trong nó là thứ giữ cho thread telemetry và vòng dead-man không
# ghi đan byte vào nhau (xem khối LUẬT ở đầu connection.py).
CONTROL = FlightControl(READER.connection, state=STATE)
DEADMAN = DeadmanLoop(CONTROL, SAFETY)
MISSION = MissionManager(READER.connection, state=STATE, control=CONTROL)
# Thread đọc là người DUY NHẤT đọc socket; nó chuyển gói MISSION_* sang đây.
READER.mission_sink = MISSION.on_message


def _make_camera():
    """Reader MJPEG dùng chung cho mọi tab, hoặc None khi tắt vision. Import tại
    chỗ để khối bay không phụ thuộc khối vision."""
    if not config.VISION_ENABLED:
        return None
    from backend.vision.stream import MjpegLatestFrameReader

    return MjpegLatestFrameReader()


CAMERA = _make_camera()
HUB = WebSocketHub(
    state=STATE,
    safety=SAFETY,
    control=CONTROL,
    deadman=DEADMAN,
    mission=MISSION,
    camera=CAMERA,
)


def _make_recorder():
    """Bộ ghi video camera về laptop (thay thẻ nhớ), hoặc None khi tắt vision. Nó chép
    nguyên JPEG camera gửi vào file AVI, không cần OpenCV."""
    if CAMERA is None:
        return None
    from backend.vision.video_recorder import VideoRecorder

    return VideoRecorder(CAMERA, telemetry=lambda: build_telemetry(STATE))


RECORDER = _make_recorder()
# `api.py` đọc `hub.recorder` (tiêm qua hub như camera, tránh import vòng app <-> api).
HUB.recorder = RECORDER


def _make_auto_quality():
    """Camera thật tự hạ/nâng chất lượng JPEG theo khung/s (CAMERA_AUTO_QUALITY), hoặc None."""
    if CAMERA is None:
        return None
    from backend.vision.auto_quality import make_controller

    return make_controller(CAMERA)


AUTO_QUALITY = _make_auto_quality()


def _make_vision():
    """Hai model AI của repo XLA (detector, enhancer) trên luồng camera, hoặc None khi tắt vision.
    Nạp ở lifespan, không phải lúc import: test dựng app hàng trăm lần."""
    if CAMERA is None:
        return None
    from backend.vision.runtime import VisionRuntime

    return VisionRuntime(CAMERA, position=lambda: (STATE.lat, STATE.lon, STATE.relative_alt))


VISION = _make_vision()
HUB.vision = VISION


def _make_offline_job():
    """Job ảnh rõ offline ×2 của trang Lịch sử bay (hợp đồng XLA §13). Dựng sẵn, KHÔNG tự chạy:
    chỉ chạy khi web gọi `POST /api/flights/enhance-offline`. Bundle lấy từ `VISION` (đã kiểm ở
    trạng thái `ready` lúc nạp); không có vision thì API trả 503."""
    from pathlib import Path

    from backend.flights.offline import OfflineEnhanceJob
    from backend.flights.video import RecordingCache

    return OfflineEnhanceJob(
        RecordingCache(Path(config.RECORD_DIR)),
        vision=lambda: VISION,
        telemetry=lambda: STATE,
    )


OFFLINE_JOB = _make_offline_job()
# `api.py` đọc `hub.offline_job` (tiêm qua hub như recorder, tránh import vòng app <-> api).
HUB.offline_job = OFFLINE_JOB


def _autostart_enabled() -> bool:
    """Đặt TELEMETRY_AUTOSTART=0 để không tự mở MAVLink (hữu ích khi test)."""
    return os.environ.get("TELEMETRY_AUTOSTART", "1") not in ("0", "false", "False")


def _vision_autoload_enabled() -> bool:
    """Nạp + chạy model AI lúc khởi động. Mặc định theo TELEMETRY_AUTOSTART (test không nạp model
    mỗi lần dựng app). Web demo trên EC2 (infra/) tắt TELEMETRY_AUTOSTART vì không có drone
    nhưng vẫn cần AI, nên đặt riêng VISION_AUTOLOAD=1: thiếu cờ này thì mọi model đứng ở
    "chưa nạp" (web công khai 25/11–05/12/2026)."""
    return config._env_bool("VISION_AUTOLOAD", _autostart_enabled())


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # Nạp model TRƯỚC start_background: vòng `detection` chọn box thật hay box giả theo nó.
    # Mặc định cùng cờ autostart với camera (test không nạp model GPU mỗi lần dựng app);
    # VISION_AUTOLOAD ghi đè được, xem _vision_autoload_enabled.
    if VISION is not None and _vision_autoload_enabled():
        VISION.load()
        VISION.start()
    HUB.start_background()
    if _autostart_enabled():
        READER.start()
        # Sau READER.start(): vòng dead-man gửi qua cùng một connection, bật
        # trước thì nó chỉ ném ConnectionError vào log cho tới khi link lên.
        #
        # TELEMETRY_AUTOSTART=0 phải tắt LUÔN vòng dead-man. Bật nó khi không
        # có link nghĩa là mỗi bộ test để lại một thread lang thang ghi cảnh
        # báo — và `conftest.py` đặt biến đó chính là để chuyện này không xảy ra.
        DEADMAN.start()
        # Camera cùng cờ: test không được tự mở kết nối HTTP nào.
        if CAMERA is not None:
            CAMERA.start()
        if AUTO_QUALITY is not None:
            AUTO_QUALITY.start()
        # Ghi hình tự bật theo RECORD_VIDEO (mặc định: chỉ camera thật). Bộ ghi chạy
        # thread riêng và tự chờ khung đầu tiên — camera chưa lên cũng không sao.
        if RECORDER is not None and config.RECORD_VIDEO:
            RECORDER.start()
    try:
        yield
    finally:
        # Ngược thứ tự lúc bật: dừng người GHI trước, người ĐỌC sau. Bộ ghi video
        # dừng trước camera để kịp đóng file AVI cho đủ chỉ mục.
        if RECORDER is not None:
            RECORDER.stop()
        # Job offline: ghi manifest + đóng session ORT trước khi gỡ khối vision.
        OFFLINE_JOB.stop()
        if AUTO_QUALITY is not None:
            AUTO_QUALITY.stop()
        if VISION is not None:
            VISION.stop()
        if CAMERA is not None:
            CAMERA.stop()
        DEADMAN.stop()
        READER.stop()
        await HUB.stop_background()


app = FastAPI(title="UAV Web GCS", version=__version__, lifespan=lifespan)
app.include_router(build_router(HUB))


@app.websocket("/ws")
async def ws(websocket: WebSocket) -> None:
    await websocket_endpoint(HUB, websocket)


def is_client_route(path: str) -> bool:
    """Đường dẫn này có phải một TRANG của web (router phía trình duyệt) không.

    Web GCS v2 có nhiều trang (`/mission`, `/3d`, `/logs`…) nhưng chỉ MỘT file
    `index.html`; trình duyệt tự chọn trang theo URL. Mở thẳng `/mission` (gõ
    vào thanh địa chỉ, bấm F5) thì server phải trả `index.html`, không phải 404.

    KHÔNG áp cho:
      - `api/...` — client REST gọi sai route phải nhận 404 thật, không phải
        một trang HTML 200 làm nó tưởng đã thành công;
      - file có đuôi (`.js`, `.png`…) — asset thiếu phải là 404 để thấy lỗi build.
    """
    # Starlette chuẩn hoá bằng `os.path.normpath`: trên Windows đó là `\`.
    clean = path.replace("\\", "/").strip("/")
    if clean == "api" or clean.startswith("api/") or clean == "ws" or clean.startswith("ws/"):
        return False
    last = clean.rsplit("/", 1)[-1]
    return "." not in last


class SpaStaticFiles(StaticFiles):
    """`StaticFiles` + trả `index.html` cho đường dẫn trang của web (xem trên)."""

    async def get_response(self, path: str, scope):
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404 or not is_client_route(path):
                raise
            return await super().get_response("index.html", scope)


# Mount cuối cùng để không che các route /api và /ws ở trên. Đừng đảo thứ tự.
_FRONTEND_DIR = config.PROJECT_ROOT / "frontend" / "dist"
if _FRONTEND_DIR.is_dir():
    app.mount("/", SpaStaticFiles(directory=_FRONTEND_DIR, html=True), name="frontend")
