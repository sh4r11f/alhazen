/* Alhazen experiment workspace — Results' Compare: session B set against
 * session A (GET /api/data/compare, cli/workspace_compare.py). The server
 * pairs the two sessions' saved panels by what they measure and their values
 * by condition key; this draws one paired field at a time as two plots on one
 * value scale, with one linked condition and the signed B minus A at it.
 *
 * Nothing here pairs, pools or computes a statistic: a condition one session
 * lacks is drawn on the side that has it and has no difference, and a field
 * that cannot be compared says why in words.
 *
 *   Compare.html(result, {a, b, key}) -> html
 *   Compare.select(root, index)          the linked condition, in place
 *   Compare.pick(key, {field, row})      what the reader chose, kept per pair
 */
'use strict';

const Compare = (() => {
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const MINUS = '\u2212';
  /* What the reader chose: the field's id and the condition's key, not their
   * places in a list, so Swap and another pair of sessions keep the choice
   * where it still exists and drop it where it does not. */
  const chosen = {field: '', row: ''};
  const pick = (what) => Object.assign(chosen, what);

  /* A field's values all print to the same decimals, set by the largest saved
   * value (an interval's reach does not coarsen them), so A, B and the
   * difference read against each other; a true minus. */
  const places10 = (f) => { if (f.places != null) return f.places;
    const top = Math.max(0, ...(f.rows || []).flatMap((r) => [r.a, r.b]).filter(Boolean).map((p) => Math.abs(p.value)));
    return top >= 100 ? 0 : top >= 10 ? 1 : 2; };
  const num = (v, d, signed) => `${v < 0 ? MINUS : signed && v > 0 ? '+' : ''}${Math.abs(v).toFixed(d)}`;
  const unitOf = (f) => (f.unit === 'proportion' || f.unit === 'share' || !f.unit ? '' : f.unit === '°' || f.unit === '%' ? f.unit : ' ' + f.unit);
  const val = (v, f, signed) => (v == null ? '—' : num(v, places10(f), signed) + unitOf(f));
  /* A condition in the saved page's own words: the factor a series stands for
   * with its level ("Direction sign −1"), and the level on the axis with the
   * axis's name and unit ("Coherence 0.2"). A page that saved neither leaves
   * the raw key. Pairing is by key in workspace_compare.py, never by these. */
  const byName = (f) => String(f.by || '').replace(/\s*\([^()]*\)\s*$/, '');
  const level = (f, r) => (r.label && f.by_unit ? `${r.label}${/^[%°]/.test(f.by_unit) ? '' : ' '}${f.by_unit}` : r.label);
  const oneSeries = (f) => new Set(f.rows.map((r) => r.series)).size < 2;
  const seriesName = (f, r) => (!r.series ? '' : f.series_by ? `${f.series_by} ${r.series}` : oneSeries(f) && r.label ? '' : r.series);
  const rowName = (f, r) => [seriesName(f, r), r.label && byName(f) ? `${byName(f)} ${level(f, r)}` : level(f, r)].filter(Boolean).join(', ') || 'Value';

  const STATUS = {paired: '', partial: 'Partly paired', no_overlap: 'No shared condition', only_a: 'Only in A', only_b: 'Only in B', empty: 'No values', incompatible: 'Not comparable'};
  const drawn = (f) => f.rows && f.rows.length > 0;

  function ticks(lo, hi) {
    const span = hi - lo, raw = span / 4, mag = Math.pow(10, Math.floor(Math.log10(raw))), step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) || raw;
    const out = []; for (let t = Math.ceil(lo / step - 1e-9) * step; t <= hi + step * 1e-9; t += step) out.push(Math.abs(t) < step * 1e-9 ? 0 : t);
    return out;
  }

  /* Where each condition stands along x: at its number when every condition
   * of the field is one (a coherence, a contrast), else evenly in the
   * server's order. Both plots use the same places. */
  function places(rows) {
    const xs = [...new Set(rows.map((r) => r.label))], nums = xs.map((x) => (x !== '' && isFinite(Number(x)) ? Number(x) : NaN));
    const numeric = xs.length > 1 && nums.every((n) => !Number.isNaN(n));
    const lo = Math.min(...nums), hi = Math.max(...nums);
    const at = new Map(xs.map((x, i) => [x, numeric ? (nums[i] - lo) / (hi - lo) : xs.length === 1 ? 0.5 : i / (xs.length - 1)]));
    return {at, numeric, xs};
  }

  const W = 420, H = 250, L = 52, R = 18, T = 14, B = 44;
  function plot(field, side, sel) {
    const [lo, hi] = field.scale, pad = (hi - lo) * 0.06, y0 = lo - (lo === 0 ? 0 : pad), y1 = hi + pad;
    const {at, numeric, xs} = places(field.rows), inset = numeric ? 10 : Math.min(60, (W - L - R) / (2 * xs.length));
    const x = (r) => L + inset + at.get(r.label) * (W - L - R - 2 * inset), y = (v) => T + (1 - (v - y0) / (y1 - y0)) * (H - T - B);
    /* Ticks print the decimals their step needs, and no more. */
    const tk = ticks(y0, y1), step = tk.length > 1 ? tk[1] - tk[0] : 1, tickPlaces = [0, 1, 2, 3, 4].find((d) => Math.abs(step * 10 ** d - Math.round(step * 10 ** d)) < 1e-6) ?? 4;
    const grid = tk.map((t) => `<line class="cmp-grid" x1="${L}" x2="${W - R}" y1="${y(t).toFixed(1)}" y2="${y(t).toFixed(1)}"/><text class="cmp-tick" x="${L - 8}" y="${(y(t) + 4).toFixed(1)}" text-anchor="end">${esc(num(t, tickPlaces))}</text>`).join('');
    /* A name too long for its place under the axis is cut there; the linked selector below carries it whole. */
    const every = Math.ceil(xs.length / 8), room = Math.max(3, Math.floor(((W - L - R - 2 * inset) / Math.max(1, xs.length - 1 || 1)) * every / 6.8) - 1);
    const cut = (label) => (numeric || label.length <= room ? label : label.slice(0, room - 1).trimEnd() + '…');
    const xt = xs.map((label, i) => (i % every ? '' : `<text class="cmp-tick" x="${x({label}).toFixed(1)}" y="${H - B + 16}" text-anchor="middle">${esc(cut(label))}</text>`)).join('');
    const base = field.baseline != null && field.baseline >= y0 && field.baseline <= y1 ? `<line class="cmp-base" x1="${L}" x2="${W - R}" y1="${y(field.baseline).toFixed(1)}" y2="${y(field.baseline).toFixed(1)}"/>` : '';
    /* A line joins one series' values only along a numeric axis: between
     * named categories it would draw a trend that is not there. */
    const series = [...new Set(field.rows.map((r) => r.series))];
    const lines = !numeric ? '' : series.map((s) => { const pts = field.rows.filter((r) => r.series === s && r[side]).sort((p, q) => at.get(p.label) - at.get(q.label)); return pts.length < 2 ? '' : `<polyline class="cmp-line" points="${pts.map((r) => `${x(r).toFixed(1)},${y(r[side].value).toFixed(1)}`).join(' ')}"/>`; }).join('');
    const marks = field.rows.map((r, i) => { const p = r[side]; const cx = x(r).toFixed(1);
      const hit = `<rect class="cmp-hit" data-cmp-row="${i}" x="${(x(r) - 14).toFixed(1)}" y="${T}" width="28" height="${H - T - B}"/>`;
      if (!p) return `<g class="cmp-mark none" data-cmp-mark="${i}"${i === sel ? ' data-on' : ''}><line class="cmp-cursor" x1="${cx}" x2="${cx}" y1="${T}" y2="${H - B}"/><text class="cmp-absent" x="${cx}" y="${T + 12}" text-anchor="middle">none</text>${hit}</g>`;
      const whisk = p.low != null && p.high != null ? `<line class="cmp-err" x1="${cx}" x2="${cx}" y1="${y(p.low).toFixed(1)}" y2="${y(p.high).toFixed(1)}"/>` : '';
      return `<g class="cmp-mark" data-cmp-mark="${i}"${i === sel ? ' data-on' : ''}><line class="cmp-cursor" x1="${cx}" x2="${cx}" y1="${T}" y2="${H - B}"/>${whisk}<circle class="cmp-dot" cx="${cx}" cy="${y(p.value).toFixed(1)}" r="4.5"/>${hit}</g>`; }).join('');
    const say = field.rows.map((r) => `${rowName(field, r)}: ${r[side] ? val(r[side].value, field) : 'no value'}`).join('; ');
    return `<svg class="cmp-plot" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(`Session ${side.toUpperCase()}, ${field.measure || field.title}. ${say}`)}">${grid}${base}<line class="cmp-axis" x1="${L}" x2="${W - R}" y1="${H - B}" y2="${H - B}"/>${xt}${lines}${marks}<text class="cmp-xlabel" x="${(L + W - R) / 2}" y="${H - 6}" text-anchor="middle">${esc(field.by)}</text></svg>`;
  }

  const readout = (field, side, row) => { const p = row && row[side]; return p ? `${val(p.value, field)}` : 'no value'; };
  const sub = (field, side, row) => { const p = row && row[side]; if (!p) return row ? 'This session has no value at this condition.' : '';
    return [p.n != null ? `n = ${p.n}` : '', p.low != null && p.high != null ? `${val(p.low, {places: places10(field)})} to ${val(p.high, {places: places10(field)})}${field.error ? ` (${field.error})` : ''}` : ''].filter(Boolean).join(' · '); };
  const diffText = (field, row) => (row && row.diff != null ? val(row.diff, field, true) : 'No difference');
  const diffWhy = (row) => !row ? '' : row.diff != null ? '' : row.status === 'only_a' ? 'Session B has no value here.' : 'Session A has no value here.';

  function fieldHtml(field, names) {
    const rows = field.rows, kept = rows.findIndex((r) => JSON.stringify(r.key) === chosen.row);
    const first = rows.findIndex((r) => r.status === 'paired'), sel = kept >= 0 ? kept : first >= 0 ? first : 0, row = rows[sel];
    const side = (s) => `<div class="cmp-side" data-side="${s}"><div class="cmp-side-head"><b class="cmp-letter">${s.toUpperCase()}</b><span class="cmp-name">${esc(names[s])}</span><span class="cmp-value" data-cmp-value="${s}">${esc(readout(field, s, row))}</span></div>${plot(field, s, sel)}<p class="cmp-sub" data-cmp-sub="${s}">${esc(sub(field, s, row))}</p></div>`;
    const single = rows.length === 1 && !rows[0].label && !rows[0].series;
    const chip = (r, i) => `<label${r.status === 'paired' ? '' : ' class="cmp-lone"'}><input type="radio" name="cmp-row" value="${i}" data-cmp-pick="${i}"${i === sel ? ' checked' : ''} aria-label="${esc(`${rowName(field, r)}${r.status === 'paired' ? '' : r.status === 'only_a' ? ', only in session A' : ', only in session B'}`)}">${esc(level(field, r) || seriesName(field, r) || 'Value')}${r.status === 'paired' ? '' : `<small>${r.status === 'only_a' ? 'A only' : 'B only'}</small>`}</label>`;
    /* One row of chips per series, named once at its head, so a chip is only its level. */
    const groups = [...new Set(rows.map((r) => (r.label ? seriesName(field, r) : '')))];
    const chips = groups.map((g) => `<div class="cmp-seg-row">${g ? `<span class="cmp-seg-name">${esc(g)}</span>` : ''}<div class="seg cmp-seg">${rows.map((r, i) => ((r.label ? seriesName(field, r) : '') === g ? chip(r, i) : '')).join('')}</div></div>`).join('');
    const linked = single ? '' : `<fieldset class="cmp-linked"><legend>Linked ${esc((byName(field) || 'condition').toLowerCase())}</legend><div class="cmp-segs" role="radiogroup">${chips}</div></fieldset>`;
    const data = esc(JSON.stringify({unit: field.unit, error: field.error, places: places10(field), rows: rows.map((r) => ({...r, name: rowName(field, r)}))}));
    return `<div class="cmp-field" data-cmp-field="${data}"><div class="cmp-pair">${side('a')}${side('b')}</div>
      <div class="cmp-foot">${linked}<div class="cmp-diff" role="status" aria-live="polite"><span class="cmp-diff-k">B minus A<span data-cmp-at>${single ? '' : ` at ${esc(rowName(field, row))}`}</span></span><b class="cmp-diff-v" data-cmp-diff>${esc(diffText(field, row))}</b><span class="cmp-diff-why" data-cmp-why>${esc(diffWhy(row))}</span></div></div>
      <p class="small muted">${esc([field.measure, field.error, 'both plots share one value scale', 'B minus A is a difference of the two saved values, not a test'].filter(Boolean).join(' · '))}</p></div>`;
  }

  /* The whole comparison for one answer of the server. `names`: {a, b}, the
   * two sessions as the selectors name them. */
  function html(result, names) {
    if (!result) return '<p class="muted" role="status">Reading the two sessions…</p>';
    if (result.error) return `<p class="cmp-note" role="alert">${esc(result.error)}</p>`;
    if (result.status !== 'ok') return `<p class="cmp-note" role="status">${esc(result.reason)}</p>`;
    const fields = result.fields || [], usable = fields.filter(drawn);
    /* What is not compared, and why: a field one session lacks or that
     * differs in unit, and the panels with no condition to pair on. */
    const lines = fields.filter((f) => !drawn(f)).map((f) => `<li><b>${esc(f.title)}</b> <span class="tag">${STATUS[f.status] || esc(f.status)}</span> ${esc(f.reason)}</li>`);
    const outA = (result.a || {}).left_out || [], outB = (result.b || {}).left_out || [], same = JSON.stringify(outA) === JSON.stringify(outB);
    const out = (who, titles) => (titles.length ? `<li><b>${who}</b> ${esc(titles.join(', '))}: drawn over that session’s own trials, with no condition to pair on. See each session’s Results.</li>` : '');
    lines.push(out(same ? 'Both sessions' : 'Session A', outA)); if (!same) lines.push(out('Session B', outB));
    const notes = lines.filter(Boolean);
    const fold = notes.length ? `<details class="fold cmp-left"><summary>Not compared (${notes.length})</summary><ul class="cmp-list">${notes.join('')}</ul></details>` : '';
    if (!usable.length) return `<p class="cmp-note" role="status">These two sessions have no saved panel with values in both to set against each other.</p>${fold}`;
    const field = usable.find((f) => f.id === chosen.field) || usable[0];
    const chooser = usable.length < 2 ? `<span class="cmp-only">${esc(field.title)}</span>` : usable.length <= 4
      ? `<div class="seg cmp-fields" role="radiogroup" aria-label="Compared panel">${usable.map((f) => `<label><input type="radio" name="cmp-field" value="${esc(f.id)}" data-cmp-choose${f === field ? ' checked' : ''}>${esc(f.title)}</label>`).join('')}</div>`
      : `<label class="cmp-choose"><span class="small muted">Panel</span><select name="cmp-field" data-cmp-choose aria-label="Compared panel">${usable.map((f) => `<option value="${esc(f.id)}"${f === field ? ' selected' : ''}>${esc(f.title)}${f.status === 'paired' ? '' : ` (${STATUS[f.status].toLowerCase()})`}</option>`).join('')}</select></label>`;
    const warn = field.reason ? `<p class="cmp-note" role="status">${esc(field.reason)}</p>` : '';
    const retitled = field.title_b ? `<p class="small muted">Session B titles this panel “${esc(field.title_b)}”; it measures the same thing.</p>` : '';
    return `<div class="cmp-bar">${chooser}</div>${warn}${fieldHtml(field, names)}${retitled}${fold}`;
  }

  /* The linked condition, moved in place: both plots' cursors, both values,
   * the difference and the selector. No request, no redraw of the page. */
  function select(root, index) {
    const host = root && root.querySelector ? root.querySelector('[data-cmp-field]') : null; if (!host) return;
    const field = JSON.parse(host.dataset.cmpField), row = field.rows[index]; if (!row) return;
    chosen.row = JSON.stringify(row.key);
    host.querySelectorAll('[data-cmp-mark]').forEach((g) => { if (Number(g.dataset.cmpMark) === index) g.setAttribute('data-on', ''); else g.removeAttribute('data-on'); });
    host.querySelectorAll('[data-cmp-pick]').forEach((i) => { i.checked = Number(i.dataset.cmpPick) === index; });
    for (const s of ['a', 'b']) {
      host.querySelector(`[data-cmp-value="${s}"]`).textContent = readout(field, s, row);
      host.querySelector(`[data-cmp-sub="${s}"]`).textContent = sub(field, s, row);
    }
    const at = host.querySelector('[data-cmp-at]'); if (at && at.textContent) at.textContent = ` at ${row.name}`;
    host.querySelector('[data-cmp-diff]').textContent = diffText(field, row);
    host.querySelector('[data-cmp-why]').textContent = diffWhy(row);
  }

  return {html, select, pick, chosen};
})();

if (typeof window !== 'undefined') window.Compare = Compare;
if (typeof module !== 'undefined') module.exports = Compare;
