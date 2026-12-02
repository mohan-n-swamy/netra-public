#!/usr/bin/env bash
# Move Netra from the VPS (app.example.org) to app-ops-cluster.
#
#   check           row counts per table, VPS netra-db vs RDS netra
#   sync-db [dump]  dump the VPS database (or reuse a dump file) and restore it into RDS.
#                   The current RDS schema is kept as netra_old_<timestamp>.
#   sync-state      copy netra.db, quota-recovery.json and the scheduler tokens to S3
#   stop-vps        stop + disable the VPS netra timers (not the harvest; see below)
#   resume-cluster  unsuspend the cluster CronJobs
#
# Cutover order: stop-vps -> sync-db -> sync-state -> resume-cluster, then point
# app.example.org/netra at voc.ops.example.org/netra. The scheduler-token harvest is
# not ported yet: keep netra-harvest.timer running on the VPS, or paste the token at
# /netra/scheduler-token, until it is.
#
# Needs: ssh key for the VPS, kubectl context "ops", AWS credentials for account 000000000000.
set -euo pipefail

VPS="root@app.example.org"
SSH_KEY="${SSH_KEY:-$HOME/Desktop/ops_ssh_key}"
KCTX="${KCTX:-ops}"
NS=ops
HELPER=netra-dbcopy
RDS_HOST=postgres.example-cluster.ap-south-1.rds.amazonaws.com
RDS_SECRET='rds!db-00000000-0000-4000-8000-000000000000'
S3=s3://example-ops-bucket/netra
VPS_TIMERS=(netra-scorer netra-quota-recovery netra-report netra-report-monthly)
CRONJOBS=(netra-scorer netra-quota-recovery netra-report netra-report-monthly)
DUMP_DIR="${DUMP_DIR:-$HOME/ops-vps-migration/netra-dump}"

vps() { ssh -i "$SSH_KEY" -o ServerAliveInterval=30 "$VPS" "$@"; }
kc() { kubectl --context="$KCTX" -n "$NS" "$@"; }

COUNT_SQL="select table_schema||'.'||table_name, (xpath('/row/c/text()', query_to_xml(format('select count(*) c from %I.%I',table_schema,table_name),false,true,'')))[1]::text
from information_schema.tables where table_schema='netra' and table_type='BASE TABLE' order by 1;"

helper_up() {
  if [ "$(kc get pod "$HELPER" -o jsonpath='{.status.phase}' 2>/dev/null)" = Running ]; then return; fi
  kc delete pod "$HELPER" --ignore-not-found >/dev/null
  kc apply -f - >/dev/null <<EOF
apiVersion: v1
kind: Pod
metadata: {name: $HELPER, namespace: $NS}
spec:
  restartPolicy: Never
  tolerations: [{key: ns, operator: Equal, value: ops, effect: NoSchedule}]
  containers:
    - name: pg
      image: postgres:16-alpine
      command: [sleep, "86400"]
      env: [{name: U, valueFrom: {secretKeyRef: {name: voc-ct-env, key: NETRA_DATABASE_URL}}}]
      resources: {requests: {cpu: "1", memory: 1Gi}}
EOF
  kc wait --for=condition=Ready "pod/$HELPER" --timeout=240s >/dev/null
}

# Master password goes to the pod over stdin into ~/.pgpass, never on a command line.
helper_master_login() {
  aws secretsmanager get-secret-value --region ap-south-1 --secret-id "$RDS_SECRET" \
      --query SecretString --output text \
    | python3 -c "import json,sys;d=json.load(sys.stdin);e=lambda s:s.replace('\\\\','\\\\\\\\').replace(':','\\\\:');print('$RDS_HOST:5432:*:'+e(d['username'])+':'+e(d['password']))" \
    | kc exec -i "$HELPER" -- sh -c 'umask 077; cat > /root/.pgpass'
}

master_psql() { kc exec -i "$HELPER" -- psql -h "$RDS_HOST" -U postgres -d netra -v ON_ERROR_STOP=1 -X -q "$@"; }

check() {
  helper_up
  vps 'docker exec -i netra-db psql -U netra_app -d netra -At -F" "' <<<"$COUNT_SQL" > /tmp/netra-vps-counts.txt
  kc exec -i "$HELPER" -- sh -c 'psql "$U" -At -F" "' <<<"$COUNT_SQL" > /tmp/netra-rds-counts.txt
  printf '%-45s %-12s %s\n' TABLE VPS RDS
  join -a1 -a2 -e - -o 0,1.2,2.2 <(sort /tmp/netra-vps-counts.txt) <(sort /tmp/netra-rds-counts.txt) \
    | awk '{flag=($2==$3)?"":"  <-- differs"; printf "%-45s %-12s %s%s\n",$1,$2,$3,flag}'
}

