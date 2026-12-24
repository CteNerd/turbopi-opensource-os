# Isolated Python 3.11 test environment (decision P28; review R21).
# Build once (network needed only here), then run tests with --network none.
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
# minisign (Debian package, owner-approved 2026-12-24 for ADR-0007 release verification tests): the vetted verifier the library calls.
RUN apt-get update && apt-get install -y --no-install-recommends minisign && rm -rf /var/lib/apt/lists/*
COPY requirements-test.txt /tmp/requirements-test.txt
RUN pip install -r /tmp/requirements-test.txt && useradd -m -u 1000 tester
USER tester
WORKDIR /work
