import os
import secrets
import time
import uuid
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import quote

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from flask import Flask, jsonify, request, session, redirect
from sqlalchemy import String, Integer, DateTime, ForeignKey, create_engine, select, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError, IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from werkzeug.security import generate_password_hash, check_password_hash

def required(name):
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"Missing environment variable: {name}")
    return value

secret = required("SECRET_KEY")
if len(secret) < 32 or secret.startswith("replace-"):
    raise RuntimeError("Set SECRET_KEY to a randomly generated value (32+ characters).")
app = Flask(__name__)
app.config.update(
    SECRET_KEY=secret,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "true").lower() == "true",
    MAX_CONTENT_LENGTH=11 * 1024 * 1024,
)

db_type = required("DB_ENGINE")
ca_path = os.getenv("DB_CA", "/certs/global-bundle.pem")
if not Path(ca_path).is_file():
    raise RuntimeError("RDS CA bundle missing: see README.md.")
if db_type == "aurora-mysql":
    driver, default_port = "mysql+pymysql", 3306
    connect_args = {"ssl_ca": ca_path, "ssl_verify_cert": True, "ssl_verify_identity": True, "connect_timeout": 5}
elif db_type == "aurora-postgresql":
    driver, default_port = "postgresql+psycopg2", 5432
    connect_args = {"sslmode": "verify-full", "sslrootcert": ca_path, "connect_timeout": 5}
else:
    raise RuntimeError("DB_ENGINE must be aurora-mysql or aurora-postgresql.")

database_url = URL.create(
    drivername=driver, username=required("DB_USER"), password=required("DB_PASSWORD"),
    host=required("DB_HOST"), port=int(os.getenv("DB_PORT", default_port)),
    database=required("DB_NAME"),
    query={"charset": "utf8mb4"} if db_type == "aurora-mysql" else {},
)
engine = create_engine(database_url, pool_pre_ping=True, pool_recycle=300,
                       pool_size=5, max_overflow=5, connect_args=connect_args)
DB = sessionmaker(bind=engine, expire_on_commit=False)
bucket = required("S3_BUCKET")
prefix = os.getenv("S3_PREFIX", "cloud-vault").strip("/")
if not prefix:
    raise RuntimeError("S3_PREFIX must be non-empty.")
region = required("AWS_DEFAULT_REGION")
s3 = None

def s3_client():
    global s3
    if s3 is None:
        s3 = boto3.client("s3", region_name=region, config=Config(
            signature_version="s3v4", connect_timeout=5, read_timeout=30,
            retries={"max_attempts": 2, "mode": "standard"}))
    return s3

def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)

class Base(DeclarativeBase):
    pass

class User(Base):
    __tablename__ = "vault_users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    email: Mapped[str] = mapped_column(String(254), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