sync_db() {
  local dump="${1:-}"
  if [ -z "$dump" ]; then
    mkdir -p "$DUMP_DIR"; dump="$DUMP_DIR/netra-$(date +%Y%m%d-%H%M%S).dump"
    echo "dumping VPS netra-db -> $dump"
    vps 'docker exec netra-db pg_dump -U netra_app -d netra -Fc -Z6 --no-owner --no-acl' > "$dump"
  fi
  # Reading the TOC also refuses a truncated dump before RDS is touched. Extensions
  # (btree_gist) already exist on RDS and belong to the master user, so they are skipped.
  pg_restore -l "$dump" | grep -v -E ' EXTENSION | SCHEMA - public ' > "$dump.list"
  helper_up; helper_master_login
  master_psql -c "SELECT 1" >/dev/null
  kc cp "$dump.list" "$HELPER:/tmp/netra.list"
  if [ "$(kc exec "$HELPER" -- stat -c %s /tmp/netra.dump 2>/dev/null)" = "$(stat -f %z "$dump")" ]; then
    echo "dump already in the cluster"
  else
    echo "copying $(du -h "$dump" | cut -f1) dump into the cluster"
    kc cp "$dump" "$HELPER:/tmp/netra.dump"
  fi
  local old="netra_old_$(date +%Y%m%d_%H%M%S)"
  echo "keeping current RDS schema as $old"
  master_psql -c "ALTER SCHEMA netra RENAME TO $old"
  echo "restoring (4 jobs)"
  kc exec "$HELPER" -- pg_restore -h "$RDS_HOST" -U postgres -d netra --role=netra_owner \
      --no-owner --no-acl -L /tmp/netra.list --exit-on-error -j 4 /tmp/netra.dump
  master_psql <<'SQL'
GRANT USAGE ON SCHEMA netra TO netra_app, netra_rbac_ro;
GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON ALL TABLES IN SCHEMA netra TO netra_app, netra_rbac_ro;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA netra TO netra_app, netra_rbac_ro;
ALTER DEFAULT PRIVILEGES FOR ROLE netra_owner IN SCHEMA netra
  GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON TABLES TO netra_app, netra_rbac_ro;
ALTER DEFAULT PRIVILEGES FOR ROLE netra_owner IN SCHEMA netra
  GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO netra_app, netra_rbac_ro;
ANALYZE;
SQL
  kc exec "$HELPER" -- rm -f /tmp/netra.dump /tmp/netra.list
  echo "restored; old schema kept as $old (drop it once the cluster copy is accepted)"
  check
}

sync_state() {
  put() { aws s3 cp - "$S3/$1" --sse AES256 --content-type "$2" --only-show-errors; }
  vps 'python3 -c "import sqlite3;s=sqlite3.connect(\"file:/opt/netra/data/netra.db?mode=ro\",uri=True);d=sqlite3.connect(\"/tmp/netra-seed.db\");s.backup(d);d.close()" && cat /tmp/netra-seed.db && rm -f /tmp/netra-seed.db' \
    | put scorer/netra.db application/vnd.sqlite3
  vps 'cat /opt/netra/data/quota-recovery.json' | put scorer/quota-recovery.json application/json
  vps 'cat /opt/netra/data/scheduler-token.json' | put scheduler-token.json application/json
  vps 'cat /opt/netra/data/scheduler-refresh-token.json' | put scheduler-refresh-token.json application/json
  aws s3 ls "$S3/" --recursive
}

stop_vps() {
  for t in "${VPS_TIMERS[@]}"; do vps "systemctl disable --now $t.timer"; done
  vps "systemctl list-timers --all 'netra-*' --no-pager"
}

resume_cluster() {
  for c in "${CRONJOBS[@]}"; do kc patch cronjob "$c" -p '{"spec":{"suspend":false}}'; done
  kc get cronjob "${CRONJOBS[@]}" -o custom-columns=NAME:.metadata.name,SUSPEND:.spec.suspend
}

case "${1:-}" in
  check) check ;;
  sync-db) sync_db "${2:-}" ;;
  sync-state) sync_state ;;
  stop-vps) stop_vps ;;
  resume-cluster) resume_cluster ;;
  *) sed -n '2,16p' "$0"; exit 1 ;;
esac
