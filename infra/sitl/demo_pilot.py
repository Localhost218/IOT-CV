"""Bộ lái tự động cho drone ảo (ArduCopter SITL) của web demo công khai.

Chạy cùng container với SITL, nối cổng SERIAL2 (tcp 5763); backend dùng SERIAL0 (tcp 5760).
Mỗi chu kỳ: nghỉ dưới đất -> đặt lại pin ảo -> nạp nhiệm vụ vòng quanh home -> GUIDED, ARM,
cất cánh -> AUTO bay vài vòng -> RTL tự hạ cánh và tắt ARM -> nghỉ tiếp. Khách xem web vẫn điều
khiển được: ai chuyển sang chế độ khác thì để yên họ lái, quá TAKEOVER_S mới gọi RTL.

Chỉ dành cho SITL. KHÔNG bao giờ trỏ vào drone thật (SAFETY.md): script không có cờ đổi địa chỉ
ngoài SITL_PILOT_ENDPOINT, và Compose chỉ chạy nó trong container sitl.
"""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass
from pathlib import Path

EARTH_RADIUS_M = 6378137.0
ALIVE_FILE = Path(os.environ.get("SITL_PILOT_ALIVE", "/tmp/pilot-alive"))
ENDPOINT = os.environ.get("SITL_PILOT_ENDPOINT", "tcp:127.0.0.1:5763")
ALT_M = float(os.environ.get("SITL_DEMO_ALT_M", "8"))
RADIUS_M = float(os.environ.get("SITL_DEMO_RADIUS_M", "25"))
POINTS = int(os.environ.get("SITL_DEMO_POINTS", "6"))
LAPS = int(os.environ.get("SITL_DEMO_LAPS", "3"))
REST_S = float(os.environ.get("SITL_DEMO_REST_S", "45"))
TAKEOVER_S = float(os.environ.get("SITL_DEMO_TAKEOVER_S", "300"))
# Mất HEARTBEAT quá lâu = SITL treo (PANIC làm nó quay vòng chứ không thoát). Bộ lái thoát để
# entrypoint dừng container và Compose dựng lại cả SITL; "unhealthy" thôi thì Docker không restart.
STALE_EXIT_S = float(os.environ.get("SITL_PILOT_STALE_EXIT_S", "120"))
# Mode do chính bộ lái dùng; mode khác khi đang ARM nghĩa là người xem web đang lái.
OWN_MODES = {"AUTO", "RTL", "LAND"}


@dataclass(frozen=True)
class Waypoint:
    lat: float
    lon: float
    alt: float


def offset(lat: float, lon: float, north_m: float, east_m: float) -> tuple[float, float]:
    """Dời toạ độ theo mét (xấp xỉ phẳng, đủ đúng trong vài chục mét)."""
    dlat = north_m / EARTH_RADIUS_M
    dlon = east_m / (EARTH_RADIUS_M * math.cos(math.radians(lat)))
    return lat + math.degrees(dlat), lon + math.degrees(dlon)


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    north = math.radians(lat2 - lat1) * EARTH_RADIUS_M
    east = math.radians(lon2 - lon1) * EARTH_RADIUS_M * math.cos(math.radians(lat1))
    return math.hypot(north, east)


def demo_loop(lat: float, lon: float, radius_m: float, points: int, alt_m: float) -> list[Waypoint]:
    """Các điểm cách đều trên vòng tròn quanh home, từ hướng bắc, theo chiều kim đồng hồ."""
    if points < 3:
        raise ValueError("cần ít nhất 3 điểm cho một vòng")
    loop = []
    for i in range(points):
        angle = 2 * math.pi * i / points
        p_lat, p_lon = offset(lat, lon, radius_m * math.cos(angle), radius_m * math.sin(angle))
        loop.append(Waypoint(p_lat, p_lon, alt_m))
    return loop


