#!/bin/sh
# UNTESTED PROTOTYPE. Fills the config templates from environment variables and
# starts Asterisk in the foreground.
#
# Only the variables listed here are substituted, so Asterisk's own ${...}
# dialplan variables in extensions.conf are left alone.
set -eu

: "${BOX_ID:?set BOX_ID}"
: "${BRIDGE_SECRET:?set BRIDGE_SECRET}"
: "${ENGINE_WSS_URL:?set ENGINE_WSS_URL, e.g. wss://call-engine-xxxx.a.run.app/asterisk/ws}"
: "${OPERATOR_SBC_HOST:?set OPERATOR_SBC_HOST (from the operator order sheet)}"
: "${ARI_PASSWORD:?set ARI_PASSWORD}"
export OPERATOR_SBC_PORT="${OPERATOR_SBC_PORT:-5060}"
export OPERATOR_TRANSPORT="${OPERATOR_TRANSPORT:-udp}"
export PILOT_NUMBER="${PILOT_NUMBER:-}"
export MAX_AI_CALLS="${MAX_AI_CALLS:-4}"
export LOCAL_NET="${LOCAL_NET:-192.168.0.0/16}"
export EXTERNAL_ADDRESS="${EXTERNAL_ADDRESS:-}"

VARS='$BOX_ID $BRIDGE_SECRET $ENGINE_WSS_URL $OPERATOR_SBC_HOST $OPERATOR_SBC_PORT $OPERATOR_TRANSPORT $PILOT_NUMBER $MAX_AI_CALLS $LOCAL_NET $EXTERNAL_ADDRESS $ARI_PASSWORD'
for f in /etc/asterisk/templates/*.conf; do
    envsubst "$VARS" < "$f" > "/etc/asterisk/$(basename "$f")"
done

# Behind NAT (e.g. a GCE VM, whose public IP is not on the interface), pjsip
# must advertise the public address. On a LAN box facing the operator CPE
# directly, leave EXTERNAL_ADDRESS empty.
if [ -z "$EXTERNAL_ADDRESS" ]; then
    sed -i '/^external_media_address\|^external_signaling_address/d' /etc/asterisk/pjsip.conf
fi

exec /usr/sbin/asterisk -f -vvv
