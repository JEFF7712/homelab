# Canvas cache and MCP server

`gitops/canvas/` keeps a read-only cache of the operator's UW–Madison Canvas
courses and serves it to AI clients as an MCP server. The worker pulls
courses, grades, assignments, modules, pages, announcements, missing work and
course files every 30 minutes. The MCP server answers from that cache only.
Neither part can submit work, send messages or change anything in Canvas. The
client makes only GET requests, and no write tools exist.

## Service

| Item | Value |
| --- | --- |
| Source | `gitops/canvas/app/` (`canvas_client.py` HTTP, `canvas_sync.py` worker, `canvas_data.py` pure reads and grade projection, `canvas_mcp.py` stdio MCP) |
| Workload | Deployment `canvas/canvas` on the shared `python:3.14.7` image; code ships as ConfigMap `canvas-code` |
| Storage | PVC `canvas-data` (NFS, 10 GiB): `snapshot.json`, `status.json`, `files/<course>/<file>` |
| Token | Secret `canvas/canvas-api-token` (`token`, `expires`) from `gitops/secrets/canvas-api-token.sops.yaml` |
| Network | Ingress only from `observability` to metrics port 9464; egress DNS and public HTTPS |
| Alerts | `gitops/canvas/monitoring.yaml` (`canvas.rules`), routed to ntfy |
| Tests | `python -m unittest tests.test_canvas -v` |

Files over 50 MiB, locked files and anything beyond an 8 GiB total are listed
but not downloaded (`CANVAS_MAX_FILE_MB`, `CANVAS_FILES_BUDGET_GB`). A course
that leaves the active enrollment list at the end of a term stays in the
snapshot marked `archived`, and its cached files stay with it.

Some instructors hide the Files and Pages tabs but link the same items from
modules. When a module links a file or page that the tab listing does not
include, the worker fetches it directly. Those files appear under the folder
`module: <module name>`. Items Canvas refuses are counted in the course's
`errors["module items"]`. Canvas file links in the syllabus, pages and
assignment instructions are fetched the same way, under the folder
`linked from <source>`. A syllabus that is only a link to a PDF still
resolves.

The worker extracts text from cached PDFs and text files into
`text/<file id>.json`, one entry per page, once per file version. Search
uses this text, and `read_course_file(as_text=true)` returns it. PDFs are
parsed with `pypdf`, a pure-Python wheel vendored in `gitops/canvas/vendor/`
and pinned by SHA-256 in `manifest.json`. `canvas_sync.py` refuses a wheel
whose digest does not match, and `tests/test_canvas.py` checks the manifest.
To upgrade it, download the new wheel and verify its PyPI digest, then update
the manifest and the `canvas-dependencies` generator. An unreadable PDF
records its error in its text file and is not retried until it changes.

The namespace is excluded from orchestrator evidence
(`config/orchestrator/evidence-namespaces.json`) because its logs and data
are academic records.

## Connecting a client

The MCP server has no network listener. Clients start it over Kubernetes
exec, so the kubeconfig is the access control:

```sh
kubectl -n canvas exec -i deploy/canvas -c canvas -- python /app/canvas_mcp.py
```

For Claude Code (user scope, so the tools do not appear for every agent in
this repository):

```sh
claude mcp add --scope user canvas -- kubectl -n canvas exec -i deploy/canvas -c canvas -- python /app/canvas_mcp.py
```

Tools: `canvas_status`, `list_courses`, `get_upcoming_assignments`,
`get_missing_assignments`, `get_grades`, `project_grade`,
`get_recent_announcements`, `get_recent_changes`, `get_course_modules`,
`get_page`, `get_syllabus`, `get_assignment`, `get_feedback`,
`get_exam_schedule`, `get_calendar`, `list_course_files`,
`read_course_file`, `search_course_materials`. Every result carries
`synced_at`. Results that point at Canvas content include its URL and the id
that other tools take: `file_id`, `page` or `assignment_id`.
`get_upcoming_assignments` marks each item `graded` and
`requires_submission`, which separates reminders and in-class work from real
hand-ins. `get_recent_changes` lists pages and files updated, assignments
posted or edited, grades entered and announcements. It catches news that
instructors post on pages rather than as announcements.

`get_exam_schedule` merges three sources into one entry per course and day,
listing every source:

