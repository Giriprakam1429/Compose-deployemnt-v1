# Cloud Vault — Docker Compose + Amazon Aurora + S3

A two-container web application that uses your **existing AWS infrastructure**.
Users can create accounts, sign in, upload files, view their own uploaded files
and download them. Profiles, password hashes and file metadata are persisted
in Aurora; file contents are stored in S3, not inside a Docker volume or Aurora.

## Architecture

```text
Browser
  |
  | HTTP :8080 (or HTTPS via your existing load balancer / reverse proxy)
  v
Frontend container (Nginx + HTML/CSS/JS)
  |
  | /api/* via Docker internal network
  v
Backend container (Flask + Gunicorn)
  |                             |
  | SQL over verified TLS        | HTTPS + IAM credentials
  v                             v
Aurora writer endpoint          Private S3 bucket
(MySQL or PostgreSQL)           (uploaded file content)
```

Downloads redirect to a short-lived (5 minute) S3 presigned URL after the
backend verifies the file belongs to the signed-in user.

## Project structure

```text
cloud-vault/
├── compose.yaml
├── .env.example
├── .gitignore
├── README.md
├── frontend/
│   ├── Dockerfile
│   ├── nginx.conf
│   ├── index.html
│   ├── styles.css
│   └── app.js
├── backend/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── start.sh
│   └── app.py
├── db/
│   ├── README.md
│   └── iam-s3-policy.json
└── certs/
    └── README.md
```

The database is intentionally not defined as a Compose service. Aurora is
already deployed and managed outside Docker. The backend automatically
creates its two tables in the database you specify.

## 1. Configure your existing AWS resources

- EC2 (or another Docker host with access to Aurora and S3) with Docker Engine
  and Docker Compose v2 installed.
- Use the **Aurora cluster writer endpoint**, not the reader endpoint.
- Create an application database, e.g. `cloudvault`, and a dedicated application
  database user that can create tables and perform SELECT, INSERT, UPDATE and
  DELETE on its tables. Do not use the cluster administrator credentials.
- Permit inbound TCP 3306 (Aurora MySQL) or TCP 5432 (Aurora PostgreSQL) on the
  Aurora security group from the EC2 security group. The host must have VPC
  routing and DNS access to the cluster.
- Use an existing S3 bucket in your chosen AWS region. Keep public access
  blocked. Prefer attaching an IAM role to the EC2 instance with the example
  policy in `db/iam-s3-policy.json`, replacing the bucket and prefix.
- If bucket encryption uses a customer-managed KMS key, also configure the
  required KMS permissions and key policy for uploads/downloads of objects.
- Allow your Docker host outbound HTTPS to S3 (via S3 VPC endpoint or
  appropriate egress). For an EC2 instance role on a bridge network, configure
  IMDSv2 and an appropriate response hop limit (commonly 2 for containers).
- Permit app port 8080 from your test client or load balancer only.

## 2. Prepare the environment and CA certificate

From the extracted `cloud-vault` folder:

```bash
cp .env.example .env
python3 -c 'import secrets; print(secrets.token_hex(32))'
```

Copy the generated value into `SECRET_KEY` in `.env`.

Download the Amazon RDS global CA bundle from AWS:

```bash
curl -fL https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem -o certs/global-bundle.pem
chmod 644 certs/global-bundle.pem
```

If your Docker host has restricted internet access, download the bundle from
a trusted machine and copy it into `certs/global-bundle.pem`. The backend
requires the CA to verify Aurora's TLS certificate and hostname.

Edit `.env`:

| Variable | Example |
|---|---|
| APP_PORT | 8080 |
| DB_ENGINE | aurora-mysql or aurora-postgresql |
| DB_HOST | mycluster.cluster-xxxxxxxx.ap-south-1.rds.amazonaws.com |
| DB_PORT | 3306 for MySQL, 5432 for PostgreSQL |
| DB_NAME | cloudvault |
| DB_USER | cloudvault_app |
| DB_PASSWORD | your database password |
| DB_CA | /certs/global-bundle.pem |
| AWS_DEFAULT_REGION | ap-south-1 (your bucket region) |
| S3_BUCKET | your-private-bucket |
| S3_PREFIX | cloud-vault (match IAM policy) |
| SECRET_KEY | your generated secret |
| COOKIE_SECURE | false for private HTTP testing; true for HTTPS |

