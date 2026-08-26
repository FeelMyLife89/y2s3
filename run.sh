#!/usr/bin/env bash
# Запуск веб-интерфейса yt2s3
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  echo "Создаю виртуальное окружение…"
  python3 -m venv .venv
  .venv/bin/pip install -q -U pip
  .venv/bin/pip install -q -r requirements.txt
fi

if [ ! -f .env ]; then
  echo "Нет файла .env — скопируйте .env.example и заполните доступы к S3:"
  echo "  cp .env.example .env"
  exit 1
fi

exec .venv/bin/python -m uvicorn app.main:app --host "${HOST:-127.0.0.1}" --port "${PORT:-8000}" --reload
