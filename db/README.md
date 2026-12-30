# Aurora database

Set DB_ENGINE in .env to aurora-mysql or aurora-postgresql, and set DB_PORT
accordingly. Use a pre-existing database and a dedicated database user.

The backend defines the following schema using SQLAlchemy (backend/app.py).
On startup it runs create_all once before starting Gunicorn, so no manual
SQL import and no database Dockerfile/container are required.

vault_users
- id (UUID string, primary key)
- name
- email (unique, lowercased)
- password_hash (Werkzeug salted password hash)
- created_at (UTC)

vault_files
- id (UUID string, primary key)
- user_id (foreign key to vault_users.id, indexed)
- name (original file name)
- s3_key (unique)
- size (bytes)
- created_at (UTC)

The application stores only file metadata in Aurora. S3 stores file bytes.
See db/iam-s3-policy.json for a sample EC2 role permissions policy for the
matching bucket/prefix. It does not grant permission to list or delete
objects as the application does not need these operations.
