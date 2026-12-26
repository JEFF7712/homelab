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
| Placement | `llm` (the gateway) runs always, without a GPU. `llm-server` runs only while used and takes a whole GPU; in practice homelab-04's T1000, since homelab-05 lacks 4.5 GiB of unreserved memory |
| Storage | NFS PVC `inference/models`, rebuildable, excluded from the NAS backup (`inference-models-*`) |

## How it behaves

The gateway (`gateway.py`) answers at the endpoint. A request scales the
`llm-server` Deployment to one, waits for it and is passed on; ten minutes
after the last request it scales back to zero, freeing the GPU and 4.5 GiB for
[GPU jobs](gpu-jobs.md). The first request after a pause therefore waits for a
pod start and a model load. If no GPU frees up within nine minutes the client
gets a 503, which Canvas retries. Jobs prefer homelab-05, but one that starts
on homelab-04 while the server is stopped blocks it until the Job ends. Only
`/health` is answered without starting the server.

A request's `model` field selects a preset in `models.ini`. The router loads it
on first use (tens of seconds, read from NFS), keeps one model loaded at a time
(`--models-max 1`), and unloads it after ten idle minutes, which matters
little now that the gateway stops the whole server. Weights load straight into GPU memory (`load-mode = none`);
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

## Audio lab

`lab.yaml` is a time-boxed experiment for Music Studio's song
representations (`docs/architecture/music-to-light.md`): can an
audio-language model describe songs usefully on a 4 GB card? Deployment
`audio-lab` holds homelab-05's T600 and 4 GiB of its memory (about all that
was unrequested on 2026-12-13) and runs nothing by itself. Its init container
fetches `lab-models.txt` into the shared `models` volume with the same
digest checks. The image ships `llama-server` but no `llama-mtmd-cli`, so
start a server by hand and send audio (`input_audio`, base64 WAV or MP3)
to `/v1/chat/completions` over a port-forward:

```sh
kubectl -n inference exec deploy/audio-lab -- sh -c 'nohup /app/llama-server \
  -m /models/music-flamingo/music-flamingo-Q4_0.gguf \
  --mmproj /models/music-flamingo/mmproj-music-flamingo-bf16.gguf \
  --no-mmproj-offload --fit on -c 8192 -np 1 --cache-ram 0 \
  --host 127.0.0.1 --port 8080 >/tmp/server.log 2>&1 &'
kubectl -n inference port-forward deploy/audio-lab 18090:8080
```

While it runs, song-timeline's worker Jobs stay pending for the GPU and
resume when the lab is gone, so it is parked at `replicas: 0` between
experiments; set 1 to run again (the models stay on the volume). In the
pod, pass `--cache-ram 0 -np 1`: llama-server's default host prompt cache
kept the first song's audio tokens and pushed the 4 GiB pod into
thrashing (0.09 tokens/s). `--no-mmproj-offload --fit on -c 8192` fit the
Q4_0 model at about 7 tokens/s output and 30 tokens/s prompt. This build
spells `--no-mmap` as `--load-mode none`; that loads every CPU layer into
anonymous memory and was OOM-killed at 4 GiB, so keep the default mmap. Delete `lab.yaml`, its kustomization entries and
`lab-models.txt` to end it; the model files stay on the volume until removed.

## Operations

```sh
kubectl -n flux-system get kustomization inference
kubectl -n inference get pods -o wide
kubectl -n inference logs deploy/llm            # starts, stops, requests
kubectl -n inference port-forward deploy/llm 18080:8080
curl -s localhost:18080/v1/models               # starts the server
kubectl -n inference logs deploy/llm-server -c fetch-models
```

Flux does not start `llm-server`, so a Ready Kustomization says nothing about
it: after changing the image, models or presets, send a request. New models
download on that first start (about 9 GB for an empty volume), and a digest
mismatch fails the init container. Recovery from a bad change is a Git revert; deleting the PVC only
costs a fresh download.