The values in the example file are placeholders. Keep the database password
single-quoted in .env to prevent Docker Compose variable interpolation; escape
embedded single quotes according to Compose env-file syntax. Restrict .env
permissions: `chmod 600 .env`. Avoid sharing or committing it. Keep the
default database and S3 prefix short.

The AWS SDK uses its normal credential provider chain. With an EC2 instance
role you do not need access keys. If testing from a workstation without a
role, you can temporarily populate the optional AWS variables in .env.

## 3. Build and start

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f backend
```

Once healthy, open:

- local machine: http://localhost:8080
- AWS EC2: http://YOUR-EC2-ADDRESS:8080 (private/test access only)
- for HTTPS: your existing HTTPS endpoint; set COOKIE_SECURE=true and recreate
  the backend after changing it.

The backend is not published to the host. The frontend proxies API requests to
the backend over the Compose network, so no separate public backend URL or
CORS setup is needed.

## 4. Test the full flow

1. Visit the frontend and choose **Create account**.
2. Enter name, email and a password (at least eight characters).
3. Choose a file (up to 10 MiB) and click **Upload file**.
4. Confirm the file appears under My files and download it.
5. Sign out and sign in again; your uploaded file should still appear.
6. In the AWS S3 console verify an object under
   `cloud-vault/<user-uuid>/<file-uuid>`.
7. In Aurora, verify the application tables with your SQL client:

```sql
SELECT id, name, email, created_at FROM vault_users;
SELECT id, user_id, name, s3_key, size, created_at FROM vault_files;
```

Health check (checks database connection, not S3):

```bash
curl http://localhost:8080/api/health
```

Expected: `{"database":"connected","status":"healthy"}`.

## API

All mutating requests require the CSRF token from GET /api/session, sent in
the X-CSRF-Token header with the browser session cookie.

| Method | Path | Purpose |
|---|---|---|
| GET | /api/health | Backend/Aurora health |
| GET | /api/session | Current user and CSRF token |
| POST | /api/register | Create Aurora user record |
| POST | /api/login | Authenticate |
| POST | /api/logout | Clear session |
| GET | /api/files | List current user's file records |
| POST | /api/files | Multipart upload (field name: file) |
| GET | /api/files/:id/download | Authorized S3 download redirect |

## Common troubleshooting

| Symptom | Check |
|---|---|
| Backend keeps restarting | `docker compose logs backend`; verify .env, CA bundle, DB exists and credentials work. |
| Aurora timeout | VPC/subnets/routing, security groups, writer endpoint and selected port. |
| TLS error | Current CA bundle, readable file, actual cluster endpoint (not IP). |
| Access denied from S3 | EC2 role, bucket/region/prefix, bucket policy, KMS key policy if applicable. |
| SDK cannot locate credentials | IAM role attached and reachable IMDSv2, or temporary credential configuration. |
| Frontend cannot load | `docker compose ps`, port mapping, host firewall/security group, backend health. |
| Sign-in loops | COOKIE_SECURE=true requires browser HTTPS. Keep false only for trusted HTTP testing. |
| File larger than 10 MiB | The application rejects it intentionally. |

Stop containers:

```bash
docker compose down
```

Rebuild after a change:

```bash
docker compose up -d --build
```

Neither command deletes your existing AWS database or S3 bucket.

## Deployment notes and limitations

This is a functional learning/demo starter, not a hardened production service.
Before exposing it publicly, enforce HTTPS, use secure cookies, introduce
rate-limits for login, signup and uploads, implement account recovery/email
verification, monitor costs and storage usage, scan or quarantine untrusted
uploads if appropriate, and use managed secrets. Do not upload sensitive data
over plain HTTP. Use migrations (e.g. Alembic) for future schema changes;
startup create_all only creates missing tables. Add reconciliation for S3
objects that have no database record (e.g. if the DB metadata commit fails).
The service does not implement file deletion, quotas or admin functionality.

Dependencies are bounded by major/minor compatibility ranges rather than
locked to exact builds. Before production deploy, lock and scan dependencies
and pin container image digests.

This package has source and syntax/configuration checks; actual builds,
AWS connectivity, TLS, IAM and end-to-end deployment must be tested in your
environment.
