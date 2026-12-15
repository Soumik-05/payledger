#!/bin/bash
# EC2 first-boot script (paste into "Advanced details -> User data" when launching).
# Amazon Linux 2023. Installs Docker, clones the repo, and starts PayLedger in production mode.
# Progress log on the instance: /var/log/cloud-init-output.log
set -euxo pipefail

# ---- EDIT THIS --------------------------------------------------------------------------
REPO_URL="https://github.com/YOUR_GITHUB_USERNAME/payledger.git"
# -----------------------------------------------------------------------------------------

APP_DIR=/opt/payledger
COMPOSE_VERSION=v2.32.4

dnf install -y docker git
systemctl enable --now docker
usermod -aG docker ec2-user

mkdir -p /usr/local/lib/docker/cli-plugins
curl -fsSL "https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/docker-compose-linux-$(uname -m)" \
  -o /usr/local/lib/docker/cli-plugins/docker-compose
chmod +x /usr/local/lib/docker/cli-plugins/docker-compose

# 1 GB swap so small instances survive image builds.
if [ ! -f /swapfile ]; then
  dd if=/dev/zero of=/swapfile bs=1M count=1024
  chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

git clone "$REPO_URL" "$APP_DIR"
chown -R ec2-user:ec2-user "$APP_DIR"
"$APP_DIR/deploy/aws/update.sh"
