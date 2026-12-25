// Pairing: lets this browser be paired with the scope (docs/host_api.md section 11), for the pages that need the shell or file transfer of otd.
// Same section as in the Install and Diagnosis tabs (js/pairingui.js); this widget puts it next to the live views.
import { el } from '../ui.js';
import { mountPairingPanel } from '../pairingui.js';

export const pairingWidget = {
  label: 'Pairing', units: { w: 10, h: 9 }, minW: 300, minH: 200,
  create(ctx) {
    const hub = ctx.hub;
    const root = el('div', { class: 'pairing-widget' });
    const panel = mountPairingPanel(root, {
      getLink: () => hub.link, getSim: () => (hub.simScope && hub.simScope.pair) || null,
      why: 'The shell and the file transfer of the scope (used by the full diagnosis and the installer) work only for a paired browser.',
    });
    const off = hub.on('conn', () => panel.refresh());
    return { el: root, refresh: () => {}, destroy: () => { off(); } };
  },
};
