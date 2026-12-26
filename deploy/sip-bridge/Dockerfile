# UNTESTED PROTOTYPE. Never built or run.
#
# Asterisk with chan_websocket (Asterisk 20.16+/21.11+/22.6+/23.0+; JSON control
# messages need 22.8+, websocket ping/pong 22.11+). Built from source because
# distro packages are older or missing. Pin ASTERISK_TARBALL to an exact
# release once one is tested.
FROM debian:bookworm-slim AS build

ARG ASTERISK_TARBALL=https://downloads.asterisk.org/pub/telephony/asterisk/asterisk-22-current.tar.gz

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential ca-certificates wget pkg-config bzip2 patch \
        libssl-dev libedit-dev libjansson-dev libxml2-dev uuid-dev libsqlite3-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /usr/src
RUN wget -q -O asterisk.tar.gz "$ASTERISK_TARBALL" \
    && mkdir asterisk && tar xzf asterisk.tar.gz -C asterisk --strip-components=1

WORKDIR /usr/src/asterisk
RUN ./configure --with-pjproject-bundled --with-jansson-bundled >/dev/null \
    && make menuselect.makeopts \
    && menuselect/menuselect --enable chan_websocket --enable res_websocket_client \
         --enable chan_pjsip --enable res_ari --enable res_ari_channels \
         --disable BUILD_NATIVE menuselect.makeopts \
    && make -j"$(nproc)" >/dev/null \
    && make install DESTDIR=/opt/asterisk-root >/dev/null

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates gettext-base libssl3 libedit2 libxml2 libuuid1 libsqlite3-0 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /opt/asterisk-root/ /
RUN ldconfig && mkdir -p /etc/asterisk /var/lib/asterisk /var/log/asterisk /var/spool/asterisk /var/run/asterisk
COPY asterisk/ /etc/asterisk/templates/
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
