#!/bin/sh
set -eu
python -c 'from app import initialize_database; initialize_database()'
exec gunicorn --bind 0.0.0.0:8000 --workers 2 --threads 4 --timeout 90 --access-logfile - --error-logfile - app:app
