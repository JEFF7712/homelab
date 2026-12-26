# reel-renderer: generic GPU runtime for Remotion reel renders (node 24,
# pnpm, nixpkgs Chromium, ffmpeg-full, sox, fonts). No project code; jobs
# bring their own project directory (docs/runbooks/reels.md).
#
# Built by service_release with network (build_network): the builder stage
# realises env.nix from the binary cache at a pinned nixpkgs revision, so the
# image is the same closure on every build. Zot answers a layer's final PUT
# only after hashing it, and multi-GiB layers time out on the NAS, so the
# closure is packed into layers of at most about 900 MB.
ARG NIX_BASE=registry.rupan.dev/upstream/docker.io/nixos/nix:2.36.1@sha256:c6d705b3a31501522d4492c4c136d785618a593ea0f30a6be1cbf3e5d8e0fc90

FROM ${NIX_BASE} AS builder
RUN printf 'experimental-features = nix-command\nsandbox = false\nmax-jobs = 4\n' >> /etc/nix/nix.conf
COPY env.nix reel-job.sh pack-layers.sh /build/
RUN nix-build /build/env.nix -o /build/env \
  && nix-build /build/env.nix -A ldLibraries -o /build/ldlib \
  && nix-build /build/env.nix -A fonts -o /build/fonts.conf \
  && nix-build /build/env.nix -A nixLd -o /build/nix-ld \
  && bash /build/pack-layers.sh /layers /build/env /build/ldlib /build/fonts.conf /build/nix-ld
# Fixed paths the image's environment names; each points into the closure.
RUN set -eu; r=/rootfs; \
  mkdir -p $r/bin $r/usr/bin $r/lib64 $r/etc/fonts $r/etc/ssl/certs $r/opt/reel $r/tmp $r/work; \
  chmod 1777 $r/tmp; \
  ln -s "$(readlink -f /build/env)" $r/opt/reel/env; \
  ln -s "$(readlink -f /build/ldlib)/lib" $r/opt/reel/lib; \
  ln -s "$(readlink -f /build/nix-ld)/libexec/nix-ld" $r/lib64/ld-linux-x86-64.so.2; \
  ln -s "$(readlink -f /build/ldlib)/lib/ld-linux-x86-64.so.2" $r/opt/reel/ld.so; \
  ln -s /opt/reel/env/bin/bash $r/bin/sh; \
  ln -s /opt/reel/env/bin/bash $r/bin/bash; \
  ln -s /opt/reel/env/bin/env $r/usr/bin/env; \
  ln -s "$(readlink -f /build/fonts.conf)" $r/etc/fonts/fonts.conf; \
  ln -s /opt/reel/env/etc/ssl/certs/ca-bundle.crt $r/etc/ssl/certs/ca-certificates.crt; \
  printf 'root:x:0:0:root:/root:/bin/sh\nrender:x:1000:1000:render:/tmp/home:/bin/sh\nnobody:x:65534:65534:nobody:/:/bin/sh\n' > $r/etc/passwd; \
  printf 'root:x:0:\nrender:x:1000:\nnobody:x:65534:\n' > $r/etc/group; \
  test -x /build/env/bin/chromium && test -x /build/env/bin/ffmpeg && test -x /build/env/bin/node \
  && /build/env/bin/ffmpeg -hide_banner -filters 2>/dev/null | grep -q rubberband

FROM scratch
COPY --from=builder /layers/0/ /
COPY --from=builder /layers/1/ /
COPY --from=builder /layers/2/ /
COPY --from=builder /layers/3/ /
COPY --from=builder /layers/4/ /
COPY --from=builder /layers/5/ /
COPY --from=builder /rootfs/ /
ENV PATH=/opt/reel/env/bin \
    HOME=/tmp/home \
    LANG=C.UTF-8 \
    TZ=UTC \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    FONTCONFIG_FILE=/etc/fonts/fonts.conf \
    NIX_LD=/opt/reel/ld.so \
    NIX_LD_LIBRARY_PATH=/opt/reel/lib \
    REEL_BROWSER=/opt/reel/env/bin/chromium \
    REEL_GL=angle-egl
USER 1000:1000
WORKDIR /work
ENTRYPOINT ["/opt/reel/env/bin/reel-job"]
