// Markdown ticket (generated FROM the JSON report, layout of docs/diag_report.md section 8), issue links, file download.

const cell = (s) => String(s ?? '-').replace(/\|/g, '\\|').replace(/\n/g, ' ');
const yn = (v) => (v === null || v === undefined ? '-' : v ? 'yes' : 'no');
const fence = (t) => '```\n' + String(t).replace(/```/g, "'''").trimEnd() + '\n```';

function details(title, item) {
  if (!item) return '';
  if (item.skipped) return `<details><summary>${title} (skipped: ${item.skipped})</summary>\n\n</details>\n`;
  const state = item.ok ? '' : ` (error: ${cell(item.error)})`;
  const body = item.text ? fence(item.text + (item.truncated ? '\n[truncated]' : '')) : '(empty)';
  return `<details><summary>${title}${state}</summary>\n\n${body}\n\n</details>\n`;
}

export function renderMarkdown(r) {
  const L = [];
  const t = r.tool || {}, h = r.host || {}, u = r.usb || {}, l = r.link || {}, d = r.device || {}, reg = r.registers || {};
  const st = r.selftest || [];
  const pass = st.filter((s) => s.ok === true).length, ran = st.filter((s) => s.ok !== null).length;
  L.push('# OpenTrace support report', '', `\`${r.schema}\` - created ${r.created} - ${t.name} ${t.version} (${t.kind})`, '');
  L.push('## Summary', '', '| Item | Value |', '|---|---|',
    `| Scope found | ${u.state === 'found' || (r.mode && r.mode.sim) ? 'yes' : 'no'} (USB state: ${cell(u.state)}) |`,
    `| Link ok | ${yn(l.ok)} |`, `| Kick needed | ${yn(l.kick_needed)} |`,
    `| Identity | ${cell(d.identity && d.identity.kind)} |`, `| Echo (median) | ${l.echo_ms === null || l.echo_ms === undefined ? '-' : l.echo_ms + ' ms'} |`,
    `| USB speed | ${cell(u.speed)} |`, `| cdc_subset bound | ${yn(u.cdc_subset_bound)} |`, `| Self-test | ${pass}/${ran} passed |`, '');
  L.push('## Findings', '');
  if (r.notes && r.notes.length) r.notes.forEach((n) => L.push(`- ${n}`)); else L.push('none');
  L.push('');
  L.push('## Host', '', `- OS: ${cell(h.os)} ${cell(h.os_release || '')}`.trimEnd(), `- Architecture: ${cell(h.arch)}`);
  if (h.browser) L.push(`- Browser: ${cell(h.browser.name)} ${cell(h.browser.version)} (WebUSB: ${yn(h.browser.webusb)}, secure context: ${yn(h.browser.secure_context)})`);
  if (h.webusb) L.push(`- Granted USB devices: ${h.webusb.granted_devices}${h.webusb.last_error ? `; last error: ${h.webusb.last_error}` : ''}`);
  if (h.python) L.push(`- Python: ${h.python}`);
  if (h.error) L.push(`- Error: ${h.error}`);
  L.push('', '## USB', '');
  L.push(`- Device: ${cell(u.vid)}:${cell(u.pid)} ${cell(u.manufacturer)} ${cell(u.product)}; bcdDevice ${cell(u.bcd_device)}, bcdUSB ${cell(u.bcd_usb)}; serial present: ${yn(u.serial_present)}`);
  for (const c of u.configurations || []) for (const i of c.interfaces || []) {
    const eps = (i.endpoints || []).map((e) => `0x${e.address.toString(16)} ${e.direction} ${e.type} ${e.max_packet}`).join(', ');
    L.push(`- Interface ${i.number}: class ${i.class}/${i.subclass}/${i.protocol}; endpoints: ${eps || 'none'}`);
  }
  const kd = Object.entries(u.kernel_drivers || {}).map(([k, v]) => `${k}: ${v === null ? 'none' : v}`).join(', ');
  L.push(`- Kernel drivers: ${kd || 'not visible from the browser'}`);
  if (u.error) L.push(`- Error: ${u.error}`);
  L.push('', '## Link', '', `- Transport: ${l.transport}; echo ok: ${yn(l.ok)}; kick needed: ${yn(l.kick_needed)}; median ${l.echo_ms ?? '-'} ms; attempts until first success: ${l.echo_attempts}`);
  if (l.error) L.push(`- Error: ${l.error}`);
  L.push('', '| Command | Cmd | Result | ms | Bytes | Error |', '|---|---|---|---|---|---|');
  for (const c of l.commands || []) L.push(`| ${cell(c.name)} | ${cell(c.cmd)} | ${c.ok ? 'ok' : 'FAIL'} | ${c.ms} | ${cell(c.bytes)} | ${cell(c.error)} |`);
  L.push('', '## Self-test', '', '| Check | Result | ms | Detail / error |', '|---|---|---|---|');
  for (const s of st) L.push(`| ${s.name} | ${s.ok === true ? 'PASS' : s.ok === false ? 'FAIL' : 'skipped'} | ${s.ms} | ${cell(s.error || s.detail)} |`);
  L.push('', '## Device', '');
  L.push(`- Identity: ${cell(d.identity && d.identity.kind)} (${cell(d.identity && d.identity.evidence)})`, `- Uptime: ${d.uptime_s ?? '-'} s`,
    `- Boot counter: ${d.boot_count && d.boot_count.ok ? cell(d.boot_count.text.trim()) : '-'}`,
    `- otd: size ${cell(d.otd && d.otd.size)}, md5 ${cell(d.otd && d.otd.md5)}, otd.prev exists: ${yn(d.otd && d.otd.prev_exists)}`);
  const f = d.status && d.status.fields;
  if (f) {
    L.push(`- STATUS (length ${d.status.length}): state ${f.state_text}, timebase ${f.timebase}, sample period ${f.sample_period_ns} ns, records ${f.records_total}, waveforms/s ${f.waveforms_per_s}, dead ${f.dead_permille} permille, FPGA present ${yn(f.fpga_present)}, simulated hw ${yn(f.simulated_hw)}`);
  } else L.push(`- STATUS: ${d.status && d.status.error ? 'error: ' + d.status.error : 'not collected'}`);
  if (d.analog_writer) L.push(`- Analog writer: enabled ${yn(d.analog_writer.enabled)}, fault ${yn(d.analog_writer.fault)}, writes ${d.analog_writer.writes ?? '-'}${d.analog_writer.error ? ', error: ' + d.analog_writer.error : ''}`);
  if (d.log && d.log.info && d.log.info.ok) L.push(`- Measurement log: running ${d.log.info.running}, rows ${d.log.info.rows}, size ${d.log.info.size} B, dropped ${d.log.info.dropped}`);
  L.push('');
  for (const [title, key] of [['Processes', 'processes'], ['/own listing', 'own_listing'], ['/sys.inf', 'sys_inf'], ['settings.cfg', 'settings_cfg'], ['keys.cfg', 'keys_cfg'],
    ['Unknown keys', 'unknown_keys'], ['Kernel log', 'kernel_log'], ['df', 'df'], ['free', 'free'], ['uname', 'uname']]) L.push(details(title, d[key]));
  if (d.log && d.log.tail) L.push(details('Log tail', d.log.tail));
  if (d.param_sav) L.push(details('/param/sav (names and sizes only)', { ok: !d.param_sav.error, error: d.param_sav.error, text: (d.param_sav.files || []).map((x) => `${x.name} ${x.size}`).join('\n') }));
  L.push('## Registers', '', reg.ok ? Object.entries(reg.values).map(([k, v]) => `- ${k} = 0x${v.toString(16).padStart(4, '0')}`).join('\n') : `- not read${reg.error ? ': ' + reg.error : ''}`,
    `- FPGA version known (0x8103): ${yn(reg.fpga_version_known)}`, '');
  L.push('## Variant', '', ...variantLines(r), '');
  const p = r.privacy || {};
  L.push('## Privacy', '', `Redaction applied: ${yn(p.applied)}. Replacements: ${Object.entries(p.redactions || {}).map(([k, v]) => `${k} ${v}`).join(', ')}; dropped lines: ${p.dropped_lines ?? 0}.`,
    `Never included: ${(p.never_included || []).join(', ')}.`, '');
  return L.join('\n');
}

function variantLines(r) {
  const v = r.variant;
  if (!v) return ['not in this report (older tool)'];
  const L = [], m = v.model, f = v.fpga, sy = v.system, ti = v.timing, di = v.display, pa = v.panel, le = v.led_lab, cp = v.compare, c = cp.counts;
  L.push(`Compared with ${cp.reference}: **${c.same} same, ${c.differs} differ, ${c.unknown} unknown**.`, '', '| Property | Ours | This device | Result |', '|---|---|---|---|');
  for (const i of cp.items) L.push(`| ${cell(i.label)} | ${cell(i.ours)} | ${cell(i.theirs)} | ${i.verdict} |`);
  L.push('', `**Model**: ${Object.entries(m.sys_inf).map(([k, x]) => `${k}=${x}`).join(', ')}${m.error ? ' - error: ' + m.error : ''}${m.skipped ? ` (${m.skipped})` : ''}`,
    `EEPROM options: ${Object.entries(m.eeprom_options).map(([k, x]) => `${k}=${x}`).join(', ') || 'not read'}${m.eeprom_unlisted_keys.length ? `; other lines present: ${m.eeprom_unlisted_keys.join(', ')}` : ''}${m.eeprom_withheld ? `; ${m.eeprom_withheld} line(s) withheld` : ''}`, '');
  L.push(`**FPGA**: design ${f.design_version_hex || '-'}; files (size, md5 only): ${Object.entries(f.files).map(([n, x]) => `${n} ${x.size} B ${x.md5}`).join(', ') || 'none'}`, '');
  L.push(`**CPU**: ${Object.entries(sy.cpu).filter(([k]) => k !== 'features').map(([k, x]) => `${k}=${x}`).join(', ') || '-'}; kernel ${sy.kernel_info.release || '-'}; MemTotal ${sy.mem_total_kb || '-'} kB; flash type ${sy.flash_types.join(',') || '-'}`, '');
  L.push(`**Display**: ${di.bits_per_pixel || '-'} bpp, virtual size ${di.virtual_size || '-'}, stride ${di.stride || '-'}, name ${di.name || '-'}`, '');
  L.push(`**Timing**: record ${ti.acquire_median_ms || '-'} ms (median of ${ti.acquire_ms.length}), ${ti.record_rate_hz || '-'} records/s, ${ti.usb_bulk_kib_s || '-'} KiB/s, USB ${ti.usb_speed || '-'}, echo ${ti.echo_ms ?? '-'} ms`, '');
  for (const [title, item] of [['Kernel version', sy.kernel], ['Kernel command line', sy.cmdline], ['cpuinfo', sy.cpuinfo], ['meminfo (head)', sy.meminfo], ['/proc/mtd', sy.mtd],
    ['Flash types', sy.flash_types_item], ['/proc/partitions', sy.partitions], ['/proc/mounts', sy.mounts], ['/proc/modules', sy.modules], ['Framebuffer modes', di.modes]]) L.push(details(title, item));
  if (pa.supplied) {
    L.push(`**Panel** (panel.json): ${Object.entries(pa.data.counts).map(([k, x]) => `${k}=${x}`).join(', ')}; skipped keys: ${pa.data.skipped.join(', ') || 'none'}`,
      `LED lab: ${Object.entries(le.bits).map(([b, n]) => `${b}:${n}`).join(' ') || 'not done'}${le.supplied ? ` (source ${le.source})` : ''}`);
  } else L.push(`**Panel**: ${pa.error || pa.skipped || 'not supplied'}`);
  return L;
}

/** Short ticket text for an issue URL (full text goes into the attached .json). */
export function shortTicket(r, maxChars = 3500) {
  const md = renderMarkdown(r);
  const cut = md.indexOf('<details>');
  let head = cut > 0 ? md.slice(0, cut) : md;
  const tail = '\n\n(The full report is in the attached `.json` file; please drag it into this issue.)\n';
  if (head.length > maxChars) head = head.slice(0, maxChars - 20) + '\n[...cut]\n';
  return head.trimEnd() + tail;
}

/** kind: 'github' | 'gitlab'; repoUrl: https://host/owner/repo (no trailing slash needed). Returns null for an unusable URL. */
export function issueUrl(r, kind, repoUrl, maxChars = 3500) {
  let base;
  try { const u = new URL(repoUrl.trim()); if (u.protocol !== 'https:') return null; base = u.origin + u.pathname.replace(/\/+$/, '').replace(/\.git$/, ''); } catch { return null; }
  const title = `Support report: ${r.link && r.link.ok ? 'link ok' : 'link not working'}, USB ${r.usb ? r.usb.state : '?'}, ${r.host ? r.host.os : '?'}`;
  const body = shortTicket(r, maxChars);
  if (kind === 'gitlab') return `${base}/-/issues/new?issue[title]=${encodeURIComponent(title)}&issue[description]=${encodeURIComponent(body)}`;
  return `${base}/issues/new?title=${encodeURIComponent(title)}&body=${encodeURIComponent(body)}`;
}

export function fileStem(r) {
  return `opentrace-diag-${String(r.created || 'report').replace(/[^0-9TZ]/g, '')}`;
}

/** Browser download of a text file (no network). */
export function downloadText(filename, text, mime = 'application/octet-stream') {
  const url = URL.createObjectURL(new Blob([text], { type: mime }));
  const a = document.createElement('a');
  a.href = url; a.download = filename; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}
