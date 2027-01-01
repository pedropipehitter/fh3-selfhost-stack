# The official n8n image no longer ships a package manager. It is still Alpine
# and keeps its package database, so borrowing apk from the matching Alpine
# release lets us add packages the normal way. Keep the version below in step
# with n8n's own
# (`docker run --rm --entrypoint cat n8nio/n8n:<version> /etc/alpine-release`). git and ssh are already included.
FROM alpine:3.25 AS alpine

FROM n8nio/n8n:3.7.9

USER root

COPY --from=alpine /sbin/apk /sbin/apk
COPY --from=alpine /usr/lib/libapk.so* /usr/lib/

RUN apk add --no-cache rsync curl

RUN set -eu; \
    GH_VERSION=2.108.0; \
    case "$(uname -m)" in \
      x86_64)  arch=amd64 ;; \
      aarch64) arch=arm64 ;; \
      *) echo "unsupported CPU: $(uname -m)" >&2; exit 1 ;; \
    esac; \
    name="gh_${GH_VERSION}_linux_${arch}"; \
    url="https://github.com/cli/cli/releases/download/v${GH_VERSION}"; \
    mkdir /tmp/gh; cd /tmp/gh; \
    wget -q "${url}/${name}.tar.gz" "${url}/gh_${GH_VERSION}_checksums.txt"; \
    grep " ${name}.tar.gz\$" "gh_${GH_VERSION}_checksums.txt" | sha256sum -c -; \
    tar -xzf "${name}.tar.gz"; \
    mv "${name}/bin/gh" /usr/local/bin/gh; \
    rm -rf /tmp/gh

USER node
