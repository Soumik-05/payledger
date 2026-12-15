# Deploying PayLedger to AWS

The setup: one EC2 instance runs the Docker Compose stack, secrets live in AWS Systems Manager
Parameter Store (never in Git), and two scripts do the work:

- `deploy/aws/user-data.sh` runs once when the instance first boots. It installs Docker, clones
  the repo and starts the app.
- `deploy/aws/update.sh` redeploys. It pulls the latest code, reloads secrets, rebuilds and runs a
  health check.

The whole deployment takes about 20 minutes in the AWS console. The section at the end covers
moving Postgres to RDS.

> **Do this first:** AWS free-tier terms change over time, so check the current offer for your
> account. Then go to **Billing and Cost Management → Budgets** and create a monthly budget (for
> example $5) with an email alert, so a mistake can't surprise you with a bill.

## 1. Pick a region

Use **Asia Pacific (Mumbai) ap-south-1**, which is closest to Indian gateways and users. Create
everything below in that region.

## 2. Store the secrets

**Systems Manager → Parameter Store → Create parameter.** Create four parameters, each with
type **SecureString**. Use long random letters and digits only, with no spaces.

| Name | Value |
|---|---|
| `/payledger/WEBHOOK_SECRET` | 48+ random characters (the gateway signs with this) |
| `/payledger/ADMIN_TOKEN` | 48+ random characters |
| `/payledger/POSTGRES_PASSWORD` | 32+ random characters |
| `/payledger/GRAFANA_PASSWORD` | 16+ random characters |

To generate a value in PowerShell:
`-join ((48..57)+(65..90)+(97..122) | Get-Random -Count 48 | % {[char]$_})`

The app refuses to start in production if the webhook secret or admin token is short or starts
with `dev-`.

## 3. Create the instance's IAM role

**IAM → Policies → Create policy → JSON.** Paste in `deploy/aws/iam-policy.json` and name it
`payledger-read-secrets`. It allows reading only `/payledger*` parameters.

**IAM → Roles → Create role → AWS service → EC2.** Attach `payledger-read-secrets` and name the
role `payledger-ec2`.

## 4. Launch the instance

**EC2 → Launch instance**

- **Name:** `payledger`
- **AMI:** Amazon Linux 2023
- **Instance type:** the smallest type your free-tier offer covers. The user-data script adds 1 GB
  of swap so small instances can build the images.
- **Key pair:** create one and keep the `.pem` file safe
- **Security group (inbound):**
  - SSH, port 22, source **My IP**
  - HTTP, port 80, source **Anywhere** (the gateway must reach the webhook)
  - HTTPS, port 443, source **Anywhere** (only needed with a domain, see step 6)
  - Never open 5432, 9090 or 3000. Postgres, Prometheus and Grafana stay private.
- **Storage:** 20 GB gp3
- **Advanced details:**
  - IAM instance profile: `payledger-ec2`
  - Metadata version: **V2 only**
  - User data: paste `deploy/aws/user-data.sh`, after changing `REPO_URL` to your GitHub repo

Launch it, then attach an **Elastic IP** (EC2 → Elastic IPs → Allocate → Associate) so the address
doesn't change. The first boot takes 5–10 minutes because it builds the images.

## 5. Check it

```powershell
curl http://<ELASTIC_IP>/healthz            # {"status":"ok"}
```

If it isn't up after 10 minutes, SSH in and read the boot log:

```powershell
ssh -i .\payledger.pem ec2-user@<ELASTIC_IP>
sudo tail -n 100 /var/log/cloud-init-output.log
```

Then run the chaos test against the live deployment from your PC:

```powershell
$env:WEBHOOK_SECRET = "<value of /payledger/WEBHOOK_SECRET>"
python -m simulator send --url http://<ELASTIC_IP>/webhooks/gateway --payments 2000 --out out\aws
```

Check the books through the admin API:

```powershell
curl -H "Authorization: Bearer <ADMIN_TOKEN>" http://<ELASTIC_IP>/admin/ledger/invariants
```

## 6. HTTPS (optional, needs a domain)

Point an A record (for example `pay.yourdomain.com`) at the Elastic IP. In
`docker-compose.prod.yml`, change the API's ports to `!reset []` and add:

```yaml
  caddy:
    image: caddy:2
    ports: ["80:80", "443:443"]
    command: caddy reverse-proxy --from pay.yourdomain.com --to api:8000
    depends_on: [api]
    restart: unless-stopped
```

Caddy gets and renews the TLS certificate by itself. Then run `update.sh`.

## 7. Operate it

| Task | Command (on the instance) |
|---|---|
| Redeploy after `git push` | `sudo /opt/payledger/deploy/aws/update.sh` |
| Worker logs (JSON, searchable by payment_id) | `cd /opt/payledger && sudo docker compose logs -f worker` |
| Dead-letter queue | `curl -H "Authorization: Bearer $TOKEN" localhost/admin/dlq` |
| Grafana (from your PC) | `ssh -i .\payledger.pem -L 3000:localhost:3000 ec2-user@<IP>`, then open http://localhost:3000 |

Daily reconciliation with cron (`sudo crontab -e`). The cut-off is midnight IST today, so
today's captures aren't flagged as missing:

```cron
30 2 * * * cd /opt/payledger && docker compose -f docker-compose.yml -f docker-compose.prod.yml run --rm --user root -v /opt/settlements:/data api python -m payledger.recon --settlement /data/today.csv --out /data/recon_report.csv --captured-before "$(TZ=Asia/Kolkata date +\%Y-\%m-\%dT00:00:00+05:30)" --post
```

## 8. Moving Postgres to RDS (next step)

1. Create **RDS for PostgreSQL 16** in the same VPC, with public access set to No.
2. In its security group, allow 5432 **only from the instance's security group**.
3. Add a `/payledger/DATABASE_URL` parameter with value
   `postgresql+psycopg://<user>:<password>@<rds-endpoint>:5432/payledger`, and remove the
   `postgres` service from the compose files.
4. Turn on automated backups and deletion protection. For a ledger, these are the main reasons
   to use RDS.

## Saving money

Stop the instance when you're not demoing it (**Instance state → Stop**). Release the Elastic IP
if you stop for a long time, because an unattached Elastic IP can be billed.