def mission_items(home: Waypoint, loop: list[Waypoint], laps: int) -> list[tuple]:
    """Danh sách (command, frame, params1..4, lat, lon, alt) theo thứ tự seq của nhiệm vụ.

    seq0 = home (ArduPilot ghi đè), seq1 = TAKEOFF, seq2.. = vòng, rồi DO_JUMP về seq2
    (lặp thêm laps-1 lần), cuối cùng RTL."""
    from pymavlink import mavutil

    m = mavutil.mavlink
    rel = m.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT
    items = [
        (m.MAV_CMD_NAV_WAYPOINT, m.MAV_FRAME_GLOBAL_INT, 0, 0, 0, 0, home.lat, home.lon, 0),
        (m.MAV_CMD_NAV_TAKEOFF, rel, 0, 0, 0, 0, home.lat, home.lon, home.alt),
    ]
    items += [(m.MAV_CMD_NAV_WAYPOINT, rel, 0, 1, 0, 0, w.lat, w.lon, w.alt) for w in loop]
    if laps > 1:
        items.append((m.MAV_CMD_DO_JUMP, rel, 2, laps - 1, 0, 0, 0, 0, 0))
    items.append((m.MAV_CMD_NAV_RETURN_TO_LAUNCH, rel, 0, 0, 0, 0, 0, 0, 0))
    return items


def log(message: str) -> None:
    print(time.strftime("%H:%M:%S"), message, flush=True)


