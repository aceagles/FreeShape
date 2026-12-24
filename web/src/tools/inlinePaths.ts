/**
 * Stroke paths (24 x 24 box) for tools that have no exported desktop icon: the sketch tools, as the approved layout draws
 * them (plans/browser-client/layout-mock/Main.dc.html, the `D` map). The constraint paths also draw the glyphs beside
 * sketch items. `ToolIcon` uses a path when the icons folder has no file of that name.
 */
export const inlinePaths: Readonly<Record<string, string>> = {
  select: 'M6 3l12 9-6 1-3 6z',
  // a picture in a frame: the Canvas tool and its feature row (card I12.5; the desktop's own icon comes with I12.3)
  canvas: 'M4 5h16v14H4z M4 16l5-5 4 4 3-3 4 4 M15.5 9.5m-1.5 0a1.5 1.5 0 1 0 3 0a1.5 1.5 0 1 0-3 0',
  line: 'M5 19L19 5',
  rectangle: 'M4 6h16v12H4z',
  circle: 'M12 12m-8 0a8 8 0 1 0 16 0a8 8 0 1 0-16 0',
  arc: 'M4 18A14 14 0 0 1 18 4',
  point: 'M12 12m-2 0a2 2 0 1 0 4 0a2 2 0 1 0-4 0',
  dimension: 'M4 6v12 M20 6v12 M4 12h16 M7 9l-3 3 3 3 M17 9l3 3-3 3',
  construct: 'M4 20l3-3 M10 14l4-4 M17 7l3-3',
  // the Drawing tab's view tools (card I4.5): a view, and a view with another projected from it
  base_view: 'M4 7h12v12H4z M9 3h11v11',
  projected_view: 'M3 4h8v8H3z M14 14h7v7h-7z M7 12v5h5 M10 14.5l3 2.5-3 2.5',
  // a view cut along a dash-dot line with arrowheads, and a view with a circle picked out and its enlargement (card I4.6)
  section_view: 'M3 6h14v12H3z M10 3v18 M7 5l3-2 3 2 M7 19l3 2 3-2 M20 8v8',
  detail_view: 'M3 4h10v10H3z M8 9m-2.5 0a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0-5 0 M13 14l3 3 M18 18m-3.5 0a3.5 3.5 0 1 0 7 0a3.5 3.5 0 1 0-7 0',
  delete: 'M5 7h14 M9 7V4h6v3 M7 7l1 13h8l1-13',
  note: 'M5 4h14v13H9l-4 4z M9 9h6 M9 13h4',
  balloon: 'M12 3a5 5 0 1 0 0 10a5 5 0 0 0 0-10z M12 13v8 M5 21h14',
  coincident: 'M12 12m-3 0a3 3 0 1 0 6 0a3 3 0 1 0-6 0 M4 20l5-5 M20 4l-5 5',
  horizontal: 'M4 12h16',
  vertical: 'M12 4v16',
  parallel: 'M6 20l6-16 M12 20l6-16',
  perpendicular: 'M4 19h16 M12 19V5',
  tangent: 'M4 5h16 M12 13m-8 0a8 8 0 1 0 16 0a8 8 0 1 0-16 0',
  equal: 'M5 9h14 M5 15h14',
  midpoint: 'M4 18h16 M12 18l-4-7h8z',
  concentric: 'M12 12m-8 0a8 8 0 1 0 16 0a8 8 0 1 0-16 0 M12 12m-3 0a3 3 0 1 0 6 0a3 3 0 1 0-6 0',
  symmetric: 'M12 3v18 M5 8l3 4-3 4 M19 8l-3 4 3 4',
  fix: 'M12 4v12 M6 16h12 M8 20l2-4 M12 20l2-4 M16 20l2-4',
  normal: 'M4 19c4-10 12-10 16 0 M12 11V3',
  trim: 'M4 18L20 6 M4 6l5 5 M4 12l3 3 M15 20l5-5',
  corner_fillet: 'M5 19v-8a6 6 0 0 1 6-6h8',
  use_edge: 'M4 20h16 M7 20V9l5-5 5 5v11 M12 12v8',
  point_on: 'M4 18L20 6 M12 12m-2 0a2 2 0 1 0 4 0a2 2 0 1 0-4 0',
  // the desktop sketch row's tools with no exported icon (card I9.4)
  center_rectangle: 'M4 6h16v12H4z M12 12m-1 0a1 1 0 1 0 2 0a1 1 0 1 0-2 0',
  polygon: 'M12 3l8 6-3 10H7L4 9z',
  arc3: 'M4 18A14 14 0 0 1 18 4 M4 18m-1 0a1 1 0 1 0 2 0a1 1 0 1 0-2 0 M18 4m-1 0a1 1 0 1 0 2 0a1 1 0 1 0-2 0',
  arc_center: 'M5 19A14 14 0 0 1 19 5 M5 19h4 M5 19v-4',
  spline: 'M3 17c4-12 7 2 11-6s4-4 7-6',
  ellipse: 'M12 12m-9 0a9 5 0 1 0 18 0a9 5 0 1 0-18 0',
  text: 'M5 6h14 M12 6v13 M9 19h6',
  construction: 'M4 20l3-3 M10 14l4-4 M17 7l3-3',
  offset: 'M4 18a12 12 0 0 1 12-12 M8 20a12 12 0 0 1 12-12',
  slot: 'M8 7h8a5 5 0 0 1 0 10H8a5 5 0 0 1 0-10z',
  extend: 'M4 18h10 M17 18h3 M14 18V6',
  normal_to: 'M3 18l6-8h12l-6 8z M12 13V3 M9 6l3-3 3 3',
}
