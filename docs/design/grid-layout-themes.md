# F26. Snap grid layout, font size and light/dark themes (added 2026-12-01)

Append-only, like `docs/DESIGN.md`. Later changes go in dated *Changes* notes at the end.

## Why

The owner (2026-12-01): "also fix the masonry style window. it sucks. everything jumps around,
buffers between cards is inconsistent, resizing doesn't always allow the same size as other
tiles that should be. i'd like to be able to decrease font sizes and have a light and dark
version."

What the old layout did (F11, PCM-LAYOUT-004):

- **Jumping.** `layout()` runs every second. The automatic layout put each card in whichever
  column was shortest *at that moment*. Card heights follow their content (an event appears, a
  process list changes, the speed test line changes), so a few pixels of growth in one card
  could send the next card to a different column, and every card after it moved too.
- **Uneven gaps.** Positions snapped to 10 px, sizes to 10 px, and the gap was 8 px, so two
  cards side by side could be 8, 10, 12 or 18 px apart, and a card's bottom edge rarely lined up
  with its neighbour's.
- **Sizes that don't match.** Resizing snapped the width and height to 10 px, measured from
  where the drag started, so two cards dragged "to the same size" ended up a few pixels apart,
  and a temperature card could never be made exactly as wide as two small cards and their gap.

PC Monitor stays read-only for the hardware (F25). Nothing here adds a control for it. Every
card and every reading stays as it is.

## Design

### The grid

All cards sit on one grid. Positions and sizes are whole grid units, so every gap is the same
and cards that should match can match exactly.

| | Unit | Gap | Pitch | Size of a card spanning *k* units |
|---|---|---|---|---|
| Columns | 96 px | 6 px | 102 px | `k * 102 - 6` |
| Rows | 13 px | 6 px | 19 px | `k * 19 - 6` |

- The gap between any two neighbouring cards is **6 px**, across and down.
- A normal card is 3 columns wide: **300 px**, the same width as before. Two cards and their gap
  are 6 columns (606 px), and so on, so a wide card always lines up with the cards above it.
- With *n* card columns there are `3n` grid columns, so the three temperature cards always
  share a row exactly (*n* units each).
- The smallest temperature card is 13 rows: **241 px** (it was 240 px).
- Positions are `x = col * 102`, `y = row * 19`, measured from the board's top left.
- Saved layouts keep the same format (`{x, y, w, h}` in pixels, F2), always on the grid. A
  layout saved before this change is snapped to the nearest grid place and size when loaded
  (never smaller than the minimum), so it shows up tidy without the owner doing anything.

### Card heights: grow, never jitter

- A card's height is a whole number of rows: the rows the owner chose (if any), or more if its
  content needs more. Content is never cut off and never scrolls (PCM-LAYOUT-003 still holds).
- During a session a card's height only grows. If its content shrinks (an event clears, a
  shorter process name), the card keeps its height, so nothing below it moves back and forth
  every second. The heights are measured fresh (and may shrink) when the layout really changes:
  Reset layout, a card hidden or shown, the font size changed, a list length changed, a card
  resized by the owner, or the page reloaded.
- Temperature cards fill the height they are given (as before), on the row grid.

### Automatic layout: a fixed plan

- The number of card columns is chosen as before (as many as fit the window, at least as many as
  keep the cards on the screen, never more than fit the screen, F11).
- The automatic layout makes a **plan**: each small card is put in a column, in page order,
  shortest column first, using the heights at that moment. The plan is kept until the column
  count changes, a card is hidden or shown, the font size changes, a list length changes, Reset
  layout is pressed, or the first real readings arrive. Between those, a card never changes
  column; at most it moves down when a card above it grows.
- The temperature cards go below the tallest column, as many to a row as there are card
  columns (at most three), each the same width: `floor(3n / per_row)` grid columns.

### Manual layout (Edit mode)

- Moving a card snaps its place to the grid while it is dragged; resizing snaps its size to the
  grid. Every card is at least its minimum width (3 columns at the normal font size) and the
  temperature cards at least 13 rows tall.
- When a card lands on another, the lower one is pushed down to just below it, one gap apart (as
  before, PCM-LAYOUT-004, now on the grid so the gap is always 6 px).
