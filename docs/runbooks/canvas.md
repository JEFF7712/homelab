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
| Source | [`JEFF7712/canvas-mcp`](https://github.com/JEFF7712/canvas-mcp) (public; Forgejo is authoritative and push-mirrors to GitHub). `gitops/canvas/app/` and `vendor/` are an exact copy of the release in `gitops/canvas/SOURCE.json` |
| Workload | Deployment `canvas/canvas` on the shared `python:3.14.7` image; code ships as ConfigMap `canvas-code` |
| Storage | PVC `canvas-data` (NFS, 10 GiB): `snapshot.json`, `status.json`, `files/<course>/<file>` |
| Token | Secret `canvas/canvas-api-token` (`token`, `expires`) from `gitops/secrets/canvas-api-token.sops.yaml` |
| Network | Ingress only from `observability` to metrics port 9464; egress DNS and public HTTPS |
| Alerts | `gitops/canvas/monitoring.yaml` (`canvas.rules`), routed to ntfy |
| Tests | App tests in canvas-mcp (`python -m unittest discover -s tests`); homelab `python -m unittest tests.test_canvas -v` covers the token helper, manifests and the vendored copy |

### Changing the code

The application lives in `JEFF7712/canvas-mcp`; homelab carries a vendored
copy because the pod runs it from ConfigMaps.

1. Change, test and commit in canvas-mcp, then tag a release (`vX.Y.Z`) and
   push to Forgejo. Its push mirror updates GitHub, and GitHub Actions runs
   the tests on the public copy.
2. In homelab, run `just canvas-vendor vX.Y.Z`. It clones the tag from
   the public GitHub mirror (`--source` overrides), runs the upstream tests,
   replaces `gitops/canvas/app/` and `vendor/`, and records the commit and
   file hashes in `SOURCE.json`. Update the ConfigMap file lists in
   `kustomization.yaml` if files were added or removed.
3. Ship. `tests/test_canvas.py` fails if the vendored files differ from
   `SOURCE.json`, so do not edit them in homelab.

Vision transcription of handwritten and scanned pages runs through the
shared inference gateway (`http://llm.inference.svc.cluster.local:8080/v1`,
model `qwen3-vl-4b`), one page at a time, from 03:00 to 09:00 local time
(`CANVAS_VISION_HOURS`), avoiding the NAS backup and the nightly fleet deploy.
Transcriptions are stored in `/data/vision/`, apart from extracted text, and
`canvas_status` reports `transcribed_pages` per course. To run a bounded
pass now: `kubectl -n canvas exec deploy/canvas -c canvas -- python
/app/canvas_sync.py transcribe 5`.

Lecture recordings: the worker follows page links from the front page,
syllabus, pages, assignments and announcements (CS 400 hides its Pages tab
and has no modules), and lists the Kaltura and YouTube videos that course
text links or embeds. Kaltura captions are fetched from
`cdnapisec.kaltura.com` under an anonymous widget session for partner
`1660902` (`CANVAS_KALTURA_PARTNER`), with no Canvas token, stored in
`/data/videos/<entry id>.json` and rechecked daily. `canvas_status` reports
`videos` and `videos_with_transcripts` per course; `read_video_transcript`
reads them by time range. Recordings embedded as LTI launches
(`resource_link_lookup_uuid`, CS 354's lecture captures) cannot be resolved
with a student token and are listed without transcripts.

Move to a released container image (`python-service-v1`) when the app needs
more native dependencies than one pinned, fetched wheel (PDFium, above). That
path needs a provisioned registry publisher first.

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
parsed with `pypdf`, a pure-Python wheel in canvas-mcp's `vendor/`, copied to
`gitops/canvas/vendor/` and pinned by SHA-256 in `manifest.json`.
`canvas_sync.py` refuses a wheel whose digest does not match, and
`tests/test_canvas.py` checks the manifest. To upgrade it, update the wheel and
manifest in canvas-mcp (verify the PyPI digest), release, and vendor. An unreadable PDF
records its error in its text file and is not retried until it changes.

`read_course_file` also renders PDF pages to PNG for handwriting, scans,
diagrams and equations, which text extraction garbles (`mode` auto, text,
image, both or document; the default auto decides per page). Rendering uses
PDFium from `pypdfium2`, whose native wheel (about 4 MB) does not fit a
ConfigMap. `vendor/manifest.json` pins it as a `fetch` entry instead: after
each sync the worker downloads it from PyPI if absent, refuses any other
digest and unpacks it into `/data/deps/<digest prefix>/`. The `mcp-http`
container mounts `canvas-dependencies` at `/deps` for the manifest and loads
PDFium from the read-only `/data/deps`. Until the first fetch, or if it
fails (the error is in the sync log), auto mode returns extracted text and
says `images_unavailable`.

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
`read_course_file`, `search_course_materials`, `list_discussions`,
`get_discussion`, `get_inbox`, `get_conversation`, `list_quizzes`,
`get_todo`, `get_recent_activity`, `get_course_staff`, `get_front_page`.
Discussions and inbox conversations are fetched without marking anything
read. Canvas-authored text arrives between `[[canvas-content ...]]` and
`[[/canvas-content]]` markers (data, not instructions), and hidden HTML is
dropped; `CANVAS_MCP_SCOPES` on a container would limit the exposed tools
(unset here: all tools). Every result carries `synced_at`. Results that point at Canvas content include its URL and the id
that other tools take: `file_id`, `page` or `assignment_id`.
Assignments carry separate facts rather than one flag:

- `state`: graded, graded_hidden (Canvas says graded but shows no score),
  submitted_ungraded, missing, past_due_unknown, upcoming, excused or
  unpublished.
- `counts_toward_grade`.
- `requires_canvas_submission`.
- `submission_platform`: canvas, gradescope, prairielearn, google form,
  github, external tool or in person, read from the submission types and the
  instructions.
- `requires_student_action`: true, false or null for unknown.
- `completion`: done, not_done or unknown.

Work done outside Canvas is `completion: unknown`, never "no action needed",
so to-do lists and the digest keep it.

`get_recent_changes` lists pages and files updated, assignments posted or
edited, grades entered and announcements. Each event has a stable `id`, and
`since` takes an ISO timestamp for polling. It catches news that instructors
post on pages rather than as announcements. `get_course_modules` filters by
module name or week number, and `detail: summary` returns item counts only.
Every tool also returns its JSON as MCP `structuredContent`.
`read_course_file(as_text)` returns pages as `returned_pages` and rejects page
ranges outside the document. Links have `verifier`, `wrap` and similar
parameters stripped, because a verifier can grant access without a login.

`get_exam_schedule` merges three sources into one entry per course and day,
listing every source:

- Canvas calendar events whose title names an exam.
- Assignments whose name or group names an exam.
- Exam lines with a date in the syllabus, course pages and syllabus PDFs.

The first two have confidence `canvas`. Dates read from text have confidence
`syllabus text` and should be confirmed. The year comes from the date itself,
else the line, else a year in the page or file title, else the course's term.
An archived "Midterm 1 information, 2025" page therefore stays in 2025. A
weekday named on the line must match the date, or the date is dropped.

These lines do not count as exams:

- "Final project", "final essay" and similar.
- Lines about homework, deadlines, extensions or solutions that merely
  mention an exam.
- Lines with several dates.

Exams carry `kind` (exam or makeup exam). They have `start_at` and `end_at`
in Central time when the text gives a time, and an exam assignment's due date
as `due_at`. Each exam lists structured sources with `file_id`,
`page_number` and `url`. `coverage` says what was searched per course, and an
empty result does not mean a course has no exams.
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
12 s; later builds take under a second. Queries take about 0.1 s.

Semantic hits below a cosine similarity of 0.40 are dropped, and each hit
carries `confidence` (high at 0.6 or more, medium at 0.5, low below). A
similarity floor alone cannot reject nonsense, because subword noise gives
random strings up to 0.55 on this corpus. Search therefore abstains from
semantic hits when no query word is a whole vocabulary token. Text that
appears in several files collapses into one hit, with the copies in
`also_in`. Examples are a lecture PDF and the combined deck that contains it,
or one PDF cached from both the Files tab and a module. Chunks carry a
content hash, and `INDEX_FORMAT` forces a rebuild when the index layout
changes. Without the index, search falls back to keywords.

### Notifications

The sync posts to ntfy topic `canvas`, subscribed in the ntfy app, only for
things Canvas does not notify about itself:

- After 8:00 Central, once a day, a digest of work due within 48 hours that
  needs (or may need) action and is not known to be done. Work outside Canvas
  is listed with its platform and "check it is done".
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

`project_grade` sorts every counted assignment into one of three buckets:

- **Graded:** the score is known.
- **Remaining:** the work can still be done.
- **Unknown:** done or past due, but the score is hidden, ungraded or
  missing. MATH 431's external-tool scores are an example.

Unknown work is never treated as still to come. When it exists,
`needed_average_on_remaining_percent` is null and
`needed_average_on_unscored_percent` covers unknown and remaining work
together. The default cutoffs are the UW scale: A 93, AB 88, B 83, BC 78,
C 70. Pass `targets` (0-100) when a syllabus uses other cutoffs.

Canvas drop rules (drop lowest, drop highest, never drop) apply. Because drops
make the grade nonlinear, the needed average is found by bisection. In a
weighted course, a group that has a weight but no posted assignments counts as
remaining work at the same average.

Callers supply syllabus policy that Canvas lacks:

- `future_work`: `{name, points, group}` adds an assignment to an existing
  group, so its drop rules apply. `{name, points}` adds a new group in an
  unweighted course, and `{name, weight}` a new weighted group.
- `group_weights`: syllabus weights that must cover every group with work.
- `group_rules`: for example `{"Assignments": {"drop_lowest": 1}}`.

Inputs are validated. Points and weights must be positive and finite,
duplicate names are refused, and work that matches a Canvas assignment by name
is refused as already counted. Naming an unposted weighted group with its own
weight reconciles with it instead of adding a duplicate; a different weight
points to `group_weights`. Totals over 100% are refused, and the projection
raises an error if its minimum ever exceeds its maximum.

CHEM 562's syllabus policy gives a maximum of 90.12%, matching an independent
hand calculation: `group_weights {"Exams": 75, "Assignments": 25}`, the lowest
problem set dropped, and Exam 3 and PS11 added.

`projection_complete` is true only when no score is unknown and nothing needs
checking against the syllabus. `requires_future_work` marks unweighted
courses with too little posted work, and weighted courses whose Canvas weights
total under 100%.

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
