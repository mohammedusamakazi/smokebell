# One image for SmokeBell's own services: exporter, alert inbox and stand-in model.
FROM python:3.12.16-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv
RUN useradd --create-home --uid 10001 smokebell
COPY requirements.txt ./
RUN pip install -r requirements.txt
COPY catalogue/ catalogue/
COPY smokebell/ smokebell/
COPY testbed/ testbed/
USER smokebell
