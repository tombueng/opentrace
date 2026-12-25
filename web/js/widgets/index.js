// Registry of the widget types. Add a widget by writing a module that exports {label, units, minW, minH, create(ctx)} and listing it here.
import { scopeWidget } from './scope.js';
import { measureWidget } from './measure.js';
import { cursorsWidget } from './cursors.js';
import { spectrumWidget } from './spectrum.js';
import { histogramWidget } from './histogram.js';
import { statusWidget } from './status.js';
import { controlWidget } from './control.js';
import { busdecWidget } from './busdec.js';
import { historyWidget } from './history.js';
import { trendWidget } from './trend.js';
import { eventsWidget } from './events.js';
import { xyWidget } from './xy.js';
import { eyeWidget } from './eye.js';
import { mathchWidget } from './mathch.js';
import { sessionWidget } from './session.js';
import { setupsWidget } from './setups.js';
import { aiWidget } from './ai.js';
import { verticalWidget } from './vertical.js';
import { horizontalWidget } from './horizontal.js';
import { frontpanelWidget } from './frontpanel.js';
import { audioWidget } from './audio.js';
import { demodWidget } from './demod.js';
import { videoWidget } from './video.js';
import { pairingWidget } from './pairing.js';

export const REGISTRY = {
  scope: scopeWidget, control: controlWidget, vertical: verticalWidget, horizontal: horizontalWidget, frontpanel: frontpanelWidget, measure: measureWidget, cursors: cursorsWidget, spectrum: spectrumWidget, histogram: histogramWidget, status: statusWidget,
  busdec: busdecWidget, history: historyWidget, trend: trendWidget, events: eventsWidget, xy: xyWidget, eye: eyeWidget, mathch: mathchWidget, session: sessionWidget, setups: setupsWidget, ai: aiWidget,
  audio: audioWidget, demod: demodWidget, video: videoWidget, pairing: pairingWidget,
};
export const WIDGET_TYPES = Object.keys(REGISTRY);
