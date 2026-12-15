#!/bin/bash
# Deploy or redeploy PayLedger on the EC2 instance:
#   pull latest code -> load secrets from SSM Parameter Store -> rebuild -> health check.
# Run on the instance:  sudo /opt/payledger/deploy/aws/update.sh
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/payledger}"
SSM_PATH="${SSM_PATH:-/payledger}"
cd "$APP_DIR"

git config --global --add safe.directory "$APP_DIR"
git pull --ff-only

# Region from instance metadata (IMDSv2).
token=$(curl -fsS -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
region=$(curl -fsS -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/placement/region)

# Secrets never touch Git: they are written to a root-only .env on each deploy.
umask 077
aws ssm get-parameters-by-path --region "$region" --path "$SSM_PATH" --with-decryption \
  --query 'Parameters[*].[Name,Value]' --output text \
  | awk -v prefix="$SSM_PATH/" '{ sub(prefix, "", $1); print $1 "=" $2 }' > .env.new
for required in WEBHOOK_SECRET ADMIN_TOKEN POSTGRES_PASSWORD GRAFANA_PASSWORD; do
  grep -q "^${required}=" .env.new || { echo "missing SSM parameter ${SSM_PATH}/${required}" >&2; rm -f .env.new; exit 1; }
done
echo "APP_ENV=production" >> .env.new
mv .env.new .env

docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build --remove-orphans

for _ in $(seq 1 60); do
  if curl -fsS http://localhost/healthz >/dev/null; then
    echo "PayLedger is healthy"
    docker image prune -f >/dev/null
    exit 0
  fi
  sleep 2
done
echo "health check failed" >&2
docker compose -f docker-compose.yml -f docker-compose.prod.yml logs --tail 100 >&2
exit 1