class UploadedFile(Base):
    __tablename__ = "vault_files"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("vault_users.id"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    s3_key: Mapped[str] = mapped_column(String(512), unique=True, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

def initialize_database():
    for attempt in range(8):
        try:
            Base.metadata.create_all(engine)
            return
        except SQLAlchemyError:
            app.logger.exception("Database initialization failed (attempt %s)", attempt + 1)
            if attempt == 7:
                raise
            time.sleep(5)

def error(message, status=400):
    return jsonify(error=message), status

@app.errorhandler(413)
def too_large(_):
    return error("File exceeds the upload limit.", 413)

@app.errorhandler(SQLAlchemyError)
def database_failure(exc):
    app.logger.exception("Database request failed", exc_info=exc)
    return error("Database temporarily unavailable.", 503)

@app.errorhandler(ClientError)
@app.errorhandler(BotoCoreError)
def storage_failure(exc):
    app.logger.exception("S3 request failed", exc_info=exc)
    return error("Storage operation failed. Check backend logs.", 503)

@app.before_request
def protect_mutations():
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        token = session.get("csrf", "")
        provided = request.headers.get("X-CSRF-Token", "")
        if not token or not secrets.compare_digest(token, provided):
            return error("Invalid session token. Refresh the page.", 403)

def require_user(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return error("Please sign in.", 401)
        return fn(*args, **kwargs)
    return wrapped

def user_json(user):
    return {"id": user.id, "name": user.name, "email": user.email}

def file_json(file):
    return {"id": file.id, "name": file.name, "size": file.size,
            "created_at": file.created_at.isoformat() + "Z"}

def sign_in(user):
    session.clear()
    session["user_id"] = user.id
    session["csrf"] = secrets.token_hex(32)
    return jsonify(user=user_json(user), csrf=session["csrf"])

@app.get("/api/health")
def health():
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    return jsonify(status="healthy", database="connected")

@app.get("/api/session")
def get_session():
    session.setdefault("csrf", secrets.token_hex(32))
    with DB() as db:
        user = db.get(User, session["user_id"]) if session.get("user_id") else None
    if user is None:
        session.pop("user_id", None)
    return jsonify(csrf=session["csrf"], user=user_json(user) if user else None)

@app.post("/api/register")
def register():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict) or any(not isinstance(data.get(k), str) for k in ("name", "email", "password")):
        return error("Provide name, email and password.")
    name, email, password = data["name"].strip(), data["email"].strip().lower(), data["password"]
    if not 1 <= len(name) <= 100 or not 3 <= len(email) <= 254 or email.count("@") != 1 or any(c.isspace() for c in email) or not all(email.split("@")):
        return error("Enter a valid name and email address.")
    if not 8 <= len(password) <= 128:
        return error("Password must contain 8–128 characters.")
    user = User(id=str(uuid.uuid4()), name=name, email=email, password_hash=generate_password_hash(password))
    with DB() as db:
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return error("An account with this email already exists.", 409)
    return sign_in(user), 201

@app.post("/api/login")
def login():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict) or any(not isinstance(data.get(k), str) for k in ("email", "password")):
        return error("Provide email and password.")
    email, password = data["email"].strip().lower(), data["password"]
    if len(email) > 254 or not 1 <= len(password) <= 128:
        return error("Invalid email or password.", 401)
    with DB() as db:
        user = db.scalar(select(User).where(User.email == email))
    if not user or not check_password_hash(user.password_hash, password):
        return error("Invalid email or password.", 401)
    return sign_in(user)

@app.post("/api/logout")
def logout():
    session.clear()
    session["csrf"] = secrets.token_hex(32)
    return jsonify(user=None, csrf=session["csrf"])

@app.get("/api/files")
@require_user
def list_files():
    with DB() as db:
        files = db.scalars(select(UploadedFile).where(UploadedFile.user_id == session["user_id"])
                           .order_by(UploadedFile.created_at.desc())).all()
    return jsonify(files=[file_json(f) for f in files])

@app.post("/api/files")
@require_user
def upload_file():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return error("Choose a file.")
    filename = upload.filename.replace("\\", "/").split("/")[-1]
    filename = "".join(c for c in filename if ord(c) >= 32 and ord(c) != 127)
    if not filename or len(filename) > 255:
        return error("File name must contain 1–255 characters.")
    data = upload.stream.read(10 * 1024 * 1024 + 1)
    if len(data) > 10 * 1024 * 1024:
        return error("Maximum file size is 10 MiB.", 413)
    if not data:
        return error("Empty files are not supported.")
    file_id = str(uuid.uuid4())
    user_id = session["user_id"]
    key = f"{prefix}/{user_id}/{file_id}"
    if len(key) > 512:
        return error("S3 prefix is too long.", 500)
    record = UploadedFile(id=file_id, user_id=user_id, name=filename, s3_key=key, size=len(data))
    s3_client().put_object(Bucket=bucket, Key=key, Body=data, ContentType="application/octet-stream")
    with DB() as db:
        db.add(record)
        try:
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            # A lost commit response can be ambiguous. Keep the object for reconciliation.
            app.logger.exception("Metadata commit failed for S3 key %s; reconcile before removing object.", key)
            return error("Upload metadata could not be saved. Contact the administrator.", 503)
    return jsonify(file=file_json(record)), 201

@app.get("/api/files/<file_id>/download")
@require_user
def download_file(file_id):
    with DB() as db:
        file = db.scalar(select(UploadedFile).where(UploadedFile.id == file_id,
                                                   UploadedFile.user_id == session["user_id"]))
    if file is None:
        return error("File not found.", 404)
    url = s3_client().generate_presigned_url("get_object", Params={
        "Bucket": bucket, "Key": file.s3_key,
        "ResponseContentDisposition": "attachment; filename*=UTF-8''" + quote(file.name, safe=""),
        "ResponseContentType": "application/octet-stream",
    }, ExpiresIn=300)
    return redirect(url, code=302)
