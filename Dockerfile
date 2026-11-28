FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8080 \
    PIP_DEFAULT_TIMEOUT=120

WORKDIR /app
COPY requirements.txt .
RUN printf 'openssl_conf = c\n[c]\nssl_conf = s\n[s]\nsystem_default = d\n[d]\nGroups = X25519:P-256\n' > /tmp/ossl.cnf \
 && OPENSSL_CONF=/tmp/ossl.cnf pip install -r requirements.txt \
 && rm /tmp/ossl.cnf

COPY fleetpulse ./fleetpulse
COPY main.py .

RUN useradd --create-home --uid 10001 fleetpulse
USER fleetpulse

EXPOSE 8080
CMD ["python", "-m", "fleetpulse"]