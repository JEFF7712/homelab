# Shared inference server

Flux owns `gitops/inference/`. One cluster-internal, OpenAI-compatible model
server answers every project that needs a language or vision model: canvas-mcp
handwriting transcription first, then Karakeep tagging and later consumers. No
paid inference is involved, and nothing is exposed outside the cluster.

| Item | Value |
| --- | --- |
| Endpoint | `http://llm.inference.svc.cluster.local:8080/v1` (`/v1/chat/completions`, `/v1/models`) |
| Server | `llama-server` router mode, image `ghcr.io/ggml-org/llama.cpp` server-cuda12 (`registry-sources.yaml`) |
| Models | `qwen3-vl-4b` (Q4_K_M, Q8_0 vision projector, fully on the GPU) |
| Placement | any node labelled `nvidia.com/gpu.present=true`; one whole GPU. Today homelab-04's T1000, since song-timeline holds homelab-05's T600 |
| Storage | NFS PVC `inference/models`, rebuildable, excluded from the NAS backup (`inference-models-*`) |

## How it behaves

A request's `model` field selects a preset in `models.ini`. The router loads it
on first use (tens of seconds, read from NFS), keeps one model loaded at a time
(`--models-max 1`), and unloads it after ten idle minutes, so GPU memory is free
between batches. Weights load straight into GPU memory (`load-mode = none`);
a memory-mapped GGUF stayed resident in host memory and got the server evicted.
The server reserves 4.5 GiB of host memory; it peaked at 3.9 GiB during canvas
transcription batches. The host prompt cache is off
(`cache-ram = 0`): its 8 GiB default grew with every new page image. DRY
sampling (`dry-multiplier = 0.8`) is on by default to stop repetition loops;
a request can override it.

Transcription clients (long page outputs) should send `repeat_penalty: 1.1` and
`repeat_last_n: 256` per request. DRY's default newline breaker lets whole-line
loops through (`&\text{ } \\` rows to the token cap); 1.1 stopped them and
stayed faithful, while 1.15 invented content on a dense integral table (canvas
trials, 2026-12-07). It is not a server default because short structured
outputs such as Karakeep's tags repeat JSON punctuation legitimately. Prompts
should also ban drawing code (TikZ, SVG, arrays of blank cells) and show a
concrete figure description rather than a placeholder, which the model copies.
Context is 8192 tokens and one request runs at a time; images are capped at
3072 tokens. Clients should treat it as a batch service: send one request at a
time, allow minutes per request, and retry on 503.

## Memory on homelab-04

Kubernetes gets only about 5.7 GiB of homelab-04; the rest is reserved for CI
and the agent workspace VMs. Jellyfin moved to homelab-05 and map search to
homelab-01 on 2026-12-07 to make room. A partly offloaded `qwen3-vl-8b` needs
5-6 GiB of host memory for its CPU layers, which homelab-04 cannot give; offer
it again only on a node with that headroom (homelab-05's T600 once
song-timeline releases the GPU between runs).

## Adding a client

Label the client's namespace `llm-client: "true"` in
`gitops/secrets/namespaces.yaml`; the server's policy admits labelled
namespaces only. If the client's own namespace restricts egress, add an egress
rule to `inference` pods `app: llm` on TCP 8080, as `gitops/canvas/network-policy.yaml`
does. Never label a namespace whose pods run untrusted content, such as
Karakeep's crawler browser.

## Adding or changing a model

Add a line to `models.txt` (directory, Hugging Face repository, commit
revision, file, SHA-256 from `https://huggingface.co/api/models/<repo>?blobs=true`)
and a preset in `models.ini`. The init container downloads each file once and
refuses it on a digest mismatch; a `.sha256` marker beside each verified file
skips rehashing on later starts. Check that the GGUF fits the 4 GB cards with
its projector before making it a default.

## Operations

```sh
kubectl -n flux-system get kustomization inference
kubectl -n inference get pods -o wide
kubectl -n inference logs deploy/llm -c fetch-models
kubectl -n inference port-forward deploy/llm 18080:8080
curl -s localhost:18080/v1/models
```

The first start downloads about 9 GB, so the Flux Kustomization allows 60
minutes. A digest mismatch fails the init container and keeps the previous
pod serving. Recovery from a bad change is a Git revert; deleting the PVC only
costs a fresh download.
