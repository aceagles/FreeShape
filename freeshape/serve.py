"""Headless serve (I5.4, ADR 0010; aiohttp since ADR 0014): Document sessions over loopback HTTP. No Qt.

    python -m freeshape serve <Document folder | Documents root> [--port N] [--data-dir DIR] [--no-warm-worker]

A Document folder (it holds document.json) is served as the one Document. Any other folder is a Documents root:
the Documents come from the registry in the data directory (`documents.json`, the desktop's own), new ones are
made inside the root, and at most `--max-open` (default 1; 32 under --hosted) are open at once (opened by id, with the lock below).

Prints one line on stdout when it is listening:  `FREESHAPE_SERVE_READY port=<N> url=http://127.0.0.1:<N>/`
(`--port 0` picks a free port). SIGINT and SIGTERM stop the server, then close the session, so no worker is left.

Opening speed (F42, docs/serve.md "Opening speed"): on a Documents root one engine worker is kept started while no
Document is open (`--no-warm-worker` turns that off); each open logs one `[serve] open <id> ...` line with its
stages, and every response carries them, or at least `total`, in a Server-Timing header. Hashed files of the client
(`assets/<name>-<hash>.<ext>`) may be cached by the browser; everything else is `no-store`. Text files of the client
and a tab's outputs are sent gzipped to a request that accepts gzip.

Reads during a rebuild (I3.2). GET .../tabs/<tab>/outputs and .../mesh.json do not wait for the session lock: while
another call holds it they answer from the tab's outputs as last published (`_Published`), so during an edit they give
the previous revision (the reply carries it). Every change publishes the tabs it rebuilt before it is answered, and
drops what was published for the tabs that consume them without having been rebuilt (their outputs can change with no
new revision: an Assembly lists its Part Studio's Mate connectors), so a read made after the answer is never older.
With the lock free they ask the engine. Only a tab nothing is published for (never read, or dropped by a change)
waits. The other routes still queue on the lock.

The server binds 127.0.0.1 and nothing else; there is no option for another address and no authentication
(ADR 0010). `--host` exists only to refuse: `127.0.0.1` and `localhost` are accepted (both bind 127.0.0.1).

Routes (an exact table; no part of a request is ever joined to a file path):
    GET  /                      the built Browser client (freeshape/static/app/index.html), or, when it is not built,
                                a plain page naming `npm --prefix web run build`
    GET  <file of the client>   a file of the built client, looked up in a table of the files found under
                                freeshape/static/app/ (see `_client_files`); a path not in the table is 404
    GET  /health                {"ok", "version", "qt_imported", "qt_modules"}
    GET  /fonts                 {"fonts": [family, ...]}  the font families a sketch text can be drawn in (OpenCascade's font
                                manager, read once); needs no session
    GET  /documents             {"documents": [{id, name, modified, holder, open, missing, thumbnail}]}  (ids from
                                the registry; `thumbnail` is the stamp of the Document's picture, or null)
    GET  /documents/<id>/thumbnail[?v=<stamp>]   the Document's home-page picture (image/png), 404 when there is none
    POST /documents/<id>/thumbnail   body: a PNG (image/png, Content-Length required, at most doc_thumbs.MAX_BYTES and
                                MAX_SIDE pixels a side); kept in `<data dir>/thumbnails-server/` (freeshape/doc_thumbs.py),
                                never in the Document folder; the Document need not be open; reply 200 {"thumbnail":
                                stamp}; 404 unknown id, 409 a server with no data dir, 411, 413, 415 not a PNG
    POST /documents             body {"name"}; makes a Document folder under the root, reply 201 {id, name}
                                With --hosted (I1.9) these are database rows: GET lists the Documents not deleted that the
                                person may view, each with their "role" (owner, admin, edit or view; I2.3) and the "owner" ({name, email}; I2.5), POST {"name"}
                                makes one (400 for a bad name, checked as a tab name), POST /documents/<id>/rename {"name"}
                                renames it as a Microversion, DELETE /documents/<id> soft-deletes it (its session closes, its
                                sockets get `closed` with reason "deleted", 404 afterwards)
    POST /documents/<id>/open   opens the session and takes the lock as holder "browser"; 409 naming the open one
                                when another Document is open; read-only (reply read_only true, holder) when the
                                lock is held elsewhere; with --hosted the reply also has the person's "role" (I2.5)
    POST /documents/<id>/close  releases the lock, closes the session; reply {"closed": true}. With --hosted and an
                                X-Client-Id the close ends only that client's stake (its claims, presence, dialogs and
                                sketch sessions on the Document; its open sketch is committed as its own Microversion
                                and its draft deleted, I4.4, before the reply) and the
                                session closes only when no other client is on it (no other subscribed socket, no
                                other client's open dialog or sketch); otherwise the reply is {"closed": false,
                                "open_for_others": true} and the session stays open (the idle close ends it when the
                                rest go). Without X-Client-Id, or in folder mode, it closes the session as above
    POST /documents/<id>/take-over   takes the lock from whoever holds it and reloads the session from the folder
    POST /documents/<id>/recover     loads the recoverable autosave(s) into the open session as unsaved edits (never
                                writes the Document), then removes them; 404 when there is none (see "Autosave")
    POST /documents/<id>/discard-autosave   deletes the recoverable autosave(s) of the Document
    GET  /documents/<id>/history[?workspace=&before=<microversion>&limit=]  (--hosted, view; hosted/timeline.py)
                                {"items": [{id, parents, person (name; "import" for an imported one), created, kind
                                (edit, merge, restore, import), summary, merged (a merge row: the Workspace merged
                                in)}], "next"}, newest first along first parents; limit 50, at most 200
    POST /documents/<id>/restore               (--hosted, edit) body {"microversion", "workspace"}: write that
                                Microversion's tabs and manifest back as one Microversion of kind restore; reply 200
                                {"microversion"}, or {"unchanged": true} when nothing differs; 409 {"error": "claimed",
                                "holders": [{person, name}]} while anyone holds a Feature claim, an open sketch or a
                                sketch draft in a tab it would change
    GET  /documents/<id>/tabs                  {"document": {"id", "name"}, "tabs": [...], "read_only", "holder"}
    GET  /documents/<id>/tabs/<tab>/outputs    the tab's outputs in the engine wire format (octet-stream)
    GET  /documents/<id>/tabs/<tab>/mesh.json  display meshes, see `mesh_document`
    GET  /documents/<id>/tabs/<tab>/display    a tab's display manifest (engine wire format; a Part Studio's StudioDisplay, an
                                Assembly's AssemblyDisplay: parts name their meshes by key, no BREP, no mesh arrays;
                                any other tab: its ordinary outputs, same bytes; gzipped when accepted) with an
                                ETag (the sha256 of its bytes) and Cache-Control: no-cache; a matching If-None-Match
                                gets an empty 304. Like outputs, it does not wait for the session lock during a rebuild
    GET  /documents/<id>/meshes/<key>  one FSM1 mesh block (freeshape/display.py) a manifest of the Document names;
                                Cache-Control: private, max-age=31536000, immutable. 400 for a key that is not 64
                                lowercase hex characters, 404 for one no manifest built so far names. Blocks are kept
                                in <Document folder>/display-cache/ (git-ignored), or in memory with no folder
    POST /documents/<id>/tabs/<tab>/edit       body: a contract edit dict; reply {"rebuilt": [ids]}; an Assembly's
                                move_to also replies "placements": {instance id: 4x4} of the instances it changed
    POST /documents/<id>/tabs/<tab>/refs       body: {"picks": [pick, ...]}; reply {"document", "tab", "revision",
                                "items": [item, ...]}, one item per pick, in order (I4.3; see "Refs" below)
    POST /documents/<id>/tabs/<tab>/measure    body: {"picks": [pick, ...]}; reply {"document", "tab", "revision",
                                "measure": null or {"title", "rows", "line"}} (F38; see "Measure" below)
    POST /documents/<id>/tabs/<tab>/import[?name=<file>&new_tab=1]  body: the STEP or BREP bytes (application/octet-stream,
                                up to MAX_UPLOAD, 256 MiB, this route only); a wrapper (I4.7): stores the body as a blob
                                and queues an Import job; reply 202 the job (+ "tabs" with new_tab=1); 415 not STEP/BREP,
                                413, 423; or the body {"root", "entry"} (application/json): the entry of a file root
                                (I11.2), the same. An Assembly tab takes a STEP as one insert_step edit, no job (I11.6)
    POST /documents/<id>/uploads               body: {"name", "size"}; reply {"upload", "chunk_bytes"} (I4.1: a file too
                                big for one request, up to blobstore.IMPORT_MAX_BYTES, in chunks of 32 MiB; see
                                freeshape/uploads.py); 413 over the limit, 409 at 2 open uploads per person, 423
    PUT  /documents/<id>/uploads/<upload>/<n>  body: chunk n's bytes (application/octet-stream, exactly the chunk's length;
                                the same chunk again is accepted); reply {"upload", "chunk"}; 413 over chunk_bytes
    GET  /documents/<id>/uploads/<upload>      {"received": [n, ...], "size", "chunk_bytes"}, to resume; DELETE drops it
    POST /documents/<id>/uploads/<upload>/complete  join the chunks into a blob of the Document: reply {"blob"}; 409 naming
                                a missing chunk, 415 (and the upload is removed) unless the file is STEP or BREP
    POST /documents/<id>/tabs/<tab>/import-jobs  body: {"blob", "name"} (the blob an upload completed into); queues an
                                Import job (I4.3; freeshape/importjob.py): reply the job {id, document, tab, person, name, blob,
                                state, stage, done, total, reason, created, started, ended}; one job runs at a time per
                                server (hosted: per host), the oldest queued first; 400 for a blob the Document does not hold
    GET  /documents/<id>/import-jobs           {"jobs": [job, ...]} of the Document, oldest first (view right; open or
                                               not: it reads the job store)
    POST /documents/<id>/import-jobs/<job>/cancel  a queued or a running job ends cancelled; reply the job
    POST /documents/<id>/import-jobs/<job>/retry   a failed or cancelled job is queued again from the blob it kept (no new
                                upload); reply the job; 409 for a job in another state. Every change of a job (progress at most
                                twice a second) goes to the Document's sockets as {"type": "import_job", "job": job}. A job
                                running when serve stopped is failed at the next start-up with a restart reason. A job
                                that ends done lands first (I4.4): one Import feature at the end of the tab's feature list
                                and its stored build, as one Microversion by the starter (the job fails instead, naming
                                why, when the tab was deleted or the starter lost edit right). Cancel of a failed job
                                makes it cancelled (removed from view); cancel of a done or cancelled one changes nothing
    GET  /files                                the file roots: {"roots": [{"name", "files", "max_upload"}],
                                "max_upload", "export_roots": [{"name", "max_bytes"}]} (I11.2, I11.13; see "File roots"
                                below); "max_upload" is MAX_UPLOAD, the most an upload from a device may be (each root
                                repeats it for older clients; it is not a limit on the root's own files)
    GET  /files/<root>[?dir=<folder>&q=<words>&offset=&limit=]  one folder of the root, or the search results
    POST /files/<root>/rescan                  rebuild the root's index; reply {"root", "files"}
    GET  /documents/<id>/archive[?save=1]      the Document's saved folder as one .fsdoc download (I11.5; see "Archive"
                                below); 409 unsaved, 423, 404, 422
    POST /documents/archive?name=<file name>   body: the .fsdoc bytes (application/octet-stream, up to MAX_ARCHIVE, this
                                route and import only); a Documents root only; reply 201 {"id", "name"}; 422 refused,
                                413, 404 on a single-Document server
    GET  /documents/<id>/tabs/<tab>/export?format=step|stl[&parts=<ids>&preset=&defl=&angle=&ascii=]  the tab as a
                                STEP or STL download (I11.3; see "Export" below)
    GET  /documents/<id>/tabs/<tab>/drawing.svg|drawing.dxf|drawing.pdf  a Drawing tab's sheet as an SVG (mm), DXF or PDF download
                                (I4.10); writes nothing on the server; 400 for a tab that is not a Drawing
    POST /documents/<id>/tabs/<tab>/export  body: {"root", "format", ...}; saves the same export into an export root
                                (I11.13; see "Export roots" below); reply 201 {"root", "name", "bytes", "replaced",
                                "skipped"}; 404 unknown root, 409 name taken, 413, 507
    GET  /documents/<id>/tabs/<tab>/assembly/types   mate and relation types of an Assembly tab (I9.5; see "Assembly types")
    GET  /documents/<id>/tabs/<tab>/assembly/standard-parts   the Standard part types installed Plugins offer (I2.6;
                                see "Standard parts")
    POST /documents/<id>/tabs/<tab>/features/<fid>/dialog        open a feature dialog (I5.3; see "Dialogs" below)
    POST /documents/<id>/tabs/<tab>/features/dialog              open a dialog for a NEW feature (I6.1; "Dialogs")
    GET  /documents/<id>/tabs/<tab>/features/types[?picks=<JSON>]  feature types, label, standard, can_start (I6.1)
    POST /documents/<id>/tabs/<tab>/dialog/<did>/update|accept|cancel
    GET  /documents/<id>/tabs/<tab>/dialog/<did>/preview         the dialog's newest preview (I5.4), wire format
    GET  /documents/<id>/tabs/<tab>/dialog/<did>/base            the model the dialog picks against (F3), wire format
    POST /documents/<id>/tabs/<tab>/mates/dialog                 open a mate dialog on an Assembly (I10.5; see
                                "Mate dialogs" below)
    POST /documents/<id>/tabs/<tab>/mates/dialog/<did>/update|accept|cancel
    POST /documents/<id>/tabs/<tab>/relations/dialog             open a relation dialog on an Assembly (I2.4; see
                                "Relation dialogs" below)
    POST /documents/<id>/tabs/<tab>/relations/dialog/<did>/update|accept|cancel
    POST /documents/<id>/save                  body: {} ; reply {"saved": [ids]}. Every sketch open on the Document
                                is committed into its tab first and stays open (FS-78); an autosave that still holds a
                                gone client's sketch is rewritten, not removed
    GET  /ws?client=<id>[&document=<id>]       the live channel (WebSocket, JSON text messages; `_Server._socket`)
  On a server over one Document folder the old un-prefixed routes stay as aliases for that Document:
    GET /tabs, GET /tabs/<id>/outputs, GET /tabs/<id>/mesh.json, POST /tabs/<id>/edit, POST /save
  An edit or save on a Document this server does not hold the lock of answers 423 {"error", "document", "holder"}.
  Under --hosted (I1.10) every Document-scoped route takes ?workspace=<name> (default main), and /ws takes
  &workspace=<name> beside &document=<id>; an open session is one (Document, Workspace). Workspaces of one Document
  open as separate sessions and count as one open Document. In folder mode the Workspace is always main and any other
  name is a 404.
  Workspaces (hosted-versions I2.1, hosted only, freeshape/hosted/workspaces.py):
    GET    /documents/<id>/workspaces      view: {"workspaces": [{id, name, head, created, person, from}]}, oldest
                                first; `person` made it and `from` is the Microversion it was branched from (both null
                                for main and imported ones)
    POST   /documents/<id>/workspaces      edit: {"name", "from": {"version": id} | {"microversion": id}} (`from`
                                absent: main's head); 201 the Workspace, its head that Microversion, none written; 400
                                bad name or `from`, 404 unknown Version or Microversion, 409 name in use
    PATCH  /documents/<id>/workspaces/<w>  edit: {"name"}; 200 the Workspace (`w` is its id)
    DELETE /documents/<id>/workspaces/<w>  edit: 200 {"deleted": w}; its Versions and Microversions stay, and the
                                name can be used again
  PATCH and DELETE answer 400 for main, 404 for an unknown Workspace and 409 while any host has a session open on it.
  Under --hosted, POST /documents/<id>/open?at=<microversion id, or v:<version id>> opens the Document as it was then,
  read-only (freeshape/hosted/at_microversion.py; view is enough). The reply carries "workspace": "@<id>" and "at":
  <id>; every other route, and /ws, names that session with ?workspace=@<id> (the id lower-case). It takes no
  placement lease and stores nothing. Any request on it whose access action is edit, delete or share answers 409
  {"error": "read_only", "at": <id>}, and so do its socket edit, sketch.* and claim.* messages (type "error"). An
  unknown Microversion, or one of another Document, is 404. It counts toward --max-open and idle-closes as any
  Document does. In folder mode ?at= is a 400.
  Under --hosted (I7.1, freeshape/hosted/lease.py) opening a (Document, Workspace) takes its placement lease in the
  database; another host holding it answers the open 409 {"error", "holder": <that host's --host-id>}. The host renews
  the lease every 10 s (it lasts 30 s) and deletes it on close; a renewal that finds it gone closes the session and
  sends `closed` with reason "lease lost".
  Under --hosted (I5.4, freeshape/hosted/undo.py) the edit {"op": "undo"} or {"op": "redo"}, on any tab, reverts or
  re-makes the person's own last edit in the Workspace, not the shared snapshot undo: one Microversion by them, a
  `changed` push to all, and {"type": "undone", "of", "microversion", "summary", "applied", "skipped": [{tab,
  feature, key, reason, by}]} in the reply and pushed to that person's sockets. Nothing to undo is a 400.
  A merge into a Workspace (I3.2, freeshape/hosted/merge_apply.py) is one Microversion: every socket of it gets
  `changed`, then {"type": "merged", document, client, source, microversion, applied, clashes, skipped, failed}. The
  merger's undo takes it back.
  Under --hosted (I2.3,freeshape/hosted/access.py) every route with a Document id, and every socket subscribe, edit
  and sketch.* message, runs access.check first: an action (`_DOC_ACTIONS`: view, edit or delete) against the
  person's role. The owner and admins (the config's `admins`) may do everything, an edit grant gives view and edit, a
  view grant gives view. Without view the answer is 404 (a socket gets the error of a Document that is not open), so
  the Document's existence is not revealed; with view but not the action it is 403. GET /files, /files/<root>, POST
  /files/<root>/rescan and the export-to-root POST answer 404 "not available in hosted mode" (ADR 0020). The
  downloads (GET .../export and GET .../drawing.svg|dxf|pdf) write nothing on the server and are views.
  Presence (I3.5, hosted only, freeshape/hosted/presence.py): a socket sends {"type": "presence", "document", "tab",
  "selection": [pick, ...]} (view is enough; 10 a second per client, the latest wins). Every socket of the Workspace
  gets {"type": "presence", document, workspace, people: [{person, name, colour, clients, tab, selection}]} on
  join, leave and change. Folder mode answers it as an unknown message.
  Feature claims (I4.1, hosted only, freeshape/hosted/claims.py): sketch.open of an existing sketch and POST
  .../features/<fid>/dialog take the claim on (Document, Workspace, tab, feature) for the client. Another client is
  refused with {"type": "claimed", document, workspace, tab, feature, holder: {person, name}, since} on the socket
  (with "id" and "for"), or 409 with that body and an "error" over HTTP. The claim ends when the sketch or dialog
  closes, the client expires or the Document closes, and 30 s after the client's last socket closes unless the same
  client id reconnects. A new sketch on a plane and a new-feature dialog claim nothing.
  Watching (I4.2, hosted only, view is enough): a client refused with `claimed` (on the socket or the 409), or that
  sends {"type": "watch", "document", "tab", "feature"}, watches the claim until it sends {"type": "unwatch", same
  fields}, its last socket on the Document closes or unsubscribes, or the claim ends. watch answers {"type":
  "watching", document, workspace, tab, feature, holder, since} (unwatch: "unwatched"), or an error with "for":
  "watch" when nobody holds the feature or the client holds it itself (the server keeps no watch for a feature
  nobody holds). Watchers get, on every socket of the client subscribed to the Document, at most 20 sends a second
  per claim, the newest of each kind (the server solves and builds nothing for them):
    {"type": "watch.sketch", "of": "sketch.changed" | "sketch.drag.moved" | "sketch.frame", document, workspace,
     tab, feature, ...the fields of that message}  the holder's solved sketch: after each step and, while a drag
     lasts, each solved move (the later of the two replaces the earlier); sketch.frame is its own kind. A client
     that starts watching a held sketch (the refusal, or watch) gets, right after the `claimed`/`watching` reply,
     one watch.sketch of "sketch.changed" with the holder's current sketch, read from its session without
     solving, so it follows a drag before the holder's first step. A dialog claim sends no preview then: the
     watcher sees the dialog's next one.
    {"type": "watch.preview", document, workspace, tab, dialog: null, feature, preview: n, revision, ok, outputs,
     error}  the dialog's newest preview, as the holder's `preview` message names it (no outputs are sent).
  Folder mode answers watch and unwatch as unknown messages.
  Asking for a claim (I4.3, hosted only, edit access needed; folder mode answers these as unknown messages): a client
  refused with `claimed` sends {"type": "claim.request", "document", "tab", "feature"}; it is answered {"type":
  "claim.asked", ...the `claimed` fields, "take_after": 20} and the holder gets {"type": "claim.requested", document,
  workspace, tab, feature, by: {person, name}, since, take_after: 20} on every socket. The holder answers {"type":
  "claim.answer", "document", "tab", "feature", "grant": true|false} (tab and feature may be left out while the
  holder has exactly one unanswered request); it is answered {"type": "claim.answered", ..., grant}. A grant moves the
  claim at once and the requester gets {"type": "claim.granted", document, workspace, tab, feature, holder, since};
  a refusal sends it {"type": "claim.refused", same fields}. {"type": "claim.take", "document", "tab", "feature"}
  succeeds (answered "claim.granted" with "how": "taken") after a refusal or 20 s after the request with no answer,
  and before that is an error with "for": "claim.take" naming the seconds left. The former holder of a granted or
  taken claim gets {"type": "claim.lost", document, workspace, tab, feature, by: {person, name}, reason: "granted" |
  "taken", discarded, committed}: its open dialog on the feature is discarded unaccepted (discarded: true; its next
  update or accept is a 404). Its open sketch is not discarded (discarded: false): it is closed at once and committed
  into its tab as one Microversion by the former holder (I4.4, see "Sketch drafts"), and claim.lost is sent once that
  is done, committed: true when a Microversion was made (false for a dialog, a sketch that showed what its feature
  already held, or a failed commit, whose draft is kept). The former holder's later sketch messages find no sketch
  open. The take's claim.granted answer, and the requester's claim.granted after a grant, come after that commit, and
  the new holder's open of the feature waits for it. A holder whose claim lapsed has its dialog update/accept
  refused (its sketch was committed and closed). The new holder's next open of the feature succeeds; unopened, the
  claim lapses after 30 s.
  Sharing (I2.4, hosted only): GET /documents/<id>/shares (view) -> {"owner": {id, name, email}, "grants": [{kind,
  id, name, email, role}]}; PUT /documents/<id>/shares (the share action: owner or admin) body {"grants": [{"kind":
  "person", "email", "role"} | {"kind": "team", "id", "role"}]} replaces the list (role view|edit; 400 on anything
  else, on the owner, or on an unknown team) and answers the same shape. An email nobody has used makes a person row,
  so the grant holds at their first request. A socket whose person lost view gets {"type": "closed", "reason":
  "access removed"} and no more pushes of that Document. Admin only (the config's `admins`; 403 for anyone else):
  GET /teams -> {"teams": [{id, name, members: [{id, name, email}]}]}, POST /teams {"name"} -> 201 a team (409 when
  the name is taken), PUT /teams/<id>/members {"emails": [...]} replaces its members, DELETE /teams/<id> removes it
  and its grants.
  Versions (hosted only): GET /documents/<id>/versions (view) -> {"versions": [{id, name, note, person, created,
  microversion, workspace}]}, oldest first; GET /documents/<id>/versions/<vid> (view) -> one of them. POST
  /documents/<id>/versions (edit) body {"name", "note", "workspace"} (note empty, workspace main by default) names that
  Workspace's head: 201 the Version; 400 for an empty name or one over 100 characters, 404 for an unknown Workspace,
  409 for a name in use. A Version is never renamed or deleted. An imported one has person "import".
  Compare (hosted only, freeshape/hosted/compare.py): GET /documents/<id>/compare?old=<ref>&new=<ref> (view) ->
  {"old_label", "new_label", "tabs": [{id, name, kind, label, status, lines, features, other}]}, as
  history.compare_documents gives it. A ref is v:<version id>, m:<microversion id> or w:<workspace name or id> (its
  head now). 400 for a ref left out, 404 for one naming nothing in this Document, 409 for a Workspace with no state.
  Merge (hosted only, freeshape/hosted/merge_routes.py): POST /documents/<id>/merge/preview (view) body {"source",
  "target"} (Workspace names) -> {"base", "up_to_date", "changes", "clashes", "skips", "rekeyed", "claimed", "plan"},
  where "plan" is the plan's hash and "claimed" lists who would block the apply. It writes nothing. POST
  /documents/<id>/merge (edit) body {"source", "target", "plan"} plans again and replays: {"microversion" (null when
  there was nothing to merge), "applied", "clashes", "skipped", "failed"}. 409 {"error": "stale"} when the plan's hash
  is no longer "plan"; 409 {"error": "claimed", "holders": [holder]}; 409 while another host has the target open; 400
  for a bad body, the same Workspace twice or an unknown Workspace. The target's sockets get `changed` and then
  {"type": "merged", document, client, source, and the report}. The items ("tab" is null for the Document itself,
  "feature" and "key" null for a whole tab or feature; merge_plan.py says more). "value", "base", "target" and "source"
  are the plan's values cut down to what a dialog can word: a number, text or boolean as it is, a list by its length, a
  feature or item as {"params": its plain settings}; null only for "not there":
    change   {"tab": "T1", "tab_name": "Part Studio 1", "feature": "F5", "feature_name": "Hole 1",
              "key": ["params", "diameter"], "action": "set", "value": 8.0}   (action: set, add, delete, move or write)
    clash    {"tab": "T1", "tab_name": "Part Studio 1", "feature": "F2", "feature_name": "Extrude 1",
              "key": ["params", "depth"], "base": 40.0, "target": 15.0, "source": 20.0}   (the source's goes in)
    skip     {"tab": "T1", "tab_name": "Part Studio 1", "feature": "F8", "feature_name": "Chamfer 1",
              "key": ["params", "distance"], "reason": "deleted", "message": "..."}   (reason: deleted, linked or
              unsupported; in "skipped" also "refused", with "op")
    rekeyed  {"kind": "feature", "tab": "T1", "old": "F9", "new": "F10"}   (kind: tab, feature, folder or item)
    holder   {"person": "<person uuid>", "name": "bob"}
    applied  {"tab": "T1", "op": "set_param", "feature": "F5"}
    failed   {"tab": "T1", "feature": "F8", "name": "Chamfer 1", "error": "...", "new": true}
  Links to other Documents (hosted only, freeshape/hosted/cross_links.py): GET /documents/<id>/link-updates (view) ->
  {"links": [{document, name, pinned, latest, update_available, error, tabs, sources: [{tab, id, pinned,
  update_available}]}]}, one per linked Document; `name` and `latest` are null and `error` says so for one the person
  cannot view. POST of the same (edit) body {"document"} re-pins every source from that Document to its newest Version
  in one Microversion and rebuilds: {"rebuilt", "updated", "latest"}; 403 without view on that Document. An edit that
  creates or changes such a link needs view on its Document (403). The Derived and Variable Studio reference dialogs
  list Another Document's Documents, Versions and Part Studios or Variable Studios. An Assembly `insert` takes
  `document` and `version` (the same view rule); the Insert picker reads GET /documents/<id>/versions/<vid>/studios
  (view on <id>) -> {"studios": [{tab, name, parts: [{id, name, color}], configs, active}]}, 409 for a Version that
  cannot be read.
  A Document id is a key into the open table and the registry; it is never joined to a path. A new Document's
  folder name is made from its name by `folder_name_for`.

Export (I11.3). GET .../export writes the tab as it is now (unsaved edits included) with the desktop's own
`PartStudioDoc.export` / `AssemblyDoc.export` and streams the file: Content-Type model/step or model/stl,
Content-Disposition attachment with the file name `<tab name>.step` or `.stl` (ASCII `filename` and an RFC 5987
`filename*`; `freeshape.export_options.export_file_name`), X-FreeShape-Skipped the percent-encoded names of surface bodies
left out of an STL, comma-separated (empty when none). Query: `format` (required), `parts` (comma-separated part ids, a Part
Studio only; absent is every part), and for an STL `preset` (Coarse, Medium, Fine or Custom; default Fine),
`defl` / `angle` (a Custom resolution, see `freeshape.export_options`) and `ascii` (1 or 0). A Drawing or Variable
Studio tab, a format that is not step or stl, an unknown or repeated parameter, an unknown part id and an option out of
range are a 400. A read-only Document exports too (nothing in it changes). The making of an export is one method,
`_Server._make_export`, which a route that saves the bytes elsewhere calls as well.

Canvas images (I12.2; freeshape/image_info.py, freeshape/canvas_calibrate.py). A Canvas feature (I12.1) places a PNG or
JPEG on a plane; the image is a blob of the Part Studio.
  POST /documents/<id>/tabs/<tab>/images?name=<file name>   body: the image (application/octet-stream, at most
                         MAX_IMAGE = 20 MiB, Content-Length required; X-Client-Id required: the upload belongs to that
                         client). 200 {"document", "tab", "blob": sha256 hex, "filename", "format": "png" | "jpeg",
                         "pixels": [w, h], "width", "height"} (all as shown, an Exif quarter turn applied; the default
                         size in mm: the pixels at the image's own
                         resolution, else 96 dpi). The bytes are held among the tab's blobs (engine request hold_blob):
                         nothing is edited, no revision moves; they are written on a save only if a canvas names them.
                         415 unless the body starts as a whole PNG or JPEG (the message says what the file is), 413 over
                         MAX_IMAGE (from the Content-Length, before the body is read) or over image_info.MAX_PIXELS
                         stated pixels, 423 on a read-only Document, 400 for a tab that is not a Part Studio. A refused
                         upload leaves nothing behind (the engine is not asked to hold it). `name` is shown only.
  GET  .../tabs/<tab>/images/<sha256>   the image's bytes, Content-Type image/png or image/jpeg, nosniff. Only a blob
                         that a canvas feature of the tab names, or that this client uploaded (X-Client-Id, optional
                         on this read; an image element cannot send one, and then only the first kind is served);
                         404 for any other key, one this tab does not have included.
  Open a dialog on an uploaded image: POST .../features/dialog {"type": "canvas", "params": {"blob", "filename"}}; the
  blob must be one this client uploaded to this tab (404 otherwise); the dialog starts with that image and its default
  size, and the rest of its rows are the type's defaults.
  POST .../dialog/<did>/calibrate  body {"p0": [x, y], "p1": [x, y], "distance": mm, "centre": bool, "snap": bool}
                         (centre and snap optional, false): freeshape/canvas_calibrate.calibrate on an open Canvas
                         dialog, p0 and p1 in the image's own frame (mm from its centre along its drawn x and y).
                         Answers as update does (200 {"description", "values", "fields", "active", "errors", "preview"}
                         with the new size, and X, Y and Rotation when centre or snap). 400 for a dialog that is not a
                         Canvas or a line it cannot measure (shorter than 1e-6 mm, a distance of 0 or less).

Archive (I11.5; freeshape/doc_archive.py, ADR 0017). A Document travels as one `.fsdoc` file.
  GET  /documents/<id>/archive[?save=1]  the Document as it is saved in its folder (never the unsaved state of the open
                         session), Content-Type application/octet-stream (so Safari does not unzip it), Content-Disposition
                         attachment with `<Document name>.fsdoc` (built as the export's is; the name is the registry's, made
                         safe by `export_options.export_file_name`). Works on an open or a closed Document, on a Documents
                         root and on a single-Document server. The only query key is `save` (1 or 0), given once. When the
                         Document is open here with unsaved edits the reply is 409 {"error": "unsaved", "document"} and
                         nothing is saved; with save=1 the server saves first by the route of POST .../save (the lock holder's
                         route: `save=1` is refused with 423 {"error", "document", "holder"} when this server no longer
                         holds the Document's lock, even when nothing is unsaved) and then packs. The archive is packed under
                         the Document's session lock, so a save cannot change the folder while it is read. 404 for an id
                         nothing knows or whose folder is gone; 422 {"error": reason} when `doc_archive.pack` refuses the
                         folder (a tab file name with a colon or a leading dot, a blob that is not its key, ...).
                         Under --hosted (I6.6) it packs the head of ?workspace= (default main) through a PostgresStore of
                         its own: needs view, never 409 (an edit is committed as it is made), 404 for a Document or
                         Workspace nothing knows, and ?save=1 is 404 "not available in hosted mode" (there is no save).
  POST /documents/archive?name=<name>  a Documents-root server only (404 on a single-Document server, before the body is
                         read). Body application/octet-stream, Content-Length required (411), over MAX_ARCHIVE (256 MiB) is
                         413 from the header, before any of it is read; the whole body must arrive within ARCHIVE_DEADLINE
                         (300 s, else 408). Query: `name` (required, once; a trailing `.fsdoc` is dropped) names the folder
                         by `folder_name_for` (400 for a name it refuses; `<name> 2`, `<name> 3` on a clash) and nothing
                         else is accepted. `doc_archive.unpack` runs off the event loop under the server's create lock,
                         into the Documents root, with a fresh Document id, registered as one this app made. 201 {"id",
                         "name": the Document's name from its manifest}; the Document then shows in GET /documents. 422
                         {"error": reason} for an archive `unpack` refuses (not a zip, zip-slip, too many or too large
                         entries, a bad manifest, ...); a refused archive leaves nothing in the root or the registry.
                         Under --hosted also 422 when a tab, at any commit, links to a Document here that the uploader
                         may not view.
                         507 when the disk is full. 415 for another Content-Type. No reply names a server path.

Assembly types (I9.5). GET .../tabs/<tab>/assembly/types answers what the Assembly toolbar draws, read from
freeshape/assembly.py: 200 {"document", "tab", "mates": [{"id", "label", "help", "freedoms": [name, ...]}],
"relations": [{"id", "label", "help"}]}. The mates are MATE_TYPES in its order (`freedoms` is MATE_VALUE_DOFS: the
names of the Mate values the type has, translations tx, ty, tz in mm and rotations rz in degrees, [] for fastened
and ball); the relations are RELATION_TYPES in its order. A query: no X-Client-Id, allowed read-only. A tab that is
not an Assembly is a 400 naming its kind.

Standard parts (I2.6). GET .../tabs/<tab>/assembly/standard-parts answers what the Standard parts pane lists, read
from the Plugin registry (freeshape/pyfeature): 200 {"document", "tab", "types": [{"type": "sp:<plugin>/<part>",
"label", "category", "plugin", "defaults": the type's default params, "sizes": [{"size", "lengths": [mm, ...] ([] for
a type without a length), "default_length": mm or None}]}]}, sorted by category then label. Sizes are the type's
`sizes()` in its order; lengths are `lengths(size)` with the type's default params (standard_insert's rule, so the
tapping screw lists its default standard's lengths). The engine's `insert_standard` edit inserts them and
`plan_standard` plans a hole insert. A query: no X-Client-Id, allowed read-only. A tab that is not an Assembly is a
400 naming its kind.
POST .../tabs/<tab>/assembly/standard-plan (I2.8) is `plan_standard` over HTTP, for the pane's "Onto holes" summary: body
{"type": "sp:<plugin>/<part>", "picks": [{"instance", "kind": "face" | "edge", "index" (1-based), "point"?: [x, y, z]}],
"params"?: {...}}; reply 200 {"document", "tab", "revision", "type", "groups": [{"size", "targets": [{"instance", "edge"
(1-based), "diameter" (mm), "centre": [x, y, z]}], "lengths": [mm, ...], "default_length": mm or None}], "unmatched":
[target, ...]}. Both lists are empty when no pick finds a hole. A query: nothing changes, allowed read-only; 400 for a bad
body, an uninstalled type, a pick naming an instance or element the tab does not have, or a tab that is not an Assembly.

Refs (I4.3, freeshape/picking.py). A pick in the Browser client's viewport is turned into the stored reference a
feature's params hold (an Element name plus a geometric signature), by the same code the desktop uses. It is a
query: it changes nothing (no edit, no revision, no undo step, not dirty, no rebuild), so a read-only Document
answers it too (the client may show what is under the pen while it cannot edit). Part Studio tabs only; another
kind of tab is a 400. A pick is
    {"part": id, "kind": kind, "index": n | "entity": id, "point": [x, y, z], "want": [kind, ...]}
  kind   "face", "edge", "vertex", "part", "region", "sketch_line" or "sketch_point".
  part   the part's id; for "region", "sketch_line" and "sketch_point" the id of the sketch feature.
  index  the element's 1-BASED index, as the engine's Element names and `PartOut.names` count (the first face is
         1): required for face, edge, vertex and region (a sketch's region i is regions[i - 1]), absent for the
         others. A client whose decoder counts from 0 adds 1 (web/src/wire/types.ts). 0 and a number past the end
         are a 400.
  entity the sketch entity id ("l3", "c1", "pt2"), required for "sketch_line" and "sketch_point", absent otherwise.
  point  optional, three finite numbers (the hit point in model coordinates). It is checked and not used: the answer
         does not depend on it.
  want   the kinds the field being filled accepts: any of freeshape.picking.WANTED (face, edge, vertex, plane, axis,
         part, path, region, element, sketch_line, sketch_point, axis_feature, axis_connector, connector, feature),
         as a dialog field's own `want`. The answer depends on it exactly as on the desktop: a face is a "face"
         reference for a face field, its edges ("edges", a list) for an edge field, a "plane" for a plane field.
  The body may also carry "dialog": did (F3), the id of a feature dialog open on this tab, with X-Client-Id naming
  the client that owns it (a 400 without the header; a 404 for a dialog that is not that client's, not on this tab
  or gone, as the dialog routes answer). The picks then read the model that dialog edits on, the one GET
  .../dialog/<did>/base sends (the Part Studio before the edited feature; for a new feature, at the rollback bar),
  instead of the last build: the desktop's dialog picks against that model too, and an element the feature itself
  made (a fillet's own edges) is not there to pick. Indices, items and codes are as below.
  Up to 200 picks; unknown fields are refused. A malformed body, an unknown part or sketch, or an index out of range
  is a 400 {"error": "picks[2].index: ..."} naming the field. Nothing is partly answered.
Each item is either
    {"ok": true, "kind": k, "ref": ..., "name": n}   `ref` is exactly what the feature's params store (send it back
         unchanged in an edit); `kind` is the item kind the field stores it as ("face", "edge", "edges", "vertex",
         "region", "plane", "axis", "part", "path", "sketch_line", "sketch", ...); `name` is the Element name of
         the face, edge or vertex (also of the face a plane or axis came from) or null (a part, a region without
         a name, a legacy reference). Compare it with the name the client already holds for that index.
    {"ok": false, "code": c, "reason": text}   the pick cannot fill that field; `reason` is a sentence to show.
         codes: "wrong_kind" (nothing in `want` takes this kind: a vertex for an edge field says "A vertex cannot be
         used here; an edge is needed"; a face is not one, it gives its edges),
         "not_flat" (a plane is wanted, the face is curved), "no_axis" (an axis is wanted, the face is not round),
         "no_region" (a sketch line that bounds no closed area), "nothing_here" (the right kind, but no item).

Measure (F38, freeshape/measure.py). The measurement of the current selection, as the desktop shows it beside the
view whenever the selection changes outside a dialog (mainwindow.py `_measure_text`), made by the same code. A query
like refs: it changes nothing, and a read-only Document answers it. Part Studio and Assembly tabs; another kind of
tab is a 400. The body is {"picks": [pick, ...]}: a pick is the refs route's without `want` (a `want` is a 400),
    {"part": id, "kind": kind, "index": n | "entity": id, "point": [x, y, z]}
  with the same 1-based index. In an Assembly `part` is the INSTANCE's id and the element is read on the instance
  where it is placed, so a distance between two instances is the one on screen. Faces, edges, parts and sketch regions
  are measured; a pick of another kind (a vertex, a sketch line or point, a connector) is checked and left out, as
  the desktop leaves it out. 0 to 200 picks (freeshape.picking.MAX_PICKS); unknown fields are refused. A malformed
  body, an unknown part, instance or sketch, or an index out of range is a 400 {"error": "picks[2].index: ..."}
  naming the field.
The reply is {"document", "tab", "revision", "measure": m}. `m` is null when there is nothing to measure (no picks,
none of a measured kind) or the measuring failed (the desktop shows nothing then); otherwise
    {"title": text, "rows": [[label, value], ...], "line": [[x, y, z], [x, y, z]] | null}
  title  "Face", "Edge", "Sketch region" or the part's name (in an Assembly the instance's name) for one item,
         "Measurement" for two, "3 faces" / "4 edges" / "2 parts" / "5 items selected" for more.
  rows   label and value as text, ready to show (units included): one item gives its own facts (Area, Length,
         Radius, Volume, Mass ...), two give Minimum distance, the deltas, Centre to centre, Axis to axis, Angle and
         Plane to plane as they apply, more give the totals. It may be empty.
  line   the two measured points of a distance, in model mm, which the view joins with a line; null when there is
         none (one item, more than two, or two that touch).

Dialogs (I5.3, freeshape/session.py FeatureDialog, freeshape/dialog_schema.py). A feature dialog edits an existing
feature of a Part Studio tab. Every dialog route needs X-Client-Id (a 400 without): the dialog belongs to that client
and lives in its registry entry (made by the first dialog when the client has no socket yet), so it survives a
reconnect, goes when the entry expires and when its Document closes, and any other client id gets a 404 for it.
At most MAX_DIALOGS (8) per client and MAX_DIALOGS_TOTAL (256) in all (409). Bodies take no unknown field.
  open    POST .../features/<fid>/dialog  body {}; 201 {"dialog": did, "document", "tab", "feature": fid, "name",
          "revision", "description", "values", "fields", "active"}. Open is a query, so a read-only Document may open
          one; accept is refused there (423, the dialog stays open).
          description  freeshape.dialog_schema.describe(type, params): fields (key, kind, standard, visible, ...).
                       A Derived's is dialog_schema.derived_describe (I10.2), filled from this Document: choices
                       (document, source, location, base; `disabled` {value: why} marks an option only the desktop
                       takes) and "ticks" lists (parts, sketches, connectors: `options` [[id, label]], `group`).
          values       {key: {"value", "text", "error"?}} for the number, choice, ops, check and text rows; a number
                       row's "value" is the evaluated number (or null), "text" what the person typed (or the stored
                       expression), "error" the message of the last input the dialog refused.
          fields       {key: [item]} for the selection rows; item = {"ok": true, "kind", "ref", "name"}, the refs
                       route's item (name is the Element name the stored reference holds, null for a legacy one).
          active       null on open.
  create  (I6.1) POST .../tabs/<tab>/features/dialog  body {"type": a feature type with a dialog, "picks": [pick,...]
          (optional)}. A pick is the refs route's (1-based indices) with `want` optional. The type's default
          parameters are made as the desktop makes them, the picks seed its selection fields with
          dialog_schema.apply_preselection (run in the engine worker, where the shapes are), and a dialog in create
          mode opens at the rollback position. 201, the same reply as above with "feature": null (the engine gives
          the id at accept) and "type"; the fields hold what the picks chose, a pick no field takes is dropped.
          Updates, previews (the engine is asked for a NEW feature) and cancel are the same routes. Accept sends
          add_feature with no index (the rollback bar, else the end), 200 {"rebuilt", "revision"}, the usual
          `changed` push; 423 read-only. A pick the tab cannot read, an unknown type or a bad body is a 400.
  types   (I6.1) GET .../tabs/<tab>/features/types[?picks=<URL-encoded JSON list of picks>]  200 {"document", "tab",
          "revision", "types": [{"type", "label", "standard", "can_start"}]}, sorted by type. `standard` is false
          for the types with a hand-built row (dialog_schema.custom_feature_types()); `can_start` is true when no
          picks are given, else when a pick would fill one of the type's selection fields. No X-Client-Id.
  update  POST .../dialog/<did>/update  body {"values": {key: value}} (1..64 keys). A number takes text or a number
          and is evaluated by freeshape.expr (units, #variables, 1/2 in), the desktop's rule: an expression that names
          a #variable is stored as text, else as the number; below `min`, or zero where `signed`, is refused. A choice
          or ops value must be one of its options, a check a bool, a text row text, a selection row a list of
          {"kind", "ref"} items (at most 200), a ticks row a list of the ids it lists (a Derived: the desktop's
          rules, dialog_schema.derived_set; a refused tick is in `errors`). Each change goes through on_field_set,
          then fields_to_params. Reply 200
          {"description", "values", "fields", "active", "errors": {key: message}}: `active` is the field the change
          named to fill next (end "Up to face" gives "upto_face"), else null; a refused number is in `errors`, its
          last good value unchanged, the other keys of the call still applied. An unknown key or a value of the
          wrong type is a 400 naming it and nothing is applied.
  accept  POST .../dialog/<did>/accept  body {}; sends replace_feature (the desktop's accept: hole label, loft fold),
          closes the dialog, 200 {"rebuilt", "revision"}, and the `changed` push every edit makes. 423 on a read-only
          Document; a refusal by the engine is a 400 and leaves the dialog open. Under --hosted an existing feature's
          accept is instead one set_param per changed params key (a nested key as a list), rename_feature and
          set_suppressed, one Microversion (hosted/diff.py, I3.3); a changed type falls back to replace_feature.
  cancel  POST .../dialog/<did>/cancel  body {}; closes it, changes nothing, 200 {"cancelled": true}.
  preview (I5.4) Each update also asks the engine for a preview (contract.Engine.preview: the model rebuilt from the
          state before the feature with the dialog's params, stopping there; a query, so no revision, undo step,
          dirty flag or saved byte changes) and the update reply carries its number, "preview": n (null when it
          could not be asked for). When it is ready the server sends, to the sockets of the client that owns the
          dialog and are subscribed to its Document, and to no other socket,
            {"type": "preview", "document", "tab", "dialog": did, "feature": fid, "preview": n, "revision": the
             committed revision, "ok": bool, "outputs": bool, "error": null or a message naming the feature}
          and the client fetches the model with
            GET .../dialog/<did>/preview   (X-Client-Id as for every dialog route) 200 the previewed StudioOutputs in
                the engine wire format, exactly as GET .../tabs/<tab>/outputs sends a tab's (the same decoder reads
                it), with header X-Preview: n; 404 when the dialog has no preview with a model.
          `ok` false with `outputs` true: the feature failed, and the model is the one before it. The server keeps
          only the newest preview per dialog; an update made while a preview is building supersedes any update's
          preview still waiting to start (the engine's queue rule), so a fast run of updates sends a `preview` for
          the first and the last, not for each. Accept and cancel discard the preview, and one that finishes after
          them is dropped.
  base    (F3) GET .../dialog/<did>/base  (X-Client-Id as for every dialog route) 200 the StudioOutputs of the model
          the dialog picks against, in the engine wire format (the GET .../outputs decoder reads it), with header
          X-Revision: the committed revision it was built from. It is the Part Studio built up to just before the
          edited feature (for a new feature: up to the rollback bar), contract.Engine.base_outputs; its `errors` are
          empty and its feature list is the committed one. A client draws it under the preview while the dialog is
          open and resolves picks on it (refs with "dialog": did), so what the pen hits is what the feature can use.
          It is built on each request, from the committed model; fetch it again after a `changed` push.

Mate dialogs (I10.5, freeshape/mate_session.py, the desktop's MateDialog). A mate dialog adds a mate to an Assembly
tab or edits one. X-Client-Id is required, ownership, expiry and the limits (counted together with the feature
dialogs) are as for "Dialogs". The dialog itself (a MateSession) lives in the Assembly tab's engine worker
(contract.Engine.mate_dialog_open / _update / _result / _close); a worker that is restarted loses it, and its next
update is a 400. Every reply but cancel's is a preview: the session previews the mate as the desktop does
(place_for_mate, then solve) on the committed Assembly and puts it back, so nothing changes until accept (no
revision, undo step or dirty flag; a read-only Document may open and update one). Bodies take no unknown field.
  open    POST .../tabs/<tab>/mates/dialog  body {"type": a mate type ("fastened", "revolute", "slider", "cylindrical",
          "planar", "ball", "pin_slot", "parallel", ...: assembly.MATE_TYPES), "picks": [side pick, at most 2]
          (optional; the first fills a, the next on another instance b; one that cannot be used is dropped)} for a
          new mate, or {"mate": mate id} to edit a stored one. 201 {"dialog": did, "document", "tab", "revision",
          ...the view below}. Fewer than two parts in the Assembly is a 400 "Insert at least two parts before adding a
          mate"; so is an unknown type or mate, or a tab that is not an Assembly.
  view    {"mate": the mate id (a new mate's is taken at open), "new": bool, "type", "name", "flip": bool,
           "offset": mm, "angle": degrees, "a": side or null, "b": side or null,
           "placements": {instance id: 4x4 nested lists}, every instance as previewed (a mate with an empty side
                         previews as the Assembly solves without it),
           "values": [{"dof": "rz" | "tz" | "tx" | "ty", "label", "value", "unit": "°" | "mm"}], the mate's Mate
                     values as previewed (empty for fastened and ball),
           "error": null, or the message of a pick the update refused, else the previewed mate's solver error,
           "dof": the previewed Assembly's degrees of freedom,
           "limits": [{"dof", "label", "unit", "min", "max"}] one per free degree of freedom of the type (same order
                     as "values"; min / max null for no bound, degrees or mm),
           "limit_failed": bool (the limits could not be met with the other mates), "limits_active": bool (the preview
                     ended with a limit held), "limit_holds": {dof: the bound it is held at}}
          side = {"instance", "kind": "face" | "edge" | "connector" | "named" | ..., "index": the 1-based element
                  index (null for a connector), "connector": the connector's id (null for a face or edge),
                  "what": "circular edge", "flat face", ..., "world": {"o", "z", "x"} the connector frame placed by
                  the previewed placement of its instance}
  side pick  {"instance": id, "kind": "face" | "edge", "index": 1-based element index (PartOut.names counts),
          "point": [x, y, z] world click point (optional; picks the end of a round face; ignored for an edge)},
          through AssemblyDoc.connector; or {"instance": id, "connector": id} for the instance's own connector
          (a Part Studio's published mate connector or a Standard part's named one, I10.3), through named_connector.
  update  POST .../mates/dialog/<did>/update  body any of {"type", "name": text, "a": side pick or null (clears it),
          "b": the same, "flip": bool, "offset": number (mm), "angle": number (degrees), "turn90": true (the angle
          goes up 90 degrees, modulo 360, after any "angle"), and, for each free degree of freedom <dof> of the type
          ("rz", "tz", "tx", "ty"), "limit.<dof>.min" and "limit.<dof>.max": a number (degrees or mm, as set_limits
          stores it) or null for no bound; both null removes the limit; an end not named keeps its stored value; they
          are applied last, against the type the update leaves}, applied in that order. 200 {"dialog", "document",
          "tab", "revision", ...the view}. A pick that cannot be used, or a side on the instance the other side is
          on ("Pick the second connector on a different part."), leaves that side as it was and its message is the
          reply's "error"; a new mate whose name is still a default one is renamed with its type. An unknown key or
          a value of the wrong type is a 400 naming it and nothing is applied; so is a limit key for a freedom the
          type does not have, or a minimum above its maximum. Changing the type drops the limits of freedoms the new
          type lacks.
  accept  POST .../mates/dialog/<did>/accept  body {}; sends add_mate (new) or replace_mate (edited; it keeps its
          id), one undo step, closes the dialog, 200 {"rebuilt", "revision", "mate": its id}, and the `changed` push.
          A side still empty is a 400 "Pick a mate connector on each of the two parts first." and the dialog stays
          open; 423 on a read-only Document. The mate is stored with the limits the dialog holds (those of freedoms
          its type has). Rename, suppress and delete of mates are the edit route's rename, set_suppressed, delete_mates.
  cancel  POST .../mates/dialog/<did>/cancel  body {}; closes it, changes nothing, 200 {"cancelled": true}.

Relation dialogs (I2.4, freeshape/relation_session.py, the desktop's RelationDialog). A relation dialog adds a relation
(assembly.RELATION_TYPES: "gear", "rack_pinion", "screw", "linear") to an Assembly tab or edits one. X-Client-Id,
ownership, expiry and the limits (counted together with the feature and mate dialogs) are as for "Mate dialogs", and so
is where the session lives (contract.Engine.relation_dialog_open / _update / _result / _close). Every reply but cancel's
is a preview: the session adds the relation as accept would (phase captured at the current Mate values, so nothing
moves) on the committed Assembly, solves, reads and puts it back. Bodies take no unknown field.
  open    POST .../tabs/<tab>/relations/dialog  body {"type": a relation type} for a new relation, or {"relation":
          relation id} to edit a stored one. 201 {"dialog": did, "document", "tab", "revision", ...the view below}.
          An Assembly with no mate that has a freedom is a 400 "Add a mate before adding a relation"; so is an unknown
          type or relation, or a tab that is not an Assembly.
  view    {"relation": id (a new relation's is taken at open), "new": bool, "type", "name", "ratio": number in the
           type's unit, "ratio_unit": "turns/turn" | "mm/mm" | "mm/rev", "reverse": bool, "same_mate": bool (a screw:
           one mate field, mate_a, fills both sides), "mate_a", "mate_b": mate id or null, "dof_a", "dof_b": the
           freedom used on that side ("rz", "tz", ...; the first of the kind the type needs unless chosen) or null,
           "freedoms": {"a", "b": [{"dof", "label", "unit"}]} the chosen mate's freedoms of the kind that side
           needs, "offered": {"a", "b": [{"mate", "name", "type"}]} the mates each side can take (a gear side: a
           mate with a rotation; a rack and pinion's a: a rotation, b: a translation; a screw: a mate with both,
           i.e. a cylindrical one),
           "placements": {instance id: 4x4 nested lists}, "error": null, or why the relation cannot be stored yet
           (the Assembly's `_check_relation` message) or the solver's message for it, "dof": the previewed degrees
           of freedom}
  update  POST .../relations/dialog/<did>/update  body any of {"type", "name": text, "mate_a": mate id or null
          (clears it), "mate_b": the same, "dof_a", "dof_b": a freedom of the chosen mate (for a mate with several
          of the kind), "ratio": a non-zero number in the type's unit, "reverse": bool}, applied in that order. 200
          {"dialog", "document", "tab", "revision", ...the view}. A mate with no freedom of the kind its side needs
          is a 400 naming the key ("mate_a: Slider 1 (slider) lacks a rotation freedom, which a Gear relation needs here") and
          nothing is applied; so is an unknown key or a value of the wrong type. Changing the type clears a side
          whose mate no longer fits; a new relation whose name is still a default one is renamed with its type.
  accept  POST .../relations/dialog/<did>/accept  body {}; sends add_relation (new) or replace_relation (edited; it
          keeps its id), one undo step, closes the dialog, 200 {"rebuilt", "revision", "relation": its id}, and the
          `changed` push. A side still empty, or a relation the Assembly refuses, is a 400 and the dialog stays open;
          423 on a read-only Document.
  cancel  POST .../relations/dialog/<did>/cancel  body {}; closes it, changes nothing, 200 {"cancelled": true}.

The live channel (I1.5). `GET /ws?client=<id>` (the id is 8..64 of letters, digits, `_`, `-`; the server makes one
when it is missing) upgrades after the same Host and Origin checks as every route. `&document=<id>` subscribes to
that open Document (a single-Document server subscribes to its one Document when none is named); a socket may also
send {"type": "subscribe", "document": id} and {"type": "unsubscribe", "document": id}. A message that acts on a
Document names it in "document" (an edit; the single-Document server defaults it). The server sends
    {"type": "hello", "client", "document": {"id", "name"}, "tabs": [tab entries + "revision"], "read_only", "holder"}
A subscribe, unsubscribe, edit or sketch.* message may carry "workspace": <name> (default main); a sketch.* message
for a sketch in another Workspace must. Under --hosted the hello, the
open reply and every push carry "workspace" beside "document"; a socket gets only the pushes of the (Document,
Workspace) it subscribed to.
and then pushes, to every socket subscribed to that Document, each message carrying "document": <id>,
    {"type": "lock", "document", "read_only", "holder"}   when the lock is lost or taken over
    {"type": "closed", "document"}                        when the Document is closed
    {"type": "changed", "client": <id that made the edit or null>, "base": <its base revision or null>,
     "rebuilt": [tab ids], "revisions": {tab id: revision}, "saved": [tab ids]}   after an edit or a save
    {"type": "tabs", "tabs": [...]}                                               when a tab's state/error/dirty changed
Background open (I3.2). POST .../open registers the Document as soon as its tab list is read and answers with every
tab "loading"; a task then opens the tabs one at a time, each under the session lock, and pushes `tabs` as each moves
to "ok", "error" or "failed". While it runs the tab list (the open reply, GET .../tabs, the hello) never waits for the
lock: it is the last one built when a load holds it. A route that needs a tab's model (edit, refs, measure, outputs,
display with no stored manifest, dialogs) loads that tab first under the lock, so it waits for the load, as it waits
for any call holding the lock. Closing the Document stops the task and ends its workers.
A client may send {"type": "hello"} (answered with hello), {"type": "ping", "t": x} (answered with
{"type": "pong", "t": x}) and {"type": "edit", "id", "tab", "edit", "base"} (answered with {"type": "edited", "id",
"rebuilt"} or {"type": "error", "id", "message"}). An HTTP edit names its sender with the headers X-Client-Id and
X-Base-Revision (both optional). The server records both. Under --hosted a stale base revision only brings notices
(I3.4, freeshape/hosted/notices.py): the edit is applied, and a set_param replacing a value another person set in a
Microversion newer than the base sends that person's sockets {"type": "overwritten", "document", "workspace", "tab",
"feature", "key", "by": {"person", "name"}, "value", "was"}. An edit with no base brings none.
Autosave and idle close (I2.6, freeshape/autosave.py). Edits made here live in the session until `save`, so a Document
whose lock this server holds is autosaved to `<data dir>/autosave-server/<lock instance id>/` every `--autosave-interval`
seconds (30) and a few seconds after each burst of edits, when something changed; a save removes it. The desktop never sees
that folder. An autosave whose holder still holds a fresh lock is live and not touched; one whose holder's lock is gone or
stale is recoverable. `POST .../open` and `GET /documents` carry `autosave` (null, or {"time", "count", "tabs", ...}) for a
recoverable one; only `recover` and `discard-autosave` (and a close that says {"discard": true}) delete it. When no client has
a socket on an open Document for the client expiry time (`--client-expiry`), the server autosaves it, closes the session and
releases the lock (a `closed` message with "reason": "idle" goes to a client that comes back). A graceful stop and a plain
close autosave too. The server never writes an autosave over the Document.
State of one person lives in `ClientRegistry`, keyed by client id, kept `client_ttl` seconds (default 600, option
`--client-expiry`) after the client's last socket closes; a reconnect with the same id finds its entry.

Every call into the session holds one lock (the session has none) and runs on a thread pool, never on the event
loop; /health and the other routes that need no session never wait for it. Errors are JSON {"error": message}: 400 a bad edit or body, 403/421 a wrong Host
or Origin, 401 no identity under serve --hosted (any route but /health, and the WebSocket upgrade; I2.1,
freeshape/hosted/identity.py), 404 an unknown route or tab, 405 a wrong method, 411 no Content-Length on a POST, 413 a body over
1 MB, 415 a POST that is not application/json, 500 anything unexpected (generic body; detail on stderr).

Sketch sessions (I7.3, freeshape/sketch_session.py, ADR 0015). A sketch is edited on the server, over the live channel,
one sketch per client id, kept in that client's registry entry: it survives a reconnect with the same id. Every message
is JSON text on /ws with "type", an optional "id" (a string of at most 64 characters or an integer, echoed in the
answer) and "document" (needed by sketch.open on a Documents root, as for an edit; on the others it may be left out).
The answer goes to the sending socket only. A message with an unknown field, a value of the wrong type or anything the
sketch cannot take is answered with
    {"type": "error", "id", "for": <the message type>, "message": a sentence naming the field}
and changes nothing; the socket stays open. A step that is refused leaves the sketch and its undo stack as they were.
Each refusal is one line in the server log, "sketch refused: tab <tab> sketch <feature id, or name of a new one>:
<message type>: <reason>" (a refused sketch.drag.move is left out: a drag sends many a second).
  sketch.open   {"type": "sketch.open", "document", "tab", "feature": id}  an existing sketch feature of a Part Studio, or
                {"type": "sketch.open", "document", "tab", "plane": ref}   a new sketch on a plane reference, as a sketch's
                "plane" param stores it: {"kind": "std", "name": "Top" | "Front" | "Right"}, {"kind": "plane", "fid"}
                or {"kind": "face", "face", "origin", "xdir"}, which is the refs route's "plane" item for a face sent
                as it is, not wrapped again; a face that is not planar is an error naming it. Refused while this client has a sketch open, and past MAX_SKETCHES.
                Answer {"type": "sketch.opened", "document", "tab", "feature": id or null, "name", "plane", "sketch",
                "status", "can_undo", "can_redo", "frame", "edges", "revision"}:
                  sketch   {"points": {id: [u, v]}, "entities": {id: entity}, "constraints": [constraint]}, the
                           freeshape.sketch format (an existing sketch exactly as its params store it);
                  status   {"ok", "dof", "entities": {id: "free" | "defined" | "conflicting"}, "points": {id: same},
                           "constraints": {id: "ok" | "conflicting"}} (sketch_session.status_of);
                  frame    {"origin", "xdir", "ydir", "normal"} and edges [{"pick", "points", "heights", "height"}]: the engine's
                           sketch_frame (contract.Engine.sketch_frame, I7.1);
                  revision the tab's revision the frame and the edges were read at; name "Sketch <n>" for a new
                           sketch;
                  restored hosted only, and only when a draft was put into the session (I4.4, "Sketch drafts"):
                           {"by": {person, name}: who drew the draft, "updated": ISO 8601 UTC of its last write}.
  sketch.frame  a push, never asked for (FS-78): {"type": "sketch.frame", "document", "tab", "feature", "frame", "edges",
                "revision"}, sent to the sockets of the client whose sketch is open on `tab` after every rebuild of
                that tab (an edit by any client, undo, redo, recover, a save that commits the open sketch). `frame`,
                `edges` and `revision` replace the ones sketch.opened gave: the edges are numbered by the model as it
                is, so a pick from an older list would name another edge, or none. The sketch, its undo stack and a
                drag in progress are untouched. When the engine cannot give the frame any more (the sketch's plane
                or feature is gone) nothing is sent, the server logs it, and the session keeps what it had.
  sketch.add    {"type": "sketch.add", "shape", "picks", "construction"?, "radius"?, "sweep"?, "sides"?, "mode"?,
                "width"?, "minor"?, "closed"?, "constraints"?}
                shape "point" (1 pick), "line" (start, end), "rect" (corner, opposite corner), "center_rect" (centre,
                corner), "circle" (centre, and "radius"), "arc3" (start, end, a point it passes through: a clockwise
                pick swaps the ends), "arc_center" (centre, start, end direction, and "sweep": below 0 the pen went
                clockwise), "polygon" (centre, corner, and "sides" 3 to 30, "mode" "inscribed" or "circumscribed"),
                "slot" (the two end centres, and "width"), "ellipse" (centre, major-axis end, and "minor", the minor
                radius), "spline" (2 to 200 picks, and "closed"); each field is refused on the other shapes. Built
                by freeshape.sketch_ops. A pick is [u, v] (a new point, sketch coordinates)
                or {"at": [u, v], "point": id} (that existing point). constraints [{"type", "refs", "value"?}] (at
                most 64) are attached in the same step: a ref is an id in the sketch, "$p<i>" (the point of pick i)
                or "$e<i>" (entity i of "made"); a coincident between a new point and an old one merges them.
  sketch.delete {"type": "sketch.delete", "ids": [entity, point or constraint id]}  (and what depends on them)
  sketch.construction {"type": "sketch.construction", "ids": [entity id], "value"?: bool}  (no value: turn over)
  sketch.undo, sketch.redo  {"type": ...}  inside the session; nothing to undo or redo is an error
                Each of these four answers {"type": "sketch.changed", "document", "tab", "feature", "name", "plane",
                "sketch", "status", "can_undo", "can_redo"}, the whole sketch after the step's solve; sketch.add adds
                "made": {"points": [point id per pick], "entities": [ids the builder returned]}: for a polygon the lines
                round from the corner then its construction circle; a slot top line, bottom line, arc at pick 0, arc
                at pick 1, construction centre line; an ellipse or spline one id.
  sketch.state  {"type": "sketch.state"}  answers {"type": "sketch.state"} with the fields of sketch.opened, the
                frame, edges and revision as the newest sketch.frame gave them (a client that reconnected asks for it).
  sketch.plane  {"type": "sketch.plane", "plane": {"kind": "std", "name": "Top" | "Front" | "Right"}}  moves the open
                sketch, new or stored, to another default plane (no other reference is taken: a stored sketch could
                be put on a face its own later features make). Points are in plane coordinates, so what is drawn
                keeps its numbers and goes with the plane; the stored feature changes at sketch.commit. It is one
                step of the session: can_undo is true afterwards, the redo stack is dropped, and sketch.undo puts
                the plane back with the sketch. The plane it is on already is no step. Refused while the sketch
                holds used model geometry of any kind (it lies where the old plane saw it).
                Answers {"type": "sketch.state"} with the fields of sketch.opened: the new plane, its frame and the
                edges measured from it. A sketch.undo or sketch.redo that crosses a plane change answers the same
                way (not sketch.changed), since the frame and the edges change with the plane.
  sketch.commit {"type": "sketch.commit"}  writes the sketch through the normal edit path: replace_feature (an
                existing sketch) or add_feature (a new one, at the rollback bar), so the `changed` push and the revision
                are an edit's; the regions and names come from the rebuild. Answer {"type": "sketch.committed",
                "document", "tab", "feature": the feature id, "rebuilt", "revision"}; the session ends. On a read-only
                Document the answer is the error with "locked": true and "holder", and the session stays open; so does
                it when the engine refuses the feature.
  sketch.cancel {"type": "sketch.cancel"}  ends the session, changes nothing: {"type": "sketch.cancelled", "document",
                "tab", "feature"}.
Dragging in a sketch (I7.4; Sketcher.mouse_drag is the model). The sketch stays as it is while a drag lasts; a drag
is one undo step. Other steps, undo, redo and commit are refused while one is open.
  sketch.drag.begin {"type": "sketch.drag.begin", "point": id | "entity": id, "at": [u, v]}  start dragging a point
                (not the origin) or an entity (a circle's radius follows `at`; a line or arc moves by its points) from
                `at`, sketch coordinates. Answer {"type": "sketch.drag.begun", "follow"} (see the next message).
  sketch.drag.move  {"type": "sketch.drag.move", "at": [u, v], "t"?: number}  move the item by the offset from the
                start, or as near to that as the constraints let it, with what is joined to it (FS-78,
                freeshape/sketch_drag.py). `t` is the client's send time. The answer {"type": "sketch.drag.moved", "t":
                echoed, "at": echoed, "solve_ms": the server's solve time, "points": {id: [u, v]}, "radii": {entity id:
                r}, "held": bool, "follow": {"points": {id: [du/dx, dv/dx, du/dy, dv/dy]}, "radii": {id: [dr/dx,
                dr/dy]}}} comes from a solve off the event loop; `held` is true when the item is not where the pointer
                has it; `follow` is how far everything moves per mm the pointer goes on from `at`, to draw the next moves
                before their answers. Latest wins: a move that arrives while one is solving replaces any waiting move,
                and the replaced move gets no answer. The sketch itself is unchanged until the end.
  sketch.drag.end   {"type": "sketch.drag.end", "cancel"?: bool}  waits for the waiting move to be solved, then keeps
                the last solved result as one undo step and answers sketch.changed (as the steps above); a drag
                that never got anything to move, or left everything where it was, adds no step; `cancel` drops the result.
  sketch.constrain {"type": "sketch.constrain", "tool", "picks": [point or entity id, ...]}  apply a constraint tool as
                the desktop does, through freeshape.sketch_ops.constraints_for (I7.5). `tool` is one of coincident,
                horizontal, vertical, parallel, perpendicular, tangent, equal, midpoint, concentric, symmetric, fix,
                normal; picks are ids of the sketch's points and entities (not constraints), in the order clicked
                (symmetric: the axis is the third). A tool that cannot use the picks is an error naming "picks". The
                client never maps picks to constraint types itself. Answer {"type": "sketch.constrained",
                "accepted": bool, "made": [new constraint ids], "conflicts": [new constraint ids the solve could not
                meet or skipped (no equation for those items)], ...the fields of sketch.changed}. accepted false: the sketch,
                its status and the undo stack are exactly as before (no step); accepted true: one undo step. When
                every relation the picks would make is already in the sketch (same kind, same items), nothing changes
                (no step, same revision) and the answer carries "already": true and "kind": the tool, with accepted
                true and made []; when only some exist, the new ones are added and the answer is an ordinary add.
  sketch.unconstrain {"type": "sketch.unconstrain", "constraint": constraint id}  remove that one constraint, one step
                (the field is not "id": that stays the request id); answers sketch.changed.
  sketch.fits   {"type": "sketch.fits", "selection": [point or entity id, ...]}  no change, allowed during a drag;
                answers {"type": "sketch.fitted", "selection", "tools": [tool names that take it, in the order above]}.
Dimensions, trim, fillet and use edge (I7.6). Each answers {"type": "sketch.changed", ...the fields above, "made": {...}}
and is one undo step; a refusal is the error message and changes nothing. A number is a JSON number or the text of an
expression (freeshape.expr: units, 2*10, #variable, evaluated with the Document's variables as the Part Studio has them
when the sketch opened; a bare number in an angle is degrees). An expression that names a #variable is stored on the
dimension as its "expr", as the desktop does.
  sketch.dimension {"type": "sketch.dimension", "picks": [id] or [id, id], "pos"?: [u, v], "kind"?, "value"?}  add a
                dimension as the desktop's Dimension tool does (sketch_ops.dim_spec). The client sends picks, never the
                constraint type: one line gives its length (distance), one circle its diameter, one arc its radius, two
                lines the angle (degrees) or, when parallel, their distance; a point or a circle or arc centre with a
                line, or two points or centres, a distance; two circles or arcs about one centre (and not the same
                size) an offset, the gap between the two curves, stored with refs [larger, smaller]. Two points far apart in both directions give an hdistance
                or vdistance when `pos` (where the number sits, kept at that offset as the geometry moves) lies beside
                their box. "kind" (the field is not "type") names the dimension instead, as a client's chooser does:
                distance, hdistance or vdistance for two points or centres; distance for two lines that are not
                parallel (the perpendicular distance of one end of the second line from the first line: the end
                farther from it, stored as a distance of [point, line]; no parallel constraint is added); any other
                kind must be the one the picks give, else an error naming "kind".
                "value" defaults to the current measure; given, the geometry follows. A dimension the others already
                fix, or that cannot be met with them, is an error naming "picks" or "value". made {"constraint": id,
                "type": distance | hdistance | vdistance | radius | diameter | angle, "value", "expr"?}.
  sketch.dimension.set {"type": "sketch.dimension.set", "constraint": a dimension's id, "value"?, "pos"?: [u, v]}  change
                the value (any dimension: those above and an offset) and / or move the label (one of the two is
                needed). A value the other dimensions refuse (or 0 or less, but for an angle) is an error naming
                "value" and the sketch is as it was. made {"constraint", "value", "expr"?}.
  sketch.fillet {"type": "sketch.fillet", "point": a corner point's id, "radius": number or expression}  round the corner
                where exactly two lines meet (sketch_ops.fillet_corner). made {"arc": id, "constraint": the arc's radius
                dimension, which sketch.dimension.set can change}. A radius too large for the lines, or a point that is
                not such a corner, is an error.
  sketch.trim   {"type": "sketch.trim", "entity": an entity's id, "at": [u, v]}  remove the piece under `at` as the
                desktop's Trim tool (sketch_ops.trim): a line is cut back to its neighbouring crossings with other lines,
                circles and arcs; a circle or arc goes whole. made {"removed": id, "made": [ids of the lines left]}.
  sketch.extend {"type": "sketch.extend", "line": a line's id, "end": "p1" | "p2"}  lengthen that end to the nearest
                crossing beyond it (sketch_ops.extend). made {"point", "target", "from", "to"}. Nothing to reach is an error.
  sketch.text   {"type": "sketch.text", "at": [u, v], "text": 1 to 200 characters, "size"?: mm > 0 (default 10), "font"?:
                family (default "Arial"), "bold"?, "italic"?: bool, "angle"?: degrees}  add a text with its bottom-left at
                `at` (SketchSession.add_text). Longer text is refused. made {"entity", "point", "font": as asked, "used": the
                family drawn, "fallback": true when the font is not installed and another is drawn}. Every sketch state
                (sketch.changed, sketch.state) carries "outlines": {text id: [[[u, v], ...], ...]} while the sketch holds text.
  sketch.text.set {"type": "sketch.text.set", "entity": a text's id, and any of "text", "size", "font", "bold", "italic",
                "angle" as sketch.text takes them}  change those fields of the text. made as sketch.text.
  sketch.import (I3.10) is an HTTP route, not a message: a file is too big for the live channel.
  POST /documents/<id>/tabs/<tab>/sketch/import?name=<file name>[&scale=<number > 0>][&x=<u>&y=<v>]   body: the file's
                bytes (application/octet-stream, at most MAX_UPLOAD, Content-Length required; X-Client-Id required: the
                sketch is that client's). The reader is chosen by the extension of `name`, .dxf (freeshape.dxfimport) or
                .svg (freeshape.svgimport); only what follows the last `/` or `\\` of the name is used and nothing is read
                from or written to a server folder. The curves are added to the client's open sketch on `tab` as one
                step (SketchSession.import_file, through freeshape.sketchimport): `scale` multiplies the file's
                millimetres (default 1); with `x` and `y` (both or neither) the centre of the curves' box is put at that
                sketch point, else the file's own origin is the sketch's. 200 {"type": "sketch.changed", ...the sketch's
                state as every step answers it, "made": {"name", "entities": [ids], "made": counts by type, "input",
                "dropped_short", "dropped_duplicate", "open_ends": count, "bbox", "skipped"}}; the same
                sketch.changed is pushed to the client's sockets, so its sketch store takes it as it takes any step.
                400 for a name without .dxf or .svg, a file that cannot be read, one with no curve, a bad scale or point,
                or a sketch that is not open on `tab` for this client (nothing changes); 413 over MAX_UPLOAD (from the
                Content-Length, before the body is read); 415 for a Content-Type that is not application/octet-stream;
                423 on a read-only Document.
  sketch.use_edge {"type": "sketch.use_edge", "pick": {"part", "index"}: an `edges[].pick` of sketch.opened or of
                the newest sketch.frame, "construction"?: bool (default true), "revision"?: the `revision` that came
                with that edge list}  With "revision", a pick whose list is older than the tab is refused (an error
                naming "pick") instead of being read against the new numbers; the sketch.frame with the new list is
                on its way or already there. Bring a model edge in as fixed geometry through the engine's
                project_edge, with its reference stored as `src` so it follows the part (the desktop's Use tool). An
                edge that is neither straight nor circular on the plane is an error. An edge already in the sketch is
                not added again (no step; "construction" given sets the flag of the one there). made {"entity": id
                (a point id for an edge seen end-on), "points": [its point ids], "reused": bool}.
Mirror and patterns (I14.1). The desktop's three copy tools (sketch_ops.mirror, linear_pattern, circular_pattern); each
answers sketch.changed with "made" and is one undo step; nothing is stored but the copies (no mirror or pattern object).
Ids are entity ids (a point id is refused); a count, spacing or angle is a number or an expression (not kept); every
refusal is the error message naming the field, and the sketch, its status and both stacks are as they were.
  sketch.mirror {"type": "sketch.mirror", "ids": [entity id, ...], "line": a line's id that is not in ids,
                "preview"?: bool}  copies linked by one symmetric constraint per point pair naming the line, equal for
                circles; points on the line are shared. made {"entities": [the new ids]}.
  sketch.linear_pattern {"type": "sketch.linear_pattern", "ids", "line": the direction line, "at": [u, v] (the tapped
                point: the copies go towards its side of the line), "count"?: 2 to 500, default 3, "spacing"?: default
                1.25 times the selection's extent along the direction, at least "floor" (0 if left out), zero and
                negative allowed, "floor"?: number, "preview"?}  count - 1 plain copies keeping the shape constraints
                among the copied items. made {"entities", "count", "spacing", "direction": [du, dv]}.
  sketch.circular_pattern {"type": "sketch.circular_pattern", "ids", "centre": [u, v] or {"at", "point"} (that point's
                position is used, not a link), "count"?: 2 to 500, default 6, "angle"?: degrees, default 360, zero and
                negative allowed, "preview"?}  360 divides by the count, any other angle by count - 1. made
                {"entities", "count", "angle", "centre": [u, v]}.
  sketch.offset {"type": "sketch.offset", "entity": a line's, arc's or circle's id, "distance": number or expression
                (not 0; negative is the other side), "both"?: bool, "preview"?}  the desktop's Offset tool
                (sketch_ops.offset): a copy of the whole chain of lines and arcs the entity is in, or of the circle,
                held by one offset dimension (sketch.dimension.set changes it). Positive is outward on a closed chain
                and a circle, left of an open chain's direction. "both" makes both sides. A distance too large for
                the shape is an error naming "distance". made {"entities": [the new ids], "constraint": the
                dimension's id}.
  "preview": true runs the same call on a copy of the sketch and answers {"type": "sketch.previewed", "for": the message
                type, "made": as above, "outlines": [[[u, v], ...], ...]} (Sketch.polylines(eid, 24) of each new entity
                in made.entities order; text gives one per glyph outline); no step, no revision change, no broadcast.
                The same message without preview makes the same entity ids. Refused during a drag like the steps.
Limits: count at most 500, and the copies must fit 5000 points and entities (an error naming "count").
When the client's registry entry expires, or the Document closes or the server stops gracefully, an unfinished sketch is
written into the Document's autosave (I2.6) before the session is dropped: the tab's autosaved data holds the sketch
feature (an existing one with the session's params, a new one added at the rollback bar), the open session is not
changed, and recover brings it back as an unsaved edit. It stays in every later autosave of that Document while it is
open on this server. Under --hosted none of that happens (there is no autosave): drafts hold unfinished sketches.
Sketch drafts (I4.4, hosted only, freeshape/hosted/drafts.py). An open sketch's state ({"name", "plane", "sketch"}, as
sketch.state shows them) is written to the sketch_draft table, keyed (Document, Workspace, tab, feature): 1 s after
each burst of changes, and at least every 5 s while changes keep coming (`draft_burst`, `draft_interval`). A new
sketch's key is "new:<hash of its plane reference>:<client id>". sketch.commit and sketch.cancel delete the draft;
save commits no sketch (I1.7). When the claim ends without the holder's commit or cancel (taken over or granted, the
30 s lapse after its last socket closed, its client's expiry) the sketch is committed into its tab as one Microversion
by its holder (the person who opened it: replace_feature, or add_feature for a new sketch, the path sketch.commit
takes) and its draft is deleted; a sketch that shows what its feature holds makes no Microversion. A POST close or an
idle close commits the Document's open sketches the same way; a lost lease or a deleted Document does not, and keeps
their drafts. A commit that fails is logged and the draft kept. After a restart the drafts are still there: the next
sketch.open of that feature by anyone with edit (for a new sketch: the next new sketch on the same plane reference,
on the same tab; it takes the newest such draft over) puts the draft into the session as one undo step (undo goes
back to the sketch as stored) and answers with "restored". A draft that cannot be put in is logged and the sketch
opens as stored.

Export roots (I11.13). `--export-root NAME=PATH` (repeatable; NAME as a file root's, and different from every file root's)
names a writable folder an export can be saved into, for a program on the same machine that reads it (Bambu Studio);
see freeshape/export_roots.py. PATH must be an existing folder this user can write. Serve refuses to start when a root
is equal to, inside or around the Documents root, a served or registered Document, the data folder, a file root or
another export root, so a saved export can never replace a Document or a library file. An export root is not listed or
browsed (GET /files/<export root> is 404) and a file root is never written to.
  POST /diagnostics/drag  body (application/json, at most 64 KiB): {"session", "client", "ua": text, "samples": [at most 500
                         {"rtt_ms", "solve_ms", "t"}: finite numbers, not negative]}; needs a data dir (404 without, unless --hosted);
                         appended as one JSON line to <data dir>/diagnostics/drag-rtt.jsonl (a fixed path); 204, else 400
                         (scripts/hosted/drag_rtt.py summarises the file). Under --hosted
                         the samples also feed /metrics' freeshape_drag_rtt_seconds and freeshape_drag_solve_seconds
  POST .../tabs/<tab>/export  body (application/json, at most MAX_BODY): {"root": an export root's name, "name": file
                         name (optional; the tab's name), "format": "step" | "stl", "parts", "preset", "defl", "angle",
                         "ascii" (as the GET route; "parts" a list of ids), "replace": true | false (default false)}.
                         The export is made by `_make_export`, the GET route's own code, then saved as `<name>.step` or
                         `.stl`, one path component made by `export_options.export_file_name`, written by
                         `ExportRoot.write` off the event loop. 201 {"root", "name", "bytes", "replaced", "skipped": [names
                         of surface bodies left out of an STL]}; 400 as the GET route, and for a body key that is not
                         one of those; 404 for a root that is not an export root; 409 {"error": "exists", "name"} when the
                         name is taken and "replace" is not set, 409 when it is a symlink, a folder or another thing that
                         is not a regular file; 413 for an export over MAX_EXPORT_SAVE; 507 when the folder is full.
                         No reply names a server path. A read-only Document can save an export.

File roots (I11.2). `--file-root NAME=PATH` (repeatable; NAME is 1 to 32 of a-z 0-9 -; PATH an existing folder) names a
read-only folder of STEP files; see freeshape/file_roots.py. Nothing writes into a root, a request value is never joined
to a path (`dir` is looked up in the index's folders, files are reached by opaque entry ids) and symlinks are left out.
  GET /files             {"roots": [{"name", "files", "max_upload"}]}; builds each root's index on first use, off the loop
  GET /files/<root>      {"root", "dir", "q", "dirs": [{"name", "path", "files"}], "entries": [{"id", "name", "file",
                         "path", "size", "description", "tags", "licence", "authors", "url"}], "total", "offset",
                         "limit"}. `dir` is a folder path from a "dirs" item ("" or absent: the root; 404 for any other
                         value); `q` searches by name, tags and path (below `dir` when given; "dirs" is then empty);
                         offset (0 or more) and limit (1 to 500, default 200; more is cut to 500) page "entries".
                         "licence", "authors" and "url" are as the root's manifest.csv wrote them, or null.
  POST /files/<root>/rescan  body {}; rebuilds the index; {"root", "files"}
  POST .../tabs/<tab>/import with {"root", "entry"}: the entry's file is read through the index (409 if it is no longer a
                         regular file inside the root, 404 for an unknown root or entry) and imported
                         as an upload named after the file; `new_tab` works as for an upload. MAX_UPLOAD does not apply:
                         the file is on the server already. The one size refusal (413, from the file's size, before it
                         is read) is MAX_ROOT_IMPORT, 2 GiB, the largest imported file a Document can read back.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextvars
import errno
import functools
import gzip
import functools
import json
import math
import os
import re
import signal
import socket
import sys
import threading
import time
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import autosave as AS
from . import blobstore
from . import doc_lock
from . import doc_thumbs
from . import export_roots as ER
from . import file_roots as FR
from . import gitstore as G
from . import importjob
from . import uploads

BIND_HOST = "127.0.0.1"
MAX_BODY = 1024 * 1024
DRAG_BODY = 64 * 1024            # POST /diagnostics/drag: the body limit
DRAG_SAMPLES = 500               # ... and the samples in one batch
DRAG_FILE = ("diagnostics", "drag-rtt.jsonl")   # under the data dir; the path is fixed, no request value joins it
MAX_EXPORT_SAVE = 256 * 1024 * 1024     # most bytes an export saved into an export root may hold (I11.13)
CONNECTION_TIMEOUT = 15.0       # seconds an idle keep-alive connection is kept open
SESSION_THREADS = 8             # threads for session calls (they queue on the session lock, one runs at a time)
BODY_DEADLINE = 30.0            # seconds for the whole body of one request
DEFAULT_PORT = 8765
READY_PREFIX = "FREESHAPE_SERVE_READY"
LOCK_PROGRAM = "browser"        # the holder name this server writes in a Document's lock file
LOCK_REFRESH = doc_lock.REFRESH_INTERVAL     # seconds between lock heartbeats (tests lower it)
AUTOSAVE_INTERVAL = 30.0        # seconds between autosaves of a Document that changed
AUTOSAVE_BURST = 3.0            # seconds after an edit, with no further edit, before the burst is autosaved
MAX_OPEN_DOCUMENTS = 1          # the open-Document limit in folder mode; see `_Server._open_refusal`
HOSTED_MAX_OPEN = 32            # the default `--max-open` under `serve --hosted` (I3.1)
MAX_NAME = 100                  # longest Document name POST /documents accepts
MAX_FOLDER = 80                 # longest folder name made from it
_DOC_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_WORKSPACE = re.compile(r"[A-Za-z0-9_.-]{1,64}")           # I1.10: a Workspace name (hosted); folder mode has only main
MAIN = "main"
# hosted: `@<microversion id>` where a Workspace name goes names the read-only session at that Microversion
_AT = re.compile(r"@([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")
_CHANGES = frozenset({"edit", "delete", "share"})          # the access actions that change something


def at_of(workspace):
    """The Microversion id an at-session's Workspace name `@<id>` names, or None for any other name."""
    hit = _AT.fullmatch(workspace) if isinstance(workspace, str) else None
    return None if hit is None else hit.group(1)


def session_key(doc_id, workspace=MAIN):
    """The key of an open session in `_Server.docs`: the Document id for its main Workspace (so folder mode keys are
    unchanged), `<id>@<workspace>` for any other. A Document id has no '@', so the two never collide (I1.10)."""
    return doc_id if workspace in (None, MAIN) else f"{doc_id}@{workspace}"


def split_key(key):
    """(Document id, Workspace name) of a `session_key`."""
    doc_id, _, workspace = key.partition("@")
    return doc_id, workspace or MAIN
_TAB_PATH = re.compile(r"^/tabs/([A-Za-z0-9_-]{1,64})/(outputs|mesh\.json|edit)$")
_DOC_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})"
                       r"(?:/(open|close|take-over|save|tabs|recover|discard-autosave|archive|rename|shares"
                       r"|versions|history|restore|compare|link-updates|merge/preview|merge)"
                       r"|/tabs/([A-Za-z0-9_-]{1,64})(?:/(outputs|mesh\.json|display|edit|rename|refs|measure|assembly/types"
                       r"|assembly/standard-parts|assembly/standard-plan|sketch/import))?)$")
_VERSION_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})/versions/([A-Za-z0-9_-]{1,64})(/studios)?$")   # hosted only
_MESH_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})/meshes/([^?]{1,200})$")     # I1.3: the key is checked by the route

# A browser spec's view of the server (I2.8): with FREESHAPE_MESH_LOG=<file> in the environment, each GET of a mesh block
# appends one line "<status> <body bytes> <path>" to that file. Unset (every real run), nothing is logged.
_MESH_LOG = os.environ.get("FREESHAPE_MESH_LOG") or None


_DISPLAY_CACHE_MAX_MB = 2048


def _display_cache_cap():
    """Folder mode (I3.6): the most bytes display-cache/ may hold when a Document opens, from $FS_DISPLAY_CACHE_MAX_MB
    (megabytes, default 2048; an unreadable value is the default)."""
    raw = os.environ.get("FS_DISPLAY_CACHE_MAX_MB")
    try:
        mb = _DISPLAY_CACHE_MAX_MB if not raw else float(raw)
    except ValueError:
        mb = _DISPLAY_CACHE_MAX_MB
    return max(0, int(mb * 2 ** 20))


def _tab_load_delay():
    """Test hook (I3.2): with FREESHAPE_TEST=1 and FS_TAB_LOAD_DELAY=<seconds> in the environment, each tab's background
    load waits that long first, so a test can act while a Document is loading. Inert in every real run (0)."""
    if os.environ.get("FREESHAPE_TEST") != "1":
        return 0.0
    try:
        return max(0.0, min(float(os.environ.get("FS_TAB_LOAD_DELAY") or 0), 600.0))
    except ValueError:
        return 0.0


def _log_mesh_request(request, resp):
    try:
        size = len(resp.body) if isinstance(resp.body, (bytes, bytearray)) else 0
        with open(_MESH_LOG, "a", encoding="utf-8") as f:
            f.write(f"{resp.status} {size} {request.raw_path.split('?', 1)[0]}\n")
    except OSError:
        pass
_THUMB_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})/thumbnail$")
_DOC_VERBS = {"open": "POST", "close": "POST", "take-over": "POST", "save": "POST", "tabs": "GET", "recover": "POST",
              "discard-autosave": "POST", "archive": "GET", "rename": "POST", "shares": "GET",
              "versions": "GET", "history": "GET", "restore": "POST", "compare": "GET", "link-updates": "GET",
              "merge/preview": "POST", "merge": "POST"}
_HOSTED_DOC_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})$")       # DELETE, hosted mode only (I1.9)
_WORKSPACES_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})/workspaces(?:/([A-Za-z0-9_-]{1,64}))?$")  # hosted
_TEAM_PATH = re.compile(r"^/teams(?:/([A-Za-z0-9_-]{1,64})(/members)?)?$")  # I2.4, hosted mode only
_DIALOG_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})/tabs/([A-Za-z0-9_-]{1,64})"
                          r"(?:/features/(?:([A-Za-z0-9_.-]{1,64})/(dialog)|(dialog|types))"
                          r"|/dialog/([0-9a-f]{16})/(update|accept|cancel|preview|base|calibrate))$")
_MATE_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})/tabs/([A-Za-z0-9_-]{1,64})/mates/dialog"
                        r"(?:/([0-9a-f]{16})/(update|accept|cancel))?$")
_RELATION_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})/tabs/([A-Za-z0-9_-]{1,64})/relations/dialog"
                            r"(?:/([0-9a-f]{16})/(update|accept|cancel))?$")
MAX_PICKS_QUERY = 8000          # longest query string of GET .../features/types
MAX_DIALOGS = 8                 # open dialogs one client may hold (feature and mate dialogs together)
MATE_UPDATE_KEYS = ("type", "name", "a", "b", "flip", "offset", "angle", "turn90")
RELATION_UPDATE_KEYS = ("type", "name", "mate_a", "mate_b", "dof_a", "dof_b", "ratio", "reverse")
MATE_LIMIT_KEY = re.compile(r"^limit\.[a-z]+\.(min|max)$")   # an update's limit keys; parse_changes checks the freedom
MAX_DIALOGS_TOTAL = 256         # and all clients together
_FIXED = {"/health": ("GET",), "/tabs": ("GET",), "/save": ("POST",)}
_EDGE_METHODS = {"outputs": "GET", "mesh.json": "GET", "display": "GET", "edit": "POST", "rename": "POST", "refs": "POST",
                 "measure": "POST",
                 "assembly/types": "GET", "assembly/standard-parts": "GET", "assembly/standard-plan": "POST",
                 "sketch/import": "POST"}
# I2.3: under --hosted, the access.check action of every route `_respond` resolves with a Document id. A route that
# carries a Document id and is not listed here is refused (fail closed); tests/test_hosted_access.py walks the route
# tables and fails when one is missing.
_DOC_ACTIONS = {
    "open": "view", "close": "view", "tabs": "view", "archive": "view", "outputs": "view", "mesh.json": "view",
    "display": "view", "meshes": "view",                     # I1.3: the manifest and its mesh blocks (I1.4: hosted store)
    "refs": "view", "measure": "view", "assembly/types": "view", "export": "view", "images.get": "view",
    "drawing.svg": "view", "drawing.dxf": "view", "drawing.pdf": "view",     # I4.10, I4.11: a download, as export is
    "assembly/standard-parts": "view", "assembly/standard-plan": "view",     # I2.6, I2.8: queries, allowed read-only
    "take-over": "edit", "save": "edit", "recover": "edit", "discard-autosave": "edit", "rename": "edit",
    "uploads.start": "edit", "uploads.chunk": "edit", "uploads.complete": "edit", "uploads.drop": "edit",
    "uploads.status": "edit",                                # I4.1: an upload is its starter's; a viewer has none
    "import-jobs.add": "edit", "import-jobs.cancel": "edit", "import-jobs.retry": "edit",     # I4.3
    "import-jobs.list": "view",                              # a viewer sees the progress the sockets show them
    "tabs.add": "edit", "tab": "edit", "edit": "edit", "import": "edit", "images.upload": "edit",
    "sketch/import": "edit",                                 # Parity I3.10: puts a file's curves in a sketch
    "export.save": "edit",
    "dialog.open": "edit", "dialog.new": "edit", "dialog.types": "edit", "dialog.update": "edit",
    "dialog.accept": "edit", "dialog.cancel": "edit", "dialog.preview": "edit", "dialog.base": "edit",
    "dialog.calibrate": "edit",
    "mates.open": "edit", "mates.update": "edit", "mates.accept": "edit", "mates.cancel": "edit",
    "relations.open": "edit", "relations.update": "edit", "relations.accept": "edit",     # Parity I2.4: as mates.*
    "relations.cancel": "edit",
    "document.delete": "delete",
    "workspaces.list": "view", "workspaces.create": "edit",      # hosted-versions I2.1
    "workspaces.rename": "edit", "workspaces.delete": "edit",
    "shares": "view", "shares.put": "share",                 # I2.4: GET and PUT /documents/<id>/shares
    "versions": "view", "versions.add": "edit", "version": "view",     # GET and POST versions, GET one
    "version.studios": "view",                               # hosted-versions I4.3: the Insert picker
    "history": "view", "restore": "edit",                    # hosted only: a Workspace's history and restore
    "compare": "view",                                       # hosted-versions I3.4
    "merge/preview": "view", "merge": "edit",                # hosted-versions I3.3
    "link-updates": "view", "link-updates.apply": "edit",    # POST also needs view on the source Document
    "thumbnail": "view", "thumbnail.put": "edit",            # FS-78: the home-page picture (hosted has no data dir:
}                                                            # GET 404, POST 409)
# ADR 0020: the server-wide file routes (and saving an export into a root) have no place in hosted mode.
_HOSTED_UNAVAILABLE = frozenset({"files.list", "files.root", "files.rescan", "export.save"})
MAX_TABS = 200                  # tabs one Document may hold through POST /documents/<id>/tabs
_CLIENT_CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; "
               "manifest-src 'self'; img-src 'self' data: blob:; font-src 'self'; worker-src 'self' blob:; "
               "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
_CLIENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".mjs": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".json": "application/json; charset=utf-8", ".map": "application/json; charset=utf-8",
                 ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon", ".webp": "image/webp",
                 ".woff2": "font/woff2", ".woff": "font/woff", ".wasm": "application/wasm",
                 ".webmanifest": "application/manifest+json",
                 ".txt": "text/plain; charset=utf-8"}
_CLIENT_DIR = Path(__file__).resolve().parent / "static" / "app"     # `npm --prefix web run build` writes here
_CLIENT_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_NOT_BUILT = (b"The FreeShape client is not built.\n\nBuild it with:\n\n    npm --prefix web run build\n\n"
              b"then reload this page.\n")
_CLIENT_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
# F42. A file the client build names by its content (assets/index-Cf_qTITb.js): its bytes never change under that
# name, so a browser may keep it. Everything else of the client (index.html, which names them) is fetched each time.
_HASHED_ASSET = re.compile(r"^[A-Za-z0-9_.]+-[A-Za-z0-9_-]{8}\.[A-Za-z0-9]+$")
_ASSET_CACHE = "private, max-age=31536000, immutable"
_GZIP_TYPES = ("text/", "application/json", "application/manifest+json", "image/svg+xml", "application/wasm")
GZIP_MIN = 1024                 # bytes: a smaller body is sent as it is
_GZIP_KEY = "freeshape.gzip"    # a response that may be sent gzipped carries this: a cache key, or None for no cache
CLIENT_TTL = 600.0              # seconds a client's registry entry outlives its last socket
WS_HEARTBEAT = 25.0             # seconds between protocol pings that keep a tunnel open and find dead sockets
WS_SEND_TIMEOUT = 5.0           # seconds a slow socket gets for one pushed message before it is dropped
_REMOTE_MESSAGE = ("remote access needs authentication that does not exist yet; "
                   "serve binds 127.0.0.1 only (use a port forward or the tunnel)")


def _client_files():
    """{URL path: (file, content type)} for the built client: every regular file under freeshape/static/app/, found
    by listing the folder, never by joining a request value to a path. A request is answered only when its raw
    path is a key of this table. File and folder names must be plain (letters, digits, `_`, `.`, `-`, no leading
    dot); symbolic links are skipped. Empty when the client is not built (no index.html)."""
    root = _CLIENT_DIR
    table = {}

    def walk(folder, prefix):
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            return
        for entry in entries:
            name = entry.name
            if entry.is_symlink() or name.startswith(".") or not _CLIENT_NAME.match(name):
                continue
            if entry.is_dir():
                walk(entry, prefix + name + "/")
            elif entry.is_file():
                ctype = _CLIENT_TYPES.get(entry.suffix.lower())
                if ctype is not None:
                    table[prefix + name] = (entry, ctype)

    walk(root, "/")
    if "/index.html" not in table:
        return {}
    table["/"] = table.pop("/index.html")
    return table


def _qt_modules():
    return sorted(m for m in sys.modules if m.split(".")[0] in ("PySide6", "PyQt5", "PyQt6", "PySide2", "shiboken6"))


def _clean(text, limit=200):
    """`text` safe for a log line: control characters dropped, length capped."""
    return "".join(c for c in text if c.isprintable())[:limit]


_JSON_LOG = False                                        # I7.3: `serve --hosted` sets it; log lines are then JSON
_CTX = contextvars.ContextVar("freeshape_request_ctx", default=None)   # the request's {person, document, route} (hosted)
_PERSON = contextvars.ContextVar("freeshape_request_person", default=None)   # I2.2: the hosted people.Person of the request


def _person_field():
    """{"person": {id, name, email}} for the hello of a hosted request, else {} (I2.2)."""
    me = _PERSON.get()
    return {} if me is None else {"person": me.public()}


def _log(line, level="info", **fields):
    """One log line on stderr: `[serve] <line>` in folder mode, a JSON object (hosted/metrics.py) under --hosted."""
    try:
        if _JSON_LOG:
            from .hosted.metrics import log_line
            ctx = _CTX.get() or {}
            for k in ("person", "document", "workspace", "route"):
                if fields.get(k) is None and ctx.get(k) is not None:
                    fields[k] = ctx[k]
            sys.stderr.write(log_line(level, line, **fields) + "\n")
            sys.stderr.flush()
            return
        sys.stderr.write(f"[serve] {line}\n")
        sys.stderr.flush()
    except Exception:                                    # noqa: BLE001
        pass


def _ms(seconds):
    return f"{(seconds or 0.0) * 1000.0:.1f}"


def _server_timing(stages):
    """A Server-Timing header value for [(name, seconds)]: `name;dur=<ms>`, comma separated (F42)."""
    return ", ".join(f"{name};dur={_ms(s)}" for name, s in stages)


def _states(tabs):
    """[(tab id, state, error)] of a tab list: what a `tabs` push changes for a client that holds an older list."""
    return [(t.get("id"), t.get("state"), t.get("error")) for t in tabs]


def open_stages(lock_s, timing):
    """[(stage, seconds)] of one Document open, from the lock wait and a session's `open_timing`: `lock`, `read`
    (manifest and tab files), `worker` (waiting for warm workers), `load` (the tabs built in their workers) and
    `outputs` (their first outputs, meshes included)."""
    tabs = timing.get("tabs", [])
    wait = sum(t.get("worker_wait") or 0.0 for t in tabs)
    return [("lock", lock_s), ("read", timing.get("manifest", 0.0) + timing.get("read", 0.0)), ("worker", wait),
            ("load", max(0.0, sum(t.get("open") or 0.0 for t in tabs) - wait)),
            ("outputs", sum(t.get("outputs") or 0.0 for t in tabs))]


def _etag_matches(header, etag):
    """Whether an If-None-Match value names `etag` (a list, `*` and weak forms count)."""
    for part in (header or "").split(","):
        part = part.strip()
        if part.startswith("W/"):
            part = part[2:]
        if part in ("*", etag):
            return True
    return False


def accepts_gzip(value):
    """Whether an Accept-Encoding header value names gzip (with a q above 0). `*` alone does not count."""
    for part in (value or "").split(","):
        name, _, params = part.strip().partition(";")
        if name.strip().lower() == "gzip":
            q = params.replace(" ", "").lower()
            if not q.startswith("q="):
                return True
            try:
                return float(q[2:]) > 0
            except ValueError:
                return False
    return False


def _vec(a):
    return [float(x) for x in a]


def _at_kw(at):
    """{"at": at} when a new feature or sketch goes at a person's own bar (I5.8); {} otherwise, so folder mode calls
    the session exactly as before."""
    return {} if at is None else {"at": at}


def _view_edit(edit):
    """True for an edit, or a batch of edits, that sets only per-person view settings (I5.5)."""
    from .hosted import view as V
    if isinstance(edit, list):
        return bool(edit) and all(V.is_view_edit(e) for e in edit)
    return V.is_view_edit(edit)


def mesh_document(out):
    """The mesh JSON for a tab's outputs (a StudioOutputs or an AssemblyOutputs), or None for any other kind.

    {"tab", "kind", "revision", "errors": {id: message},
     "meshes": [{"id", "name", "color": [r, g, b], "hidden", "part", "matrix", "mesh"}, ...]}

    A studio has one entry per part, in the studio's part order: "part" is null and "matrix" is null (the part
    is in the studio's own coordinates). An Assembly has one entry per instance, in the Assembly's order: "id"
    and "name" are the instance's, "color" its colour, "part" the id of the part it shows, "matrix" its
    placement as 16 numbers in COLUMN-MAJOR order (m[12], m[13], m[14] are the translation; pass it to WebGL's
    uniformMatrix4fv as it is). "color" is three numbers 0..1. "mesh" is `wire.mesh_json` of the part (see
    there for the keys, all indices 0-based) or null when the part has no mesh; an instance of a part
    shares the same mesh values as its sibling instances. A studio part's entry also carries "hidden"."""
    from .engine import contract as C
    from .engine import wire
    meshes = []
    if isinstance(out, C.StudioOutputs):
        for p in out.parts:
            meshes.append({"id": p.id, "name": p.name, "color": _vec(p.color)[:3], "hidden": bool(p.hidden),
                           "part": None, "matrix": None,
                           "mesh": wire.mesh_json(p.mesh) if p.mesh is not None else None})
    elif isinstance(out, C.AssemblyOutputs):
        cache = {}
        for inst in out.instances:
            part = out.parts.get(inst.part) if inst.part is not None else None
            mesh = None
            if part is not None and part.mesh is not None:
                if inst.part not in cache:
                    cache[inst.part] = wire.mesh_json(part.mesh)
                mesh = cache[inst.part]
            flat = [float(inst.T[r][c]) for c in range(4) for r in range(4)]      # column-major
            meshes.append({"id": inst.id, "name": inst.name, "color": _vec(inst.color)[:3],
                           "hidden": bool(inst.hidden), "part": inst.part, "matrix": flat, "mesh": mesh})
    else:
        return None
    return {"tab": out.tab, "kind": out.kind, "revision": out.revision,
            "errors": {str(k): str(v) for k, v in (out.errors or {}).items()}, "meshes": meshes}


_ORIGIN_RE = re.compile(r"https://((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(?::([0-9]{1,5}))?")


def standard_catalogue():
    """The Standard part types of the installed Plugins, as GET .../assembly/standard-parts lists them (see "Standard
    parts" in the module docstring): read from the Plugin registry, sorted by category then label."""
    from . import pyfeature
    from . import standard_insert as SI
    out = []
    for type_id, cls, info in pyfeature.standard_parts():
        part = cls()
        try:
            defaults = dict(part.default_params())
        except Exception:                               # noqa: BLE001 -- a Plugin's fault lists the type without them
            defaults = {}
        try:
            sizes = [str(s) for s in part.sizes()]
        except Exception:                               # noqa: BLE001
            sizes = []
        rows = []
        for size in sizes:
            lengths = SI._lengths(part, size, defaults)
            rows.append({"size": size, "lengths": lengths,
                         "default_length": SI._default_length(lengths, SI._nominal_diameter(part, size))})
        out.append({"type": type_id, "label": cls.label, "category": cls.category or "Other",
                    "plugin": info.id if info else "", "defaults": defaults, "sizes": rows})
    out.sort(key=lambda t: (t["category"], t["label"]))
    return out


def parse_allow_origin(value):
    """`(origin, hosts)` for one `--allow-origin` value: an exact `https://host[:port]` origin, no wildcard, userinfo,
    path, query or IP literal. `hosts` are the Host header values it admits (the port is optional). Raises ValueError."""
    m = _ORIGIN_RE.fullmatch(value.lower()) if isinstance(value, str) and value.isascii() else None
    if m is None:
        raise ValueError("must be an exact https://host[:port] origin, with no wildcard and no path")
    name, port = m.group(1), m.group(2)
    if port is not None and not 0 < int(port) <= 65535:
        raise ValueError("the port must be 1..65535")
    port = "443" if port is None else str(int(port))
    origins = {f"https://{name}"} if port == "443" else {f"https://{name}:{port}"}
    hosts = {name, f"{name}:{port}"} if port == "443" else {name, f"{name}:{port}"}
    if port == "443":
        origins.add(f"https://{name}:443")
    return origins, hosts


def check_host_origin(host, origin, hosts, origins):
    """None when the request may go on, else `(status, message)`: 421 for a Host that is not in `hosts`, 403 for an
    Origin (when one is sent) that is not in `origins`. Only the Host and Origin headers decide, never X-Forwarded-*.
    The HTTP handler and the WebSocket upgrade both call this."""
    if host is None or host.lower() not in hosts:
        return 421, "unexpected Host header"                     # DNS rebinding: a name that is not ours
    if origin is not None and origin not in origins:
        return 403, "cross-origin requests are refused"
    return None


class ClientEntry:
    """What the server keeps for one client id: `data` is for later cards (an open dialog, a sketch session)."""

    def __init__(self, client):
        self.client = client
        self.data = {}
        self.sockets = 0
        self.last_edit = None            # {"tab", "base", "revision"} of this client's latest edit
        self._timer = None


class ClientRegistry:
    """Per-client state, keyed by client id and never by socket. An entry is made by the first `attach`, survives
    while the client has a socket and for `ttl` seconds after the last one closes; a reconnect in that time gets
    the same entry. When it expires it is dropped and `on_expire(entry)` runs. Event-loop thread only."""

    def __init__(self, ttl=CLIENT_TTL, on_expire=None):
        self.ttl = ttl
        self.on_expire = on_expire
        self._entries = {}

    def get(self, client):
        return self._entries.get(client)

    def ids(self):
        return sorted(self._entries)

    def attach(self, client):
        entry = self._entries.get(client)
        if entry is None:
            entry = self._entries[client] = ClientEntry(client)
        if entry._timer is not None:
            entry._timer.cancel()
            entry._timer = None
        entry.sockets += 1
        return entry

    def detach(self, client):
        entry = self._entries.get(client)
        if entry is None:
            return
        entry.sockets = max(0, entry.sockets - 1)
        if entry.sockets == 0 and entry._timer is None:
            entry._timer = asyncio.get_running_loop().call_later(self.ttl, self._expire, entry)

    def _expire(self, entry):
        entry._timer = None
        if entry.sockets == 0 and self._entries.get(entry.client) is entry:
            del self._entries[entry.client]
            if self.on_expire is not None:
                try:
                    self.on_expire(entry)
                except Exception as e:                           # noqa: BLE001
                    _log(f"client-expired callback failed: {type(e).__name__}: {_clean(str(e), 200)}")

    def cancel_timers(self):
        for entry in self._entries.values():
            if entry._timer is not None:
                entry._timer.cancel()
                entry._timer = None


class DocumentLocked(Exception):
    """An edit or save on a Document this server does not hold the lock of (HTTP 423). `holder` is a dict
    {program, instance, heartbeat, stale} naming who has it, or None when the lock file is gone."""

    def __init__(self, document, holder):
        self.document = document
        self.holder = holder
        who = f"{holder['program']}" if holder else "another program"
        super().__init__(f"the Document is being edited by {who}; this server has it read-only "
                         f"(take the lock over to edit)")


class LinkRefused(Exception):
    """Hosted (I6.2): an edit adds or changes a link to a Document the person may not view (HTTP 403). The message names it."""


class NoAutosave(Exception):
    """recover or discard-autosave on a Document with no recoverable autosave (HTTP 404)."""


def _placements(out):
    """{instance id: 4x4 placement as lists} of an Assembly's outputs; {} for any other kind of tab."""
    return {str(i.id): [[float(x) for x in row] for row in i.T] for i in (getattr(out, "instances", None) or ())}


def _same_placement(a, b, tol=1e-9):
    return all(abs(x - y) <= tol for ra, rb in zip(a, b) for x, y in zip(ra, rb))


def _holder_json(h):
    """A doc_lock.Holder (or None) as the dict the routes send."""
    if h is None:
        return None
    return {"program": h.program, "instance": h.instance, "heartbeat": h.heartbeat, "stale": bool(h.stale)}


def _modified(folder):
    """The newest modification time among the Document folder's own files (not `.git`, not the lock), or None."""
    newest = None
    try:
        with os.scandir(folder) as it:
            for e in it:
                if e.name.startswith(".") or e.is_symlink():
                    continue
                try:
                    t = e.stat().st_mtime
                except OSError:
                    continue
                newest = t if newest is None else max(newest, t)
    except OSError:
        return None
    return newest


def folder_name_for(name):
    """The folder name a new Document called `name` gets, or ValueError (the message is for the client).

    `name` must be text of 1..MAX_NAME characters with no control character, no path separator (`/`, `\\`), no
    drive colon and no NUL, so `../x`, `/etc` and `C:\\x` are refused outright. The folder name is then made from
    it: only letters, digits, space, `-`, `_` and `.` survive (anything else becomes `-`), runs of those collapse,
    leading and trailing `.`, `-` and space are stripped, and what is left is capped at MAX_FOLDER characters. A
    name with nothing left (`..`, `...`) is refused. The result never contains a separator and never starts with
    a dot, so joining it to the Documents root cannot leave that root."""
    if not isinstance(name, str):
        raise ValueError("the name must be text")
    text = name.strip()
    if not text:
        raise ValueError("the name is empty")
    if len(text) > MAX_NAME:
        raise ValueError(f"the name is longer than {MAX_NAME} characters")
    if any(not c.isprintable() for c in text) or any(c in text for c in "/\\:"):
        raise ValueError("the name may not contain a path separator, a colon or a control character")
    out = []
    for c in text:
        out.append(c if (c.isalnum() or c in " _.-") else "-")
    stem = re.sub(r"-{2,}", "-", re.sub(r" {2,}", " ", "".join(out))).strip(".- ")[:MAX_FOLDER].strip(".- ")
    if not stem:
        raise ValueError("the name has no letters or digits")
    return stem


def _folder_session(doc_id, folder, **kw):
    """The session factory of folder mode: the Document in `folder` (`doc_id` is only the registry's key); `kw` goes
    to DocumentSession (`defer`, `load_delay`)."""
    from .session import DocumentSession
    return DocumentSession(folder, **kw)


class _HostedBackend:
    """The store factory of `serve --hosted` (I1.8): a Document is a row of the hosted database, opened by id as a
    HostedSession on a PostgresStore. `freeshape.hosted` is imported here, when one is made, never at module load."""

    def __init__(self, dsn, blobs, admins=(), metrics_token=None, host_id=None, clock=None,
                 import_memory_mb=None):
        import functools
        from .hosted import db
        from .hosted.blobs import ObjectBlobStore, ObjectStaging
        self._db = db
        self.admins = frozenset(admins)                          # I7.3: emails that may read /metrics
        self.metrics_token = metrics_token or None               # I7.3: the bearer token for /metrics, or None
        self.import_memory_mb = import_memory_mb                 # hosted.toml: an Import job's memory budget (None: default)
        self._connect = functools.partial(db.connect, dsn)
        self._blobs = ObjectBlobStore(blobs.url, blobs.bucket, blobs.access_key, blobs.secret_key)
        # I1.4: display mesh blocks, keyed by mesh key (not by their bytes' hash), under their own prefix
        self.display_blobs = ObjectBlobStore(blobs.url, blobs.bucket, blobs.access_key, blobs.secret_key,
                                             prefix="display/")
        self.upload_staging = ObjectStaging(blobs.url, blobs.bucket, blobs.access_key, blobs.secret_key)   # I4.1
        from .hosted.resolver import HostedResolver
        self.resolver = HostedResolver(self._connect, self._blobs)     # I6.2: cross-Document links, read as the service
        from .hosted.people import PeopleCache
        self._people = PeopleCache(self._connect)
        from .hosted.access import Access
        self._access = Access(self._connect, self.admins)
        from .hosted.lease import Lease
        self.host_id = host_id or socket.gethostname()           # I7.1: names this host in the placement lease
        self.lease = Lease(self._connect, self.host_id, clock)
        from .hosted.drafts import Drafts
        self.drafts = Drafts(self._connect)                      # I4.4: open sketches' drafts

    def person(self, identity):
        """The people.Person of a request's identity: a row made on first sight, its name kept current (I2.2)."""
        return self._people.person(identity)

    def person_by_id(self, person_id):
        """The people.Person whose id is `person_id` (text), or None for no such row (I4.4: an Import job's starter)."""
        from .hosted.people import Person
        try:
            key = uuid.UUID(str(person_id))
        except ValueError:
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT id, email, name FROM person WHERE id = %s", (key,)).fetchone()
        return None if row is None else Person(row[0], row[1], row[2])

    def migrate(self):
        """Apply the pending migrations; the new version. Raises db.SchemaTooNew."""
        with self._connect() as conn:
            return self._db.migrate(conn)

    def exists(self, doc_id):
        """True for a Document that is not deleted (I1.9)."""
        from .hosted import documents
        return documents.exists(self._connect, doc_id)

    def list(self, person):
        """The Documents `person` may view, each with their role (I2.3)."""
        return self._access.list_documents(person)

    def role(self, person, doc_id):
        """The role of `person` on a Document: owner, admin, edit, view or None (I2.5)."""
        return self._access.role(person, doc_id)

    def shares(self, doc_id):
        """{"owner", "grants"} of a Document (I2.4)."""
        from .hosted import access
        return access.shares(self._connect, doc_id)

    def set_shares(self, person, doc_id, body):
        """Replace a Document's grants; the new `shares` (I2.4). Raises access.Invalid / access.NotFound."""
        from .hosted import access
        return access.set_shares(self._connect, person, doc_id, body)

    def versions(self, doc_id):
        from .hosted import versions
        return versions.listed(self._connect, doc_id)

    def version(self, doc_id, version_id):
        from .hosted import versions
        return versions.get(self._connect, doc_id, version_id)

    def create_version(self, person, doc_id, body):
        """Name a Workspace's head. Raises access.Invalid / access.NotFound / access.Conflict."""
        from .hosted import versions
        return versions.create(self._connect, person, doc_id, body)

    def compare(self, doc_id, old, new):
        """What changed between two states (I3.4). Raises access.Invalid / access.NotFound / access.Conflict."""
        from .hosted import compare
        return compare.compare(self._connect, self._blobs, doc_id, old, new)

    def link_choices(self, person, doc_id):
        """The other Documents `person` may link Document `doc_id` to."""
        from .hosted.cross_links import LinkChoices
        return LinkChoices(self._access, self.resolver, person, doc_id)

    def teams(self):
        from .hosted import access
        return access.list_teams(self._connect)

    def create_team(self, name):
        from .hosted import access
        return access.create_team(self._connect, name)

    def set_team_members(self, team_id, body):
        from .hosted import access
        return access.set_team_members(self._connect, team_id, body)

    def delete_team(self, team_id):
        from .hosted import access
        return access.delete_team(self._connect, team_id)

    def check(self, person, action, doc_id):
        """access.Access.check: the role, or raises access.NotFound / access.Forbidden (I2.3)."""
        return self._access.check(person, action, doc_id)

    def create(self, name, person):
        from .hosted import documents
        return documents.create_document(self._connect, self._blobs, name, person)

    def rename(self, doc_id, name, person, store=None):
        """Rename on `store` (the open session's) or on a store made here."""
        from .hosted import documents
        from .hosted.store_pg import PostgresStore
        if store is not None:
            return documents.rename_document(self._connect, store, doc_id, name, person)
        own = PostgresStore(self._connect, self._blobs, doc_id)
        try:
            return documents.rename_document(self._connect, own, doc_id, name, person)
        finally:
            own.close()

    def delete(self, doc_id):
        from .hosted import documents
        return documents.delete_document(self._connect, doc_id)

    def import_archive(self, data, name, person, data_dir):
        """Pool thread. The ImportReport of the `.fsdoc` bytes `data` imported as a new Document owned by `person` (I6.5).
        A link in it to a Document here that the person may not view is refused (K.KernelError): links are read as the
        service, so it would show them that Document."""
        from .hosted import importer

        def may_link(document):
            return self.resolver.document(document) is None or self._access.role(person, document) is not None
        return importer.import_archive(data, name, person, self._connect, self._blobs, {}, data_dir, may_link)

    def pack(self, doc_id, workspace):
        """Pool thread. `(archive bytes, Document name)` of the head of one (Document, Workspace), read through a store
        of its own, or None when the Document or Workspace is gone (I6.6). Raises doc_archive.ArchiveError."""
        from . import doc_archive as DA
        from . import kernel as K
        from .hosted.store_pg import PostgresStore
        with self._connect() as conn:
            row = conn.execute("SELECT d.name FROM document d JOIN workspace w ON w.document = d.id "
                               "WHERE d.id = %s AND w.name = %s AND w.deleted IS NULL AND d.deleted IS NULL",
                               (doc_id, workspace)).fetchone()
        if row is None:
            return None
        store = PostgresStore(self._connect, self._blobs, doc_id, workspace)
        try:
            return DA.pack_store(store), row[0]
        except DA.ArchiveError:
            raise
        except K.KernelError as e:
            raise DA.ArchiveError(str(e)) from None
        finally:
            store.close()

    def keep_display(self, store, tab, manifest):
        """I3.3: store `tab`'s display manifest for the head Microversion of `store`'s Workspace (hosted/display.py).
        The reply does not wait on the database: a failure is logged and the manifest is built again next time."""
        from .hosted import display
        try:
            if store.head is not None:
                display.keep(self._connect, self.display_blobs, store._workspace(), tab, store.head, manifest)
        except Exception as e:                                   # noqa: BLE001 -- the stored copy is an optimisation
            _log(f"display manifest not stored for {tab}: {type(e).__name__}: {_clean(str(e), 200)}", "warning")

    def workspace_exists(self, doc_id, workspace):
        """True when the Document has a Workspace called `workspace` (I1.10)."""
        with self._connect() as conn:
            return conn.execute("SELECT 1 FROM workspace WHERE document = %s AND name = %s AND deleted IS NULL",
                                (doc_id, workspace)).fetchone() is not None

    def resolve_at(self, doc_id, text):
        """The Microversion of the Document that the `at` value `text` names, or None."""
        from .hosted import at_microversion
        return at_microversion.resolve_at(self._connect, doc_id, text)

    def session(self, doc_id, folder=None, workspace="main", **extra):
        """A HostedSession on the head of one (Document, Workspace), or read-only at a Microversion when `workspace`
        is `@<id>`; `extra` goes to it (`defer`, `load_delay`)."""
        from .hosted.microversions import HostedSession
        from .hosted.store_pg import PostgresStore
        if at_of(workspace) is not None:
            from .hosted.at_microversion import AtStore
            store = AtStore(self._connect, self._blobs, doc_id, at_of(workspace))
        else:
            store = PostgresStore(self._connect, self._blobs, doc_id, workspace)
        try:
            session = HostedSession(store, sources=self.resolver, **extra)
            if workspace != MAIN and at_of(workspace) is None:   # I2.2: a rename since the branch is not in its manifest
                session.set_document_name(self.resolver.document(doc_id))
            return session
        except BaseException:
            store.close()
            raise


class _Published:
    """One tab's outputs as last read from the engine, for the reads made while the session lock is held. `out` is
    not changed afterwards, and the wire bytes and the mesh JSON are made from it, so each carries its revision. They
    are made when first asked for: a rebuild nobody reads costs no encoding."""

    def __init__(self, out):
        self.out = out
        self._lock = threading.Lock()        # many readers of a new revision encode it once
        self._wire = self._mesh = None
        self._views = {}                     # View.key() -> _Published with that View laid over `out` (I5.5)

    def wire(self):
        """`out` as engine wire bytes."""
        from .engine import wire
        with self._lock:
            if self._wire is None:
                self._wire = bytes(wire.to_wire(self.out))
            return self._wire

    def for_view(self, view):
        """The `_Published` of this tab as a person with `view` sees it (I5.5): `self` when the view changes nothing.
        Made once per distinct view, so a person's polls cost one encoding."""
        from .hosted import view as V
        if view is None or view.empty():
            return self
        with self._lock:
            hit = self._views.get(view.key())
            if hit is None:
                hit = self._views[view.key()] = _Published(V.apply(self.out, view))
                if len(self._views) > 8:
                    self._views.pop(next(iter(self._views)))
            return hit

    def mesh(self):
        """The mesh JSON bytes (`mesh_document`), or None for a kind of tab that has no mesh."""
        with self._lock:
            if self._mesh is None:
                doc = mesh_document(self.out)
                self._mesh = b"" if doc is None else json.dumps(doc).encode("utf-8")
            return self._mesh or None


_MESH_KEY = re.compile(r"[0-9a-f]{64}")


def _block_tris(block):
    """The triangle count an FSM1 block (freeshape/display.py) holds, read from its header alone; 0 for anything that
    is not one."""
    import struct
    try:
        if block[:4] != b"FSM1":
            return 0
        (hlen,) = struct.unpack_from("<I", block, 4)
        for a in json.loads(bytes(block[8:8 + hlen]))["arrays"]:
            if a["name"] == "tris":
                return int(a["shape"][0])
    except (ValueError, KeyError, TypeError, IndexError, struct.error):
        pass
    return 0


class _DisplayCache:
    """The FSM1 mesh blocks of one Document, by mesh key: files in `<folder>/display-cache/` (a blobstore.BlobStore
    filed by key; git ignores the folder), objects under `display/` in the object store (`objects`, an
    hosted.blobs.ObjectBlobStore, I1.4), or in memory for a Document with no folder (or one opened read-only, which
    is not written to). Derived data: anything here can be made again by the worker. Whether a key may be served is
    not decided here: the route serves only keys a manifest of the requested Document names."""

    def __init__(self, folder, objects=None):
        self.folder = folder
        self.objects = objects
        self.held = set()                    # objects mode: the keys this process has put, told to the worker
        self.landed = {}                     # objects mode: tab -> mesh keys an Import job put there (I4.4), until built
        self.store = None if folder is None or objects is not None else \
            blobstore.BlobStore(os.path.join(folder, "display-cache"))
        self.mem = {}
        self.tris = {}                       # mesh key -> triangle count, read from a block's header once
        self.ignored = False

    def keys(self):
        if self.objects is not None:
            return set(self.held)
        return set(self.mem) if self.store is None else set(self.store.keys())

    def put(self, key, block):
        self.tris[key] = _block_tris(block)
        if self.objects is not None:
            self.objects.put(block, key=key)
            self.held.add(key)
            return
        if self.store is None:
            self.mem[key] = bytes(block)
            return
        self._ignore_folder()
        self.store.put(block, key=key)

    def _ignore_folder(self):
        if not self.ignored:                 # the folder is made by the first put: git must not see it
            self.ignored = True
            try:
                if G.is_repo(self.folder):
                    G.ensure_ignore(self.folder)
            except OSError:
                pass

    def put_manifest(self, key, data):
        """Folder mode (I3.5): file a tab's manifest under `key` beside the mesh blocks. Only the folder's own store
        takes one (memory is wiped to the keys the manifests name, and hosted keeps manifests in the database). A
        failed write is no error: the entry is derived data."""
        if self.store is None:
            return
        try:
            self._ignore_folder()
            self.store.put(data, key=key)
        except (OSError, blobstore.BlobError):
            pass

    def get_manifest(self, key):
        """The manifest filed under `key` by `put_manifest`, or None when there is none or it cannot be read."""
        if self.store is None:
            return None
        try:
            data = self.store.get(key, verify=False)
        except (OSError, blobstore.BlobError):
            return None
        self.store.touch(key)                # the least recently used go first when the folder is over its cap
        return data

    def get(self, key):
        """The block, or None when it is not held."""
        if self.objects is not None:
            try:
                return self.objects.get(key, verify=False)
            except blobstore.BlobError:
                return None
        if self.store is None:
            return self.mem.get(key)
        try:
            data = self.store.get(key, verify=False)
        except blobstore.BlobError:
            return None
        self.store.touch(key)
        return data

    def tris_of(self, key):
        if key not in self.tris:
            block = self.get(key)
            self.tris[key] = 0 if block is None else _block_tris(block)
        return self.tris[key]

    def keep_only(self, keys):
        """Memory and object mode: forget the blocks no manifest names any more (an object stays in the store: another
        Document's manifest may name it)."""
        self.held &= set(keys)
        for k in [k for k in self.mem if k not in keys]:
            del self.mem[k]


def _display_parts(out):
    """The DisplayParts a display reply names: a Part Studio's parts and Context bodies, an Assembly's parts map;
    none for any other kind of tab, whose display is its ordinary outputs (I1.5)."""
    from .engine.contract import AssemblyDisplay, StudioDisplay
    if isinstance(out, AssemblyDisplay):
        return list(out.parts.values())
    if isinstance(out, StudioDisplay):
        return list(out.parts) + list(out.context)
    return []


class _Display:
    """One tab's display manifest as last built: its wire bytes, the ETag (sha256 of those bytes), the mesh keys it
    names and `source`, the tab's _Published when it was built (None for none). Not changed afterwards. An edit
    publishes new outputs before it tells the clients, so a manifest whose `source` is no longer what is published
    is older than what they have been told (I2.4)."""

    def __init__(self, data, keys, source=None, head=None):
        import hashlib
        self.head = head                     # I3.4: the Microversion it was stored for, when read from storage; else None
        self.data = data
        self.etag = '"' + hashlib.sha256(data).hexdigest() + '"'
        self.keys = frozenset(keys)
        self.source = source
        self._lock = threading.Lock()
        self._views = {}                     # View.key() -> _Display with that View laid over (hosted, a person's eye)

    def for_view(self, view):
        """This manifest as a person with `view` (hosted/view.py) sees it: their hidden parts, sketches and open
        folders laid over the shared flags, as `_Published.for_view` does for the outputs. `self` when the view
        changes nothing. Same mesh keys, nothing tessellated; the ETag is that of the bytes sent, so a view edit is
        never a stale 304. Made once per distinct view of this manifest; the shared one is not changed."""
        from .engine import wire
        from .hosted import view as V
        if view is None or view.empty():
            return self
        key = view.key()
        with self._lock:
            hit = self._views.get(key)
        if hit is not None:
            return hit
        out = wire.from_wire(self.data)
        laid = V.apply(out, view)
        hit = self if laid is out else _Display(bytes(wire.to_wire(laid)), self.keys, self.source, self.head)
        with self._lock:
            self._views[key] = hit
            if len(self._views) > 8:
                self._views.pop(next(iter(self._views)))
        return hit


class _Open:
    """One open Document: its session, the lock that serialises calls into the session (`lock`, held on the thread
    pool, never on the event loop), the Document-lock file this server holds (`file_lock`, a doc_lock.Lock, or None
    when it has none) and what the live channel needs (tab revisions, the last pushed tab states, the refresh task).

    Every Document-scoped route and message goes through one of these, found by its key (`session_key`: Document id
    and Workspace) in `_Server.docs`."""

    def __init__(self, doc_id, folder, session, file_lock=None, holder=None, single=False, workspace=MAIN):
        self.id = doc_id
        self.workspace = workspace           # I1.10: the Workspace this session is on (always main in folder mode)
        self.at = at_of(workspace)           # the Microversion of a read-only at-session, else None
        self.key = session_key(doc_id, workspace)    # its key in `_Server.docs`, subscriptions and client state
        self.folder = folder
        self.session = session
        self.lock = threading.Lock()
        self.file_lock = file_lock           # None: no lock file (an in-process server, or read-only below)
        self.holder = holder                 # doc_lock.Holder seen at open when it was held elsewhere, else None
        self.read_only = file_lock is None and holder is not None
        self.lost = False                    # the lock was taken from us after we had it
        self.single = single                 # the one Document of a single-Document server (old routes alias it)
        self.tab_ids = frozenset(t["id"] for t in session.tabs())     # changes only through `refresh_tab_ids`
        self.revisions = {}                  # tab id -> last known revision (under `lock`)
        self.published = {}                  # tab id -> _Published; written under `lock`, read without it
        self.displays = {}                   # tab id -> _Display, the same way (I1.3)
        self.display_cache = None            # the _DisplayCache, made by the first display
        self.seeded = set()                  # tabs whose stored mesh keys were told to the cache (I3.4)
        self.display_built = 0               # mesh blocks the worker has made for display (tessellations it ran)
        self.at_cache = None                 # hosted: view.AtCache of rollback reads, made at the first (I5.7)
        self.tabs_sig = None                 # last pushed tab states, to push `tabs` on change
        self.refresher = None                # the asyncio task that refreshes the lock file
        self.leased = False                  # hosted: this host holds the placement lease of (id, workspace) (I7.1)
        self.lease_task = None               # the asyncio task that renews it
        self.autosaver = None                # the asyncio task that autosaves every interval
        self.burst = None                    # the timer handle that autosaves after a burst of edits
        self.idle = None                     # the timer handle that closes the Document when nobody is connected
        self.opened = []                     # [(stage, seconds)] of the open, for its log line (`open_stages`)
        self.job_opened = False              # a landing Import job opened it and nobody has opened it since (it closes it again)
        self.landers = 0                     # landing Import jobs that are working on it now
        self.loading = False                 # I3.2: the background load of the tabs is running
        self.loader = None                   # its asyncio task
        self.tab_list = []                   # the last tab list `_tab_view` built, given while a load holds `lock`
        self.offer = None                    # the last autosave offer, the same way
        self.seq = 0                         # counts changes made through the server (under `lock`)
        self.written = 0                     # `seq` as of the last autosave written or removed

    @property
    def name(self):
        return self.session.name

    def refresh_tab_ids(self):
        """Session lock held. Tab ids and revisions as the session now has them (after an add or a delete)."""
        ids = frozenset(t["id"] for t in self.session.tabs())
        self.revisions = {k: v for k, v in self.revisions.items() if k in ids}
        self.published = {k: v for k, v in self.published.items() if k in ids}
        self.displays = {k: v for k, v in self.displays.items() if k in ids}
        self.tab_ids = ids

    def publish(self, tab):
        """Session lock held. Read `tab`'s outputs and make them what a read answers with while the lock is held."""
        made = self.published[tab] = _Published(self.session.outputs(tab))
        return made

    def lock_state(self):
        """{"read_only", "holder"} for messages. Reads the lock file when the Document is read-only (blocking I/O:
        call from the pool)."""
        if not self.is_read_only():
            return {"read_only": False, "holder": None}
        try:
            h = doc_lock.holder(self.folder) if self.folder else None
        except OSError:
            h = None
        return {"read_only": True, "holder": _holder_json(h) or _holder_json(self.holder)}

    def is_read_only(self):
        return self.read_only or self.lost

    def check_writable(self):
        """Pool thread. Raises DocumentLocked unless this server still holds the lock (the file is read again, so a
        take-over is seen at once, not at the next refresh)."""
        if self.file_lock is None and not self.is_read_only():
            return                                         # no lock file: an in-process server
        if not self.is_read_only() and self.file_lock is not None:
            try:
                mine = self.file_lock.still_mine()
            except OSError:
                mine = True                                # an unreadable lock is not a reason to refuse an edit
            if mine:
                return
            self.lost = True
        state = self.lock_state()
        raise DocumentLocked(self.id, state["holder"])


MAX_UPLOAD = 256 * 1024 * 1024  # the body limit of a STEP or BREP uploaded to POST .../import, that route alone
UPLOAD_DEADLINE = 300.0         # seconds for the whole body of that upload (as ARCHIVE_DEADLINE: the same size)
# A file root's entry imported by {root, entry} is not an upload (the file is on the server already), so MAX_UPLOAD
# does not apply. The one limit left is the largest imported file a Document can read back from its blobs.
MAX_ROOT_IMPORT = blobstore.IMPORT_MAX_BYTES
_IMPORT_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})/tabs/([A-Za-z0-9_-]{1,64})/import$")
MAX_ARCHIVE = 256 * 1024 * 1024     # the body limit of POST /documents/archive (I11.5), the other one besides MAX_UPLOAD
ARCHIVE_DEADLINE = 300.0        # seconds for the whole body of that upload
MAX_IMAGE = 20 * 1024 * 1024    # the body limit of POST .../images (I12.2), the third one besides MAX_UPLOAD and MAX_ARCHIVE
IMAGE_DEADLINE = 60.0           # seconds for the whole body of that upload
MAX_IMAGES = 16                 # uploaded images one client keeps a record of (the oldest goes first)
# I4.1: chunked uploads. /uploads starts one; /uploads/<upload> reads or drops it; /uploads/<upload>/<n> is chunk n;
# /uploads/<upload>/complete joins them.
_UPLOAD_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})/uploads(?:/([A-Za-z0-9_-]{1,64})(?:/(complete|[0-9]{1,6}))?)?$")
# I4.3: Import jobs. POST .../tabs/<tab>/import-jobs queues one, GET /documents/<id>/import-jobs lists them, and
# .../import-jobs/<job>/cancel and /retry act on one.
_IMPORT_JOB_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})(?:/tabs/([A-Za-z0-9_-]{1,64}))?/import-jobs"
                              r"(?:/([A-Za-z0-9_-]{1,64})/(cancel|retry))?$")
_IMAGE_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})/tabs/([A-Za-z0-9_-]{1,64})/images(?:/([0-9a-f]{64}))?$")
_IMAGE_TYPES = {"png": "image/png", "jpeg": "image/jpeg"}
CALIBRATE_KEYS = ("p0", "p1", "distance", "centre", "snap")
_FILES_PATH = re.compile(r"^/files(?:/([a-z0-9-]{1,32})(/rescan)?)?\Z")       # I11.2
_EXPORT_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})/tabs/([A-Za-z0-9_-]{1,64})/export$")      # I11.3
_DRAWING_EXPORT_PATH = re.compile(r"^/documents/([A-Za-z0-9_-]{1,64})/tabs/([A-Za-z0-9_-]{1,64})/drawing\.(svg|dxf|pdf)$")  # I4.10, I4.11
MAX_EXPORT_PARTS = 1000         # part ids one export may name


class _Server:
    """The aiohttp server: bound to 127.0.0.1 when made, running once `serve_forever` is called (it blocks, on its
    own event loop, until `shutdown`). Each open Document has its own `lock` serialising its session calls; those
    calls run on `pool`, never on the event loop.

    The open-Document table is `docs` (id -> _Open); `_open_refusal` is the one place that says how many may be open
    at once. Opening, closing, taking over, the lock refresh and the per-Document broadcast all live here, and the
    later cards (tab add and delete, autosave, idle close) extend them. A server is made over one session (a single
    Document: the old un-prefixed routes alias it) or over a `registry` (a Documents root: Documents are opened
    by id on request)."""

    def __init__(self, session=None, port=0, allow_origins=(), client_ttl=CLIENT_TTL, client_expired=None,
                 registry=None, root=None, folder=None, lock_program=None, data_dir=None,
                 autosave_interval=AUTOSAVE_INTERVAL, autosave_burst=AUTOSAVE_BURST,
                 lock_timeout=doc_lock.DEFAULT_TIMEOUT, file_roots=(), export_roots=(), warm_worker=False,
                 hosted=None, identity=None, max_open=None):
        from .session import SessionError
        self.session_error = SessionError
        # F42: on a Documents root, keep one engine worker started (OCP imported) while no Document is open, so
        # an open does not wait for one: started with the server, kept when a Document closes, ended at shutdown
        self.warm_worker = bool(warm_worker) and registry is not None
        self._gzip_cache = {}                                    # client file -> ((size, crc32), its gzipped bytes)
        self.file_roots = {}                                     # I11.2: name -> FileRoot, read-only, named at start
        for name, path in file_roots:
            if name in self.file_roots:
                raise ValueError(f"file root {name!r} is named twice")
            self.file_roots[name] = FR.FileRoot(name, path)
        self._check_export_roots(export_roots, file_roots, folder, root, data_dir, registry)
        self.export_roots = {name: ER.ExportRoot(name, path) for name, path in export_roots}     # I11.13: writable
        self.registry = registry
        self.hosted = hosted                                     # a _HostedBackend: Documents are database rows
        self.max_open = max_open if max_open is not None else (HOSTED_MAX_OPEN if hosted is not None else MAX_OPEN_DOCUMENTS)
        self.session_factory = hosted.session if hosted is not None else _folder_session    # (doc id, folder) -> session
        self.identity = identity                                 # I2.1: a hosted identity.Resolver; None: no check
        self.edit_seconds = None                                 # I7.3: the hosted edit histogram (hosted/metrics.py)
        self.drag_rtt = self.drag_solve = None                   # I7.4: the hosted drag histograms
        if hosted is not None:
            from .hosted.metrics import DRAG_BUCKETS, EditHistogram
            self.edit_seconds = EditHistogram()
            self.drag_rtt, self.drag_solve = EditHistogram(DRAG_BUCKETS), EditHistogram(DRAG_BUCKETS)
        if identity is not None:
            from .hosted.identity import REQUEST_KEY, authenticate
            self._authenticate = authenticate
            self._identity_key = REQUEST_KEY
        self.root = os.path.realpath(root) if root is not None else None
        self.lock_program = lock_program
        self.data_dir = os.fspath(data_dir) if data_dir is not None else None    # None: no autosave
        self.autosave_interval = autosave_interval
        self.autosave_burst = autosave_burst
        self.lock_timeout = lock_timeout                         # seconds after which a heartbeat is stale
        self._closing = set()                                    # ids being closed: still open until the lock is released
        self.closed_reasons = {}                                 # Document id -> why the server closed it (idle)
        self._bg = set()                                         # tasks started from timers
        self.pool = ThreadPoolExecutor(max_workers=SESSION_THREADS, thread_name_prefix="serve-session")
        self.docs = {}                                           # open Document id -> _Open
        self._open_lock = None                                   # asyncio.Lock, made on the loop
        # I4.1: where chunks wait. Hosted: the object store's uploads/ prefix. Folder mode: <data dir>/uploads, or a
        # temporary folder (removed at close) when the server has no data folder.
        # A backend that holds no upload staging (a test stub) gets the folder behaviour.
        staging = getattr(hosted, "upload_staging", None)
        self._uploads = uploads.Uploads(staging if staging is not None else uploads.FolderStaging(
            os.path.join(self.data_dir, "uploads") if self.data_dir is not None else None), split=uploads.split_from_env())
        # I4.3: Import jobs. The job store is a table when hosted, a list in memory otherwise; one runner thread
        # takes the oldest queued job and runs it. `_job_stores` holds, in folder mode, where each job's blobs go.
        # A backend without a database connection (a test stub) keeps its jobs in memory, as folder mode does.
        if hosted is not None and hasattr(hosted, "_connect") and hasattr(hosted, "host_id"):
            from .hosted.jobs import PgJobStore
            self._jobs = PgJobStore(hosted._connect, hosted.host_id)
        else:
            self._jobs = importjob.MemoryJobStore()
        self._job_stores = {}
        self._runner = importjob.JobRunner(
            self._jobs, self._job_import_store, self._job_changed,
            budget_mb=getattr(hosted, "import_memory_mb", None), land=self._land_job)
        self._create_lock = threading.Lock()                     # one new Document folder at a time
        if session is not None:
            self._adopt(session, folder, lock_program)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((BIND_HOST, port))
            sock.listen(128)
        except BaseException:
            sock.close()
            self.pool.shutdown(wait=False)
            raise
        self.socket = sock
        self.port = sock.getsockname()[1]
        self.hosts = {f"{BIND_HOST}:{self.port}", f"localhost:{self.port}"}
        self.origins = {f"http://{h}" for h in self.hosts}
        for value in allow_origins:                              # public origins named with --allow-origin
            o, h = parse_allow_origin(value)
            self.origins |= o
            self.hosts |= h
        self.clients = ClientRegistry(client_ttl, client_expired)
        self.clients.on_expire = self._sketch_expiry(client_expired)      # I7.3: keep an unfinished sketch first
        self._sockets = {}                                       # live WebSocketResponse -> client id
        self._subs = {}                                          # live WebSocketResponse -> set of Document ids
        self._ws_person = {}                                     # hosted: live WebSocketResponse -> its people.Person (I2.4)
        self._presence = None                                    # hosted: who is in each session (I3.5); folder mode has none
        if hosted is not None:
            from .hosted.presence import Presence
            self._presence = Presence(self._presence_send, self._spawn)
        self.claims = None                                       # hosted: one holder per feature (I4.1)
        if hosted is not None:
            from .hosted.claims import ClaimRegistry
            self.claims = ClaimRegistry(self._claim_released, deliver=self._watch_deliver)
        self._ending = {}                                        # hosted: claim key -> the task committing its sketch (I4.4)
        self.draft_interval = self.draft_burst = None            # hosted: the draft timer (I4.4); tests may shorten it
        if hosted is not None:
            from .hosted import drafts as _drafts
            self.draft_interval, self.draft_burst = _drafts.INTERVAL, _drafts.BURST
        self._loop = None
        self._stop = None
        self._stop_asked = False
        self._entered = False
        self._started = threading.Event()
        self._finished = threading.Event()

    # ------------------------------------------------------------------ the single Document, for old callers
    @property
    def _single(self):
        for d in self.docs.values():
            if d.single:
                return d
        return None

    @property
    def session(self):
        d = self._single
        return d.session if d is not None else None

    @property
    def lock(self):
        d = self._single
        return d.lock if d is not None else None

    @property
    def tab_ids(self):
        d = self._single
        return d.tab_ids if d is not None else frozenset()

    def _adopt(self, session, folder, program):
        """Register the session of a single-Document server. With `program` and `folder` the Document lock is
        taken as that program (held elsewhere: the Document is read-only); with neither there is no lock file."""
        file_lock, holder = None, None
        if program is not None and folder is not None:
            try:
                file_lock = doc_lock.acquire(folder, program, self.lock_timeout)
            except doc_lock.LockHeld as e:
                holder = e.holder
        self.docs[session.id] = _Open(session.id, folder, session, file_lock, holder, single=True)

    # ------------------------------------------------------------------ the open-Document policy
    @staticmethod
    def _open_refusal(docs, doc_id, limit=MAX_OPEN_DOCUMENTS):
        """The open Document that stops `doc_id` being opened, or None. THE place for the limit (`--max-open`: 1 in
        folder mode, 32 under --hosted, I3.1). Opening one that is already open is not refused, nor is opening another of its
        Workspaces (`doc_id` is a session key; the limit counts Documents, not sessions, I1.10)."""
        if doc_id in docs:
            return None
        mine = split_key(doc_id)[0]
        if any(d.id == mine for d in docs.values()):
            return None
        if len({d.id for d in docs.values()}) >= limit:
            return next(iter(docs.values()))
        return None

    # ------------------------------------------------------------------ life cycle
    def serve_forever(self, poll_interval=None):                 # poll_interval: kept for the old signature
        self._entered = True
        try:
            asyncio.run(self._main())
        finally:
            self._finished.set()

    async def _main(self):
        from aiohttp import web
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        self._open_lock = asyncio.Lock()
        runner = web.ServerRunner(web.Server(self._handle, access_log=None, keepalive_timeout=CONNECTION_TIMEOUT),
                                  handle_signals=False)
        await runner.setup()
        try:
            await web.SockSite(runner, self.socket).start()
            for d in list(self.docs.values()):
                self._start_refresh(d)
            if self.warm_worker:
                self._loop.run_in_executor(self.pool, self._warm)
            self._loop.run_in_executor(self.pool, self._sweep_uploads)        # I4.1: uploads nobody finished
            await self._loop.run_in_executor(self.pool, self._start_import_runner)   # I4.3: before the first request
            self._started.set()
            if not self._stop_asked:
                await self._stop.wait()
        finally:
            for d in list(self.docs.values()):
                self._stop_refresh(d)
                self._disarm_idle(d)
                if d.lease_task is not None:
                    d.lease_task.cancel()
            for task in list(self._bg):
                task.cancel()
            await asyncio.gather(*(ws.close(code=1001, message=b"server stopping") for ws in list(self._sockets)),
                                 return_exceptions=True)
            await runner.cleanup()
            self.clients.cancel_timers()

    def wait_started(self, timeout=30.0):
        return self._started.wait(timeout)

    def shutdown(self):
        """Stop `serve_forever` and wait for it to return (a no-op wait if it was never called)."""
        self._stop_asked = True
        loop, stop = self._loop, self._stop
        if loop is not None and stop is not None:
            try:
                loop.call_soon_threadsafe(stop.set)
            except RuntimeError:                                  # the loop has already closed
                pass
        if self._entered:
            self._finished.wait(30)

    def server_close(self):
        self.socket.close()
        self._runner.stop(5)                                     # I4.3: its running job stays `running`: the next start fails it
        self.pool.shutdown(wait=False)
        self._uploads.staging.close()

    def close_documents(self, wait=10.0):
        """After `shutdown` and `server_close`: release every lock this server holds and close every open
        Document's session (waiting up to `wait` seconds for a call in flight)."""
        for d in list(self.docs.values()):
            self.docs.pop(d.key, None)
            if hasattr(d.session, "cancel_loading"):
                d.session.cancel_loading()                       # a tab waiting to load does not start (I3.2)
            got = d.lock.acquire(timeout=wait)
            try:
                if got and d.file_lock is not None:
                    self._add_kept(d, self._take_sketches(d))    # I7.3: and the unfinished sketches
                    self._final_autosave(d)                      # a graceful stop keeps what was not saved
                if d.file_lock is not None:
                    try:
                        d.file_lock.release()
                    except OSError:
                        pass
                d.session.close()
                if getattr(d.session, "hosted", False):
                    d.session.store.close()
                if d.leased:
                    self._release_lease(d.key)
            finally:
                if got:
                    d.lock.release()
        if self.warm_worker:                                     # the spare kept between Documents ends here
            from .engine import process
            process.SPARES.clear()

    def _warm(self):
        """Pool thread. Make sure a warm spare worker is there (`warm_worker`); never fails its caller."""
        try:
            from .engine import process
            process.warm_spare()
        except Exception as e:                                   # noqa: BLE001 -- the next open starts one itself
            _log(f"could not start a warm worker: {type(e).__name__}: {_clean(str(e), 300)}")

    def _close_session(self, session):
        """Pool thread. Close a Document's session; with `warm_worker` the spare worker stays for the next open."""
        try:
            session.close(keep_spares=True) if self.warm_worker else session.close()
        finally:
            if getattr(session, "hosted", False):
                session.store.close()                            # its database connection
            if self.warm_worker:
                self._warm()

    # ------------------------------------------------------------------ the lock refresh
    def _start_refresh(self, d):
        if d.file_lock is not None and d.refresher is None and not d.is_read_only():
            loop = asyncio.get_running_loop()
            d.refresher = loop.create_task(self._refresh_loop(d))
            if self.data_dir is not None:
                d.autosaver = loop.create_task(self._autosave_loop(d))

    def _stop_refresh(self, d):
        task, d.refresher = d.refresher, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        task, d.autosaver = d.autosaver, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        burst, d.burst = d.burst, None
        if burst is not None:
            burst.cancel()

    async def _refresh_loop(self, d):
        while True:
            await asyncio.sleep(LOCK_REFRESH)
            if not await self._refresh_one(d):
                return

    async def _refresh_one(self, d):
        """Write one heartbeat for `d` (off the loop). True while the lock is ours; on False the Document turns
        read-only and its clients are told (`lock` message)."""
        lock = d.file_lock
        if lock is None or d.is_read_only():
            return False
        try:
            ok = await asyncio.get_running_loop().run_in_executor(self.pool, lock.refresh)
        except Exception as e:                                   # noqa: BLE001  (file I/O trouble: try again later)
            _log(f"lock refresh for {_clean(d.id, 16)}: {type(e).__name__}: {_clean(str(e), 200)}")
            return True
        if not ok:
            d.lost = True
            d.refresher = None
            await self._lost(d)
        return ok

    def refresh_locks_now(self, timeout=30.0):
        """Run one refresh of every open Document now, from any thread; {id: still ours}. For tests and for a
        caller that must not wait for the interval."""
        async def go():
            return {d.key: await self._refresh_one(d) for d in list(self.docs.values())}
        return asyncio.run_coroutine_threadsafe(go(), self._loop).result(timeout)

    async def _lost(self, d):
        """The lock was taken from us: tell the clients, and autosave what was not saved (once, under our instance)."""
        await self._announce_lock(d)
        await self._autosave_one(d, final=True)

    async def _announce_lock(self, d):
        state = await asyncio.get_running_loop().run_in_executor(self.pool, d.lock_state)
        await self._broadcast({"type": "lock", "document": d.id, **state}, d)

    # ------------------------------------------------------------------ autosave
    def _autosave_write(self, d, final=False):
        """Session lock held (pool thread). Write `d`'s autosave under this server's lock instance when something
        changed since the last one, or remove it when nothing is unsaved any more; True when a file was written.
        A Document that is read-only is not autosaved, except `final` (the lock was just lost, or it is closing)."""
        lock = d.file_lock
        if self.data_dir is None or lock is None or (d.is_read_only() and not final) or d.seq == d.written:
            return False
        state = d.session.autosave_state_with(getattr(d, "kept_sketches", None))     # I7.3: with kept sketches
        if state is None:
            AS.remove(self.data_dir, lock.instance)
            d.written = d.seq
            return False
        state["document"] = d.id
        AS.write(self.data_dir, lock.instance, state)
        d.written = d.seq
        return True

    def _final_autosave(self, d):
        try:
            self._autosave_write(d, final=True)
        except Exception as e:                                   # noqa: BLE001  (never stop a close for this)
            _log(f"autosave of {_clean(d.id, 16)} at close: {type(e).__name__}: {_clean(str(e), 200)}")

    async def _autosave_one(self, d, final=False):
        """Autosave `d` now if something changed (off the loop); True when a file was written."""
        if self.data_dir is None or d.file_lock is None or (not final and self.docs.get(d.key) is not d):
            return False
        try:
            return await self._in_session(d, lambda: self._autosave_write(d, final))
        except Exception as e:                                   # noqa: BLE001  (file trouble: try again later)
            _log(f"autosave of {_clean(d.id, 16)}: {type(e).__name__}: {_clean(str(e), 200)}")
            return False

    async def _autosave_loop(self, d):
        while True:
            await asyncio.sleep(self.autosave_interval)
            if self.docs.get(d.key) is not d:
                return
            await self._autosave_one(d)

    def _spawn(self, coro):
        task = asyncio.get_running_loop().create_task(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    def _arm_burst(self, d):
        """Event loop. An edit was made: autosave once `autosave_burst` seconds pass with no further edit."""
        if self.data_dir is None or d.file_lock is None:
            return
        if d.burst is not None:
            d.burst.cancel()
        d.burst = asyncio.get_running_loop().call_later(self.autosave_burst, lambda: self._spawn(self._autosave_one(d)))

    def autosave_now(self, timeout=60.0):
        """Autosave every open Document that changed, now, from any thread; {id: a file was written}. For tests and for
        a caller that must not wait for the interval."""
        async def go():
            return {d.id: await self._autosave_one(d) for d in list(self.docs.values())}
        return asyncio.run_coroutine_threadsafe(go(), self._loop).result(timeout)

    def _recoverable(self, d):
        """Pool thread. The autosaves of Document `d` that may be offered: oldest first, not the live one and not ours."""
        if self.data_dir is None or d.folder is None:
            return []
        infos = AS.index(self.data_dir).get(d.id, [])
        if not infos:
            return []
        try:
            holder = doc_lock.holder(d.folder, self.lock_timeout)
        except OSError:
            holder = None
        return AS.recoverable(infos, holder, self._own_instance(d))

    @staticmethod
    def _own_instance(d):
        """The instance id of the lock `d` holds, or None when it holds none or has lost it (its autosave is then
        like anyone's: its holder's lock is gone)."""
        return d.file_lock.instance if d.file_lock is not None and not d.lost else None

    def _offer(self, d):
        """Session lock held. The `autosave` field of an open reply: null, or what recovering would do: the newest
        time, how many autosaves there are, the tabs they hold, the tabs the saved Document has changed since they were
        written (`moved_on`: recover would replace those), and whether document.json changed (`list_moved_on`)."""
        infos = self._recoverable(d)
        if not infos:
            return None
        tabs, deleted, moved, list_moved = {}, [], set(), False
        for info in infos:
            summary = info.summary()
            tabs.update({t["id"]: t["name"] for t in summary["tabs"]})
            deleted += [x for x in summary["deleted"] if x not in deleted]
            m, lm = d.session.autosave_moved_on(info.bases(), info.manifest_base, info.list_changed)
            moved.update(m)
            list_moved = list_moved or lm
        return {"time": infos[-1].time, "count": len(infos), "tabs": [{"id": k, "name": v} for k, v in sorted(tabs.items())],
                "deleted": deleted, "moved_on": sorted(moved), "list_moved_on": list_moved,
                "writable": not d.is_read_only()}

    async def _recover(self, d):
        """POST .../recover: put the recoverable autosave(s) on the open session as unsaved edits (oldest first, so the
        newest wins a tab both hold), write a new autosave of that state under this server's lock, then remove the ones
        applied. The Document on disk is not written; the client's Save does that. 423 when the Document is read-only."""
        def work():
            d.check_writable()
            infos = self._recoverable(d)
            if not infos:
                raise NoAutosave("there is no autosave to recover")
            try:
                return restore(infos)
            except BaseException:
                self._republish(d)
                raise

        def restore(infos):
            moved, list_moved, applied, skipped, recovered, unreadable = set(), False, [], [], [], 0
            for info in infos:
                m, lm = d.session.autosave_moved_on(info.bases(), info.manifest_base, info.list_changed)
                try:
                    snap = AS.load(self.data_dir, info)
                except AS.AutosaveError as e:
                    _log(f"autosave {info.instance[:8]}: {_clean(str(e), 200)}")
                    unreadable += 1
                    continue
                got = d.session.restore_autosave(snap)
                moved.update(m)
                list_moved = list_moved or lm
                skipped += got["skipped"]
                recovered += [t for t in got["recovered"] if t not in recovered]
                applied.append(info)
            d.seq += 1
            d.refresh_tab_ids()
            self._autosave_write(d)                             # the recovered state is safe before the old files go
            for info in applied:
                AS.remove(self.data_dir, info.instance)
            return {"recovered": recovered, "moved_on": sorted(moved), "list_moved_on": list_moved, "skipped": skipped,
                    "unreadable": unreadable}, self._tab_view(d, d.tab_ids)      # their consumers rebuilt as well
        try:
            out, tabs = await self._in_session(d, work)
        except DocumentLocked:
            if d.lost:
                await self._lost(d)
            raise
        self._arm_burst(d)
        await self._announce(d, {"type": "changed", "document": d.id, "client": None, "base": None,
                                 "rebuilt": out["recovered"], "revisions": {t["id"]: t["revision"] for t in tabs
                                                                            if t["id"] in out["recovered"]},
                                 "saved": []}, tabs)
        return {**out, "tabs": tabs}

    async def _discard_autosave(self, d):
        """POST .../discard-autosave: delete the recoverable autosave(s) of the Document; the session is not touched."""
        def work():
            d.check_writable()
            infos = self._recoverable(d)
            if not infos:
                raise NoAutosave("there is no autosave to discard")
            for info in infos:
                AS.remove(self.data_dir, info.instance)
            return len(infos)
        n = await self._in_session(d, work)
        return {"discarded": n}

    # ------------------------------------------------------------------ idle close
    def _watched(self, d):
        """Whether any socket is subscribed to Document `d`."""
        return any(d.key in subs for subs in self._subs.values())

    def _disarm_idle(self, d):
        handle, d.idle = d.idle, None
        if handle is not None:
            handle.cancel()

    def _arm_idle(self, d):
        """Event loop. Start the idle timer of `d` unless a client is connected to it (or it is the single Document of
        a server that stays open): when it runs out the Document is autosaved and closed."""
        self._disarm_idle(d)
        if d.single or self._watched(d) or self.docs.get(d.key) is not d:
            return
        d.idle = asyncio.get_running_loop().call_later(self.clients.ttl, self._idle_fire, d)

    def _idle_fire(self, d):
        """The idle timer ran out. Done in the timer's callback, not in a task it spawns, so the end of a load
        (`_load_tabs`, which re-arms a pending timer) cannot fall between the timer and this check."""
        d.idle = None
        if d.loading:                        # I3.2: still opening its tabs; the client may not have connected yet
            self._arm_idle(d)
            return
        self._spawn(self._idle_close(d))

    async def _idle_close(self, d):
        """Autosave `d`, close its session and release its lock, when no client is connected to it; True when closed.
        A Document with an Import job queued or running (or landing) stays open and its timer starts again: the job
        lands into it, and a person who polls the job over HTTP holds no socket on it."""
        if await self._jobs_pending(d):
            if self.docs.get(d.key) is d:
                self._arm_idle(d)
            return False
        async with self._open_lock:
            if self.docs.get(d.key) is not d or d.single or self._watched(d):
                return False
            self.closed_reasons[d.key] = "idle"
            await self._release_document(d, reason="idle")
        return True

    async def _jobs_pending(self, d):
        """Whether an Import job of `d`'s Document is queued or running, or one is landing into `d`. A job store that
        cannot be read counts as pending: the Document stays open until the next idle check."""
        if d.landers > 0:
            return True
        try:
            jobs = await self._off_loop(self._jobs.list, str(d.id))
        except Exception as e:                                   # noqa: BLE001
            _log(f"idle close of {_clean(d.id, 16)}: the job store could not be read: {type(e).__name__}: "
                 f"{_clean(str(e), 200)}", "error")
            return True
        return any(j["state"] in (importjob.QUEUED, importjob.RUNNING) for j in jobs)

    def expire_idle_now(self, timeout=60.0):
        """Close every open Document that no client is connected to, as the idle timer would; the ids closed. From any
        thread, for tests and for a caller that must not wait for the client expiry time."""
        async def go():
            return [d.key for d in list(self.docs.values()) if not d.single and await self._idle_close(d)]
        return asyncio.run_coroutine_threadsafe(go(), self._loop).result(timeout)

    # ------------------------------------------------------------------ responses
    @staticmethod
    def _send(code, body, ctype, headers=(), close=False):
        from aiohttp import web
        resp = web.Response(status=code, body=body)
        resp.headers["Content-Type"] = ctype
        resp.headers["Server"] = "freeshape-serve"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "no-store"
        for k, v in headers:
            resp.headers[k] = v
        if close:
            resp.force_close()
        return resp

    def _json(self, code, obj, headers=(), close=False):
        return self._send(code, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8", headers, close)

    def _fail(self, code, message, headers=(), **extra):
        return self._json(code, {"error": message, **extra}, headers, close=True)

    # ------------------------------------------------------------------ one request
    async def _handle(self, request):
        t0 = time.perf_counter()
        resp = await self._handle_timed(request)
        if _MESH_LOG is not None and _MESH_PATH.match(request.raw_path.split("?", 1)[0]):
            _log_mesh_request(request, resp)
        if _GZIP_KEY in resp:
            await self._gzip(request, resp)
        if not getattr(resp, "prepared", False):                 # a WebSocket's headers have gone already
            total = f"total;dur={_ms(time.perf_counter() - t0)}"
            stages = resp.headers.get("Server-Timing")
            resp.headers["Server-Timing"] = f"{stages}, {total}" if stages else total
        return resp

    async def _gzip(self, request, resp):
        """Send `resp` gzipped when the request accepts it and that makes it smaller (F42). The compressed bytes of
        a client file are kept (`resp[_GZIP_KEY]` names it) until the file's bytes change."""
        resp.headers["Vary"] = "Accept-Encoding"
        body = resp.body
        if not accepts_gzip(request.headers.get("Accept-Encoding")) or not isinstance(body, (bytes, bytearray)) \
                or len(body) < GZIP_MIN:
            return
        # not the session pool: its threads may all be waiting for the lock, and a read must not wait behind them
        data = await asyncio.get_running_loop().run_in_executor(None, self._gzipped, resp[_GZIP_KEY], bytes(body))
        if len(data) < len(body):
            resp.body = data
            resp.headers["Content-Encoding"] = "gzip"

    def _gzipped(self, key, body):
        """Executor thread. `body` gzipped; for a `key` (a client file), from the cache while its bytes are the same."""
        if key is None:
            return gzip.compress(body, 6, mtime=0)
        mark = (len(body), zlib.crc32(body))
        hit = self._gzip_cache.get(key)
        if hit is None or hit[0] != mark:
            hit = (mark, gzip.compress(body, 6, mtime=0))
            self._gzip_cache[key] = hit
        return hit[1]

    async def _handle_timed(self, request):
        t0 = time.perf_counter()
        _CTX.set({})                                             # filled by `_respond`; read by `_log` and `_edit`
        try:
            resp = await self._respond(request)
        except DocumentLocked as e:
            resp = self._fail(423, str(e), document=e.document, holder=e.holder)
        except NoAutosave as e:
            resp = self._fail(404, str(e))
        except LinkRefused as e:
            resp = self._fail(403, str(e))
        except self.session_error as e:
            resp = self._fail(400, str(e))
        except Exception as e:                                   # noqa: BLE001
            import traceback
            _log(f"500 {request.method} {_clean(request.raw_path)}: {type(e).__name__}: {_clean(str(e), 500)}",
                 "error", status=500, **({"exc": traceback.format_exc()} if _JSON_LOG else {}))
            if not _JSON_LOG:
                traceback.print_exc(file=sys.stderr)
            resp = self._fail(500, "internal error")
        _log(f"{request.method} {_clean(request.raw_path)} {resp.status}", status=resp.status,
             ms=round((time.perf_counter() - t0) * 1000, 1))
        return resp

    def _match(self, path):
        """`(route, doc_id, tab, wanted method)` for a raw path, or None. The Document-keyed routes always match
        on the Document id in the path; the un-prefixed ones (`/tabs`, `/tabs/<id>/...`, `/save`) match only on a
        single-Document server and carry doc_id None (the caller fills in the one Document)."""
        if path == "/fonts":
            return "/fonts", None, None, "GET"
        if path == "/documents":
            return "documents", None, None, None             # GET lists, POST creates
        if path == "/documents/archive":
            return "archive.upload", None, None, "POST"      # I11.5: the body is the archive's bytes, not JSON
        m = _MESH_PATH.match(path)
        if m is not None:
            return "meshes", m.group(1), None, "GET"         # the key is the path's last part, see `_mesh_block`
        m = _THUMB_PATH.match(path)
        if m is not None:
            return "thumbnail", m.group(1), None, "GET"      # GET reads, POST replaces; the body is a PNG, not JSON
        m = _MATE_PATH.match(path)
        if m is not None:
            return "mates." + (m.group(4) or "open"), m.group(1), m.group(2), "POST"
        m = _RELATION_PATH.match(path)
        if m is not None:
            return "relations." + (m.group(4) or "open"), m.group(1), m.group(2), "POST"
        m = _IMPORT_PATH.match(path)
        if m is not None:
            return "import", m.group(1), m.group(2), "POST"  # the body is the file's bytes, not JSON
        m = _UPLOAD_PATH.match(path)
        if m is not None:                                    # I4.1: the body of a chunk is bytes, the others JSON
            if m.group(2) is None:
                return "uploads.start", m.group(1), None, "POST"
            if m.group(3) is None:
                return "uploads.status", m.group(1), None, "GET"      # DELETE drops it (see `_respond`)
            return ("uploads.complete", m.group(1), None, "POST") if m.group(3) == "complete" else \
                ("uploads.chunk", m.group(1), None, "PUT")
        m = _IMPORT_JOB_PATH.match(path)
        if m is not None:                                    # I4.3
            if m.group(4) is not None:
                return "import-jobs." + m.group(4), m.group(1), None, "POST"
            if m.group(3) is not None:
                return None
            return ("import-jobs.add", m.group(1), m.group(2), "POST") if m.group(2) else \
                ("import-jobs.list", m.group(1), None, "GET")
        m = _IMAGE_PATH.match(path)
        if m is not None:                                    # I12.2: the upload's body is the image's bytes, not JSON
            return ("images.get", m.group(1), m.group(2), "GET") if m.group(3) else \
                ("images.upload", m.group(1), m.group(2), "POST")
        m = _EXPORT_PATH.match(path)
        if m is not None:
            return "export", m.group(1), m.group(2), "GET"
        m = _DRAWING_EXPORT_PATH.match(path)
        if m is not None:
            return "drawing." + m.group(3), m.group(1), m.group(2), "GET"
        m = _FILES_PATH.match(path)
        if m is not None:
            return "files." + ("rescan" if m.group(2) else "root" if m.group(1) else "list"), None, None, \
                "POST" if m.group(2) else "GET"
        m = _DIALOG_PATH.match(path)
        if m is not None:
            verb = "open" if m.group(4) else ("new" if m.group(5) == "dialog" else m.group(5) or m.group(7))
            return "dialog." + verb, m.group(1), m.group(2), "GET" if verb in ("preview", "types", "base") else "POST"
        if self.hosted is not None:                          # I1.9: the Document routes of hosted mode
            m = _TEAM_PATH.match(path)                       # I2.4: server-wide, admin only; not Document routes
            if m is not None:
                if m.group(1) is None:
                    return "teams", None, None, None         # GET lists, POST makes one
                return ("teams.members", None, m.group(1), "PUT") if m.group(2) else \
                    ("teams.delete", None, m.group(1), "DELETE")
            m = _WORKSPACES_PATH.match(path)
            if m is not None:                                # POST and DELETE: see `_respond`
                if m.group(2) is None:
                    return "workspaces.list", m.group(1), None, "GET"
                return "workspaces.rename", m.group(1), m.group(2), "PATCH"
            m = _HOSTED_DOC_PATH.match(path)
            if m is not None and m.group(1) != "archive":
                return "document.delete", m.group(1), None, "DELETE"
        m = _VERSION_PATH.match(path)
        if m is not None:                                    # the Version id travels in the tab's place
            route = "version.studios" if m.group(3) else "version"
            return None if self.hosted is None else (route, m.group(1), m.group(2), "GET")
        m = _DOC_PATH.match(path)
        if m is not None:
            doc_id, verb, tab, edge = m.group(1), m.group(2), m.group(3), m.group(4)
            if verb in ("rename", "versions", "compare", "link-updates", "merge/preview", "merge") \
                    and self.hosted is None:                         # folder mode has no such route
                return None
            if tab is not None and edge is None:
                return "tab", doc_id, tab, "DELETE"          # DELETE /documents/<id>/tabs/<tab>
            if edge is not None:
                return edge, doc_id, tab, _EDGE_METHODS[edge]
            return verb, doc_id, None, _DOC_VERBS[verb]
        if self._single is not None:
            if path in _FIXED and path != "/health":
                return path, None, None, _FIXED[path][0]
            t = _TAB_PATH.match(path)
            if t is not None:
                return t.group(2), None, t.group(1), _EDGE_METHODS[t.group(2)]
        return None

    async def _respond(self, request):
        method = request.method
        refused = check_host_origin(request.headers.get("Host"), request.headers.get("Origin"), self.hosts, self.origins)
        if refused is not None:
            return self._fail(*refused)
        ctx = _CTX.get()
        raw_path = request.raw_path.split("?", 1)[0]
        if self.hosted is not None and raw_path == "/metrics":    # I7.3: the bearer token needs no identity
            return await self._metrics(request)
        if self.identity is not None:                            # I2.1: the person, before any route or WS upgrade
            refused = await self._authenticate(self.identity, request, raw_path)
            if refused is not None:
                return refused
            person = request.get(self._identity_key)             # None on /health, which is open
            if ctx is not None and person is not None:
                ctx["person"] = person.email
            if self.hosted is not None and person is not None:   # I2.2: the person row, on the request and its socket
                _PERSON.set(await self._off_loop(self.hosted.person, person))
        if method not in ("GET", "POST", "DELETE") and not (method == "PUT" and (
                self.hosted is not None or _UPLOAD_PATH.match(raw_path) is not None)) and not (
                method == "PATCH" and self.hosted is not None and _WORKSPACES_PATH.match(raw_path) is not None):
            return self._fail(405, "method not allowed", [("Allow", "GET, POST")])      # PUT only under --hosted (I2.4)
        # the route comes from the raw request target, never from a decoded or normalised path
        path = request.raw_path.split("?", 1)[0]
        tab = None
        doc_id = None
        if ctx is not None:
            ctx["route"] = "ws" if path == "/ws" else None
        if path == "/ws":
            if method != "GET":
                return self._fail(405, "method not allowed", [("Allow", "GET")])
            return await self._socket(request)
        if path == "/health":
            route, want = path, "GET"
        elif path == "/me" and self.hosted is not None:
            route, want = "me", "GET"
        elif path == "/diagnostics/drag":
            route, want = "diagnostics.drag", "POST"
        elif path == "/diagnostics/counters" and os.environ.get("FREESHAPE_TEST") == "1":
            route, want = "diagnostics.counters", "GET"           # I3.7: test-only, absent from a real run
        elif (hit := self._match(path)) is not None:
            route, doc_id, tab, want = hit
            if route == "documents":
                want = method if method in ("GET", "POST") else "GET"
                route = "documents.list" if method == "GET" else "documents.create"
            if route == "teams":                                   # I2.4: GET lists, POST makes one
                want = method if method in ("GET", "POST") else "GET"
                route = "teams.list" if method == "GET" else "teams.create"
            if route == "shares" and method == "PUT":              # I2.4: PUT replaces the grants
                route, want = "shares.put", "PUT"
            if route == "versions" and method == "POST":           # POST names a Version, GET lists them
                route, want = "versions.add", "POST"
            if route == "link-updates" and method == "POST":       # POST re-pins, GET lists
                route, want = "link-updates.apply", "POST"
            if route == "thumbnail" and method == "POST":          # FS-78: POST replaces the picture
                route, want = "thumbnail.put", "POST"
            if route == "uploads.status" and method == "DELETE":   # I4.1: DELETE drops the upload
                route, want = "uploads.drop", "DELETE"
            if route == "tabs" and method == "POST":               # POST adds a tab, GET lists them
                route, want = "tabs.add", "POST"
            if route == "export" and method == "POST":             # I11.13: POST saves it into an export root
                route, want = "export.save", "POST"
            if route == "workspaces.list" and method == "POST":
                route, want = "workspaces.create", "POST"
            if route == "workspaces.rename" and method == "DELETE":
                route, want = "workspaces.delete", "DELETE"
            if tab is not None and doc_id is None and not route.startswith("teams."):   # old route: the tab must exist, as it always did
                one = self._single
                if tab not in one.tab_ids:
                    return self._fail(404, "not found")
        elif path == "/" or path in _client_files():
            route, want = "client", "GET"                          # the table decides; see `_client_files`
            tab = _client_files().get(path)                        # (file, content type); None: client not built
        else:
            return self._fail(404, "not found")
        document = doc_id                                        # I2.3: the Document id itself, never a session key
        if doc_id is not None and not (self.hosted is not None and route in ("document.delete", "rename") and tab is None):
            workspace = self._query_workspace(request)           # I1.10: ?workspace=<name>, default main
            if not isinstance(workspace, str):
                return workspace                                 # the refusal response
            if ctx is not None and self.hosted is not None:
                ctx["workspace"] = workspace
            if ctx is not None:
                ctx["route"], ctx["document"] = route, doc_id
            doc_id = session_key(doc_id, workspace)              # from here on `doc_id` is the session's key
        elif ctx is not None:
            ctx["route"], ctx["document"] = route, doc_id
        if self.hosted is not None and route in _HOSTED_UNAVAILABLE:
            return self._fail(404, "not available in hosted mode")
        if method != want:
            return self._fail(405, "method not allowed", [("Allow", want)])
        if self.hosted is not None and document is not None:     # I2.3: one check for every Document route
            action = self._doc_action(route, request)
            refused = await self._refused(document, action)
            if refused is not None:
                return self._fail(*refused)
            # every change to an at-session is refused here, by its action; the query is read again because
            # delete and rename do not take their session's key from it
            at = next(filter(None, map(at_of, request.query.getall("workspace", []))), None)
            if at is not None and action in _CHANGES:
                return self._fail(409, "read_only", at=at)
            if doc_id != document and doc_id not in self.docs and not await self._off_loop(self._known, doc_id):
                return self._fail(404, "not found")              # I2.2: an unknown Workspace, whatever the route
        if route == "open" and "at" in request.query:
            doc_id = await self._at_key(document, request)
            if not isinstance(doc_id, str):
                return doc_id                                    # the refusal response
        if route.startswith("teams.") and not (self.hosted is not None and _PERSON.get() is not None
                                              and _PERSON.get().email.strip().lower() in self.hosted.admins):
            return self._fail(403, "only an admin may do that")  # I2.4: the team routes are admin only
        body = None
        if method in ("POST", "PUT", "PATCH") and route not in ("import", "archive.upload", "images.upload", "sketch/import",
                                                       "thumbnail.put", "uploads.chunk"):
            body = await self._body(request, DRAG_BODY if route == "diagnostics.drag" else MAX_BODY)
            if not isinstance(body, dict):
                return body                                        # the refusal response
        elif method == "DELETE" and (request.headers.get("Content-Length", "0").strip() != "0"
                                     or request.headers.get("Transfer-Encoding") is not None):
            return self._fail(400, "DELETE takes no body")
        return await self._route(route, doc_id, tab, body, request)

    def _test_counters(self):
        """Test hook (I3.7, FREESHAPE_TEST=1 only): per open Document, the mesh blocks the worker made for display
        (`display_built`), the tessellations its tabs' workers have run (`meshes_built`, summed over the tabs) and the
        STEP files they have read (`step_reads`, I4.4; a tab's worker is its own process)."""
        return {"documents": {str(d.key): {"display_built": d.display_built,
                                          "meshes_built": sum(d.session._eng.meshes_built(t) for t in sorted(d.tab_ids)),
                                          "step_reads": sum(d.session._eng.step_reads(t) for t in sorted(d.tab_ids))}
                              for d in list(self.docs.values())}}

    @staticmethod
    def _doc_action(route, request=None):
        """The access action of a Document route (I2.3), or None for a route `_DOC_ACTIONS` does not list. An archive
        that saves first (?save=1) is an edit."""
        if route == "archive" and request is not None and request.query.get("save") == "1":
            return "edit"
        return _DOC_ACTIONS.get(route)

    async def _refused(self, document, action):
        """I2.3, hosted only: None when the request's person may do `action` on the Document `document` (its id, not
        a session key), else the refusal (status, message): 404 without view, so the Document's existence is not
        revealed, 403 with view but not `action`. An action of None (a route nobody listed) is refused."""
        from .hosted.access import Denied
        if action is None:
            _log(f"refused: no access action for a Document route on {_clean(str(document), 64)}", "error")
            return 404, "not found"
        try:
            await self._off_loop(self.hosted.check, _PERSON.get(), action, document)
        except Denied as e:
            return e.status, str(e)
        return None

    async def _at_key(self, document, request):
        """The session key of POST /documents/<id>/open?at=<text>, or the refusal response. The person's view right
        has been checked."""
        if self.hosted is None:
            return self._fail(400, "at: a folder Document keeps no history")
        texts = request.query.getall("at")
        if len(texts) != 1 or "workspace" in request.query:
            return self._fail(400, "at: one Microversion, and no workspace with it")
        mv = await self._off_loop(self.hosted.resolve_at, document, texts[0])
        if mv is None:
            return self._fail(404, "not found")
        return session_key(document, f"@{mv}")

    def _own_query(self, request):
        """The query keys a route that refuses unknown ones has to answer for: under --hosted the client adds
        `workspace` to every Document route off main, and `_query_workspace` has already checked it."""
        return [k for k in request.query if not (k == "workspace" and self.hosted is not None)]

    def _query_workspace(self, request):
        """The Workspace a request names with ?workspace=<name> (main when it names none), or a refusal response: a 400
        for a bad or repeated name, a 404 for any but main in folder mode, which has no other (I1.10)."""
        names = request.query.getall("workspace", [])
        if not names:
            return MAIN
        if len(names) == 1 and self.hosted is not None and at_of(names[0]) is not None:
            return names[0]
        if len(names) != 1 or _WORKSPACE.fullmatch(names[0]) is None:
            return self._fail(400, "workspace: one name of 1..64 letters, digits, '.', '_' or '-'")
        if self.hosted is None and names[0] != MAIN:
            return self._fail(404, "not found")
        return names[0]

    async def _body(self, request, limit=MAX_BODY):
        """The JSON object of a POST body, or the refusal response. A body over `limit` is a 413 (a 400 for the
        diagnostics route, whose refusals are all 400)."""
        ctype = (request.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            return self._fail(415, "Content-Type must be application/json")
        raw = request.headers.get("Content-Length")
        if request.headers.get("Transfer-Encoding") is not None or raw is None:
            return self._fail(411, "Content-Length is required")
        raw = raw.strip()
        if not raw.isascii() or not raw.isdigit():
            return self._fail(400, "Content-Length is not a number")
        n = int(raw)
        if n > limit:
            return self._fail(400 if limit != MAX_BODY else 413, f"body over {limit} bytes")
        try:
            data = await asyncio.wait_for(request.content.readexactly(n), BODY_DEADLINE)
        except asyncio.TimeoutError:
            return self._fail(408, "request body too slow")
        except asyncio.IncompleteReadError:
            return self._fail(400, "body shorter than Content-Length")
        try:
            obj = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):        # a body nested past the parser's depth
            return self._fail(400, "body is not valid JSON")
        if not isinstance(obj, dict):
            return self._fail(400, "body must be a JSON object")
        return obj

    async def _metrics(self, request):
        """GET /metrics (hosted only, I7.3): the Prometheus text for an admin person or a bearer token; 403 for any
        other person, 401 when there is no identity and no token."""
        from .hosted import metrics as M
        ctx = _CTX.get()
        if ctx is not None:
            ctx["route"] = "metrics"
        if request.method != "GET":
            return self._fail(405, "method not allowed", [("Allow", "GET")])
        allowed = M.may_read(None, request.headers.get("Authorization"), self.hosted.admins, self.hosted.metrics_token)
        if not allowed:
            if self.identity is not None:
                refused = await self._authenticate(self.identity, request, "/metrics")
                if refused is not None:
                    return refused
                person = request[self._identity_key]
                if ctx is not None:
                    ctx["person"] = person.email
                allowed = M.may_read(person, None, self.hosted.admins, None)
            if not allowed:
                return self._fail(403, "metrics are for an admin")
        workers = []
        for d in list(self.docs.values()):
            try:
                pids = await self._in_session(d, d.session.pids)
            except Exception:                                    # noqa: BLE001  (a session that is closing)
                continue
            workers += [(d.id, d.workspace, tab, M.rss_bytes(pid)) for tab, pid in sorted(pids.items())]
        text = M.render(self.edit_seconds, len(self.docs), workers, len(self.clients.ids()),
                        self.drag_rtt, self.drag_solve)
        return self._send(200, text.encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")

    async def _drag_samples(self, body):
        """POST /diagnostics/drag: one batch of the client's drag timings, appended as a JSON line to
        `<data dir>/diagnostics/drag-rtt.jsonl`; 204. Anything malformed is a 400 and nothing is written. Under
        --hosted (which needs an identity, so a request without one never gets here) the samples also feed the
        histograms freeshape_drag_rtt_seconds and freeshape_drag_solve_seconds, whether or not there is a data dir."""
        if self.data_dir is None and self.hosted is None:
            return self._fail(404, "not found")
        samples = body.get("samples")
        if (not isinstance(samples, list) or len(samples) > DRAG_SAMPLES
                or any(not isinstance(body.get(k), str) or len(body[k]) > 300 for k in ("session", "client", "ua"))):
            return self._fail(400, "body must be {session, client, ua: text, samples: [at most 500]}")
        clean = []
        for x in samples:
            if not isinstance(x, dict):
                return self._fail(400, "a sample must be an object")
            row = {}
            for k in ("rtt_ms", "solve_ms", "t"):
                v = x.get(k)
                if type(v) not in (int, float) or not math.isfinite(v) or v < 0:
                    return self._fail(400, f"{k} must be a finite number, not negative")
                row[k] = v
            clean.append(row)
        if self.hosted is not None:
            for row in clean:
                self.drag_rtt.observe(row["rtt_ms"] / 1000)
                self.drag_solve.observe(row["solve_ms"] / 1000)
        if self.data_dir is None:
            return self._send(204, b"", "application/json")
        line = json.dumps({"session": body["session"], "client": body["client"], "ua": body["ua"], "samples": clean},
                          separators=(",", ":")) + "\n"
        path = os.path.join(self.data_dir, *DRAG_FILE)

        def write():
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line)
        await self._off_loop(write)
        return self._send(204, b"", "application/json")

    async def _in_session(self, d, fn):
        """`fn()` on the session thread pool while holding the Document's session lock."""
        def locked():
            with d.lock:
                return fn()
        return await asyncio.get_running_loop().run_in_executor(self.pool, locked)

    async def _off_loop(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(self.pool, fn, *args)

    async def _find_open(self, doc_id):
        """The open Document `doc_id`: the one `_Open`, or a refusal response (404 for an id nothing knows, 409 for
        a registered Document that is not open). The id is only ever a key, never part of a path."""
        d = self.docs.get(doc_id)
        if d is not None:
            return d
        if await self._off_loop(self._known, doc_id):
            return self._fail(409, "the Document is not open", document=split_key(doc_id)[0])
        return self._fail(404, "not found")

    def _known(self, doc_id):
        """Is `doc_id` (a session key) a Document, and for a hosted one its Workspace, the server has?"""
        if self.hosted is not None:
            doc_id, workspace = split_key(doc_id)
            if not self.hosted.exists(doc_id):
                return False
            if at_of(workspace) is not None:
                return self.hosted.resolve_at(doc_id, at_of(workspace)) is not None
            return workspace == MAIN or self.hosted.workspace_exists(doc_id, workspace)
        return self.registry is not None and self.registry.trusted_path(doc_id) is not None

    async def _route(self, route, doc_id, tab, body, request=None):
        if route == "client":
            if tab is None:                                      # `tab` carries (file, content type) for this route
                return self._send(200, _NOT_BUILT, "text/plain; charset=utf-8")
            data = await asyncio.get_running_loop().run_in_executor(None, tab[0].read_bytes)
            headers = [("Content-Security-Policy", _CLIENT_CSP)]
            if tab[0].parent.name == "assets" and _HASHED_ASSET.match(tab[0].name):
                headers.append(("Cache-Control", _ASSET_CACHE))
            resp = self._send(200, data, tab[1], headers)
            if tab[1].startswith(_GZIP_TYPES):
                resp[_GZIP_KEY] = str(tab[0])
            return resp
        if route == "/health":                                   # needs no session, so never waits for the lock
            from . import __version__
            qt = _qt_modules()
            return self._json(200, {"ok": True, "version": __version__, "qt_imported": bool(qt), "qt_modules": qt})
        if route == "me":                                        # I2.2
            me = _PERSON.get()
            return self._json(200, {"id": str(me.id), "email": me.email, "name": me.name,
                                    "admin": me.email.strip().lower() in self.hosted.admins})
        if route == "diagnostics.drag":
            return await self._drag_samples(body)
        if route == "diagnostics.counters":                      # I3.7: what a smoke reads from outside the process
            return self._json(200, await self._off_loop(self._test_counters))
        if route == "/fonts":                                    # the font manager is read once; no session needed
            from .sketch_session import font_families
            return self._json(200, {"fonts": await self._off_loop(font_families)})
        if route == "documents.list":
            if self.hosted is not None:
                return self._json(200, {"documents": await self._off_loop(self._list_hosted, _PERSON.get())})
            return self._json(200, {"documents": await self._off_loop(self._list_documents)})
        if route == "documents.create":
            return await self._create_document(body)
        if route.startswith("files."):
            return await self._files(route[6:], body, request)
        if route == "archive.upload":
            return await self._archive_upload(request)
        if route == "archive":
            return await self._archive(doc_id, request)
        if route.startswith("teams."):
            return await self._teams(route[6:], tab, body)
        if route.startswith("workspaces."):                      # `tab` is the Workspace id here
            return await self._workspaces(route[11:], split_key(doc_id)[0], tab, body)
        if route in ("shares", "shares.put"):
            return await self._shares(doc_id, body if route == "shares.put" else None)
        if route in ("versions", "versions.add", "version", "version.studios"):
            return await self._versions(route, doc_id, tab, body)
        if route in ("history", "restore"):
            if self.hosted is None:
                return self._fail(404, "not found")
            if route == "history":
                return await self._history(doc_id, request)
            return await self._restore(doc_id, body, request)
        if route == "compare":
            return await self._compare(doc_id, request)
        if route in ("merge/preview", "merge"):
            return await self._merge(route, doc_id, body, request)
        if route in ("thumbnail", "thumbnail.put"):
            return await self._thumbnail(doc_id, request, put=route == "thumbnail.put")
        d = None
        if doc_id is None:                                       # an old route: it means the single Document
            d = self._single
        elif route in ("document.delete", "rename") and self.hosted is not None and tab is None:
            if route == "rename":
                return await self._hosted_rename(doc_id, body)
            return await self._hosted_delete(doc_id)
        elif route == "import-jobs.list" and doc_id not in self.docs:
            # The jobs are in the job store, not the session: a closed Document's jobs are listed too, so a person
            # polling a job over HTTP sees it end after the Document was closed (view right, checked above when hosted)
            if not await self._off_loop(self._known, doc_id):
                return self._fail(404, "not found")
            return self._json(200, {"jobs": await self._off_loop(self._jobs.list, split_key(doc_id)[0])})
        elif route not in ("open", "close"):
            d = await self._find_open(doc_id)
            if not isinstance(d, _Open):
                return d                                         # the refusal response
            if route == "meshes":
                return await self._mesh_block(d, request)
        if route == "open":
            return await self._open_document(doc_id)
        if route == "close":
            client = request.headers.get("X-Client-Id") if request is not None and self.hosted is not None else None
            return await self._close_document(doc_id, body.get("discard") is True, self._edit_meta(client, None)[0])
        if route == "recover":
            return self._json(200, await self._recover(d))
        if route == "discard-autosave":
            return self._json(200, await self._discard_autosave(d))
        if route == "take-over":
            return await self._take_over(d)
        if route in ("/tabs", "tabs"):
            tabs, _ = await self._off_loop(self._tabs_now, d)    # with each "revision", as open and the socket give
            return self._json(200, {"document": {"id": d.session.id, "name": d.session.name}, "tabs": tabs,
                                    **await self._off_loop(d.lock_state)})
        if route == "tabs.add":
            return await self._add_tab(d, body)
        if route in ("link-updates", "link-updates.apply"):
            return await self._link_updates(d, body, request)
        if tab is not None and tab not in d.tab_ids:
            return self._fail(404, "not found")
        if route == "rename":
            return await self._rename_tab(d, tab, body)
        if route == "refs":
            return await self._refs(d, tab, body, request)
        if route == "measure":
            return await self._measure(d, tab, body)
        if route == "import":
            return await self._import(d, tab, request)
        if route.startswith("uploads."):
            return await self._upload_route(route[8:], d, request, body)
        if route.startswith("import-jobs."):
            return await self._import_job_route(route[12:], d, tab, request, body)
        if route == "images.upload":
            return await self._image_upload(d, tab, request)
        if route == "sketch/import":
            return await self._sketch_import(d, tab, request)
        if route == "images.get":
            return await self._image_get(d, tab, request)
        if route == "export":
            return await self._export(d, tab, request)
        if route == "export.save":
            return await self._export_save(d, tab, body)
        if route in ("drawing.svg", "drawing.dxf", "drawing.pdf"):
            return await self._drawing_export(d, tab, route[8:])
        if route == "assembly/types":
            return await self._assembly_types(d, tab)
        if route == "assembly/standard-parts":
            return await self._standard_parts(d, tab)
        if route == "assembly/standard-plan":
            return await self._standard_plan(d, tab, body)
        if route.startswith("dialog."):
            return await self._dialog(d, tab, route[7:], body, request)
        if route.startswith("mates."):
            return await self._mate_dialog(d, tab, route[6:], body, request)
        if route.startswith("relations."):
            return await self._relation_dialog(d, tab, route[10:], body, request)
        if route == "tab":
            return await self._delete_tab(d, tab)
        if route == "outputs":
            pub, engine_s = await self._person_read(d, tab)
            t0 = time.perf_counter()
            data = await asyncio.get_running_loop().run_in_executor(None, pub.wire)
            took = {"engine": engine_s, "encode": time.perf_counter() - t0}
            resp = self._send(200, data, "application/octet-stream",
                              [("Server-Timing", _server_timing(took.items()))])
            resp[_GZIP_KEY] = None                               # meshes are raw floats: about a quarter the size gzipped
            return resp
        if route == "display":
            return await self._display(d, tab, request)
        if route == "mesh.json":
            pub, _ = await self._person_read(d, tab)
            data = await asyncio.get_running_loop().run_in_executor(None, pub.mesh)
            if data is None:
                return self._fail(404, f"tab {tab!r} ({pub.out.kind}) has no mesh")
            return self._send(200, data, "application/json; charset=utf-8")
        if route == "edit":
            client, base = self._edit_meta(request.headers.get("X-Client-Id"), request.headers.get("X-Base-Revision"))
            reply = {}
            rebuilt = await self._edit(d, tab, body, client, base, reply)
            return self._json(200, {"rebuilt": rebuilt, **reply})
        if route in ("/save", "save"):
            client, _ = self._edit_meta(request.headers.get("X-Client-Id"), None)
            saved = await self._save(d, client)
            return self._json(200, {"saved": saved})
        return self._fail(404, "not found")

    async def _read(self, d, tab):
        """(`tab`'s _Published, seconds in the engine call). While another call holds the session lock this is what
        was last published, at once. With the lock free the engine is asked and its answer published. A tab nothing
        has been published for waits for the lock."""
        hit = d.published.get(tab)
        if hit is not None and d.lock.locked():          # on the loop: the pool's threads may all be waiting
            return hit, 0.0

        def work():
            if not d.lock.acquire(blocking=False):       # taken since
                held = d.published.get(tab)
                if held is not None:
                    return held, 0.0
                d.lock.acquire()
            try:
                t0 = time.perf_counter()
                made = d.publish(tab)
                return made, time.perf_counter() - t0
            finally:
                d.lock.release()
        return await self._off_loop(work)

    async def _display(self, d, tab, request):
        """GET .../tabs/<tab>/display (I1.3): the tab's manifest. While another call holds the session lock this is the
        manifest last built, at once (as `_read` does for outputs); with the lock free the worker is asked, with the
        keys of the blocks held, so it tessellates only what is new. A tab with no manifest yet waits for the lock, and
        so does one whose manifest predates the outputs last published: an edit publishes before it says the tab
        changed, and the client asking now must not be given the manifest from before it (I2.4). Hosted: the request's
        person's view (hidden parts and sketches, open folders) is laid over what is sent (`_Display.for_view`); a view
        edit pushes `view` to that person's sockets, and the client fetches again."""
        def current(held):
            return held is not None and held.source is d.published.get(tab)
        stored = await self._off_loop(self._stored_display, d, tab)     # the database and the object store
        hit = stored if stored is not None else d.displays.get(tab)
        if stored is not None:
            took = 0.0
        elif not current(hit) or not d.lock.locked():
            def work():
                if not d.lock.acquire(blocking=False):           # taken since
                    held = d.displays.get(tab)
                    if current(held):
                        return held
                    d.lock.acquire()
                try:
                    return self._build_display(d, tab)
                finally:
                    d.lock.release()
            t0 = time.perf_counter()
            hit = await self._off_loop(work)
            took = time.perf_counter() - t0
        else:
            took = 0.0
        view = await self._person_view(d, tab)                   # hosted: the person's own eye, laid over per request
        if view is not None and not view.empty():
            hit = await self._off_loop(hit.for_view, view)
        headers = [("ETag", hit.etag), ("Cache-Control", "no-cache"), ("Server-Timing", _server_timing([("engine", took)]))]
        if _etag_matches(request.headers.get("If-None-Match"), hit.etag):
            return self._send(304, b"", "application/octet-stream", headers)
        resp = self._send(200, hit.data, "application/octet-stream", headers)
        resp[_GZIP_KEY] = None
        return resp

    def _stored_display(self, d, tab):
        """The `_Display` of `tab` that can be given without its model, or None (I3.2). The display route asks this
        first, so it does not wait for a loading tab when one is stored. Hosted (I3.4): the manifest stored for the
        head Microversion (hosted/display.py), whatever the worker is doing; its mesh keys are told to the worker as
        known (`_seed_known`) and, being in `d.displays`, may be fetched from `/meshes/<key>`. A manifest built in
        this process, or one stored for an older head, is not answered from here. Folder mode: `_stored_folder_display`."""
        if self.hosted is None:
            return self._stored_folder_display(d, tab)
        if d.at is not None:                                    # stored manifests are a Workspace head's
            return None
        held = d.displays.get(tab)
        head = d.session.store.head
        if head is None or (held is not None and held.head is None):    # built here: the ordinary path
            return None
        if held is not None and held.head == head:
            return held
        from .hosted import display
        data = display.manifest(self.hosted._connect, self.hosted.display_blobs, d.session.store._workspace(), tab, head)
        keys = None if data is None else self._manifest_keys(data)
        if keys is None:
            return None
        made = _Display(data, keys, None, head)
        self._display_cache(d).held |= keys
        d.displays[tab] = made
        return made

    @staticmethod
    def _folder_display_key(d, tab):
        """Folder mode (I3.5): the name of `tab`'s manifest in display-cache/: a hash of the wire format version and of
        the saved files the display is a function of (`DocumentSession.saved_basis`); None when there is no such
        thing (an edit not saved, a tab that did not open, a Document without a folder)."""
        import hashlib
        from .engine import wire
        basis = d.session.saved_basis(tab)
        if basis is None or d.folder is None:
            return None
        return hashlib.sha256(f"fs-display\0{wire.VERSION}\0{basis}".encode()).hexdigest()

    def _stored_folder_display(self, d, tab):
        """Folder mode (I3.5): the manifest filed in display-cache/ under the hash of the tab's saved content, as
        `_stored_display` answers hosted: with no model and whatever the worker is doing. None, so the worker is asked,
        when there is no such entry: no file, one that cannot be read, of an older wire format, naming a mesh block the
        cache lacks, or content that is not what is saved now (an edit made here, a file changed by hand). A stored
        display that no longer matches is dropped, so it is never the one `_display` falls back on."""
        from .engine import wire
        held = d.displays.get(tab)
        if held is not None and held.head is None:              # built here: the ordinary path
            return None
        key = self._folder_display_key(d, tab)
        if key is None:
            d.displays.pop(tab, None)
            return None
        if held is not None and held.head == key:
            return held
        d.displays.pop(tab, None)
        cache = self._display_cache(d)
        data = cache.get_manifest(key)
        if data is None or not wire.readable(data):
            return None
        keys = self._manifest_keys(data)
        if keys is None or not keys <= set(cache.keys()):
            return None
        made = _Display(data, keys, None, key)
        d.displays[tab] = made
        return made

    @staticmethod
    def _manifest_keys(data):
        """The mesh keys a stored manifest names, or None when it cannot be read."""
        from .engine import wire
        try:
            return frozenset(p.mesh for p in _display_parts(wire.from_wire(data)))
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            return None

    def _display_cache(self, d):
        if d.display_cache is None:
            d.display_cache = _DisplayCache(None if d.is_read_only() else d.folder,
                                            None if self.hosted is None else self.hosted.display_blobs)
        return d.display_cache

    def _seed_known(self, d, tab):
        """Hosted, session lock held: every mesh key any stored manifest of `tab` names is one the object store holds,
        so the worker is told them as known and tessellates none of them (I3.4). Read once per tab and process."""
        if self.hosted is None or d.at is not None or tab in d.seeded:
            return
        d.seeded.add(tab)
        from .hosted import display
        try:
            for data in display.manifests(self.hosted._connect, self.hosted.display_blobs, d.session.store._workspace(), tab):
                self._display_cache(d).held |= self._manifest_keys(data) or frozenset()
        except Exception as e:                                   # noqa: BLE001 -- only an optimisation
            _log(f"stored display not read for {tab}: {type(e).__name__}: {_clean(str(e), 200)}", "warning")

    def _build_display(self, d, tab):
        """Document's session lock held. Ask the worker for `tab`'s manifest, keep the new mesh blocks, give each part
        the triangle count of its block (the worker leaves 0 for a mesh it was told the caller holds) and publish the
        manifest."""
        cache = self._display_cache(d)
        self._seed_known(d, tab)
        cache.held |= cache.landed.pop(tab, set())               # I4.4: an Import job's meshes, made by the job
        from .engine import wire
        out, blocks = d.session.display(tab, cache.keys())
        for key, block in blocks.items():
            cache.put(key, block)
        d.display_built += len(blocks)
        shown = _display_parts(out)
        for p in shown:
            if not p.tris:
                p.tris = cache.tris_of(p.mesh)
        made = _Display(bytes(wire.to_wire(out)), {p.mesh for p in shown}, d.published.get(tab))
        d.displays[tab] = made
        if d.at is not None:
            pass                                                 # a past state's manifest is not kept as a head's
        elif self.hosted is not None:
            self.hosted.keep_display(d.session.store, tab, made.data)
        else:                                                    # I3.5: filed under the saved content it was built from
            key = self._folder_display_key(d, tab)
            if key is not None:
                cache.put_manifest(key, made.data)
        cache.keep_only(set().union(*(x.keys for x in d.displays.values())))
        return made

    async def _mesh_block(self, d, request):
        """GET /documents/<id>/meshes/<key> (I1.3): one mesh block of a manifest built so far, immutable. Needs no
        session lock."""
        key = _MESH_PATH.match(request.raw_path.split("?", 1)[0]).group(2)
        if _MESH_KEY.fullmatch(key) is None:
            return self._fail(400, "a mesh key is 64 lowercase hex characters")
        cache = d.display_cache
        if cache is None or not any(key in x.keys for x in list(d.displays.values())):
            return self._fail(404, "not found")
        block = await asyncio.get_running_loop().run_in_executor(None, cache.get, key)
        if block is None:
            return self._fail(404, "not found")
        return self._send(200, block, "application/octet-stream",
                          [("Cache-Control", "private, max-age=31536000, immutable")])

    async def _person_read(self, d, tab):
        """`_read` as the request's person sees it: at their own rollback bar when they have one (I5.7), with their
        hidden items and open folders laid over (I5.5). Folder mode, or no person: `_read`."""
        view = await self._person_view(d, tab)
        if view is None or view.rollback is None:
            pub, engine_s = await self._read(d, tab)
        else:
            pub, engine_s = await self._read_at(d, tab, view.rollback)
        return pub.for_view(view), engine_s

    async def _read_at(self, d, tab, index):
        """Hosted (I5.7): (`tab` built from features[:index] as a _Published, seconds in the engine). Like `_read`:
        while another call holds the session lock this is the cached build at the last published revision, if
        there is one; otherwise the tab is published and its build at `index` read from `d.at_cache`, keyed by
        (tab, revision, index), or asked of the engine (`outputs_at`) and cached."""
        from .hosted import view as V
        if d.at_cache is None:
            d.at_cache = V.AtCache()
        cache = d.at_cache

        def cached():
            held = d.published.get(tab)
            return None if held is None else cache.get(tab, held.out.revision, index)
        hit = cached()
        if hit is not None and d.lock.locked():
            return hit, 0.0

        def work():
            if not d.lock.acquire(blocking=False):
                held = cached()
                if held is not None:
                    return held, 0.0
                d.lock.acquire()
            try:
                t0 = time.perf_counter()
                revision = d.publish(tab).out.revision
                made = cache.get(tab, revision, index)
                if made is None:
                    made = _Published(V.session_outputs_at(d.session, tab, index))
                    cache.put(tab, revision, index, made)
                return made, time.perf_counter() - t0
            finally:
                d.lock.release()
        return await self._off_loop(work)

    # ------------------------------------------------------------------ Documents: list, create, open, close
    def _list_documents(self):
        """Pool thread. [{id, name, modified, holder, open, missing}] -- from the registry on a Documents root, the
        one Document on a single-Document server. `holder` is the lock file's holder or null."""
        rows = []
        if self.registry is not None:
            for r in self.registry.list_documents():
                folder = None if r["missing"] else r["path"]
                rows.append({"id": r["id"], "name": r["name"], "folder": folder, "missing": r["missing"]})
        else:
            d = self._single
            rows = [{"id": d.id, "name": d.name, "folder": d.folder, "missing": False}] if d is not None else []
        out = []
        autosaves = AS.index(self.data_dir) if self.data_dir is not None else {}
        for r in rows:
            try:
                h = doc_lock.holder(r["folder"], self.lock_timeout) if r["folder"] else None
            except OSError:
                h = None
            mine = self.docs.get(r["id"])
            found = AS.recoverable(autosaves.get(r["id"], []), h, self._own_instance(mine) if mine is not None else None)
            out.append({"id": r["id"], "name": r["name"], "modified": _modified(r["folder"]) if r["folder"] else None,
                        "holder": _holder_json(h), "open": r["id"] in self.docs or r["id"] in self._closing,
                        "missing": r["missing"],
                        "thumbnail": doc_thumbs.stamp(self.data_dir, r["id"]) if self.data_dir is not None else None,
                        "autosave": {"time": found[-1].time, "count": len(found)} if found else None})
        return out

    def _list_hosted(self, person):
        """Pool thread. The hosted Documents `person` may view, with their role (I2.3): the folder-mode row shape,
        with no lock holder."""
        live = {split_key(k)[0] for k in (*self.docs, *self._closing)}     # a Document is open on any Workspace
        return [{**r, "holder": None, "open": r["id"] in live, "missing": False, "autosave": None, "thumbnail": None}
                for r in self.hosted.list(person)]

    async def _hosted_create(self, body):
        from .session import SessionError
        try:
            doc_id, name = await self._off_loop(self.hosted.create, body.get("name"), _PERSON.get())
        except SessionError as e:
            return self._fail(400, str(e))
        return self._json(201, {"id": doc_id, "name": name})

    async def _hosted_rename(self, doc_id, body):
        """POST /documents/<id>/rename {"name"}: one Microversion on the Document's Workspace; 200 {"id", "name"}."""
        from .session import SessionError
        from .hosted.store_pg import HeadMoved
        async with self._open_lock:
            if not await self._off_loop(self.hosted.exists, doc_id):
                return self._fail(404, "not found")
            d = self.docs.get(doc_id)
            me = _PERSON.get()
            try:
                if d is None:
                    name = await self._off_loop(self.hosted.rename, doc_id, body.get("name"), me)
                else:                                            # through the open session's store, then its name
                    def renamed():
                        name = self.hosted.rename(doc_id, body.get("name"), me, d.session.store)
                        d.session.set_document_name(name)
                        return name
                    name = await self._in_session(d, renamed)
            except SessionError as e:
                return self._fail(400, str(e))
            except HeadMoved:
                return self._fail(409, "the Document changed while it was renamed; try again")
            for other in [o for o in self.docs.values() if o.id == doc_id and o is not d and at_of(o.workspace) is None]:
                await self._in_session(other, lambda s=other.session: s.set_document_name(name))
        return self._json(200, {"id": doc_id, "name": name})

    async def _history(self, doc_id, request):
        """GET /documents/<id>/history (hosted, view; hosted/timeline.py): a page of the Workspace's Microversions."""
        from .hosted import timeline as T
        try:
            out = await self._off_loop(T.history, self.hosted._connect, self.hosted._blobs, *split_key(doc_id),
                                       request.query.get("before"), request.query.get("limit"))
        except T.Invalid as e:
            return self._fail(400, str(e))
        except T.NotFound as e:
            return self._fail(404, str(e))
        return self._json(200, out)

    async def _restore(self, doc_id, body, request):
        """POST /documents/<id>/restore {"workspace", "microversion"} (hosted, edit): write that Microversion's tabs
        and manifest back as one Microversion of kind restore (hosted/timeline.py), through the open session when
        there is one. 200 {"microversion"} or {"unchanged": true}; 409 claimed while anyone holds a claim or a sketch
        draft in a tab it would change."""
        from .hosted import timeline as T
        from .hosted.store_pg import HeadMoved
        document, workspace = split_key(doc_id)
        workspace, target = body.get("workspace", workspace), body.get("microversion")
        if set(body) - {"workspace", "microversion"} or not isinstance(target, str) \
                or not isinstance(workspace, str) or _WORKSPACE.fullmatch(workspace) is None:
            return self._fail(400, "body must be {microversion, workspace (optional)}")
        async with self._open_lock:                          # no open or close of the session meanwhile
            if not await self._off_loop(self.hosted.workspace_exists, document, workspace):
                return self._fail(404, "not found")
            d = self.docs.get(session_key(document, workspace))
            try:
                if d is not None:
                    return await self._restore_open(d, target, request)
                holder = await self._off_loop(self.hosted.lease.take, document, workspace)
                if holder is not None:
                    return self._fail(409, f"the Document is open on another host: {holder}", holder=holder)
                try:
                    return await self._restore_closed(document, workspace, target)
                finally:
                    await self._off_loop(self._release_lease, session_key(document, workspace))
            except T.NotFound as e:
                return self._fail(404, str(e))
            except HeadMoved:
                return self._fail(409, "the Document changed while it was restored; try again")

    async def _restore_closed(self, document, workspace, target):
        from .hosted import timeline as T
        from .hosted.microversions import write_whole
        from .hosted.store_pg import PostgresStore
        store = PostgresStore(self.hosted._connect, self.hosted._blobs, document, workspace)
        try:
            plan = await self._off_loop(T.plan_restore, store, target)
            if plan is None:
                return self._json(200, {"unchanged": True})
            holders = await self._holders(document, workspace, plan.affected)
            if holders:
                return self._json(409, {"error": "claimed", "holders": holders})
            mv = await self._off_loop(functools.partial(
                write_whole, store, plan.tabs, plan.manifest, ops=plan.ops, person=_PERSON.get().id,
                summary=plan.summary, kind="restore"))
        finally:
            store.close()
        return self._json(200, {"microversion": str(mv)})

    async def _restore_open(self, d, target, request):
        """`_restore` on the open session `d`, then the usual `changed` and `tabs` pushes."""
        from .hosted import timeline as T
        me = _PERSON.get()

        def look():
            d.check_writable()
            return T.plan_restore(d.session.store, target)

        def apply(checked):
            d.check_writable()
            try:
                plan = T.plan_restore(d.session.store, target)       # the head may have moved since `look`
                if plan is None or not plan.affected <= checked:
                    return None
                mv, reopened = d.session.write_whole(plan.tabs, plan.manifest, ops=plan.ops, person=me.id,
                                                     summary=plan.summary, kind="restore")
                d.seq += 1
                d.refresh_tab_ids()
                return mv, reopened, self._tab_view(d, reopened)
            except BaseException:
                self._republish(d)
                raise

        done = None
        while done is None:                                  # again only when an edit widened what would change
            plan = await self._in_session(d, look)
            if plan is None:
                return self._json(200, {"unchanged": True})
            holders = await self._holders(d.id, d.workspace, plan.affected)
            if holders:
                return self._json(409, {"error": "claimed", "holders": holders})
            done = await self._in_session(d, functools.partial(apply, plan.affected))
        mv, reopened, tabs = done
        self._arm_burst(d)
        client = request.headers.get("X-Client-Id")
        await self._announce(d, {"type": "changed", "document": d.id,
                                 "client": client if client and _CLIENT_ID.match(client) else None, "base": None,
                                 "rebuilt": reopened,
                                 "revisions": {t["id"]: t["revision"] for t in tabs if t["id"] in reopened},
                                 "saved": []}, tabs)
        return self._json(200, {"microversion": str(mv)})

    async def _holders(self, document, workspace, tabs):
        """[{"person", "name"}] of whoever holds a Feature claim, an open sketch or a sketch draft in one of `tabs`."""
        self.claims.sweep()
        found = [c.holder() for c in self.claims.held.values()
                 if c.key[:2] == (document, workspace) and c.key[2] in tabs]
        key = session_key(document, workspace)
        for client in list(self.clients.ids()):
            entry = self.clients.get(client)
            sk = entry.data.get("sketch") if entry is not None and entry.data else None
            if sk is not None and sk.key == key and sk.tab in tabs:
                person = getattr(sk, "person", None)
                found.append({"person": None if person is None else str(person.id),
                              "name": None if person is None else person.name})
        drafts = self._drafts()
        if drafts is not None:
            found += await self._off_loop(drafts.holders, document, workspace, tabs)
        return list({h["person"]: h for h in found}.values())

    async def _shares(self, doc_id, body):
        """GET /documents/<id>/shares (view) and PUT (share; `body` is the new grant list), I2.4: 200
        {"owner", "grants"}. After a PUT a socket whose person lost view stops getting the Document's pushes."""
        from .hosted.access import Denied
        document = split_key(doc_id)[0]
        try:
            if body is None:
                out = await self._off_loop(self.hosted.shares, document)
            else:
                out = await self._off_loop(self.hosted.set_shares, _PERSON.get(), document, body)
        except Denied as e:
            return self._fail(e.status, str(e))
        if body is not None:
            await self._drop_unviewed()
        return self._json(200, out)

    async def _versions(self, route, doc_id, version_id, body):
        """GET /documents/<id>/versions, POST of the same (201) and GET .../versions/<vid>."""
        from .hosted.access import Denied
        document = split_key(doc_id)[0]
        try:
            if route == "versions.add":
                return self._json(201, await self._off_loop(self.hosted.create_version, _PERSON.get(), document, body))
            if route == "version":
                return self._json(200, await self._off_loop(self.hosted.version, document, version_id))
            if route == "version.studios":
                return await self._version_studios(document, version_id)
            return self._json(200, {"versions": await self._off_loop(self.hosted.versions, document)})
        except Denied as e:
            return self._fail(e.status, str(e))

    async def _version_studios(self, document, version_id):
        """GET /documents/<id>/versions/<vid>/studios (hosted, freeshape/hosted/cross_links.py). Opens no session."""
        from . import kernel as K
        from .hosted import cross_links
        version = await self._off_loop(self.hosted.version, document, version_id)
        try:
            studios = await self._off_loop(cross_links.version_studios, self.hosted.resolver, document,
                                           version["name"])
        except K.KernelError as e:
            return self._fail(409, str(e))
        return self._json(200, {"studios": studios})

    async def _compare(self, doc_id, request):
        """GET /documents/<id>/compare?old=<ref>&new=<ref> (freeshape/hosted/compare.py). Opens no session."""
        from .hosted.access import Denied
        try:
            return self._json(200, await self._off_loop(
                self.hosted.compare, split_key(doc_id)[0], request.query.get("old"), request.query.get("new")))
        except Denied as e:
            return self._fail(e.status, str(e))

    async def _merge(self, route, doc_id, body, request):
        """POST /documents/<id>/merge/preview and .../merge (freeshape/hosted/merge_routes.py)."""
        from .hosted import merge_routes
        client = request.headers.get("X-Client-Id")
        status, reply = await merge_routes.handle(
            self, route, split_key(doc_id)[0], body, _PERSON.get().id,
            client if client and _CLIENT_ID.match(client) else None)
        if status == 200:
            return self._json(200, reply)
        return self._fail(status, reply.pop("error"), **reply)

    async def _workspaces(self, verb, document, workspace_id, body):
        """The Workspace routes (freeshape/hosted/workspaces.py). A rename or delete holds `_open_lock` and is refused
        while this host has a session on the Workspace: the session's key holds its name."""
        from .hosted import workspaces
        from .hosted.access import Denied
        connect = self.hosted._connect
        try:
            if verb == "list":
                return self._json(200, {"workspaces": await self._off_loop(workspaces.listed, connect, document)})
            if verb == "create":
                return self._json(201, await self._off_loop(workspaces.create, connect, _PERSON.get(), document, body))
            async with self._open_lock:
                name = await self._off_loop(workspaces.changeable, connect, document, workspace_id)
                key = session_key(document, name)
                if key in self.docs or key in self._closing:
                    return self._fail(409, "the Workspace is open; close it first")
                if verb == "rename":
                    return self._json(200, await self._off_loop(
                        workspaces.rename, connect, self.hosted.lease, document, workspace_id, body))
                await self._off_loop(workspaces.delete, connect, self.hosted.lease, document, workspace_id)
        except Denied as e:
            return self._fail(e.status, str(e))
        return self._json(200, {"deleted": workspace_id})

    async def _teams(self, verb, team, body):
        """The admin team routes (I2.4; the caller is checked in `_respond`): list, create, members, delete."""
        from .hosted.access import Denied
        try:
            if verb == "list":
                return self._json(200, {"teams": await self._off_loop(self.hosted.teams)})
            if verb == "create":
                return self._json(201, await self._off_loop(self.hosted.create_team, body.get("name")))
            if verb == "members":
                out = await self._off_loop(self.hosted.set_team_members, team, body)
            else:
                out = {"deleted": team}
                await self._off_loop(self.hosted.delete_team, team)
        except Denied as e:
            return self._fail(e.status, str(e))
        if verb in ("members", "delete"):
            await self._drop_unviewed()                          # a team's members may have lost view somewhere
        return self._json(200, out)

    async def _drop_unviewed(self):
        """Hosted: after grants or teams changed, take every Document a socket's person may no longer view out of that
        socket's subscriptions and send it `closed` with the reason "access removed" (I2.4)."""
        for ws, subs in list(self._subs.items()):
            person = self._ws_person.get(ws)
            for key in sorted(subs):
                doc = split_key(key)[0]
                try:
                    await self._off_loop(self.hosted.check, person, "view", doc)
                except Exception:                                # noqa: BLE001  (a refusal, or the database is down)
                    subs.discard(key)
                    self._presence.leave(key, ws)
                    await self._push(ws, {"type": "closed", "document": doc, "workspace": split_key(key)[1],
                                          "reason": "access removed"})
                    if key in self.docs:
                        self._arm_idle(self.docs[key])

    async def _hosted_delete(self, doc_id):
        """DELETE /documents/<id>: mark it deleted, close its open session and its clients ("deleted"); 200
        {"deleted": id}. Nothing is removed from the database."""
        async with self._open_lock:
            if not await self._off_loop(self.hosted.delete, doc_id):
                return self._fail(404, "not found")
            for d in [d for d in self.docs.values() if d.id == doc_id]:      # every Workspace of it (I1.10)
                await self._release_document(d, reason="deleted")
        return self._json(200, {"deleted": doc_id})

    def _has_document(self, doc_id):
        """Pool thread. Whether `doc_id` is a Document of this server: an open one (the single Document is one), or
        one the registry lists."""
        return doc_id in self.docs or self._known(doc_id)

    async def _thumbnail(self, doc_id, request, put):
        """GET and POST /documents/<id>/thumbnail: the home-page picture of a Document (freeshape/doc_thumbs.py). The
        id is checked against the Documents this server has and is never part of a path."""
        if not await self._off_loop(self._has_document, doc_id):
            return self._fail(404, "not found")
        if not put:
            data = await self._off_loop(doc_thumbs.read, self.data_dir, split_key(doc_id)[0]) \
                if self.data_dir is not None else None
            if data is None:
                return self._fail(404, "not found")
            # a URL that names the stamp never changes what it answers; one that does not is asked for again each time
            cache = "private, max-age=31536000, immutable" if request.query.get("v") else "no-store"
            return self._send(200, data, "image/png", [("Cache-Control", cache)])
        if self.data_dir is None:
            return self._fail(409, "this server has no data folder to keep pictures in")
        ctype = (request.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "image/png":
            return self._fail(415, "Content-Type must be image/png")
        raw = request.headers.get("Content-Length")
        if request.headers.get("Transfer-Encoding") is not None or raw is None:
            return self._fail(411, "Content-Length is required")
        raw = raw.strip()
        if not raw.isascii() or not raw.isdigit():
            return self._fail(400, "Content-Length is not a number")
        n = int(raw)
        if n > doc_thumbs.MAX_BYTES:                             # refused before the body is read
            return self._fail(413, f"body over {doc_thumbs.MAX_BYTES} bytes")
        try:
            data = await asyncio.wait_for(request.content.readexactly(n), BODY_DEADLINE) if n else b""
        except asyncio.TimeoutError:
            return self._fail(408, "request body too slow")
        except asyncio.IncompleteReadError:
            return self._fail(400, "body shorter than Content-Length")
        try:
            stamp = await self._off_loop(doc_thumbs.write, self.data_dir, split_key(doc_id)[0], data)
        except doc_thumbs.NotAPicture as e:
            return self._fail(415, str(e))
        return self._json(200, {"thumbnail": stamp})

    async def _create_document(self, body):
        if self.hosted is not None:
            return await self._hosted_create(body)
        if self.registry is None:
            return self._fail(409, "this server serves a single Document; it cannot create another")
        try:
            stem = folder_name_for(body.get("name"))
        except ValueError as e:
            return self._fail(400, str(e))
        name = body["name"].strip()
        doc_id = await self._off_loop(self._make_document, stem, name)
        return self._json(201, {"id": doc_id, "name": name})

    def _make_document(self, stem, name):
        """Pool thread. Make `<root>/<stem>` (or `<stem> 2`, ...) as a new Document with one empty Part Studio and
        register it; return its id. The folder is made with `os.mkdir`, so one that exists is never reused, and
        its real path must sit directly under the root."""
        from . import doc_folder
        with self._create_lock:
            os.makedirs(self.root, exist_ok=True)
            for n in range(1, 1000):
                leaf = stem if n == 1 else f"{stem} {n}"
                path = os.path.join(self.root, leaf)
                try:
                    os.mkdir(path)
                except FileExistsError:
                    continue
                if os.path.dirname(os.path.realpath(path)) != self.root:
                    os.rmdir(path)
                    raise self.session_error("the Document folder would be outside the Documents folder")
                break
            else:
                raise self.session_error("too many Documents with that name")
            fd = doc_folder.FolderDocument.create(path, name, registry=self.registry)
            fd.add_tab("studio", "Part Studio 1")
            fd.save()
            if self.registry.trusted_path(fd.id) is None:
                raise self.session_error("the new Document could not be recorded in the registry")
            return fd.id

    async def _open_document(self, doc_id, by_job=False):
        """POST /documents/<id>/open. Opens the Document's session and takes the lock as `browser`; when the lock
        is held elsewhere the Document opens read-only. Opening an open Document answers 200 again. `by_job`: a
        landing Import job opens it (`_land` closes it again unless someone else opens it meanwhile)."""
        t0, stages = time.perf_counter(), []
        async with self._open_lock:
            d = self.docs.get(doc_id)
            if d is None:
                blocker = self._open_refusal(self.docs, doc_id, self.max_open)
                if blocker is not None:
                    why = (f"another Document is open: {blocker.name!r} ({blocker.id}); close it first"
                           if self.max_open == 1 else
                           f"the limit of {self.max_open} open Documents is reached (--max-open); close one first")
                    return self._fail(409, why, open={"id": blocker.id, "name": blocker.name}, limit=self.max_open)
                if self.registry is None and self.hosted is None:
                    return self._fail(404, "not found")
                if self.hosted is not None:                      # a row of the database, no folder
                    folder, found = None, await self._off_loop(self._known, doc_id)
                else:
                    folder = await self._off_loop(self.registry.trusted_path, doc_id)
                    found = folder is not None
                if not found:
                    return self._fail(404, "not found")
                placed = self.hosted is not None and at_of(split_key(doc_id)[1]) is None
                if placed:                                       # I7.1: one host at a time has a (Document, Workspace) open
                    holder = await self._off_loop(self.hosted.lease.take, *split_key(doc_id))
                    if holder is not None:
                        return self._fail(409, f"the Document is open on another host: {holder}", holder=holder)
                try:
                    d = await self._off_loop(self._start_document, doc_id, folder)
                except BaseException:
                    if placed:                                   # an at-session takes no lease: any host may read
                        await self._off_loop(self._release_lease, doc_id)
                    raise
                stages = d.opened
                d.job_opened = by_job
                self.docs[doc_id] = d
                self.closed_reasons.pop(doc_id, None)
                self._start_refresh(d)
                if placed:
                    d.leased = True
                    d.lease_task = asyncio.get_running_loop().create_task(self._lease_loop(d))
            elif not by_job:
                d.job_opened = False                             # someone opened it: it stays open
            self._arm_idle(d)                                    # nobody is connected to it yet
        t1 = time.perf_counter()
        try:
            tabs, offer = await self._off_loop(self._tabs_now, d, lambda: self._offer(d))
        finally:
            if stages:                                           # this call opened it: load the tabs now (I3.2)
                self._start_loading(d)
        state = await self._off_loop(d.lock_state)
        if stages:                                               # this call opened it: one timing line (F42)
            stages = stages + [("tabs", time.perf_counter() - t1)]
            _log(f"open {_clean(doc_id)} {_ms(time.perf_counter() - t0)} ms: "
                 + " ".join(f"{name}={_ms(s)}" for name, s in stages) + f" (ms; {len(tabs)} tabs)")
        role = {}
        if self.hosted is not None:                              # I2.5: the client disables edits for "view"
            role = {"role": await self._off_loop(self.hosted.role, _PERSON.get(), split_key(doc_id)[0])}
        at = {} if d.at is None else {"at": d.at}
        return self._json(200, {"document": {"id": d.id, "name": d.name}, **self._ws_field(d), **at, "tabs": tabs,
                                "autosave": offer, **role, **state},
                          [("Server-Timing", _server_timing(stages))] if stages else ())

    def _start_document(self, doc_id, folder):
        """Pool thread. Take the lock, then start the session (so it reads what the last holder saved)."""
        file_lock, holder = None, None
        t0 = time.perf_counter()
        doc_id, workspace = split_key(doc_id)                    # the key of the session (I1.10)
        if self.hosted is None:                                  # hosted: no lock file, the database is the authority
            try:
                file_lock = doc_lock.acquire(folder, LOCK_PROGRAM, self.lock_timeout)
            except doc_lock.LockHeld as e:
                holder = e.holder
        lock_s = time.perf_counter() - t0
        if self.hosted is None and folder is not None and holder is None:   # I3.6: display-cache/ stays under its cap
            try:
                gone, freed = blobstore.BlobStore(os.path.join(folder, "display-cache")).trim(_display_cache_cap())
                if gone:
                    _log(f"display-cache of {_clean(doc_id)}: dropped {gone} least recently used entries ({freed} bytes)")
            except (OSError, blobstore.BlobError):
                pass
        lazy = {"defer": True, "load_delay": _tab_load_delay()}     # I3.2: the tabs load after the open answers
        try:
            session = (self.hosted.session(doc_id, folder, workspace, **lazy) if self.hosted is not None
                       else self.session_factory(doc_id, folder, **lazy))
        except BaseException:
            if file_lock is not None:
                file_lock.release()
            raise
        d = _Open(doc_id, folder, session, file_lock, holder, workspace=workspace)
        d.opened = open_stages(lock_s, getattr(session, "open_timing", None) or {})
        d.loading = True
        return d

    async def _close_document(self, doc_id, discard=False, client=None):
        """POST /documents/<id>/close: autosave what is not saved (or, with {"discard": true}, remove this server's
        autosave of it), stop the refresh, release the lock, close the session, tell the sockets. Hosted with a
        `client`: only that client leaves, and the session closes when nobody else is on it (`_leave_document`)."""
        async with self._open_lock:
            d = self.docs.get(doc_id)
            if d is None:
                if self.registry is not None and await self._off_loop(self._known, doc_id):
                    return self._json(200, {"closed": False})   # already closed: closing is idempotent
                return self._fail(404, "not found")
            if d.single:
                return self._fail(409, "this server serves a single Document; it stays open")
            if client is not None and self.hosted is not None:
                await self._leave_document(d, client)
                if self._others_on(d, client):
                    return self._json(200, {"closed": False, "open_for_others": True})
            await self._release_document(d, discard=discard)
        return self._json(200, {"closed": True})

    def _others_on(self, d, client):
        """Whether a client other than `client` is on session `d`: a socket subscribed to it, or an open dialog or
        sketch of that client on it."""
        if any(d.key in subs and self._sockets.get(ws) != client for ws, subs in self._subs.items()):
            return True
        for c in self.clients.ids():
            data = self.clients.get(c).data or {}
            if c == client:
                continue
            sk = data.get("sketch")
            if sk is not None and sk.key == d.key:
                return True
            if any(doc == d.key for name in ("dialogs", "mate_dialogs", "relation_dialogs")
                   for doc, _ in (data.get(name) or {}).values()):
                return True
        return False

    async def _leave_document(self, d, client):
        """`_open_lock` held, hosted. End `client`'s stake in session `d`: unsubscribe its sockets (presence leaves
        with them), release its claims on it, forget its dialogs, and commit its own open sketch on `d` as its holder,
        deleting the draft, as a client expiry does (I4.4); other clients' sketches are left alone."""
        for ws in [ws for ws, c in self._sockets.items() if c == client and d.key in self._subs.get(ws, ())]:
            self._subs[ws].discard(d.key)
            self._presence.leave(d.key, ws)
        if self.claims is not None:
            self.claims.release_client_in(client, d.id, d.workspace)
        entry = self.clients.get(client)
        data = (entry.data if entry is not None else None) or {}
        for did in [k for k, (doc, _) in (data.get("dialogs") or {}).items() if doc == d.key]:
            del data["dialogs"][did]
        mates = [(doc, tab, did) for did, (doc, tab) in list((data.get("mate_dialogs") or {}).items()) if doc == d.key]
        rels = [(doc, tab, did) for did, (doc, tab) in list((data.get("relation_dialogs") or {}).items()) if doc == d.key]
        for _, _, did in mates:
            del data["mate_dialogs"][did]
        for _, _, did in rels:
            del data["relation_dialogs"][did]
        if mates:
            await self._close_mates(mates)
        if rels:
            await self._close_relations(rels)
        sk = data.get("sketch")
        if sk is not None and sk.key == d.key:
            del data["sketch"]
            await asyncio.wait({self._start_ending(sk, d, True)})     # I4.4: in the model before the close answers
        self._arm_idle(d)

    async def _release_document(self, d, discard=False, reason=None):
        """`_open_lock` held. Take `d` out of the table, tell its sockets (`closed`, with `reason` when given), then
        under the session lock: autosave unsaved changes (or remove this server's autosave when `discard`), release
        the lock file and close the session. The autosave is written before the lock goes."""
        self._stop_loading(d)
        self._stop_refresh(d)
        self._disarm_idle(d)
        task, d.lease_task = d.lease_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        self.docs.pop(d.key, None)
        self.drop_dialogs(d.key)
        if self.claims is not None:
            self.claims.release_session(d.id, d.workspace)       # I4.1
            await self._end_sketches(d, reason)                  # I4.4: hosted, committed (or kept as drafts)
        else:
            await self._keep_sketches(d)                         # I7.3: unfinished sketches go to the autosave
        self._closing.add(d.key)
        message = {"type": "closed", "document": d.id}
        if reason is not None:
            message["reason"] = reason
        await self._broadcast(message, d)
        for ws, subs in list(self._subs.items()):
            subs.discard(d.key)

        def shut():
            with d.lock:
                try:
                    if d.file_lock is not None and self.data_dir is not None:
                        if discard:
                            AS.remove(self.data_dir, d.file_lock.instance)
                        else:
                            self._final_autosave(d)
                    if d.file_lock is not None:
                        d.file_lock.release()
                finally:
                    d.published = {}
                    d.displays = {}
                    self._close_session(d.session)
                    if d.leased:
                        self._release_lease(d.key)           # last: the Document is free to open elsewhere now
        try:
            await self._off_loop(shut)
        finally:
            self._closing.discard(d.key)

    def _release_lease(self, key):
        """Pool thread. Delete this host's placement lease of session `key` (I7.1); trouble is logged, never raised: the
        lease expires by itself."""
        try:
            self.hosted.lease.release(*split_key(key))
        except Exception as e:                                   # noqa: BLE001
            _log(f"lease release for {_clean(key, 80)}: {type(e).__name__}: {_clean(str(e), 200)}")

    async def _lease_loop(self, d):
        """Renew `d`'s placement lease every heartbeat until the session closes (I7.1)."""
        while True:
            await asyncio.sleep(self.hosted.lease.heartbeat)
            if not await self._lease_beat(d):
                return

    async def _lease_beat(self, d):
        """One renewal of `d`'s lease. True while it is ours. When it is gone (it expired and another host took it) the
        session closes: the clients get `closed` with reason "lease lost". A database error is logged and retried."""
        try:
            ok = await self._off_loop(self.hosted.lease.renew, *split_key(d.key))
        except Exception as e:                                   # noqa: BLE001
            _log(f"lease renew for {_clean(d.key, 80)}: {type(e).__name__}: {_clean(str(e), 200)}")
            return True
        if ok:
            return True
        async with self._open_lock:
            if self.docs.get(d.key) is d:
                d.leased = False                                 # not ours: release must not delete the new holder's
                self.closed_reasons[d.key] = "lease lost"
                await self._release_document(d, reason="lease lost")
        return False

    def wait_loaded(self, key, timeout=120.0):
        """From any thread, for tests: wait until the background load of the open session `key` (I3.2) has finished and
        pushed its last `tabs`; True when it has (or `key` is not open), False after `timeout` seconds."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            d = self.docs.get(key)
            if d is None or not d.loading:
                return True
            time.sleep(0.02)
        return False

    def beat_leases_now(self, timeout=60.0):
        """Renew the placement lease of every open hosted Document now, as the heartbeat would; {key: still ours}. From
        any thread, for tests."""
        async def go():
            return {d.key: await self._lease_beat(d) for d in list(self.docs.values()) if d.leased}
        return asyncio.run_coroutine_threadsafe(go(), self._loop).result(timeout)

    async def _take_over(self, d):
        """POST /documents/<id>/take-over: take the lock whoever holds it, then reload the session from the folder
        (the old holder may have saved since this server read it). Does nothing when the lock is already ours."""
        if d.single and d.file_lock is None and not d.is_read_only():
            return self._json(200, {"read_only": False, "holder": None})     # no lock file in this server
        if d.folder is None:
            return self._fail(409, "this Document has no lock")

        def work():
            with d.lock:
                if not d.is_read_only() and d.file_lock is not None and d.file_lock.still_mine():
                    return False
                d.file_lock = doc_lock.take_over(d.folder, LOCK_PROGRAM, self.lock_timeout)
                old = d.session
                d.session = self.session_factory(d.id, d.folder)
                self._close_session(old)
                d.revisions = {}
                d.tabs_sig = None
                d.read_only = d.lost = False
                d.holder = None
                d.seq = d.written = 0
                self._republish(d)                  # reads get the old session's outputs until the new ones are in
                return True
        changed = await self._off_loop(work)
        if changed:
            self._stop_refresh(d)
            self._start_refresh(d)
            tabs = await self._in_session(d, lambda: self._tab_view(d))
            await self._announce_lock(d)
            await self._broadcast({"type": "tabs", "document": d.id, "tabs": tabs}, d)
        return self._json(200, {"read_only": False, "holder": None})

    # ------------------------------------------------------------------ edits, pushes
    def _edit_meta(self, client, base):
        """(client id or None, base revision or None) from an edit's header or field values; SessionError if bad."""
        if client is not None and (not isinstance(client, str) or _CLIENT_ID.match(client) is None):
            raise self.session_error("the client id must be 8..64 letters, digits, '_' or '-'")
        if base is not None:
            text = base.strip() if isinstance(base, str) else base
            if isinstance(text, str) and text.isascii() and text.isdigit() and len(text) <= 12:
                base = int(text)
            elif isinstance(text, int) and not isinstance(text, bool) and 0 <= text < 10 ** 12:
                base = text
            else:
                raise self.session_error("the base revision must be a non-negative integer")
        return client, base

    def _tab_view(self, d, rebuilt=(), publish=True):
        """Document's session lock held. session.tabs() with each tab's "revision" (None when unknown); the
        `rebuilt` tabs are read and published again, the others' revisions come from the cache. The tabs that consume
        a rebuilt one and were not rebuilt themselves are no longer published. `publish=False` (I4.4: an Import job
        landing) publishes no rebuilt tab either: its revision comes from the worker's state, which meshes nothing,
        and its next read asks the engine."""
        tabs = d.session.tabs()
        if rebuilt:
            # a tab that consumes a rebuilt one can answer differently without having been rebuilt (session.consumers):
            # what was published for it is dropped, so its next read asks the engine and never gives the older outputs
            try:
                stale = d.session.consumers(rebuilt)
            except Exception:                                    # noqa: BLE001  (not knowing them: any tab may be one)
                stale = set(d.published)
            for tid in stale.difference(rebuilt):
                d.published.pop(tid, None)
        for t in tabs:
            tid = t["id"]
            if t["state"] == "loading":     # I3.2: no model yet; reading its outputs would load it here
                d.revisions.pop(tid, None)
                d.published.pop(tid, None)
                t["revision"] = None
                continue
            down = t["state"] in ("failed", "crashed")
            if down:                        # the next read asks the engine, which restarts a dead worker or refuses
                d.published.pop(tid, None)
            if tid in rebuilt or tid not in d.revisions:
                try:
                    if down:
                        d.revisions[tid] = None
                    elif tid not in rebuilt:
                        d.revisions[tid] = d.session.revision(tid)    # I3.4, I3.5: a tab seen first is not built, so not meshed
                    elif not publish:
                        d.published.pop(tid, None)
                        d.revisions[tid] = d.session.revision(tid)
                    else:
                        d.revisions[tid] = d.publish(tid).out.revision
                except Exception:                                # noqa: BLE001  (a tab that cannot answer has none)
                    d.revisions[tid] = None
                    d.published.pop(tid, None)
            t["revision"] = d.revisions.get(tid)
        d.tab_list = [dict(t) for t in tabs]
        return tabs

    def _tabs_now(self, d, also=None):
        """Pool thread. (the tab list with revisions, `also()` or None), both under the session lock. While the tabs
        load in the background (I3.2) the list never waits: when the lock is held it is the last list built, and
        `also` gives what it gave last (`d.offer`; only the open reply passes one)."""
        if not d.lock.acquire(blocking=not d.loading):
            return [dict(t) for t in d.tab_list], (d.offer if also is not None else None)
        try:
            tabs = self._tab_view(d)
            if also is None:
                return tabs, None
            d.offer = also()
            return tabs, d.offer
        finally:
            d.lock.release()

    def _start_loading(self, d):
        """Start the background load of `d`'s tabs (I3.2), once."""
        if d.loader is None and d.loading:
            d.loader = asyncio.get_running_loop().create_task(self._load_tabs(d))

    async def _load_tabs(self, d):
        """Open `d`'s loading tabs one at a time in open order, each under the session lock so other calls get the lock
        between tabs, and push `tabs` when the states move. A route that needed a tab sooner has loaded it already
        (session._need_open); this skips it. Ends when every tab has loaded or the Document closes."""
        t0, count = time.perf_counter(), 0

        def step():
            with d.lock:
                tid = d.session.next_pending()
                if tid is not None:
                    d.session.load_tab(tid)
                return tid, self._tab_view(d)
        try:
            while self.docs.get(d.key) is d:
                tid, tabs = await self._off_loop(step)
                await self._push_tabs(d, tabs)
                if tid is None:                                  # one timing line, as the open's (F42)
                    timing = {"tabs": list(getattr(d.session, "open_timing", {}).get("tabs", []))}
                    stages = open_stages(0.0, timing)[2:]        # worker, load, outputs: lock and read were the open's
                    _log(f"loaded {_clean(d.key, 80)} {_ms(time.perf_counter() - t0)} ms: "
                         + " ".join(f"{name}={_ms(sec)}" for name, sec in stages) + f" (ms; {count} tabs)")
                    break
                count += 1
        except Exception as e:                                   # noqa: BLE001  (closed under it, or a session fault)
            if self.docs.get(d.key) is d:
                _log(f"background load of {_clean(d.key, 80)}: {type(e).__name__}: {_clean(str(e), 200)}")
        finally:
            d.loading = False
            d.loader = None
            # The client expiry counts from when the Document is ready, not from the last re-arm during the load
            # (`_idle_fire`), which may be about to run out: a client gets the whole expiry to connect after a load.
            if self.docs.get(d.key) is d and d.idle is not None:
                self._arm_idle(d)

    def _stop_loading(self, d):
        """Stop `d`'s background load for a close: a load waiting to start refuses, and the task is cancelled (a tab
        already opening in its worker finishes; the close takes the session lock after it)."""
        try:
            d.session.cancel_loading()
        except AttributeError:                                   # a session made by a test without it
            pass
        task, d.loader = d.loader, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        d.loading = False

    async def _push_tabs(self, d, tabs):
        """Push `tabs` to `d`'s sockets when a state, error or dirty flag moved since the last push."""
        sig = json.dumps([{k: v for k, v in t.items() if k != "revision"} for t in tabs], sort_keys=True)
        if sig != d.tabs_sig:
            d.tabs_sig = sig
            await self._broadcast({"type": "tabs", "document": d.id, "tabs": tabs}, d)

    def _republish(self, d):
        """Document's session lock held. Read and publish every tab again: for a change that does not say all it
        rebuilt, or that failed and may have applied in part."""
        try:
            d.refresh_tab_ids()
            self._tab_view(d, d.tab_ids)
        except Exception as e:                                   # noqa: BLE001  (never hides the change's own error)
            d.published = {}                                     # the next read of each tab waits and asks again
            _log(f"could not publish {_clean(d.id, 16)}: {type(e).__name__}: {_clean(str(e), 200)}")

    async def _edit(self, d, tab, edit, client, base, reply=None, publish=True):
        """Apply one edit, record who made it, push `changed` (and `tabs` when states moved); the rebuilt ids.
        `reply` (a dict, optional): for an Assembly's move_to (and a move_begin that moves, and move_end, which
        finishes the last move) it gets "placements", {instance id: 4x4} of only the instances the move changed (F17),
        so a drag can be drawn from the edit's answer without fetching the outputs; and "travel" when the move carried
        a typed amount. Hosted (I7.5): submit_edit returns only after the Microversion's transaction has committed,
        and nothing below (`changed`, the HTTP reply, the socket's `edited`) is sent before that, so an acknowledged
        edit is durable. `publish=False`: the rebuilt tabs' outputs are not built now (`_tab_view`), so the edit meshes
        nothing until someone reads them (I4.4)."""
        from .hosted import view as V
        moving = reply is not None and isinstance(edit, dict) and (
            edit.get("op") in ("move_to", "move_end")
            or (edit.get("op") == "move_begin" and any(k in edit for k in ("T", "point", "turn", "slide"))))
        me = _PERSON.get()                                       # I2.2: the Microversion's person (hosted only)
        notices = []                                             # I3.4: (person id, overwritten message)
        if me is not None and self.hosted is not None and _view_edit(edit):
            return await self._view_edit(d, tab, edit, me, client)
        if me is not None and self.hosted is not None and isinstance(edit, list) and \
                any(isinstance(e, dict) and e.get("op") == "set_rollback" for e in edit):
            from .session import SessionError                    # I5.7: the shared bar never moves in hosted mode
            raise SessionError("set_rollback moves only your own rollback bar: send it alone or with view edits")
        if me is not None and self.hosted is not None and isinstance(edit, dict) and edit.get("op") in ("undo", "redo"):
            return await self._hosted_undo(d, edit["op"], me, client, base, reply)
        if me is not None and self.hosted is not None:
            await self._check_link_view(d, tab, edit)
        placing = None                                           # I5.8: the person's View when adding a feature
        if me is not None and self.hosted is not None and V.adds_feature(edit):
            placing = await self._person_view(d, tab)
        moved = None

        def work():
            nonlocal edit, moved
            d.check_writable()
            try:
                if placing is not None:                          # I5.8: at the person's bar, read with the lock held
                    edit, moved = V.place_adds(edit, placing, d.session.outputs(tab))
                before = _placements(d.session.outputs(tab)) if moving else None
                extra = () if me is None else (me.id,)        # I2.2: the person; I3.3: a list is one batch
                rebuilt = (d.session.submit_edits(tab, edit, *extra) if isinstance(edit, list)
                           else d.session.submit_edit(tab, edit, *extra))
                d.seq += 1
                if moving:
                    out = d.session.outputs(tab)
                    after = _placements(out)
                    if edit.get("op") != "move_end" and getattr(out, "travel", None) is not None:
                        reply["travel"] = float(out.travel)  # a typed amount: how much of it the mates allowed
                    changed = {k: T for k, T in after.items()
                               if k not in before or not _same_placement(before[k], T)}
                    if changed or edit.get("op") != "move_end":  # a move_end that had nothing to finish says nothing
                        reply["placements"] = changed
                # a circular link leaves `rebuilt` short of the tabs that now report it: read them all
                view = self._tab_view(d, d.tab_ids if d.session.cycle else rebuilt, publish)
                if getattr(d.session, "hosted", False):
                    from .hosted.notices import overwritten
                    notices.extend(overwritten(d.session, base, d.revisions.get(tab), me))
                return rebuilt, view
            except BaseException:
                self._republish(d)
                raise
        t0 = time.perf_counter()
        try:
            rebuilt, tabs = await self._in_session(d, work)
        except DocumentLocked:
            if d.lost:
                await self._lost(d)
            raise
        if placing is not None and moved != placing.rollback:  # I5.8: the bar moves past the new feature
            await self._off_loop(V.save, self.hosted._connect, me.id, d.id, d.workspace, tab,
                                 V.with_rollback(placing, moved))
        if self.edit_seconds is not None:                        # I7.3: hosted only
            took = time.perf_counter() - t0
            self.edit_seconds.observe(took)
            _log("edit", document=d.id, workspace=d.workspace,
                 status=200, ms=round(took * 1000, 1))
        self._arm_burst(d)
        revisions = {t["id"]: t["revision"] for t in tabs if t["id"] in rebuilt}
        entry = self.clients.get(client) if client else None
        if entry is not None:
            entry.last_edit = {"document": d.id, "tab": tab, "base": base, "revision": revisions.get(tab)}
        await self._announce(d, {"type": "changed", "document": d.id, "client": client, "base": base,
                                 "rebuilt": rebuilt, "revisions": revisions, "saved": []}, tabs)
        for person, message in notices:
            await self._push_person(d, person, message)
        return rebuilt

    async def _hosted_undo(self, d, verb, me, client, base, reply):
        """Hosted (I5.4, freeshape/hosted/undo.py): {"op": "undo" | "redo"} reverts or re-makes the person's own last
        edit in the Workspace (whichever tab it was on) as a new Microversion by them. Everyone hears `changed`; the
        person's own sockets hear {"type": "undone", applied, skipped, ...}, which is also put in `reply`. Nothing to
        undo is a 400 naming the person."""
        from .hosted import undo as U

        def work():
            d.check_writable()
            try:
                out = (U.undo if verb == "undo" else U.redo)(d.session, me.id)
                d.seq += 1
                d.refresh_tab_ids()                      # a merge taken back can add or remove tabs
                return out, self._tab_view(d, d.tab_ids if d.session.cycle else out["rebuilt"])
            except BaseException:
                self._republish(d)
                raise
        try:
            out, tabs = await self._in_session(d, work)
        except DocumentLocked:
            if d.lost:
                await self._lost(d)
            raise
        rebuilt = out.pop("rebuilt")
        self._arm_burst(d)
        revisions = {t["id"]: t["revision"] for t in tabs if t["id"] in rebuilt}
        await self._announce(d, {"type": "changed", "document": d.id, "client": client, "base": base,
                                 "rebuilt": rebuilt, "revisions": revisions, "saved": []}, tabs)
        msg = {**out, "document": d.id, "client": client, **self._ws_field(d)}
        text = json.dumps(msg)
        mine = [ws for ws in self._sockets if d.key in self._subs.get(ws, ()) and
                getattr(self._ws_person.get(ws), "id", None) == me.id]
        await asyncio.gather(*(ws.send_str(text) for ws in mine), return_exceptions=True)
        if reply is not None:
            reply.update(msg)
        return rebuilt

    async def _check_link_view(self, d, tab, edit):
        """Hosted (I6.2): an edit that creates or changes a link to another Document needs view on that Document, or it
        is refused (LinkRefused, 403). Reading the link later runs as the service, so those who can view this Document
        need no grant on the source. An unchanged link carried by a replace_feature is checked too."""
        from .hosted import cross_links
        held = {}
        if cross_links.writes_inside(edit):              # which Document it names is in the tab
            held = await self._in_session(d, lambda: cross_links.held_sources(d.session, tab))
        for target in cross_links.edit_targets(edit, split_key(d.id)[0], held):
            if not isinstance(target, str) or await self._refused(target, "view") is not None:
                raise LinkRefused(f"you may not link to Document {_clean(str(target), 64)}: you need view on it")

    def _link_choices(self, d):
        """The LinkChoices of the request's person on session `d`; None in folder mode or with no person."""
        me = _PERSON.get()
        return None if me is None or self.hosted is None else self.hosted.link_choices(me, split_key(d.id)[0])

    async def _link_updates(self, d, body, request):
        """GET (`body` None) and POST /documents/<id>/link-updates (hosted, freeshape/hosted/cross_links.py)."""
        from .hosted import cross_links
        choices = self._link_choices(d)
        if choices is None:
            return self._fail(404, "not found")
        if body is None:
            found = await self._in_session(d, lambda: cross_links.cross_sources(d.session))
            return self._json(200, {"links": await self._off_loop(cross_links.statuses, choices, found)})
        source = body.get("document")
        if set(body) != {"document"} or not isinstance(source, str):
            return self._fail(400, 'the body is {"document": <id>}')
        if await self._refused(source, "view") is not None:
            return self._fail(403, f"you may not link to Document {_clean(source, 64)}: you need view on it")
        client, base = self._edit_meta(request.headers.get("X-Client-Id"), request.headers.get("X-Base-Revision"))
        me = _PERSON.get()

        def work():
            d.check_writable()
            latest, batches = cross_links.repins(choices, cross_links.cross_sources(d.session), source)
            if not batches:
                return latest, 0, [], None
            try:
                # the summary is read by people who may not view the source: it does not name it
                rebuilt = d.session.submit_tab_edits(batches, me.id, summary=f"Update links to Version {latest}")
                d.seq += 1
                view = self._tab_view(d, d.tab_ids if d.session.cycle else rebuilt)
                return latest, sum(len(edits) for _, edits in batches), rebuilt, view
            except BaseException:
                self._republish(d)
                raise
        try:
            latest, updated, rebuilt, tabs = await self._in_session(d, work)
        except DocumentLocked:
            if d.lost:
                await self._lost(d)
            raise
        if updated:
            self._arm_burst(d)
            revisions = {t["id"]: t["revision"] for t in tabs if t["id"] in rebuilt}
            await self._announce(d, {"type": "changed", "document": d.id, "client": client, "base": base,
                                     "rebuilt": rebuilt, "revisions": revisions, "saved": []}, tabs)
        return self._json(200, {"rebuilt": rebuilt, "updated": updated, "latest": latest})

    async def _person_view(self, d, tab):
        """The View of the request's person on `tab` (I5.5); None in folder mode or with no person."""
        me = _PERSON.get()
        if me is None or self.hosted is None:
            return None
        from .hosted import view as V
        return await self._off_loop(V.load, self.hosted._connect, me.id, d.id, d.workspace, tab)

    async def _view_edit(self, d, tab, edit, me, client):
        """Hosted (I5.5): a view edit (or a batch of them) writes the person's `person_view` row. No Microversion, no
        `changed`; only that person's own sockets hear `view`, so another tab of theirs redraws. I5.7: `set_rollback`
        is one of them; it sets the row's `rollback`, and that person's reads come from `_read_at`."""
        from .hosted import view as V
        edits = edit if isinstance(edit, list) else [edit]
        pub, _ = await self._read(d, tab)
        view = await self._off_loop(V.load, self.hosted._connect, me.id, d.id, d.workspace, tab)
        for e in edits:
            view = V.change(view, pub.out, e)
        await self._off_loop(V.save, self.hosted._connect, me.id, d.id, d.workspace, tab, view)
        text = json.dumps({"type": "view", "document": d.id, "tab": tab, "client": client, **self._ws_field(d)})
        mine = [ws for ws in self._sockets if d.key in self._subs.get(ws, ()) and
                getattr(self._ws_person.get(ws), "id", None) == me.id]
        await asyncio.gather(*(ws.send_str(text) for ws in mine), return_exceptions=True)
        return []

    async def _tabs_changed(self, d, work):
        """Run `work` (a tab-list change on the session) under the session lock after `check_writable`; refresh the
        tab ids, push `tabs` to the Document's sockets; returns (work's result, the tab views). A tab the change made
        (an added or imported one) is published, as an edited one is: it was built here, so a read during the next
        edit answers at once. Only a tab loaded from the files takes its revision from the worker's state unmeshed.
        Hosted, the change's Microversion names the request's person."""
        me = None if self.hosted is None else _PERSON.get()

        def run():
            d.check_writable()
            before = d.tab_ids
            if me is None:
                out = work()
            else:
                before_person = d.session.person
                d.session.person = me.id                     # the default author, ours while the lock is held
                try:
                    out = work()
                finally:
                    d.session.person = before_person
            d.seq += 1
            d.refresh_tab_ids()
            return out, self._tab_view(d, d.tab_ids - before)
        try:
            out, tabs = await self._in_session(d, run)
        except DocumentLocked:
            if d.lost:
                await self._lost(d)
            raise
        self._arm_burst(d)
        d.tabs_sig = json.dumps([{k: v for k, v in t.items() if k != "revision"} for t in tabs], sort_keys=True)
        await self._broadcast({"type": "tabs", "document": d.id, "tabs": tabs}, d)
        return out, tabs

    async def _add_tab(self, d, body):
        """POST /documents/<id>/tabs {"kind": "studio" | "assembly" | "variables" | "drawing", "name": optional}: 201
        {"tab": <tab>, "tabs": [...]}. A new drawing tab has no source until a source is set, so its outputs carry
        source None and no error."""
        from .session import NEW_KINDS
        kind, name = body.get("kind"), body.get("name")
        if kind not in NEW_KINDS:
            return self._fail(400, "kind must be " + ", ".join(f'"{k}"' for k in NEW_KINDS[:-1])
                              + f' or "{NEW_KINDS[-1]}"')
        if name is not None:
            check = self._check_name(name)
            if check is not None:
                return check
        if len(d.tab_ids) >= MAX_TABS:
            return self._fail(409, f"a Document holds at most {MAX_TABS} tabs")
        tid, tabs = await self._tabs_changed(d, lambda: d.session.add_tab(kind, name))
        return self._json(201, {"document": d.id, "tab": next(t for t in tabs if t["id"] == tid), "tabs": tabs})

    async def _refs(self, d, tab, body, request=None):
        """POST /documents/<id>/tabs/<tab>/refs {"picks": [...], "dialog"?: did}: 200 {"document", "tab", "revision",
        "items": [...]}. See "Refs" in the module docstring. A query, so it is allowed on a read-only Document and
        never touches the lock, the revision or the dirty flag. With "dialog" the picks read that dialog's base
        model (F3)."""
        from . import picking
        extra = sorted(str(k) for k in body if k not in ("picks", "dialog"))
        if extra:
            return self._fail(400, f"{extra[0][:40]}: unknown field")
        try:
            picks = picking.parse_picks(body.get("picks"))
        except ValueError as e:
            return self._fail(400, str(e))
        dialog = None
        if "dialog" in body:
            did = body["dialog"]
            if not isinstance(did, str) or not re.fullmatch(r"[0-9a-f]{16}", did):
                return self._fail(400, "dialog: must be a dialog id")
            client = self._dialog_client(request)
            table = self._client_dialogs(client)
            hit = None if table is None else table.get(did)
            if hit is None or hit[0] != d.key or hit[1].tab != tab:
                return self._fail(404, "not found")                  # another client's dialog is not found either
            dialog = hit[1]
        items, revision = await self._in_session(d, lambda: (d.session.refs(tab, picks, dialog),
                                                            d.revisions.get(tab)))
        return self._json(200, {"document": d.id, "tab": tab, "revision": revision, "items": items})

    async def _measure(self, d, tab, body):
        """POST /documents/<id>/tabs/<tab>/measure {"picks": [...]}: 200 {"document", "tab", "revision", "measure":
        null or {"title", "rows", "line"}}. See "Measure" in the module docstring. A query, so it is allowed on a
        read-only Document and never touches the lock, the revision or the dirty flag."""
        from . import picking
        extra = sorted(str(k) for k in body if k != "picks")
        if extra:
            return self._fail(400, f"{extra[0][:40]}: unknown field")
        picks = body.get("picks")
        if not isinstance(picks, list):
            return self._fail(400, "picks: must be a list")
        if len(picks) > picking.MAX_PICKS:
            return self._fail(400, f"picks: must hold 0 to {picking.MAX_PICKS} picks (got {len(picks)})")
        for i, p in enumerate(picks):
            if isinstance(p, dict) and "want" in p:
                return self._fail(400, f"picks[{i}].want: not used by measure")
        try:                                                     # checked here, so a bad body costs no worker call
            if picks:
                picking.parse_picks([dict(p, want=["element"]) if isinstance(p, dict) else p for p in picks])
        except ValueError as e:
            return self._fail(400, str(e))
        measured, revision = await self._in_session(d, lambda: (d.session.measure(tab, picks), d.revisions.get(tab)))
        return self._json(200, {"document": d.id, "tab": tab, "revision": revision, "measure": measured})

    async def _import(self, d, tab, request):
        """POST /documents/<id>/tabs/<tab>/import?name=<file name>[&new_tab=1], the body the file's bytes
        (application/octet-stream, at most MAX_UPLOAD) or {"root", "entry"} (a file root's file, at most
        MAX_ROOT_IMPORT). A thin wrapper (I4.7): on a Part Studio the file is stored as a blob of the Document and an
        Import job is queued on the tab (a new Part Studio named after the file with new_tab=1); the reply is 202 with
        the job (see POST .../import-jobs), plus "tabs" (the Document's tab list) with new_tab=1. The feature arrives
        when the job lands. 415 unless the body starts with ISO-10303-21; (STEP) or DBRep_DrawableShape (BREP); 413
        over MAX_UPLOAD, from the Content-Length, before any of it is read (the text gives both sizes in MiB and says a
        bigger file goes through a file root); 423 on a read-only Document. `name` is shown only (see
        `step_import.clean_file_name`).
        On an Assembly tab (I11.6) the body is a STEP file only and no job is made (a job lands in a Part Studio): one
        `insert_step` edit, one instance per solid, one undo step; 200 {"document", "tab", "rebuilt", "tabs",
        "instances": [{"id", "name"}]}; 400 with new_tab=1, 415 for a body that is not STEP (BREP too), 400 for a STEP
        that cannot be read or has no solid. Hosted, the file is a blob of the tab first and the edit names its key
        (ADR 0018)."""
        from . import step_import
        ctype = (request.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        by_ref = ctype == "application/json"                         # I11.2: {root, entry} instead of the bytes
        if ctype != "application/octet-stream" and not by_ref:
            return self._fail(415, "Content-Type must be application/octet-stream or application/json")
        new_tab = request.query.get("new_tab", "0")
        if new_tab not in ("0", "1"):
            return self._fail(400, "new_tab must be 1 or 0")
        if by_ref:
            ref = await self._file_ref(request)
            if not isinstance(ref, tuple):
                return ref                                           # the refusal response
            root, eid = ref
            n = 0
        else:
            raw = request.headers.get("Content-Length")
            if request.headers.get("Transfer-Encoding") is not None or raw is None:
                return self._fail(411, "Content-Length is required")
            raw = raw.strip()
            if not raw.isascii() or not raw.isdigit():
                return self._fail(400, "Content-Length is not a number")
            n = int(raw)
            if n > MAX_UPLOAD:
                return self._fail(413, self._upload_too_big(n))

        def check():                                                 # refused before the body is read
            d.check_writable()
            return next((t["kind"] for t in d.session.tabs() if t["id"] == tab), None)
        kind = await self._in_session(d, check)
        if kind == "assembly" and new_tab == "1":
            return self._fail(400, "new_tab is for a Part Studio tab; an Assembly tab takes the file's solids as instances")
        if new_tab == "0" and kind not in ("studio", "assembly"):
            return self._fail(400, "the tab is not a Part Studio or an Assembly")
        name = request.query.get("name")
        if by_ref:
            try:
                name, data = await self._off_loop(root.read, eid, MAX_ROOT_IMPORT)
            except FR.FileRootError as e:
                return self._fail(e.status, str(e))
        else:
            try:
                data = await asyncio.wait_for(request.content.readexactly(n), UPLOAD_DEADLINE) if n else b""
            except asyncio.TimeoutError:
                return self._fail(408, "request body too slow")
            except asyncio.IncompleteReadError:
                return self._fail(400, "body shorter than Content-Length")
        fmt = step_import.sniff(data)
        if fmt is None:
            return self._fail(415, "the body is not a STEP (ISO-10303-21;) or BREP (DBRep_DrawableShape) file")
        if kind == "assembly" and fmt != "step":
            return self._fail(415, "an Assembly takes a STEP file (ISO-10303-21;) only")
        fname = step_import.clean_file_name(name, fmt)
        client, _ = self._edit_meta(request.headers.get("X-Client-Id"), None)
        hosted = getattr(d.session, "hosted", False)
        if kind == "assembly":                                       # I11.6: the solids become instances (no job: a job lands in a Part Studio)
            if hosted:
                key = await self._in_session(d, lambda: d.session.keep_import_blob(tab, data))
                del data
                return await self._import_step_into_assembly(d, tab, fname, {"blob": key}, client)
            text = base64.b64encode(data)
            del data
            return await self._import_step_into_assembly(d, tab, fname, {"data": text.decode("ascii")}, client)
        # I4.7: a Part Studio import is an Import job. The body is kept as a blob of the Document (as an upload that
        # completes is), the tab is made first for new_tab=1, and the job is queued: 202 with the job.
        try:
            blob = await self._in_session(d, lambda: d.session.store.write_blob(data))
        except blobstore.BlobError as e:
            _log(f"import: storing the blob failed: {_clean(str(e), 200)}", "error")
            return self._fail(500, "the file could not be stored; try again")
        finally:
            del data
        tabs = None
        if new_tab == "1":
            if len(d.tab_ids) >= MAX_TABS:
                return self._fail(409, f"a Document holds at most {MAX_TABS} tabs")
            stem = os.path.splitext(fname)[0]
            tab, tabs = await self._tabs_changed(d, lambda: d.session.add_tab("studio", stem))
        job, refused = await self._add_import_job(d, tab, request, blob, fname)
        if refused is not None:
            return refused
        return self._json(202, job if tabs is None else {**job, "tabs": tabs})

    async def _sketch_import(self, d, tab, request):
        """POST /documents/<id>/tabs/<tab>/sketch/import (see "Sketch sessions" in the module docstring)."""
        from .sketch_session import SketchError
        client = self._dialog_client(request)
        ctype = (request.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/octet-stream":
            return self._fail(415, "Content-Type must be application/octet-stream")
        raw = request.headers.get("Content-Length")
        if request.headers.get("Transfer-Encoding") is not None or raw is None:
            return self._fail(411, "Content-Length is required")
        raw = raw.strip()
        if not raw.isascii() or not raw.isdigit():
            return self._fail(400, "Content-Length is not a number")
        n = int(raw)
        if n > MAX_UPLOAD:
            return self._fail(413, self._upload_too_big(n))
        q = request.query
        for k in self._own_query(request):
            if k not in ("name", "scale", "x", "y") or len(q.getall(k)) != 1:
                return self._fail(400, f"query {k[:40]!r}: only name, scale, x and y, once each")

        def number(key, default=None):
            text = q.get(key)
            if text is None:
                return default
            try:
                return float(text)
            except ValueError:
                raise SketchError(f"import.{key}: must be a number") from None
        try:
            scale, x, y = number("scale", 1.0), number("x"), number("y")
            if (x is None) != (y is None):
                raise SketchError("import.at: give x and y together")
        except SketchError as e:
            return self._fail(400, str(e))
        entry = self.clients.get(client)
        sk = entry.data.get("sketch") if entry is not None else None
        if sk is None or sk.key != d.key or sk.tab != tab:
            return self._fail(400, "no sketch of this client is open on this tab")
        await self._in_session(d, d.check_writable)                   # 423 on a read-only Document, before the body
        try:
            data = await asyncio.wait_for(request.content.readexactly(n), UPLOAD_DEADLINE) if n else b""
        except asyncio.TimeoutError:
            return self._fail(408, "request body too slow")
        except asyncio.IncompleteReadError:
            return self._fail(400, "body shorter than Content-Length")
        name = q.get("name", "")

        def step():
            with sk.lock:
                if sk.committing or entry.data.get("sketch") is not sk:
                    raise SketchError("the sketch is being committed or closed")
                made = sk.import_file(name, data, scale, None if x is None else [x, y])
                return {"type": "sketch.changed", **sk.view(), "made": made}
        try:
            out = await self._off_loop(step)
        except SketchError as e:
            self._log_refused(client, "sketch.import", e)
            return self._fail(400, str(e))
        finally:
            del data
        self._watch_sketch(sk, "sketch.changed", out)
        for ws, owner in list(self._sockets.items()):
            if owner == client and d.key in self._subs.get(ws, ()):
                await self._push(ws, out)
        return self._json(200, out)

    def _sweep_uploads(self):
        """Pool thread. Remove the uploads nothing was written to for a day (I4.1)."""
        try:
            gone = self._uploads.sweep()
            if gone:
                _log(f"removed {gone} abandoned upload(s)")
        except Exception as e:                                   # noqa: BLE001 -- a sweep never stops the server
            _log(f"upload sweep failed: {type(e).__name__}: {_clean(str(e), 200)}", "error")

    def _start_import_runner(self):
        """Pool thread. A job this server left `running` was cut short by its stop: fail it (its blob is kept, so it can
        be retried), tell the Document's sockets, and start the runner (I4.3)."""
        try:
            for job in self._jobs.fail_running(importjob.RESTART_REASON):
                self._job_changed(job)
        except Exception as e:                                   # noqa: BLE001 -- the queue still runs
            _log(f"import jobs: failing the jobs a restart cut short did not work: {type(e).__name__}: "
                 f"{_clean(str(e), 200)}", "error")
        self._runner.start()

    def _job_import_store(self, job):
        """Runner thread. Where `job`'s blobs and meshes go: the hosted object stores, or what its Document gave."""
        if self.hosted is not None:
            return importjob.ImportStore(self.hosted._blobs, self.hosted.display_blobs)
        stores = self._job_stores.get(job["id"])
        if stores is None:
            raise RuntimeError("its Document is no longer open")
        return stores

    def _job_changed(self, job):
        """Any thread. Tell the sockets of `job`'s Document that it changed (I4.3)."""
        loop = self._loop
        if loop is None or job is None:
            return
        try:
            asyncio.run_coroutine_threadsafe(self._push_job(job), loop)
        except RuntimeError:                                     # the loop has closed
            pass

    async def _push_job(self, job):
        for d in [d for d in list(self.docs.values()) if str(d.id) == job["document"]]:
            await self._broadcast({"type": "import_job", "document": d.id, "job": job}, d)

    def _land_job(self, job, result):
        """Runner thread (I4.4). Land the done `job` with its `result` on serve's loop: None when it landed, else the
        reason the job fails (see `_land`)."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return "the server stopped before the import could be added; start it again"
        fut = asyncio.run_coroutine_threadsafe(self._land(job, result), loop)
        limit = importjob.land_timeout()
        deadline = time.monotonic() + limit
        while True:                                              # never wait on a loop that has gone, or for ever
            try:
                return fut.result(timeout=1.0)
            except TimeoutError:                                 # concurrent.futures.TimeoutError is this (3.11+)
                pass
            if loop.is_closed():
                return "the server stopped before the import could be added; start it again"
            if time.monotonic() >= deadline:
                fut.cancel()
                return (f"adding the import to tab {job['tab']} did not finish within {limit:g} s; "
                        "reopen the Document to see whether it was added")

    async def _land(self, job, result):
        """Land `job` (see `_land_into`). A Document the landing had to open is closed again when it is done, so a
        background job never leaves one open on the server; one that was open, or that someone opened meanwhile (a
        socket, a dialog, an explicit open), stays open."""
        workspace = MAIN
        if self.hosted is not None:                              # I2.2: where the job was started, by its name now
            workspace = await self._off_loop(self._jobs.workspace_of, job["id"])
            if workspace is None:
                return "the Workspace the import was started in was deleted, so nothing was added"
        key = session_key(job["document"], workspace)
        try:
            return await self._land_into(job, result, key)
        finally:
            await self._close_landed(key)

    async def _close_landed(self, key):
        """Close the Document of session `key` if a landing job opened it and nothing else has a stake in it. Folder
        mode saves it first (a close only autosaves, and the import must be in the Document when it is opened next)."""
        async with self._open_lock:
            d = self.docs.get(key)
            if d is None or not d.job_opened or d.landers > 0 or d.single or self._others_on(d, None):
                return
            try:
                if not getattr(d.session, "hosted", False):
                    await self._save(d, None)
                await self._release_document(d)
            except Exception as e:                               # noqa: BLE001 -- it stays open (and autosaved)
                _log(f"closing {_clean(d.id, 16)} after an import landed: {type(e).__name__}: {_clean(str(e), 200)}", "error")

    async def _land_into(self, job, result, key):
        """Add a done Import job to its tab, as the person who started it, through the edit path a client's edit takes
        (so undo, `changed` and the Microversion's author work): the Import feature at the end of the feature list,
        whose params.blob names the uploaded file's blob (no bytes in the edit), and set_stored_build of the entry
        the job wrote, sent first so the feature builds from it and never reads the file. The entry goes in as a
        blob of the tab (`build_blob`), and the uploaded file and the entry's BREP blobs become blobs of the tab, so
        the edit stays small. Hosted, the two are one batch: one Microversion. Folder mode sends them one after the
        other (set_stored_build is no undo step). The job's Workspace (session `key`) is opened when it is not open. Returns
        None, or the reason nothing was added: the tab was deleted, is not a Part Studio, or the starter may no
        longer edit the Document. The tab is not locked while the job runs: other edits go on meanwhile. The edit
        publishes no outputs (`_edit(publish=False)`), and the job's mesh keys are told to the worker as known when the
        tab's display is next built, so landing in an empty tab tessellates nothing."""
        from . import step_import
        from .document import HostedIds, id_number
        doc, tab = job["document"], job["tab"]
        me = None
        if self.hosted is not None:
            from .hosted.access import Denied
            me = await self._off_loop(self.hosted.person_by_id, job["person"])
            try:
                if me is None:
                    raise Denied("no such person")
                await self._off_loop(self.hosted.check, me, "edit", doc)
            except Denied:
                who = me.email if me is not None else "the person who started it"
                return f"{who} may no longer edit this Document, so the import was not added"
        d = self.docs.get(key)
        if d is None:
            await self._open_document(key, by_job=True)
            d = self.docs.get(key)
            if d is None:
                return "the Document could not be opened to add the import"
        d.landers += 1                                           # no await since the lookup
        try:
            return await self._land_on(job, result, d, doc, tab, me)
        finally:
            d.landers -= 1

    async def _land_on(self, job, result, d, doc, tab, me):
        """The rest of `_land_into`, on the open session `d`."""
        from . import step_import
        from .document import HostedIds, id_number

        def kind_of():
            return next((t["kind"] for t in d.session.tabs() if t["id"] == tab), None)
        kind = await self._in_session(d, kind_of)
        if kind is None:
            return f"tab {tab} was deleted before the import finished, so nothing was added"
        if kind != "studio":
            return f"tab {tab} is not a Part Studio, so the import was not added"
        entry = result["entry"]

        def prepare():
            d.check_writable()
            build = d.session.keep_stored_build(tab, entry, [job["blob"], *entry.get("bases", [])])
            ids = [f.id for f in d.session.outputs(tab).features]
            # an id of the engine's form, with a random suffix so no edit made meanwhile can have taken it
            fid = HostedIds()(f"F{max((id_number(i) for i in ids), default=0) + 1}")
            return build, fid, len(ids)
        try:
            build, fid, at = await self._in_session(d, prepare)
        except Exception as e:                                   # noqa: BLE001 -- the job fails with the reason
            return f"the import could not be added: {_clean(str(e), 300)}"
        feature = {**step_import.import_feature_blob(job["name"], job["blob"]), "id": fid}
        edits = [{"op": "set_stored_build", "feature": fid, "build_blob": build},
                 {"op": "add_feature", "feature": feature, "index": at}]
        token = _PERSON.set(me)
        try:
            if getattr(d.session, "hosted", False):
                await self._edit(d, tab, edits, None, None, publish=False)
            else:
                for e in edits:
                    await self._edit(d, tab, e, None, None, publish=False)
        except Exception as e:                                   # noqa: BLE001 -- refused: nothing stays applied (hosted)
            return f"the import could not be added: {_clean(str(e), 300)}"
        finally:
            _PERSON.reset(token)
        d.displays.pop(tab, None)                                # a display built between folder mode's two edits is not the tab's now
        cache = self._display_cache(d)
        if cache.objects is not None:                            # hosted: the job's meshes are known to the worker
            cache.landed.setdefault(tab, set()).update(result.get("meshes") or ())
        return None

    async def _add_import_job(self, d, tab, request, blob, name):
        """Queue an Import job on `tab` of `d` for the Document's blob `blob` and wake the runner: (job, None), or
        (None, the refusal response). Folder mode needs the Document's folder for the job's blob and mesh stores."""
        stores = None
        if self.hosted is None:
            if d.folder is None:
                return None, self._fail(409, "this Document has no folder to import into")
            stores = importjob.ImportStore(d.session.store.blobs(None), blobstore.BlobStore(
                os.path.join(d.folder, "display-cache")))
        where = {} if self.hosted is None else {"workspace": await self._in_session(d, d.session.store._workspace)}
        job = await self._off_loop(functools.partial(
            self._jobs.add, str(d.id), tab, self._upload_person(request), name, blob, **where))
        if stores is not None:
            self._job_stores[job["id"]] = stores
        self._job_changed(job)
        self._runner.wake()
        return job, None

    async def _import_job_route(self, route, d, tab, request, body):
        """The Import job routes (I4.3): `route` is add, list, cancel or retry."""
        doc = str(d.id)
        if route == "list":
            return self._json(200, {"jobs": await self._off_loop(self._jobs.list, doc)})
        if route == "add":
            blob, name = body.get("blob"), body.get("name")
            if not isinstance(blob, str) or not re.fullmatch(r"[0-9a-f]{64}", blob):
                return self._fail(400, "blob must be the key an upload completed into")
            if not isinstance(name, str) or not name.strip() or len(name) > uploads.MAX_NAME:
                return self._fail(400, f"name must be a file name of 1 to {uploads.MAX_NAME} characters")
            from . import step_import
            await self._in_session(d, d.check_writable)
            if not await self._in_session(d, lambda: d.session.store.has_blob(blob)):
                return self._fail(400, "this Document holds no blob with that key; upload the file first")
            job, refused = await self._add_import_job(d, tab, request, blob, step_import.clean_file_name(
                name, "brep" if name.lower().endswith((".brep", ".brp")) else "step"))
            return refused if refused is not None else self._json(200, job)
        m = _IMPORT_JOB_PATH.match(request.raw_path.split("?", 1)[0])
        job = await self._off_loop(self._jobs.get, m.group(3))
        if job is None or job["document"] != doc:
            return self._fail(404, "not found")
        if route == "cancel":
            was = job["state"]
            job = await self._off_loop(self._jobs.cancel, job["id"])
            if job["state"] == importjob.CANCELLED and was in (importjob.QUEUED, importjob.RUNNING):
                self._runner.cancel(job["id"])                   # a failed job only changes state (I4.6 removes it)
        else:
            if job["state"] not in (importjob.FAILED, importjob.CANCELLED):
                return self._fail(409, f"a job that is {job['state']} cannot be started again")
            job = await self._off_loop(self._jobs.retry, job["id"])
            self._runner.wake()
        self._job_changed(job)
        return self._json(200, job)

    def _upload_person(self, request):
        """Whose uploads these are: the hosted person's id, an identified person's email, else the one local user."""
        me = _PERSON.get()
        if me is not None:
            return str(me.id)
        who = request.get(self._identity_key) if self.identity is not None else None
        return getattr(who, "email", None) or "local"

    async def _upload_route(self, route, d, request, body):
        """The chunked upload routes of /documents/<id>/uploads (I4.1; freeshape/uploads.py). `route` is the part
        after "uploads.": start, chunk, status, complete or drop. 404 for an upload that is not the person's."""
        doc, person = str(d.id), self._upload_person(request)
        try:
            if route == "start":
                await self._in_session(d, d.check_writable)
                return self._json(200, await self._off_loop(
                    self._uploads.start, doc, person, body.get("name"), body.get("size")))
            m = _UPLOAD_PATH.match(request.raw_path.split("?", 1)[0])
            up = m.group(2)
            if route == "status":
                return self._json(200, await self._off_loop(self._uploads.status, doc, up, person))
            if route == "drop":
                await self._off_loop(self._uploads.drop, doc, up, person)
                return self._json(200, {"upload": up, "dropped": True})
            if route == "chunk":
                return await self._upload_chunk(d, doc, up, int(m.group(3)), person, request)
            # complete: join, store as a blob of the Document, remove the chunks
            await self._in_session(d, d.check_writable)
            data, _name = await self._off_loop(self._uploads.join, doc, up, person)
            try:
                key = await self._in_session(d, lambda: d.session.store.write_blob(data))
            except blobstore.BlobError as e:
                _log(f"upload {up}: storing the blob failed: {_clean(str(e), 200)}", "error")
                return self._fail(500, "the file could not be stored; try complete again")
            finally:
                del data
            await self._off_loop(self._uploads.drop, doc, up, person)
            return self._json(200, {"blob": key})
        except uploads.UploadError as e:
            return self._fail(e.status, str(e))

    async def _upload_chunk(self, d, doc, up, n, person, request):
        """PUT .../uploads/<upload>/<n>: the body is the chunk's bytes. Refused from the headers, before any of it
        is read: 413 over `uploads.CHUNK_BYTES`, 400 for a length the chunk may not have."""
        ctype = (request.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/octet-stream":
            return self._fail(415, "Content-Type must be application/octet-stream")
        raw = request.headers.get("Content-Length")
        if request.headers.get("Transfer-Encoding") is not None or raw is None:
            return self._fail(411, "Content-Length is required")
        raw = raw.strip()
        if not raw.isascii() or not raw.isdigit():
            return self._fail(400, "Content-Length is not a number")
        length = int(raw)
        if length > self._uploads.chunk_bytes:
            return self._fail(413, f"a chunk is at most {self._uploads.chunk_bytes} bytes")
        await self._in_session(d, d.check_writable)
        want = await self._off_loop(self._uploads.expected, doc, up, person, n)
        if length != want:
            return self._fail(400, f"chunk {n} must be {want} bytes; Content-Length is {length}")
        try:
            data = await asyncio.wait_for(request.content.readexactly(length), UPLOAD_DEADLINE)
        except asyncio.TimeoutError:
            return self._fail(408, "request body too slow")
        except asyncio.IncompleteReadError:
            return self._fail(400, "body shorter than Content-Length")
        await self._off_loop(self._uploads.put, doc, up, person, n, data)
        return self._json(200, {"upload": up, "chunk": n})

    def _upload_too_big(self, n):
        """The 413 text for an uploaded file of `n` bytes: both sizes in MiB, and where a bigger file goes."""
        where = ("A bigger file can be imported from a server folder (Component library)." if self.file_roots else
                 "A bigger file can be imported from a server folder: start serve with --file-root NAME=PATH.")
        return (f"the file is {FR.size_text(n)}; an upload can be at most {FR.size_text(MAX_UPLOAD)}. {where}")

    async def _import_step_into_assembly(self, d, tab, fname, file, client):
        """The Assembly branch of `_import` (I11.6): one `insert_step` edit naming the file by `file`, {"data": the
        base64 text} (inside the engine only; the HTTP body was octet-stream, so MAX_BODY does not apply) or, hosted,
        {"blob": its key}. A refused edit changes nothing."""
        before = await self._in_session(d, lambda: d.session.outputs(tab))
        edit = {"op": "insert_step", **file, "filename": fname}
        del file
        rebuilt = await self._edit(d, tab, edit, client, None)      # a refusal is the usual 400
        del edit
        after, tabs = await self._in_session(d, lambda: (d.session.outputs(tab), self._tab_view(d)))
        held = {i.id for i in before.instances}
        return self._json(200, {
            "document": d.id, "tab": next(t for t in tabs if t["id"] == tab), "rebuilt": rebuilt, "tabs": tabs,
            "instances": [{"id": i.id, "name": i.name} for i in after.instances if i.id not in held]})

    # ------------------------------------------------------------------ Canvas images (I12.2)
    def _client_images(self, client, make=False):
        """The client's {(Document id, tab): {blob key: {"filename", "format", "pixels", "width", "height"}}} record of
        the images it uploaded, in its registry entry (so it goes with the entry and is never global), or None."""
        entry = self.clients.get(client)
        if entry is None and make:
            self.clients.attach(client)
            self.clients.detach(client)                       # no socket: the expiry timer starts now
            entry = self.clients.get(client)
        return None if entry is None else entry.data.setdefault("images", {})

    def _canvas_preset(self, client, d, tab, ftype, params):
        """The `image` a create-dialog body's `params` {"blob", "filename"} names, for the session, or the refusal
        response: only a Canvas takes params, and only an image this client uploaded to this tab."""
        if ftype != "canvas":
            return self._fail(400, "params: only a canvas takes params")
        if not isinstance(params, dict) or set(params) != {"blob", "filename"} or not all(
                isinstance(v, str) for v in params.values()):
            return self._fail(400, "params: must be {\"blob\": the key an upload gave, \"filename\": text}")
        have = ((self._client_images(client) or {}).get((d.key, tab)) or {}).get(params["blob"])
        if have is None:
            return self._fail(404, "not found")                  # not this client's upload, or not on this tab
        return {"blob": params["blob"], "filename": have["filename"], "width": have["width"],
                "height": have["height"]}

    async def _image_upload(self, d, tab, request):
        """POST /documents/<id>/tabs/<tab>/images?name=<file name>, the body the image's bytes (see "Canvas images" in
        the module docstring)."""
        from . import image_info as II
        client = self._dialog_client(request)
        ctype = (request.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/octet-stream":
            return self._fail(415, "Content-Type must be application/octet-stream")
        raw = request.headers.get("Content-Length")
        if request.headers.get("Transfer-Encoding") is not None or raw is None:
            return self._fail(411, "Content-Length is required")
        raw = raw.strip()
        if not raw.isascii() or not raw.isdigit():
            return self._fail(400, "Content-Length is not a number")
        n = int(raw)
        if n > MAX_IMAGE:
            return self._fail(413, f"body over {MAX_IMAGE} bytes")

        def check():                                             # refused before the body is read
            d.check_writable()
            return next((t["kind"] for t in d.session.tabs() if t["id"] == tab), None)
        if await self._in_session(d, check) != "studio":
            return self._fail(400, "the tab is not a Part Studio")
        try:
            data = await asyncio.wait_for(request.content.readexactly(n), IMAGE_DEADLINE) if n else b""
        except asyncio.TimeoutError:
            return self._fail(408, "request body too slow")
        except asyncio.IncompleteReadError:
            return self._fail(400, "body shorter than Content-Length")
        try:
            info = await self._off_loop(II.check_upload, data)
        except II.ImageTooLarge as e:
            return self._fail(413, str(e))
        except II.ImageError as e:
            return self._fail(415, str(e))
        filename = II.clean_file_name(request.query.get("name"), info.format)
        key = await self._in_session(d, lambda: d.session.hold_blob(tab, data))
        del data
        width, height = info.default_size_mm()
        made = {"filename": filename, "format": info.format, "pixels": list(info.shown_pixels()),
                "width": width, "height": height}
        table = self._client_images(client, make=True)
        mine = table.setdefault((d.key, tab), {})
        mine.pop(key, None)
        mine[key] = made
        while sum(len(v) for v in table.values()) > MAX_IMAGES:  # the oldest record of this client goes
            first = next(iter(table))
            table[first].pop(next(iter(table[first])))
            if not table[first]:
                del table[first]
        return self._json(200, {"document": d.id, "tab": tab, "blob": key, **made})

    async def _image_get(self, d, tab, request):
        """GET .../tabs/<tab>/images/<sha256> (see "Canvas images" in the module docstring)."""
        from . import image_info as II
        key = _IMAGE_PATH.match(request.raw_path.split("?", 1)[0]).group(3)
        client = request.headers.get("X-Client-Id")
        if client is not None:
            client = self._edit_meta(client, None)[0]
        mine = {} if client is None else ((self._client_images(client) or {}).get((d.key, tab)) or {})

        def work():
            named = key in mine or any(c.blob == key for c in getattr(d.session.outputs(tab), "canvases", ()))
            return d.session.get_blob(tab, key) if named else None
        try:
            data = await self._in_session(d, work)
        except self.session_error:
            data = None
        if data is None:
            return self._fail(404, "not found")
        try:
            fmt = (await self._off_loop(II.read_info, data)).format
        except II.ImageError:
            return self._fail(404, "not found")                  # held bytes that are no image are not served as one
        return self._send(200, data, _IMAGE_TYPES[fmt], [("Cache-Control", "private, max-age=31536000, immutable")])

    # ------------------------------------------------------------------ archive (I11.5)
    def _archive_source(self, doc_id, d):
        """Pool thread. `(folder, Document name)` of the Document `doc_id` (`d`: its `_Open`, or None when it is not
        open here), or None when nothing knows it or its folder is gone. The name is the registry's."""
        if d is not None:
            folder = d.folder
        else:
            folder = self.registry.trusted_path(doc_id) if self.registry is not None else None
        if not folder or not os.path.isdir(folder):
            return None
        name = d.name if d is not None else None
        if self.registry is not None:
            row = next((r for r in self.registry.list_documents() if r["id"] == doc_id), None)
            name = row["name"] if row is not None else name
        return folder, name or os.path.basename(folder.rstrip(os.sep))

    async def _archive(self, doc_id, request):
        """GET /documents/<id>/archive[?save=1] (see "Archive" in the module docstring)."""
        from . import doc_archive as DA
        from . import kernel as K

        def pack(folder):                       # the store's own refusals are KernelErrors, not ArchiveErrors
            try:
                return DA.pack(folder)
            except DA.ArchiveError:
                raise
            except K.KernelError as e:
                raise DA.ArchiveError(str(e)) from None
        q = request.query
        for k in q:
            if k != "save" and not (k == "workspace" and self.hosted is not None) or len(q.getall(k)) != 1:
                return self._fail(400, f"query {k!r}: only save=1 or save=0, once")
        save = q.get("save", "0")
        if save not in ("0", "1"):
            return self._fail(400, "save must be 1 or 0")
        if self.hosted is not None:                              # I6.6: the Workspace head, no folder, nothing unsaved
            if save == "1":
                return self._fail(404, "not available in hosted mode")   # an edit is a Microversion; there is no save
            try:
                found = await self._off_loop(self.hosted.pack, *split_key(doc_id))
            except DA.ArchiveError as e:
                return self._fail(422, str(e))
            if found is None:
                return self._fail(404, "not found")
            data, name = found
            return self._archive_response(data, name)
        client, _ = self._edit_meta(request.headers.get("X-Client-Id"), None)
        d = self.docs.get(doc_id)
        found = await self._off_loop(self._archive_source, doc_id, d)
        if found is None:
            return self._fail(404, "not found")
        folder, name = found
        try:
            if d is None:
                data = await self._off_loop(pack, folder)
            else:
                if save == "1":                                    # the save route's own check, then its own save
                    if not getattr(d.session, "hosted", False):  # hosted: drafts hold open sketches (I4.4)
                        await self._save_open_sketches(d, client)  # FS-78: an open sketch is an unsaved edit
                    def check():
                        d.check_writable()
                        return d.session.has_unsaved()
                    try:
                        unsaved = await self._in_session(d, check)
                    except DocumentLocked:
                        if d.lost:
                            await self._lost(d)
                        raise
                    if unsaved:
                        await self._save(d, client)                # raises DocumentLocked itself: 423

                def work():                                        # check and pack under one hold of the session lock
                    if save != "1" and d.session.has_unsaved():
                        return None
                    return pack(folder)
                data = await self._in_session(d, work)
                if data is None:
                    return self._fail(409, "unsaved", document=doc_id)
        except DA.ArchiveError as e:
            return self._fail(422, str(e))
        return self._archive_response(data, name)

    def _archive_response(self, data, name):
        """The 200 download of the archive `data` of the Document called `name`."""
        from urllib.parse import quote
        from . import doc_archive as DA
        from . import export_options as EO
        fname = EO.export_file_name(name, "step")[:-len(".step")] + DA.EXTENSION
        ascii_name = "".join(c if c.isascii() and (c.isalnum() or c in " ._-") else "_" for c in fname)
        return self._send(200, data, "application/octet-stream", [
            ("Content-Disposition", f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(fname, safe='')}")])

    async def _archive_upload(self, request):
        """POST /documents/archive?name=<name>, the body the .fsdoc bytes (see "Archive" in the module docstring)."""
        from . import doc_archive as DA
        import dataclasses
        from . import kernel as K
        if self.registry is None and self.hosted is None:
            return self._fail(404, "this server serves a single Document; it cannot open an archive")
        q = request.query
        for k in q:
            if k != "name" or len(q.getall(k)) != 1:
                return self._fail(400, f"query {k!r}: only name, once")
        name = q.get("name")
        if name is None:
            return self._fail(400, "name is required")
        if name.lower().endswith(DA.EXTENSION):
            name = name[:-len(DA.EXTENSION)]
        try:
            folder_name_for(name)
        except ValueError as e:
            return self._fail(400, str(e))
        ctype = (request.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/octet-stream":
            return self._fail(415, "Content-Type must be application/octet-stream")
        raw = request.headers.get("Content-Length")
        if request.headers.get("Transfer-Encoding") is not None or raw is None:
            return self._fail(411, "Content-Length is required")
        raw = raw.strip()
        if not raw.isascii() or not raw.isdigit():
            return self._fail(400, "Content-Length is not a number")
        n = int(raw)
        if n > MAX_ARCHIVE:
            return self._fail(413, f"body over {MAX_ARCHIVE} bytes")
        try:
            data = await asyncio.wait_for(request.content.readexactly(n), ARCHIVE_DEADLINE) if n else b""
        except asyncio.TimeoutError:
            return self._fail(408, "request body too slow")
        except asyncio.IncompleteReadError:
            return self._fail(400, "body shorter than Content-Length")

        if self.hosted is not None:                              # I6.5: a new hosted Document owned by the uploader
            try:
                report = await self._off_loop(self.hosted.import_archive, data, name, _PERSON.get(), self.data_dir)
            except DA.ArchiveError as e:
                return self._fail(422, str(e))
            except K.KernelError as e:
                return self._fail(422, f"the archive's Document is refused: {e}")
            return self._json(201, {"id": report.document_id, "name": report.name, "report": dataclasses.asdict(report)})

        def work():
            with self._create_lock:
                folder = DA.unpack(data, self.root, name, registry=self.registry)
                row = next((r for r in self.registry.list_documents() if r["path"] == folder), None)
                if row is None:
                    raise DA.ArchiveError("the new Document could not be recorded in the registry")
                return row["id"], row["name"]
        try:
            doc_id, doc_name = await self._off_loop(work)
        except DA.ArchiveError as e:
            return self._fail(422, str(e))
        except OSError as e:
            if e.errno == errno.ENOSPC:
                return self._fail(507, "the Documents folder is full")
            raise
        return self._json(201, {"id": doc_id, "name": doc_name})

    # ------------------------------------------------------------------ file roots (I11.2)
    def _file_root(self, name):
        """The configured root `name` (the path regex already limited it to the name alphabet), or None."""
        return self.file_roots.get(name)

    async def _file_ref(self, request):
        """The `(FileRoot, entry id)` of an import body {"root", "entry"}, or the refusal response: 400 for a body
        that is not that shape, 404 for a root nothing configured. The entry id is checked when it is read."""
        body = await self._body(request)
        if not isinstance(body, dict):
            return body
        name, eid = body.get("root"), body.get("entry")
        if not isinstance(name, str) or not isinstance(eid, str):
            return self._fail(400, 'the body must be {"root": name, "entry": id}')
        root = self._file_root(name)
        if root is None:
            return self._fail(404, "not found")
        return root, eid

    @staticmethod
    def _page_number(request, key, default, low, high):
        """An integer query value in `low`..`high` (a larger one is cut to `high`), or None when it is not a number."""
        raw = request.query.get(key)
        if raw is None:
            return default
        if not raw.isascii() or not raw.isdigit() or len(raw) > 9:
            return None
        n = int(raw)
        return None if n < low else min(n, high)

    async def _files(self, verb, body, request):
        """GET /files, GET /files/<root>, POST /files/<root>/rescan. Index work runs on the session pool."""
        if verb == "list":
            roots = []
            for r in self.file_roots.values():
                index = await self._off_loop(r.index)
                roots.append({"name": r.name, "files": len(index.items), "max_upload": MAX_UPLOAD})
            return self._json(200, {"roots": roots, "max_upload": MAX_UPLOAD, "export_roots": [
                {"name": r.name, "max_bytes": MAX_EXPORT_SAVE} for r in self.export_roots.values()]})
        root = self._file_root(_FILES_PATH.match(request.raw_path.split("?", 1)[0]).group(1))
        if root is None:
            return self._fail(404, "not found")
        if verb == "rescan":
            index = await self._off_loop(root.rescan)
            return self._json(200, {"root": root.name, "files": len(index.items)})
        offset = self._page_number(request, "offset", 0, 0, 10 ** 9)
        limit = self._page_number(request, "limit", FR.DEFAULT_LIMIT, 1, FR.MAX_LIMIT)
        if offset is None or limit is None:
            return self._fail(400, f"offset must be 0 or more and limit 1 to {FR.MAX_LIMIT}")
        folder, q = request.query.get("dir", ""), request.query.get("q", "")
        if len(q) > 200:
            return self._fail(400, "q is too long")
        index = await self._off_loop(root.index)
        if q.strip():
            reply = await self._off_loop(index.search, q, folder, offset, limit)
        else:
            reply = await self._off_loop(index.listing, folder, offset, limit)
        if reply is None:
            return self._fail(404, "not found")                  # `dir` is no folder of the index
        return self._json(200, {"root": root.name, "q": q, **reply, "offset": offset, "limit": limit})

    # ------------------------------------------------------------------ export (I11.3)
    _EXPORT_KEYS = ("format", "parts", "preset", "defl", "angle", "ascii")

    async def _make_export(self, d, tab, spec):
        """The one place an export is made: `(bytes, file name, skipped names)` of the tab `tab` of the open Document
        `d` as it is now. `spec` is {"format": "step" | "stl", "parts": a list of part ids or None, and for an STL
        "preset", "defl", "angle", "ascii" (the values of GET .../export, strings or JSON numbers; absent or None
        leaves one out)}. Raises the session's error (a 400) for a format that is not step or stl, a tab that is not
        a Part Studio or Assembly, `parts` on an Assembly, an unknown part id, an option out of range, or nothing
        left to write. The file name is `<tab name>.step` / `.stl` made safe by `export_options.export_file_name`.
        The engine call runs off the event loop under the Document's session lock; no Document state changes, so a
        read-only Document can export."""
        from . import export_options as EO
        fmt = str(spec.get("format") or "").lower()
        if fmt not in ("step", "stl"):
            raise self.session_error("format must be step or stl")
        parts = spec.get("parts")
        if parts is not None:
            if (not isinstance(parts, (list, tuple)) or not parts or len(parts) > MAX_EXPORT_PARTS
                    or not all(isinstance(p, str) and 0 < len(p) <= 64 for p in parts)):
                raise self.session_error(f"parts must be 1 to {MAX_EXPORT_PARTS} part ids")
        try:
            options = EO.stl_options(*(spec.get(k) for k in ("preset", "defl", "angle", "ascii")))
        except ValueError as e:
            raise self.session_error(str(e)) from e

        def work():
            row = next((t for t in d.session.tabs() if t["id"] == tab), None)
            if row is None:
                raise self.session_error(f"no tab {tab!r} in this Document")
            if row["kind"] not in ("studio", "assembly"):
                raise self.session_error(f"a {row['kind']} tab cannot be exported to STEP or STL")
            if parts is not None and row["kind"] != "studio":
                raise self.session_error("parts is for a Part Studio; an Assembly exports its shown instances")
            got = d.session.export(tab, fmt, parts, options)
            return got["data"], EO.export_file_name(row["name"], fmt), got["skipped"]
        return await self._in_session(d, work)

    async def _export(self, d, tab, request):
        """GET /documents/<id>/tabs/<tab>/export (see "Export" in the module docstring): `_make_export`, then the
        bytes as a download."""
        from urllib.parse import quote
        q = request.query
        for k in self._own_query(request):
            if k not in self._EXPORT_KEYS or len(q.getall(k)) != 1:
                return self._fail(400, f"query {k!r}: not one of {', '.join(self._EXPORT_KEYS)}, or given twice")
        spec = {k: q.get(k) for k in self._EXPORT_KEYS}
        if spec["parts"] is not None:
            spec["parts"] = spec["parts"].split(",")
        data, name, skipped = await self._make_export(d, tab, spec)
        ascii_name = "".join(c if c.isascii() and (c.isalnum() or c in " ._-") else "_" for c in name)
        return self._send(200, data, "model/stl" if name.endswith(".stl") else "model/step", [
            ("Content-Disposition", f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"),
            ("X-FreeShape-Skipped", ", ".join(quote(n, safe=" ") for n in skipped))])

    async def _drawing_export(self, d, tab, fmt):
        """GET /documents/<id>/tabs/<tab>/drawing.svg|.dxf|.pdf (I4.10, I4.11): the Drawing tab's sheet as it is now, as a
        download. Nothing is written to a server folder, so hosted mode (no export roots) serves it too."""
        from urllib.parse import quote
        from . import export_options as EO

        def work():
            row = next((t for t in d.session.tabs() if t["id"] == tab), None)
            if row is None:
                raise self.session_error(f"no tab {tab!r} in this Document")
            if row["kind"] != "drawing":
                raise self.session_error(f"a {row['kind']} tab has no drawing to export as {fmt.upper()}")
            return d.session.export(tab, fmt, None, {})["data"], EO.export_file_name(row["name"], fmt)
        data, name = await self._in_session(d, work)
        ascii_name = "".join(c if c.isascii() and (c.isalnum() or c in " ._-") else "_" for c in name)
        return self._send(200, data, {"svg": "image/svg+xml", "dxf": "application/dxf", "pdf": "application/pdf"}[fmt], [
            ("Content-Disposition", f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}")])

    # ------------------------------------------------------------------ export roots (I11.13)
    _SAVE_KEYS = ("root", "name", "replace") + _EXPORT_KEYS

    @staticmethod
    def _check_export_roots(export_roots, file_roots, folder, root, data_dir, registry):
        """ER.OverlapError (a ValueError) for an export root that shares a name with a file root or another export
        root, or overlaps a Document, the Documents root, the data folder or a file root."""
        if not export_roots:
            return
        names = [n for n, _ in export_roots]
        if len(set(names)) != len(names) or set(names) & {n for n, _ in file_roots}:
            raise ER.OverlapError("an export root's name must differ from every other root's name")
        protected = [("the Document folder", folder), ("the Documents root", root), ("the data folder", data_dir)]
        protected += [(f"file root {n!r}", p) for n, p in file_roots]
        if registry is not None:
            protected += [("a Document in the registry", row["path"]) for row in registry.list_documents()]
        ER.check_overlaps(export_roots, protected)

    async def _export_save(self, d, tab, body):
        """POST .../export (see "Export roots" in the module docstring): `_make_export`, then `ExportRoot.write` off
        the event loop. The reply and every error name the root and the file name only."""
        for k in body:
            if k not in self._SAVE_KEYS:
                return self._fail(400, f"body key {k!r}: not one of {', '.join(self._SAVE_KEYS)}")
        name, replace, root_name = body.get("name"), body.get("replace", False), body.get("root")
        if not isinstance(root_name, str):
            return self._fail(400, 'the body must name an export root: {"root": name, ...}')
        if (name is not None and not isinstance(name, str)) or not isinstance(replace, bool):
            return self._fail(400, "name must be a string and replace true or false")
        root = self.export_roots.get(root_name)
        if root is None:
            return self._fail(404, "not found")
        data, made, skipped = await self._make_export(d, tab, {k: body.get(k) for k in self._EXPORT_KEYS})
        fname = made if name is None else ER.clean_export_name(name, "stl" if made.endswith(".stl") else "step")
        if len(data) > MAX_EXPORT_SAVE:
            return self._fail(413, f"the export is over {MAX_EXPORT_SAVE} bytes")
        try:
            replaced = await self._off_loop(root.write, fname, data, replace)
        except ER.ExportError as e:
            if e.code == "exists":
                return self._fail(409, "exists", name=fname, root=root.name)
            return self._fail(e.status, str(e))
        return self._json(201, {"root": root.name, "name": fname, "bytes": len(data), "replaced": replaced,
                                "skipped": list(skipped)})

    # ------------------------------------------------------------------ feature dialogs (I5.3)
    def _dialog_client(self, request):
        client = request.headers.get("X-Client-Id")
        if client is None:
            raise self.session_error("X-Client-Id is required: a dialog belongs to a client")
        return self._edit_meta(client, None)[0]

    def _client_dialogs(self, client, make=False):
        """The client's {dialog id: (Document id, FeatureDialog)} table in its registry entry, or None. `make`: the
        entry is created (and left to expire like any other) when the client has no socket yet."""
        entry = self.clients.get(client)
        if entry is None and make:
            self.clients.attach(client)
            self.clients.detach(client)                       # no socket: the expiry timer starts now
            entry = self.clients.get(client)
        return None if entry is None else entry.data.setdefault("dialogs", {})

    def drop_dialogs(self, doc_id):
        """Forget every client's dialogs on the Document `doc_id` (it closed)."""
        for client in self.clients.ids():
            table = (self.clients.get(client).data or {}).get("dialogs") or {}
            for did in [k for k, (doc, _) in table.items() if doc == doc_id]:
                del table[did]
            mates = (self.clients.get(client).data or {}).get("mate_dialogs") or {}
            for did in [k for k, (doc, _) in mates.items() if doc == doc_id]:
                del mates[did]
            rels = (self.clients.get(client).data or {}).get("relation_dialogs") or {}
            for did in [k for k, (doc, _) in rels.items() if doc == doc_id]:
                del rels[did]
            images = (self.clients.get(client).data or {}).get("images") or {}
            for k in [k for k in images if k[0] == doc_id]:        # I12.2: the uploads' record goes with the Document
                del images[k]

    # ------------------------------------------------------------------ mate dialogs (I10.5)
    def _client_mate_dialogs(self, client, make=False):
        """The client's {dialog id: (Document id, tab id)} table of mate dialogs (the dialogs themselves live in the
        Assembly tab's engine worker, freeshape/mate_session.py), or None. `make` as in `_client_dialogs`."""
        entry = self.clients.get(client)
        if entry is None and make:
            self._client_dialogs(client, make=True)
            entry = self.clients.get(client)
        return None if entry is None else entry.data.setdefault("mate_dialogs", {})

    def _open_dialog_count(self, client=None):
        """Feature and mate dialogs open for `client`, or for every client when None."""
        def of(c):
            data = self.clients.get(c).data or {}
            return (len(data.get("dialogs") or {}) + len(data.get("mate_dialogs") or {})
                    + len(data.get("relation_dialogs") or {}))
        return of(client) if client is not None else sum(of(c) for c in self.clients.ids())

    async def _close_mates(self, items):
        """Tell the workers to forget mate dialogs [(Document id, tab, dialog id)] (an expired client's)."""
        for doc_id, tab, did in items:
            d = self.docs.get(doc_id)
            if d is None:
                continue
            try:
                await self._in_session(d, lambda: d.session.close_mate_dialog(tab, did))
            except Exception:                                    # noqa: BLE001  (the tab or its worker went away)
                pass

    # ------------------------------------------------------------------ relation dialogs (I2.4)
    def _client_relation_dialogs(self, client, make=False):
        """The client's {dialog id: (Document id, tab id)} table of relation dialogs (the dialogs live in the Assembly
        tab's engine worker, freeshape/relation_session.py), or None. `make` as in `_client_dialogs`."""
        entry = self.clients.get(client)
        if entry is None and make:
            self._client_dialogs(client, make=True)
            entry = self.clients.get(client)
        return None if entry is None else entry.data.setdefault("relation_dialogs", {})

    async def _close_relations(self, items):
        """Tell the workers to forget relation dialogs [(Document id, tab, dialog id)]."""
        for doc_id, tab, did in items:
            d = self.docs.get(doc_id)
            if d is None:
                continue
            try:
                await self._in_session(d, lambda: d.session.close_relation_dialog(tab, did))
            except Exception:                                    # noqa: BLE001  (the tab or its worker went away)
                pass

    async def _relation_dialog(self, d, tab, verb, body, request):
        """The relation dialog routes; see "Relation dialogs" in the module docstring."""
        client = self._dialog_client(request)
        allowed = {"open": ("type", "relation"), "update": RELATION_UPDATE_KEYS}.get(verb, ())
        extra = sorted(str(k) for k in body if k not in allowed)
        if extra:
            return self._fail(400, f"{extra[0][:40]}: unknown field")
        if verb == "open":
            if "relation" in body and "type" in body:
                return self._fail(400, "relation: give either a relation to edit or a type, not both")
            table = self._client_relation_dialogs(client, make=True)
            if self._open_dialog_count(client) >= MAX_DIALOGS:
                return self._fail(409, f"a client may hold at most {MAX_DIALOGS} open dialogs")
            if self._open_dialog_count() >= MAX_DIALOGS_TOTAL:
                return self._fail(409, "too many open dialogs")

            def work():
                did, got = d.session.open_relation_dialog(tab, body.get("type"), body.get("relation"))
                return did, got, d.revisions.get(tab)
            did, got, revision = await self._in_session(d, work)
            table[did] = (d.key, tab)
            return self._json(201, {"dialog": did, "document": d.id, "tab": tab, "revision": revision, **got})
        did = _RELATION_PATH.match(request.raw_path.split("?", 1)[0]).group(3)
        table = self._client_relation_dialogs(client)
        if table is None or table.get(did) != (d.key, tab):
            return self._fail(404, "not found")                  # another client's dialog is not found either
        if verb == "update":
            got = await self._in_session(d, lambda: (d.session.update_relation_dialog(tab, did, body),
                                                     d.revisions.get(tab)))
            return self._json(200, {"dialog": did, "document": d.id, "tab": tab, "revision": got[1], **got[0]})
        if verb == "cancel":
            table.pop(did, None)
            await self._close_relations([(d.key, tab, did)])
            return self._json(200, {"cancelled": True})
        edit = await self._in_session(d, lambda: d.session.relation_dialog_edit(tab, did))       # accept
        rebuilt = await self._edit(d, tab, edit, client, None)
        table.pop(did, None)
        await self._close_relations([(d.key, tab, did)])
        return self._json(200, {"rebuilt": rebuilt, "revision": d.revisions.get(tab),
                                "relation": edit["relation"]["id"]})

    async def _mate_dialog(self, d, tab, verb, body, request):
        """The mate dialog routes; see "Mate dialogs" in the module docstring."""
        client = self._dialog_client(request)
        allowed = {"open": ("type", "picks", "mate"), "update": MATE_UPDATE_KEYS}.get(verb, ())
        extra = sorted(str(k) for k in body if k not in allowed
                       and not (verb == "update" and MATE_LIMIT_KEY.match(str(k))))
        if extra:
            return self._fail(400, f"{extra[0][:40]}: unknown field")
        if verb == "open":
            if "mate" in body and ("type" in body or "picks" in body):
                return self._fail(400, "mate: give either a mate to edit or a type and picks, not both")
            table = self._client_mate_dialogs(client, make=True)
            if self._open_dialog_count(client) >= MAX_DIALOGS:
                return self._fail(409, f"a client may hold at most {MAX_DIALOGS} open dialogs")
            if self._open_dialog_count() >= MAX_DIALOGS_TOTAL:
                return self._fail(409, "too many open dialogs")

            def work():
                did, got = d.session.open_mate_dialog(tab, body.get("type"), body.get("mate"), body.get("picks", []))
                return did, got, d.revisions.get(tab)
            did, got, revision = await self._in_session(d, work)
            table[did] = (d.key, tab)
            return self._json(201, {"dialog": did, "document": d.id, "tab": tab, "revision": revision, **got})
        did = _MATE_PATH.match(request.raw_path.split("?", 1)[0]).group(3)
        table = self._client_mate_dialogs(client)
        if table is None or table.get(did) != (d.key, tab):
            return self._fail(404, "not found")                  # another client's dialog is not found either
        if verb == "update":
            got = await self._in_session(d, lambda: (d.session.update_mate_dialog(tab, did, body),
                                                     d.revisions.get(tab)))
            return self._json(200, {"dialog": did, "document": d.id, "tab": tab, "revision": got[1], **got[0]})
        if verb == "cancel":
            table.pop(did, None)
            await self._close_mates([(d.key, tab, did)])
            return self._json(200, {"cancelled": True})
        edit = await self._in_session(d, lambda: d.session.mate_dialog_edit(tab, did))       # accept
        rebuilt = await self._edit(d, tab, edit, client, None)
        table.pop(did, None)
        await self._close_mates([(d.key, tab, did)])
        return self._json(200, {"rebuilt": rebuilt, "revision": d.revisions.get(tab), "mate": edit["mate"]["id"]})

    async def _dialog(self, d, tab, verb, body, request):
        """The dialog routes; see "Dialogs" in the module docstring."""
        if verb == "types":
            return await self._feature_types(d, tab, request)
        client = self._dialog_client(request)
        match = _DIALOG_PATH.match(request.raw_path.split("?", 1)[0])
        allowed = {"update": ("values",), "new": ("type", "picks", "params"),
                   "calibrate": CALIBRATE_KEYS}.get(verb, ())
        extra = sorted(str(k) for k in (body or {}) if k not in allowed)
        if extra:
            return self._fail(400, f"{extra[0][:40]}: unknown field")
        if verb == "open":
            return await self._dialog_open(d, tab, match.group(3), client)
        if verb == "new":
            return await self._dialog_open(d, tab, None, client, body)
        table = self._client_dialogs(client)
        hit = None if table is None else table.get(match.group(6))
        if hit is None or hit[0] != d.key or hit[1].tab != tab:
            return self._fail(404, "not found")                  # another client's dialog is not found either
        dialog, did = hit[1], match.group(6)
        if verb == "preview":
            got = dialog.preview
            if got is None or got["data"] is None:
                return self._fail(404, "no preview")
            return self._send(200, got["data"], "application/octet-stream", [("X-Preview", str(got["n"]))])
        if verb == "base":                                       # F3: the model the dialog picks against
            data, revision = await self._in_session(d, lambda: (d.session.dialog_base(dialog), d.revisions.get(tab)))
            return self._send(200, data, "application/octet-stream", [("X-Revision", str(revision))])
        if verb == "cancel":
            table.pop(did, None)
            dialog.preview = None                                # the preview goes with the dialog
            self._unclaim(getattr(dialog, "claim", None), client)
            return self._json(200, {"cancelled": True})
        if not self._holds_claim(getattr(dialog, "claim", None), client):   # I4.3: lapsed holder
            return self._fail(409, "you no longer hold this feature: its claim ended; cancel the dialog")
        if verb in ("update", "calibrate"):
            def work():
                if verb == "update":
                    parsed = dialog.check(body.get("values"))
                    errors, active = dialog.apply(parsed)
                else:                                            # I12.2: the same answer as an update's
                    dialog.calibrate(body.get("p0"), body.get("p1"), body.get("distance"),
                                     body.get("centre", False), body.get("snap", False))
                    errors, active = {}, None
                try:
                    n, fut = d.session.preview_dialog(dialog)
                except self.session_error as e:                  # a preview that cannot be asked for: say why
                    n, fut = None, e
                return errors, active, self._dialog_view(dialog), n, fut
            errors, active, view, n, fut = await self._in_session(d, work)
            self._spawn(self._deliver_preview(d, tab, did, dialog, client, n, fut))
            return self._json(200, {**view, "active": active, "errors": errors, "preview": n})
        feature = await self._in_session(d, dialog.result)       # accept
        edit = {"op": "add_feature" if dialog.is_new else "replace_feature", "feature": feature}   # no index: at the bar
        opened = getattr(dialog, "opened", None)
        if opened is not None and getattr(d.session, "hosted", False):
            from .hosted.diff import dialog_edits            # I3.3: one set_param per changed key, one Microversion
            edits = dialog_edits(dialog.fid, opened, feature)
            if edits is not None:
                edit = edits
        if isinstance(edit, list) and not edit:              # nothing changed: nothing to commit
            rebuilt = []
        else:
            rebuilt = await self._edit(d, tab, edit, client, None)
        table.pop(did, None)
        dialog.preview = None
        self._unclaim(getattr(dialog, "claim", None), client)
        return self._json(200, {"rebuilt": rebuilt, "revision": d.revisions.get(tab)})

    async def _deliver_preview(self, d, tab, did, dialog, client, n, fut):
        """Wait for preview `n` of a dialog, keep it on the dialog and tell the client that owns the dialog, on its
        own sockets only. A preview a newer one superseded is dropped, and so is any preview of a dialog that has
        been accepted or cancelled (or whose Document closed) by the time it is ready."""
        from .engine import wire
        if isinstance(fut, Exception):
            got = {"preview": n, "ok": False, "outputs": None, "error": f"{dialog.feature.get('name')}: {fut}"}
        else:
            try:
                got = await asyncio.wrap_future(fut)
            except Exception as e:                               # noqa: BLE001  (a worker that stopped, ...)
                got = {"preview": n, "ok": False, "outputs": None, "error": f"{dialog.feature.get('name')}: {e}"}
        if got.get("superseded") or not self._dialog_alive(client, did, dialog, d):
            return
        data = None
        if got.get("outputs") is not None:
            data = await self._off_loop(wire.to_wire, got["outputs"])
        if not self._dialog_alive(client, did, dialog, d):
            return
        if dialog.preview is not None and n is not None and dialog.preview["n"] is not None \
                and dialog.preview["n"] > n:
            return                                               # an older answer after a newer one: not shown
        error = got.get("error")
        dialog.preview = {"n": n, "data": data, "error": error}
        message = {"type": "preview", "document": d.id, **self._ws_field(d), "tab": tab, "dialog": did, "feature": dialog.fid,
                   "preview": n, "revision": d.revisions.get(tab), "ok": bool(got.get("ok")),
                   "outputs": data is not None, "error": error}
        self._watch_offer(getattr(dialog, "claim", None), client, "preview",
                          lambda: {**message, "type": "watch.preview", "dialog": None})     # I4.2
        text = json.dumps(message)
        for ws, owner in list(self._sockets.items()):
            if owner == client and d.key in self._subs.get(ws, ()):
                try:
                    await asyncio.wait_for(ws.send_str(text), WS_SEND_TIMEOUT)
                except Exception:                                # noqa: BLE001
                    await ws.close()

    def _dialog_alive(self, client, did, dialog, d):
        """Is `dialog` still open as `did` of `client` on the open Document `d`?"""
        table = self._client_dialogs(client)
        hit = None if table is None else table.get(did)
        return hit is not None and hit[1] is dialog and self.docs.get(d.key) is d

    @staticmethod
    def _dialog_view(dialog):
        return {"description": dialog.description(), "values": dialog.values(), "fields": dialog.fields()}

    async def _dialog_open(self, d, tab, fid, client, body=None):
        import secrets
        image = None
        if fid is None:                                          # create mode (I6.1): validate before taking a slot
            ftype, picks = body.get("type"), body.get("picks", [])
            if not isinstance(ftype, str) or not 1 <= len(ftype) <= 64:
                return self._fail(400, "type: must be a feature type (a string)")
            if not isinstance(picks, list):
                return self._fail(400, "picks: must be a list")
            if picks:
                from . import picking
                try:
                    picking.parse_picks([dict(p, want=p.get("want", ["element"])) if isinstance(p, dict) else p
                                         for p in picks])
                except ValueError as e:
                    return self._fail(400, str(e))
            if "params" in body:                                 # I12.2: a Canvas for an image this client uploaded
                image = self._canvas_preset(client, d, tab, ftype, body["params"])
                if not isinstance(image, dict):
                    return image                                 # the refusal response
        table = self._client_dialogs(client, make=True)
        if len(table) >= MAX_DIALOGS:
            return self._fail(409, f"a client may hold at most {MAX_DIALOGS} open dialogs")
        if sum(len((self.clients.get(c).data.get("dialogs") or {})) for c in self.clients.ids()) >= MAX_DIALOGS_TOTAL:
            return self._fail(409, "too many open dialogs")
        pview = None if fid is not None else await self._person_view(d, tab)    # I5.8: hosted, a new feature

        choices = self._link_choices(d)                          # hosted: other Documents as a source
        cross = {} if choices is None else {"cross": choices}

        def work():
            if fid is not None:
                dialog = d.session.open_dialog(tab, fid, **cross)
            elif pview is None:
                dialog = d.session.start_dialog(tab, ftype, picks, image, **cross)
            else:                                                # at the person's own bar
                from .hosted import view as V
                at = V.insert_index(pview, d.session.outputs(tab))
                dialog = d.session.start_dialog(tab, ftype, picks, image, **_at_kw(at), **cross)
            return dialog, self._dialog_view(dialog), d.revisions.get(tab)
        try:                                                     # I4.1: an existing feature's dialog takes its claim
            claim = self._claim(d, tab, fid, _PERSON.get(), client) if fid is not None else None
        except self._claimed_error() as e:
            self.claims.watch(e.claim.key, client)               # I4.2
            return self._json(409, {**e.message(), "error": str(e)})
        try:
            await self._after_ending(claim)                      # I4.4: a sketch of the feature still being committed
            dialog, view, revision = await self._in_session(d, work)
        except BaseException:
            self._unclaim(claim, client)
            raise
        dialog.claim = claim
        if getattr(d.session, "hosted", False) and not dialog.is_new:   # I3.3: what the accept is diffed against
            from .hosted.diff import opened_feature
            dialog.opened = opened_feature(dialog)
        did = secrets.token_hex(8)
        table[did] = (d.key, dialog)
        return self._json(201, {"dialog": did, "document": d.id, "tab": tab, "feature": fid, "type": dialog.type,
                                "name": dialog.feature.get("name"), "revision": revision, **view, "active": None})

    async def _feature_types(self, d, tab, request):
        """GET .../tabs/<tab>/features/types[?picks=<JSON list of picks>]: 200 {"document", "tab", "revision",
        "types": [{"type", "label", "standard", "can_start"}]}. A query: no X-Client-Id, allowed read-only."""
        from . import picking
        query = request.raw_path.split("?", 1)[1] if "?" in request.raw_path else ""
        args = request.query
        if set(self._own_query(request)) - {"picks"} or len(query) > MAX_PICKS_QUERY:
            return self._fail(400, "only ?picks=<JSON>, at most %d characters, is accepted" % MAX_PICKS_QUERY)
        picks = []
        if "picks" in args:
            try:
                picks = json.loads(args["picks"])
                if picks != []:                                  # [] is no selection
                    picking.parse_picks([dict(p, want=p.get("want", ["element"])) if isinstance(p, dict) else p
                                         for p in picks] if isinstance(picks, list) else picks)
            except (ValueError, RecursionError) as e:
                return self._fail(400, f"picks: {e}"[:200])
        def work():
            return d.session.startable_types(tab, picks), d.revisions.get(tab)
        can, revision = await self._in_session(d, work)
        from . import dialog_schema as DSC
        from .features import FEATURE_LABELS
        custom = set(DSC.custom_feature_types())
        types = [{"type": t, "label": FEATURE_LABELS.get(t) or t.replace("_", " ").capitalize(), "standard": t not in custom,
                  "can_start": bool(can.get(t))} for t in DSC.startable_feature_types()]
        return self._json(200, {"document": d.id, "tab": tab, "revision": revision, "types": types})

    async def _assembly_types(self, d, tab):
        """GET .../tabs/<tab>/assembly/types: the mate and relation types of freeshape/assembly.py (see "Assembly
        types" in the module docstring). 400 for a tab that is not an Assembly."""
        kind = await self._in_session(d, lambda: next((t["kind"] for t in d.session.tabs() if t["id"] == tab), None))
        if kind != "assembly":
            return self._fail(400, f"tab {tab!r} is a {kind}, not an assembly")
        from . import assembly as ASM
        mates = [{"id": t, "label": label, "help": tip, "freedoms": list(ASM.MATE_VALUE_DOFS[t])}
                 for t, (label, tip) in ASM.MATE_TYPES.items()]
        relations = [{"id": t, "label": spec["label"], "help": spec["help"]} for t, spec in ASM.RELATION_TYPES.items()]
        return self._json(200, {"document": d.id, "tab": tab, "mates": mates, "relations": relations})

    async def _standard_parts(self, d, tab):
        """GET .../tabs/<tab>/assembly/standard-parts: the Standard part types of the installed Plugins (see "Standard
        parts" in the module docstring). 400 for a tab that is not an Assembly."""
        kind = await self._in_session(d, lambda: next((t["kind"] for t in d.session.tabs() if t["id"] == tab), None))
        if kind != "assembly":
            return self._fail(400, f"tab {tab!r} is a {kind}, not an assembly")
        return self._json(200, {"document": d.id, "tab": tab, "types": standard_catalogue()})

    async def _standard_plan(self, d, tab, body):
        """POST .../tabs/<tab>/assembly/standard-plan {"type", "picks": [{instance, kind, index, point?}], "params"?}: what
        `insert_standard` would do with those hole picks (see "Standard parts" in the module docstring). A query: no
        edit, no revision, allowed on a read-only Document. 400 for a bad body, a type that is not installed, a bad pick
        or a tab that is not an Assembly."""
        extra = sorted(str(k) for k in body if k not in ("type", "picks", "params"))
        if extra:
            return self._fail(400, f"{extra[0][:40]}: unknown field")
        type_id, picks, params = body.get("type"), body.get("picks"), body.get("params")
        if not isinstance(type_id, str) or not type_id:
            return self._fail(400, "type: must be a Standard part type id")
        if not isinstance(picks, list):
            return self._fail(400, "picks: must be a list")
        if params is not None and not isinstance(params, dict):
            return self._fail(400, "params: must be an object")
        plan, revision = await self._in_session(
            d, lambda: (d.session.plan_standard(tab, type_id, picks, params), d.revisions.get(tab)))
        return self._json(200, {"document": d.id, "tab": tab, "revision": revision, **plan})

    async def _rename_tab(self, d, tab, body):
        """POST /documents/<id>/tabs/<tab>/rename {"name": ...}: 200 {"tab": <tab>, "tabs": [...]}."""
        check = self._check_name(body.get("name"))
        if check is not None:
            return check
        _, tabs = await self._tabs_changed(d, lambda: d.session.rename_tab(tab, body["name"]))
        return self._json(200, {"document": d.id, "tab": next(t for t in tabs if t["id"] == tab), "tabs": tabs})

    async def _delete_tab(self, d, tab):
        """DELETE /documents/<id>/tabs/<tab>: 200 {"deleted": id, "tabs": [...]}; 409 naming the tabs that link to it."""
        from .session import TabLinked
        try:
            _, tabs = await self._tabs_changed(d, lambda: d.session.delete_tab(tab))
        except TabLinked as e:
            return self._fail(409, str(e), document=d.id, tab=e.tab, linked_by=e.linked_by)
        return self._json(200, {"document": d.id, "deleted": tab, "tabs": tabs})

    def _check_name(self, name):
        """None if `name` is a valid tab name, else the 400 response."""
        from .session import check_tab_name
        try:
            check_tab_name(name)
        except self.session_error as e:
            return self._fail(400, str(e))
        return None

    async def _save(self, d, client):
        if not getattr(d.session, "hosted", False):            # hosted: drafts hold open sketches (I4.4)
            await self._save_open_sketches(d, client)                  # FS-78 (#76): the file has what a sketch shows

        def work():
            d.check_writable()
            saved = d.session.save()
            d.seq += 1
            if getattr(d, "kept_sketches", None):
                self._autosave_write(d)              # a gone client's sketch is still only in the autosave: keep it
            else:
                if self.data_dir is not None and d.file_lock is not None:
                    AS.remove(self.data_dir, d.file_lock.instance)     # saved: nothing left to recover
                d.written = d.seq
            return saved, self._tab_view(d)
        try:
            saved, tabs = await self._in_session(d, work)
        except DocumentLocked:
            if d.lost:
                await self._lost(d)
            raise
        await self._announce(d, {"type": "changed", "document": d.id, "client": client, "base": None, "rebuilt": [],
                                 "revisions": {}, "saved": saved}, tabs)
        return saved

    async def _announce(self, d, changed, tabs):
        await self._broadcast(changed, d)
        await self._push_tabs(d, tabs)
        if changed.get("rebuilt"):
            await self._refresh_sketch_frames(d, changed["rebuilt"])

    def _ws_field(self, d):
        """{"workspace": name} for the replies and pushes of a hosted session, {} in folder mode (always main there; I1.10)."""
        return {"workspace": d.workspace} if self.hosted is not None else {}

    async def _push_person(self, d, person, message):
        """`message` to the sockets of the person with id `person` subscribed to session `d` (I3.4)."""
        message = {**message, "document": d.id, **self._ws_field(d)}
        for ws in [ws for ws in self._sockets if d.key in self._subs.get(ws, ())
                   and getattr(self._ws_person.get(ws), "id", None) == person]:
            await self._push(ws, message)

    async def _broadcast(self, message, d):
        """`message` as JSON text to every socket subscribed to the session `d` (its Document and Workspace); one that
        is slow or dead is dropped. Under --hosted the message names its Workspace."""
        message = {**message, **self._ws_field(d)}
        sockets = [ws for ws in self._sockets if d.key in self._subs.get(ws, ())]
        if not sockets:
            return
        text = json.dumps(message)

        async def one(ws):
            try:
                await asyncio.wait_for(ws.send_str(text), WS_SEND_TIMEOUT)
            except Exception:                                    # noqa: BLE001
                await ws.close()
        await asyncio.gather(*(one(ws) for ws in sockets), return_exceptions=True)

    # ------------------------------------------------------------------ the live channel
    async def _hello(self, client, d):
        """The hello for Document `d`, or (no Document subscribed yet) one with `document` null."""
        if d is None:
            return {"type": "hello", "client": client, "document": None, "tabs": [], **_person_field()}
        tabs, _ = await self._off_loop(self._tabs_now, d)
        if d.tabs_sig is None:
            d.tabs_sig = json.dumps([{k: v for k, v in t.items() if k != "revision"} for t in tabs], sort_keys=True)
        state = await self._off_loop(d.lock_state)
        return {"type": "hello", "client": client, "document": {"id": d.session.id, "name": d.session.name},
                **self._ws_field(d), "tabs": tabs, **state, **_person_field()}

    async def _socket(self, request):
        """GET /ws: upgrade, then serve one socket until it closes. The Host and Origin rules apply before the
        upgrade. `?document=<id>` subscribes to that Document; a single-Document server subscribes to its one
        Document when none is named (the old client)."""
        from aiohttp import WSMsgType, web
        refused = check_host_origin(request.headers.get("Host"), request.headers.get("Origin"), self.hosts, self.origins)
        if refused is not None:
            return self._fail(*refused)
        client = request.query.get("client")
        if client is None:
            client = uuid.uuid4().hex
        elif _CLIENT_ID.match(client) is None:
            return self._fail(400, "the client id must be 8..64 letters, digits, '_' or '-'")
        want = request.query.get("document")
        if want is not None and _DOC_ID.fullmatch(want) is None:
            return self._fail(400, "the Document id must be 1..64 letters, digits, '_' or '-'")
        workspace = self._query_workspace(request)               # I1.10: &workspace=<name> goes with &document=<id>
        if not isinstance(workspace, str):
            return workspace
        if want is not None:
            want = session_key(want, workspace)
        ws = web.WebSocketResponse(heartbeat=WS_HEARTBEAT, max_msg_size=MAX_BODY)
        if not ws.can_prepare(request).ok:
            return self._fail(400, "a WebSocket upgrade is required")
        await ws.prepare(request)
        self.clients.attach(client)
        if self.claims is not None:
            self.claims.reconnect(client)                        # I4.1: the same client id keeps its claims
        self._sockets[ws] = client
        self._subs[ws] = set()
        self._ws_person[ws] = _PERSON.get()
        try:
            if want is None and self._single is not None:
                want = self._single.key
            if want is None:
                await self._push(ws, await self._hello(client, None))
            else:
                await self._subscribe(ws, client, want)
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    await self._message(ws, client, msg.data)
                elif msg.type == WSMsgType.BINARY:
                    await self._push(ws, {"type": "error", "message": "messages are JSON text"})
        except Exception as e:                                   # noqa: BLE001
            _log(f"socket {_clean(client, 16)}: {type(e).__name__}: {_clean(str(e), 300)}")
        finally:
            self._sockets.pop(ws, None)
            left = self._subs.pop(ws, None) or ()
            self._ws_person.pop(ws, None)
            if self._presence is not None:
                for key in left:
                    self._presence.leave(key, ws)
            self._watch_prune(client, left)
            self.clients.detach(client)
            self._claims_disconnected(client)
            for doc_id in left:
                if doc_id in self.docs:
                    self._arm_idle(self.docs[doc_id])
            if not ws.closed:
                await ws.close()
        return ws

    async def _subscribe(self, ws, client, doc_id):
        """Subscribe `ws` to open Document `doc_id` and send its hello, or send an error when it is not open. Under
        --hosted the person needs view (I2.3); without it they get the error of a Document that is not open."""
        named = {"document": split_key(doc_id)[0], **({"workspace": split_key(doc_id)[1]} if self.hosted is not None
                                                      else {})} if isinstance(doc_id, str) else {"document": None}
        if self.hosted is not None and isinstance(doc_id, str) \
                and await self._refused(split_key(doc_id)[0], "view") is not None:
            await self._push(ws, {"type": "error", **named, "message": "the Document is not open"})
            return
        # The Document is looked up, and the socket subscribed, under the open lock and after the access check's await:
        # an idle close (which holds the lock and closes only an unwatched Document) either ends before this, and the
        # client hears `closed`, or sees this socket and leaves the Document open. Never a hello for a closed session.
        async with self._open_lock:
            d = self.docs.get(doc_id) if isinstance(doc_id, str) and _DOC_ID.fullmatch(split_key(doc_id)[0]) else None
            if d is not None:
                self._subs[ws].add(d.key)
                self._disarm_idle(d)
            reason = self.closed_reasons.get(doc_id) if d is None and isinstance(doc_id, str) else None
        if d is None:
            if reason is not None:                               # a client that comes back after the idle close
                await self._push(ws, {"type": "closed", **named, "reason": reason})
                return
            await self._push(ws, {"type": "error", **named, "message": "the Document is not open"})
            return
        hello = await self._hello(client, d)
        await self._push(ws, hello)
        # I3.2: a background load may have pushed `tabs` to this socket while the hello was being made from the list
        # before it; the hello then arrived last and says "loading" for a tab that is ready. Send the newest list again.
        if _states(hello["tabs"]) != _states(d.tab_list):
            await self._push(ws, {"type": "tabs", "document": d.id, **self._ws_field(d), "tabs": [dict(t) for t in d.tab_list]})
        if self.hosted is not None:
            self._presence.join(d.key, ws, self._ws_person.get(ws), client)

    async def _presence_send(self, key, message):
        """Presence's send: `message` to the sockets of session `key`, if it is open."""
        d = self.docs.get(key)
        if d is not None:
            await self._broadcast({**message, "document": d.id}, d)

    async def _presence_message(self, ws, msg, doc_id):
        """A hosted `presence` message (I3.5): the socket's tab and selection. Viewing is enough: it changes no Document."""
        from .hosted import presence
        try:
            if not isinstance(doc_id, str) or doc_id not in self._subs.get(ws, ()) \
                    or await self._refused(split_key(doc_id)[0], "view") is not None:
                raise presence.Invalid("the message must name a subscribed Document")
            tab, selection = presence.parse(msg)
        except presence.Invalid as e:
            await self._push(ws, {"type": "error", "for": "presence", "message": str(e)})
            return
        self._presence.change(doc_id, ws, tab, selection)

    @staticmethod
    async def _push(ws, message):
        try:
            await asyncio.wait_for(ws.send_str(json.dumps(message)), WS_SEND_TIMEOUT)
        except Exception:                                        # noqa: BLE001
            await ws.close()

    async def _message(self, ws, client, text):
        try:
            msg = json.loads(text)
        except (ValueError, RecursionError):                     # a message nested past the parser's depth
            msg = None
        kind = msg.get("type") if isinstance(msg, dict) else None
        doc_id = msg.get("document") if isinstance(msg, dict) else None
        if doc_id is None and self._single is not None:
            doc_id = self._single.key                             # the old client names no Document
        elif isinstance(doc_id, str):                             # I1.10: with "workspace" (default main) the session's key
            workspace = msg.get("workspace", MAIN)
            named = isinstance(workspace, str) and (_WORKSPACE.fullmatch(workspace) is not None
                                                    or (self.hosted is not None and at_of(workspace) is not None))
            if not named or "@" in doc_id \
                    or (self.hosted is None and workspace != MAIN):
                await self._push(ws, {"type": "error", "id": msg.get("id"), "document": doc_id,
                                      "message": "workspace: one name of 1..64 letters, digits, '.', '_' or '-'"})
                return
            doc_id = session_key(doc_id, workspace)
        at = at_of(split_key(doc_id)[1]) if isinstance(doc_id, str) else None
        if at is not None and isinstance(kind, str) and (kind == "edit" or kind.startswith(("sketch.", "claim."))) \
                and await self._refused(split_key(doc_id)[0], "edit") is None:      # without it: the usual refusal
            await self._push(ws, {"type": "error", "id": msg.get("id"), "for": kind[:40],
                                  "document": split_key(doc_id)[0], "workspace": split_key(doc_id)[1],
                                  "message": "read_only", "error": "read_only", "at": at})
            return
        if kind == "ping":
            await self._push(ws, {"type": "pong", "t": msg.get("t")})
        elif kind in ("hello", "subscribe"):
            if doc_id is None:
                await self._push(ws, await self._hello(client, None))
            else:
                await self._subscribe(ws, client, doc_id)
        elif kind == "unsubscribe":
            self._subs[ws].discard(doc_id)
            if self._presence is not None:
                self._presence.leave(doc_id, ws)
            self._watch_prune(client, [doc_id])
            if doc_id in self.docs:
                self._arm_idle(self.docs[doc_id])
        elif kind == "edit":
            ident = msg.get("id")
            try:
                if self.hosted is not None and isinstance(doc_id, str):      # I2.3
                    refused = await self._refused(split_key(doc_id)[0], "edit")
                    if refused is not None:
                        raise self.session_error("the message must name an open Document" if refused[0] == 404
                                                 else refused[1])
                d = self.docs.get(doc_id) if isinstance(doc_id, str) else None
                if d is None:
                    raise self.session_error("the message must name an open Document")
                tab = msg.get("tab")
                if not isinstance(tab, str) or tab not in d.tab_ids:
                    raise self.session_error("unknown tab")
                if not isinstance(msg.get("edit"), dict):
                    raise self.session_error("an edit is a dict with an 'op' key")
                _, base = self._edit_meta(None, msg.get("base"))
                rebuilt = await self._edit(d, tab, msg["edit"], client, base)
            except DocumentLocked as e:
                await self._push(ws, {"type": "error", "id": ident, "document": e.document, "message": str(e),
                                      "locked": True, "holder": e.holder})
            except (self.session_error, LinkRefused) as e:
                await self._push(ws, {"type": "error", "id": ident, "message": str(e)})
            else:
                await self._push(ws, {"type": "edited", "id": ident, "document": d.id, **self._ws_field(d),
                                      "rebuilt": rebuilt})
        elif kind == "presence" and self.hosted is not None:
            await self._presence_message(ws, msg, doc_id)
        elif kind in ("watch", "unwatch") and self.hosted is not None:
            await self._watch_message(ws, client, msg, doc_id)
        elif kind in ("claim.request", "claim.answer", "claim.take") and self.hosted is not None:
            await self._claim_message(ws, client, msg, doc_id)          # I4.3
        elif isinstance(kind, str) and kind.startswith("sketch."):
            await self._sketch_message(ws, client, msg, doc_id)          # I7.3, see "Sketch sessions"
        else:
            await self._push(ws, {"type": "error", "message": "unknown message"})

    # ------------------------------------------------------------------ feature claims (I4.1, hosted/claims.py)
    def _claim(self, d, tab, fid, person, client):
        """Hosted: take the claim on feature `fid` of tab `tab` of session `d` for `client`; its key, or None in
        folder mode. Raises claims.Claimed when another client holds it."""
        if self.claims is None:
            return None
        key = (d.id, d.workspace, tab, fid)
        self.claims.claim(key, person, client)
        return key

    def _claimed_error(self):
        """claims.Claimed under --hosted; in folder mode () (an except clause that catches nothing), so folder mode
        loads no freeshape.hosted module."""
        if self.claims is None:
            return ()
        from .hosted.claims import Claimed
        return Claimed

    def _holds_claim(self, key, client):
        """May `client` still edit under claim `key`? True in folder mode and for a dialog or sketch with no claim."""
        return self.claims is None or key is None or self.claims.holds(key, client)

    def _unclaim(self, key, client):
        """`client` closed what it opened under the claim `key` (None: it took none)."""
        if self.claims is not None and key is not None:
            self.claims.release(key, client)

    def _claim_released(self, claim, reason):
        """The registry's on_release. A lapsed or expired claim is logged; a lapsed holder's open sketch is
        committed as its holder (I4.4; an expired client's sketch is committed by `_sketch_expiry`, which takes it
        before the claim ends). A granted or taken claim (I4.3) discards the former holder's dialog, commits its
        sketch and tells it `claim.lost`."""
        if reason in ("granted", "taken"):
            self._claim_handed(claim, reason)
        if reason == "lapsed":
            entry = self.clients.get(claim.client)
            sk = entry.data.get("sketch") if entry is not None else None
            if sk is not None and getattr(sk, "claim", None) == claim.key:
                del entry.data["sketch"]
                self._start_ending(sk, self.docs.get(sk.key), True)
        if reason in ("lapsed", "expired"):
            _log(f"claim {reason}: tab {_clean(str(claim.key[2]), 64)} feature {_clean(str(claim.key[3]), 64)} "
                 f"client {_clean(claim.client, 16)}")

    def _claim_handed(self, former, reason):
        """`former`, the Claim as its holder had it, went to another client (`reason` "granted" or "taken"): discard
        the dialogs it opened on the feature, as cancel does, and tell its sockets `claim.lost`."""
        discarded = False
        table = self._client_dialogs(former.client)
        for did, (_, dialog) in list((table or {}).items()):
            if getattr(dialog, "claim", None) == former.key:
                del table[did]
                dialog.preview = None
                discarded = True
        entry = self.clients.get(former.client)
        sk = entry.data.get("sketch") if entry is not None else None
        ending = None
        if sk is not None and getattr(sk, "claim", None) == former.key:
            ending = self._claim_handed_sketch(former, sk, reason)
        now = self.claims.held.get(former.key)
        document, workspace, tab, feature = former.key
        message = {"type": "claim.lost", "document": document, "workspace": workspace, "tab": tab, "feature": feature,
                   "by": now.holder() if now is not None else None, "reason": reason, "discarded": discarded,
                   "committed": False}

        async def tell():
            if ending is not None:                               # I4.4: told once its sketch is in the model
                await asyncio.wait({ending})
                message["committed"] = bool(not ending.cancelled() and ending.exception() is None
                                            and ending.result())
            await self._claim_send(former.client, document, workspace, message)
        self._spawn(tell())

    def _claim_handed_sketch(self, former, sk, reason):
        """I4.4: the open sketch `sk` of `former`, whose claim was granted or taken (`reason`), is closed at once
        (the former holder's later sketch messages find no sketch open) and committed as its holder; the task doing
        that, whose result says whether it committed. The new holder's open waits for it (`_after_ending`)."""
        entry = self.clients.get(former.client)
        if entry is not None and entry.data.get("sketch") is sk:
            del entry.data["sketch"]
        return self._start_ending(sk, self.docs.get(sk.key), True)

    # ------------------------------------------------------------------ sketch drafts (I4.4, hosted/drafts.py)
    def _drafts(self):
        """The hosted backend's Drafts, or None (folder mode, or a backend without them)."""
        return getattr(self.hosted, "drafts", None) if self.hosted is not None else None

    def _draft_start(self, sk, key, written):
        """Hosted: give the just opened sketch `sk` its draft key and timer. `written`: the change count the stored
        row already shows."""
        from .hosted.drafts import DraftTimer
        sk.draft_key, sk.draft_written, sk.draft_seen, sk.draft_closed = key, written, written, False
        sk.draft_lock = asyncio.Lock()
        sk.draft_timer = DraftTimer(lambda: self._spawn(self._draft_write(sk)), self.draft_interval, self.draft_burst)

    def _draft_touch(self, sk):
        """After a sketch message: when the sketch changed since the last look, the draft timer runs on."""
        timer = getattr(sk, "draft_timer", None) if sk is not None else None
        if timer is not None and not sk.draft_closed and sk.changes != sk.draft_seen:
            sk.draft_seen = sk.changes
            timer.touch()

    async def _draft_write(self, sk):
        """Write `sk`'s draft when it changed since the last write. Writes of one sketch go one at a time, and none
        after the draft is dropped. Trouble is logged: the draft is a safety net, the session goes on."""
        drafts = self._drafts()
        if drafts is None or getattr(sk, "draft_key", None) is None:
            return
        async with sk.draft_lock:
            if sk.draft_closed:
                return
            with sk.lock:
                n, data = sk.changes, sk.draft()
            if n == sk.draft_written:
                return
            document, workspace = split_key(sk.key)
            person = getattr(sk, "person", None)
            try:
                await self._off_loop(drafts.write, document, workspace, sk.tab, sk.draft_key,
                                     None if person is None else person.id, data)
            except Exception as e:                               # noqa: BLE001
                _log(f"sketch draft not written: tab {_clean(str(sk.tab), 64)} sketch "
                     f"{_clean(str(sk.feature or sk.name), 64)}: {type(e).__name__}: {_clean(str(e), 200)}")
                return
            sk.draft_written = n

    async def _draft_drop(self, sk):
        """The sketch was committed or cancelled: delete its draft; no write follows."""
        drafts = self._drafts()
        if drafts is None or getattr(sk, "draft_key", None) is None:
            return
        sk.draft_timer.cancel()
        async with sk.draft_lock:
            sk.draft_closed = True
            document, workspace = split_key(sk.key)
            try:
                await self._off_loop(drafts.delete, document, workspace, sk.tab, sk.draft_key)
            except Exception as e:                               # noqa: BLE001
                _log(f"sketch draft not deleted: tab {_clean(str(sk.tab), 64)}: {type(e).__name__}: "
                     f"{_clean(str(e), 200)}")

    @staticmethod
    def _sketch_differs(sk, feature):
        """Would committing `feature` (`_kept_of(sk)`) change the model? A new sketch with nothing drawn would not."""
        if sk.stored is None:
            return bool((feature["params"].get("sketch") or {}).get("entities"))
        return json.dumps(feature, sort_keys=True) != json.dumps(sk.stored, sort_keys=True)

    def _start_ending(self, sk, d, commit):
        """Hosted: the open sketch `sk`, already out of its client's entry, ends without its holder's commit or
        cancel. Starts `_sketch_ended` as a task, recorded under the sketch's claim key until it is done, so the
        next open of the feature waits for it; returns the task."""
        timer = getattr(sk, "draft_timer", None)
        if timer is not None:
            timer.cancel()
        task = asyncio.get_running_loop().create_task(self._sketch_ended(sk, d, commit))
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)
        key = getattr(sk, "claim", None)
        if key is not None:
            self._ending[key] = task

            def done(t, key=key):
                if self._ending.get(key) is t:
                    del self._ending[key]
            task.add_done_callback(done)
        return task

    async def _after_ending(self, key):
        """Wait until the sketch of claim `key` that is being committed (`_start_ending`), if any, is in the model."""
        task = self._ending.get(key) if key is not None else None
        if task is not None:
            await asyncio.wait({task})

    async def _sketch_ended(self, sk, d, commit):
        """Hosted (I4.4): open sketch `sk` of open session `d` (None: gone) ended without its holder's sketch.commit
        or cancel: taken over, granted away, lapsed, its client expired, or its Document closed. With `commit`, a
        sketch that differs from its feature is written into its tab as one Microversion by its holder (the person
        and client that opened it), the path sketch.commit takes, and its draft is deleted; returns True when it
        committed. Without `commit`, when `d` is gone, or when the commit fails, the draft is written once more and
        kept, for the next sketch.open to restore."""
        if d is None or not commit:
            await self._draft_write(sk)
            return False
        with sk.lock:
            if sk.committing:
                return False                                     # its own sketch.commit is on its way and drops the draft
            sk.committing = True
        token = _PERSON.set(getattr(sk, "person", None))         # the Microversion is the holder's, not the taker's
        try:
            feature = self._kept_of(sk)["feature"]
            committed = self._sketch_differs(sk, feature)
            if committed:
                await self._commit_feature(d, sk, feature, getattr(sk, "holder", None))
        except Exception as e:                                   # noqa: BLE001
            _log(f"sketch not committed at its claim's end: tab {_clean(str(sk.tab), 64)} sketch "
                 f"{_clean(str(sk.feature or sk.name), 64)}: {type(e).__name__}: {_clean(str(e), 300)}")
            sk.committing = False
            await self._draft_write(sk)
            return False
        finally:
            _PERSON.reset(token)
        sk.committing = False
        await self._draft_drop(sk)
        return committed

    async def _end_sketches(self, d, reason):
        """Hosted: session `d` is closing (`reason`, see `_release_document`). Its open sketches are committed as
        their holders when the close is a POST close or idle; on a lost lease or a deleted Document they are not
        (another host may hold the Document, or nobody will) and their drafts are kept."""
        commit = reason in (None, "idle")
        tasks = []
        for client in self.clients.ids():
            data = self.clients.get(client).data
            sk = data.get("sketch")
            if sk is not None and sk.key == d.key:
                del data["sketch"]
                tasks.append(self._start_ending(sk, d, commit))
        if tasks:
            await asyncio.wait(tasks)

    async def _claim_send(self, client, document, workspace, message):
        """`message` to every socket of `client` subscribed to the session (document, workspace)."""
        key = session_key(document, workspace)
        sockets = [ws for ws, owner in list(self._sockets.items()) if owner == client and key in self._subs.get(ws, ())]
        await asyncio.gather(*(self._push(ws, message) for ws in sockets), return_exceptions=True)

    async def _claim_message(self, ws, client, msg, doc_id):
        """A hosted `claim.request`, `claim.answer` or `claim.take` message (I4.3). Asking and taking need edit access."""
        from .hosted.claims import ClaimError
        kind, ident = msg["type"], msg.get("id")
        try:
            if not isinstance(doc_id, str) or doc_id not in self._subs.get(ws, ()):
                raise ValueError("the message must name a subscribed Document")
            document, workspace = split_key(doc_id)
            tab, fid = msg.get("tab"), msg.get("feature")
            bare = kind == "claim.answer" and tab is None and fid is None
            if not bare and not all(isinstance(x, str) and 0 < len(x) <= 64 for x in (tab, fid)):
                raise ValueError("tab and feature: ids of at most 64 characters")
            if kind != "claim.answer":
                refused = await self._refused(document, "edit")
                if refused is not None:
                    raise ValueError("you need edit access to ask for a feature" if refused[0] == 403 else refused[1])
            if bare:                                             # the card's bare form: the one pending request
                mine = [c for c in self.claims.pending(client) if c.key[:2] == (document, workspace)]
                if len(mine) != 1:
                    raise ValueError("name the tab and feature: " + ("nobody is waiting for an answer" if not mine
                                     else "more than one request is waiting"))
                tab, fid = mine[0].key[2:]
            key = (document, workspace, tab, fid)
            person = self._ws_person.get(ws)
            if kind == "claim.request":
                c = self.claims.request(key, client, person)
                since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time()))
                from .hosted.claims import TAKE_AFTER, who
                self._spawn(self._claim_send(c.client, document, workspace, {
                    "type": "claim.requested", "document": document, "workspace": workspace, "tab": tab,
                    "feature": fid, "by": who(person), "since": since, "take_after": TAKE_AFTER}))
                reply = {**c.message(), "type": "claim.asked", "take_after": TAKE_AFTER}
            elif kind == "claim.answer":
                grant = msg.get("grant")
                if not isinstance(grant, bool):
                    raise ValueError("grant: true or false")
                r = self.claims.answer(key, client, grant)
                c = self.claims.held[key]
                fields = {"document": document, "workspace": workspace, "tab": tab, "feature": fid}
                await self._after_ending(key)                    # I4.4: the granted sketch is committed first
                if grant:
                    self._spawn(self._claim_send(r.client, document, workspace,
                                                 {**c.message(), "type": "claim.granted", "how": "granted"}))
                else:
                    self._spawn(self._claim_send(r.client, document, workspace, {"type": "claim.refused", **fields}))
                reply = {"type": "claim.answered", **fields, "grant": grant}
            else:
                self.claims.take(key, client)
                reply = {**self.claims.held[key].message(), "type": "claim.granted", "how": "taken"}
                await self._after_ending(key)                    # I4.4: the taken sketch is committed first
        except (ValueError, ClaimError) as e:
            await self._push(ws, {"type": "error", "id": ident, "for": kind, "message": str(e)})
            return
        await self._push(ws, {**reply, "id": ident})

    def _claims_disconnected(self, client):
        """`client`'s socket closed: when it was the last one, its claims lapse in claims.LAPSE seconds."""
        entry = self.clients.get(client)
        if self.claims is None or (entry is not None and entry.sockets > 0):
            return
        from .hosted.claims import LAPSE
        if self.claims.lapse_after_disconnect(client, LAPSE):
            asyncio.get_running_loop().call_later(LAPSE + 0.1, self.claims.sweep)

    # ------------------------------------------------------------------ watchers (I4.2, hosted/claims.py)
    def _open_sketch(self, client):
        entry = self.clients.get(client)
        return entry.data.get("sketch") if entry is not None else None

    def _watch_sketch(self, sk, of, out):
        """The holder's sketch `sk` made `out` (message type `of`): offer it to the claim's watchers."""
        if self.claims is None or sk is None:
            return
        self._watch_offer(getattr(sk, "claim", None), getattr(sk, "holder", None), "sketch" if of != "sketch.frame" else "frame",
                          lambda: self._watch_sketch_message(sk.claim, of, out))

    @staticmethod
    def _watch_sketch_message(key, of, out):
        document, workspace, tab, feature = key
        return {"type": "watch.sketch", "of": of, "document": document, "workspace": workspace, "tab": tab,
                "feature": feature, **{k: v for k, v in out.items() if k not in ("type", "id")}}

    async def _watch_prime(self, ws, c):
        """A new watcher of claim `c` gets the holder's current sketch at once (`watch.sketch` of `sketch.changed`),
        so it draws the holder's drag before the holder's first finished step. It reads the session's stored solve
        (view() solves nothing); the read waits for the session lock off the loop, as a step does. A dialog's
        claim has no sketch: nothing is sent."""
        sk = self._open_sketch(c.client)
        if sk is None or getattr(sk, "claim", None) != c.key or getattr(sk, "committing", False):
            return
        try:
            out = await self._off_loop(lambda: {"type": "sketch.changed", **self._locked_view(sk)})
        except Exception:                                        # noqa: BLE001  (the watcher just waits for a step)
            return
        if self.claims.held.get(c.key) is c:
            await self._push(ws, self._watch_sketch_message(c.key, "sketch.changed", out))

    @staticmethod
    def _locked_view(sk):
        with sk.lock:
            return sk.view()

    def _watch_offer(self, key, client, slot, make):
        """Offer `make()` to the watchers of claim `key` when `client` holds it and it has watchers."""
        if self.claims is None or key is None:
            return
        c = self.claims.held.get(key)
        if c is not None and c.client == client and c.watchers:
            self.claims.offer(c, slot, make())

    def _watch_deliver(self, claim, watchers, messages):
        """The registry's deliver: spawn the send, so the holder's path never waits for a watcher's socket."""
        self._spawn(self._watch_send(claim, watchers, messages))

    async def _watch_send(self, claim, watchers, messages):
        key = session_key(claim.key[0], claim.key[1])
        texts = [json.dumps(m) for m in messages]
        sockets = [ws for ws, owner in list(self._sockets.items()) if owner in watchers and key in self._subs.get(ws, ())]

        async def one(ws):
            try:
                for text in texts:
                    await asyncio.wait_for(ws.send_str(text), WS_SEND_TIMEOUT)
            except Exception:                                    # noqa: BLE001
                await ws.close()
        await asyncio.gather(*(one(ws) for ws in sockets), return_exceptions=True)

    def _watch_prune(self, client, keys):
        """`client` left the sessions `keys` (unsubscribed, or its socket closed): it watches nothing on a session
        none of its sockets is still subscribed to."""
        if self.claims is None:
            return
        for key in keys:
            if isinstance(key, str) and not any(owner == client and key in self._subs.get(w, ())
                                                for w, owner in self._sockets.items()):
                self.claims.unwatch_client(client, split_key(key))

    async def _watch_message(self, ws, client, msg, doc_id):
        """A hosted `watch` or `unwatch` message (I4.2). Viewing is enough: it changes no Document."""
        kind = msg["type"]
        tab, fid = msg.get("tab"), msg.get("feature")
        try:
            if not isinstance(doc_id, str) or doc_id not in self._subs.get(ws, ()) \
                    or await self._refused(split_key(doc_id)[0], "view") is not None:
                raise ValueError("the message must name a subscribed Document")
            if not all(isinstance(x, str) and 0 < len(x) <= 64 for x in (tab, fid)):
                raise ValueError("tab and feature: ids of at most 64 characters")
            key = (split_key(doc_id)[0], split_key(doc_id)[1], tab, fid)
            if kind == "unwatch":
                self.claims.unwatch(key, client)
                reply = {"type": "unwatched", "document": key[0], "workspace": key[1], "tab": tab, "feature": fid}
            else:
                c = self.claims.watch(key, client)
                if c is None:
                    raise ValueError("nobody else holds that feature")
                reply = {**c.message(), "type": "watching"}
        except ValueError as e:
            await self._push(ws, {"type": "error", "id": msg.get("id"), "for": kind, "message": str(e)})
            return
        await self._push(ws, {**reply, "id": msg.get("id")})
        if kind == "watch":
            await self._watch_prime(ws, c)

    # ------------------------------------------------------------------ sketch sessions (I7.3)
    def _sketch_expiry(self, then):
        """The registry's on_expire: an expired client's unfinished sketch is kept for the autosave (on the event
        loop, then off it), then `then(entry)` (the caller's own callback) runs."""
        def expired(entry):
            mates = (entry.data or {}).pop("mate_dialogs", None) or {}
            if mates:
                self._spawn(self._close_mates([(doc, tab, did) for did, (doc, tab) in mates.items()]))
            rels = (entry.data or {}).pop("relation_dialogs", None) or {}
            if rels:
                self._spawn(self._close_relations([(doc, tab, did) for did, (doc, tab) in rels.items()]))
            sk = (entry.data or {}).pop("sketch", None)
            if sk is not None:
                if self.claims is not None:                      # hosted (I4.4): committed as its holder
                    self._start_ending(sk, self.docs.get(sk.key), True)
                else:
                    self._spawn(self._keep_expired(sk))
            if self.claims is not None:
                self.claims.release_client(entry.client)         # I4.1: its sketch's and dialogs' claims
            if then is not None:
                then(entry)
        return expired

    async def _keep_expired(self, sk):
        d = self.docs.get(sk.key)
        if d is None:
            return                                               # its Document closed, and kept it then
        kept = [self._kept_of(sk)]
        await self._in_session(d, lambda: self._add_kept(d, kept))
        await self._autosave_one(d)

    @staticmethod
    def _kept_of(sk):
        """What the autosave keeps of an unfinished sketch: its feature dict with the session's params."""
        with sk.lock:
            stored = sk.stored
            if stored is not None:
                f = json.loads(json.dumps(stored))
                f["params"] = {**(f.get("params") or {}), **sk.params()}
            else:
                f = {"id": None, "type": "sketch", "name": sk.name, "suppressed": False, "params": sk.params()}
        return {"tab": sk.tab, "feature": f}

    def _take_sketches(self, d):
        """Take every client's sketch on Document `d` out of the registry; what the autosave keeps of them. Event
        loop thread (or after the loop stopped)."""
        kept = []
        for client in self.clients.ids():
            data = self.clients.get(client).data
            sk = data.get("sketch")
            if sk is not None and sk.key == d.key:
                del data["sketch"]
                kept.append(self._kept_of(sk))
        return kept

    @staticmethod
    def _add_kept(d, kept):
        """Session lock held. Add `kept` to the sketches every later autosave of `d` writes into its tabs."""
        if kept:
            d.kept_sketches = list(getattr(d, "kept_sketches", None) or ()) + kept
            d.seq += 1

    async def _keep_sketches(self, d):
        """`d` is closing: its unfinished sketches go to the autosave its close writes."""
        kept = self._take_sketches(d)
        if kept:
            await self._in_session(d, lambda: self._add_kept(d, kept))

    async def _sketch_message(self, ws, client, msg, doc_id):
        """One `sketch.*` message; the answer goes to `ws` only. Every failure is an `error` message naming the
        request (`for`), never a closed socket."""
        from .sketch_session import SketchError
        Claimed = self._claimed_error()
        kind = msg["type"]
        ident = msg.get("id")
        if not (ident is None or (isinstance(ident, int) and not isinstance(ident, bool) and abs(ident) < 2 ** 53)
                or (isinstance(ident, str) and len(ident) <= 64)):
            await self._push(ws, {"type": "error", "id": None, "for": kind[:40],
                                  "message": "id: must be a string of at most 64 characters or an integer"})
            return
        try:
            out = await self._sketch_do(client, kind, msg, doc_id, ws)
        except DocumentLocked as e:
            await self._push(ws, {"type": "error", "id": ident, "for": kind, "document": e.document,
                                  "message": str(e), "locked": True, "holder": e.holder})
        except Claimed as e:                                     # I4.1: another client holds the feature
            self.claims.watch(e.claim.key, client)               # I4.2: the refused client watches it
            await self._push(ws, {**e.message(), "id": ident, "for": kind})
            await self._watch_prime(ws, e.claim)
        except (self.session_error, SketchError) as e:
            self._log_refused(client, kind, e)
            await self._push(ws, {"type": "error", "id": ident, "for": kind[:40], "message": str(e)})
        except Exception as e:                                   # noqa: BLE001
            _log(f"sketch message {_clean(kind, 40)}: {type(e).__name__}: {_clean(str(e), 300)}")
            await self._push(ws, {"type": "error", "id": ident, "for": kind[:40], "message": "internal error"})
        else:
            if out is not None:                                  # a drag move is answered by its solve, later
                await self._push(ws, {**out, "id": ident})
                if out.get("type") == "sketch.changed":
                    self._watch_sketch(self._open_sketch(client), "sketch.changed", out)
        self._draft_touch(self._open_sketch(client))             # I4.4: hosted, the draft follows the sketch

    def _log_refused(self, client, kind, error):
        """One log line for a sketch message that was refused: the tab, the sketch (its feature id, or its name
        while it is new), the message type and the reason. A drag sends many moves a second, so a refused move
        is left out."""
        if kind == "sketch.drag.move":
            return
        entry = self.clients.get(client)
        sk = entry.data.get("sketch") if entry is not None else None
        where = "no sketch open" if sk is None else \
            f"tab {_clean(str(sk.tab), 64)} sketch {_clean(str(sk.feature or sk.name), 64)}"
        _log(f"sketch refused: {where}: {_clean(str(kind), 40)}: {_clean(str(error), 300)}")

    MAX_SKETCHES = 64                                            # sketch sessions open on this server at once

    _SKETCH_FIELDS = {"sketch.open": {"tab", "feature", "plane"}, "sketch.plane": {"plane"},
                      "sketch.add": {"shape", "picks", "construction", "radius", "sweep", "sides", "mode", "width",
                                     "minor", "closed", "constraints"},
                      "sketch.delete": {"ids"}, "sketch.construction": {"ids", "value"},
                      "sketch.undo": set(), "sketch.redo": set(), "sketch.state": set(), "sketch.commit": set(),
                      "sketch.cancel": set(), "sketch.constrain": {"tool", "picks"}, "sketch.unconstrain": {"constraint"},
                      "sketch.fits": {"selection"}, "sketch.dimension": {"picks", "pos", "kind", "value"},
                      "sketch.dimension.set": {"constraint", "value", "pos"}, "sketch.fillet": {"point", "radius"},
                      "sketch.trim": {"entity", "at"},
                      "sketch.extend": {"line", "end"},
                      "sketch.text": {"at", "text", "size", "font", "bold", "italic", "angle"},
                      "sketch.text.set": {"entity", "text", "size", "font", "bold", "italic", "angle"},
                      "sketch.use_edge": {"pick", "construction", "revision"},
                      "sketch.mirror": {"ids", "line", "preview"},
                      "sketch.offset": {"entity", "distance", "both", "preview"},
                      "sketch.linear_pattern": {"ids", "line", "at", "count", "spacing", "floor", "preview"},
                      "sketch.circular_pattern": {"ids", "centre", "count", "angle", "preview"},
                      "sketch.drag.begin": {"point", "entity", "at"},
                      "sketch.drag.move": {"at", "t"}, "sketch.drag.end": {"cancel"}}

    async def _sketch_do(self, client, kind, msg, doc_id, ws=None):
        from .sketch_session import SketchError
        fields = self._SKETCH_FIELDS.get(kind)
        if fields is None:
            raise SketchError(f"type: unknown sketch message (one of {', '.join(self._SKETCH_FIELDS)})")
        extra = sorted(str(k) for k in msg if k not in fields | {"type", "id", "document", "workspace"})
        if extra:
            raise SketchError(f"{extra[0][:40]}: unknown field")
        entry = self.clients.get(client)
        if entry is None:                                        # the socket attached it; gone only after it closed
            raise SketchError("this client has no registry entry")
        if kind == "sketch.open":
            if self.hosted is not None and isinstance(doc_id, str):
                await self._sketch_may(split_key(doc_id)[0])
            return await self._sketch_open(entry, msg, doc_id, self._ws_person.get(ws))
        sk = entry.data.get("sketch")
        if sk is None:
            raise SketchError("no sketch is open for this client")
        if self.hosted is not None and kind != "sketch.drag.move":   # a move belongs to a drag.begin that was checked
            await self._sketch_may(split_key(sk.key)[0])
        if kind not in ("sketch.cancel", "sketch.state") and not self._holds_claim(getattr(sk, "claim", None), client):
            raise SketchError("you no longer hold this feature: its claim ended; cancel the sketch")   # I4.3
        if "document" in msg and isinstance(msg["document"], str) \
                and session_key(msg["document"], msg.get("workspace")) != sk.key:
            raise SketchError("document: the open sketch is on another Document")
        body = {k: v for k, v in msg.items() if k in fields}
        if kind == "sketch.state":
            return {"type": "sketch.state", **await self._off_loop(self._sketch_full, sk)}
        if kind == "sketch.cancel":
            if entry.data.get("sketch") is sk:
                del entry.data["sketch"]
                self._unclaim(getattr(sk, "claim", None), client)
                await self._draft_drop(sk)                       # I4.4: a cancelled sketch keeps no draft
            return {"type": "sketch.cancelled", "document": sk.document, "tab": sk.tab, "feature": sk.feature}
        if kind == "sketch.commit":
            if sk.drag is not None:
                raise SketchError("a drag is in progress; end it first")
            return await self._sketch_commit(entry, sk, client)
        if kind.startswith("sketch.drag."):
            return await self._sketch_drag(sk, kind, msg, body, ws)
        if kind == "sketch.plane":
            return await self._sketch_replane(sk, body)

        got, on, was = None, [None], [None]
        if kind == "sketch.use_edge":                            # the engine answers which entity the edge gives
            d = self.docs.get(sk.key)
            if d is None:
                raise SketchError("the sketch's Document is not open")

            seen = body.pop("revision", None)                    # the revision of the edge list the pick is from
            if seen is not None and (isinstance(seen, bool) or not isinstance(seen, int)):
                raise SketchError("revision: must be a whole number (the revision of the edges the pick is from)")

            def project():
                with sk.lock:
                    if sk.committing:
                        raise SketchError("the sketch is being committed")
                    sk._not_dragging()
                    pick, plane = sk.use_edge_pick(body), sk.plane
                    on[0] = plane
                if seen is not None and seen != d.revisions.get(sk.tab):
                    raise SketchError("pick: the model has changed since this edge was shown; pick the edge again")
                return d.session.project_edge(sk.tab, plane, pick, **_at_kw(getattr(sk, "at", None)))
            got = await self._in_session(d, project)

        def step():
            with sk.lock:
                if sk.committing:
                    raise SketchError("the sketch is being committed")
                made = None
                if kind == "sketch.fits":
                    return {"type": "sketch.fitted", "selection": body.get("selection"), "tools": sk.fits(body)}
                if kind == "sketch.constrain":
                    res = sk.constrain(body)
                    return {"type": "sketch.constrained", **res, **sk.view()}
                if kind == "sketch.add":
                    made = sk.add(body)
                elif kind == "sketch.dimension":
                    made = sk.dimension(body)
                elif kind == "sketch.dimension.set":
                    made = sk.dimension_set(body)
                elif kind == "sketch.fillet":
                    made = sk.fillet(body)
                elif kind == "sketch.trim":
                    made = sk.trim(body)
                elif kind == "sketch.extend":
                    made = sk.extend(body)
                elif kind == "sketch.text":
                    made = sk.add_text(body)
                elif kind == "sketch.text.set":
                    made = sk.set_text(body)
                elif kind == "sketch.use_edge":
                    made = sk.use_edge(body, got, on[0])
                elif kind in ("sketch.mirror", "sketch.linear_pattern", "sketch.circular_pattern",
                              "sketch.offset"):
                    made = getattr(sk, kind[7:])(body)
                    if body.get("preview"):                      # nothing changed: only this client is answered
                        return {"type": "sketch.previewed", "for": kind, **made}
                elif kind == "sketch.unconstrain":
                    sk.unconstrain(body)
                elif kind == "sketch.delete":
                    sk.delete(body)
                elif kind == "sketch.construction":
                    sk.construction(body)
                else:
                    was[0] = sk.plane
                    sk.undo() if kind == "sketch.undo" else sk.redo()
                    if sk.plane != was[0]:                       # the step undone or redone was a plane change
                        return None
                out = {"type": "sketch.changed", **sk.view()}
                if made is not None:
                    out["made"] = made
                return out
        out = await self._off_loop(step)
        if out is not None:
            return out
        # undo or redo crossed a sketch.plane: the plane is back with the sketch, and its frame and edges follow
        d = self.docs.get(sk.key)
        if d is None:
            raise SketchError("the sketch's Document is not open")
        def ask():
            with sk.lock:
                on, ref = sk.plane, sk.frame_ref()
            return d.session.sketch_frame(sk.tab, ref, **_at_kw(getattr(sk, "at", None))), d.revisions.get(sk.tab), on
        try:
            frame, revision, on = await self._in_session(d, ask)
        except Exception:
            # no frame for the plane that came back: the undo (or redo) is taken back, so the session, and the client
            # that gets only the error, stay on the plane whose frame they hold
            with sk.lock:
                if sk.plane != was[0] and sk.drag is None and not sk.committing:
                    try:
                        sk.redo() if kind == "sketch.undo" else sk.undo()
                    except SketchError:
                        pass
            raise
        # a frame for a plane the sketch has left again (another socket) is dropped; that change brings its own
        self._take_frame(sk, frame, revision, plane=on)
        return {"type": "sketch.state", **await self._off_loop(self._sketch_full, sk)}

    async def _sketch_replane(self, sk, body):
        """sketch.plane: the open sketch moves to another default plane, as one undo step. The engine gives the new
        plane's frame first, so nothing changes when it cannot. The plane and its frame are then set together under
        the session's lock, after a second look at the sketch: another socket of the client may have used an edge
        while the engine worked."""
        from .sketch_session import SketchError
        plane = body.get("plane")
        if not isinstance(plane, dict) or plane.get("kind") != "std":
            raise SketchError("plane: sketch.plane takes a default plane, {\"kind\": \"std\", \"name\": Top, Front "
                              "or Right}")
        plane = self._plane_ref(plane)
        d = self.docs.get(sk.key)
        if d is None:
            raise SketchError("the sketch's Document is not open")

        def work():
            with sk.lock:
                if sk.committing:
                    raise SketchError("the sketch is being committed")
                sk.check_replane()
            return d.session.sketch_frame(sk.tab, plane, **_at_kw(getattr(sk, "at", None))), d.revisions.get(sk.tab)
        frame, revision = await self._in_session(d, work)

        def move():
            if sk.committing:
                raise SketchError("the sketch is being committed")
            sk.set_plane(plane)
        self._take_frame(sk, frame, revision, first=move)
        return {"type": "sketch.state", **await self._off_loop(self._sketch_full, sk)}

    async def _sketch_drag(self, sk, kind, msg, body, ws):
        """sketch.drag.*: begin and end run off the loop under the session's lock. A move is not answered here: it
        replaces the one waiting move (latest wins) and a worker task solves it off the loop, then answers the
        socket that sent it. drag.end first waits for the waiting move to be solved, so the result is the last move."""
        from .sketch_session import SketchError
        if kind == "sketch.drag.begin":
            def begin():
                with sk.lock:
                    if sk.committing:
                        raise SketchError("the sketch is being committed")
                    return sk.drag_begin(body)
            return {"type": "sketch.drag.begun", **await self._off_loop(begin)}
        if kind == "sketch.drag.move":
            if sk.drag is None:
                raise SketchError("no drag is in progress")
            sk.drag_pending = (ws, msg.get("id"), body)
            if sk.drag_worker is None:
                sk.drag_worker = asyncio.ensure_future(self._drag_worker(sk))
            return None
        cancel = body.get("cancel", False)
        if not isinstance(cancel, bool):
            raise SketchError("cancel: must be true or false")
        if cancel:
            sk.drag_pending = None
        while sk.drag_worker is not None:
            await asyncio.shield(sk.drag_worker)

        def end():
            with sk.lock:
                sk.drag_end(cancel)
                return {"type": "sketch.changed", **sk.view()}
        return await self._off_loop(end)

    async def _drag_worker(self, sk):
        """Solve the waiting move, then the one that arrived meanwhile, until none waits."""
        from .sketch_session import SketchError

        def solve(body):
            with sk.lock:
                return sk.drag_move(body)
        try:
            while sk.drag_pending is not None:
                ws, ident, body = sk.drag_pending
                sk.drag_pending = None
                try:
                    out = {"type": "sketch.drag.moved", **await self._off_loop(solve, body)}
                except SketchError as e:
                    await self._push(ws, {"type": "error", "id": ident, "for": "sketch.drag.move", "message": str(e)})
                except Exception as e:                           # noqa: BLE001
                    _log(f"drag move: {type(e).__name__}: {_clean(str(e), 300)}")
                    await self._push(ws, {"type": "error", "id": ident, "for": "sketch.drag.move",
                                          "message": "internal error"})
                else:
                    await self._push(ws, {**out, "id": ident})
                    self._watch_sketch(sk, "sketch.drag.moved", out)
        finally:
            sk.drag_worker = None

    @staticmethod
    def _sketch_full(sk):
        with sk.lock:
            return {**sk.view(), "frame": sk.frame, "edges": sk.edges, "revision": sk.frame_revision}

    @classmethod
    def _take_frame(cls, sk, frame, revision, first=None, plane=None):
        """Give sketch `sk` what the engine's sketch_frame answered at tab revision `revision`: the plane's frame,
        the model edges a pick names, and the variables an expression may use. All three depend on the model.
        `first()` runs under the session's lock just before (sketch.plane sets the plane there, so no reader sees
        the new plane with the old frame); when it raises, nothing is taken. `plane` is the session's plane when the
        frame was asked for: if the sketch has moved since (sketch.plane, or an undo across one, while the engine
        worked), the frame is another plane's and is dropped. Returns whether it was taken."""
        took = {k: [float(x) for x in frame[k]] for k in ("origin", "xdir", "ydir", "normal")}
        edges = cls._json_plain(frame["edges"])
        variables = {k: v for k, v in dict(frame.get("variables") or {}).items()
                     if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool)}
        with sk.lock:
            if first is not None:
                first()
            if plane is not None and plane != sk.plane:
                return False
            sk.frame, sk.edges, sk.variables, sk.frame_revision = took, edges, variables, revision
        return True

    async def _refresh_sketch_frames(self, d, rebuilt, only=None):
        """FS-78. The tabs `rebuilt` of Document `d` have a new revision: every sketch open on one of them gets the
        engine's sketch_frame again (the model edges are numbered by the model as it is now, so a list from before
        would name other edges, or none), and its client is sent
            {"type": "sketch.frame", "document", "tab", "feature", "frame", "edges", "revision"}.
        The sketch itself, its undo stack and a drag in progress are untouched. A sketch that is being committed
        is left out (its session ends, or `_save_open_sketches` asks for it by `only` once the commit is done). A
        frame the engine cannot give any more (the sketch's plane or feature is gone) is logged and the sketch
        keeps what it had."""
        for c in self.clients.ids():
            entry = self.clients.get(c)
            sk = entry.data.get("sketch") if entry is not None else None
            if sk is None or sk.key != d.key or sk.tab not in rebuilt:
                continue
            if (sk is not only) if only is not None else sk.committing:
                continue

            def work(sk=sk):
                # a stored sketch is asked for by its id (its plane as built), unless sketch.plane moved it since
                with sk.lock:
                    on, ref = sk.plane, sk.frame_ref()
                return d.session.sketch_frame(sk.tab, ref, **_at_kw(getattr(sk, "at", None))), d.revisions.get(sk.tab), on
            try:
                for _ in range(3):                               # the sketch moved while the engine worked: ask again
                    frame, revision, on = await self._in_session(d, work)
                    if self._take_frame(sk, frame, revision, plane=on):
                        break
                else:
                    continue
            except Exception as e:                               # noqa: BLE001  (the edit itself is done and answered)
                _log(f"sketch frame not refreshed: tab {_clean(str(sk.tab), 64)} sketch "
                     f"{_clean(str(sk.feature or sk.name), 64)}: {type(e).__name__}: {_clean(str(e), 300)}")
                continue
            if entry.data.get("sketch") is not sk:
                continue                                         # cancelled or committed meanwhile
            message = {"type": "sketch.frame", "document": d.id, **self._ws_field(d), "tab": sk.tab, "feature": sk.feature,
                       "frame": sk.frame, "edges": sk.edges, "revision": revision}
            self._watch_sketch(sk, "sketch.frame", message)
            for ws, owner in list(self._sockets.items()):
                if owner == c and d.key in self._subs.get(ws, ()):
                    await self._push(ws, message)

    @classmethod
    def _json_plain(cls, x):
        """`x` with numpy arrays and numbers turned into lists and Python numbers, for a JSON message."""
        if isinstance(x, dict):
            return {str(k): cls._json_plain(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [cls._json_plain(v) for v in x]
        if hasattr(x, "tolist"):
            return cls._json_plain(x.tolist())
        return x

    @staticmethod
    def _plane_ref(value):
        """A plane reference from a message, checked for shape (the engine checks that it finds a plane)."""
        from .sketch_session import SketchError
        if not isinstance(value, dict) or len(json.dumps(value)) > 65536:
            raise SketchError("plane: must be a plane reference (an object)")
        kind = value.get("kind")
        if kind == "std":
            if set(value) != {"kind", "name"} or value["name"] not in ("Top", "Front", "Right"):
                raise SketchError("plane: a standard plane is {\"kind\": \"std\", \"name\": Top, Front or Right}")
        elif kind == "plane":
            if set(value) != {"kind", "fid"} or not isinstance(value["fid"], str) or not 1 <= len(value["fid"]) <= 64:
                raise SketchError("plane: a plane feature is {\"kind\": \"plane\", \"fid\": id}")
        elif kind == "face":
            if not isinstance(value.get("face"), dict) or set(value) - {"kind", "face", "origin", "xdir"}:
                raise SketchError("plane: a face is {\"kind\": \"face\", \"face\": a face reference}")
        else:
            raise SketchError("plane.kind: must be std, plane or face")
        return value

    async def _sketch_may(self, document):
        """I2.3, hosted only: raise SketchError unless the person may edit Document `document`. Without view the
        error is the one a Document that is not open gets."""
        from .sketch_session import SketchError
        refused = await self._refused(document, "edit")
        if refused is not None:
            raise SketchError("document: the message must name an open Document" if refused[0] == 404 else refused[1])

    async def _sketch_open(self, entry, msg, doc_id, person=None):
        from .sketch_session import SketchError, SketchSession
        if entry.data.get("sketch") is not None:
            raise SketchError("a sketch is already open for this client; commit or cancel it first")
        if sum(1 for c in self.clients.ids() if self.clients.get(c).data.get("sketch") is not None) \
                >= self.MAX_SKETCHES:
            raise SketchError("too many sketches are open")
        d = self.docs.get(doc_id) if isinstance(doc_id, str) else None
        if d is None:
            raise SketchError("document: the message must name an open Document")
        tab = msg.get("tab")
        if not isinstance(tab, str) or tab not in d.tab_ids:
            raise SketchError("tab: unknown tab")
        fid, plane = msg.get("feature"), msg.get("plane")
        if (fid is None) == (plane is None):
            raise SketchError("sketch.open takes either feature (an existing sketch) or plane (a new one)")
        if fid is not None and (not isinstance(fid, str) or re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", fid) is None):
            raise SketchError("feature: must be a feature id")
        if plane is not None:
            plane = self._plane_ref(plane)
        pview = None if plane is None else await self._person_view(d, tab)    # I5.8: hosted, a new sketch

        draft, restored = None, [False]

        def make(use_draft):
            if fid is not None:
                stored = d.session.sketch_feature(tab, fid)
                frame = d.session.sketch_frame(tab, fid)
                params = stored.get("params") or {}
                sk = SketchSession(d.id, tab, fid, params.get("plane"), params.get("sketch"), name=stored.get("name"))
                sk.stored = stored
            else:
                names = set(d.session.feature_names(tab).values())
                at = None
                if pview is not None:                            # at the person's own bar
                    from .hosted import view as V
                    at = V.insert_index(pview, d.session.outputs(tab))
                frame = d.session.sketch_frame(tab, plane, **_at_kw(at))
                n = 1
                while f"Sketch {n}" in names:
                    n += 1
                sk = SketchSession(d.id, tab, None, plane, None, name=f"Sketch {n}")
                sk.at = at                                       # I5.8: kept for its frame and Use edge
            if use_draft:                                        # I4.4: the draft goes in as one undo step
                restored[0] = sk.restore_draft(draft.data)
                if sk.replaned:                                  # the draft lies on another plane: ask for its frame
                    frame = d.session.sketch_frame(tab, sk.frame_ref(), **_at_kw(getattr(sk, "at", None)))
            return sk, frame

        def work():
            sk = None
            if draft is not None:
                try:
                    sk, frame = make(True)
                except Exception as e:                           # noqa: BLE001  (opened as stored; the draft stays)
                    _log(f"sketch draft not restored: tab {_clean(str(tab), 64)}: {type(e).__name__}: "
                         f"{_clean(str(e), 200)}")
                    restored[0], sk = False, None
            if sk is None:
                sk, frame = make(False)
            sk.key = d.key                                       # I1.10: its session's key (Document and Workspace)
            self._take_frame(sk, frame, d.revisions.get(tab))
            return sk, d.revisions.get(tab)
        claim = self._claim(d, tab, fid, person, entry.client) if fid is not None else None   # I4.1
        drafts = self._drafts()
        try:
            if drafts is not None:                               # I4.4: a draft left by a restart or a close
                await self._after_ending(claim)                  # a former holder's commit lands first
                document, workspace = split_key(d.key)
                draft = await self._off_loop(drafts.read, document, workspace, tab, fid) if fid is not None else \
                    await self._off_loop(drafts.read_new, document, workspace, tab, plane)
            sk, _ = await self._in_session(d, work)
            if entry.data.get("sketch") is not None:             # another socket of this client opened one meanwhile
                raise SketchError("a sketch is already open for this client; commit or cancel it first")
        except BaseException:
            self._unclaim(claim, entry.client)
            raise
        sk.claim, sk.holder, sk.person = claim, entry.client, person
        if drafts is not None:
            from .hosted.drafts import new_key
            key = fid if fid is not None else new_key(plane, entry.client)
            self._draft_start(sk, key, sk.changes)
        entry.data["sketch"] = sk
        out = {"type": "sketch.opened", **await self._off_loop(self._sketch_full, sk)}
        if drafts is not None:
            if restored[0]:
                out["restored"] = draft.restored()
                if draft.key != key:                             # another client's new-sketch draft: this one's now
                    try:
                        await self._off_loop(drafts.move, document, workspace, tab, draft.key, key)
                    except Exception as e:                       # noqa: BLE001
                        _log(f"sketch draft not taken over: {type(e).__name__}: {_clean(str(e), 200)}")
                        sk.draft_written = -1                    # written under this key at the next change
        return out

    async def _sketch_commit(self, entry, sk, client):
        from .sketch_session import SketchError
        d = self.docs.get(sk.key)
        if d is None:
            raise SketchError("the sketch's Document is not open")
        with sk.lock:
            if sk.committing:
                raise SketchError("the sketch is being committed")
            sk.committing = True
        try:
            fid, rebuilt = await self._commit_feature(d, sk, self._kept_of(sk)["feature"], client)
        finally:
            sk.committing = False
        if entry.data.get("sketch") is sk:
            del entry.data["sketch"]
            self._unclaim(getattr(sk, "claim", None), client)
        await self._draft_drop(sk)                               # I4.4: the draft is in the model now
        return {"type": "sketch.committed", "document": d.id, "tab": sk.tab, "feature": fid, "rebuilt": rebuilt,
                "revision": d.revisions.get(sk.tab)}


    async def _commit_feature(self, d, sk, feature, client):
        """Write `feature` (what sketch `sk` shows) into its tab: replace_feature for an existing sketch, add_feature
        under a free name for a new one. (feature id, rebuilt tab ids). The caller holds `sk.committing`."""
        if sk.feature is None:
            def names():
                have = d.session.feature_names(sk.tab)
                if feature["name"] in have.values():              # a sketch made since took the name
                    n = 1
                    while f"Sketch {n}" in have.values():
                        n += 1
                    feature["name"] = f"Sketch {n}"
                return have
            before = await self._in_session(d, names)
            feature.pop("id", None)
            rebuilt = await self._edit(d, sk.tab, {"op": "add_feature", "feature": feature}, client, None)
            after = await self._in_session(d, lambda: d.session.feature_names(sk.tab))
            made = [k for k in after if k not in before]
            fid = next((k for k in made if after[k] == feature["name"]), made[0] if made else None)
        else:
            rebuilt = await self._edit(d, sk.tab, {"op": "replace_feature", "feature": feature}, client, None)
            fid = sk.feature
        return fid, rebuilt

    async def _save_open_sketches(self, d, client):
        """FS-78 (#76). A save writes what every sketch open on `d` shows: each one that differs from its feature
        is committed into its tab as sketch.commit does, but stays open, editing the feature it was written to (a
        new sketch takes its feature id). A new sketch with nothing drawn is left out. A sketch whose commit fails
        (its feature was deleted since, say) stays open and unsaved; the save goes on."""
        from .sketch_session import SketchError
        for c in self.clients.ids():
            entry = self.clients.get(c)
            sk = entry.data.get("sketch") if entry is not None else None
            if sk is None or sk.key != d.key:
                continue
            feature = self._kept_of(sk)["feature"]
            if sk.stored is None and not (feature["params"].get("sketch") or {}).get("entities"):
                continue
            if sk.stored is not None and json.dumps(feature, sort_keys=True) == json.dumps(sk.stored, sort_keys=True):
                continue
            with sk.lock:
                if sk.committing:
                    continue                                     # its own commit is on its way
                sk.committing = True
            try:
                fid, _ = await self._commit_feature(d, sk, feature, client)
                if fid is not None:
                    stored = await self._in_session(d, lambda: d.session.sketch_feature(sk.tab, fid))
                    with sk.lock:
                        sk.stored_as(fid, stored)
                await self._refresh_sketch_frames(d, [sk.tab], only=sk)     # the commit rebuilt what follows it
            except DocumentLocked:
                raise
            except (SketchError, self.session_error) as e:
                _log(f"save of {_clean(d.id, 16)}: open sketch {_clean(str(sk.name), 40)} not written: "
                     f"{_clean(str(e), 200)}")
            finally:
                sk.committing = False

def make_server(session=None, port=0, allow_origins=(), client_ttl=CLIENT_TTL, client_expired=None, *,
                registry=None, root=None, folder=None, lock_program=None, data_dir=None,
                autosave_interval=AUTOSAVE_INTERVAL, autosave_burst=AUTOSAVE_BURST, lock_timeout=doc_lock.DEFAULT_TIMEOUT, file_roots=(),
                export_roots=(), warm_worker=False, hosted=None, identity=None, max_open=None):
    """A server on 127.0.0.1:`port` (bound, not yet serving). `file_roots` is a list of (name, folder) pairs, the
    read-only roots of GET /files (I11.2); `export_roots` the writable ones an export is saved into (I11.13;
    `export_roots.OverlapError` for one that overlaps a Document, the data folder or a file root). Over `session`: a single Document (the old routes
    alias it); `folder` and `lock_program` (the CLI passes "browser") make it take the Document lock, so an
    in-process server given neither has no lock file. Over `registry` and `root` instead: a Documents root, where
    Documents are created under `root` and opened by id. Callers run `serve_forever` (it blocks) and, at the end,
    `shutdown`, `server_close` and close the session; `close_all` does the last three. `data_dir` is where the autosave
    lives (`<data_dir>/autosave-server`); without it there is none. `autosave_interval` and `autosave_burst` are the
    autosave timers in seconds, `lock_timeout` the age at which a heartbeat is stale; tests drive `autosave_now()`,
    `expire_idle_now()` and `refresh_locks_now()` instead of waiting for them. `warm_worker` (a Documents root
    only; the command turns it on) keeps one engine worker started while no Document is open, so an open does not
    wait for a process to start and import OCP: it costs that worker's memory while the server idles (F42).
    `hosted` (a `_HostedBackend`, made by `serve --hosted`) opens Documents by id from the hosted database instead of
    a registry: no lock file, no autosave, no registry (I1.8). `identity` (a `freeshape.hosted.identity.Resolver`)
    puts the person on every request but /health, and answers 401 {"error": "no identity"} when there is none (I2.1).
    """
    return _Server(session, port, allow_origins, client_ttl, client_expired, registry, root, folder, lock_program,
                   data_dir, autosave_interval, autosave_burst, lock_timeout, file_roots, export_roots, warm_worker,
                   hosted, identity, max_open)


def close_all(server, session=None, wait=10.0):
    """Stop `server`, release its locks and close `session` (the one given to make_server) and every Document the
    server opened itself, waiting up to `wait` seconds for a call in flight (its lock)."""
    server.shutdown()
    server.server_close()
    server.close_documents(wait)
    if session is not None:
        session.close()                                      # a no-op when the server's own table closed it


def registry_mismatch(registry):
    """A message when the registry lists Documents and none of their folders exist (the Documents are not mounted at
    the path the registry records), else None. The registry stores absolute real paths, so serve must see the
    Documents where the desktop does (docs/serve.md)."""
    rows = registry.list_documents()
    if rows and all(r["missing"] for r in rows):
        return (f"the registry {registry.path} lists {len(rows)} Document(s) but none of their folders exist; the "
                f"first is {_clean(rows[0]['path'], 300)!r}. The registry stores each Document by its absolute "
                "path, so serve must see the Documents at the same path as the desktop: mount the config folder "
                "at the same path, with the same home and data directory (see docs/serve.md).")
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m freeshape serve",
                                 description="Serve one Document, or a folder of Documents, over HTTP on 127.0.0.1 "
                                             "(no authentication).")
    ap.add_argument("document", nargs="?", default=None,
                    help="a Document folder (serves that one Document), or a Documents root "
                         "(a folder that is not itself a Document: serves the registry's Documents "
                         "and makes new ones inside it); not used with --hosted")
    ap.add_argument("--data-dir", default=None, metavar="DIR",
                    help="the app's data directory, whose documents.json is the registry (default: the "
                         "desktop's, or $FREESHAPE_DATA_DIR); used with a Documents root")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="port to listen on (0 picks a free one)")
    ap.add_argument("--host", default=BIND_HOST, help="only 127.0.0.1 or localhost; anything else is refused")
    ap.add_argument("--allow-origin", action="append", default=[], metavar="ORIGIN",
                    help="also accept this public https://host[:port] origin (repeatable; none by default)")
    ap.add_argument("--client-expiry", type=float, default=CLIENT_TTL, metavar="SECONDS",
                    help="seconds a client's state is kept after its last socket closes (default 600)")
    ap.add_argument("--host-id", default=None, metavar="NAME",
                    help="with --hosted: this host's name in the placement lease (default: the machine's host name)")
    ap.add_argument("--max-open", type=int, default=None, metavar="N",
                    help="the most Documents open at once (default 32 with --hosted, 1 otherwise)")
    ap.add_argument("--autosave-interval", type=float, default=AUTOSAVE_INTERVAL, metavar="SECONDS",
                    help="seconds between autosaves of an open Document that changed (default 30)")
    ap.add_argument("--lock-timeout", type=float, default=doc_lock.DEFAULT_TIMEOUT, metavar="SECONDS",
                    help="age of a Document lock's heartbeat after which it is stale (default 60)")
    ap.add_argument("--file-root", action="append", default=[], metavar="NAME=PATH",
                    help="offer a read-only folder of STEP files to the client's file explorer (repeatable; NAME is "
                         "a-z, 0-9 and -, up to 32 characters)")
    ap.add_argument("--export-root", action="append", default=[], metavar="NAME=PATH",
                    help="a writable folder an export can be saved into from the client (repeatable; NAME as for "
                         "--file-root and different from every file root's; PATH an existing folder this user can "
                         "write, apart from the Documents, the data folder and the file roots)")
    ap.add_argument("--no-warm-worker", action="store_true",
                    help="on a Documents root, do not keep an engine worker started while no Document is open: "
                         "saves its memory (about 120 MB), and every open then waits about 1.5 s longer")
    ap.add_argument("--hosted", action="store_true",
                    help="serve Documents from the hosted database (--db) and object store (--blobs), opened by id; "
                         "no registry, lock file or folder autosave")
    ap.add_argument("--db", default=None, metavar="DSN",
                    help="with --hosted: the Postgres DSN, without a password (set PGPASSWORD)")
    ap.add_argument("--blobs", default=None, metavar="URL",
                    help="with --hosted: the S3 URL with the bucket, https://host[:port]/<bucket> "
                         "(credentials in FS_S3_KEY and FS_S3_SECRET)")
    ap.add_argument("--hosted-config", default=None, metavar="FILE",
                    help="with --hosted: a TOML file with allow_origins (the public origins; as --allow-origin) "
                         "and the [identity] table (how the proxy in front names the person)")
    args = ap.parse_args(argv)
    export_roots = []
    for value in args.export_root:
        try:
            export_roots.append(ER.parse_spec(value))
        except ValueError as e:
            print(f"freeshape serve: refusing --export-root {_clean(value, 120)!r}: {e}.", file=sys.stderr)
            return 2
    file_roots = []
    for value in args.file_root:
        try:
            file_roots.append(FR.parse_spec(value))
        except ValueError as e:
            print(f"freeshape serve: refusing --file-root {_clean(value, 120)!r}: {e}.", file=sys.stderr)
            return 2
    if len({n for n, _ in file_roots}) != len(file_roots):
        print("freeshape serve: --file-root names must be different.", file=sys.stderr)
        return 2
    if not args.autosave_interval > 0 or not args.lock_timeout > 0:
        print("freeshape serve: --autosave-interval and --lock-timeout must be more than 0.", file=sys.stderr)
        return 2
    if args.max_open is not None and args.max_open < 1:
        print("freeshape serve: --max-open must be 1 or more.", file=sys.stderr)
        return 2
    if not args.client_expiry >= 0:
        print("freeshape serve: --client-expiry must be 0 or more.", file=sys.stderr)
        return 2
    hosted_origins = []
    hosted_cfg = None
    if args.host_id is not None and not args.hosted:
        print("freeshape serve: --host-id needs --hosted.", file=sys.stderr)
        return 2
    if args.host_id is not None and not args.host_id.strip():
        print("freeshape serve: --host-id must not be empty.", file=sys.stderr)
        return 2
    if args.hosted_config is not None and not args.hosted:
        print("freeshape serve: --hosted-config needs --hosted.", file=sys.stderr)
        return 2
    if (args.db is not None or args.blobs is not None) and not args.hosted:
        print("freeshape serve: --db and --blobs need --hosted.", file=sys.stderr)
        return 2
    if args.hosted_config is not None:
        from .hosted import config as HC                         # imported only once --hosted is seen
        try:
            hosted_cfg = HC.load(args.hosted_config)
        except HC.ConfigError as e:
            print(f"freeshape serve: {_clean(str(e), 300)}.", file=sys.stderr)
            return 2
        hosted_origins = list(hosted_cfg.allow_origins)
        if hosted_cfg.identity is not None and hosted_cfg.identity.mode == "dev" \
                and os.environ.get("FREESHAPE_TEST") != "1":
            print("freeshape serve: refusing identity mode \"dev\": it lets anyone name themselves; it is for tests "
                  "only and needs FREESHAPE_TEST=1 in the environment.", file=sys.stderr)
            return 2
    for value in [*args.allow_origin, *hosted_origins]:
        try:
            parse_allow_origin(value)
        except ValueError as e:
            print(f"freeshape serve: refusing --allow-origin {_clean(value, 80)!r}: {e}.", file=sys.stderr)
            return 2
    if args.host not in ("127.0.0.1", "localhost"):
        print(f"freeshape serve: refusing --host {_clean(args.host, 80)!r}: {_REMOTE_MESSAGE}.", file=sys.stderr)
        return 2
    if not 0 <= args.port <= 65535:
        print("freeshape serve: --port must be 0..65535.", file=sys.stderr)
        return 2
    if args.hosted:
        if hosted_cfg is None or hosted_cfg.identity is None:   # I2.1: fail closed, never serve with no identity
            print("freeshape serve: refusing to start: --hosted needs an [identity] table in the --hosted-config "
                  "file (mode = \"jwt\", \"header\" or \"dev\"); without one nobody's identity is checked.",
                  file=sys.stderr)
            return 2
        return _main_hosted(args, [*args.allow_origin, *hosted_origins], file_roots, export_roots,
                            hosted_cfg)
    if args.document is None:
        print("freeshape serve: a Document folder is needed (or --hosted).", file=sys.stderr)
        return 2
    if not os.path.isdir(args.document):
        print(f"freeshape serve: {args.document!r} is not a folder.", file=sys.stderr)
        return 2
    from . import doc_registry
    session = None
    data = args.data_dir or doc_registry.data_dir()
    if os.path.isfile(os.path.join(args.document, doc_registry.MANIFEST_NAME)):
        from .session import DocumentSession, SessionError
        try:
            session = DocumentSession(args.document)
        except SessionError as e:
            print(f"freeshape serve: cannot open the Document: {e}", file=sys.stderr)
            return 1
        extra = {"folder": os.path.realpath(args.document), "lock_program": LOCK_PROGRAM}
    else:
        registry = doc_registry.DocRegistry(os.path.join(data, doc_registry.REGISTRY_NAME))
        problem = registry_mismatch(registry)
        if problem:
            print(f"freeshape serve: {problem}", file=sys.stderr)
            return 1
        extra = {"registry": registry, "root": args.document}
    extra.update(data_dir=data, autosave_interval=args.autosave_interval, lock_timeout=args.lock_timeout,
                 file_roots=file_roots, export_roots=export_roots, warm_worker=not args.no_warm_worker,
                 max_open=args.max_open)
    try:
        server = make_server(session, args.port, args.allow_origin, args.client_expiry, **extra)
    except ER.OverlapError as e:
        if session is not None:
            session.close()
        print(f"freeshape serve: refusing --export-root: {e}.", file=sys.stderr)
        return 2
    except OSError as e:
        if session is not None:
            session.close()
        print(f"freeshape serve: cannot listen on {BIND_HOST}:{args.port}: {e}", file=sys.stderr)
        return 1
    except BaseException:
        if session is not None:
            session.close()
        raise
    return _run(server, session)


def _run(server, session=None):
    """Serve until SIGINT or SIGTERM, print the ready line once listening, then stop and close everything."""
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    thread.start()
    server.wait_started()
    print(f"{READY_PREFIX} port={server.port} url=http://{BIND_HOST}:{server.port}/", flush=True)
    try:
        while not stop.wait(0.5):
            pass
    finally:
        close_all(server, session)
    return 0


def _main_hosted(args, origins, file_roots, export_roots, hosted_cfg):
    """`serve --hosted` (I1.8), after the shared checks: build the store factory from --db and --blobs, run the
    migrations (refusing a database newer than this code), and serve Documents by id. Returns the exit status."""
    if args.document is not None:
        print("freeshape serve: --hosted takes no Document folder.", file=sys.stderr)
        return 2
    if not args.db or not args.blobs:
        print("freeshape serve: --hosted needs --db and --blobs.", file=sys.stderr)
        return 2
    from .hosted import config as HC                             # imported only once --hosted is seen
    from .hosted import db
    try:
        blobs = HC.blob_target(args.blobs)
    except HC.ConfigError as e:
        print(f"freeshape serve: {_clean(str(e), 300)}.", file=sys.stderr)
        return 2
    from .hosted import identity as ID
    resolver = ID.Resolver.from_config(hosted_cfg.identity)
    global _JSON_LOG
    _JSON_LOG = True                                             # I7.3: hosted log lines are JSON objects
    backend = _HostedBackend(args.db, blobs, hosted_cfg.admins, os.environ.get(hosted_cfg.metrics_token_env),
                              args.host_id,
                              import_memory_mb=hosted_cfg.import_memory_mb)
    try:
        backend.migrate()
    except db.SchemaTooNew as e:
        print(f"freeshape serve: refusing to start: the database is at schema version {e.found} but this "
              f"FreeShape knows up to version {e.supported}; upgrade FreeShape.", file=sys.stderr)
        return 1
    except Exception as e:                                       # noqa: BLE001 -- unreachable database, bad DSN
        print(f"freeshape serve: cannot reach the hosted database: {type(e).__name__}: {_clean(str(e), 300)}",
              file=sys.stderr)
        return 1
    try:
        server = make_server(None, args.port, origins, args.client_expiry, file_roots=file_roots,
                             export_roots=export_roots, warm_worker=not args.no_warm_worker, hosted=backend,
                             identity=resolver, max_open=args.max_open)
    except ER.OverlapError as e:
        print(f"freeshape serve: refusing --export-root: {e}.", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"freeshape serve: cannot listen on {BIND_HOST}:{args.port}: {e}", file=sys.stderr)
        return 1
    return _run(server)


if __name__ == "__main__":
    sys.exit(main())
