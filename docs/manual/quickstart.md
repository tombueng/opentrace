# Quick start: the first ten minutes

Assumption: OpenTrace is installed ([chapter 1](01-install.md)) and the scope is on. You need one probe (10x, the default setting) and the scope's own probe-compensation output (1 kHz square wave). The rear USB-B is not needed.
Tags as in the [manual](README.md): **[device]** = run on our scope, **[host]** = simulation only, **[open]** = to be confirmed at the scope.

## The three things to try first

**1. Let AUTO help you.** Connect a signal and press **`CT-AUTOSET`**. AUTO is off at every start; the first press is the **layout** level (CH1 and CH2 are kept apart and inside the grid), the second runs the **autoset**, the third adds **signal and bus recognition**, the fourth switches AUTO off. Turn any knob and AUTO steps aside at once: the scope never fights your hand ([chapter 8](08-insight.md)).

![AUTO mode: two channels held apart, annotated, with a key-fact card](../hero/annotated_auto.png)

*Simulation: CH1 sine and CH2 square on one clock. Period, frequency, duty and edge times are written on the trace; the card says what the signal is.*

**2. Read the calm numbers.** The three cards per channel (FREQ, PK-PK, SHAPE) fill in after about 3 s of stable signal and then stay put; an unsteady value shows a `±` spread ([chapter 7](07-measure.md)).

**3. Let it find a bus.** Connect a UART, I2C, SPI or CAN signal and press **DETECT** (Acquire or Display page, or AUTO level 3). A green card names the bus and sets the time base; after a few seconds the **bus view** replaces the plot and shows the decoded stream bit-aligned with the trace ([chapter 9](09-bus-view.md)).

![CAN bus view](../hero/can_decoded.png) ![UART bus view](../hero/uart_decoded.png)

*Simulation: CAN 500 kbit/s with frame fields and CRC; UART 9600 8N1.*

## The first ten minutes, step by step

| Min | Step | What you should see |
|---|---|---|
| 0 | **Power on.** | The original program's screen shows for about 45 s (it sets up the analog stage), then the OpenTrace start-up animation (about 3 s), then the main view. Do not press keys during the first 45 s. |
| 1 | **Look at the screen.** Top left: the state word; bottom strip: V/div, time per division, trigger. | With nothing connected: `AUTO` (the auto trigger) and a flat line per channel. Chapter [3](03-main-view.md). |
| 2 | **Probe check.** Connect the probe tip and ground clip to the compensation output; press **`TG-PROBECHECK`**; set the time base with the **TIME/DIV** knob to 200 us/div .. 1 ms/div. | A popup shows frequency, overshoot and top slope and a verdict: green **FLAT**, amber **OVER** / **UNDER** / **RINGING**. Turn the probe's trimmer until FLAT. Close with the key again. Chapter [7](07-measure.md). |
| 3 | **Autoset.** Press **`CT-AUTOSET`** **twice**: 1st press = AUTO 1 LAYOUT, 2nd = AUTO 2 SETUP (the autoset: time base with 3 to 5 periods, rising edge, level in the middle); 3rd = DETECT, 4th = off. | The key LED and `AUTO 2/3` in the top bar show the level. The notice says e.g. `autoset: 1.00 kHz square`; the top bar shows `TRIG'D`. Chapter [8](08-insight.md). |
| 4 | **Read the cards.** | FREQ, PK-PK, SHAPE with `stable` or a `±` spread; the `KEY FACT` toast names the signal. |
| 5 | **Watch the annotations.** | Period arrow, high / low lines, pk-pk arrow, pulse widths, written in free areas; `F1 > TOUR` badge. Switch with **Display > ANNOTATE** (Off / Auto / Full). |
| 6 | **Take the tour.** With no menu open press **F1**. | The scope zooms to the period, the rise time, back to the full view, and so on; **V0** steps, any other key ends it. **[host]** |
| 7 | **Open the F-key menu.** Press **F0** (MENU ON/OFF). | A page opens in the right column; **F1 .. F5** press its five rows, **F6** (MODE) goes to the next column. **`MENU-DISPLAY`**, **`TG-MENU`** and the other menu keys open their own pages. Chapter [5](05-menus.md). |
| 8 | **Open the knob menu.** Click **V0**. | A carousel with every entry; turn to browse, **click** to select, turn to change the value, click to leave, **hold 0.6 s** to pin an entry. The first entries under **Suggested** are what the scope proposes. |
| 9 | **Set a trigger.** Turn the **trigger level knob**; press **`TG-MENU`** for edge, level and mode; press it again for pulse width and overtime. | The orange `T` marker moves; `TRIG'D` stays lit when the level is inside the signal. Chapter [6](06-trigger.md). |
| 10 | **Freeze and look back.** Press **`CT-RS`** (RUN / STOP), then turn the **trigger level knob** (10 stored records per step) or open the History page (`MENU-CURSOR` twice) and turn the **horizontal position knob**. | The top bar shows `37/512  -4.2 s`: the stored record you are looking at. `CT-RS` again returns to live. Chapter [13](13-history-search.md). On the plain main view the horizontal position knob moves the display window over the record instead (press it to centre again, [chapter 3](03-main-view.md)). |

## More things worth doing early

1. **Pin your favourites.** In the knob menu hold V0 on `TIME/DIV +`, `LEVEL +`, `ANNOTATE` (0.6 s each): they come first from now on.
2. **Search the past.** Stop, `MENU-CURSOR` three times (Search), choose Glitch, **RUN SEARCH**, then NEXT ([chapter 13](13-history-search.md)).
3. **Store a reference.** `MENU-SR` > STORE with a good signal on screen; later the dim curve behind the live trace is your before / after ([chapter 10](10-curves.md)); `MENU-SR` again for the mask test ([chapter 14](14-mask.md)).
4. **Catch a glitch with a software trigger** ([chapter 6](06-trigger.md)).
5. **Drive it from the PC or an AI agent**: `python3 -m opentrace --sim sine measure --json` works without a scope; `python3 -m opentrace mcp` starts the MCP server ([chapter 17](17-remote.md)).
6. **Know your way back.** `python3 tools/ownctl.py disable` and a power cycle starts only the original program; `enable` brings OpenTrace back ([chapter 1](01-install.md)).

Optional: Acquire > **PERSISTENCE** (afterglow) is off by default (1 layer); set 3 to see dimmed older pictures ([chapter 10](10-curves.md)).

## If something is off

* Nothing happens on a key: the menu may be closed (F0 opens it) or the key has no function (the notice says so).
* No trigger: `AUTO` instead of `TRIG'D`: press `TG-PHALF` (level to the middle). The hardware trigger is **CH1 only**.
* The screen is dark: screen sleep; press any key (that key is not executed).
* The PC tool hangs: **switch the scope off and on**, wait for the boot ([chapter 19](19-troubleshooting.md)).
* The buzzer is silent: **SOUND is off by default** ([chapter 16](16-sound.md)).
