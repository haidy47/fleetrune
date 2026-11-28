FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8080 \
    PIP_DEFAULT_TIMEOUT=120

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY fleetpulse ./fleetpulse
COPY main.py .

RUN useradd --create-home --uid 10001 fleetpulse
USER fleetpulse

EXPOSE 8080
CMD ["python", "-m", "fleetpulse"]