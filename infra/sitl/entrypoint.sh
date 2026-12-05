#!/usr/bin/env bash
# Drone ảo của web demo: ArduCopter SITL 4.7.1 + bộ lái demo trong cùng container.
# Một trong hai chết thì container thoát để Compose (restart: unless-stopped) dựng lại cả hai.
set -euo pipefail

: "${SITL_HOME:=21.0437839,105.7292325,8,0}"   # bãi bay của dự án (lat,lon,alt,heading)
PARAMS=/opt/sitl/params
DEFAULTS="${PARAMS}/copter.parm,${PARAMS}/copter-bfx.parm,${PARAMS}/01-base.param,${PARAMS}/02-avoid-tfmini.param,${PARAMS}/demo-overrides.parm"

cd /var/lib/sitl
# -w: EEPROM trắng mỗi lần khởi động, nạp lại đúng bộ defaults ở trên.
# Khung bfx khớp FRAME_TYPE/SERVO của dự án; GPS ảo dời sang SERIAL4, TFmini ảo ở SERIAL3
# (giống scripts/sitl/run_param_load.py). SERIAL0 = tcp 5760 cho backend, SERIAL2 = 5763 cho bộ lái.
# --serial0=tcp:0 (bỏ ":wait" mặc định): SITL tự chạy, không đứng chờ backend nối vào mới boot.
/opt/sitl/arducopter --model bfx --home "${SITL_HOME}" --defaults "${DEFAULTS}" -w -I0 \
  --serial0=tcp:0 --serial3=sim:benewake_tfmini --serial4=GPS1 &
sitl=$!
python -u /opt/sitl/demo_pilot.py &
pilot=$!

trap 'kill "${sitl}" "${pilot}" 2>/dev/null || true' TERM INT
wait -n "${sitl}" "${pilot}"
status=$?
echo "sitl: một tiến trình đã thoát (mã ${status}), dừng container" >&2
kill "${sitl}" "${pilot}" 2>/dev/null || true
exit 1
