/* Alhazen — the device status view: one small drawing per piece of hardware a
 * session uses, a short state under each, and the one chosen device's name,
 * reading and evidence in the line below. Shared by the live monitor page
 * (inlined, runtime._page_template) and the experiment workspace (served as
 * /device_view.js), so Session setup, Live session and the monitor on
 * its own draw the same thing from the same summary
 * (devices/device_status.py):
 *
 *   DeviceView.render(host, units, {compact, stale, label}) -> host
 *   DeviceView.planned(rigValues, mode, {mouse}) -> units, before a run
 *
 * A state is never colour alone: each has its own mark and its own word. The
 * drawings are decoration (aria-hidden); a unit is a button named by its
 * hardware and its roles' states, and the detail is a live region.
 */
'use strict';

const DeviceView = (() => {
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  /* The drawings: 72 x 52, line work in the ink colour with one soft fill
   * (.dv-body), a darker face (.dv-face) and a single signal detail
   * (.dv-signal). Original line drawings, not photographs or icons from a set. */
  const ART = {
    display:
      '<rect class="dv-body" x="8" y="5" width="56" height="34" rx="2.5"/><rect class="dv-face" x="11.500" y="8.500" width="49" height="27" rx="1"/>'
      + '<path d="M36 19.500v5M33.500 22h5" class="dv-thin dv-on-face"/><path d="M30 39.500l-2 6h16l-2-6"/><path d="M22 46.500h28"/>'
      + '<circle class="dv-signal" cx="58" cy="37.200" r=".9"/>',
    eyelink:
      '<path d="M14 44.500h44"/><path d="M33 44v-7h6v7"/><rect class="dv-body" x="13" y="18" width="46" height="19" rx="3"/>'
      + '<circle class="dv-face" cx="27" cy="27.500" r="7"/><circle cx="27" cy="27.500" r="3.600" class="dv-thin dv-on-face"/><circle class="dv-signal" cx="25.600" cy="26" r="1"/>'
      + '<rect class="dv-face" x="41" y="22.500" width="13" height="10" rx="1.500"/>'
      + '<path class="dv-thin dv-on-face" d="M44 25.500h1M47.500 25.500h1M51 25.500h1M44 29.500h1M47.500 29.500h1M51 29.500h1"/>',
    trackpixx:
      '<path d="M18 44.500h36"/><path d="M28 44v-6M44 44v-6"/><rect class="dv-body" x="6" y="22" width="60" height="16" rx="3"/>'
      + '<circle class="dv-face" cx="19" cy="30" r="5.200"/><circle cx="19" cy="30" r="2.400" class="dv-thin dv-on-face"/>'
      + '<circle class="dv-face" cx="53" cy="30" r="5.200"/><circle cx="53" cy="30" r="2.400" class="dv-thin dv-on-face"/>'
      + '<rect class="dv-face" x="29" y="26" width="14" height="8" rx="1.500"/><path class="dv-thin dv-on-face" d="M32 30h1M35.500 30h1M39 30h1"/><circle class="dv-signal" cx="36" cy="24" r=".9"/>',
    eyetracker:
      '<path class="dv-body" d="M8 27c8-11 18-15 28-15s20 4 28 15c-8 11-18 15-28 15S16 38 8 27z"/><circle class="dv-face" cx="36" cy="27" r="9"/>'
      + '<circle cx="36" cy="27" r="3.800" class="dv-thin dv-on-face"/><circle class="dv-signal" cx="33.500" cy="24.500" r="1.100"/>',
    nidaq:
      '<rect class="dv-body" x="7" y="14" width="58" height="26" rx="2.500"/><rect class="dv-face" x="11" y="18" width="50" height="8" rx="1"/>'
      + '<path class="dv-thin dv-on-face" d="M14.500 20.500v3M19 20.500v3M23.500 20.500v3M28 20.500v3M32.500 20.500v3M37 20.500v3M41.500 20.500v3M46 20.500v3M50.500 20.500v3M55 20.500v3M57.500 20.500v3"/>'
      + '<path class="dv-thin" d="M11 31h22M11 35h14"/><circle class="dv-signal" cx="58" cy="33.500" r="1.200"/><rect x="43" y="30.500" width="9" height="6" rx="1" class="dv-thin"/>'
      + '<path d="M16 40.500v3M56 40.500v3"/>',
    datapixx:
      '<rect class="dv-body" x="5" y="15" width="62" height="24" rx="2"/><path class="dv-thin" d="M5 20.500h62"/>'
      + '<circle class="dv-face" cx="15" cy="30" r="3.600"/><circle class="dv-face" cx="26" cy="30" r="3.600"/><circle class="dv-face" cx="37" cy="30" r="3.600"/>'
      + '<circle cx="15" cy="30" r="1.200" class="dv-thin dv-on-face"/><circle cx="26" cy="30" r="1.200" class="dv-thin dv-on-face"/><circle cx="37" cy="30" r="1.200" class="dv-thin dv-on-face"/>'
      + '<rect class="dv-face" x="46" y="26" width="16" height="8" rx="1"/><path class="dv-thin dv-on-face" d="M49 28.500v3M52 28.500v3M55 28.500v3M58 28.500v3"/>'
      + '<circle class="dv-signal" cx="62" cy="17.800" r=".9"/><path d="M12 39.500v3M60 39.500v3"/>',
    reward:
      '<rect class="dv-body" x="12" y="8" width="20" height="26" rx="2"/><path class="dv-thin" d="M12 14h20M16 19h5M16 23h5M16 27h5"/><path d="M22 4v4M17 4h10"/>'
      + '<path d="M22 34v5c0 4 5 5 12 5h10c4 0 6-2 6-5v-9"/><path class="dv-face" d="M47 20h6l-1 10h-4z"/>'
      + '<path class="dv-signal dv-fill" d="M50 36.500c1.800 2.400 2.600 3.800 2.600 5a2.600 2.600 0 0 1-5.200 0c0-1.200.8-2.600 2.600-5z"/>',
    sync:
      '<rect class="dv-body" x="7" y="12" width="58" height="28" rx="2.500"/><rect class="dv-face" x="11" y="16" width="36" height="20" rx="1"/>'
      + '<path class="dv-signal dv-line" d="M14 31h6V21h5v10h7V21h5v10h7"/><circle cx="56" cy="21" r="2.600" class="dv-thin"/><circle cx="56" cy="31" r="2.600" class="dv-thin"/>',
    spikeglx:
      '<rect class="dv-body" x="9" y="9" width="54" height="34" rx="2.500"/><rect class="dv-face" x="13" y="13" width="30" height="18" rx="1"/>'
      + '<path class="dv-thin dv-on-face" d="M16 18h4l1.500-3 2 9 1.500-6h4M16 26h6l1.500-3 2 6 1.500-3h8"/>'
      + '<path class="dv-thin" d="M48 14v16M52 14v16M56 14v16"/><path class="dv-thin" d="M13 37h30"/><circle class="dv-signal" cx="55" cy="37" r="1.300"/>',
    probe:
      '<rect class="dv-body" x="24" y="4" width="24" height="15" rx="2"/><path class="dv-thin" d="M28 9h16M28 13h10"/><path d="M36 0v4"/>'
      + '<path class="dv-face" d="M33.500 19h5l-1.200 26-1.300 4-1.300-4z"/>'
      + '<path class="dv-thin dv-on-face" d="M35 24h2M35 28h2M35 32h2M35 36h2M35 40h2"/><circle class="dv-signal" cx="44" cy="7.500" r=".9"/>',
  };
  ART.recording = ART.spikeglx; ART.spikes = ART.probe; ART['stand-in'] = ART.sync;

  /* One mark per state, each a different shape. */
  const MARKS = {
    live: '<circle cx="6" cy="6" r="4.200" fill="currentColor" stroke="none"/>',
    unverified: '<circle cx="6" cy="6" r="4.200"/><path d="M6 1.800a4.200 4.200 0 0 1 0 8.400z" fill="currentColor" stroke="none"/>',
    configured: '<circle cx="6" cy="6" r="4.200"/>',
    simulated: '<rect x="2" y="2" width="8" height="8" rx="1" stroke-dasharray="2 1.600"/>',
    fault: '<path d="M6 1.300l5 9H1z" fill="currentColor" stroke="none"/>',
    unused: '<path d="M2.500 6h7"/>',
    ended: '<circle cx="6" cy="6" r="4.200"/><path d="M3.800 3.800l4.400 4.400"/>',
    stale: '<circle cx="6" cy="6" r="4.200" stroke-dasharray="2 1.600"/><path d="M6 3.600V6l1.700 1"/>',
  };
  const mark = (state) => `<svg class="dv-mark" viewBox="0 0 12 12" aria-hidden="true">${MARKS[state] || MARKS.configured}</svg>`;
  const art = (kind) => `<svg class="dv-art" viewBox="0 0 72 52" aria-hidden="true" focusable="false">${ART[kind] || ART.sync}</svg>`;

  const spoken = (unit) => `${unit.name}: ${unit.roles.map((r) => (unit.roles.length > 1 ? `${r.label} ` : '') + String(r.word).toLowerCase()).join(', ')}`;

  function detail(unit, stale) {
    if (!unit) return '<p class="dv-hint">Choose a device for its reading and what is known about it.</p>';
    const rows = unit.roles.map((r) => `<div class="dv-role" data-state="${esc(r.state)}">
      <p class="dv-role-head">${mark(r.state)}<b>${esc(unit.roles.length > 1 ? r.label : unit.name)}</b><span class="dv-word">${esc(r.word)}</span>${r.reading ? `<span class="dv-reading">${esc(r.reading)}</span>` : ''}</p>
      <p class="dv-evidence">${esc(r.evidence)}${r.queried ? ` Asked ${esc(r.queried)}.` : ''}</p>${r.action ? `<p class="dv-action">${esc(r.action)}</p>` : ''}</div>`).join('');
    const head = unit.roles.length > 1 ? `<p class="dv-name">${esc(unit.name)} <span class="dv-shared">one device, ${unit.roles.length} roles</span></p>` : '';
    return `${head}${rows}${stale ? '<p class="dv-action">The session no longer answers: this is what it last reported.</p>' : ''}`;
  }

  /* Draw `units` in `host`. Called again with the same units it changes
   * nothing, so a poll neither moves focus nor closes the chosen device. */
  function render(host, units, opts) {
    const o = opts || {};
    units = Array.isArray(units) ? units.filter((u) => u && Array.isArray(u.roles) && u.roles.length) : [];
    const shown = units.map((u) => (o.stale && ['live', 'unverified'].includes(u.state) ? Object.assign({}, u, { state: 'stale', word: 'Stale' }) : u));
    const key = JSON.stringify([shown, !!o.compact, !!o.stale]);
    if (host.dataset.dvKey === key) return host;
    const chosen = host.dataset.dvChosen || '';
    const focused = host.contains(document.activeElement) && document.activeElement.dataset ? document.activeElement.dataset.dvUnit : '';
    host.dataset.dvKey = key;
    host.classList.add('dv');
    host.classList.toggle('dv-compact', !!o.compact);
    if (!shown.length) { host.innerHTML = ''; host.hidden = true; return host; }
    host.hidden = false;
    host.innerHTML = `<ul class="dv-units" role="list" aria-label="${esc(o.label || 'Devices this session uses')}">${shown.map((u) => `<li><button type="button" class="dv-unit" data-dv-unit="${esc(u.id)}" data-state="${esc(u.state)}" aria-pressed="${u.id === chosen}" aria-label="${esc(spoken(u))}" aria-describedby="${esc(host.id || 'dv')}-detail">${art(u.kind)}<span class="dv-status">${mark(u.state)}<span>${esc(u.word)}</span></span></button></li>`).join('')}</ul><div class="dv-detail" id="${esc(host.id || 'dv')}-detail" role="status" aria-live="polite"></div>`;
    const box = host.querySelector('.dv-detail');
    const byId = (id) => shown.find((u) => u.id === id);
    const show = (id) => { const html = detail(byId(id) || byId(host.dataset.dvChosen || ''), o.stale); if (box.dataset.html !== html) { box.dataset.html = html; box.innerHTML = html; } };
    host.querySelectorAll('.dv-unit').forEach((b) => {
      const id = b.dataset.dvUnit;
      b.addEventListener('mouseenter', () => show(id));
      b.addEventListener('mouseleave', () => show(''));
      b.addEventListener('focus', () => show(id));
      b.addEventListener('blur', () => show(''));
      b.addEventListener('click', () => {
        host.dataset.dvChosen = host.dataset.dvChosen === id ? '' : id;
        host.querySelectorAll('.dv-unit').forEach((x) => x.setAttribute('aria-pressed', String(x.dataset.dvUnit === host.dataset.dvChosen)));
        show(id);
      });
      b.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && host.dataset.dvChosen) { host.dataset.dvChosen = ''; host.querySelectorAll('.dv-unit').forEach((x) => x.setAttribute('aria-pressed', 'false')); show(id); return; }
        if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
        const all = [...host.querySelectorAll('.dv-unit')], next = all[all.indexOf(b) + (e.key === 'ArrowRight' ? 1 : -1)];
        if (next) { e.preventDefault(); next.focus(); }
      });
    });
    if (chosen && !byId(chosen)) host.dataset.dvChosen = '';
    show(focused || '');
    if (focused) { const again = host.querySelector(`.dv-unit[data-dv-unit="${CSS.escape(focused)}"]`); if (again) again.focus({ preventScroll: true }); }
    return host;
  }

  /* Before a run: the devices the rig config names, as the chosen mode would
   * use them. Nothing has been opened, so nothing is shown as connected:
   * "Configured" for a real device, "Simulated" where the mode stands in. */
  const HARDWARE = {
    'eyetracker:eyelink': ['eyelink', 'EyeLink'], 'eyetracker:viewpixx': ['trackpixx', 'TRACKPixx3'],
    'reward:nidaq': ['nidaq', 'NI-DAQ'], 'sync:nidaq': ['nidaq', 'NI-DAQ'], 'reward:datapixx': ['datapixx', 'DATAPixx3'], 'sync:datapixx': ['datapixx', 'DATAPixx3'],
    'recording:spikeglx': ['spikeglx', 'SpikeGLX'], 'spikes:spikeglx': ['probe', 'Neuropixels'], 'spikes:sorted_stream': ['probe', 'Sorted spike stream'],
  };
  const LABELS = { display: 'Display', eyetracker: 'Eye tracker', reward: 'Reward', sync: 'Event lines', recording: 'Recording', spikes: 'Spikes' };
  const STAND_INS = ['simulated', 'mouse_sim', 'scripted'];
  const SHARED = ['nidaq', 'datapixx'];
  const RANK = ['fault', 'unverified', 'configured', 'live', 'simulated', 'unused', 'ended'];
  function planned(values, mode, opts) {
    const o = opts || {}, v = values || {}, dv = v.devices || {}, m = v.monitor || {};
    const units = [], shared = {};
    const add = (device, cfg, reading) => {
      const backend = cfg.backend || (device === 'display' ? 'psychopy' : '');
      const standIn = STAND_INS.includes(backend) || mode === 'simulate' || (device === 'eyetracker' && o.mouse) || (device === 'display' && o.headless && mode === 'simulate');
      const role = { role: device, label: LABELS[device], backend, reading: reading || '' };
      if (device === 'display' && o.problem) Object.assign(role, { state: 'fault', word: 'Wrong size', evidence: o.problem, action: 'Correct the monitor size in the rig settings before running.' });
      else if (standIn) Object.assign(role, { state: 'simulated', word: 'Simulated', evidence: STAND_INS.includes(backend) ? 'The rig config names a stand-in. No hardware is connected for it.' : 'This mode runs a stand-in in its place. No hardware is used.' });
      else Object.assign(role, { state: 'configured', word: 'Configured', evidence: 'From the rig config. Nothing has been opened or checked: the run opens it.' });
      /* A stand-in is named by its role: no hardware is behind it to name. */
      const [kind, name] = (!standIn && HARDWARE[`${device}:${backend}`]) || [device, LABELS[device]];
      let unit = SHARED.includes(kind) ? shared[kind] : null;
      if (!unit) { unit = { id: device, kind, name, roles: [] }; units.push(unit); if (SHARED.includes(kind)) shared[kind] = unit; }
      unit.roles.push(role);
    };
    const has = (...xs) => xs.every((x) => x != null && x !== '');
    add('display', v.display || {}, [has(m.width_px, m.height_px) ? `${m.width_px} × ${m.height_px} px` : '', has(m.refresh_rate_hz) ? `${m.refresh_rate_hz} Hz` : ''].filter(Boolean).join(' · '));
    if (dv.eyetracker) add('eyetracker', dv.eyetracker, o.eyetracker || dv.eyetracker.calibration_type || '');
    if (dv.reward) add('reward', dv.reward, [dv.reward.device, dv.reward.channel].filter(Boolean).join(' · '));
    if (dv.sync && dv.sync.backend !== 'none') add('sync', dv.sync, [dv.sync.device, has(dv.sync.pulse_ms) ? `${dv.sync.pulse_ms} ms pulses` : ''].filter(Boolean).join(' · '));
    if (dv.recording) add('recording', dv.recording, dv.recording.verify && dv.recording.verify !== 'off' ? `verify ${dv.recording.verify}` : 'verify off');
    if (dv.spikes) add('spikes', dv.spikes, '');
    units.forEach((u) => { const lead = u.roles.slice().sort((a, b) => RANK.indexOf(a.state) - RANK.indexOf(b.state))[0]; u.state = lead.state; u.word = lead.word; });
    return units;
  }

  return { render, planned, detail, spoken };
})();
if (typeof window !== 'undefined') window.DeviceView = DeviceView;
