# Drone ảo cho web demo: ArduCopter SITL 4.7.1 (đúng bản firmware của FC thật) + bộ lái demo.
# Binary SITL tĩnh do ArduPilot build sẵn (git-version.txt: commit dbe79216, "version to 4.7.1");
# mọi thứ tải từ ngoài đều khoá sha256.
ARG PYTHON_IMAGE=python:3.13-slim-bookworm@sha256:a5a7017efc5969e00ae2b91c8eb0631049a569652aa4ffc4501769049ae45c72
FROM ${PYTHON_IMAGE}

ARG SITL_URL=https://firmware.ardupilot.org/Copter/stable-4.7.1/SITL_x86_64_linux_gnu/arducopter
ARG PARAMS_URL=https://raw.githubusercontent.com/ArduPilot/ardupilot/Copter-4.7.1/Tools/autotest/default_params
ADD --checksum=sha256:011627d41dd95640c3aca02d45283474be48721c8b1bb7a4b234d38b69063482 \
    ${SITL_URL} /opt/sitl/arducopter
ADD --checksum=sha256:5e01345b45d1c6190b28bece5638bbdd4cf1cce35e05bbbf480ab24d2b51aa0e \
    ${PARAMS_URL}/copter.parm /opt/sitl/params/copter.parm
ADD --checksum=sha256:d6a967658ae53b0da87fb9efd1886bf9fd0d7e8bed2a6086bf2e65998720e2d9 \
    ${PARAMS_URL}/copter-bfx.parm /opt/sitl/params/copter-bfx.parm

COPY infra/sitl/requirements.lock /opt/sitl/requirements.lock
RUN pip install --no-cache-dir --only-binary :all: --require-hashes -r /opt/sitl/requirements.lock \
    && chmod 0555 /opt/sitl/arducopter \
    && groupadd --gid 10002 sitl \
    && useradd --uid 10002 --gid 10002 --no-create-home --shell /usr/sbin/nologin sitl \
    && mkdir -p /var/lib/sitl && chown 10002:10002 /var/lib/sitl

# Tham số THẬT của dự án (SSOT ở firmware/), bù SITL nạp sau cùng.
COPY firmware/ardupilot/params/01-base.param firmware/ardupilot/params/02-avoid-tfmini.param \
     infra/sitl/demo-overrides.parm /opt/sitl/params/
COPY infra/sitl/demo_pilot.py infra/sitl/entrypoint.sh /opt/sitl/
# ADD từ URL tạo file 0600 của root: user sitl không đọc được thì SITL "PANIC: Failed to load defaults".
RUN chmod -R a+rX /opt/sitl

USER 10002:10002
WORKDIR /var/lib/sitl
EXPOSE 5760
# Bộ lái ghi /tmp/pilot-alive mỗi khi nhận HEARTBEAT của FC ảo; quá 60 s không ghi = SITL hoặc bộ lái treo.
HEALTHCHECK --interval=15s --timeout=5s --start-period=90s --retries=4 \
    CMD ["python", "-c", "import os,time,sys; sys.exit(0 if time.time()-os.path.getmtime('/tmp/pilot-alive')<60 else 1)"]
ENTRYPOINT ["bash", "/opt/sitl/entrypoint.sh"]
