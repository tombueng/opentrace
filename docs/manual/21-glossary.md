# 21. Glossary

Terms as used by the firmware and this manual, in alphabetical order.

| Term | Meaning |
|---|---|
| **Acquisition** | one record taken by the FPGA: 4064 samples of 8 bits per channel, trigger point at sample 2022 |
| **Alpha** | the blend weight of a dim curve over the background: references 90 / 255 (35 %), persistence layers 255 / 110 / 55 (100 / 43 / 22 %) |
| **Annotation** | the insight overlay: arrows, level lines and labels written on the picture (Display > ANNOTATE Off / Auto / Full) |
| **AUTO (trigger)** | the trigger mode that free-runs (a forced record) when no trigger arrives; the top bar says `AUTO` until a record triggers (`TRIG'D`) |
| **Autoset** | the classic autoset, level 2 of AUTO: finds a time base with 3 to 5 periods, rising edge, level in the middle; never touches the analog stage |
| **AUTO (mode)** | `CT-AUTOSET` steps through 1 LAYOUT (no autoset yet), 2 SETUP (the autoset), 3 DETECT, off; any change by hand switches it off; the LED and `AUTO n/3` show it; off at every start ([chapter 8](08-insight.md)) |
| **COMPARE** | Acquire > COMPARE: the other channel drawn faintly at this channel's baseline ([chapter 10](10-curves.md)) |
| **Analog stage** | relays, input divider, gain amplifier, position DACs: the part of the hardware in front of the ADCs; written only by the gated writer |
| **Blind time** | the time the FPGA takes no data: read-out + re-arm + refill of the pre-trigger data; also the records a software test skips |
| **Bus view** | the full-screen decoded display of a recognised bus ([chapter 9](09-bus-view.md)) |
| **Candidate / sure / active** | the stages of the bus view's mode logic: seen, confirmed over several records, shown |
| **Card** | one of the six measurement cards in the right column, or a status card (DETECT, MATCH, MASK, GOLDEN BUS) |
| **Carousel** | the knob menu: every entry of every page in one list, the focused entry large in the middle |
| **Count (ADC count)** | one step of the 8-bit sample; 25 counts per division; the volt value depends on range, probe and calibration |
| **Dead time** | blind time between two records; shown as DEAD TIME and REC RATE |
| **DETECT** | the scan that probes six (seven) time bases and recognises a bus or a signal class ([chapter 8](08-insight.md)) |
| **Display space** | software drawing: moving, shrinking and zooming pictures without writing any hardware register |
| **F0 .. F6** | the soft keys beside the screen: F0 MENU ON/OFF, F1 .. F5 rows, F6 (MODE) next column |
| **FN-n** | the firmware name of a soft key (`FN-0` .. `FN-7`); also the remote key that presses entry n |
| **Forced record** | a record the auto trigger took because no trigger arrived (status bit 6 clear) |
| **Front end** | the analog stage, "locked" when the gate refuses writes to it |
| **Gate** | the permission the analog writer needs: the `novendor` cold start, or `/own/ui/analog.enable` plus `arm` |
| **Geiger tick** | a short click for every triggered record or other event (GEIGER setting) |
| **Golden bus** | the saved event list of a good bus run, compared with the live stream ([chapter 9](09-bus-view.md)) |
| **Hit** | a record or event that matches a search or software-trigger condition |
| **Insight engine** | `insight.c`: finds features (period, levels, edges, pulses, bursts, glitches) with uncertainty and confidence in every record |
| **Knob menu** | the carousel opened by clicking V0 |
| **Layer** | one of the dim pictures behind the newest trace (persistence layer), or one of the UI layers in the paint order |
| **Lock-in** | a placement stays for 1.5 s before it may move, so labels do not jump |
| **M** | the math channel, pink / magenta in the default scheme |
| **Mini-map** | the overview of the whole record in the top bar |
| **NORMAL (trigger)** | the trigger mode that waits for a trigger; the top bar says `WAIT` while it waits |
| **Notice** | the one-line message at the bottom of the grid that says what a key did or why it refused |
| **otd** | the device program: display, acquisition, link and screen sleep in one loop |
| **otdog** | the watchdog supervisor: feeds the hardware watchdog only while `otd` shows a heartbeat |
| **Overlay** | annotation drawing placed by `overlay.c`; also "overlay region" (a popup or menu column over the grid) |
| **Persistence** | the three drawn pictures per channel kept; PERSISTENCE (default 1 = off) says how many are drawn dimmed behind the newest ([chapter 10](10-curves.md)) |
| **Pin** | a history record kept outside the ring (32 at most); also a menu entry pinned to the top of the knob menu (16 at most) |
| **Pointer** | the `F0 ->` that a tip sets: F0 opens the page and the tile blinks |
| **Record** | 4064 samples per channel with its status; the unit of acquisition, history and search |
| **Reference** | a stored record (R1 .. R4) drawn dim behind the live traces and used by the mask test |
| **Section** | a page of the knob menu (one colour in the strip at the right edge) |
| **Slot** | one entry position of a menu column; also a stored trace (a list of vertical spans per pixel column) |
| **Software trigger** | a test on records already taken: stop on match or count ([chapter 6](06-trigger.md)) |
| **Spread** | the robust standard deviation `(p90 - p10) / 2.56` of a window; shown as `±` |
| **Stable value** | the median (or trimmed mean) of the statistics window that a card shows |
| **Stream** | the decoded items of a bus over many records, with gap markers ([chapter 9](09-bus-view.md)) |
| **Suggested** | the knob menu section with entries the scope proposes from what it sees |
| **Sweep** | the row-by-row drawing of the traces straight into the frame buffer |
| **Tick (UI)** | one pass of the user interface loop (40 to 100 ms; longer when it is slow) |
| **Tip** | a one-line friendly hint at the right edge, each shown once |
| **Tour** | the F1 zoom round trip through the features |
| **Trigger point** | the middle of the record (sample 2022), marked orange |
| **Unresolved** | an edge shorter than 3 sample periods: shown as `<` that value, not as a measurement |
| **V0** | the multi-purpose knob (`FN-MLEFT` / `FN-MRIGHT` / `FN-MZERO`) |
| **Value mode** | after a click on an entry whose value changed: turning changes the value, a click leaves |
| **Vertical stage** | the same as analog stage; "vertical" settings are range, position, coupling, bandwidth, probe |
| **wfm/s** | waveforms (records) per second, shown in the top bar |
| **Window** | the statistics window (40 values, about 4 s) or the spectrum window (Hann / Rect) |
