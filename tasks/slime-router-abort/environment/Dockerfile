FROM python:3.12-slim-bookworm@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
# Freeze OS package selection as well as the base filesystem and Python wheels.
RUN sed -i \
    -e 's|http://deb.debian.org/debian-security|https://snapshot.debian.org/archive/debian-security/20261002T000000Z|g' \
    -e 's|http://deb.debian.org/debian|https://snapshot.debian.org/archive/debian/20261002T000000Z|g' \
    /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Check-Valid-Until=false update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /opt/task-requirements.txt
RUN pip install --no-cache-dir --require-hashes -r /opt/task-requirements.txt
COPY repo/ /workspace/
WORKDIR /workspace
RUN git init -q && git add . && git -c user.name=Benchmark -c user.email=benchmark@localhost commit -qm baseline
