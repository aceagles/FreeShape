# FreeShape

**Parametric CAD that works like Onshape, but free, offline and yours.** Windows, Mac and Linux, or
[in your browser (beta)](https://freeshape.github.io/). No cloud, no account, no public-by-default designs.

![FreeShape demo: change a number and the part rebuilds, sketch lines that become surfaces and then a solid, a gear train that turns and explodes, stress and heat simulation, and a 2D drawing](docs/images/freeshape_demo.gif)

**[⬇ Download the latest release](https://github.com/aceagles/FreeShape/releases/latest)** · **[▶ Try upstream's build in your browser (beta)](https://freeshape.github.io/)** · [User guide](docs/USER_GUIDE.md) · [What's new in 3.4](docs/releases/3.4.0.md)

## About this fork

This is a fork of [richiewillmott/FreeShape](https://github.com/richiewillmott/FreeShape) by Adam Eagles. It
keeps everything upstream has, including 3.4, and adds Onshape-style Documents and top-down design. The aim is
a version you can host on your own server: see the [roadmap](ROADMAP.md). The rest of this README is
upstream's, written by Richard Willmott.

### Upstream and this fork compared

| Area | Upstream | This fork |
|---|---|---|
| Files and versions | One file per Part Studio or Assembly, with named versions inside it. | A Document is a folder of tabs kept under git. Versions, Workspaces branched from a Version and merged tab by tab, links to another Document at a pinned Version. |
| Top-down design | Derived parts; configurations from a variable table. | Also derived sketches and mate connectors, Variable Studios shared between tabs, editing a part in the context of an Assembly, and a dependency view of what feeds each tab. |
| References | Faces and edges an Extrude or Revolve made are named after their sketch curve; faces other features made (fillet rounds, holes) are found again by geometry, and a drastic edit can need a re-pick. | Every face and edge has a stable name built from its feature history, ported from FreeCAD's element map. Fillets and mates stay on the right edge; a missing one fails by name. |
| Rebuild | In the app's own process. FreeShape Online (beta) runs the app in a browser on your own computer. | One worker process per tab, so the window stays responsive and linked tabs update live. `python -m freeshape serve <Document>` serves a Document over local HTTP with a view-only browser viewer. |
| Surfaces | Surface and thin bodies on Extrude, Revolve, Sweep and Loft; Thicken, Enclose, Fill, Constrained surface, Offset surface. | Also Boundary surface and Split with a surface. |
| Assemblies | Standard mates and relations, sub-assemblies, patterns, exploded views, bill of materials, interference check. | Also the extras listed below: pin slot and parallel mates, mate limits, Animate, an interference panel, fasteners sized to the hole. |
| Export | DXF and PDF drawings; STEP, binary STL at Coarse, Medium, Fine or Custom resolution, BREP; PNG pictures of the 3D view. | Also SVG and PNG drawings, ASCII STL, 3MF, OBJ, and DXF from any sketch or flat face. |
| Releases | 3.4.0 installers, `.deb` and Flatpak; FreeShape Online in the browser; listed in the AM package manager. | Its own installers, `.deb` and Flatpak, built by CI from a `v<version>-fork.<n>` tag. No browser build of its own. Not in the AM package manager. |

The fork carries upstream's changes up to 3.4.0 (upstream commit 0793d56).

What else this fork adds:

- **Assemblies** — mate connectors on parts and sketches, pin slot and parallel mates, mate limits, mate values
  with Set value and Animate, linear relations, groups, sketches as layout instances, suppress, and Select
  other.
- **Standard parts and gears as plugins** — ISO fasteners with optional modelled threads, sized to the hole
  you pick; spur, helical and bevel gears.
- **Part Studio** — construction axes, mate connectors, a polygon tool, an Extend tool, chamfer by two
  distances or distance and angle, a second direction for linear patterns, uniform scale in Move, per-part
  materials for mass and the bill of materials.
- **Drawings and export** — angular dimensions, tolerances, centre lines, SVG and PNG export; 3MF and OBJ
  export; STL resolution options.
- **Insert DXF or SVG into a sketch** — bring a `.dxf` or `.svg` file's curves into a sketch as one undo step,
  at the size and units the file states, with Scale, Fit width and layer choices. Text, images, hatches and DWG
  files are skipped (save a DWG as DXF); curves arrive unconstrained.
- **Interference detection** — in a Part Studio and an Assembly, a panel lists the parts that overlap with the
  overlap volume and size; click a row to select the pair and frame the overlap. Assemblies have an *Include
  standard content* tick, and screws fastened into their holes sit in an *Expected (threads)* group that is not
  counted. The check runs in a helper process.
- **Context bar and stable Context bodies** — a Part Studio with a Context shows a bar over the 3D view: its
  status, **Update context**, **Go to assembly**, an eye for the whole Context, a list with an eye for each
  neighbour, **Select through context** and a transparency slider. With Select through on, a click picks your own
  face behind a Context body; where only the Context body lies, it is still picked. Hiding the whole Context and
  hiding one instance are separate choices. A Context body keeps its identity when an earlier instance is deleted
  and the Context is updated; a Context saved by an earlier version opens as it was and converts at its first
  Update context.
- **Variable-radius fillet and clearer fillet errors** — in the Fillet dialog, set Type to Variable radius and give
  each end vertex its own radius (a number or an expression); the radius eases smoothly between them. A fillet that
  fails names the edge or corner and the reason, says how large a radius would work, and highlights the failing
  edges. Not included: full round, conic and curvature sections, and face blend. No retry ladder or crash guard
  was built: a corpus of 40 fillets found nothing for them to rescue (ADR 0012).
- **Component library** — browse a folder of STEP files with previews and insert from it.

### Install this fork

Download the file for your system from the fork's
[latest release](https://github.com/aceagles/FreeShape/releases/latest). The files and first-run steps are those in
[Install](#install) below; the `.deb` is `freeshape_<version>+fork.<n>_amd64.deb`, where `<n>` is the release
number. Upstream's own downloads, the AM package and FreeShape Online do not include this fork's additions.

To run it from source or cut a release, see [BUILDING.md](BUILDING.md).

## Why

Onshape is great to use but cloud-only. FreeCAD is free and local but hard to love. FreeShape sits in between:
the Onshape workflow — feature list, sketcher, mates, drawings — running on your own computer, on the same
OpenCascade kernel FreeCAD uses, so you get real B-rep solids and proper STEP files.

## What you can do

- **Part Studios** — constrained sketches (splines, conics, DXF and image import …); extrude, revolve, sweep and loft
  as solids, surfaces or thin walls; fillets, chamfers, shell, draft, ribs, holes and real ISO threads; surface tools;
  patterns, mirror, booleans; frames from standard sections with trims, gussets, end caps and a cut list;
  variables with units, including ones *measured from the model*.
- **Assemblies** — Onshape-style mates, sub-assemblies, gear / rack / screw relations, a standard parts library
  (ISO screws, nuts, bearings), exploded views, interference check and bill of materials.
- **Drawings** — projected, section and detail views, dimensions that follow the model, parts lists and balloons;
  export **PDF** or **DXF with real AutoCAD dimensions**.
- **Sheet metal** — flanges, hems, jogs and tabs, exact flat patterns with bend lines, and nesting for laser cutting.
- **Simulation** — stress, deflection and safety factor under load; temperatures and a heatsink's °C/W.
- **Configurations, derived parts and version history** — many sizes from one table, and a readable *what changed*
  between any two versions, shown in 3D.
- **Import and export** — STEP (with colours), STL both ways (meshes come in as solids you can model on), BREP, and
  PNG pictures with a transparent background.
- **Plugins and scripts** — Gridfinity bins, timing pulleys, gears, laser-cut boxes and more, or write your own in
  Python ([PLUGINS.md](PLUGINS.md)).
- **In your language** — English, German, Spanish, French, Italian, Japanese, Russian or Simplified Chinese
  (View ▸ Language).

| Part Studio | Assemblies | Drawings |
|:---:|:---:|:---:|
| ![A part in the Part Studio](docs/screenshot.png) | ![A gear assembly](docs/images/assembly.png) | ![A 2D drawing with dimensions](docs/images/drawing.png) |
|    **Sheet metal** | **Stress simulation** | **Heat simulation** |
| ![A sheet metal part and its flat pattern](docs/images/sheet_metal.png) | ![Stress simulation: an aluminium bracket held by its bolt hole, 400 N on its base, coloured by von Mises stress with a safety factor of 2.1](docs/images/simulation_stress.png) | ![Heat simulation: a finned aluminium heatsink with 15 W into its pad, in still air, coloured by temperature, 3.71 °C/W](docs/images/simulation_heat.png) |

## New in 3.4

- **FreeShape Online (beta)** — [try it in your browser](https://freeshape.github.io/), with nothing to install and no
  account. It runs completely on your own computer, not on a server, and your files stay on your PC like normal.
- **Roll the view by dragging** — Shift+right-drag turns the model about the middle of the screen.
- **Better feature dialogs** — tall ones scroll, picked faces fade as you preview, and lost picks clear in one go.
- **Sketches that behave** — pull joined lines apart by deleting their join, Equal and Tangent keep your first pick's
  size and place, and Delete and Fix do only what you'd expect.
- **Show seam edges**, foldable groups for plugin settings, and fixes for Up to ends, patterns and fillets.

[Release notes](docs/releases/3.4.0.md) · [user guide](docs/USER_GUIDE.md) · full history in [CHANGES.md](CHANGES.md).

## Install

Grab the file for your system from this fork's [latest release](https://github.com/aceagles/FreeShape/releases/latest)
(upstream's are on [its release page](https://github.com/richiewillmott/FreeShape/releases/latest)):

| | File | First run |
|---|---|---|
| **Windows** | `FreeShape-Setup-<version>.exe` (or the portable zip) | SmartScreen warning: **More info → Run anyway** |
| **Mac** (Apple Silicon) | `FreeShape-<version>-mac-arm64.dmg` | Drag to Applications, then right-click → **Open** |
| **Linux** | `FreeShape-<version>-x86_64.AppImage` | `chmod +x` it and run (`am -i freeshape` installs upstream's build) |
| **Debian / Ubuntu** | `freeshape_<version>+fork.<n>_amd64.deb` | `sudo apt install ./freeshape_<version>+fork.<n>_amd64.deb` |
| **Flatpak** (Bazzite, Silverblue, SteamOS, Mint …) | `FreeShape-<version>-x86_64.flatpak` | `flatpak install --user FreeShape-<version>-x86_64.flatpak`, or double-click it |

- The installers aren't code-signed yet, hence the warnings.
- The Flatpak isn't on Flathub: update by installing the next release's file the same way, and remove it with
  `flatpak uninstall io.github.richiewillmott.FreeShape`.
- If the AppImage says FUSE is missing, run it with `--appimage-extract-and-run` or install `libfuse2`.
- **Can't install anything?** [FreeShape Online](https://freeshape.github.io/) (beta) runs in Chrome, Edge or
  Firefox. It runs completely on your own computer, not on a server, and opens and saves files on your PC like normal.
  It takes about 20–30 seconds to start, and has no simulation yet.
- To run from source or build it yourself, see [BUILDING.md](BUILDING.md).

When it starts, FreeShape asks GitHub whether there's a newer release and shows a notice if so; nothing is downloaded
or installed, and *Help* turns it off.

## Know Onshape? You already know FreeShape

Right-drag rotates (with `Shift`, it rolls), middle-drag pans, the wheel zooms. Select a plane and press `Shift+S` to
sketch; `L`, `R`, `C`, `D` draw lines, rectangles, circles and dimensions. `S` opens your tools at the mouse, `Tab` or
`` ` `` (Select other…) picks what's behind, `P` hides the planes. `Enter` accepts a feature and `Shift+Enter` accepts
it and starts another. Double-click any feature to edit it, and drag the rollback bar through history. Type `#name` in
any box to use a variable.

Everything else — every tool, key and option — is in the **[user guide](docs/USER_GUIDE.md)**. Option-by-option
progress against Onshape is tracked in [FEATURE_PARITY.md](FEATURE_PARITY.md).

## Honest limits

FreeShape is a capable tool for hobby, prototyping and small-business work, not a drop-in Onshape replacement:

- no FeatureScript (Python plugins and scripts instead), and no flexible sub-assemblies or mate limits yet;
- simulation is one part at a time, linear static stress and steady heat — no assemblies, contact or vibration yet;
- no real-time collaboration or cloud (on purpose);
- faces and edges an Extrude or Revolve made are tracked by name, like Onshape's (after the sketch curve each came
  from), and sketch regions by the curves around them, so resizing, holes, notches or a line drawn into a sketch
  afterwards carry through. Faces other features made (fillet rounds, holes) are still re-found by geometry, so a
  drastic change can occasionally make a feature on them need re-picking: a fillet or chamfer then keeps the edges
  it can still find and turns orange, other features turn red, rather than using the wrong edge.

The full list is in the [user guide](docs/USER_GUIDE.md#honest-limits).

## Licence

Free software under the **GNU GPL v3** — use it for anything, share it, change it; if you share a changed version,
share its source too. See [LICENSE](LICENSE). Built on OpenCascade and Qt / PySide6
([THIRD-PARTY-NOTICES.txt](THIRD-PARTY-NOTICES.txt)).

Copyright © 2026 Richard Willmott. Made with a lot of help from Claude.
