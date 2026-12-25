# Colour schemes, custom backgrounds, right-column channel

Three display options of `otd`, all in the menu and in `settings.cfg`.

| Option | Menu | settings.cfg | Values |
|---|---|---|---|
| Colour scheme | System: COLOUR SCHEME | `scheme=` | 0 Classic (default), 1 Panel, 2 High contrast, 3 Colour-blind safe |
| Background | System: BACKGROUND | `bg=<name>` (no line = default) | Default, or a file `/own/ui/bg/<name>.raw` |
| Cards on the right | Display: RIGHT CARDS | `rcards=` | 0 CH1 + CH2 (M when the Math page says so), 1 CH1, 2 CH2, 3 M |

A press on the entry cycles to the next value; the change shows at once and is saved with the other settings (rate limited, see `settings_save`).

## Palette

Every `COL_*` colour in `ui.c` reads a run-time table (`pal[]`, filled from `schemes[]` by `ui_set_scheme`). The traces take their colour from `col_of[]`
(CH1, CH2, M), so the trace layers, the cards, popups, menu, carousel, toasts, overlays of other modules and the key-fact bar follow the scheme with no extra code.
New code uses `COL_*` and never RGB literals.

| Colour | Classic | Panel | High contrast | Colour-blind safe |
|---|---|---|---|---|
| CH1 | yellow FFD43B | green 3DDC5C | yellow FFFF00 | orange E69F00 |
| CH2 | cyan 22D3EE | blue 3B8CFF | cyan 00FFFF | sky blue 56B4E9 |
| M | pink F472B6 | pink F472B6 | magenta FF40FF | pink E08CC0 |
| Trigger | orange FF8A3D | orange FF8A3D | orange FF8000 | yellow F0E442 |
| RUN | green 22C55E | lime A3E635 | green 00FF40 | teal 00C08B |
| WAIT | amber F59E0B | amber F59E0B | amber FFC000 | salmon FF8F66 |
| INFO | blue 60A5FA | cyan 22D3EE | light blue 66B2FF | light grey B8C4D6 |
| STOP | red EF4444 | red EF4444 | red FF4040 | vermilion FF6A1F |
| Text 1 / 2 / 3 | E6ECF5 / 9AA6B8 / 5E6A7D | same | FFFFFF / E2E8F2 / AEB8C8 | same, text 3 6A7689 |

`Panel` follows the LEDs of the front panel (CH1 green, CH2 blue); RUN moves to lime and INFO to cyan so that no status colour doubles a channel.
`Colour-blind safe` uses the Okabe-Ito hues and no red / green pair; the status colours differ in hue and lightness.
`COL_PANEL`, `COL_BG` and `COL_TOPBAR` are the same in all schemes (see the next section), so `High contrast` raises the text and the accent colours only.

## The baked background

`bg.raw` (`tools/ui_assets.py`) is a picture with the Classic colours baked in a few small places: the badges of the channel cards, the trigger badge, the RUN pill of the top
bar, the colour bars of the right cards, the trigger position marker. The scheme is a menu choice, so these elements are repainted at run time:

After a background is loaded, `bg_paint_scheme()` (ui.c) paints the elements again into `bg` with the palette: the cover of each
   element is the card colour (`COL_PANEL`) or, for the pill, the pixel left of it (the top bar is a vertical gradient), then a rounded rectangle (radius 5, as baked) and the label in `COL_BG`.
   The geometry sits in the `CHR_*` constants in front of `bg_paint_scheme`; they mirror `tools/ui_assets.py`.
   For Classic nothing is painted (what is baked is Classic): the pixels are identical to the baked file (`test_classic_is_the_default_and_equals_the_baked_chrome`).
   The painting happens once per scheme or background change into `bg`, so the per-frame `restore()` needs no extra cost.

Everything else that carries a colour is drawn at run time over the baked card (values, units, edge icon, M badge, the bars of the right cards when the shown channel differs).
Still baked and not recoloured: the grey static labels ("FREQ", "PK-PK", "H" badge, grid dots); they are the same grey in every scheme. In `High contrast` they stay Classic grey.

## Custom backgrounds

* A background is `/own/ui/bg/<name>.raw`: 800x480, RGB565 little endian, exactly 768000 bytes (other sizes are ignored). Up to 12 are listed, names of 23 characters at most, sorted. `bg=<name>` in settings.cfg;
  a missing or damaged file silently falls back to the default (and the line is dropped at the next save).
* The scheme is painted into the loaded background, so any scheme works on any background.
* `tools/make_bg.py PICTURE [-o OUT.raw] [--dim 0.32] [--blur 3]`: crops the picture to 800x480 (cover), blurs it, darkens it (inside the grid by `--dim`, outside much more) so that the
  traces stay readable, and puts it behind the chrome of the standard `ui_build/bg.raw`: only the pixels of the plain dark areas (screen and grid colour) are replaced, every pixel with chrome
  (cards, top bar, grid dots and axes, text) is kept. Needs Pillow and numpy. No picture is shipped with the firmware.
* `python3 tools/install.py --background FILE [--background-name NAME]`: FILE is a `.raw` or a picture (converted with the chrome of the package). It is uploaded after the normal install through the same verified path
  (`<name>.new`, md5 check, `mv`), only over the fast link (otd or ownd, never the slow original shell). `NAME` is limited to letters, digits, `-`, `_` (it becomes a file name and goes into a shell command).
  `--check --background FILE` compares the device, `--dry-run` lists the plan; none of the existing safety steps (bridge first, run.sh fallback, `/own/disable`) is touched.
  To remove a background delete the file on the scope (`rm /own/ui/bg/<name>.raw`); the menu then returns to the default.
* Platform: `os_listdir()` (getdents64 on the ARM, readdir on the host) lists the directory; the list is read at start, when the entry is pressed and when settings load.

## Right column

`RIGHT CARDS`: the six cards show one set of measurements per channel. With CH1 + CH2 (default) the upper three are CH1, the lower three CH2, or M if `Math: CARDS` is set (unchanged).
With one channel (CH1, CH2 or M) all six cards belong to it: the first three are the three measurements chosen on the Measure page (Math page for M), the other three show the next
measurements in the list order that are not among those three (`extra_meas`), so the column never shows a value twice. The colour bar and the label of every card follow the channel shown.
The sparkline history restarts when the choice changes. M with M switched off shows "-" values.

## Tests

`tools/tests/test_otd_theme.py` (host simulation):
pixel colours of the traces and of the chrome per scheme; Classic equals the baked file; the schemes differ; the setting survives a restart; the menu entries work (physical F keys) and write `scheme=` / `bg=`;
a background file shows through and a bad or missing file is ignored; the colour bars of the right cards per `rcards`; `tools/make_bg.py` keeps chrome and dims a white picture.
`tools/tests/test_install.py`: `--background` (upload, md5, name check, wrong size, corrupt upload, slow shell refused, dry run, check).

## Limits

* Colours on the real panel depend on RGB565 and the backlight. A scheme change reads 768 KB from /own/ui and repaints (expected well below 100 ms, **[open]**).
* Backgrounds are installed with the installer only (no upload from the web app).
* Static grey labels baked into `bg.raw` do not follow `High contrast`.
