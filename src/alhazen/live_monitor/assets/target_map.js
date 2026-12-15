/* Alhazen — the operator's target map: an eye tracker's calibration or
 * validation targets as large round targets, each where it was on the
 * subject's screen, with what was measured on it. Inlined into the live
 * monitor page (runtime._page_template).
 *
 *   TargetMap.usable(map)                 -> the map, checked, or null
 *   TargetMap.render(host, map, {width})  -> the review: the targets with
 *       their measured offsets, the mean and worst, and a loupe on the one
 *       chosen target (session/eyetracker.py validation_target_map and
 *       calibration_target_map)
 *   TargetMap.progress(targets, place, room) -> SVG markup of a walk in
 *       progress (session/procedure_control.py view()["procedure"]["targets"])
 *
 * Nothing is laid out that the session did not send: a map with no usable
 * positions is refused (usable() is null), and the caller keeps its plain
 * panel. A target with no measured gaze is drawn as missing, never with a
 * gaze. Offsets are drawn enlarged, at one scale for every target and the
 * loupe, and the scale is said. A state is a shape and a word, not a colour.
 */
'use strict';

const TargetMap = (() => {
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const num = (v) => typeof v === 'number' && isFinite(v);
  const pair = (p) => Array.isArray(p) && p.length === 2 && num(p[0]) && num(p[1]);
  const minus = (text) => String(text).replace(/^-/, '\u2212');
  const f = (v) => Number(v.toFixed(2));
  const degrees = (v, places) => (num(v) ? minus(v.toFixed(places === undefined ? 2 : places)) + '\u00b0' : '\u2014');

  const STATES = ['active', 'pending', 'collected', 'shown', 'missing', 'rejected'];
  const WORDS = {
    active: 'on the subject\u2019s screen', pending: 'to come', collected: 'collected',
    shown: 'shown; measured at the end', missing: 'no gaze measured', rejected: 'over the limit',
  };

  /* The chosen eye and target of each kind of map, kept across the panel's
   * redraws (it is redrawn with every state the session publishes). */
  const chosen = {};

  function targetsOf(list) {
    if (!Array.isArray(list) || !list.length) return null;
    const out = [];
    for (let i = 0; i < list.length; i += 1) {
      const t = list[i];
      if (!t || !pair(t.at)) return null;
      const measured = pair(t.offset) && num(t.error_deg);
      let state = STATES.includes(t.state) ? t.state : (measured ? 'collected' : 'missing');
      /* Said to be measured with nothing measured: missing, not a guess. */
      if ((state === 'collected' || state === 'rejected') && !measured && 'error_deg' in t) state = 'missing';
      out.push({
        n: Number.isInteger(t.n) ? t.n : i + 1,
        at: [t.at[0], t.at[1]],
        state: state,
        offset: measured ? [t.offset[0], t.offset[1]] : null,
        error: measured ? t.error_deg : null,
        reason: typeof t.reason === 'string' ? t.reason : '',
      });
    }
    return out;
  }

  function usable(map) {
    if (!map || typeof map !== 'object' || !Array.isArray(map.eyes)) return null;
    const eyes = [];
    for (const eye of map.eyes) {
      const targets = eye && targetsOf(eye.targets);
      if (!targets) return null;
      eyes.push({
        eye: String(eye.eye || ''), label: String(eye.label || 'Gaze'), targets: targets,
        mean: num(eye.mean_deg) ? eye.mean_deg : null,
        worst: num(eye.worst_deg) ? eye.worst_deg : null,
        worstTarget: Number.isInteger(eye.worst_target) ? eye.worst_target : null,
      });
    }
    if (!eyes.length) return null;
    const limits = map.limits && typeof map.limits === 'object' ? map.limits : {};
    return {
      kind: map.kind === 'calibration' ? 'calibration' : 'validation',
      layout: typeof map.layout === 'string' ? map.layout : '',
      fitted: !!map.fitted,
      meanLimit: num(limits.mean_deg) ? limits.mean_deg : null,
      worstLimit: num(limits.worst_deg) ? limits.worst_deg : null,
      eyes: eyes,
    };
  }

  /** Where each target goes in a box `width` wide: one scale for x and y,
   *  y up, the targets' own extent centred, and a radius that keeps
   *  neighbours apart. A single target sits in the middle. */
  function layout(targets, width, maxHeight) {
    const xs = targets.map((t) => t.at[0]);
    const ys = targets.map((t) => t.at[1]);
    const spanX = Math.max(...xs) - Math.min(...xs);
    const spanY = Math.max(...ys) - Math.min(...ys);
    let nearest = Infinity;
    for (let i = 0; i < targets.length; i += 1) {
      for (let j = i + 1; j < targets.length; j += 1) {
        const d = Math.hypot(xs[i] - xs[j], ys[i] - ys[j]);
        if (d > 0 && d < nearest) nearest = d;
      }
    }
    const margin = width < 360 ? 26 : 50;
    const labelRoom = 22;
    let scale = Math.min(
      spanX > 0 ? (width - 2 * margin) / spanX : Infinity,
      spanY > 0 ? (maxHeight - 2 * margin - labelRoom) / spanY : Infinity,
    );
    if (!isFinite(scale)) scale = 1;
    /* Neighbours never touch, and a target's value fits under it. */
    const r = Math.max(8, Math.min(40, margin - 6, isFinite(nearest)
      ? Math.min(nearest * scale * 0.38, (nearest * scale - labelRoom) / 2) : 40));
    const height = Math.max(2 * margin + labelRoom, spanY * scale + 2 * margin + labelRoom);
    const midX = (Math.max(...xs) + Math.min(...xs)) / 2;
    const top = Math.max(...ys);
    return {
      width: width, height: height, r: r,
      place: (at) => [width / 2 + (at[0] - midX) * scale, margin + (top - at[1]) * scale],
    };
  }

  /** The offset one target radius stands for, the same on every target and
   *  the loupe: the smallest of a fixed ladder that holds the largest
   *  measured offset and the worst-target limit. */
  function ringDeg(view) {
    let most = view.worstLimit || 0;
    view.eyes.forEach((eye) => eye.targets.forEach((t) => {
      if (t.offset) most = Math.max(most, Math.hypot(t.offset[0], t.offset[1]), t.error);
    }));
    const ladder = [0.3, 0.6, 1, 1.5, 2, 3, 5, 10, 20, 50];
    return ladder.find((step) => step >= most) || Math.ceil(most / 50) * 50;
  }

  function direction(offset) {
    const [dx, dy] = offset;
    const part = (v, plus, less) => degrees(Math.abs(v), 3) + ' ' + (v >= 0 ? plus : less);
    return part(dx, 'right', 'left') + ' \u00b7 ' + part(dy, 'up', 'down');
  }

  function describe(t) {
    if (t.offset) {
      return 'Target ' + t.n + ': ' + degrees(t.error) + ' off, ' + direction(t.offset).replace(' \u00b7 ', ', ') +
        (t.state === 'rejected' ? ', over the limit' : '');
    }
    return 'Target ' + t.n + ': ' + (WORDS[t.state] || t.state) + (t.reason ? ' (' + t.reason + ')' : '');
  }

  /* One target's mark: the ring is the state (solid, dashed, heavy), the
   * cross is the target itself, and the dot with its line is the gaze. */
  function mark(t, x, y, r, ring) {
    let inner = '<circle class="tm-ring" cx="' + f(x) + '" cy="' + f(y) + '" r="' + f(r) + '"/>';
    if (ring) inner += '<circle class="tm-guide" cx="' + f(x) + '" cy="' + f(y) + '" r="' + f(r * 0.5) + '"/>';
    const arm = Math.min(7, r * 0.45);
    inner += '<path class="tm-cross" d="M' + f(x - arm) + ',' + f(y) + 'H' + f(x + arm) + 'M' + f(x) + ',' + f(y - arm) + 'V' + f(y + arm) + '"/>';
    if (t.offset && ring) {
      const k = r / ring;
      const length = Math.hypot(t.offset[0], t.offset[1]) * k;
      const clip = length > r ? r / length : 1;
      const gx = x + t.offset[0] * k * clip;
      const gy = y - t.offset[1] * k * clip;
      inner += '<path class="tm-offset" d="M' + f(x) + ',' + f(y) + 'L' + f(gx) + ',' + f(gy) + '"/>' +
        '<circle class="tm-gaze" cx="' + f(gx) + '" cy="' + f(gy) + '" r="' + f(Math.max(2.5, r * 0.13)) + '"/>';
    }
    if (t.state === 'missing') {
      const d = r * 0.5;
      inner += '<path class="tm-miss" d="M' + f(x - d) + ',' + f(y - d) + 'L' + f(x + d) + ',' + f(y + d) + 'M' + f(x + d) + ',' + f(y - d) + 'L' + f(x - d) + ',' + f(y + d) + '"/>';
    }
    if (t.state === 'collected' && !ring) {
      inner += '<path class="tm-tick" d="M' + f(x - r * 0.42) + ',' + f(y + r * 0.02) + 'L' + f(x - r * 0.1) + ',' + f(y + r * 0.34) + 'L' + f(x + r * 0.45) + ',' + f(y - r * 0.32) + '"/>';
    }
    return inner;
  }

  /** A walk in progress, as SVG markup for the Trial view's picture: each
   *  target where `place(at)` puts it, `room` px the most a radius may be. */
  function progress(list, place, room) {
    const targets = targetsOf(list);
    if (!targets) return '';
    const spots = targets.map((t) => place(t.at));
    let nearest = Infinity;
    for (let i = 0; i < spots.length; i += 1) {
      for (let j = i + 1; j < spots.length; j += 1) {
        const d = Math.hypot(spots[i][0] - spots[j][0], spots[i][1] - spots[j][1]);
        if (d > 0 && d < nearest) nearest = d;
      }
    }
    const r = Math.max(7, Math.min(room || 30, isFinite(nearest) ? nearest * 0.3 : room || 30));
    return targets.map((t, i) => {
      const [x, y] = spots[i];
      return '<g class="tm-target tm-walk" data-state="' + t.state + '" data-n="' + t.n + '">' +
        '<title>Target ' + t.n + ': ' + esc(WORDS[t.state] || t.state) + '</title>' +
        (t.state === 'active' ? '<circle class="tm-halo" cx="' + f(x) + '" cy="' + f(y) + '" r="' + f(r + 5) + '"/>' : '') +
        mark(t, x, y, r, 0) +
        '<text class="tm-n" x="' + f(x) + '" y="' + f(y + r + 13) + '" text-anchor="middle">' + t.n + '</text></g>';
    }).join('');
  }

  function loupe(view, eye, t, ring) {
    const size = 220;
    const c = size / 2;
    const R = 84;
    let svg = '<svg class="tm-loupe-dial" viewBox="0 0 ' + size + ' ' + size + '" width="' + size + '" height="' + size + '" aria-hidden="true">';
    [1 / 3, 2 / 3, 1].forEach((part) => {
      svg += '<circle class="' + (part === 1 ? 'tm-ring' : 'tm-guide') + '" cx="' + c + '" cy="' + c + '" r="' + f(R * part) + '"/>';
    });
    for (let i = 0; i < 24; i += 1) {
      const a = (i * Math.PI) / 12;
      const long = i % 6 === 0;
      svg += '<path class="tm-tickmark" d="M' + f(c + Math.cos(a) * (R + 5)) + ',' + f(c + Math.sin(a) * (R + 5)) +
        'L' + f(c + Math.cos(a) * (R + (long ? 14 : 10))) + ',' + f(c + Math.sin(a) * (R + (long ? 14 : 10))) + '"/>';
    }
    svg += '<path class="tm-axis" d="M' + (c - R) + ',' + c + 'H' + (c + R) + 'M' + c + ',' + (c - R) + 'V' + (c + R) + '"/>';
    svg += '<text class="tm-scale" x="' + (c + 4) + '" y="' + f(c - R + 12) + '">' + degrees(ring, ring < 1 ? 1 : 0) + '</text>';
    if (t && t.offset) {
      const k = R / ring;
      const length = Math.hypot(t.offset[0], t.offset[1]) * k;
      const clip = length > R ? R / length : 1;
      const gx = c + t.offset[0] * k * clip;
      const gy = c - t.offset[1] * k * clip;
      svg += '<path class="tm-offset" d="M' + c + ',' + c + 'L' + f(gx) + ',' + f(gy) + '"/>' +
        '<circle class="tm-gaze-halo" cx="' + f(gx) + '" cy="' + f(gy) + '" r="10"/><circle class="tm-gaze" cx="' + f(gx) + '" cy="' + f(gy) + '" r="5"/>';
    }
    svg += '</svg>';
    let words;
    if (!t) words = '<p class="tm-loupe-words">Choose a target to see its offset.</p>';
    else if (t.offset) {
      words = '<p class="tm-loupe-words">' + esc(direction(t.offset)) + '</p>' +
        (t.state === 'rejected' && view.worstLimit !== null
          ? '<p class="tm-loupe-flag">Over the worst-target limit of ' + degrees(view.worstLimit) + '</p>' : '');
    } else {
      words = '<p class="tm-loupe-flag">No gaze was measured on this target' + (t.reason ? ': ' + esc(t.reason) : '') + '.</p>';
    }
    return '<div class="tm-loupe" aria-live="polite">' +
      '<p class="tm-loupe-head"><span>' + (t ? 'Target ' + t.n : 'No target chosen') + '</span>' +
      '<b class="tm-num">' + (t && t.offset ? degrees(t.error, 3) : (t ? 'missed' : '')) + '</b></p>' +
      svg + words +
      '<p class="tm-loupe-scale">Outer ring ' + degrees(ring, ring < 1 ? 1 : 0) + ' \u00b7 right and up are the subject\u2019s screen\u2019s</p></div>';
  }

  function render(host, raw, options) {
    const view = usable(raw);
    if (!view) return null;
    const mine = chosen[view.kind] || (chosen[view.kind] = { eye: 0, n: null });
    if (mine.eye >= view.eyes.length) mine.eye = 0;
    const eye = view.eyes[mine.eye];
    /* Until one is chosen, the worst target is the one in the loupe. */
    const picked = eye.targets.find((t) => t.n === mine.n) ||
      eye.targets.find((t) => t.n === eye.worstTarget && t.offset) || null;
    const ring = ringDeg(view);
    /* The loupe stands beside the map where there is room for both. */
    const room = (options && options.width) || 480;
    const beside = room >= 600;
    const width = Math.max(220, Math.min(760, room - (beside ? 283 : 22)));
    const at = layout(eye.targets, width, Math.max(260, width * 0.72));
    const measured = eye.targets.filter((t) => t.offset).length;
    const title = view.kind === 'calibration' ? 'Calibration' : 'Validation';

    let html = '<div class="tm" data-kind="' + view.kind + '" data-loupe="' + (beside ? 'beside' : 'below') + '"><div class="tm-bar"><p class="tm-title"><b>' + title + '</b>';
    if (view.eyes.length === 1) html += '<span>' + esc(eye.label) + '</span>';
    html += '</p>';
    if (view.eyes.length > 1) {
      html += '<div class="tm-eyes" role="group" aria-label="Eye">' + view.eyes.map((one, i) =>
        '<button type="button" class="tm-eye" data-eye="' + i + '" aria-pressed="' + (i === mine.eye) + '">' + esc(one.label) + '</button>').join('') + '</div>';
    }
    html += '<button type="button" class="tm-worst"' + (eye.worstTarget === null ? ' disabled' : '') + '>Find worst</button></div>';

    html += '<div class="tm-body"><div class="tm-field"><p class="tm-field-head"><span>Target positions</span><span>' +
      (view.layout ? esc(view.layout) + (view.kind === 'validation' ? ' points' : '') + ' / ' : '') + measured + ' of ' + eye.targets.length + ' measured</span></p>' +
      '<svg class="tm-map" viewBox="0 0 ' + f(at.width) + ' ' + f(at.height) + '" width="' + f(at.width) + '" height="' + f(at.height) +
      '" role="group" aria-label="' + esc(title + ' targets, ' + eye.label + ', where each was on the screen') + '">';
    eye.targets.forEach((t) => {
      const [x, y] = at.place(t.at);
      html += '<g class="tm-target" role="button" tabindex="0" data-n="' + t.n + '" data-state="' + t.state +
        '" aria-pressed="' + (picked === t) + '" aria-label="' + esc(describe(t)) + '">' +
        '<circle class="tm-hit" cx="' + f(x) + '" cy="' + f(y) + '" r="' + f(at.r + 6) + '"/>' +
        mark(t, x, y, at.r, ring) +
        '<text class="tm-value" x="' + f(x) + '" y="' + f(y + at.r + 15) + '" text-anchor="middle">' +
        (t.offset ? degrees(t.error) : 'missed') + '</text></g>';
    });
    html += '</svg><p class="tm-key"><span><i class="tm-key-cross"></i>Target</span><span><i class="tm-key-gaze"></i>' +
      (view.fitted ? 'Fitted gaze' : 'Mean gaze') + '</span><span><i class="tm-key-miss"></i>Missed</span>' +
      '<span class="tm-key-scale">Offsets enlarged: a target\u2019s ring is ' + degrees(ring, ring < 1 ? 1 : 0) + '</span></p></div>' +
      loupe(view, eye, picked, ring) + '</div>';

    const over = (value, limit) => (value !== null && limit !== null && value > limit ? ' data-over="true"' : '');
    html += '<dl class="tm-totals"><div' + over(eye.mean, view.meanLimit) + '><dt>Mean error</dt><dd class="tm-num">' + degrees(eye.mean, 3) + '</dd>' +
      (view.meanLimit !== null ? '<dd class="tm-limit">limit ' + degrees(view.meanLimit) + '</dd>' : '') + '</div>' +
      '<div' + over(eye.worst, view.worstLimit) + '><dt>Worst target</dt><dd class="tm-num">' + degrees(eye.worst, 3) + '</dd>' +
      (eye.worstTarget !== null ? '<dd class="tm-limit">target ' + eye.worstTarget +
        (view.worstLimit !== null ? ' \u00b7 limit ' + degrees(view.worstLimit) : '') + '</dd>' : '') + '</div>' +
      '<div' + (measured < eye.targets.length ? ' data-over="true"' : '') + '><dt>Missed</dt><dd class="tm-num">' + (eye.targets.length - measured) + '</dd></div></dl></div>';
    host.innerHTML = html;

    const again = (focus) => {
      render(host, raw, options);
      const node = focus && host.querySelector(focus);
      if (node && node.focus) node.focus();
    };
    const choose = (n) => { mine.n = n; again('.tm-target[data-n="' + n + '"]'); };
    host.querySelectorAll('.tm-target').forEach((node) => {
      const n = Number(node.dataset.n);
      node.addEventListener('click', () => choose(n));
      node.addEventListener('keydown', (event) => {
        const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); choose(n); }
        else if (step) {
          event.preventDefault();
          const index = eye.targets.findIndex((t) => t.n === n);
          choose(eye.targets[(index + step + eye.targets.length) % eye.targets.length].n);
        }
      });
    });
    host.querySelectorAll('.tm-eye').forEach((node) => {
      node.addEventListener('click', () => { mine.eye = Number(node.dataset.eye); again('.tm-eye[data-eye="' + mine.eye + '"]'); });
    });
    const worst = host.querySelector('.tm-worst');
    if (worst) worst.addEventListener('click', () => { if (eye.worstTarget !== null) { mine.n = eye.worstTarget; again('.tm-worst'); } });
    return host;
  }

  /** The map button that has the keyboard, as a selector to give it back
   *  with after the page is rebuilt; '' when none has it. */
  function focusKey() {
    const active = typeof document !== 'undefined' ? document.activeElement : null;
    const map = active && active.closest ? active.closest('.tm') : null;
    if (!map || !active.classList) return '';
    const within = '.tm[data-kind="' + map.dataset.kind + '"] ';
    if (active.classList.contains('tm-target')) return within + '.tm-target[data-n="' + active.dataset.n + '"]';
    if (active.classList.contains('tm-eye')) return within + '.tm-eye[data-eye="' + active.dataset.eye + '"]';
    return active.classList.contains('tm-worst') ? within + '.tm-worst' : '';
  }

  function refocus(key) {
    const node = key ? document.querySelector(key) : null;
    if (node && node.focus) node.focus({ preventScroll: true });
  }

  return { usable, render, progress, layout, ringDeg, describe, focusKey, refocus, chosen };
})();

if (typeof window !== 'undefined') window.TargetMap = TargetMap;