class Pilot:
    def __init__(self, endpoint: str) -> None:
        from pymavlink import mavutil

        self.mavutil = mavutil
        self.m = mavutil.mavlink
        while True:  # SITL mở cổng sau vài giây khởi động
            try:
                self.link = mavutil.mavlink_connection(
                    endpoint, source_system=250, source_component=191, autoreconnect=True
                )
                break
            except OSError as exc:
                log(f"chưa nối được {endpoint}: {exc}")
                time.sleep(2)
        self.armed = False
        self.mode = ""
        self.lat: float | None = None
        self.lon: float | None = None
        self.rel_alt = 0.0
        self.landed_at = time.monotonic()
        self.foreign_since: float | None = None
        self.last_hb = time.monotonic()

    # -- nhận ---------------------------------------------------------------------------
    def wait_vehicle(self) -> None:
        log(f"chờ SITL ở {ENDPOINT}")
        deadline = time.monotonic() + STALE_EXIT_S
        while True:
            if time.monotonic() > deadline:
                raise SystemExit(f"không thấy HEARTBEAT của FC ảo sau {STALE_EXIT_S:.0f} s")
            hb = self.link.recv_match(type="HEARTBEAT", blocking=True, timeout=5)
            if hb and hb.get_srcSystem() == 1 and hb.autopilot != self.m.MAV_AUTOPILOT_INVALID:
                self.link.target_system, self.link.target_component = 1, 1
                self.last_hb = time.monotonic()
                break
        self.link.mav.request_data_stream_send(1, 1, self.m.MAV_DATA_STREAM_ALL, 4, 1)
        log("đã thấy FC ảo")

    def pump(self, seconds: float) -> None:
        """Đọc gói trong `seconds` giây, cập nhật trạng thái."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if time.monotonic() - self.last_hb > STALE_EXIT_S:
                raise SystemExit(f"mất HEARTBEAT của FC ảo quá {STALE_EXIT_S:.0f} s")
            msg = self.link.recv_match(blocking=True, timeout=0.5)
            if msg is None or msg.get_srcSystem() != 1:
                continue
            kind = msg.get_type()
            if kind == "HEARTBEAT" and msg.autopilot != self.m.MAV_AUTOPILOT_INVALID:
                touch_alive()  # chỉ khi FC ảo còn sống, không phải khi bộ lái còn chạy
                self.last_hb = time.monotonic()
                armed = bool(msg.base_mode & self.m.MAV_MODE_FLAG_SAFETY_ARMED)
                if self.armed and not armed:
                    self.landed_at = time.monotonic()
                    log("đã tắt ARM")
                self.armed = armed
                self.mode = self.mavutil.mode_string_v10(msg)
            elif kind == "GLOBAL_POSITION_INT":
                self.lat, self.lon = msg.lat / 1e7, msg.lon / 1e7
                self.rel_alt = msg.relative_alt / 1000
            elif kind == "STATUSTEXT":
                log("FC: " + msg.text)

    # -- gửi ----------------------------------------------------------------------------
    def command(self, cmd: int, *params: float, timeout: float = 5) -> bool:
        p = list(params) + [0.0] * (7 - len(params))
        self.link.mav.command_long_send(1, 1, cmd, 0, *p)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            ack = self.link.recv_match(type="COMMAND_ACK", blocking=True, timeout=0.5)
            if ack and ack.command == cmd:
                return ack.result == self.m.MAV_RESULT_ACCEPTED
        return False

    def set_mode(self, name: str) -> bool:
        mapping = self.link.mode_mapping() or {}
        if name not in mapping:
            return False
        return self.command(self.m.MAV_CMD_DO_SET_MODE, 1, mapping[name])

    def upload(self, items: list[tuple]) -> bool:
        m = self.m
        self.link.mav.mission_count_send(1, 1, len(items), m.MAV_MISSION_TYPE_MISSION)
        end = time.monotonic() + 20
        while time.monotonic() < end:
            msg = self.link.recv_match(
                type=["MISSION_REQUEST_INT", "MISSION_REQUEST", "MISSION_ACK"],
                blocking=True,
                timeout=1,
            )
            if msg is None:
                continue
            if msg.get_type() == "MISSION_ACK":
                return msg.type == m.MAV_MISSION_ACCEPTED
            cmd, frame, p1, p2, p3, p4, lat, lon, alt = items[msg.seq]
            self.link.mav.mission_item_int_send(
                1,
                1,
                msg.seq,
                frame,
                cmd,
                0,
                1,
                p1,
                p2,
                p3,
                p4,
                int(lat * 1e7),
                int(lon * 1e7),
                alt,
                m.MAV_MISSION_TYPE_MISSION,
            )
        return False

    # -- một chu kỳ bay -----------------------------------------------------------------
    def launch(self) -> None:
        if self.lat is None or self.lon is None:
            return
        home = Waypoint(self.lat, self.lon, ALT_M)
        loop = demo_loop(home.lat, home.lon, RADIUS_M, POINTS, ALT_M)
        self.command(self.m.MAV_CMD_BATTERY_RESET, 0xFF, 100)
        if not self.upload(mission_items(home, loop, LAPS)):
            log("nạp nhiệm vụ không được, thử lại sau")
            return
        if not self.set_mode("GUIDED") or not self.command(self.m.MAV_CMD_COMPONENT_ARM_DISARM, 1):
            log("chưa ARM được (EKF/GPS chưa sẵn?), thử lại sau")
            return
        if not self.command(self.m.MAV_CMD_NAV_TAKEOFF, 0, 0, 0, 0, 0, 0, ALT_M):
            log("lệnh cất cánh bị từ chối")
            return
        end = time.monotonic() + 40
        while time.monotonic() < end and self.rel_alt < ALT_M * 0.8:
            self.pump(1)
        self.command(self.m.MAV_CMD_DO_SET_MISSION_CURRENT, 2)
        if self.set_mode("AUTO"):
            log(f"bay {LAPS} vòng bán kính {RADIUS_M:.0f} m ở {ALT_M:.0f} m")

    def run(self) -> None:
        self.wait_vehicle()
        while True:
            self.pump(2)
            now = time.monotonic()
            if not self.armed:
                self.foreign_since = None
                if now - self.landed_at >= REST_S:
                    self.launch()
                    self.landed_at = time.monotonic()  # thất bại thì chờ thêm một quãng nghỉ
                continue
            if self.mode in OWN_MODES:
                self.foreign_since = None
                continue
            if self.foreign_since is None:
                self.foreign_since = now
                log(f"người xem đang lái ({self.mode}), để yên tối đa {TAKEOVER_S:.0f} s")
            elif now - self.foreign_since >= TAKEOVER_S:
                log("hết giờ lái tay, RTL")
                self.set_mode("RTL")
                self.foreign_since = None


def touch_alive() -> None:
    try:
        ALIVE_FILE.write_text(str(time.time()))
    except OSError as exc:  # healthcheck sẽ báo unhealthy; ghi lý do để còn lần ra
        log(f"không ghi được {ALIVE_FILE}: {exc}")


if __name__ == "__main__":
    Pilot(ENDPOINT).run()
