FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09

ARG APT_MIRROR=""
ARG GO_TARBALL_URL="https://go.dev/dl/go1.23.4.linux-amd64.tar.gz"
ARG GO_TARBALL_SHA256="6924efde5de86fe277676e929dc9917d466efa02fb934197bc2eba35d5680971"
ARG PYMYSQL_VERSION="1.1.1"

ENV DEBIAN_FRONTEND=noninteractive \
    TZ=UTC \
    LANG=C.UTF-8 \
    PATH="/usr/local/go/bin:${PATH}" \
    CGO_ENABLED=0 \
    GOTOOLCHAIN=local \
    PYTHONPATH=/app/orbita

RUN if [ -n "$APT_MIRROR" ]; then \
      sed -i "s|http://archive.ubuntu.com/ubuntu|http://$APT_MIRROR/ubuntu|g; s|http://security.ubuntu.com/ubuntu|http://$APT_MIRROR/ubuntu|g" /etc/apt/sources.list.d/ubuntu.sources; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl python3 python3-pip tzdata procps jq git make netcat-openbsd postgresql-client \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m pip install --no-cache-dir --break-system-packages "pymysql==${PYMYSQL_VERSION}"

RUN curl -fsSL "$GO_TARBALL_URL" -o /tmp/go.tgz \
    && echo "${GO_TARBALL_SHA256}  /tmp/go.tgz" | sha256sum -c - \
    && tar -C /usr/local -xzf /tmp/go.tgz \
    && rm /tmp/go.tgz \
    && go version

WORKDIR /app/orbita

COPY bootstrap/ /app/orbita/bootstrap/
COPY contract/ /app/orbita/contract/
COPY legacy/ /app/orbita/legacy/
COPY data/ /app/orbita/data/
COPY instruction.md /app/orbita/TASK.md

# Dependencies are vendored under bootstrap/vendor, so all Go builds work offline with no module download.
RUN chmod -R a+rX /app/orbita

ENV GOPROXY=off

CMD ["sleep", "infinity"]
