# song-timeline: All-In-One on CUDA 12.6 (torch 2.6, NATTEN 0.17.5).
# Built by service_release with network (build_network): the builder stage
# verifies every wheel against requirements.txt hashes, builds madmom from a
# pinned commit and antlr4 from its hashed sdist with hashed build tools,
# and fetches the pinned weights. The runtime installs offline from that
# wheelhouse.
ARG PYTHON_BASE=registry.rupan.dev/upstream/docker.io/library/python:3.12-slim-bookworm@sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258

FROM ${PYTHON_BASE} AS builder
RUN apt-get update \
  && apt-get install -y --no-install-recommends gcc g++ git ca-certificates \
  && rm -rf /var/lib/apt/lists/*
COPY requirements-build.txt requirements.txt /build/
RUN pip install --no-cache-dir --require-hashes -r /build/requirements-build.txt
# Hash-checked download of every runtime wheel and sdist, then wheels for the
# sdists (antlr4) without build isolation, so only hashed tools build them.
RUN pip download --no-cache-dir --require-hashes --no-deps --dest /dl \
    --extra-index-url https://download.pytorch.org/whl/cu126 \
    --find-links https://github.com/SHI-Labs/NATTEN/releases/expanded_assets/v0.17.5 \
    -r /build/requirements.txt \
  && mkdir /wheels \
  && mv /dl/*.whl /wheels/ \
  && for sdist in /dl/*.tar.gz; do \
       [ -e "$sdist" ] || continue; \
       pip wheel --no-cache-dir --no-deps --no-build-isolation -w /wheels "$sdist"; \
     done
# madmom has no wheel for current Python: build it from pinned commits of the
# library and its models submodule (git checks the commit hashes).
ARG MADMOM_COMMIT=27f032e8947204902c675e5e341a3faf5dc86dae
ARG MADMOM_MODELS_COMMIT=7e3dc1b0cad499792767074d03c38b194b9b0a79
RUN git init -q /src/madmom \
  && git -C /src/madmom fetch -q --depth 1 https://github.com/CPJKU/madmom.git "$MADMOM_COMMIT" \
  && git -C /src/madmom checkout -q FETCH_HEAD \
  && test "$(git -C /src/madmom rev-parse HEAD)" = "$MADMOM_COMMIT" \
  && rm -rf /src/madmom/madmom/models \
  && git init -q /src/madmom/madmom/models \
  && git -C /src/madmom/madmom/models fetch -q --depth 1 https://github.com/CPJKU/madmom_models.git "$MADMOM_MODELS_COMMIT" \
  && git -C /src/madmom/madmom/models checkout -q FETCH_HEAD \
  && test "$(git -C /src/madmom/madmom/models rev-parse HEAD)" = "$MADMOM_MODELS_COMMIT" \
  && pip wheel --no-cache-dir --no-deps --no-build-isolation -w /wheels /src/madmom
COPY fetch_weights.py /build/
RUN python /build/fetch_weights.py /models /separation

FROM ${PYTHON_BASE}
RUN apt-get update \
  && apt-get install -y --no-install-recommends ffmpeg \
  && rm -rf /var/lib/apt/lists/*
# One layer per group of about 1 GiB or less: zot hashes each pushed blob
# before it answers the final upload request, and a single 5 GiB layer took
# longer than Docker waits for that answer (pipeline 23041). The last step
# installs the rest and resolves dependencies against what is installed.
RUN --mount=type=bind,from=builder,source=/wheels,target=/wheels \
  pip install --no-cache-dir --no-index --no-deps /wheels/nvidia_cudnn_cu12-*.whl
RUN --mount=type=bind,from=builder,source=/wheels,target=/wheels \
  pip install --no-cache-dir --no-index --no-deps \
    /wheels/nvidia_cublas_cu12-*.whl /wheels/nvidia_nvjitlink_cu12-*.whl \
    /wheels/nvidia_cuda_nvrtc_cu12-*.whl
RUN --mount=type=bind,from=builder,source=/wheels,target=/wheels \
  pip install --no-cache-dir --no-index --no-deps \
    /wheels/nvidia_cusparse_cu12-*.whl /wheels/nvidia_cusparselt_cu12-*.whl \
    /wheels/nvidia_cufft_cu12-*.whl
RUN --mount=type=bind,from=builder,source=/wheels,target=/wheels \
  pip install --no-cache-dir --no-index --no-deps \
    /wheels/nvidia_cusolver_cu12-*.whl /wheels/nvidia_curand_cu12-*.whl \
    /wheels/nvidia_nccl_cu12-*.whl /wheels/nvidia_cuda_runtime_cu12-*.whl \
    /wheels/nvidia_cuda_cupti_cu12-*.whl /wheels/nvidia_nvtx_cu12-*.whl
RUN --mount=type=bind,from=builder,source=/wheels,target=/wheels \
  pip install --no-cache-dir --no-index --no-deps /wheels/triton-*.whl
RUN --mount=type=bind,from=builder,source=/wheels,target=/wheels \
  pip install --no-cache-dir --no-index --no-deps /wheels/torch-*.whl
# basic-pitch declares TensorFlow, which overrides.txt leaves out (it runs
# its ONNX model), so it installs without dependency resolution.
RUN --mount=type=bind,from=builder,source=/wheels,target=/wheels \
  pip install --no-cache-dir --no-index --find-links /wheels \
    $(ls /wheels/*.whl | grep -v '/basic_pitch-') \
  && pip install --no-cache-dir --no-index --no-deps /wheels/basic_pitch-*.whl
COPY --from=builder /models /models
# One layer per separation checkpoint (0.7 and 0.4 GiB), each under 1 GiB.
COPY --from=builder /separation/BS-Roformer-SW.ckpt /models/separation/
COPY --from=builder /separation/MDX23C-DrumSep-aufr33-jarredou.ckpt /models/separation/
COPY --from=builder /separation/*.yaml /models/separation/
WORKDIR /app
COPY timeline.py jobs.py eventstreams.py groove.py natten_compat.py analyzer.py separate.py server.py /app/
COPY uvr /app/uvr
ENV PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    TORCH_HOME=/models/torch \
    HF_HUB_OFFLINE=1 \
    MPLCONFIGDIR=/tmp/matplotlib \
    NUMBA_CACHE_DIR=/tmp/numba
USER 1000:1000
# The event-stream models load offline from the baked files.
RUN cd /app && python -c "import basic_pitch.inference, onnxruntime, separate; \
from demucs.pretrained import get_model; get_model('htdemucs_6s'); \
separate.Separator.drumsep('cpu'); separate.Separator.roformer('cpu')"
EXPOSE 8890
ENTRYPOINT ["python", "/app/server.py"]
