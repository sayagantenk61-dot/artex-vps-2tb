FROM ubuntu:24.04

# ARTEX (autonomous pentest console) + PostgreSQL 16 + scanner toolchain + a
# ttyd web shell, running on Railway's legacy-container overlay (~2.9 TB
# ephemeral rootfs) instead of the 25 GB VM rootfs.
#
# The persistent volume mounted at /root is what keeps Railway on the legacy
# stacker; everything else (PGDATA, ARTEX data, scan artifacts) lives on the
# big overlay.

ENV DEBIAN_FRONTEND=noninteractive \
    PATH="/opt/tools/bin:${PATH}" \
    ARTEX_JWT_KEY_DIR=/opt/artex/keys \
    TTYD_PORT=8081

# postgresql-16 (noble default) + scanner toolchain.
# Chromium/Playwright intentionally NOT installed: 1 GB RAM cgroup cannot host a browser.
RUN apt-get update && apt-get install -y --no-install-recommends \
      postgresql-16 postgresql-client-16 \
      nmap sqlmap python3 python3-pip curl wget ca-certificates git jq \
      unzip xz-utils less tzdata procps iproute2 net-tools dnsutils \
 && rm -rf /var/lib/apt/lists/*

# uid 10001 = default ARTEX agent-exec drop target (-exec-uid/-exec-gid)
RUN (id -u 10001 >/dev/null 2>&1 || useradd -m -u 10001 -s /bin/bash artex) \
 && mkdir -p /opt/tools/bin /opt/boot

# ttyd web terminal (operator shell into the same container/disk)
RUN ARCH=$(dpkg --print-architecture) && \
    case "$ARCH" in \
      amd64) TTYD=ttyd.x86_64 ;; \
      arm64) TTYD=ttyd.aarch64 ;; \
      *) TTYD=ttyd.x86_64 ;; \
    esac && \
    wget -qO /usr/local/bin/ttyd "https://github.com/tsl0922/ttyd/releases/latest/download/$TTYD" && \
    chmod +x /usr/local/bin/ttyd

COPY artex/ /opt/artex/
COPY install_tools.sh /opt/boot/install_tools.sh
COPY entrypoint.sh /opt/boot/entrypoint.sh
COPY proxy_artex.py /opt/boot/proxy_artex.py

RUN bash /opt/boot/install_tools.sh \
 && chmod +x /opt/boot/entrypoint.sh \
 && chmod -R a+rX /opt/artex \
 && echo "artex-vps-2tb-image-build-ok"

EXPOSE 8787 8788 8081 8789
CMD ["/opt/boot/entrypoint.sh"]
