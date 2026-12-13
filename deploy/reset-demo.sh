#!/usr/bin/env bash
# Nightly reset of the demo schedule + caller memory (Phase 3, root crontab):
#   15 4 * * *  /srv/bayline/deploy/reset-demo.sh
set -euo pipefail
cd "$(dirname "$0")/.."
systemctl stop bayline-receptionist bayline-scheduler
rm -f data/scheduler/bookings.json data/memory/customers.json
systemctl start bayline-scheduler bayline-receptionist
