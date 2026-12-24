# freeshape serve

`python -m freeshape serve <folder> [--port N] [--data-dir DIR] [--allow-origin ORIGIN]... [--no-warm-worker]` serves Documents over HTTP
(ADR 0010, ADR 0014). It binds 127.0.0.1 only and has no authentication. `--host` exists only to refuse any other
address.

## One Document or a Documents root

- A folder that holds `document.json` is one Document. serve opens it at start, takes its lock as `browser` (see
  below) and answers the old routes (`/tabs`, `/tabs/<id>/...`, `/save`, `/ws`) for it, as well as the
  Document-keyed ones.
- Any other folder is a Documents root. serve lists the Documents in the registry, makes new ones inside the root
  (`POST /documents {"name": ...}`) and opens one at a time by id (`POST /documents/<id>/open`). The old routes do not
  exist there: every route names the Document, `/documents/<id>/tabs/<tab>/...`.

The route table is in the docstring of `freeshape/serve.py`.

## The registry, and the path rule

A Document is known by its id in the registry, `documents.json` in the data directory. That file is the desktop's
own: `--data-dir` (default: the desktop's, `$FREESHAPE_DATA_DIR` or the per-user data folder) makes serve read and
write the same one, so a Document made by either program shows up in the other.

The registry stores each Document as an absolute real path. serve must therefore see the Documents at the same path
as the desktop. When the desktop runs in a container, its Documents are under `/config`; a serve that reaches the same
folder as `/data/Documents` would find every Document missing. Mount the config folder at the same path in both
places, with the same home and the same data directory. If the registry lists Documents and none of their folders
exist, serve stops before it listens, prints the first missing path and this rule, and exits with status 1. When only
some are missing, serve starts and lists those with `"missing": true`; they cannot be opened.

Nothing in a request becomes a file path. A Document is addressed by its registry id, which is only ever a key. A new
Document's folder is `<root>/<name made safe>`: the name must be 1..100 characters with no path separator (`/`, `\`),
colon or control character; letters, digits, space, `.`, `_` and `-` are kept, anything else becomes `-`; leading and
trailing dots, dashes and spaces go; at most 80 characters remain. `../x`, an absolute path or an empty name is
refused with 400. An existing folder is never reused: the next free `<name> 2`, `<name> 3` is made.

## The Document lock

The desktop and serve share a Document through `.freeshape-lock` in the Document folder (`freeshape/doc_lock.py`).
serve holds it as `browser` while a Document is open and refreshes the heartbeat every 10 seconds. If another program
holds a live lock when serve opens the Document, it opens read-only: tabs and outputs work, and every edit and save
answers 423 with the holder's name. `POST /documents/<id>/take-over` takes the lock and reloads the Document from its
folder. If the lock is taken from serve while the Document is open, the next heartbeat (or the next edit) notices;
the Document turns read-only and its sockets get a `lock` message. Closing releases the lock. At most one Document is
open at a time; opening a second answers 409 naming the open one.

## Saving with a sketch open

`POST /documents/<id>/save` writes what every open sketch on the Document shows (FS-78, issue #76). Before it saves,
the server commits each open sketch into its tab, as `sketch.commit` does, and leaves the sketch open. An existing
sketch keeps its feature id; a new one gets its id at that save, and a later commit or save replaces that feature
instead of adding another. A new sketch with nothing drawn is not written. Cancelling the sketch after a save leaves
the saved state in the model. A sketch kept for the autosave because its client went away is not in the saved file,
so the save rewrites the autosave with it instead of removing it.

## Model edges while a sketch is open

`sketch.opened` lists the model edges of the tab, each with the pick (`part`, `index`) that `sketch.use_edge` sends
back, and the tab `revision` the list was read at. The index is the edge's number in the part as built, so it is only
good for that revision (FS-78).

After every rebuild of the tab the server sends each client with a sketch open on it:

```
{"type": "sketch.frame", "document", "tab", "feature", "frame", "edges", "revision"}
```

The client replaces its frame, edges and revision with these. The routes that rebuild a tab under an open sketch are
an edit by any client (`/edit` or the socket's `edit`), undo and redo, recover, and a save, which commits the open
sketch and so rebuilds the features that follow it. The sketch's entities, its undo stack and a drag in progress are
not touched. `sketch.state` answers with the newest frame, edges and revision.

`sketch.use_edge` takes an optional `revision`, the one that came with the list the pick is from. A pick whose
revision is not the tab's is refused with an error naming `pick`, so a tap made just before the new list arrives is
never read against the new numbers. A client that sends no `revision` is checked by the index range only, as before.

An edge already brought into the sketch does not depend on these numbers: it stores a reference to the edge by name
(`src`), which the rebuild resolves. If the edge is gone the sketch feature fails with a message that says so.

A refused sketch message is logged: `sketch refused: tab <tab> sketch <feature id or name>: <type>: <reason>`.

## Documents as one file

A Document travels as one `.fsdoc` file (`freeshape/doc_archive.py`, ADR 0017). Two routes carry it.

- `GET /documents/<id>/archive[?save=1]` downloads the Document as it is saved in its folder, as
  `application/octet-stream` (Safari would unzip a zip type) with `Content-Disposition: attachment` and the file name
  `<Document name>.fsdoc`. It works for a closed Document and for an open one. When the Document is open here with
  unsaved edits the reply is 409 `{"error": "unsaved"}` and nothing is saved. With `save=1` the server saves first, by the
  same check and code as `POST /documents/<id>/save`: a client that does not hold the lock gets 423 with the holder, even
  when nothing is unsaved. A folder the archive code refuses is a 422 with the reason; an unknown id is a 404.
- `POST /documents/archive?name=<file name>` takes the `.fsdoc` bytes as `application/octet-stream` and makes a new
  Document in the Documents root. It needs a Documents root: a single-Document server answers 404. The body may be up to
  `MAX_ARCHIVE` (256 MiB, refused from `Content-Length` with a 413 before it is read) and must arrive within 300 seconds
  (408). These two routes, the image upload and the STEP import are the only ones with a body above 1 MiB. `name` (a trailing `.fsdoc`
  is dropped) makes the folder name by the rule above, so a clash gets `<name> 2`. The Document gets a fresh id, is
  registered as one this app made and shows in `GET /documents`. Reply 201 `{"id", "name"}`. An archive the unpacker refuses
  (not a zip, a path that leaves the folder, too many or too large entries, a bad manifest) is a 422 with the reason and
  leaves nothing in the root or the registry. The unpacking runs off the event loop.

## Pictures on the home page

Each Document's card on the client's home page shows a small picture of its model (FS-78). The client takes it from
the 3D view (288 x 216, PNG) after a save, and when a Document with nothing unsaved is left, and sends it with
`POST /documents/<id>/thumbnail` (`image/png`, `Content-Length` required, at most 512 KiB and 1024 pixels a side; 415
for anything that is not a PNG, 413 over the limit, 404 for an id the server does not have, 409 on a server with no
data folder). The server keeps one per Document in `<data dir>/thumbnails-server/`, named by a hash of the Document
id, so it is still there after a restart. Nothing is written into the Document folder: `document.json` and the desktop
app are not affected, and the desktop keeps its own pictures. `GET /documents` gives each row `thumbnail` (a stamp, or
null) and `GET /documents/<id>/thumbnail?v=<stamp>` serves the picture. A Document that has no picture yet shows the
plain icon until it is next opened and left, or saved, with a Part Studio or Assembly on screen.

## Reaching it from the iPad

The iPad cannot reach a loopback port, so a tunnel sits in front of serve and gives it a public HTTPS name:

    iPad  --https-->  tunnel (https://cad.example.test)  --http-->  127.0.0.1:<port>  (serve)

The browser sends the public name as `Host` and as `Origin`. serve refuses both unless you name that origin:

    python -m freeshape serve examples/documents/bracket --port 3090 --allow-origin https://cad.example.test

- Each value is an exact `https://host[:port]` origin: no wildcard, no path, no query, no user name, no IP literal.
  Anything else stops serve at start with a message, before it listens.
- `--allow-origin` can be repeated. With none, only loopback is accepted.
- For each origin serve accepts that `Host` (with or without its port) and that `Origin`, on HTTP requests and on the
  WebSocket upgrade. Any other `Host` gets 421; any other `Origin` gets 403.
- `X-Forwarded-*` headers are never read for this decision.
- The bind address does not change. Only the tunnel's name is added to the allow-list.

This list is the defence against cross-site and DNS-rebinding requests on a port that can edit a Document. Name only
origins you control, and put access control (for example the tunnel's own login) in front of them, because serve has none.

## Importing STEP and BREP files, and file roots

`POST /documents/<id>/tabs/<tab>/import` takes a STEP or BREP file into a Part Studio, or a STEP file into an Assembly.
The file reaches it in one of two ways, and each has its own size limit.

- An upload from the device: the body is the file (`application/octet-stream`). It may be up to `MAX_UPLOAD`, 256 MiB,
  and must arrive within 300 seconds (408). A larger one is a 413, answered from `Content-Length` before any of it is
  read. The text gives both sizes in MiB and says a bigger file can be imported from a server folder. The client makes
  the same check, with the same text, before it sends anything; it reads the limit from `max_upload` in `GET /files`.
- A file in a file root: the body is `{"root", "entry"}` (`application/json`) and nothing is uploaded.
  `--file-root NAME=PATH` (repeatable) names a read-only folder of STEP files on the server, which the client shows as
  the Component library. `MAX_UPLOAD` does not apply to it, because the file is on the server already. The only size
  refusal is 2 GiB (`MAX_ROOT_IMPORT`), the largest imported file a Document can read back from its blobs; it is a 413
  answered from the file's size before it is read. The request names the root and an entry id from the index. It never
  carries a path.

A file over 256 MiB therefore goes into a file root's folder on the server and is imported from there.

Memory: both ways read the whole file and hand it to the engine as base64 text inside one edit, so the transport alone
costs about six times the file's size while the import runs (a 250 MiB file: 1.6 GB above idle, of which 0.7 GB is in
the serve process and 0.9 GB in the tab's engine process). The kernel's own reading of a real model comes on top and is
usually larger: a 185 MB assembly peaked at 4.3 GB. A proxy or tunnel in front of serve may cap a request body below
256 MiB; that cap wins for uploads and does not touch file roots.

The image upload (`MAX_IMAGE`, 20 MiB) and the Document archive upload (`MAX_ARCHIVE`, 256 MiB) have their own limits
and are not changed by `MAX_UPLOAD`.

## Export roots

`--export-root NAME=PATH` (repeatable) names a folder the client can save an export into, as well as download it, so a
program on the same machine (Bambu Studio) can read it without a round trip. File roots (`--file-root`) stay read-only;
an export root is separate. NAME is 1 to 32 of a-z, 0-9 and `-`, and differs from every file root's name.

- PATH must be an existing folder this user can write. serve refuses to start, with a message, when a root is equal to,
  inside or around the Documents root, a Document (served or in the registry), the `--data-dir`, a file root or another
  export root.
- `GET /files` lists them as `export_roots: [{"name", "max_bytes"}]`. They are not browsed: `GET /files/<name>` is 404.
- `POST /documents/<id>/tabs/<tab>/export` with `{"root", "format", "name"?, "parts"?, "preset"?, "defl"?, "angle"?,
  "ascii"?, "replace"?}` makes the export as `GET .../export` does and saves it as one file, directly in the root (no
  sub-folders). The name is the tab's name unless `name` is given, made safe by the same rule as a download's name,
  with the extension of the format. A name that exists is a 409 `exists` unless `replace` is true; a symlink, a folder
  or a FIFO in the way is a 409 either way. Reply 201 `{"root", "name", "bytes", "replaced", "skipped"}`. No reply holds
  a server path. An export over 256 MiB is a 413; a full folder is a 507 with no partial file left.
- The file is written under a temporary name in the same folder, then linked (or, with `replace`, renamed) into place
  relative to a directory descriptor of the root. A root swapped for a symlink after start is refused. Where the file
  system refuses hard links, serve creates the name with O_EXCL and copies instead; a reader can then see the file
  while it is being copied.
- The saved file has mode 0644, whatever the umask. In a setgid folder (the shared folder is `ncr:docker`, 2775) it gets
  the folder's group, so a program running as the same user and group reads it. serve and that program must run as the
  same user, or the folder must otherwise let both write.
- At start a root's own `.freeshape-export-*.tmp` files older than an hour (left by a crash) are removed; other files
  are never touched.

In the preview: `--export-root shared=/config/Shared`, a folder that is mounted read-write there.

## Opening speed

On a Documents root serve keeps one engine worker started while no Document is open: a Python process with the CAD
kernel imported and no tab loaded. It is started with the server, taken by the next Document opened, replaced in the
background, and kept when a Document closes. Without it every open waits about 1.5 s for a process to start and
import the kernel. It costs that one process's memory while the server idles: about 120 MB (about 300 MB of resident size, most of it
kernel library pages shared with the server process); `--no-warm-worker`
turns it off. There is never more than one spare. A server over one Document has no use for it and starts none.

Each open writes one line to the log with where the time went, in milliseconds:

    [serve] open <id> 612.4 ms: lock=0.4 read=0.5 worker=0.9 load=571.2 outputs=31.0 tabs=6.1 (ms; 1 tabs)

`lock` is taking the Document lock, `read` the manifest and tab files, `worker` the wait for a started worker (about
0 when the spare was ready), `load` building the tabs in their workers, `outputs` the first read of their outputs
(meshes included) and `tabs` the reply's tab list. The same stages are in the reply's `Server-Timing` header, which
every response carries with at least `total`; `GET .../outputs` adds `engine` and `encode`. A browser shows them in
its network panel.

The client's files under `assets/` are named by their content (`index-Cf_qTITb.js`), so they are sent with
`Cache-Control: private, max-age=31536000, immutable` and a browser fetches them once per build. `index.html`, which
names them, and every API route stay `no-store`. Text files of the client and `GET .../outputs` are sent gzipped to
a request whose `Accept-Encoding` names gzip.

## Running in a container

The tunnel's proxy runs on the host and connects to 127.0.0.1:<port> there. A container's loopback is its own, so
run it with host networking (`docker run --network host ...`). serve still binds 127.0.0.1, now the host's. Pick a
free port with `--port`.

## Running the built client

`npm --prefix web run build` writes the client to `freeshape/static/app/`, and serve hosts it at `/`. Behind the tunnel
nothing else is needed: the page reaches the API and the WebSocket on its own origin, which is the name given with
`--allow-origin`. `sh scripts/web/e2e.sh` runs the browser smoke against a throwaway copy of the example Documents.

A tab or the installed app left open across a restart on a new build keeps running the client it loaded. The client
notices without help from the server: its build is the set of hashed files under `/assets/` that its own `index.html`
named. On every reconnect of the WebSocket (a restart always drops it) and whenever the page comes back into view, it
fetches `/` again, which is `no-store`, and compares the files named there. When they differ it shows "A new version is
available" in a row above the app, with Reload and Later; it never reloads by itself, and Later hides the row until the
next check. Nothing is polled, and nothing is checked under `npm run dev`, where the page names no hashed file
(`web/src/net/buildCheck.ts`, `web/src/shell/UpdateBanner.tsx`).