- Canvas calendar events whose title names an exam.
- Assignments whose name or group names an exam.
- Exam lines with a date in the syllabus, course pages and syllabus PDFs.

The first two have confidence `canvas`. Dates read from text have confidence
`syllabus text`, should be confirmed, and take their year from the course's
term. "Final project", "final essay" and similar do not count as exams.
`get_calendar` puts events, deadlines and text-only exams on one timeline.
`get_feedback` lists recent instructor comments and rubric notes, and
`get_assignment` scores each rubric criterion. The sync fetches comments and
rubric assessments with one `students/submissions` call per course.

### Semantic search

`search_course_materials` defaults to `mode=hybrid`, which fuses the
keyword ranking with a semantic ranking by reciprocal rank. Each hit says
whether it matched by `keyword`, `semantic` or `both`. `canvas_semantic.py`
embeds text with `minishlab/potion-base-8M` (MIT). That model is a static
model2vec distillation of `bge-base-en-v1.5`: a text's vector is the
normalized mean of its WordPiece tokens' rows. It runs in plain Python with no
model server or GPU. The sync downloads `model.safetensors` and
`tokenizer.json` once into `/data/models/potion-base-8M`. Both are pinned to
a revision and SHA-256 in `FILES` and refused on mismatch.

The index lives in `/data/vectors`. Each extracted file is chunked into about
160 words, once per file version (`files/<id>.{json,f32}`). Syllabi, pages,
assignments and announcements share `snapshot.{json,f32}` and reuse
unchanged vectors by content hash. The first build over about 300 files took
12 s; later builds take under a second. Queries take about 0.1 s, and hits
below a cosine similarity of 0.25 are dropped. Without the index, search
falls back to keywords.

### Notifications

The sync posts to ntfy topic `canvas`, subscribed in the ntfy app, only for
things Canvas does not notify about itself:

- After 8:00 Central, once a day, a digest of work due within 48 hours that
  needs a Canvas submission and is not submitted.
- Work newly marked missing.
- A course's current score crossing a UW letter cutoff (A 93, AB 88, B 83,
  BC 78, C 70, D 60).
- Exam reminders 7 days and 1 day ahead, from `get_exam_schedule`.
  Syllabus-text dates say to confirm them.

Grades posted, announcements, submission comments, due date changes and new
content stay with Canvas's own notifications. The first run records
baselines for missing work and letters instead of announcing them.
`/data/notify.json` keeps state and a queue of up to 50 undelivered messages.

The publisher `canvas-publisher` may only write to topic `canvas`. Its token
is in `gitops/secrets/canvas-ntfy.sops.yaml`, mounted at `/ntfy/token`. Its
user, token and access entries are in
`gitops/secrets/ntfy-canvas-publisher.sops.yaml`, appended to ntfy's own
entries in `gitops/observability/ntfy/release.yaml`. A missing token disables
notifications. A rejected one is logged and the messages stay queued.

A course can be named by its Canvas id, its full code, or subject and number.
Common short forms work: `CS 354` for COMPSCI and `Phil 551` for PHILOS
(`SUBJECT_ALIASES` in `canvas_data.py`). By default, tools that cover every
course skip non-credit shells such as trainings and advising, whose term is
not Fall, Spring or Summer. Pass `include_other: true` to include them. A
shell named explicitly still resolves.

`project_grade` takes group weights and graded points from Canvas and solves
for the average needed on the remaining ungraded work to reach each cutoff.
The default cutoffs are the UW scale: A 93, AB 88, B 83, BC 78, C 70. Pass
`targets` when a syllabus uses other cutoffs. In a weighted course, a group
that has a weight but no posted assignments, such as a final exam not yet in
Canvas, counts as remaining work at the same average. An unweighted course
cannot know about an unposted exam. When little work remains, the notes say
so, and the caller passes it from the syllabus as
`future_work: [{"name": "Final", "points": 100}]`, or `{"weight": 30}` in a
weighted course. The projection ignores drop-lowest rules and says so in its
notes. The result carries machine-readable flags for agents:
`projection_complete` is true only when nothing needs checking against the
syllabus and no drop rule applies. `requires_future_work` marks the unweighted
cases above. `estimated_unpublished_weight` is the weight assumed for groups
with nothing posted.

