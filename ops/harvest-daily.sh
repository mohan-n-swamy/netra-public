#!/bin/bash
# Scheduler-token harvest — run by netra-harvest.timer every six hours
# (03:00 / 09:00 / 15:00 / 21:00 IST), leaving room to recover a missed renewal.
# Login comes from /opt/netra/.env. The kept browser profile carries Google's
# "don't ask again on this device" trust, so no 2-Step code is needed day to day;
# SCHEDULER_LOGIN_TOTP_SECRET answers 2-Step if Google ever asks again.
set -euo pipefail
cd /opt/netra
get() { sed -nE "s/^$1=//p" .env | tail -1; }
export SCHEDULER_TOKEN_PATH=/opt/netra/data/scheduler-token.json
export SCHEDULER_LOGIN_EMAIL="$(get SCHEDULER_LOGIN_EMAIL)"
export SCHEDULER_LOGIN_PASSWORD="$(get SCHEDULER_LOGIN_PASSWORD)"
export SCHEDULER_LOGIN_TOTP_SECRET="$(get SCHEDULER_LOGIN_TOTP_SECRET)"
export HARVEST_PROFILE_DIR=/opt/netra/data/harvest-profile
export HARVEST_DEBUG_DIR=/opt/netra/data
exec .venv-tools/bin/python ops/harvest_scheduler_token.py "$@"