- Moves and resizes still stop at the screen's edge (PCM-LAYOUT-007).

### Font size

- New setting `font_scale`, in percent: one of 70, 80, 90, 100, 110, 120, 130. Default 100.
- Two buttons, **A−** and **A+**, in the header in both the browser page and the app window.
  Each press moves one step, saves at once (like the list-length drop-downs) and says the new
  size in a toast. The tooltip says the current size.
- Every text size on the page scales, including the chart axis labels, tooltips and band labels.
- The smallest card width scales with the font: `max(3, ceil((300 * scale + 6) / 102))` grid
  columns, so the larger sizes never clip a number. At 100 % and below it is 3 columns (300 px).

### Light and dark themes

- New setting `theme`: `"dark"` (default, the current look) or `"light"`.
- One button in the header (☀ in dark, ☾ in light) switches theme, saves at once and keeps it
  across reloads and app restarts. Applied before the page first paints (from a copy kept in the
  browser) so the page doesn't flash dark before going light; the saved setting wins.
- Every colour on the page is a CSS variable set per theme, including the header bar, tooltips,
  chart grid lines, chart text, the chart label plates and the sensor line colours. The canvas
  reads the variables when it draws.
- The status colours (green, yellow, red) keep their meaning in both themes. The dark theme's
  values are unchanged, so existing colour tests still hold. The light theme uses darker shades
  so they read on white.
- Text and dim text must have a contrast of at least 4.5:1 against the card in both themes.

### Server

- `DEFAULT_SETTINGS` gains `"theme": "dark"` and `"font_scale": 100`.
- `apply_settings` accepts `theme` only if it is `"dark"` or `"light"`, and `font_scale` only if
  it is one of `FONT_SCALES`; anything else keeps the previous value.
- `GET /api/settings` also returns `font_scales`.

## Tests

Unit (`tests/unit/test_server_logic.py`):
- `test_theme_and_font_scale_are_validated`: good values are kept; bad types, unknown themes,
  sizes off the list and bools keep the previous value.
- `FACTORY_SETTINGS` (conftest and the child-process test) gains the two keys; the existing
  `FACTORY_SETTINGS == DEFAULT_SETTINGS` test checks they match.

Integration (`tests/integration/test_http_api.py`):
- `test_settings_round_trip_theme_and_font_scale`: POST then GET returns them and `font_scales`.

System (`tests/system/test_layout_grid.py`):
- `test_every_card_sits_on_the_grid[browser|app-window]`: left, top, width and height of every
  card are whole grid units.
- `test_neighbouring_cards_are_one_gap_apart`: every pair of side-by-side cards with no card
  between them is exactly 6 px apart, and the same for cards above each other in a column.
- `test_cards_stay_put_while_content_changes`: with the Events list and process list switching
  between short and long every second, no card changes column, and after the first long state
  no card moves at all.
- `test_resizes_land_on_the_same_sizes`: two cards resized by slightly different drags end up
  exactly the same size; a temperature card widened to two cards is exactly 606 px.
- `test_moved_card_lands_on_the_grid`: a card dropped at an odd offset is on the grid, one gap
  from its neighbours.
- `test_old_pixel_layout_is_snapped_to_the_grid`: a layout saved with 8 px gaps loads on the grid
  with no overlap.
- `test_font_size_buttons_scale_text_and_save[app|browser]`: A− and A+ step the size, save it,
  scale the body text, survive a reload, and leave every card on the grid.
- `test_no_card_clips_at_the_smallest_and_largest_font`: at 70 % and 130 % nothing is cut off
  (the existing `NO_OVERFLOW` check) and the network card fits four-digit speeds.
- `test_theme_toggle_switches_and_saves`: the button switches `data-theme`, the page and card
  backgrounds change, the setting is saved and survives a reload, and the chart's grid colour
  follows the theme.
- `test_both_themes_define_every_colour_and_keep_contrast`: every colour variable is set in both
  themes, and text and dim text reach 4.5:1 against the card.

The existing layout tests (F11, PCM-LAYOUT-001 to -017) keep running unchanged and must pass.

## Not yet covered

- The look of the light theme on the real Office PC window (checked by screenshot only).