## ChatGPT (remote MCP)

The `mcp-http` container serves the same read-only tools over streamable
HTTP: `POST /mcp` with JSON responses and no server-initiated stream. It is
reached at `https://canvas-mcp.rupan.dev/mcp` through the tunnel. The path is
gated at three layers:

1. **Access app `Canvas MCP - owner`** (`tofu/cloudflare-access/inventory.nix`):
   the `Main - Rupan` owner-only policy with managed OAuth. MCP clients get a
   `401` that points to Access's OAuth discovery, register dynamically, and
   send the owner through the normal Access login. Dynamic registration
   accepts only ChatGPT's redirects. Access does not advertise RFC 9207
   issuer identification (`authorization_response_iss_parameter_supported`),
   so ChatGPT uses its per-connection callback
   `https://chatgpt.com/connector/oauth/{callback_id}`, not the stable
   `https://chatgpt.com/connector_platform_oauth_redirect`; both are
   allowed. A refused redirect makes ChatGPT's create dialog say "Some app
   settings were rejected". Access tokens last 15 minutes and refresh for
   14 days, after which you sign in again.
2. **The pod** (`canvas_access.py`): every request must carry a
   `Cf-Access-Jwt-Assertion` that verifies against the
   `rupan.cloudflareaccess.com` signing keys, with the right issuer, an
   unexpired `exp` and an email in `CANVAS_ACCESS_EMAILS`. Set
   `CANVAS_ACCESS_AUD` to the app's AUD tag to also pin the audience.
3. **Network policy:** only `cloudflared` pods reach port 8080. The LAN
   gateway in the same namespace cannot, and the host is not in
   `config/lan-gateway.json`.

The container mounts the cache read-only and never sees the Canvas token.

Connect in ChatGPT: Settings → Apps & Connectors → Advanced → developer mode
on, then create a connector with the URL
`https://canvas-mcp.rupan.dev/mcp` and OAuth authentication. ChatGPT opens
the Access login; sign in as the owner.

Check from outside: an unauthenticated
`curl -si https://canvas-mcp.rupan.dev/mcp -X POST` returns `401` with a
`WWW-Authenticate` header from Access, not from the pod.
`kubectl -n canvas logs deploy/canvas -c mcp-http` shows one line per
request with its status, and never the request body.

## Installing or rotating the token

UW–Madison caps student tokens at 30 days, so rotation is routine:

1. In Canvas, open Account > Settings > New Access Token. Set the expiry
   to at most 30 days out.
2. In a worktree on the agent VM, run `just canvas-token`. It prompts for
   the token without echo and asks for the expiry date. It checks the token
   against `/users/self/profile`, then writes
   `gitops/secrets/canvas-api-token.sops.yaml` encrypted to the Flux
   recipient. On the first install it also lists the file in
   `gitops/secrets/kustomization.yaml`. The plaintext only reaches sops on
   stdin.
3. Ship the change. Flux applies the Secret, and the kubelet refreshes the
   mounted file within about a minute. The worker re-reads the token every
   cycle, so no restart is needed. Run a sync immediately with
   `kubectl -n canvas exec deploy/canvas -- python /app/canvas_sync.py once`.
4. Delete the old token in Canvas.

`CanvasTokenExpiringSoon` warns four days before the entered expiry.
`CanvasTokenRejected` fires when Canvas returns 401. Until a new token is
installed, MCP answers come from the last snapshot.

## Checks

```sh
kubectl -n canvas logs deploy/canvas --tail=20      # "Synced N courses ..."
kubectl -n canvas exec deploy/canvas -- cat /data/status.json
kubectl -n canvas exec deploy/canvas -- python -c 'import urllib.request as u; print(u.urlopen("http://127.0.0.1:9464/metrics").read().decode())'
```

## Failures

- `token missing`: the Secret is not installed yet. Run `just canvas-token`.
- `token rejected`: the token expired or was deleted in Canvas. Rotate it.
- `sync failed: HTTP 5xx`: Canvas is having an outage. The next cycle retries,
  and `CanvasSyncStale` fires after six hours.
- `errors: {"files": "HTTP 403"}` on a course in the snapshot: the instructor
  hid that tab. This is expected and does not count as a failure.
