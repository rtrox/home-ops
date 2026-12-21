# ISC Stork server (stork-server and stork-tool) from ISC's Debian package;
# ISC publishes no server image. Built and pushed to
# ghcr.io/rtrox/home-ops/stork-server by .github/workflows/stork-image.yaml,
# run by cluster-apps/mini/network/stork.

# Fetches the signing key of ISC's Cloudsmith repository and checks it against
# the pinned checksum and fingerprint, so a swapped key fails the build. It is
# Cloudsmith's repository key (it signs the repo's InRelease, which carries
# each deb's checksum), pinned on first use after fetching it over TLS; ISC
# doesn't sign the debs separately.
FROM docker.io/library/debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979 AS key
ARG STORK_SIGNER_URL=https://dl.cloudsmith.io/public/isc/stork/gpg.key
ARG STORK_SIGNER_SHA256=ba7714baafbb9764f0645cdf996e297f8fe7bf37d909c912ca593136f1c066dc
ARG STORK_SIGNER_FPR=7AB5064B08F069A1A5CC500C77F64EC28053D1FB
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
 && curl -fsSL -o /isc-stork.asc "${STORK_SIGNER_URL}" \
 && echo "${STORK_SIGNER_SHA256}  /isc-stork.asc" | sha256sum -c - \
 && fpr="$(gpg --batch --show-keys --with-colons /isc-stork.asc | awk -F: '$1 == "fpr" { print $10; exit }')" \
 && test "${fpr}" = "${STORK_SIGNER_FPR}"

FROM docker.io/library/debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
# The full Debian version: upstream version plus ISC's build stamp. The image
# tag is its first three fields (the workflow derives it).
# renovate: datasource=deb depName=isc-stork-server registryUrl=https://dl.cloudsmith.io/public/isc/stork/deb/debian?suite=trixie&components=main&binaryArch=amd64
ARG STORK_VERSION=2.6.2.261214153647
# A fixed UID/GID, so the pod's securityContext can name them. Created before
# the install, so the package's preinst keeps this user instead of adding one.
ARG STORK_UID=1000
ARG STORK_GID=1000

COPY --from=key /isc-stork.asc /usr/share/keyrings/isc-stork.asc
RUN groupadd --system --gid "${STORK_GID}" stork-server \
 && useradd --system --uid "${STORK_UID}" --gid stork-server \
      --home-dir /var/lib/stork-server --no-create-home \
      --shell /usr/sbin/nologin stork-server \
 && apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && echo "deb [signed-by=/usr/share/keyrings/isc-stork.asc] https://dl.cloudsmith.io/public/isc/stork/deb/debian trixie main" \
      > /etc/apt/sources.list.d/isc-stork.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends "isc-stork-server=${STORK_VERSION}" \
 && test -x /usr/bin/stork-server \
 && test -x /usr/bin/stork-tool \
 && rm -rf /var/lib/apt/lists/* /usr/share/man/*

# The package's systemd unit reads these from /etc/stork/server.env; here
# they're defaults the pod can override (it points the UI at a writable copy).
ENV STORK_REST_STATIC_FILES_DIR=/usr/share/stork/www \
    STORK_REST_VERSIONS_URL=https://www.isc.org/versions.json

LABEL org.opencontainers.image.source="https://github.com/rtrox/home-ops" \
      org.opencontainers.image.title="stork-server" \
      org.opencontainers.image.description="ISC Stork server, from ISC's Debian package" \
      org.opencontainers.image.licenses="MPL-2.0"

USER ${STORK_UID}:${STORK_GID}
EXPOSE 8080
ENTRYPOINT ["/usr/bin/stork-server"]
