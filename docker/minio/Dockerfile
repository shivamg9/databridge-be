# MinIO no longer publishes container images (since October 2025) and its repositories are archived.
# For local development we build the last release from the official source. Production should use a
# maintained S3-compatible store; the backend only speaks the S3 API.
FROM golang:1.24-alpine AS build
ARG MINIO_VERSION=RELEASE.2025-10-15T17-29-55Z
ARG MC_VERSION=RELEASE.2025-08-13T08-35-41Z
RUN apk add --no-cache git
ENV CGO_ENABLED=0 GOTOOLCHAIN=auto
RUN git clone --depth 1 --branch "${MINIO_VERSION}" https://github.com/minio/minio /src/minio \
 && cd /src/minio && go build -trimpath -ldflags "-s -w" -o /out/minio .
RUN git clone --depth 1 --branch "${MC_VERSION}" https://github.com/minio/mc /src/mc \
 && cd /src/mc && go build -trimpath -ldflags "-s -w" -o /out/mc .

FROM alpine:3.20
RUN apk add --no-cache ca-certificates && adduser -D -u 10002 minio && mkdir /data && chown minio /data
COPY --from=build /out/minio /out/mc /usr/bin/
USER minio
EXPOSE 9000 9001
ENTRYPOINT ["/usr/bin/minio"]
