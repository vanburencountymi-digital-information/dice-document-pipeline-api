
# Scope (see ADR 0007 for the Java version call, and implementation_plan.md's
# Decisions for why Docker is staged this way): the Django app, veraPDF for the
# precheck/postcheck stages, and Java + the `opendataloader-pdf` pip package
# (in requirements.txt) for the ocr stage, running Accessure's jar (ADR 0045).
#
# Deliberately NOT here: the OpenDataLoader hybrid AI backend
# (`opendataloader-pdf-hybrid`, ADR 0004's "--hybrid docling-fast") or Docling's
# model weights — that server needs PyTorch/Docling, which don't ship
# musl/Alpine wheels, so it lives in its own glibc-based image
# (Dockerfile.opendataloader-hybrid) and its own docker-compose service
# instead of fighting this image's Alpine base. See ADR 0004's Consequences.
#
# Run via docker-compose (app + Postgres — see docker-compose.yml):
#   docker compose up --build
#
# Run this image alone with its default command (gunicorn), as a deploy does — point
# DATABASE_URL at a reachable Postgres, as every real deploy sets it:
#   docker build -t dice-document-pipeline-api .
#   docker run -p 8000:8000 --env-file .env -e DATABASE_URL=postgres://... dice-document-pipeline-api

# ---- Stage 1: install veraPDF via its own unattended installer -------------
FROM eclipse-temurin:21-jdk-alpine AS verapdf-installer
ARG VERAPDF_VERSION=1.30
ARG VERAPDF_MINOR_VERSION=2
WORKDIR /tmp
COPY verapdf-install.xml .
RUN wget -O verapdf-installer.zip \
        "https://software.verapdf.org/releases/${VERAPDF_VERSION}/verapdf-greenfield-${VERAPDF_VERSION}.${VERAPDF_MINOR_VERSION}-installer.zip" \
    && unzip verapdf-installer.zip \
    && java -jar "verapdf-greenfield-${VERAPDF_VERSION}.${VERAPDF_MINOR_VERSION}/verapdf-izpack-installer-${VERAPDF_VERSION}.${VERAPDF_MINOR_VERSION}.jar" verapdf-install.xml

# ---- Stage 2: a minimal Java 21 runtime, just the modules veraPDF needs ----
# Same module list veraPDF's own Dockerfile uses (veraPDF/veraPDF-apps).
FROM eclipse-temurin:21-jdk-alpine AS jre-builder
RUN "$JAVA_HOME/bin/jlink" \
        --add-modules java.base,java.compiler,java.logging,java.xml,jdk.crypto.ec,java.desktop,jdk.management \
        --strip-debug --no-man-pages --no-header-files --compress=2 \
        --output /javaruntime

# ---- Final: Python 3.12 + the Java 21 JRE + veraPDF ------------------------
# Alpine throughout on purpose: the JRE above is built against musl libc
# (Alpine), and copying musl-linked binaries into a glibc image like
# python:3.12-slim can break at runtime. Staying on Alpine for the final
# stage avoids that mismatch.
FROM python:3.12-alpine

# ADR 0012 — the nearest git tag at build time, passed in by `make build`
# (`git describe --tags --abbrev=0`). Read by config/settings.py as PIPELINE_VERSION.
ARG PIPELINE_VERSION=0.0.0

ENV JAVA_HOME=/opt/java/openjdk \
    PATH="/opt/java/openjdk/bin:/opt/verapdf:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIPELINE_VERSION=${PIPELINE_VERSION}

COPY --from=jre-builder /javaruntime $JAVA_HOME
COPY --from=verapdf-installer /opt/verapdf /opt/verapdf

WORKDIR /app

# PyMuPDF's compiled extension (`_extra.so`) dynamically links libstdc++.so.6, which
# Alpine doesn't ship by default — unlike pikepdf's musllinux wheel, which statically
# links its own C++ runtime. Without this, `import pymupdf` fails at container startup
# with "Error loading shared library libstdc++.so.6: No such file or directory".
RUN apk add --no-cache libstdc++

# `pg_dump` for the nightly database dump (`manage.py backup_database`, DIC-2540). Must be at
# least as new as the server's Postgres version (docker-compose.yml's `db` image).
RUN apk add --no-cache postgresql18-client

# Tesseract and its orientation data: page_orientation turns sideways scans upright (ADR 0052).
RUN apk add --no-cache tesseract-ocr tesseract-ocr-data-osd

# Carlito (open font, same letter widths as Calibri): lets font_repair recover text for
# Calibri fonts that lost their character table (DIC-2484). Without it that repair is skipped.
RUN apk add --no-cache font-carlito

COPY requirements.txt .
RUN pip install -r requirements.txt

# opendataloader-pdf 2.6.0 has no tagged-pdf output, so run Accessure's CLI jar (which
# bundles the same core and takes the same options) in place of the package's jar (ADR 0045).
# Not `ADD --checksum`: Cloud Build's Docker builder is too old for it.
RUN jar=/usr/local/lib/python3.12/site-packages/opendataloader_pdf/jar/opendataloader-pdf-cli.jar \
    && wget -qO "$jar" https://github.com/opendataloader-project/opendataloader-pdf-accessure/releases/download/v1.0.1/opendataloader-pdf-accessure-1.0.1-shaded.jar \
    && echo "627fd2ace92a332c0491b1c4e9e0cd5e25f340950f773968077838919dfe773b  $jar" | sha256sum -c - \
    && chmod 644 "$jar"

# Created before the COPY block below (not after) so --chown can reference it: the app
# user needs to own its own source tree, not just /app/media and /app/remediation/migrations
# (the two paths docker-compose.yml separately bind-mounts writable). Without this, any
# runtime write under an unmounted app path — e.g. check_ocr_regression's diff_history/
# report output under remediation/tests/ — hits a PermissionError, since a plain COPY
# with no --chown leaves files root-owned regardless of the later USER directive.
RUN addgroup -g 1000 app && adduser -D -u 1000 -G app app

COPY --chown=app:app manage.py .
COPY --chown=app:app config/ ./config/
COPY --chown=app:app accounts/ ./accounts/
COPY --chown=app:app api/ ./api/
COPY --chown=app:app backfill/ ./backfill/
COPY --chown=app:app common/ ./common/
COPY --chown=app:app remediation/ ./remediation/

# Gathers static files (the admin's CSS/JS) into /app/staticfiles for WhiteNoise to serve
# (ADR 0021). Runs before `USER app`, since the app user can't create directories in /app.
# SECRET_KEY and DATABASE_URL have no defaults in settings, so this one build step gets
# throwaway values — collectstatic never uses the key or connects to the database, and
# neither value is baked into the image's environment.
RUN SECRET_KEY=collectstatic-only DATABASE_URL=postgres://unused@localhost/unused \
    python manage.py collectstatic --noinput

USER app

EXPOSE 8000
# Cloud Run's recommended starting point: one process with 8 threads, bound to the port
# Cloud Run provides in $PORT (8000 when run elsewhere). `--timeout 0` turns off gunicorn's
# own worker timeout and leaves request timeouts to Cloud Run. Tune without rebuilding via
# gunicorn's GUNICORN_CMD_ARGS env var, e.g. more workers on a multi-CPU instance.
CMD exec gunicorn config.wsgi:application --bind "0.0.0.0:${PORT:-8000}" --workers 1 --threads 8 --timeout 0 --access-logfile -
