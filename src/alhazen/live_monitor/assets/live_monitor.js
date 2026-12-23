/* Alhazen live monitor — the renderer.
 *
 * This file draws; it does not analyse. Every count, bin edge, mean, error
 * bar and running proportion arrives precomputed in `panel.data` from
 * alhazen/live_monitor/panels.py, which is where those statistics are tested.
 * What lives here is the part that has to be here: scales, axes, marks,
 * hover, and the table view that makes every plotted value readable as text.
 *
 * Drawing conventions, applied by every chart below:
 *   - 1 SVG unit = 1 CSS pixel (width/height attributes, no viewBox), so an
 *     11px label is 11px in a narrow panel and in a wide one.
 *   - spines and outward tick marks, no gridlines: a printed figure's
 *     conventions, so the ink in a plot is the data.
 *   - 2px lines, markers of at least r=4 carrying a 2px ring in the surface
 *     colour, bars capped at 24px thick with a 2px gap between neighbours.
 *   - labels wear text tokens, never a series colour; identity comes from the
 *     coloured mark beside the text.
 *   - values are direct-labelled selectively (endpoints and extremes) and are
 *     always reachable in full from the hover readout and the table view.
 */

'use strict';

const SVG = 'http://www.w3.org/2000/svg';

/* Plot geometry. `bottom` has room for a tick row and an axis title; the card
 * grows to contain it rather than clipping it into a nested scrollbar. */
const PAD = { top: 16, right: 22, bottom: 52, left: 52 };

/* Framed: the experiment workspace (`alhazen dashboard`) shows this page in an
 * iframe on its Live session page and asks for it with `?framed=1`. The page
 * then leaves its header and its Panels list to the workspace (which draws the
 * list as a bar that stays in view), lays itself out compactly so the trial
 * view, the eye camera and the first plots share one screen, never scrolls on
 * its own, and tells the workspace its height (see "Framed" at the end).
 * Opened on its own, with or without the parameter, nothing changes. */
/* What this page was asked for with. A frame filled with the page itself (the
 * workspace shown from Mana, workspace_boot.js "ALHAZEN_HOST") has no address;
 * whoever filled it hands the query over before this script. */
const HANDED_QUERY = typeof window !== 'undefined' && typeof window.ALHAZEN_QUERY === 'string'
  ? window.ALHAZEN_QUERY : null;
const pageQuery = () => new URLSearchParams(HANDED_QUERY === null ? location.search : HANDED_QUERY);
const FRAMED = (() => {
  try {
    return typeof STATIC_STATE !== 'undefined'
      && pageQuery().get('framed') === '1'
      && !!window.parent && window.parent !== window;
  } catch (e) { return false; }
})();
if (FRAMED) document.documentElement.dataset.framed = 'true';
/* Framed with a snapshot (a run that has ended, see cli/monitor_proxy.py
 * saved_page): the same layout, without the keys a session no longer reads. */
if (FRAMED && STATIC_STATE !== null) document.documentElement.dataset.saved = 'true';
/* Set when the workspace says it is taking the frame away (the session is
 * ending): what the cut requests then throw is not a failure to report. */
let pageLeaving = false;
/* Where the session's monitor server is asked. '' when the session serves
 * this page itself; the workspace's path for the run when the workspace
 * serves it and passes the requests on (cli/monitor_proxy.py). */
const API = typeof API_BASE === 'string' ? API_BASE : '';
/* The workspace answers "gone" once the run has ended or its monitor no
 * longer answers: the page then stops asking, and nothing fails. */
let monitorGone = false;
async function api(path, options) {
  if (monitorGone) throw new Error('the session has ended');
  const response = await fetch(API + path, options);
  if (response.headers && response.headers.get('X-Alhazen-Monitor') === 'gone') {
    monitorGone = true;
    pageLeaving = true;
    if (FRAMED) tellFrame();
    throw new Error('the session has ended');
  }
  return response;
}

/* The on-page plot takes the room left by the card's labels and actions.
 * An export has no card, so its geometry follows its journal column width. */
function plotHeight(width, host) {
  if (!exportMode && host && host.clientHeight > PAD.top + PAD.bottom) {
    return host.clientHeight - PAD.top - PAD.bottom;
  }
  if (FRAMED) return Math.max(110, Math.min(240, Math.round(width * 0.42)));
  return Math.max(210, Math.min(340, Math.round(width * 0.5)));
}

/* Spatial plots are square by nature — both axes carry the same quantity —
 * but they take the same box as everything else and centre inside it: a card
 * taller than its neighbour costs more than a little air does. */
const squarePlotHeight = plotHeight;

/* True only while a panel is being redrawn for figure export. The charts that
 * pad themselves out to the height every live monitor panel shares read it, so
 * an exported figure is cropped to its content instead. */
let exportMode = false;

/** The height of the whole drawing, ticks and axis title included. Every
 *  chart uses it, including the ones with no axis to label, so two panels
 *  side by side end on the same line rather than nearly so. */
function chartHeight(width, host) {
  return PAD.top + plotHeight(width, host) + PAD.bottom;
}

const SANS = '"Helvetica Neue", Helvetica, Arial, "Liberation Sans", system-ui, sans-serif';
const TICK_FONT = '11px ' + SANS;
const LABEL_FONT = '12px ' + SANS;

/* ------------------------------------------------------------------ */
/* Small helpers                                                       */
/* ------------------------------------------------------------------ */

const byId = (id) => document.getElementById(id);

/** Create an SVG element and set attributes in one call. */
function svgEl(name, attrs, parent) {
  const node = document.createElementNS(SVG, name);
  for (const key in attrs) {
    if (attrs[key] !== null && attrs[key] !== undefined) node.setAttribute(key, attrs[key]);
  }
  if (parent) parent.appendChild(node);
  return node;
}

/** Create an HTML element; `text` is inserted as text, never as markup —
 *  outcome names and response keys are experiment-authored strings. */
function htmlEl(name, className, text, parent) {
  const node = document.createElement(name);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  if (parent) parent.appendChild(node);
  return node;
}

/** A CSS custom property reference, so marks follow the theme with no
 *  re-render when the reader flips it. */
const slotColor = (slot) => 'var(--series-' + (((slot || 1) - 1) % 3 + 1) + ')';

/** One hue, light to dark, for condition levels that have an order — 0.05
 *  really is less than 0.4, and the reader should see that in the colour. */
const rampColor = (step) => 'var(--ramp-' + (Math.min(4, Math.max(0, step || 0)) + 1) + ')';

/**
 * The colour of one drawn series. `ramp` means an ordered level, `slot` an
 * unordered one, and `muted` the folded tail — grey, because "several levels
 * at once" is not a level and must not look like one.
 */
function seriesColor(series) {
  if (series.muted) return 'var(--muted)';
  return series.ramp === undefined ? slotColor(series.slot) : rampColor(series.ramp);
}

/** As many decimals as a number deserves — the same rule, and the same
 *  characters, as the Python side's format_number (live monitor/panels.py),
 *  which writes the KPI strip, so the two never disagree on screen. Python's
 *  own formatting is followed exactly: `,` between thousands whatever the
 *  browser's locale, 3 significant digits written the way Python's `.3g`
 *  writes them (0.5, not 0.500; 1.23e-05 below 0.0001), and a value exactly
 *  halfway between two roundings goes to the even one (2.125 -> 2.12), where
 *  toFixed and toPrecision would round it up. The only difference is the
 *  sign: minus() sets it as U+2212, as the Python side's presentation pass
 *  does to format_number's text before it reaches the page. */
function fmt(value) {
  if (!isFinite(value)) return '—';
  const magnitude = Math.abs(value);
  let text;
  if (magnitude >= 1000) text = groupThousands(fixedHalfEven(value, 0));
  else if (magnitude >= 100) text = fixedHalfEven(value, 0);
  else if (magnitude >= 10) text = fixedHalfEven(value, 1);
  else if (magnitude >= 1) text = fixedHalfEven(value, 2);
  else if (magnitude === 0) text = '0';
  else text = significantHalfEven(value, 3);
  return minus(text);
}

/** Whether `magnitude` (>= 0) lies exactly halfway between two numbers with
 *  `decimals` decimals — the one case where JavaScript's rounding (the larger
 *  magnitude) and Python's (the even last digit) disagree.
 *
 *  A number is such a tie when magnitude * 10^decimals is an odd multiple of
 *  1/2. A double is a fraction with a power of two below it, so that holds
 *  exactly when magnitude * 2^(decimals + 1) is an odd integer. Multiplying by
 *  a power of two is exact in floating point, where multiplying by 10^decimals
 *  would not be, so the test below has no rounding error of its own. */
function isRoundingTie(magnitude, decimals) {
  const scaled = magnitude * Math.pow(2, decimals + 1);
  return Number.isInteger(scaled) && scaled % 2 === 1;
}

/** `digits` (a string of decimal digits) less one unit in its last place,
 *  kept at the same length: '101' -> '100'. Done on a BigInt so no digit is
 *  lost however long the string is. */
function decrementDigits(digits) {
  return String(BigInt(digits) - 1n).padStart(digits.length, '0');
}

/** `value` with `decimals` decimals, as Python's f'{value:.{decimals}f}'
 *  writes it: ties to the even last digit. */
function fixedHalfEven(value, decimals) {
  const sign = value < 0 ? '-' : '';
  const magnitude = Math.abs(value);
  /* A whole number needs no rounding, and from 1e21 up toFixed switches to
   * exponent notation ('1e+21') where Python still writes every digit.
   * BigInt writes a whole double's exact digits. */
  if (Number.isInteger(magnitude)) {
    return sign + BigInt(magnitude).toString() + (decimals ? '.' + '0'.repeat(decimals) : '');
  }
  /* toFixed rounds correctly from the double's exact value, and on a tie
   * takes the larger magnitude. When that left an odd last digit, the even
   * neighbour is one unit below. */
  let text = magnitude.toFixed(decimals);
  if (isRoundingTie(magnitude, decimals) && Number(text[text.length - 1]) % 2 === 1) {
    const point = text.indexOf('.');
    const digits = decrementDigits(text.replace('.', ''));
    text = point < 0 ? digits : digits.slice(0, point) + '.' + digits.slice(point);
  }
  return sign + text;
}

/** `value` (non-zero, finite) to `precision` significant digits, as Python's
 *  f'{value:.{precision}g}' writes it: ties to the even last digit, trailing
 *  zeros dropped, and exponent notation ('1.23e-05', at least two exponent
 *  digits) when the rounded exponent is below -4 or at least `precision`. */
function significantHalfEven(value, precision) {
  const sign = value < 0 ? '-' : '';
  const magnitude = Math.abs(value);
  /* toExponential gives the rounded digits and the exponent after rounding
   * (0.9995 -> '1.00e+0'), which is the exponent Python's rule looks at. */
  const [mantissa, exponentText] = magnitude.toExponential(precision - 1).split('e');
  const exponent = Number(exponentText);
  let digits = mantissa.replace('.', '');
  /* The last kept digit is worth 10^(exponent - precision + 1), i.e. it is
   * decimal number (precision - 1 - exponent). A tie rounded up to an odd
   * digit goes back down to the even one. When rounding carried into a new
   * leading digit ('1.00'), the last digit is 0 and this never fires. */
  if (isRoundingTie(magnitude, precision - 1 - exponent) &&
      Number(digits[digits.length - 1]) % 2 === 1) {
    digits = decrementDigits(digits);
  }
  /* Trailing zeros after the point go, then a point left with nothing after
   * it: '0.500' -> '0.5', '1.00' -> '1'. A number with no point keeps its
   * zeros, which are not decimals. */
  const dropZeros = (text) =>
    (text.includes('.') ? text.replace(/0+$/, '').replace(/\.$/, '') : text);
  if (exponent < -4 || exponent >= precision) {
    const shortMantissa = dropZeros(digits[0] + '.' + digits.slice(1));
    const exponentDigits = String(Math.abs(exponent)).padStart(2, '0');
    return sign + shortMantissa + 'e' + (exponent < 0 ? '-' : '+') + exponentDigits;
  }
  const fixed = exponent < 0
    ? '0.' + '0'.repeat(-exponent - 1) + digits
    : digits.slice(0, exponent + 1) + '.' + digits.slice(exponent + 1);
  return sign + dropZeros(fixed);
}

/** A whole number's text with a comma between each group of three digits,
 *  as Python's ',' format writes it: '-1234567' -> '-1,234,567'. */
function groupThousands(text) {
  return text.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

/** A true minus sign. A hyphen in front of a number is a typesetting error in
 *  a figure, and the two glyphs are not even the same width. */
function minus(text) {
  return String(text).replace(/^-(?=\d)/, '\u2212');
}

/** What the reader sees for a data value: its display form when the session
 *  sent one, the record's own value otherwise, so a live monitor saved before
 *  display forms existed still draws. The raw values stay in the payload for
 *  code that maps a panel back to its trials. */
function shown(object, key) {
  if (!object) return '';
  const display = object['display_' + key];
  return display !== undefined && display !== null && display !== '' ? display : object[key];
}

/** A title's first letter in capitals and nothing else changed, so a task's
 *  own wording ("P(occluder) by alignment") is kept as written. */
function sentenceStart(text) {
  const value = String(text || '');
  return value ? value[0].toUpperCase() + value.slice(1) : value;
}

/* Text width without laying anything out: bar charts need to know how wide a
 * label column must be *before* they can choose the plot width. */
const measurer = document.createElement('canvas').getContext('2d');
function textWidth(text, font) {
  measurer.font = font || TICK_FONT;
  return measurer.measureText(String(text)).width;
}

/**
 * Shorten a label until it fits, with an ellipsis. A category name wider than
 * its column would otherwise be cropped by the SVG's own edge, which eats the
 * first or last characters and is worse than saying nothing. The full name
 * stays in the hover readout and the table view.
 */
function ellipsize(text, maxWidth, font) {
  const full = String(text);
  if (textWidth(full, font) <= maxWidth) return full;
  let cut = full.length;
  while (cut > 1 && textWidth(full.slice(0, cut) + '…', font) > maxWidth) cut -= 1;
  return full.slice(0, cut) + '…';
}

/**
 * Tick values a human reads: multiples of 1, 2, 2.5 or 5 times a power of ten
 * covering [lo, hi]. `integer` forces a whole-number step, which is what a
 * trial axis needs — there is no trial 7.5. On such an axis a step below 1
 * becomes 1, and a step of 2.5 becomes 5: the next step on the ladder, as the
 * ladder itself would choose (the smallest nice step at least the raw one,
 * so never more ticks than asked for). Rounding 2.5 to 3 instead gave
 * 0, 3, 6, 9 on a 0–10 axis — not a step anyone counts in, and one that
 * pushed niceDomain's end out to 12.
 */
function niceTicks(lo, hi, target, integer) {
  if (!(hi > lo)) return [lo];
  const raw = (hi - lo) / Math.max(1, target);
  const magnitude = Math.pow(10, Math.floor(Math.log10(raw)));
  const normalised = raw / magnitude;
  let step = (normalised <= 1 ? 1 : normalised <= 2 ? 2 : normalised <= 2.5 ? 2.5 : normalised <= 5 ? 5 : 10) * magnitude;
  /* Only 2.5 itself is not whole among the ladder's steps of 1 and up (25,
   * 250, … are); Math.round only tidies floating-point dust from the others. */
  if (integer) step = step <= 1 ? 1 : step === 2.5 ? 5 : Math.round(step);
  const ticks = [];
  const first = Math.ceil(lo / step - 1e-9) * step;
  for (let value = first; value <= hi + step * 1e-9; value += step) {
    ticks.push(Math.abs(value) < step * 1e-9 ? 0 : Number(value.toFixed(10)));
  }
  return ticks;
}

/**
 * A domain that starts and ends on a tick, with the ticks that cover it.
 *
 * A journal figure's axis runs from one labelled value to another. An axis
 * that stops at an unlabelled 1.08 leaves a stub of line past its last tick
 * and the reader guessing what the stub is worth. The step is chosen from the
 * data's own range, then each end is pushed outward to the nearest multiple
 * of it; zero is a multiple of every step, so a baseline at zero stays there.
 */
function niceDomain(lo, hi, target, integer) {
  if (!(hi > lo)) { lo -= 0.5; hi += 0.5; }
  const inner = niceTicks(lo, hi, target, integer);
  const step = inner.length > 1 ? inner[1] - inner[0] : hi - lo;
  /* The 1e-9 keeps an end that already sits on a tick from being pushed a
   * whole step further by floating-point dust. */
  const start = Math.floor(lo / step + 1e-9) * step;
  const end = Math.ceil(hi / step - 1e-9) * step;
  const ticks = [];
  for (let value = start; value <= end + step * 1e-9; value += step) {
    ticks.push(Math.abs(value) < step * 1e-9 ? 0 : Number(value.toFixed(10)));
  }
  return { lo: ticks[0], hi: ticks[ticks.length - 1], ticks: ticks };
}

/** The unit an axis title ends with: "Saccade latency (ms)" -> "ms". Only a
 *  short symbol counts, so a title like "Occluder landing (proportion)" does
 *  not get "proportion" stapled onto its numbers. */
function unitOf(label) {
  const match = /\(([^()]+)\)\s*$/.exec(String(label || ''));
  return match && match[1].length <= 5 ? match[1] : '';
}

/** A number with its unit, as print sets it: "199 ms", but "0.78°" and "12%"
 *  with no space, because those symbols sit against their number. */
function withUnit(text, unit) {
  if (!unit) return text;
  return unit === '°' || unit === '%' ? text + unit : text + ' ' + unit;
}

/**
 * How many decimals it takes to write `step` exactly. Deriving this from
 * log10 is off by one on the quarter steps a 0–1 axis is full of: it renders
 * 0.25 as "0.3", so an axis reads 0.0 / 0.3 / 0.5 / 0.8 / 1.0.
 */
function decimalsFor(step) {
  const magnitude = Math.abs(step);
  if (!isFinite(magnitude) || magnitude === 0) return 0;
  for (let places = 0; places <= 6; places += 1) {
    if (Math.abs(Number(magnitude.toFixed(places)) - magnitude) < magnitude * 1e-9) return places;
  }
  return 6;
}

/** Tick text with the decimals the step implies — never 0.30000000000000004. */
function tickText(value, ticks) {
  const step = ticks.length > 1 ? Math.abs(ticks[1] - ticks[0]) : Math.abs(value) || 1;
  if (Math.abs(value) >= 10000) return minus(value.toLocaleString(undefined, { maximumFractionDigits: 0 }));
  return minus(value.toFixed(decimalsFor(step)));
}

/* ------------------------------------------------------------------ */
/* Shared chart chrome                                                 */
/* ------------------------------------------------------------------ */

/**
 * Draw the frame every rectangular chart shares: horizontal gridlines at the
 * y ticks, a baseline, tick labels, and the two axis titles. Returns nothing;
 * the caller already holds the scales.
 */
function drawFrame(svg, box, opts) {
  const { x0, x1, y0, y1 } = box;
  /* Two spines and outward tick marks — the reading conventions of a printed
   * figure. No gridlines: they are a screen habit that fills a plot with ink
   * that is not data, and every value one would have carried is on a tick, on
   * a direct label, in the hover readout and in the table view. */
  (opts.yTicks || []).forEach((value) => {
    const y = opts.yScale(value);
    svgEl('line', { x1: x0 - 5, x2: x0, y1: y, y2: y, class: 'tick-mark' }, svg);
    svgEl('text', {
      x: x0 - 10, y: y + 4, class: 'tick-text', 'text-anchor': 'end',
    }, svg).textContent = tickText(value, opts.yTicks);
  });
  (opts.xTicks || []).forEach((value) => {
    const x = opts.xScale(value);
    svgEl('line', { x1: x, x2: x, y1: y1, y2: y1 + 5, class: 'tick-mark' }, svg);
    svgEl('text', {
      x: x, y: y1 + 19, class: 'tick-text', 'text-anchor': 'middle',
    }, svg).textContent = tickText(value, opts.xTicks);
  });
  /* Each spine runs between its outermost ticks rather than the whole
   * plotting box, so an axis always ends on a labelled value. An axis with
   * fewer than two ticks (a grouped panel's category axis) keeps the box's
   * full length, since there is no labelled extent to trim it to. */
  const yTickPx = (opts.yTicks || []).map(opts.yScale);
  const xTickPx = (opts.xTicks || []).map(opts.xScale);
  const ySpan = yTickPx.length > 1 ? [Math.min(...yTickPx), Math.max(...yTickPx)] : [y0, y1];
  const xSpan = xTickPx.length > 1 ? [Math.min(...xTickPx), Math.max(...xTickPx)] : [x0, x1];
  svgEl('line', { x1: x0, x2: x0, y1: ySpan[0], y2: ySpan[1], class: 'spine' }, svg);
  svgEl('line', { x1: xSpan[0], x2: xSpan[1], y1: y1, y2: y1, class: 'spine' }, svg);
  if (opts.xLabel) {
    const label = svgEl('text', {
      x: (x0 + x1) / 2, y: y1 + 40, class: 'axis-text', 'text-anchor': 'middle',
    }, svg);
    fitAxisLabel(label, opts.xLabel, x1 - x0);
  }
  if (opts.yLabel) {
    const y = (y0 + y1) / 2;
    const label = svgEl('text', {
      x: 13, y: y, class: 'axis-text', 'text-anchor': 'middle',
      transform: 'rotate(-90 13 ' + y + ')',
    }, svg);
    fitAxisLabel(label, opts.yLabel, y1 - y0 + PAD.top * 2 - 4);
  }
}

function fitAxisLabel(label, text, available) {
  label.textContent = text;
  if (available > 0 && textWidth(text, LABEL_FONT) > available) {
    label.setAttribute('textLength', available);
    label.setAttribute('lengthAdjust', 'spacingAndGlyphs');
  }
}

/** A marker that stays legible wherever it lands: the ring is surface-coloured
 *  so overlapping points separate without a stroke drawn around the data. */
function marker(svg, x, y, color, radius) {
  svgEl('circle', {
    cx: x, cy: y, r: (radius || 4) + 1,
    style: 'fill:var(--surface)',
  }, svg);
  svgEl('circle', { cx: x, cy: y, r: radius || 4, style: 'fill:' + color }, svg);
}

/**
 * A text node that stays readable wherever it lands. `paint-order: stroke`
 * draws a surface-coloured halo behind the glyphs, which is what keeps a ring
 * label legible inside a dense cloud of points — the alternative is a label
 * placed where there happens to be no data today.
 */
function haloText(svg, x, y, text, anchor) {
  const node = svgEl('text', {
    x: x, y: y, class: 'tick-text', 'text-anchor': anchor || 'middle',
    style: 'paint-order:stroke;stroke:var(--surface);stroke-width:3;stroke-linejoin:round',
  }, svg);
  node.textContent = text;
  return node;
}

/** Left margin wide enough for the widest y tick label plus its axis title. */
function leftPad(ticks) {
  let widest = 0;
  ticks.forEach((value) => { widest = Math.max(widest, textWidth(tickText(value, ticks))); });
  return Math.max(PAD.left, widest + 34);
}

/* ------------------------------------------------------------------ */
/* Hover readout                                                       */
/* ------------------------------------------------------------------ */

/** One tooltip per panel, created on demand and reused. */
function tipFor(host) {
  let tip = host.querySelector('.tip');
  if (!tip) tip = htmlEl('div', 'tip', null, host);
  return tip;
}

/**
 * Show a readout. `rows` is [{name, value, color}] — value first and bold,
 * because the reader already knows which series they are pointing at.
 */
function showTip(host, x, y, head, rows) {
  const tip = tipFor(host);
  tip.replaceChildren();
  if (head) htmlEl('div', 'tip-head', head, tip);
  rows.forEach((row) => {
    const line = htmlEl('div', 'tip-row', null, tip);
    if (row.color) htmlEl('i', 'tip-key', null, line).style.background = row.color;
    htmlEl('span', 'tip-val', row.value, line);
    if (row.name) htmlEl('span', 'tip-name', row.name, line);
  });
  tip.dataset.open = '1';
  /* Flip the tooltip to the other side of the pointer near the right edge, so
   * it is never clipped by the card. */
  const width = tip.offsetWidth || 120;
  const left = x + 14 + width > host.clientWidth ? x - width - 14 : x + 14;
  tip.style.left = Math.max(0, left) + 'px';
  tip.style.top = Math.max(0, y - 12) + 'px';
}

function hideTip(host) {
  const tip = host.querySelector('.tip');
  if (tip) tip.dataset.open = '0';
}

/* ------------------------------------------------------------------ */
/* Legend                                                              */
/* ------------------------------------------------------------------ */

/* Legend entries drawn even when they are the only one: a definition (what
 * an error bar means) or a warning (cells past an end of a heatmap's colour
 * range), which no panel title says for them. */
const ALWAYS_SHOWN = new Set(['whisker', 'below', 'above']);

/** Whether a legend of these entries is drawn at all: two or more, or any
 *  that must always be shown. The page and an exported figure ask the same. */
function legendDrawn(entries) {
  return entries.length >= 2 || entries.some((entry) => ALWAYS_SHOWN.has(entry.shape));
}

/** A legend whenever two or more things are drawn — identity is never left to
 *  colour-matching alone. One series needs none: the title already names it. */
function drawLegend(parent, entries, title) {
  /* Kept on the host too, so a figure export can draw the same legend inside
   * the SVG it writes rather than lose it with the page around the plot. */
  parent._legend = { entries: entries, title: title || '' };
  /* A lone series is left out, since the panel's title already names it. A
   * definition or a warning is the exception (ALWAYS_SHOWN): what an error
   * bar means, or that cells fell outside a colour range, has to be stated
   * even when it is the only thing the legend holds. */
  if (!legendDrawn(entries)) return;
  const legend = htmlEl('div', 'legend', null, parent);
  /* What the colours stand for, named before them: "Alignment", then the
   * levels. Without it a legend is a set of words with no question. */
  if (title) htmlEl('span', 'legend-title', title, legend);
  entries.forEach((entry) => {
    const item = htmlEl('span', null, null, legend);
    const swatch = htmlEl('i', entry.shape || 'line', null, item);
    if (entry.shape === 'ring' || entry.shape === 'outline') swatch.style.borderColor = entry.color;
    /* The error-bar glyph is drawn with borders and a gradient that all take
     * the text colour, so one property colours every part of it. */
    else if (entry.shape === 'whisker') swatch.style.color = entry.color;
    else swatch.style.background = entry.color;
    if (entry.shape === 'box') swatch.style.opacity = '0.28';
    htmlEl('span', null, entry.name, item);
  });
}

/* ------------------------------------------------------------------ */
/* Charts                                                              */
/* ------------------------------------------------------------------ */

/**
 * Lines over a trial axis: the cumulative reward curve, running performance,
 * and any `series` panel. Handles an optional confidence band, step
 * interpolation (a cumulative total jumps at a delivery, it does not drift
 * between them), and event marks such as a failed delivery.
 */
function drawLineChart(legendHost, host, data) {
  const series = (data.series || []).filter((s) => s.points && s.points.length);
  if (!series.length) return drawEmpty(host, 'No data yet');

  const width = host.clientWidth || 380;
  const points = series.flatMap((s) => s.points);
  let xLo = Math.min(...points.map((p) => p[0]));
  let xHi = Math.max(...points.map((p) => p[0]));
  if (xHi === xLo) { xLo -= 0.5; xHi += 0.5; }

  let yLo;
  let yHi;
  let yTicks;
  if (data.y_domain) {
    [yLo, yHi] = data.y_domain;
    yTicks = niceTicks(yLo, yHi, 4);
  } else {
    const values = points.map((p) => p[1])
      .concat((data.band ? data.band.points : []).flatMap((p) => [p[1], p[2]]));
    /* Pushed out to the nearest ticks rather than padded by a fixed
     * fraction, so the axis starts and stops on a labelled value. */
    const domain = niceDomain(Math.min(...values), Math.max(...values), 4);
    yLo = domain.lo;
    yHi = domain.hi;
    yTicks = domain.ticks;
  }

  const left = leftPad(yTicks);
  const plotH = plotHeight(width, host);
  const box = { x0: left, x1: width - PAD.right, y0: PAD.top, y1: PAD.top + plotH };
  /* The trial axis the same way, in whole trials: 0 to 80, not 1 to 79. */
  const xDomain = niceDomain(xLo, xHi, Math.max(2, Math.floor((box.x1 - box.x0) / 78)), true);
  xLo = xDomain.lo;
  xHi = xDomain.hi;
  const xTicks = xDomain.ticks;
  const xScale = (v) => box.x0 + (v - xLo) / (xHi - xLo) * (box.x1 - box.x0);
  const yScale = (v) => box.y1 - (v - yLo) / (yHi - yLo) * (box.y1 - box.y0);

  const svg = svgEl('svg', { width: width, height: chartHeight(width, host) }, host);
  drawFrame(svg, box, {
    xScale, yScale, xTicks, yTicks, xLabel: data.x_label, yLabel: data.y_label,
  });

  /* The interval first, so the line and its markers sit on top of it. */
  if (data.band && data.band.points.length > 1) {
    const upper = data.band.points.map((p) => xScale(p[0]) + ',' + yScale(p[2]));
    const lower = data.band.points.slice().reverse().map((p) => xScale(p[0]) + ',' + yScale(p[1]));
    svgEl('polygon', {
      points: upper.concat(lower).join(' '),
      style: 'fill:' + slotColor(data.band.slot) + ';fill-opacity:0.12',
    }, svg);
  }

  series.forEach((one) => {
    const color = slotColor(one.slot);
    const pixels = one.points.map((p) => [xScale(p[0]), yScale(p[1])]);
    if (one.line !== false) {
      let path = 'M' + pixels[0][0] + ',' + pixels[0][1];
      for (let i = 1; i < pixels.length; i += 1) {
        /* A step carries the previous level across to the new x before it
         * rises, so the curve never draws reward the subject did not get. */
        if (one.step) path += 'L' + pixels[i][0] + ',' + pixels[i - 1][1];
        path += 'L' + pixels[i][0] + ',' + pixels[i][1];
      }
      svgEl('path', {
        d: path,
        style: 'fill:none;stroke:' + color + ';stroke-width:2;stroke-linejoin:round;stroke-linecap:round',
      }, svg);
    }
    if (one.marker) {
      /* Raw per-trial values: small, semi-transparent, no ring — with a
       * hundred of them on screen the rings would merge into a white field. */
      pixels.forEach((p) => {
        svgEl('circle', {
          cx: p[0], cy: p[1], r: 2.6, style: 'fill:' + color + ';fill-opacity:0.55',
        }, svg);
      });
    }
    /* One direct label per series, at its end — where the reader's eye
     * already is, and where it cannot collide with the data. */
    const last = pixels[pixels.length - 1];
    marker(svg, last[0], last[1], color, 3.5);
    one._labelX = last[0];
    one._labelY = last[1];
  });

  /* Skip an end label that would sit on top of another one; the legend and the
   * hover readout still carry that series. */
  const placed = [];
  series.forEach((one) => {
    const y = one._labelY;
    if (placed.some((other) => Math.abs(other - y) < 13)) return;
    placed.push(y);
    const value = one.points[one.points.length - 1][1];
    const label = fmt(value);
    /* Beside the series' own last point, not at the end of the axis: the
     * trial axis runs on to a round number past the last trial, so a label
     * parked at its end floats away from the line it names. To the right of
     * the point, level with it, when the margin has room for the text;
     * otherwise above the point and ending at it. */
    const room = box.x1 + PAD.right - one._labelX - 8;
    const fitsRight = textWidth(label, TICK_FONT) <= room;
    const text = svgEl('text', {
      x: fitsRight ? one._labelX + 8 : one._labelX - 6,
      y: fitsRight ? y + 4 : y - 8,
      class: 'value-text',
      'text-anchor': fitsRight ? 'start' : 'end',
    }, svg);
    text.textContent = label;
  });

  /* Failed deliveries: a status mark, with its meaning in the legend and the
   * hover readout — never colour alone. */
  (data.marks || []).forEach((mark) => {
    const x = xScale(mark.x);
    const y = yScale(mark.y);
    svgEl('circle', { cx: x, cy: y, r: 5.5, style: 'fill:var(--surface)' }, svg);
    svgEl('path', {
      d: 'M' + (x - 3.6) + ',' + (y - 3.6) + 'L' + (x + 3.6) + ',' + (y + 3.6) +
         'M' + (x + 3.6) + ',' + (y - 3.6) + 'L' + (x - 3.6) + ',' + (y + 3.6),
      style: 'stroke:var(--critical);stroke-width:1.8;stroke-linecap:round',
    }, svg);
  });

  const entries = series.map((one) => ({ name: shown(one, 'name'), color: slotColor(one.slot) }));
  if (data.band) entries.push({ name: shown(data.band, 'name') || '95% CI', color: slotColor(data.band.slot), shape: 'box' });
  if ((data.marks || []).length) entries.push({ name: 'Delivery failed', color: 'var(--critical)', shape: 'dot' });
  drawLegend(legendHost, entries);

  /* Crosshair: the reader aims at a trial, never at a 2px line. */
  const hairline = svgEl('line', {
    x1: 0, x2: 0, y1: box.y0, y2: box.y1, class: 'hairline', opacity: 0,
  }, svg);
  const hit = svgEl('rect', {
    x: box.x0, y: box.y0, width: Math.max(1, box.x1 - box.x0), height: box.y1 - box.y0, class: 'hit',
  }, svg);
  const onMove = (event) => {
    const rect = svg.getBoundingClientRect();
    const px = event.clientX - rect.left;
    const primary = series[0];
    let best = 0;
    let bestGap = Infinity;
    primary.points.forEach((p, i) => {
      const gap = Math.abs(xScale(p[0]) - px);
      if (gap < bestGap) { bestGap = gap; best = i; }
    });
    const at = primary.points[best][0];
    hairline.setAttribute('x1', xScale(at));
    hairline.setAttribute('x2', xScale(at));
    hairline.setAttribute('opacity', 1);
    const rows = series.map((one) => {
      const near = one.points.reduce((a, b) => (Math.abs(b[0] - at) < Math.abs(a[0] - at) ? b : a));
      return { name: shown(one, 'name'), value: fmt(near[1]), color: slotColor(one.slot) };
    });
    showTip(host, xScale(at) , event.clientY - rect.top, (data.x_label || 'x') + ' ' + fmt(at), rows);
  };
  hit.addEventListener('pointermove', onMove);
  hit.addEventListener('pointerleave', () => {
    hairline.setAttribute('opacity', 0);
    hideTip(host);
  });
}

/**
 * Counts of a nominal column. Horizontal, because outcome and response names
 * are words: `BROKE_FIXATION` under a vertical bar either overlaps its
 * neighbour or gets rotated, and both are worse than reading it across.
 */
function valueLabel(item) {
  return item.value.toLocaleString() + ' (' + (item.share * 100).toFixed(item.share < 0.1 ? 1 : 0) + '%)';
}

function drawBars(legendHost, host, data) {
  const items = data.items || [];
  if (!items.length) return drawEmpty(host, 'No data yet');

  const width = host.clientWidth || 380;
  /* Rows at a fixed pitch, each bar filling most of its row: thin bars in
   * wide gutters read as a sketch, not a figure. On the live monitor the rows
   * are centred in the height every panel shares, so a card with three
   * categories still lines up with its neighbour; an exported figure is
   * cropped to its rows. */
  const band = Math.min(30, (chartHeight(width, host) - PAD.bottom) / items.length);
  const thickness = Math.max(4, Math.round(band * 0.62));
  const height = exportMode ? band * items.length + 8 : chartHeight(width, host);
  const top = (height - band * items.length) / 2;
  const labelFont = LABEL_FONT;
  let labelWidth = 0;
  let valueWidth = 0;
  items.forEach((item) => {
    labelWidth = Math.max(labelWidth, textWidth(shown(item, 'label'), labelFont));
    valueWidth = Math.max(valueWidth, textWidth(valueLabel(item), labelFont));
  });
  /* A few pixels of slack: the canvas metric and the SVG's own layout can
   * disagree by a hair, and losing the trailing "%" to that is not a
   * rounding error the reader should have to notice. */
  valueWidth += 10;
  const labelCap = width * 0.42;
  labelWidth = Math.min(labelWidth + 10, labelCap);
  const x0 = labelWidth;
  const x1 = width - valueWidth - 12;
  const max = Math.max(...items.map((item) => item.value), 1);
  const scale = (v) => Math.max(0, (v / max) * Math.max(8, x1 - x0));

  const svg = svgEl('svg', { width: width, height: height }, host);
  /* One hue for every bar: these categories have no order, so colouring them
   * by size would spend the identity channel re-encoding bar length. */
  const color = slotColor(1);

  items.forEach((item, index) => {
    const y = top + index * band + (band - thickness) / 2;
    const length = scale(item.value);
    /* Square at both ends, as a printed figure draws a bar: its length is
     * the value, and a rounded end leaves the reader guessing where it stops. */
    svgEl('rect', {
      x: x0, y: y, width: Math.max(0.5, length), height: thickness, style: 'fill:' + color,
    }, svg);
    svgEl('text', {
      x: x0 - 8, y: y + thickness / 2 + 4, class: 'value-text', 'text-anchor': 'end',
    }, svg).textContent = ellipsize(shown(item, 'label'), labelCap - 10, labelFont);
    svgEl('text', {
      x: x0 + length + 8, y: y + thickness / 2 + 4, class: 'value-text',
    }, svg).textContent = valueLabel(item);

    /* The hit target is the whole row, not the painted bar. */
    const hit = svgEl('rect', {
      x: 0, y: top + index * band, width: width, height: band, class: 'hit',
    }, svg);
    hit.addEventListener('pointermove', (event) => {
      const rect = svg.getBoundingClientRect();
      showTip(host, event.clientX - rect.left, event.clientY - rect.top, shown(item, 'label'), [
        { name: data.value_label || '', value: item.value.toLocaleString(), color: color },
        { name: 'Share of ' + data.total.toLocaleString(), value: (item.share * 100).toFixed(1) + '%' },
      ]);
    });
    hit.addEventListener('pointerleave', () => hideTip(host));
  });
  svgEl('line', {
    x1: x0, x2: x0, y1: top, y2: top + band * items.length, class: 'spine',
  }, svg);
}

/** A distribution. Bin edges arrive already chosen (Freedman–Diaconis, rounded
 *  to readable numbers); this draws them and marks the median. */
function drawHistogram(legendHost, host, data) {
  const bins = data.bins || [];
  if (!bins.length) return drawEmpty(host, 'No data yet');

  const width = host.clientWidth || 380;
  const xLo = bins[0].x0;
  const xHi = bins[bins.length - 1].x1;
  const yHi = Math.max(...bins.map((b) => b.count), 1);
  const yTicks = niceTicks(0, yHi, 4, true);
  /* The tick range IS this chart's domain, so it has to reach the tallest
   * bar: `niceTicks(0, 16)` stops at 15, and a 16-count bar would be drawn
   * above the top gridline and through the panel's title. */
  const step = yTicks.length > 1 ? yTicks[1] - yTicks[0] : yHi;
  while (yTicks[yTicks.length - 1] < yHi) yTicks.push(yTicks[yTicks.length - 1] + step);
  const left = leftPad(yTicks);
  const plotH = plotHeight(width, host);
  const box = { x0: left, x1: width - PAD.right, y0: PAD.top + 8, y1: PAD.top + plotH };
  const xScale = (v) => box.x0 + (v - xLo) / (xHi - xLo || 1) * (box.x1 - box.x0);
  const yScale = (v) => box.y1 - (v / (yTicks[yTicks.length - 1] || 1)) * (box.y1 - box.y0);
  const xTicks = niceTicks(xLo, xHi, Math.max(2, Math.floor((box.x1 - box.x0) / 74)));

  const svg = svgEl('svg', { width: width, height: chartHeight(width, host) }, host);
  drawFrame(svg, box, { xScale, yScale, xTicks, yTicks, xLabel: data.x_label, yLabel: data.y_label });

  const color = slotColor(1);
  bins.forEach((bin) => {
    if (!bin.count) return;
    /* A 2px gap in the surface colour separates neighbours — never a stroke
     * around the bar, which would add ink that is not data. */
    const x = xScale(bin.x0) + 1;
    const w = Math.max(1, xScale(bin.x1) - xScale(bin.x0) - 2);
    const y = yScale(bin.count);
    const h = box.y1 - y;
    svgEl('rect', { x: x, y: y, width: w, height: h, style: 'fill:' + color }, svg);
    const hit = svgEl('rect', { x: x - 1, y: box.y0, width: w + 2, height: box.y1 - box.y0, class: 'hit' }, svg);
    hit.addEventListener('pointermove', (event) => {
      const rect = svg.getBoundingClientRect();
      showTip(host, event.clientX - rect.left, event.clientY - rect.top,
        fmt(bin.x0) + ' – ' + fmt(bin.x1), [{ name: data.y_label, value: bin.count.toLocaleString(), color: color }]);
    });
    hit.addEventListener('pointerleave', () => hideTip(host));
  });

  /* The median, direct-labelled: the one number a reader takes off a
   * reaction-time histogram without measuring it. */
  if (isFinite(data.median)) {
    const x = xScale(data.median);
    svgEl('line', { x1: x, x2: x, y1: box.y0 - 2, y2: box.y1, class: 'rule' }, svg);
    /* With its unit, as a direct label is set in print: "Median 199 ms". */
    const label = 'Median ' + withUnit(fmt(data.median), unitOf(data.x_label));
    /* Above the bars, never across them; flipped inward where the median sits
     * near the right edge, so the text is never clipped by the card. */
    const flip = x + textWidth(label, TICK_FONT) + 8 > box.x1;
    svgEl('text', {
      x: flip ? x - 5 : x + 5, y: box.y0 - 4, class: 'value-text',
      'text-anchor': flip ? 'end' : 'start',
    }, svg).textContent = label;
  }
}

/**
 * A response in two spatial dimensions. Equal aspect is the whole point: a
 * degree right must be the same length on screen as a degree up, or the shape
 * of the scatter is a lie about where the subject looked.
 */
function drawScatter(legendHost, host, data) {
  /* A calibration or validation whose targets the session sent: the
   * operator's target map (target_map.js). One without (an older session,
   * a tracker that lays out its own) keeps the plain plot below. */
  if (data.target_map && typeof TargetMap !== 'undefined' &&
      TargetMap.render(host, data.target_map, { width: host.clientWidth || 480 })) return;
  const series = (data.series || []).filter((one) => one.points && one.points.length);
  if (!series.length) return drawEmpty(host, 'No data yet');
  const points = series.flatMap((one) => one.points);

  const width = host.clientWidth || 380;
  const shapes = data.shapes || [];
  /* Outlines count toward the extent: a region cut off by the frame hides the
   * very edge a landing is judged against. Two corners per shape are enough
   * to bound it. */
  const shapeCorners = shapes.flatMap((shape) => {
    const halfWidth = shape.kind === 'circle' ? shape.r : shape.width / 2;
    const halfHeight = shape.kind === 'circle' ? shape.r : shape.height / 2;
    return [[shape.x - halfWidth, shape.y - halfHeight], [shape.x + halfWidth, shape.y + halfHeight]];
  });
  const all = points.concat(data.targets || [], shapeCorners);
  let xLo = Math.min(...all.map((p) => p[0]));
  let xHi = Math.max(...all.map((p) => p[0]));
  let yLo = Math.min(...all.map((p) => p[1]));
  let yHi = Math.max(...all.map((p) => p[1]));
  const padX = (xHi - xLo) * 0.12 || 1;
  const padY = (yHi - yLo) * 0.12 || 1;
  xLo -= padX; xHi += padX; yLo -= padY; yHi += padY;

  const yTicks0 = niceTicks(yLo, yHi, 4);
  const left = leftPad(yTicks0);
  const plotH = squarePlotHeight(width, host);
  const box = { x0: left, x1: width - PAD.right, y0: PAD.top, y1: PAD.top + plotH };

  if (data.equal_aspect) {
    /* Grow the axis with the finer scale until both carry the same units per
     * pixel, keeping each range centred on its own data. */
    const perPixelX = (xHi - xLo) / Math.max(1, box.x1 - box.x0);
    const perPixelY = (yHi - yLo) / Math.max(1, box.y1 - box.y0);
    const unit = Math.max(perPixelX, perPixelY);
    const spanX = unit * (box.x1 - box.x0);
    const spanY = unit * (box.y1 - box.y0);
    const midX = (xLo + xHi) / 2;
    const midY = (yLo + yHi) / 2;
    xLo = midX - spanX / 2; xHi = midX + spanX / 2;
    yLo = midY - spanY / 2; yHi = midY + spanY / 2;
  }

  const xScale = (v) => box.x0 + (v - xLo) / (xHi - xLo) * (box.x1 - box.x0);
  const yScale = (v) => box.y1 - (v - yLo) / (yHi - yLo) * (box.y1 - box.y0);
  const yTicks = niceTicks(yLo, yHi, 4);
  const xTicks = niceTicks(xLo, xHi, Math.max(2, Math.floor((box.x1 - box.x0) / 74)));

  const svg = svgEl('svg', { width: width, height: chartHeight(width, host) }, host);
  drawFrame(svg, box, {
    xScale, yScale, xTicks, yTicks, xLabel: data.x_label, yLabel: data.y_label,
  });

  /* Screen centre, where a fixation point sits — a spatial plot without its
   * origin marked makes the reader count gridlines. */
  if (xLo < 0 && xHi > 0) svgEl('line', { x1: xScale(0), x2: xScale(0), y1: box.y0, y2: box.y1, class: 'rule' }, svg);
  if (yLo < 0 && yHi > 0) svgEl('line', { x1: box.x0, x2: box.x1, y1: yScale(0), y2: yScale(0), class: 'rule' }, svg);

  /* Regions under the data, as outlines only: a filled region would hide the
   * landings inside it. Each takes the colour of the one series whose trials
   * showed it; a region several series share belongs to none of them, and is
   * grey. Drawn as an ellipse in pixels so a circle stays a circle in data
   * units even on a panel without equal aspect. */
  shapes.forEach((shape) => {
    const owner = shape.series === null || shape.series === undefined
      ? null
      : series.find((one) => one.name === shape.series);
    const style = 'fill:none;stroke:' + (owner ? seriesColor(owner) : 'var(--muted)') + ';stroke-width:1.2';
    if (shape.kind === 'circle') {
      svgEl('ellipse', {
        cx: xScale(shape.x), cy: yScale(shape.y),
        rx: Math.abs(xScale(shape.x + shape.r) - xScale(shape.x)),
        ry: Math.abs(yScale(shape.y + shape.r) - yScale(shape.y)),
        style: style,
      }, svg);
      return;
    }
    /* A rect is its centre and size, axis-aligned. */
    const left = xScale(shape.x - shape.width / 2);
    const right = xScale(shape.x + shape.width / 2);
    const upper = yScale(shape.y + shape.height / 2);
    const lower = yScale(shape.y - shape.height / 2);
    svgEl('rect', {
      x: Math.min(left, right), y: Math.min(upper, lower),
      width: Math.abs(right - left), height: Math.abs(lower - upper),
      style: style,
    }, svg);
  });

  series.forEach((one) => {
    const color = seriesColor(one);
    one.points.forEach((point) => marker(svg, xScale(point[0]), yScale(point[1]), color, 3.5));
  });

  /* Drawn after the cloud, not under it: an open ring hides no data, and
   * beneath a dense cluster it may as well not be there. */
  (data.targets || []).forEach((target) => {
    const cx = xScale(target[0]);
    const cy = yScale(target[1]);
    svgEl('circle', {
      cx: cx, cy: cy, r: 9, style: 'fill:none;stroke:var(--surface);stroke-width:3',
    }, svg);
    svgEl('circle', {
      cx: cx, cy: cy, r: 9, style: 'fill:none;stroke:var(--ink-2);stroke-width:1.5',
    }, svg);
    svgEl('path', {
      d: 'M' + (cx - 3) + ',' + cy + 'H' + (cx + 3) + 'M' + cx + ',' + (cy - 3) + 'V' + (cy + 3),
      style: 'stroke:var(--ink-2);stroke-width:1.5',
    }, svg);
  });

  /* One mean per level, in that level's own colour. A single mean over every
   * point lands between a left cluster and a right one — where nothing did.
   * Shape and outline, not hue, are what separate a summary from a datum. */
  series.forEach((one) => {
    if (!one.centroid || !isFinite(one.centroid[0])) return;
    const mx = xScale(one.centroid[0]);
    const my = yScale(one.centroid[1]);
    const diamond = 'M' + mx + ',' + (my - 7) + 'L' + (mx + 7) + ',' + my +
                    'L' + mx + ',' + (my + 7) + 'L' + (mx - 7) + ',' + my + 'Z';
    svgEl('path', { d: diamond, style: 'fill:var(--surface);stroke:var(--surface);stroke-width:4' }, svg);
    svgEl('path', {
      d: diamond,
      style: 'fill:' + seriesColor(one) + ';stroke:var(--ink);stroke-width:1.5',
    }, svg);
  });

  drawLegend(legendHost, [
    ...series.map((one) => ({
      name: shown(one, 'name') || 'Landing', color: seriesColor(one), shape: 'dot',
    })),
    /* Only when one was drawn: a legend entry for a mark that is not on the
     * plot sends the reader looking for it. */
    ...(series.some((one) => one.centroid)
      ? [{ name: 'Mean landing', color: 'var(--ink-2)', shape: 'diamond' }]
      : []),
    ...((data.targets || []).length ? [{ name: 'Target', color: 'var(--ink-2)', shape: 'ring' }] : []),
    ...(shapes.length ? [{ name: data.shapes_label || 'Regions', color: 'var(--muted)', shape: 'outline' }] : []),
  ], shown(data, 'color_label'));

  /* Nearest-point hover: a 8px dot is a pinpoint nobody hits reliably, so the
   * pointer only has to be closest. */
  const hit = svgEl('rect', {
    x: box.x0, y: box.y0, width: Math.max(1, box.x1 - box.x0), height: box.y1 - box.y0, class: 'hit',
  }, svg);
  hit.addEventListener('pointermove', (event) => {
    const rect = svg.getBoundingClientRect();
    const px = event.clientX - rect.left;
    const py = event.clientY - rect.top;
    let best = null;
    let bestGap = Infinity;
    series.forEach((one) => {
      one.points.forEach((point) => {
        const gap = Math.hypot(xScale(point[0]) - px, yScale(point[1]) - py);
        if (gap < bestGap) { bestGap = gap; best = { point: point, series: one }; }
      });
    });
    if (!best || bestGap > 40) return hideTip(host);
    const rows = [
      { name: data.x_label, value: fmt(best.point[0]), color: seriesColor(best.series) },
      { name: data.y_label, value: fmt(best.point[1]) },
    ];
    if (best.series.name) rows.push({ name: shown(data, 'color_label') || '', value: shown(best.series, 'name') });
    showTip(host, xScale(best.point[0]), yScale(best.point[1]), 'Landing', rows);
  });
  hit.addEventListener('pointerleave', () => hideTip(host));
}

/**
 * Every response as a displacement from where the eye started — all trials on
 * one origin. The grid is polar (rings of constant amplitude) because that is
 * what this plot's two questions are: how far, and which way.
 */
function drawVectors(legendHost, host, data) {
  const series = (data.series || []).filter((one) => one.points && one.points.length);
  if (!series.length) return drawEmpty(host, 'No data yet');

  const width = host.clientWidth || 380;
  const plotH = squarePlotHeight(width, host);
  const box = { x0: PAD.left, x1: width - PAD.right, y0: PAD.top, y1: PAD.top + plotH };
  const cx = (box.x0 + box.x1) / 2;
  const cy = (box.y0 + box.y1) / 2;
  /* One radius in pixels for both axes: a degree left has to be a degree's
   * worth of screen wherever it points, or the direction is a lie. */
  const rPx = Math.min((box.x1 - box.x0) / 2, (box.y1 - box.y0) / 2);
  const scale = rPx / (data.radius || 1);

  const svg = svgEl('svg', { width: width, height: chartHeight(width, host) }, host);

  /* The polar grid is reference, not data: light rules for the rings and
   * the two lines through the origin, so the vectors are the darkest ink. */
  (data.rings || []).forEach((ring) => {
    svgEl('circle', { cx: cx, cy: cy, r: ring * scale, class: 'rule', fill: 'none' }, svg);
  });
  svgEl('line', { x1: cx - rPx, x2: cx + rPx, y1: cy, y2: cy, class: 'rule' }, svg);
  svgEl('line', { x1: cx, x2: cx, y1: cy - rPx, y2: cy + rPx, class: 'rule' }, svg);

  /* The vectors themselves, faint: three hundred of them at full weight are a
   * solid wedge, and the endpoint cloud on top is what carries the detail. */
  series.forEach((one) => {
    const color = seriesColor(one);
    one.points.forEach((point) => {
      svgEl('line', {
        x1: cx, y1: cy, x2: cx + point[0] * scale, y2: cy - point[1] * scale,
        style: 'stroke:' + color + ';stroke-width:1;stroke-opacity:0.22',
      }, svg);
    });
  });
  series.forEach((one) => {
    const color = seriesColor(one);
    one.points.forEach((point) => {
      marker(svg, cx + point[0] * scale, cy - point[1] * scale, color, 3.5);
    });
  });
  drawLegend(legendHost, series.map((one) => ({
    name: shown(one, 'name') || 'Saccade', color: seriesColor(one), shape: 'dot',
  })), shown(data, 'color_label'));

  /* Ring labels after the data, so no endpoint covers a number. Set up the
   * vertical, just right of it, where tasks whose saccades run left and right
   * leave the plot empty, and haloed for the tasks whose saccades go
   * everywhere. The outermost ring carries the unit: "10°". */
  const ringUnit = unitOf(data.x_label);
  (data.rings || []).forEach((ring, index, rings) => {
    const text = tickText(ring, rings);
    haloText(
      svg, cx + 4, cy - ring * scale - 3,
      index === rings.length - 1 ? withUnit(text, ringUnit) : text, 'start',
    );
  });

  /* The origin, marked and named: a displacement plot without its zero is a
   * cloud of numbers nobody can anchor. */
  svgEl('path', {
    d: 'M' + (cx - 5) + ',' + cy + 'H' + (cx + 5) + 'M' + cx + ',' + (cy - 5) + 'V' + (cy + 5),
    style: 'stroke:var(--ink-2);stroke-width:1.6',
  }, svg);
  haloText(svg, cx + 8, cy + 14, data.origin_label || 'Origin', 'start');

  if (data.x_label) {
    svgEl('text', {
      x: cx, y: box.y1 + 26, class: 'axis-text', 'text-anchor': 'middle',
    }, svg).textContent = data.x_label;
  }
  if (data.y_label) {
    /* Beside the grid rather than at the card's edge: the grid is square and
     * centred, so on a wide panel the edge is far from anything it labels. */
    const titleX = Math.max(11, cx - rPx - 16);
    svgEl('text', {
      x: titleX, y: cy, class: 'axis-text', 'text-anchor': 'middle',
      transform: 'rotate(-90 ' + titleX + ' ' + cy + ')',
    }, svg).textContent = data.y_label;
  }

  const hit = svgEl('rect', {
    x: box.x0, y: box.y0, width: Math.max(1, box.x1 - box.x0), height: box.y1 - box.y0, class: 'hit',
  }, svg);
  hit.addEventListener('pointermove', (event) => {
    const rect = svg.getBoundingClientRect();
    const px = event.clientX - rect.left;
    const py = event.clientY - rect.top;
    let best = null;
    let bestGap = Infinity;
    series.forEach((one) => {
      one.points.forEach((point) => {
        const gap = Math.hypot(cx + point[0] * scale - px, cy - point[1] * scale - py);
        if (gap < bestGap) { bestGap = gap; best = { point: point, series: one }; }
      });
    });
    if (!best || bestGap > 40) return hideTip(host);
    const [dx, dy] = best.point;
    /* Direction in degrees anticlockwise from the rightward horizontal — the
     * convention a saccade's direction is quoted in. */
    const angle = (Math.atan2(dy, dx) * 180) / Math.PI;
    const rows = [
      { name: 'Amplitude', value: fmt(Math.hypot(dx, dy)), color: seriesColor(best.series) },
      { name: 'Direction', value: fmt(angle) + '°' },
    ];
    if (best.series.name) rows.push({ name: shown(data, 'color_label') || '', value: shown(best.series, 'name') });
    showTip(host, cx + dx * scale, cy - dy * scale, 'Saccade', rows);
  });
  hit.addEventListener('pointerleave', () => hideTip(host));
}


/* Clip paths need ids unique on the page: one per drawn traces panel. */
let traceClipSeq = 0;

/**
 * Each recent trial's gaze path, sample by sample, every trial one line and
 * all of them overlaid on the screen's own axes (dva, centred, y up, equal
 * aspect): the fan of paths from fixation shows which way the eye went and
 * how, where the landing plot shows only where it ended. Older trials are
 * thin and faint so a hundred of them read as a fan rather than a solid
 * wedge; the newest is drawn last, on top, at full strength, so the trial
 * that just ran is the one the eye finds. A gap in the samples (a blink) is a
 * gap in the line, never a straight jump across it.
 */
function drawTraces(legendHost, host, data) {
  const traces = (data.traces || []).filter((one) => one.segments && one.segments.length);
  if (!traces.length) return drawEmpty(host, 'No data yet');
  const series = data.series || [];
  const colorOf = (trace) => seriesColor(series[trace.s] || { slot: 1 });

  const width = host.clientWidth || 380;
  const limit = data.limit || 10;
  const ticks0 = niceTicks(-limit, limit, 4);
  const left = leftPad(ticks0);
  const plotH = squarePlotHeight(width, host);
  const box = { x0: left, x1: width - PAD.right, y0: PAD.top, y1: PAD.top + plotH };
  /* One scale for both axes, centred on the screen centre, so a degree left
   * is as long as a degree up and fixation sits in the middle. */
  const unit = Math.max((2 * limit) / Math.max(1, box.x1 - box.x0), (2 * limit) / Math.max(1, box.y1 - box.y0));
  const halfX = (unit * (box.x1 - box.x0)) / 2;
  const halfY = (unit * (box.y1 - box.y0)) / 2;
  const xScale = (v) => box.x0 + (v + halfX) / (2 * halfX) * (box.x1 - box.x0);
  const yScale = (v) => box.y1 - (v + halfY) / (2 * halfY) * (box.y1 - box.y0);
  const xTicks = niceTicks(-halfX, halfX, Math.max(2, Math.floor((box.x1 - box.x0) / 74)));
  const yTicks = niceTicks(-halfY, halfY, 4);

  const svg = svgEl('svg', { width: width, height: chartHeight(width, host) }, host);
  drawFrame(svg, box, { xScale, yScale, xTicks, yTicks, xLabel: data.x_label, yLabel: data.y_label });
  svgEl('line', { x1: xScale(0), x2: xScale(0), y1: box.y0, y2: box.y1, class: 'rule' }, svg);
  svgEl('line', { x1: box.x0, x2: box.x1, y1: yScale(0), y2: yScale(0), class: 'rule' }, svg);

  /* Paths are clipped at the frame: a sample far off the screen (a blink's
   * edge, counted in the note) must not draw across the axes. */
  traceClipSeq += 1;
  const clipId = 'trace-clip-' + traceClipSeq;
  const clip = svgEl('clipPath', { id: clipId }, svgEl('defs', {}, svg));
  svgEl('rect', { x: box.x0, y: box.y0, width: Math.max(1, box.x1 - box.x0), height: box.y1 - box.y0 }, clip);
  const layer = svgEl('g', { 'clip-path': 'url(#' + clipId + ')' }, svg);

  const pathOf = (segment) => segment.map((p, i) => (i ? 'L' : 'M') +
    xScale(p[0]).toFixed(1) + ',' + yScale(p[1]).toFixed(1)).join('');
  const latest = data.latest;
  const older = traces.filter((one) => one.trial !== latest);
  const newest = traces.filter((one) => one.trial === latest);
  older.forEach((one) => {
    const color = colorOf(one);
    one.segments.forEach((segment) => {
      if (segment.length < 2) return;
      svgEl('path', {
        d: pathOf(segment), class: 'trace',
        style: 'fill:none;stroke:' + color + ';stroke-width:1.3;stroke-opacity:0.3;' +
               'stroke-linejoin:round;stroke-linecap:round',
      }, layer);
    });
  });
  /* The trial that just ran: a surface halo under it so it stands clear of
   * the fan, then the line at full weight and a dot where it ended. */
  newest.forEach((one) => {
    const color = colorOf(one);
    one.segments.forEach((segment) => {
      if (segment.length < 2) return;
      svgEl('path', {
        d: pathOf(segment),
        style: 'fill:none;stroke:var(--surface);stroke-width:5;stroke-linejoin:round;stroke-linecap:round',
      }, layer);
      svgEl('path', {
        d: pathOf(segment), class: 'trace latest',
        style: 'fill:none;stroke:' + color + ';stroke-width:2.2;stroke-linejoin:round;stroke-linecap:round',
      }, layer);
    });
    const last = one.segments[one.segments.length - 1];
    const end = last[last.length - 1];
    marker(layer, xScale(end[0]), yScale(end[1]), color, 3.5);
  });

  /* Targets after the paths, as on the landing plot: an open ring with a
   * cross hides no path under it. */
  (data.targets || []).forEach((target) => {
    const cx = xScale(target[0]);
    const cy = yScale(target[1]);
    svgEl('circle', { cx: cx, cy: cy, r: 9, style: 'fill:none;stroke:var(--surface);stroke-width:3' }, svg);
    svgEl('circle', { cx: cx, cy: cy, r: 9, style: 'fill:none;stroke:var(--ink-2);stroke-width:1.5' }, svg);
    svgEl('path', {
      d: 'M' + (cx - 3) + ',' + cy + 'H' + (cx + 3) + 'M' + cx + ',' + (cy - 3) + 'V' + (cy + 3),
      style: 'stroke:var(--ink-2);stroke-width:1.5',
    }, svg);
  });
  /* Fixation, at the screen centre where the paths start. */
  const fx = xScale(0);
  const fy = yScale(0);
  svgEl('path', {
    d: 'M' + (fx - 5) + ',' + fy + 'H' + (fx + 5) + 'M' + fx + ',' + (fy - 5) + 'V' + (fy + 5),
    style: 'stroke:var(--ink-2);stroke-width:1.6',
  }, svg);

  const named = series.filter((one) => one.name);
  drawLegend(legendHost, [
    ...named.map((one) => ({ name: shown(one, 'name'), color: seriesColor(one), shape: 'line' })),
    { name: 'Latest trial', color: 'var(--ink)', shape: 'dot' },
    ...((data.targets || []).length ? [{ name: 'Target', color: 'var(--ink-2)', shape: 'ring' }] : []),
  ], shown(data, 'color_label'));

  /* Hover: the trace with a sample nearest the pointer is redrawn on top,
   * and the readout names its trial. */
  const highlight = svgEl('g', { class: 'hairline' }, svg);
  const hit = svgEl('rect', {
    x: box.x0, y: box.y0, width: Math.max(1, box.x1 - box.x0), height: box.y1 - box.y0, class: 'hit',
  }, svg);
  hit.addEventListener('pointermove', (event) => {
    const rect = svg.getBoundingClientRect();
    const px = event.clientX - rect.left;
    const py = event.clientY - rect.top;
    let best = null;
    let bestGap = Infinity;
    traces.forEach((one) => {
      one.segments.forEach((segment) => {
        segment.forEach((p) => {
          const gap = Math.hypot(xScale(p[0]) - px, yScale(p[1]) - py);
          if (gap < bestGap) { bestGap = gap; best = { trace: one, point: p }; }
        });
      });
    });
    highlight.replaceChildren();
    if (!best || bestGap > 24) return hideTip(host);
    const color = colorOf(best.trace);
    best.trace.segments.forEach((segment) => {
      if (segment.length < 2) return;
      svgEl('path', {
        d: pathOf(segment),
        style: 'fill:none;stroke:' + color + ';stroke-width:2.6;stroke-linejoin:round;stroke-linecap:round',
      }, highlight);
    });
    const rows = [{ name: 'ms', value: fmt(best.trace.duration_ms), color: color }];
    const level = series[best.trace.s];
    if (level && level.name) rows.push({ name: shown(data, 'color_label') || '', value: shown(level, 'name') });
    showTip(host, xScale(best.point[0]), yScale(best.point[1]), 'Trial ' + best.trace.trial, rows);
  });
  hit.addEventListener('pointerleave', () => { highlight.replaceChildren(); hideTip(host); });
}


/** Group means with error bars — the comparison a condition column invites,
 *  drawn so the reader can see how well each mean is pinned down.
 *
 *  Two layouts. Plain: one slot on the axis per group, in payload order. By
 *  series (`data.series_label` set): one slot per distinct `label`, and at
 *  each slot one mark per `series`, dodged a few pixels apart and coloured by
 *  series; with `data.connect` the marks of a series are joined across the
 *  axis, which is how an interaction is read — two lines not parallel. */
function drawDots(legendHost, host, data) {
  const groups = data.groups || [];
  if (!groups.length) return drawEmpty(host, 'No data yet');

  const width = host.clientWidth || 380;
  const bars = data.style === 'bars';
  const bySeries = data.series_label !== undefined;
  /* An interval may be given as absolute bounds (a Wilson interval is not
   * symmetric about its estimate) or as one ± value. */
  const lowOf = (g) => (g.low === undefined ? g.mean - (g.sem || 0) : g.low);
  const highOf = (g) => (g.high === undefined ? g.mean + (g.sem || 0) : g.high);
  let yLo;
  let yHi;
  let yTicks;
  if (data.y_domain) {
    [yLo, yHi] = data.y_domain;
    yTicks = niceTicks(yLo, yHi, 4);
  } else {
    let lo = Math.min(...groups.map(lowOf));
    let hi = Math.max(...groups.map(highOf));
    /* A bar's length is the quantity, so it has to start at zero — a bar
     * chart cropped to its own range overstates every difference on it. */
    if (bars) { lo = Math.min(0, lo); hi = Math.max(0, hi); }
    /* A panel's own reference value (0 for a signed effect) is always in
     * view, whichever side of it the means so far have fallen. */
    if (Number.isFinite(data.baseline)) { lo = Math.min(data.baseline, lo); hi = Math.max(data.baseline, hi); }
    /* Out to the nearest ticks. Zero is a multiple of every step, so a bar
     * chart's baseline stays exactly at zero and its headroom goes above the
     * longest whisker, never below the bars. */
    const domain = niceDomain(lo, hi, 4);
    yLo = domain.lo;
    yHi = domain.hi;
    yTicks = domain.ticks;
  }
  const left = leftPad(yTicks);
  const plotH = plotHeight(width, host);
  const box = { x0: left, x1: width - PAD.right, y0: PAD.top, y1: PAD.top + plotH };

  /* One colour per factor. A panel that groups by a single factor keeps the
   * one colour it always had; a panel showing several on a shared axis needs
   * them told apart, and the legend is the only thing that says which is
   * which — the x labels are level names and several factors can share one. */
  const series = [];
  groups.forEach((g) => { if (g.series && !series.includes(g.series)) series.push(g.series); });
  /* Slots count from 1. Passing the 0-based index gave the first two factors
   * slot 1 both, so they were drawn in the same blue. */
  const colorOf = (g) => (series.length > 1 ? slotColor(series.indexOf(g.series) + 1) : slotColor(1));
  /* A factor's display name, from any group that carries it. */
  const seriesName = (raw) => {
    const carrier = groups.find((g) => g.series === raw);
    return (carrier && carrier.display_series) || raw;
  };

  /* The axis: one slot per group, or per distinct label when the groups are
   * the cells of two factors and the second is the colour. Within a slot the
   * series are dodged, close enough to read as one level, apart enough that
   * their whiskers do not cross. */
  const slots = [];
  groups.forEach((g) => { if (!bySeries || !slots.includes(g.label)) slots.push(g.label); });
  if (bySeries && Array.isArray(data.levels)) {
    const place = (label) => { const at = data.levels.map(String).indexOf(String(label)); return at < 0 ? data.levels.length : at; };
    slots.sort((a, b) => place(a) - place(b));
  }
  /* x_scale 'log' (a set size, a spatial frequency): the levels are placed
   * by the log of their value rather than evenly, when every level is a
   * distinct positive number; otherwise evenly, as any other panel. */
  const logShares = data.x_scale === 'log' ? logSlotShares(slots) : null;
  const even = (box.x1 - box.x0) / slots.length;
  let step = even;
  let slotCentre = (slot) => box.x0 + even * (slot + 0.5);
  if (logShares) {
    const pad = Math.min(even / 2, 40);
    const span = box.x1 - box.x0 - 2 * pad;
    slotCentre = (slot) => box.x0 + pad + logShares[slot] * span;
    const centres = slots.map((_, slot) => slotCentre(slot)).sort((a, b) => a - b);
    for (let i = 1; i < centres.length; i += 1) step = Math.min(step, centres[i] - centres[i - 1]);
  }
  const dodge = bySeries ? Math.min(18, step / (series.length + 1)) : 0;
  const slotOf = (g, index) => (bySeries ? slots.indexOf(g.label) : index);
  const xAt = (g, index) => {
    const centre = slotCentre(slotOf(g, index));
    if (!bySeries) return centre;
    return centre + (series.indexOf(g.series) - (series.length - 1) / 2) * dodge;
  };
  const yScale = (v) => box.y1 - (v - yLo) / (yHi - yLo) * (box.y1 - box.y0);

  const svg = svgEl('svg', { width: width, height: chartHeight(width, host) }, host);
  drawFrame(svg, box, { xScale: (i) => slotCentre(i), yScale, xTicks: [], yTicks, yLabel: data.y_label });
  if (yLo < 0 && yHi > 0) {
    /* Bars on both sides of zero need the baseline drawn, or a short negative
     * bar reads as a short positive one. */
    svgEl('line', {
      x1: box.x0, x2: box.x1, y1: yScale(0), y2: yScale(0), class: 'spine',
    }, svg);
  }
  if (Number.isFinite(data.baseline) && !(data.baseline === 0 && yLo < 0 && yHi > 0)) {
    svgEl('line', {
      x1: box.x0, x2: box.x1, y1: yScale(data.baseline), y2: yScale(data.baseline), class: 'spine',
    }, svg);
  }

  /* One entry per factor when there are several, and the error bar's
   * definition whenever a whisker is drawn: a journal will not print an error
   * bar the figure does not define, and "Mean ± s.e.m." and "95% CI" are
   * different claims about the same bar. */
  const entries = series.length > 1
    ? series.map((name) => ({ name: seriesName(name), color: slotColor(series.indexOf(name) + 1) }))
    : [];
  const drawsWhiskers = groups.some((g) => Math.abs(yScale(highOf(g)) - yScale(lowOf(g))) > 0.5);
  if (data.error_label && drawsWhiskers) {
    entries.push({ name: data.error_label, color: bars ? 'var(--axis)' : 'var(--ink-2)', shape: 'whisker' });
  }
  drawLegend(legendHost, entries, bySeries ? shown(data, 'series_label') : undefined);

  /* The lines of an interaction plot, under the marks: each series' means
   * joined in slot order, in the series' colour. */
  if (bySeries && data.connect && !bars) {
    series.forEach((name) => {
      const own = groups
        .map((g, index) => ({ g: g, index: index }))
        .filter((entry) => entry.g.series === name)
        .sort((a, b) => slotOf(a.g, a.index) - slotOf(b.g, b.index));
      if (own.length < 2) return;
      svgEl('polyline', {
        points: own.map((entry) => xAt(entry.g, entry.index) + ',' + yScale(entry.g.mean)).join(' '),
        style: 'fill:none;stroke:' + colorOf(own[0].g) + ';stroke-width:2',
        class: 'connect',
      }, svg);
    });
  }

  const zero = yScale(Math.min(Math.max(0, yLo), yHi));
  /* Half the slot, up to 40 px: wide enough to read as bars rather than
   * stems, narrow enough to keep the gap that marks them as separate groups.
   * Dodged bars share the slot, so each takes a little less than its dodge. */
  const thickness = bySeries
    ? Math.max(4, dodge * 0.8)
    : Math.max(6, Math.min(40, step * 0.5));
  /* Caps in proportion to the bar, so a wide bar's whisker does not end in a
   * pin head and a narrow bar's cap does not overhang it. */
  const cap = Math.max(3, Math.min(7, thickness * 0.2));
  groups.forEach((group, index) => {
    const x = xAt(group, index);
    const y = yScale(group.mean);
    if (bars) {
      /* Square ends, hanging from zero for a negative mean and standing on it
       * for a positive one. */
      const top = Math.min(y, zero);
      const height = Math.abs(zero - y);
      svgEl('rect', {
        x: x - thickness / 2, y: top, width: thickness, height: Math.max(0.5, height),
        style: 'fill:' + colorOf(group),
      }, svg);
    }
    const top = yScale(highOf(group));
    const bottom = yScale(lowOf(group));
    if (Math.abs(bottom - top) > 0.5) {
      svgEl('path', {
        d: 'M' + x + ',' + top + 'V' + bottom + 'M' + (x - cap) + ',' + top + 'H' + (x + cap) +
           'M' + (x - cap) + ',' + bottom + 'H' + (x + cap),
        /* Black over a bar, as a printed figure draws an error bar; the
         * level's own colour on a dot, which has no fill around it to sit on. */
        style: 'stroke:' + (bars ? 'var(--axis)' : colorOf(group)) + ';stroke-width:1.2',
      }, svg);
    }
    if (!bars) marker(svg, x, y, colorOf(group), 4.5);

    const hitX = bySeries ? x - dodge / 2 : x - step / 2;
    const hit = svgEl('rect', { x: hitX, y: box.y0, width: bySeries ? dodge : step, height: box.y1 - box.y0, class: 'hit' }, svg);
    hit.addEventListener('pointermove', (event) => {
      const rect = svg.getBoundingClientRect();
      const rows = [{ name: 'Mean', value: fmt(group.mean), color: colorOf(group) }];
      rows.push({
        name: data.error_label || 'Interval',
        /* One trial has no spread to make an interval from: a dash, not the
         * mean given as both ends. */
        value: (group.low === undefined && !Number.isFinite(group.sem))
          ? '—'
          : fmt(lowOf(group)) + ' – ' + fmt(highOf(group)),
      });
      rows.push({ name: 'Trials', value: String(group.n) });
      const title = series.length > 1
        ? seriesName(group.series) + ': ' + shown(group, 'label')
        : shown(group, 'label');
      showTip(host, event.clientX - rect.left, event.clientY - rect.top, title, rows);
    });
    hit.addEventListener('pointerleave', () => hideTip(host));
  });

  /* The slot labels, once each, and the sample size under them: "n = 12"
   * with an italic n, as it is set in print. A slot holding several series
   * lists each one's n in legend order, "n = 12 / 11". */
  slots.forEach((label, slot) => {
    const x = slotCentre(slot);
    const members = bySeries
      ? series.map((name) => groups.find((g) => g.label === label && g.series === name))
      : [groups[slot]];
    svgEl('text', {
      x: x, y: box.y1 + 15, class: 'tick-text', 'text-anchor': 'middle',
    }, svg).textContent = shown(members.find((g) => g) || groups[slot], 'label');
    const count = svgEl('text', {
      x: x, y: box.y1 + 27, class: 'tick-text', 'text-anchor': 'middle',
    }, svg);
    svgEl('tspan', { 'font-style': 'italic' }, count).textContent = 'n';
    svgEl('tspan', {}, count).textContent = ' = ' + members.map((g) => (g ? g.n : '–')).join(' / ');
  });

  if (data.x_label) {
    svgEl('text', {
      x: (box.x0 + box.x1) / 2, y: box.y1 + 42, class: 'axis-text', 'text-anchor': 'middle',
    }, svg).textContent = data.x_label + (logShares ? ' (log scale)' : '');
  }
}

/** Where each level sits along a log axis, from 0 to 1, or null unless
 *  every level is a distinct positive number. One level sits in the middle. */
function logSlotShares(labels) {
  const values = labels.map((label) => (typeof label === 'number' ? label : Number(String(label).trim())));
  if (!values.length || values.some((v) => !Number.isFinite(v) || v <= 0)) return null;
  if (new Set(values).size !== values.length) return null;
  const logs = values.map(Math.log10);
  const lo = Math.min(...logs);
  const hi = Math.max(...logs);
  return logs.map((v) => (hi > lo ? (v - lo) / (hi - lo) : 0.5));
}

/* ------------------------------------------------------------------ */
/* Heatmap — receptive-field maps and any other cell-gridded quantity  */
/* ------------------------------------------------------------------ */

/**
 * The sequential scale, built from the theme's own ordinal ramp so it obeys
 * the theme like every other mark: --ramp-1 is "least" and --ramp-5 "most"
 * in both light and dark. Interpolated here because a heatmap needs a
 * continuous scale and CSS custom properties cannot be mixed in SVG fills.
 * Resolved per draw, and the theme toggle repaints the panels, so a flipped
 * theme never leaves stale colours behind.
 */
function heatStops() {
  const style = getComputedStyle(document.documentElement);
  return [1, 2, 3, 4, 5].map((i) => {
    const hex = style.getPropertyValue('--ramp-' + i).trim().replace('#', '');
    return [0, 2, 4].map((at) => parseInt(hex.slice(at, at + 2), 16));
  });
}

function heatColor(stops, v) {
  const x = Math.max(0, Math.min(1, v)) * (stops.length - 1);
  const i = Math.min(stops.length - 2, Math.floor(x));
  const f = x - i;
  const c = stops[i].map((a, k) => Math.round(a + (stops[i + 1][k] - a) * f));
  return 'rgb(' + c.join(',') + ')';
}

/* The two ways a heatmap axis can map its values onto the drawing. */
const HEAT_SCALES = ['linear', 'log'];

/* Whether a payload field was given at all. JSON's null means "not given",
 * as an absent key does. */
const given = (value) => value !== undefined && value !== null;

/**
 * Whether a heatmap names its axes — gives a scale or a unit for either one.
 * Such a payload gets the newer behavior; one that gives none of these is
 * drawn and read out exactly as before they existed, because receptive-field
 * maps (rf-mapping) were written against that and must not change under an
 * experiment on an upgrade.
 */
function namesItsAxes(data) {
  return ['x_scale', 'y_scale', 'x_unit', 'y_unit'].some((key) => given(data[key]));
}

/**
 * One heatmap axis: how its cells' edges map onto the drawing, in one place.
 *
 * `t` takes a value to the coordinate the axis is laid out in — the value
 * itself on a linear axis, log10 of it on a log axis, so equal ratios take
 * equal lengths. Everything placed along the axis goes through it: the
 * cells, the ticks, and the cell positions the hover readout and the table
 * write. Ticks placed by a second description of the axis could disagree
 * with the cells; ticks placed by this one cannot.
 *
 * On a linear axis `t` is the identity, so `t(v) - t0` is `v - edges[0]`,
 * the arithmetic every heatmap was drawn with before scales existed —
 * which keeps an old map's drawing the same to the last digit.
 */
function heatAxis(edges, scale) {
  const log = scale === 'log';
  const t = log ? (v) => Math.log10(v) : (v) => v;
  const t0 = t(edges[0]);
  return {
    log: log,
    edges: edges,
    lo: edges[0],
    hi: edges[edges.length - 1],
    t: t,
    t0: t0,
    span: t(edges[edges.length - 1]) - t0,
    /* Where cell i sits: the middle of its edges on the axis's own scale.
     * On a log axis that is their geometric mean — the arithmetic mean
     * would sit off-centre in the drawn cell, and a reader of the ticks
     * would read a different value there than the hover reports. */
    centre: (i) => (log ? Math.sqrt(edges[i] * edges[i + 1]) : (edges[i] + edges[i + 1]) / 2),
  };
}

/**
 * What is wrong with a heatmap's axes or colour range, or '' when nothing
 * is. The session checks these before it sends a map
 * (live_monitor/heatmap.py); this is for a payload that did not come
 * through that check, which then says what is wrong instead of drawing a
 * wrong map.
 */
function heatProblem(data) {
  if (given(data.x_scale) !== given(data.y_scale)) return 'give both x_scale and y_scale';
  for (const axis of ['x', 'y']) {
    const scale = data[axis + '_scale'];
    if (given(scale) && !HEAT_SCALES.includes(scale)) {
      return axis + '_scale must be "linear" or "log", not ' + JSON.stringify(scale);
    }
    if (scale === 'log' && !(data[axis + '_edges'][0] > 0)) {
      return 'a log axis needs every edge above 0 (' + axis + '_edges starts at ' + data[axis + '_edges'][0] + ')';
    }
  }
  if (given(data.vmin) && !(data.vmin < data.vmax)) return 'vmin must be below vmax';
  return '';
}

/**
 * Round values for a log axis from lo to hi (both above 0): the densest of
 * these ladders that puts at most `target` of them on the axis —
 *   1, 2, … 9 times each power of ten; 1, 2 and 5; 1 and 3; whole decades;
 *   then every 2nd, 3rd, … decade over a wide range
 * — the values a reader of a log axis expects, evenly spread by ratio. An
 * axis spanning less than about a factor of two holds fewer than two of even
 * the densest ladder's values, and is nearly straight anyway, so it takes
 * the linear axis's steps instead.
 */
const LOG_LADDERS = [[1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 5], [1, 3], [1]];
function logTicks(lo, hi, target) {
  if (!(lo > 0) || !(hi > lo)) return [];
  const first = Math.floor(Math.log10(lo));
  const last = Math.ceil(Math.log10(hi));
  /* Thinned decades count from the first one on the axis, so a range that
   * starts on a decade keeps it: 0.001, 0.1, 10, 1000 rather than 0.01, 1,
   * 100 beside an end label of 0.001. */
  const anchor = Math.ceil(Math.log10(lo) - 1e-9);
  /* The values of one ladder inside [lo, hi], keeping every `every`-th
   * decade from the anchor. toPrecision tidies 3 × 0.1 into 0.3. */
  const inside = (subs, every) => {
    const values = [];
    for (let power = first; power <= last; power += 1) {
      if ((((power - anchor) % every) + every) % every !== 0) continue;
      subs.forEach((sub) => {
        const value = Number((sub * Math.pow(10, power)).toPrecision(12));
        if (value >= lo * (1 - 1e-9) && value <= hi * (1 + 1e-9)) values.push(value);
      });
    }
    return values;
  };
  if (inside(LOG_LADDERS[0], 1).length < 2) return niceTicks(lo, hi, target);
  for (const subs of LOG_LADDERS) {
    const values = inside(subs, 1);
    if (values.length <= target) return values;
  }
  /* Thinning whole decades ends: once `every` exceeds the number of decades,
   * at most one multiple of it is left, and `target` is at least 2. */
  for (let every = 2; ; every += 1) {
    const values = inside([1], every);
    if (values.length <= Math.max(2, target)) return values;
  }
}

/**
 * A heatmap tick label: up to three significant digits and no padding zeros
 * ("4", "0.2", "10.5", "1,500"). An axis's two ends are the data's own
 * values rather than steps of a ladder, so the step-based decimals of the
 * other panels' ticks do not apply, and fmt's fixed decimals ("4.00") would
 * set the round values between them apart.
 */
function heatTickText(value) {
  if (value === 0) return '0';
  if (Math.abs(value) >= 999.5) return minus(groupThousands(fixedHalfEven(value, 0)));
  return minus(significantHalfEven(value, 3));
}

/**
 * The labelled ticks of one heatmap axis, as [{value, at, text}] sorted
 * along the axis; `at` is `place(value)`, pixels from the axis's start.
 *
 * Both ends are labelled with their own values: the map's extent is data —
 * the axis ends where the cells end — and a reader must not have to
 * extrapolate along a log scale to find it. Round values between them are
 * then added from the start of the axis on, each only if its label keeps
 * clear of every label already placed; `extent(text)` is how much of the
 * axis a label takes up. So an end label is never dropped, and no two
 * labels touch.
 */
function heatTicks(axis, place, extent, target) {
  const GAP = 6;
  const tick = (value) => ({ value: value, at: place(value), text: heatTickText(value) });
  const placed = [tick(axis.lo), tick(axis.hi)];
  const round = axis.log ? logTicks(axis.lo, axis.hi, target) : niceTicks(axis.lo, axis.hi, target);
  round.forEach((value) => {
    const candidate = tick(value);
    const clear = placed.every((other) =>
      Math.abs(candidate.at - other.at) >= (extent(candidate.text) + extent(other.text)) / 2 + GAP);
    if (clear) placed.push(candidate);
  });
  return placed.sort((a, b) => a.at - b.at);
}

/* How many round values an axis of `length` pixels is offered: one per
 * `spacing` pixels, at least 2 and at most 8. */
const tickTarget = (length, spacing) => Math.max(2, Math.min(8, Math.floor(length / spacing)));

/**
 * The colour range and what fell outside it.
 *
 * `lo`/`hi` are the colourbar's ends: `vmin`, or 0 when the payload gives
 * none (the scale every heatmap had before vmin existed), and `vmax`.
 * `below`/`above` count the cells past each end across every map, with the
 * most extreme value past it. A cell past an end is drawn in that end's
 * colour and would pass for it, so the page says how many there are and how
 * far they went rather than clipping them in silence.
 */
function heatRange(maps, data) {
  const range = {
    lo: given(data.vmin) ? data.vmin : 0,
    hi: data.vmax || 0,
    below: 0,
    above: 0,
    lowest: Infinity,
    highest: -Infinity,
  };
  maps.forEach((one) => one.matrix.forEach((row) => row.forEach((value) => {
    if (value === null || value === undefined) return;
    if (value < range.lo) {
      range.below += 1;
      range.lowest = Math.min(range.lowest, value);
    } else if (value > range.hi) {
      range.above += 1;
      range.highest = Math.max(range.highest, value);
    }
  })));
  return range;
}

/** A value's place on the colour scale, 0 at the bottom of the range and 1
 *  at its top. With no vmin this is value / vmax, as it always was. */
function heatShare(range, value) {
  return (value - range.lo) / Math.max(range.hi - range.lo, 1e-9);
}

/** "3 cells", "1 cell". */
const cellCount = (n) => n + (n === 1 ? ' cell' : ' cells');

/**
 * The hover readout's head: where the cell is.
 *
 * A heatmap that names its axes gets each coordinate with the unit it gives
 * for that axis, and a bare number where it gives none. One that names
 * neither keeps the 2.7 readout, which wrote "dva" after both coordinates
 * whenever the map had an x_label: receptive-field maps are in degrees and
 * rely on it.
 */
function heatHead(data, xAxis, yAxis, r, c) {
  if (!namesItsAxes(data)) {
    return fmt(xAxis.centre(c)) + ', ' + fmt(yAxis.centre(r)) + ' ' + (data.x_label ? 'dva' : '');
  }
  return withUnit(fmt(xAxis.centre(c)), data.x_unit || '') + ', ' +
    withUnit(fmt(yAxis.centre(r)), data.y_unit || '');
}

/** A table column's head with its unit, once: "Speed (dva/s)". A title that
 *  already ends with that unit keeps it as it is. */
function headWithUnit(label, unit) {
  if (!unit) return label;
  const suffix = '(' + unit + ')';
  return String(label).trim().endsWith(suffix) ? label : label + ' ' + suffix;
}

/**
 * Draw one map's axes: two spines along its left and bottom edges, outward
 * ticks at the labelled values, and their labels. `box` is the map's place
 * on the page and the two pixels-per-unit scales its cells were drawn with,
 * so a tick lands exactly on the cell edge carrying its value.
 */
function drawHeatAxes(svg, xAxis, yAxis, box) {
  const { x0, y1, mapW, mapH, sx, sy } = box;
  svgEl('line', { x1: x0, x2: x0, y1: y1 - mapH, y2: y1, class: 'spine' }, svg);
  svgEl('line', { x1: x0, x2: x0 + mapW, y1: y1, y2: y1, class: 'spine' }, svg);
  const xTicks = heatTicks(xAxis, (v) => (xAxis.t(v) - xAxis.t0) * sx,
    (text) => textWidth(text), tickTarget(mapW, 60));
  xTicks.forEach((tick) => {
    const x = x0 + tick.at;
    svgEl('line', { x1: x, x2: x, y1: y1, y2: y1 + 5, class: 'tick-mark' }, svg);
    svgEl('text', { x: x, y: y1 + 16, class: 'tick-text', 'text-anchor': 'middle' }, svg)
      .textContent = tick.text;
  });
  /* A y label's extent along its axis is the text's height, not its width. */
  const yTicks = heatTicks(yAxis, (v) => (yAxis.t(v) - yAxis.t0) * sy, () => 11, tickTarget(mapH, 40));
  yTicks.forEach((tick) => {
    const y = y1 - tick.at;
    svgEl('line', { x1: x0 - 5, x2: x0, y1: y, y2: y, class: 'tick-mark' }, svg);
    svgEl('text', { x: x0 - 9, y: y + 4, class: 'tick-text', 'text-anchor': 'end' }, svg)
      .textContent = tick.text;
  });
}

/**
 * One or many cell maps on a shared colour scale — a receptive-field panel,
 * or any other quantity on a grid of cells.
 *
 * `data.maps` is [{name, matrix, centroid?}] with matrix[row][col], row 0
 * the BOTTOM row (y ascending, matching y_edges — the same y-up convention
 * every spatial panel keeps); a null cell means "not measured yet" and is
 * drawn muted, never as zero. All maps share x_edges/y_edges (real units),
 * the colour range and one colourbar.
 *
 * A payload that gives x_scale/y_scale ("linear" or "log") gets real axes:
 * ticks and labels from its edges, and the axis titles. Cells keep the
 * data's aspect ratio when both axes are linear and give the same unit — a
 * degree up must be as long as a degree across, or a receptive field's
 * shape lies — and are drawn square otherwise, where the two axes share no
 * length to keep. docs/live_monitor.md, "The heatmap form", has the whole
 * form; a payload with none of the newer fields draws exactly as in 2.7.
 */
function drawHeatmap(legendHost, host, data) {
  const maps = (data.maps || []).filter((m) => m.matrix && m.matrix.length);
  if (!maps.length) return drawEmpty(host, 'No map yet');
  const xEdges = data.x_edges || [];
  const yEdges = data.y_edges || [];
  const rows = maps[0].matrix.length;
  const cols = maps[0].matrix[0].length;
  if (xEdges.length !== cols + 1 || yEdges.length !== rows + 1) {
    return drawEmpty(host, 'Malformed map: edges do not match the matrix');
  }
  const problem = heatProblem(data);
  if (problem) return drawEmpty(host, 'Malformed map: ' + problem);

  const axes = given(data.x_scale);
  const xAxis = heatAxis(xEdges, data.x_scale);
  const yAxis = heatAxis(yEdges, data.y_scale);
  const equalAspect = !xAxis.log && !yAxis.log && (data.x_unit || '') === (data.y_unit || '');
  const range = heatRange(maps, data);

  const width = host.clientWidth || 380;
  const height = chartHeight(width, host);
  const svg = svgEl('svg', { width: width, height: height }, host);
  const stops = heatStops();

  /* The colourbar takes a fixed strip at the bottom; the maps tile the rest
   * in a near-square grid, each with a small title above it. With axes, the
   * two axis titles take a row below the grid and a column left of it, and
   * each tile keeps room for its tick labels. */
  const barH = 34;
  const xTitleH = axes && data.x_label ? 16 : 0;
  const yTitleW = axes && data.y_label ? 18 : 0;
  const tileCols = maps.length === 1 ? 1 : (width >= 560 && maps.length > 4 ? 3 : 2);
  const tileRows = Math.ceil(maps.length / tileCols);
  const tileW = (width - 8 - yTitleW) / tileCols;
  const tileH = (height - barH - 6 - xTitleH) / tileRows;
  const titleH = 15;

  let tickLeft = 0;
  let tickRight = 0;
  let tickBottom = 0;
  if (axes) {
    /* The y labels' width decides the left margin, before the map's height
     * is known; the labels for the tile's whole height are a close upper
     * bound on the ones the map ends up with. */
    const room = tileH - titleH - 8 - 19;
    const estimate = heatTicks(yAxis, (v) => ((yAxis.t(v) - yAxis.t0) / yAxis.span) * room,
      () => 11, tickTarget(room, 40));
    tickLeft = 5 + 4 + Math.max(...estimate.map((tick) => textWidth(tick.text)));
    tickBottom = 19;
    /* The last x label is centred on the map's right edge: half of it
     * hangs past the map. */
    tickRight = Math.ceil(textWidth(heatTickText(xAxis.hi)) / 2);
  }
  const extent = { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity };

  maps.forEach((one, index) => {
    const tx = 4 + yTitleW + (index % tileCols) * tileW;
    const ty = (Math.floor(index / tileCols)) * tileH;
    /* Fit the map into the tile, centred: at the data's own aspect, or
     * square when the axes share no unit of length. */
    const availW = tileW - 10 - tickLeft - tickRight;
    const availH = tileH - titleH - 8 - tickBottom;
    let sx;
    let sy;
    if (equalAspect) {
      sx = Math.min(availW / xAxis.span, availH / yAxis.span);
      sy = sx;
    } else {
      const side = Math.min(availW, availH);
      sx = side / xAxis.span;
      sy = side / yAxis.span;
    }
    const mapW = xAxis.span * sx;
    const mapH = yAxis.span * sy;
    const x0 = tx + tickLeft + (tileW - tickLeft - tickRight - mapW) / 2;
    const y1 = ty + titleH + (availH - mapH) / 2 + mapH;
    const xScale = (v) => x0 + (xAxis.t(v) - xAxis.t0) * sx;
    const yScale = (v) => y1 - (yAxis.t(v) - yAxis.t0) * sy;
    extent.left = Math.min(extent.left, x0);
    extent.right = Math.max(extent.right, x0 + mapW);
    extent.top = Math.min(extent.top, y1 - mapH);
    extent.bottom = Math.max(extent.bottom, y1);

    /* Over its own map; without axes the map is centred in its tile, and
     * the tile's middle is where 2.7 put the title. */
    svgEl('text', {
      x: axes ? x0 + mapW / 2 : tx + tileW / 2, y: ty + 11, class: 'tick-text', 'text-anchor': 'middle',
    }, svg).textContent = shown(one, 'name') || '';

    for (let r = 0; r < rows; r += 1) {
      for (let c = 0; c < cols; c += 1) {
        const value = one.matrix[r][c];
        const cellX = xScale(xEdges[c]);
        const cellY = yScale(yEdges[r + 1]);
        const colour = value === null ? 'var(--muted)' : heatColor(stops, heatShare(range, value));
        const cell = svgEl('rect', {
          x: cellX,
          y: cellY,
          width: Math.max(0.5, xScale(xEdges[c + 1]) - cellX),
          height: Math.max(0.5, yScale(yEdges[r]) - cellY),
          style: value === null ? 'fill:var(--muted);fill-opacity:0.12' : 'fill:' + colour,
        }, svg);
        cell.classList.add('hit');
        const head = heatHead(data, xAxis, yAxis, r, c);
        cell.addEventListener('pointermove', (event) => {
          const rect = svg.getBoundingClientRect();
          const readout = [{
            name: data.value_label || 'value',
            value: value === null ? 'not probed yet' : fmt(value),
            color: colour,
          }];
          /* A cell past an end of the colour range shares that end's
           * colour; the readout says which it really is. */
          if (value !== null && value < range.lo) {
            readout.push({ value: 'below the colour range', name: 'drawn as ' + fmt(range.lo) });
          } else if (value !== null && value > range.hi) {
            readout.push({ value: 'above the colour range', name: 'drawn as ' + fmt(range.hi) });
          }
          if (data.flashes && data.flashes[r]) {
            readout.push({ name: 'flashes', value: String(data.flashes[r][c]) });
          }
          if (one.name) readout.push({ name: 'Map', value: shown(one, 'name') });
          showTip(host, event.clientX - rect.left, event.clientY - rect.top, head, readout);
        });
        cell.addEventListener('pointerleave', () => hideTip(host));
      }
    }

    /* The origin, when it is inside the mapped extent: a spatial map with
     * its fixation point unmarked makes the reader count cells. (Never on a
     * log axis, whose edges are all above 0.) */
    if (xEdges[0] < 0 && xEdges[cols] > 0) {
      svgEl('line', {
        x1: xScale(0), x2: xScale(0), y1: yScale(yEdges[rows]), y2: yScale(yEdges[0]),
        class: 'rule',
      }, svg);
    }
    if (yEdges[0] < 0 && yEdges[rows] > 0) {
      svgEl('line', {
        x1: xScale(xEdges[0]), x2: xScale(xEdges[cols]), y1: yScale(0), y2: yScale(0),
        class: 'rule',
      }, svg);
    }

    /* The map's estimated centre, same summary mark as the scatter's mean.
     * A centre with no place on a log axis (at or below 0) is left out. */
    if (one.centroid && isFinite(one.centroid[0])) {
      const mx = xScale(one.centroid[0]);
      const my = yScale(one.centroid[1]);
      if (isFinite(mx) && isFinite(my)) {
        const diamond = 'M' + mx + ',' + (my - 5) + 'L' + (mx + 5) + ',' + my +
                        'L' + mx + ',' + (my + 5) + 'L' + (mx - 5) + ',' + my + 'Z';
        svgEl('path', {
          d: diamond,
          style: 'fill:var(--surface);stroke:var(--ink);stroke-width:1.4',
        }, svg);
      }
    }

    if (axes) drawHeatAxes(svg, xAxis, yAxis, { x0: x0, y1: y1, mapW: mapW, mapH: mapH, sx: sx, sy: sy });
  });

  /* The axis titles, once for the whole plate: every map shares the same
   * axes, and a title per map would repeat itself in every tile. */
  if (axes && data.x_label) {
    svgEl('text', {
      x: (extent.left + extent.right) / 2, y: extent.bottom + tickBottom + 14,
      class: 'axis-text', 'text-anchor': 'middle',
    }, svg).textContent = data.x_label;
  }
  if (axes && data.y_label) {
    const x = extent.left - tickLeft - 8;
    const y = (extent.top + extent.bottom) / 2;
    svgEl('text', {
      x: x, y: y, class: 'axis-text', 'text-anchor': 'middle', transform: 'rotate(-90 ' + x + ' ' + y + ')',
    }, svg).textContent = data.y_label;
  }

  /* One colourbar for every map — a shared scale is the whole point of
   * small multiples, and each map carrying its own would quietly break it. */
  const gradientId = 'heat-' + Math.random().toString(36).slice(2, 8);
  const defs = svgEl('defs', {}, svg);
  const gradient = svgEl('linearGradient', { id: gradientId, x1: 0, x2: 1, y1: 0, y2: 0 }, defs);
  stops.forEach((stop, index) => {
    svgEl('stop', {
      offset: (100 * index / (stops.length - 1)) + '%',
      'stop-color': 'rgb(' + stop.join(',') + ')',
    }, gradient);
  });
  const barY = height - barH + 6;
  const barX0 = Math.max(60, width * 0.25);
  const barX1 = width - Math.max(60, width * 0.25);
  svgEl('rect', {
    x: barX0, y: barY, width: Math.max(10, barX1 - barX0), height: 8, rx: 3,
    style: 'fill:url(#' + gradientId + ')',
  }, svg);
  /* An arrow-head at each end some cells went past, in that end's colour —
   * the colourbar's way of saying "and beyond", as printed colourbars do.
   * It overlaps the bar's rounded corner, and pushes the end's number out
   * by its own length. */
  const CAP = 7;
  const lowColour = 'rgb(' + stops[0].join(',') + ')';
  const highColour = 'rgb(' + stops[stops.length - 1].join(',') + ')';
  if (range.below) {
    svgEl('path', {
      d: 'M' + (barX0 + 3) + ',' + barY + 'L' + (barX0 - CAP) + ',' + (barY + 4) +
         'L' + (barX0 + 3) + ',' + (barY + 8) + 'Z',
      class: 'out-of-range', style: 'fill:' + lowColour,
    }, svg);
  }
  if (range.above) {
    svgEl('path', {
      d: 'M' + (barX1 - 3) + ',' + barY + 'L' + (barX1 + CAP) + ',' + (barY + 4) +
         'L' + (barX1 - 3) + ',' + (barY + 8) + 'Z',
      class: 'out-of-range', style: 'fill:' + highColour,
    }, svg);
  }
  svgEl('text', {
    x: barX0 - 6 - (range.below ? CAP : 0), y: barY + 8, class: 'tick-text', 'text-anchor': 'end',
  }, svg).textContent = fmt(range.lo);
  svgEl('text', {
    x: barX1 + 6 + (range.above ? CAP : 0), y: barY + 8, class: 'tick-text',
  }, svg).textContent = fmt(range.hi);
  /* With axes, the axis titles are on the axes; without, the colourbar's
   * caption is the only place that names them. */
  svgEl('text', {
    x: (barX0 + barX1) / 2, y: barY + 22, class: 'axis-text', 'text-anchor': 'middle',
  }, svg).textContent = axes
    ? (data.value_label || '')
    : (data.value_label || '') + (data.x_label ? ' · ' + data.x_label + ' / ' + (data.y_label || '') : '');

  const entries = [];
  if (maps.some((one) => one.centroid)) {
    entries.push(
      { name: 'unprobed cell', color: 'var(--muted)', shape: 'box' },
      { name: 'estimated centre', color: 'var(--ink-2)', shape: 'diamond' },
    );
  }
  /* The words for the colourbar's arrow-heads: how many cells went past
   * each end, and how far. */
  if (range.below) {
    entries.push({
      name: cellCount(range.below) + ' below the colour range (lowest ' + fmt(range.lowest) + ')',
      color: lowColour, shape: 'below',
    });
  }
  if (range.above) {
    entries.push({
      name: cellCount(range.above) + ' above the colour range (highest ' + fmt(range.highest) + ')',
      color: highColour, shape: 'above',
    });
  }
  if (entries.length) drawLegend(legendHost, entries);
}

/** One number is one number. A single scalar drawn as a one-bar bar chart
 *  tells the reader nothing the digits don't, and spends a panel doing it. */
function drawStat(legendHost, host, data) {
  const tile = htmlEl('div', 'stat-tile', null, host);
  tile.style.height = chartHeight(host.clientWidth || 380, host) + 'px';
  /* The same status vocabulary the stats strip uses ("critical"), so a
   * calibration that failed or a drift correction that was refused is red
   * in the tile, not only in its wording. */
  if (data.status) tile.dataset.status = data.status;
  htmlEl('div', 'tile-value', data.value + (data.unit ? ' ' + data.unit : ''), tile);
  htmlEl('div', 'tile-label', data.label, tile);
  if (data.secondary) htmlEl('div', 'tile-secondary', data.secondary, tile);
}

/**
 * A camera image — the eye tracker's view of the eye, for checking that the
 * pupil is in the frame, in focus and lit before a calibration is started.
 *
 * The session sends one grayscale byte per pixel, base64-encoded, so the
 * page needs no image codec: the bytes go straight into a canvas. The canvas
 * keeps the image's own pixel size and is scaled by CSS to the card's width;
 * the experimenter needs a big picture, not a faithful one. A saved copy
 * carries no pixels at all (a photograph of the subject does not belong in
 * figures/), and says so in place of the picture.
 */
function drawImage(legendHost, host, data) {
  /* A live camera sends its frames on their own channel (cameraLoop), and the
   * state says only that it streams: the picture is the newest frame that
   * came, drawn at once so a rebuilt panel never blanks. */
  if (data.stream) return drawCameraStream(legendHost, host, data);
  /* The reason there is no picture is the panel's note, which buildPanel
   * already prints under the plot; the placeholder does not repeat it. */
  if (!data.pixels) return drawEmpty(host, 'No image');
  const width = data.width | 0;
  const height = data.height | 0;
  let bytes;
  try {
    bytes = Uint8Array.from(atob(data.pixels), (ch) => ch.charCodeAt(0));
  } catch (error) {
    return drawEmpty(host, 'Malformed image: pixels are not base64');
  }
  if (width <= 0 || height <= 0 || bytes.length !== width * height) {
    return drawEmpty(host, 'Malformed image: ' + bytes.length + ' bytes for ' +
      width + '\u00d7' + height + ' pixels');
  }
  const canvas = cameraBox(legendHost, host, data);
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext('2d');
  const image = context.createImageData(width, height);
  /* Grey in, RGBA out: the same byte on the three colour channels and an
   * opaque alpha, one pixel at a time. */
  for (let i = 0; i < bytes.length; i += 1) {
    image.data[4 * i] = bytes[i];
    image.data[4 * i + 1] = bytes[i];
    image.data[4 * i + 2] = bytes[i];
    image.data[4 * i + 3] = 255;
  }
  context.putImageData(image, 0, 0);
  /* The eyes the tracker found in this picture came with it in the state. */
  drawCameraEyes(canvas, data.eyes);
  drawCameraSetup(host, data);
  drawCameraAlert(host, data);
}

/**
 * The panel's alert, when it has one: the tracker's sentence that no eye is
 * in the image, in the critical colour.
 *
 * Always drawn BELOW the picture and the controls, never above or over them.
 * Above, it pushed both down each time the eye was lost and back up when it
 * was found, and the iris size control moved out from under the pointer.
 * Over the picture, it hid the part of the image the experimenter was
 * searching for the eye in. Below, it moves only the lines under it.
 */
function drawCameraAlert(host, data) {
  if (data.alert) htmlEl('div', 'camera-alert', data.alert, host);
}

/**
 * The box a camera picture sits in, and the canvas inside it.
 *
 * Two things share the box: the canvas, and an SVG the same size laid over
 * it for the eye markers. Only the canvas takes up room, so markers that
 * come and go as an eye is lost and found change the height of nothing.
 *
 * A panel whose tracker marks the eyes (`marks_eyes`) also says, in its
 * legend slot, what the circle is, and whose left and right L and R are when
 * the session says they are not the subject's (`eye_names_note`).
 */
function cameraBox(legendHost, host, data) {
  const box = htmlEl('div', 'camera-box', null, host);
  const canvas = htmlEl('canvas', 'camera', null, box);
  /* Stretched with the canvas (preserveAspectRatio none), so a position in
   * image px lands on that pixel of the picture whatever the card's width. */
  svgEl('svg', { class: 'camera-eyes', preserveAspectRatio: 'none', 'aria-hidden': 'true' }, box);
  if (data.marks_eyes) {
    const legend = htmlEl('div', 'legend', null, legendHost);
    const item = htmlEl('span', null, null, legend);
    htmlEl('i', 'ring', null, item).style.borderColor = 'var(--eye-marker)';
    htmlEl('span', null, 'The iris the tracker is looking for, drawn on each pupil it found', item);
    /* What the small mark is, on a tracker that reads the corneal reflection. */
    if (data.marks_reflections) {
      const glint = htmlEl('span', null, null, legend);
      htmlEl('i', 'glint', null, glint);
      htmlEl('span', null, 'Corneal reflection the tracker took; a dashed circle has none', glint);
    }
    /* Whose L and R: said only when they are the camera's sides, not the
     * subject's eyes (a TRACKPixx3 whose rig file does not say which is which). */
    if (data.eye_names_note) htmlEl('span', 'camera-eye-names', data.eye_names_note, legend);
  }
  return canvas;
}

/**
 * Draw the eyes the tracker found over a camera picture: for each, a circle
 * of the iris size it is looking for, centred on the pupil it found, a small
 * cross on that centre, and L or R beside it.
 *
 * `eyes` is a list of {eye, x, y, iris_px} in the picture's own px. An empty
 * list clears the markers (the tracker looked and found no eye). So does a
 * missing one (this tracker does not say where the eyes are): the picture is
 * then drawn alone.
 */
function drawCameraEyes(canvas, eyes) {
  const svg = canvas.parentElement.querySelector('svg.camera-eyes');
  if (!svg) return;
  svg.replaceChildren();
  /* The picture's px are the drawing's units. */
  svg.setAttribute('viewBox', '0 0 ' + canvas.width + ' ' + canvas.height);
  /* Sized from the picture so they read the same on a small frame and a
   * large one: the cross's arm and the letter's height, in picture px. */
  const arm = Math.max(2, canvas.height / 40);
  const letter = Math.max(6, canvas.height / 12);
  (eyes || []).forEach((eye) => {
    const radius = eye.iris_px / 2;
    /* Three states: no eye has no circle; a pupil whose corneal reflection
     * the tracker reports has a solid one and a mark on the reflection; a
     * pupil without one has a dashed circle. `reflection` is absent from a
     * tracker that does not read it, and the circle is then solid as before. */
    const noReflection = eye.reflection === null;
    svgEl('circle', { class: 'camera-eye' + (noReflection ? ' camera-eye-no-reflection' : ''), cx: eye.x, cy: eye.y, r: radius }, svg);
    if (Array.isArray(eye.reflection)) {
      const [gx, gy] = eye.reflection;
      const half = arm * 0.7;
      svgEl('rect', {
        class: 'camera-reflection', x: gx - half, y: gy - half, width: 2 * half, height: 2 * half,
        transform: 'rotate(45 ' + gx + ' ' + gy + ')',
      }, svg);
    }
    svgEl('line', { class: 'camera-eye', x1: eye.x - arm, y1: eye.y, x2: eye.x + arm, y2: eye.y }, svg);
    svgEl('line', { class: 'camera-eye', x1: eye.x, y1: eye.y - arm, x2: eye.x, y2: eye.y + arm }, svg);
    /* Above the circle, or below it when the circle reaches the top edge
     * and a letter above would be cut off. */
    const above = eye.y - radius - letter * 0.3;
    const label = svgEl('text', {
      class: 'camera-eye-label',
      x: eye.x,
      y: above - letter > 0 ? above : eye.y + radius + letter,
      'font-size': letter,
      'text-anchor': 'middle',
    }, svg);
    label.textContent = eye.eye === 'left' ? 'L' : eye.eye === 'right' ? 'R' : String(eye.eye);
  });
}

/* ------------------------------------------------------------------ */
/* Live camera stream                                                  */
/* ------------------------------------------------------------------ */

/* The newest frame from the camera channel. Kept so a panel rebuilt by a
 * state update shows the image at once instead of waiting for the next frame. */
let cameraFrame = null;
/* That frame's number: the server answers with the first frame after it. */
let cameraSeq = 0;
/* The camera panel's note: when this tracker's image is live (state). */
let cameraNote = '';
/* When recent frames arrived, for the rate printed under the image. */
const cameraArrivals = [];
/* Why frames are not arriving, when they are not; empty while all is well. */
let cameraProblem = '';
let cameraPaintQueued = false;

/** The canvas a streamed camera panel draws into, the tracker settings it
 *  offers, its alert, and the line that says whether the image is live.
 *
 *  In that order, on purpose: the controls come straight after the picture,
 *  whose height is fixed by its shape, so nothing above them changes height
 *  while somebody is pressing them. The alert comes and goes, and the line's
 *  text changes (in a narrow card a longer text takes a second line), so
 *  both are under the controls. */
function drawCameraStream(legendHost, host, data) {
  /* A session that sends the camera setup gets the image beside its
   * controls; one from before it is drawn as it always was. */
  if (data.setup) return drawCameraSetupLayout(legendHost, host, data);
  const canvas = cameraBox(legendHost, host, data);
  canvas.dataset.stream = '1';
  drawTrackerControls(host, data);
  drawCameraSetup(host, data);
  drawCameraAlert(host, data);
  htmlEl('div', 'camera-live', null, host);
  paintCamera();
}

/** The camera set-up's quiet lines, under the controls: the search limits
 *  the camera holds and a rig that names no species; on a still image, the
 *  grey levels and the illuminator note before them. */
function drawCameraSetup(host, data) {
  /* A still image has no controls to stand beside: the grey levels and the
   * illuminator note are then the first of these lines. */
  if (!data.stream) {
    if (data.shows_grey) drawGreyLevels(host, data);
    if (data.illuminator_note) htmlEl('div', 'camera-setup-note illuminator-note', data.illuminator_note, host);
  }
  if (data.search_limits_note) htmlEl('div', 'camera-setup-note', data.search_limits_note, host);
  if (data.species_note) htmlEl('div', 'camera-setup-note', data.species_note, host);
}

/** What goes with the iris size control: the suggested size with a button
 *  that applies it, the one line of guidance, and a quiet note when the held
 *  value is far from the suggestion. Nothing is sent without the button. */
function drawIrisSuggestion(host, control, suggestion, live) {
  const box = htmlEl('div', 'iris-suggestion', null, host);
  const line = htmlEl('div', 'iris-suggestion-line', null, box);
  htmlEl('span', null, suggestion.text, line);
  if (Number.isInteger(suggestion.px)) {
    const apply = htmlEl('button', 'iris-suggestion-apply', 'Apply ' + suggestion.px + ' px', line);
    apply.type = 'button';
    apply.disabled = !live;
    apply.onclick = () => { if (live) sendTrackerSetting(control, suggestion.px); };
  }
  if (suggestion.guidance) htmlEl('div', 'iris-guidance', suggestion.guidance, box);
  if (suggestion.note) htmlEl('div', 'iris-note', suggestion.note, box);
}

/**
 * A row per tracker setting the panel offers (iris size, IR intensity, pupil
 * threshold): its label, a − and a + that step it, the value itself to type
 * into, and its unit. A setting whose 0 has a name (the pupil threshold's
 * automatic) gets a button for it, and its 0 shows as that name. Live only
 * while the session is paused or a procedure runs, the two states in which the
 * server passes a setting on; the saved copy shows it inert.
 */
function drawTrackerControls(host, data) {
  const live = trackerControlsLive();
  (data.controls || []).forEach((control) => drawTrackerControl(host, data, control, live));
}

/** Whether the server passes a tracker request on now: paused or in a procedure. */
function trackerControlsLive() {
  return STATIC_STATE === null && !!state &&
    (state.status === 'paused' || state.status === 'calibrating');
}

const NOTED_SETTINGS = ['iris_size_px', 'led_intensity', 'pupil_threshold'];

/** One numeric setting's row (drawTrackerControls), and what goes with it. */
function drawTrackerControl(host, data, control, live) {
  {
    const row = htmlEl('div', 'tracker-control', null, host);
    htmlEl('span', 'tracker-control-label', control.label, row);
    /* A setting with a coarse step (the iris size: 10 beside 2) gets a
     * second pair of buttons outside the fine ones. */
    const coarse = control.coarse_step;
    const farDown = coarse ? htmlEl('button', 'tracker-control-coarse', '−' + coarse, row) : null;
    const down = htmlEl('button', null, '−', row);
    const input = htmlEl('input', null, null, row);
    const up = htmlEl('button', null, '+', row);
    const farUp = coarse ? htmlEl('button', 'tracker-control-coarse', '+' + coarse, row) : null;
    htmlEl('span', null, control.unit, row);
    let auto = null;
    if (control.zero_label) {
      auto = htmlEl('button', 'tracker-control-auto', control.zero_label, row);
      auto.type = 'button';
      auto.title = control.label + ': let the tracker choose (' + control.zero_label + ')';
      auto.classList.toggle('active', control.value === 0);
      auto.onclick = () => { if (live) sendTrackerSetting(control, 0); };
      /* 0 is the named mode; the box stays empty instead of showing a bare 0. */
      if (control.value === 0) input.placeholder = control.zero_label;
    }
    if (control.value === null || control.value === undefined) input.placeholder = 'device';
    down.type = 'button';
    up.type = 'button';
    input.type = 'number';
    input.min = control.min;
    input.max = control.max;
    /* Any whole number can be typed: with the buttons' step here, a browser
     * marks every value off min + n * step (90 for min 1, step 2) invalid. */
    input.step = Number.isInteger(control.step) ? 1 : control.step;
    input.value = control.value === null || control.value === undefined ||
      (control.zero_label && control.value === 0) ? '' : control.value;
    input.dataset.setting = control.setting;
    const step = (delta) => {
      if (!live) return;
      const value = Number(input.value) + delta;
      /* Shown at once, so a second press steps on from this value and not
       * from the one the session last published. The next state says what
       * the device really holds, and replaces it. */
      if (Number.isInteger(value) && value >= control.min && value <= control.max) {
        input.value = value;
      }
      sendTrackerSetting(control, value);
    };
    /* A button acts when it is pressed, not when it is released. The page
     * rebuilds every panel on each state the session publishes, about once a
     * second while paused and at once after a setting changes. A press whose
     * release came after such a rebuild landed on a button that was no longer
     * on the page, and the browser then reports no click at all: steps went
     * missing while the button was being pressed repeatedly. `click` is kept
     * for the keyboard (Enter or Space on a focused button), which reports
     * no press; its `detail` is 0 there and the count of presses for a mouse. */
    const wire = (button, delta) => {
      button.onpointerdown = (event) => { if (event.button === 0) step(delta); };
      button.onclick = (event) => { if (!event.detail) step(delta); };
    };
    wire(down, -control.step);
    wire(up, control.step);
    if (coarse) {
      farDown.type = 'button';
      farUp.type = 'button';
      wire(farDown, -coarse);
      wire(farUp, coarse);
    }
    input.onchange = () => sendTrackerSetting(control, Number(input.value));
    [farDown, down, input, up, farUp, auto].forEach((element) => { if (element) element.disabled = !live; });
    /* What is said under these three settings comes and goes with the
     * image and the value (a suggestion once a pupil is measured, a note
     * while the illuminator is off its mark), so each has room of one
     * height that is there with nothing in it (.tracker-note-room). */
    const room = NOTED_SETTINGS.includes(control.setting) ? htmlEl('div', 'tracker-note-room', null, host) : null;
    if (room) {
      room.dataset.setting = control.setting;
      room.dataset.keepScroll = 'tracker-note-' + control.setting;
    }
    if (control.setting === 'iris_size_px' && data.iris_suggestion) {
      drawIrisSuggestion(room, control, data.iris_suggestion, live);
    }
    if (control.setting === 'led_intensity' && data.illuminator_note) {
      htmlEl('div', 'camera-setup-note illuminator-note', data.illuminator_note, room);
    }
    if (control.setting === 'pupil_threshold' && data.shows_grey) drawGreyLevels(room, data);
  }
}

/* Whether the panel's eye names are the sides of the camera image (the rig
 * does not say which subject eye is which): the grey levels then say so. */
let greyNamesCamera = false;

/** The words for a frame's grey levels: per eye "left pupil N · iris M" under
 *  the name its marker has (the camera's side where the panel says so), then
 *  the image mean. A level the frame has no pixel for is a dash. */
function greyLevelsText(grey) {
  if (!grey) return 'Grey levels: no frame yet';
  const level = (value) => (typeof value === 'number' ? String(Math.round(value)) : '–');
  const whose = greyNamesCamera ? "camera's " : '';
  const parts = (grey.eyes || []).map((eye) =>
    whose + eye.eye + ' pupil ' + level(eye.pupil) + ' · iris ' + level(eye.iris));
  if (!parts.length) parts.push('no eye found');
  parts.push('image mean ' + level(grey.mean));
  return parts.join('   ');
}

/** The grey levels beside the pupil threshold, and the line that says what
 *  they are. A streamed frame brings its own levels (paintCamera fills the
 *  line in); a frame sent in the state carries them in `data.grey`. */
function drawGreyLevels(host, data) {
  greyNamesCamera = Boolean(data.eye_names_note);
  const line = htmlEl('div', 'grey-levels', greyLevelsText(data.grey || null), host);
  if (data.stream) {
    line.dataset.stream = '1';
    line.textContent = greyLevelsText(cameraFrame ? cameraFrame.grey : null);
  }
  if (data.threshold_note) htmlEl('div', 'camera-setup-note threshold-note', data.threshold_note, host);
}

/* ------------------------------------------------------------------ */
/* Camera setup                                                        */
/* ------------------------------------------------------------------ */

/* The setup the Camera panel last drew: the generation and phase a request
 * quotes, so the session can tell a click made under an older setup. */
let cameraSetup = null;
/* How the image is shown on this page only: the whole frame or one eye, and
 * how far zoomed. Nothing here reaches the tracker or the fit. */
const cameraView = { crop: 'full', zoom: 1, expanded: false };
/* The pointer action waiting for a click in the image, or null. */
let armedPointer = null;

/** A frame came within the last two seconds: only then is the image live. */
function cameraIsLive() {
  const now = performance.now();
  while (cameraArrivals.length && now - cameraArrivals[0] > 2000) cameraArrivals.shift();
  return Boolean(streams.camera && cameraFrame && cameraArrivals.length && !cameraProblem);
}

/** How old the frame on the page is, said beside the rate. A frame that is
 *  not live is named the last frame, never live. */
function cameraFrameAgeText() {
  if (!cameraFrame || !streams.camera) return '';
  const age = (performance.now() - cameraFrame.at) / 1000;
  if (cameraIsLive()) return ' · frame ' + age.toFixed(1) + ' s old';
  return ' · showing the last frame, ' + (age < 10 ? age.toFixed(1) : Math.round(age)) + ' s old';
}

/**
 * The Camera setup: the image, large, with the controls beside it (under it
 * in a narrow card), every control in the same place on every tracker.
 *
 *     ┌ view: Full Left Right · zoom ┐ ┌ Eye            ┐
 *     │                              │ │ Tracking       │
 *     │         camera image         │ │ Pupil fit      │
 *     │                              │ │ …              │
 *     └ live line ───────────────────┘ └ Advanced       ┘
 *     last results · what the tracker answered · alert
 *
 * The procedures themselves stay on the page's own Calibrate, Validate and
 * Drift check buttons; this shows what each last said.
 */
/* EyeLink actions come only from the current capability snapshot. Never send
 * an unknown key or reinterpret a missing readback as success. */
let eyeOpenUntil = 0;
let eyeDetails = '';
function eyeResultButtons(eye, entries) {
  const data = entries.filter(e => e !== eye && ['Calibration','Validation','Drift correction'].includes(e.title));
  const row = htmlEl('div', 'el-results', null, eye.card);
  for (const item of data) {
    const content = item.data;
    if (content.form === 'error' || content.alert) continue;
    if (content.form === 'empty') {
      item.card.hidden = true;
      continue;
    }
    const b = htmlEl('button', 'el-result-key', null, row);
    b.type = 'button';
    const open = eyeDetails === item.title;
    b.setAttribute('aria-expanded', String(open));
    htmlEl('span', '', item.title, b);
    let short = content.form === 'stat' ? String(content.value ?? '') : '';
    const stats = (content.stats || []).filter(v => /^(mean error|worst|verdict|missed|error|status)$/i.test(v.label));
    if (stats.length) short = stats.map(v => /verdict|status/i.test(v.label) ? v.value : v.label + ' ' + v.value).join(' · ');
    if (short) htmlEl('span','el-result-value',short,b);
    htmlEl('span','el-chevron',open ? '▴' : '▾',b);
    item.card.hidden = !open;
    b.onclick = () => { eyeDetails = open ? '' : item.title; render(); };
  }
  if (!row.children.length) row.hidden = true;
}

let eyeFrameFloor = -1;
let eyeStatusError = '';
function eyeButtons(layout, data) {
  const setup = data.setup;
  const panel = htmlEl('div', 'el-pad', null, layout);
  const items = (setup.slots || []).flatMap(slot => slot.entries || []);
  const known = items.find(a => a.name === 'inspected_view');
  const title = String(known && known.value || '');
  const active = trackerControlsLive();
  const usable = items.filter(a => active && a.kind === 'action' && !a.disabled_reason);
  const actions = new Set((state && state.controls && state.controls.available) || []);
  const row = htmlEl('div', 'el-keys', null, panel);
  const btn = (host, label, press, name) => {
    const b = htmlEl('button', 'el-key', label, host);
    b.type = 'button'; b.onclick = press; b.dataset.action = name;
    // Keep a state poll from replacing the button between pointerdown and click.
    b.onpointerdown = event => {
      if (!event.isPrimary || event.button !== 0) return;
      eyePress = true;
      const release = () => {
        window.removeEventListener('pointerup', release, true);
        window.removeEventListener('pointercancel', release, true);
        window.removeEventListener('blur', release);
        clearTimeout(timer);
        setTimeout(() => {
          eyePress = false;
          if (eyeRepaint) { eyeRepaint = false; render(); }
        }, 0);
      };
      const timer = setTimeout(release, 1200);
      window.addEventListener('pointerup', release, true);
      window.addEventListener('pointercancel', release, true);
      window.addEventListener('blur', release);
    };
    return b;
  };
  const open = usable.find(a => a.name === 'image_request');
  if (open) {
    const b = btn(row, 'Show camera', () => {
      if (eyeOpenUntil > performance.now()) return;
      eyeOpenUntil = performance.now() + 2000;
      eyeFrameFloor = cameraSeq;
      eyeStatusError = '';
      b.disabled = true; b.textContent = 'Opening…';
      sendCameraAction(open, null);
    }, 'image_request');
    b.classList.add('el-show');
    if (setup.phase === 'calibration') b.title = 'Leave targets and restart calibration from target 1';
  }
  if (actions.has('calibrate') && !open) btn(row, 'Calibrate', () => pressControl('calibrate'), 'calibrate').classList.add('el-show');
  if (actions.has('validate')) btn(row, 'Validate', () => pressControl('validate'), 'validate').classList.add('el-show');
  if (setup.phase === 'setup' && open && actions.has('resume')) btn(row, 'Start targets', () => pressControl('resume'), 'resume');
  if (setup.phase === 'calibration' && actions.has('resume')) btn(row, 'Take target', () => pressControl('resume'), 'resume');
  const next = usable.find(a => a.name === 'view_next');
  if (next) btn(row, 'Next view', () => sendCameraAction(next, null), next.name);
  const eye = /\b(RIGHT|LEFT)\b/i.exec(title);
  if (eye && active && setup.phase === 'setup') htmlEl('span', 'el-eye', eye[1].toLowerCase() + ' eye', row);
  for (const slot of setup.slots || []) {
    const entries = (slot.entries || []).filter(a => usable.includes(a) && !['image_request','view_next'].includes(a.name));
    if (!entries.length) continue;
    const group = htmlEl('div', 'el-group', null, panel);
    const pupil = slot.slot === 'pupil_threshold';
    const cr = slot.slot === 'cr_threshold';
    const label = pupil ? 'Pupil' : cr ? 'Corneal reflection' : slot.label;
    htmlEl('span', 'el-name', label, group);
    const v = pupil ? /\bP\s*=\s*(\d+)/i.exec(title) : cr ? /\bCR\s*=\s*(\d+)/i.exec(title) : null;
    if (pupil || cr) htmlEl('span', 'el-value', v ? v[1] : '·', group);
    const controls = htmlEl('div', 'el-keys', null, group);
    entries.sort((a,b) => Number(a.name.endsWith('_auto')) - Number(b.name.endsWith('_auto')));
    for (const a of entries) {
      const b = btn(controls, a.label, () => {
        if (a.pointer) { armedPointer = a; const c = document.querySelector('canvas.camera[data-setup]'); if (c) c.classList.add('armed'); }
        else sendCameraAction(a, null);
      }, a.name);
      b.setAttribute('aria-label', label + ' ' + a.label);
    }
  }
  if (setup.stale_fit) htmlEl('div', 'el-warn', 'Tracking changed. Recalibrate.', panel);
  const last = (setup.outcomes || []).slice(-1)[0];
  if (last && ['rejected','timed out'].includes(last.status)) htmlEl('div', 'el-warn', last.detail || last.line, panel);
  drawCameraAlert(panel, data);
  const err = htmlEl('div','el-error',eyeStatusError,panel);
  err.setAttribute('role','status');
}
function eyeRefresh(canvas, line) {
  const frame = canvas.parentElement.parentElement;
  const layout = frame.parentElement.parentElement;
  const setup = cameraSetup;
  const active = trackerControlsLive() && setup.phase === 'setup';
  const live = active && cameraIsLive() && cameraSeq > eyeFrameFloor;
  if (live) eyeOpenUntil = 0;
  const opening = trackerControlsLive() && !live && performance.now() < eyeOpenUntil;
  const show = layout.querySelector('.el-show[data-action="image_request"]');
  if (show) {
    show.disabled = live || opening;
    show.textContent = live ? 'Camera on' : opening ? 'Opening…' : 'Show camera';
  }
  const age = cameraFrame && Number.isFinite(cameraFrame.at) ? Math.max(0, Math.round(cameraFrameAge())) : null;
  const stale = cameraFrame && !live;
  canvas.dataset.live = live ? '1' : '0';
  staleBadge(canvas.parentElement, stale ? 'Last frame' + (age === null ? '' : ' · ' + age + ' s ago') : '');
  if (line) {
    line.dataset.live = String(live);
    line.textContent = cameraProblem || (live ? cameraRateText() : opening ? 'Opening…' :
      setup.phase === 'calibration' ? 'Targets active' : !streams.camera ? 'Camera off' : active && show ? 'Waiting for video' : 'Camera idle');
  }
}

function drawCameraSetupLayout(legendHost, host, data) {
  const setup = data.setup;
  cameraNote = typeof data.note === 'string' ? data.note : '';
  cameraSetup = setup;
  const layout = htmlEl('div', 'camera-setup', null, host);
  layout.dataset.expanded = String(cameraView.expanded);
  const picture = htmlEl('div', 'camera-setup-picture', null, layout);
  drawCameraViewBar(picture, layout);
  /* The frame is the room kept for the image, the same whatever arrives; the
   * box inside it is the image's own shape (fitCameraBox). */
  const frame = htmlEl('div', 'camera-frame', null, picture);
  const canvas = cameraBox(legendHost, frame, data);
  canvas.dataset.stream = '1';
  canvas.dataset.setup = '1';
  canvas.onclick = (event) => cameraImageClicked(canvas, event);
  htmlEl('div', 'camera-live', null, picture);
  if (setup.device === 'eyelink') {
    layout.classList.add('el-console');
    eyeButtons(layout, data);
  } else {
    drawCameraRecord(picture, data);
    drawCameraPanel(layout, data, true);
  }
  paintCamera();
}

/** The camera setup beside a panel that has no picture (the camera switched
 *  off): the controls keep their places. */
function drawCameraSetupOnly(host, data) {
  cameraSetup = data.setup;
  const layout = htmlEl('div', 'camera-setup', null, host);
  layout.dataset.expanded = 'true';
  if (data.setup.device === 'eyelink') {
    layout.classList.add('el-console');
    eyeButtons(layout, data);
    return;
  }
  drawCameraPanel(layout, data, false);
  drawCameraRecord(layout, data);
}

/** The controls' column: the title, the room kept for the stale-fit notice,
 *  and the ten places, which scroll inside the column when they are longer
 *  than it. Nothing in it changes the column's own size. */
function drawCameraPanel(layout, data, withNotes) {
  const setup = data.setup;
  const live = trackerControlsLive();
  const panel = htmlEl('div', 'camera-setup-panel', null, layout);
  htmlEl('div', 'camera-setup-title', 'Camera setup', panel);
  const stale = htmlEl('div', 'camera-setup-stale', setup.stale_fit || '', panel);
  stale.dataset.shown = String(Boolean(setup.stale_fit));
  if (setup.stale_fit) stale.title = setup.stale_fit;
  const slots = htmlEl('div', 'camera-slots', null, panel);
  slots.dataset.keepScroll = 'camera-slots';
  (setup.slots || []).forEach((slot) => drawCameraSlot(slots, data, slot, live));
  if (withNotes) drawCameraSetup(slots, data);
}

/** Under the image: what each procedure last said, what the tracker answered
 *  and the panel's alert, in a room of one height that scrolls inside. */
function drawCameraRecord(host, data) {
  const record = htmlEl('div', 'camera-record', null, host);
  record.dataset.keepScroll = 'camera-record';
  drawCameraAlert(record, data);
  drawCameraResults(record, data.setup);
  drawCameraOutcomes(record, data.setup);
}

/** Full, left or right, and the zoom: this page's view of the image only. */
function drawCameraViewBar(host, layout) {
  const bar = htmlEl('div', 'camera-view-bar', null, host);
  const label = htmlEl('span', 'camera-view-label', 'This page only', bar);
  label.title = 'The view: these change the picture on this page and nothing on the tracker';
  const pick = (label, change, active) => {
    const button = htmlEl('button', 'camera-view-button', label, bar);
    button.type = 'button';
    button.classList.toggle('active', active);
    button.onclick = () => {
      change();
      bar.querySelectorAll('button').forEach((node) => node.classList.toggle('active', node.isActive()));
      queueCameraPaint();
    };
    button.isActive = () => false;
    return button;
  };
  [['full', 'Full'], ['left', 'Left'], ['right', 'Right']].forEach(([crop, label]) => {
    const button = pick(label, () => {
      cameraView.crop = crop;
      if (crop === 'full') cameraView.zoom = 1;
      else if (cameraView.zoom < 2) cameraView.zoom = 2;
    }, cameraView.crop === crop);
    button.isActive = () => cameraView.crop === crop;
  });
  [1, 2, 3].forEach((zoom) => {
    const button = pick(zoom + '×', () => { cameraView.zoom = zoom; }, cameraView.zoom === zoom);
    button.isActive = () => cameraView.zoom === zoom;
  });
  /* The one thing here that changes the card's layout, and only when
   * pressed: the image over the controls, as wide as the card allows. */
  const expand = pick('Expand', () => {
    cameraView.expanded = !cameraView.expanded;
    if (layout) layout.dataset.expanded = String(cameraView.expanded);
    expand.textContent = cameraView.expanded ? 'Compact' : 'Expand';
    expand.setAttribute('aria-pressed', String(cameraView.expanded));
  }, cameraView.expanded);
  expand.classList.add('camera-view-expand');
  expand.textContent = cameraView.expanded ? 'Compact' : 'Expand';
  expand.setAttribute('aria-pressed', String(cameraView.expanded));
  expand.title = 'Show the image larger, over the controls (this page only)';
  expand.isActive = () => cameraView.expanded;
}

/* The shape of the room kept for the image (the CSS's .camera-frame). */
const CAMERA_FRAME_ASPECT = 4 / 3;

/** Where an image of `width` × `height` sits in the frame, in percent of the
 *  frame: as large as fits, its own shape, centred. Percentages, so the fit
 *  holds at any width of the frame without being measured again. */
function cameraFit(width, height) {
  if (!(width > 0 && height > 0)) return { left: 0, top: 0, width: 100, height: 100 };
  const aspect = width / height;
  const w = aspect >= CAMERA_FRAME_ASPECT ? 100 : 100 * aspect / CAMERA_FRAME_ASPECT;
  const h = aspect >= CAMERA_FRAME_ASPECT ? 100 * CAMERA_FRAME_ASPECT / aspect : 100;
  return { left: (100 - w) / 2, top: (100 - h) / 2, width: w, height: h };
}

/** Give the image's box the image's shape inside the frame: never cropped,
 *  never stretched, and the frame itself the same size for every source. */
function fitCameraBox(canvas, frame) {
  const box = canvas.parentElement;
  if (!box || !box.style) return;
  const fit = cameraFit(frame ? frame.width : 0, frame ? frame.height : 0);
  box.style.left = fit.left + '%';
  box.style.top = fit.top + '%';
  box.style.width = fit.width + '%';
  box.style.height = fit.height + '%';
}

/** Where the view is centred, as fractions of the frame: the named eye
 *  where the tracker found it, else the middle of that half. */
function cameraViewCentre(frame) {
  if (cameraView.crop === 'full') return [0.5, 0.5];
  const found = frame && (frame.eyes || []).find((eye) => eye.eye === cameraView.crop);
  if (found && frame.width > 0 && frame.height > 0) return [found.x / frame.width, found.y / frame.height];
  return [cameraView.crop === 'left' ? 0.25 : 0.75, 0.5];
}

/** The shift and scale that show ``zoom`` times the frame around ``centre``
 *  without leaving the box: percentages of the box, for a CSS transform
 *  whose origin is the top left corner. */
function cameraViewTransform(zoom, centre) {
  const shift = (c) => Math.min(0, Math.max(100 - 100 * zoom, 50 - 100 * zoom * c));
  return { zoom: zoom, x: shift(centre[0]), y: shift(centre[1]) };
}

/** Zoom the picture and its markers together, so a marker stays on its pixel. */
function applyCameraView(canvas) {
  const view = cameraViewTransform(cameraView.zoom, cameraViewCentre(cameraFrame));
  const transform = view.zoom === 1 ? ''
    : 'translate(' + view.x + '%, ' + view.y + '%) scale(' + view.zoom + ')';
  canvas.style.transform = transform;
  const svg = canvas.parentElement.querySelector('svg.camera-eyes');
  if (svg) svg.style.transform = transform;
}

/**
 * The frame pixel under a pointer, or null when it is outside the picture.
 * ``rect`` is the canvas as it is on screen (getBoundingClientRect), so the
 * zoom and the crop are already in it; the canvas has the frame's own shape,
 * so there are no bars to subtract and nothing is flipped.
 */
function cameraPointAt(rect, frame, clientX, clientY) {
  if (!frame || !(rect.width > 0 && rect.height > 0)) return null;
  const x = Math.floor((clientX - rect.left) / rect.width * frame.width);
  const y = Math.floor((clientY - rect.top) / rect.height * frame.height);
  if (x < 0 || y < 0 || x >= frame.width || y >= frame.height) return null;
  return { x: x, y: y };
}

/** A click in the image: sent only for an armed pointer action, and only
 *  onto a live frame. A click on a still picture would land on an eye that
 *  has since moved. */
function cameraImageClicked(canvas, event) {
  const entry = armedPointer;
  if (!entry) return;
  armedPointer = null;
  canvas.classList.remove('armed');
  if (!cameraIsLive()) {
    byId('notice').textContent = entry.label + ' not sent: the image is not live.';
    return;
  }
  const point = cameraPointAt(canvas.getBoundingClientRect(), cameraFrame, event.clientX, event.clientY);
  if (!point) return;
  sendCameraAction(entry, point, {
    width: cameraFrame.width, height: cameraFrame.height, seq: cameraFrame.seq,
  });
}

/** The search boxes the setup holds, over the image: solid where the device
 *  says the limits are in use, dashed where it does not or cannot say. */
function drawSearchBoxes(canvas) {
  const svg = canvas.parentElement.querySelector('svg.camera-eyes');
  if (!svg || !cameraSetup || !cameraFrame) return;
  (cameraSetup.slots || []).forEach((slot) => (slot.entries || []).forEach((entry) => {
    const box = entry.value;
    const step = entry.image_step;
    if (entry.kind !== 'rectangle' || !box || !box.set || !(step > 0)) return;
    const state = box.enabled === true ? 'on' : box.enabled === false ? 'off' : 'unknown';
    svgEl('rect', {
      class: 'camera-search-box camera-search-box-' + state,
      x: box.left / step, y: box.top / step,
      width: (box.right - box.left) / step, height: (box.bottom - box.top) / step,
    }, svg);
  }));
}

/** One place on the panel: its name, then what the tracker has there. */
function drawCameraSlot(host, data, slot, live) {
  const box = htmlEl('div', 'camera-slot', null, host);
  box.dataset.slot = slot.slot;
  htmlEl('div', 'camera-slot-label', slot.label, box);
  const body = htmlEl('div', 'camera-slot-body', null, box);
  const entries = slot.entries || [];
  entries.forEach((entry) => drawCameraEntry(body, data, entry, live, entry.kind === 'action'));
  /* Why its buttons are off, on a line the place keeps whether or not it
   * has anything to say: a reason that comes or goes with the phase moves
   * no button. Each off button also says its own reason when pointed at. */
  if (entries.some((entry) => entry.kind === 'action')) {
    const text = cameraSlotReasons(entries);
    const line = htmlEl('div', 'camera-reason camera-slot-reason', text, body);
    if (text) line.title = text;
  }
}

/** The reasons a place's buttons are off, each said once. With more than
 *  one, each names the buttons it is about. */
function cameraSlotReasons(entries) {
  const reasons = new Map();
  entries.forEach((entry) => {
    if (entry.kind !== 'action' || !entry.disabled_reason) return;
    if (!reasons.has(entry.disabled_reason)) reasons.set(entry.disabled_reason, []);
    reasons.get(entry.disabled_reason).push(entry.label);
  });
  if (reasons.size <= 1) return [...reasons.keys()].join('');
  return [...reasons.entries()].map(([reason, labels]) => labels.join(', ') + ': ' + reason).join(' · ');
}

const EVIDENCE_WORDS = {
  requested: 'requested, not read back',
  'host only': 'on the Host PC only',
  unknown: 'not known',
};

/** What an entry holds, in words. */
function cameraValueText(entry) {
  const value = entry.value;
  if (value === null || value === undefined) return 'not known';
  if (entry.kind === 'choice') {
    const choice = (entry.choices || []).find((item) => item.value === value);
    return choice ? choice.label : String(value);
  }
  return (String(value) + ' ' + (entry.unit || '')).trim();
}

/** One capability, by its kind. A greyed one keeps its place and says why;
 *  a measurement is a readout, never a disabled control. */
function drawCameraEntry(host, data, entry, live, reasonElsewhere) {
  const reason = entry.disabled_reason || null;
  const usable = live && !reason;
  const row = htmlEl('div', 'camera-entry', null, host);
  row.dataset.name = entry.name;
  row.dataset.kind = entry.kind;
  if (reason) row.classList.add('unavailable');
  if (entry.kind === 'number' && entry.setting) {
    /* The settings the panel always had keep their own row and request. */
    drawTrackerControl(row, data, {
      setting: entry.setting, label: entry.label, unit: entry.unit, min: entry.min, max: entry.max,
      step: entry.step, coarse_step: entry.coarse_step, zero_label: entry.zero_label, value: entry.value,
    }, usable);
  } else if (entry.kind === 'measurement') {
    htmlEl('span', 'camera-entry-label', entry.label, row);
    /* One line, cut with an ellipsis and whole when pointed at: a caption
     * that arrives with the image does not make its place taller. */
    const text = cameraValueText(entry);
    htmlEl('span', 'camera-readout', text, row).title = text;
    const words = entry.value === null || entry.value === undefined ? null : EVIDENCE_WORDS[entry.evidence];
    if (words) htmlEl('span', 'camera-evidence', words, row);
  } else if (entry.kind === 'choice') {
    drawCameraChoice(row, entry, usable);
  } else if (entry.kind === 'rectangle') {
    drawCameraRectangle(row, entry, usable);
  } else if (entry.kind === 'number') {
    drawCameraNumber(row, entry, usable);
  } else {
    drawCameraButton(row, entry, usable);
  }
  if (reason && reasonElsewhere) row.title = reason;
  else if (reason) htmlEl('div', 'camera-reason', reason, row);
}

function drawCameraChoice(row, entry, usable) {
  htmlEl('span', 'camera-entry-label', entry.label, row);
  const group = htmlEl('span', 'camera-choices', null, row);
  (entry.choices || []).forEach((choice) => {
    const button = htmlEl('button', 'camera-choice', choice.label, group);
    button.type = 'button';
    button.classList.toggle('active', entry.value === choice.value);
    button.disabled = !usable || Boolean(choice.disabled_reason) || entry.value === choice.value;
    if (choice.disabled_reason) button.title = choice.disabled_reason;
    button.onclick = () => sendCameraAction(entry, choice.value);
  });
  if (entry.value === null || entry.value === undefined) htmlEl('span', 'camera-evidence', 'not known', row);
}

function drawCameraNumber(row, entry, usable) {
  htmlEl('span', 'camera-entry-label', entry.label, row);
  const down = htmlEl('button', 'camera-step', '−', row);
  htmlEl('span', 'camera-readout', cameraValueText(entry), row);
  const up = htmlEl('button', 'camera-step', '+', row);
  [[down, -1], [up, 1]].forEach(([button, sign]) => {
    button.type = 'button';
    button.disabled = !usable || !Number.isInteger(entry.value);
    button.onclick = () => sendCameraAction(entry, entry.value + sign * (entry.step || 1));
  });
}

/** An action: one press, one request. A pointer action waits for the next
 *  click in the image instead. */
function drawCameraButton(row, entry, usable) {
  const button = htmlEl('button', 'camera-action', entry.label, row);
  button.type = 'button';
  button.disabled = !usable;
  /* Show camera is the one control the operator looks for first: filled. */
  if (entry.name === 'image_request') button.classList.add('camera-action-primary');
  if (entry.value !== null && entry.value !== undefined) {
    htmlEl('span', 'camera-readout', cameraValueText(entry), row);
    if (EVIDENCE_WORDS[entry.evidence]) htmlEl('span', 'camera-evidence', EVIDENCE_WORDS[entry.evidence], row);
  }
  button.onclick = () => {
    if (!entry.pointer) return sendCameraAction(entry, null);
    armedPointer = entry;
    const canvas = document.querySelector('canvas.camera[data-setup]');
    if (canvas) canvas.classList.add('armed');
    byId('notice').textContent = entry.label + ': click the place in the camera image.';
  };
}

/** A search box: its four edges in camera px, whether the device uses it,
 *  and Set and Clear. Nothing is sent before a button is pressed. */
function drawCameraRectangle(row, entry, usable) {
  htmlEl('span', 'camera-entry-label', entry.label, row);
  const box = entry.value || {};
  const inputs = ['left', 'top', 'right', 'bottom'].map((edge) => {
    const input = htmlEl('input', 'camera-edge', null, row);
    input.type = 'number';
    input.min = 0;
    input.step = 1;
    input.title = edge + ' edge, ' + (entry.unit || 'px');
    input.placeholder = edge;
    input.value = entry.value && box.set ? box[edge] : '';
    input.dataset.edge = edge;
    input.disabled = !usable;
    return input;
  });
  const set = htmlEl('button', 'camera-action', 'Set', row);
  const clear = htmlEl('button', 'camera-action', 'Clear', row);
  set.type = 'button';
  clear.type = 'button';
  set.disabled = !usable;
  clear.disabled = !usable || !box.set;
  set.onclick = () => {
    const [left, top, right, bottom] = inputs.map((input) => (input.value === '' ? NaN : Number(input.value)));
    if (![left, top, right, bottom].every(Number.isInteger) || left < 0 || top < 0 || left >= right || top >= bottom) {
      byId('notice').textContent = entry.label + ' needs whole numbers with left < right and top < bottom.';
      return;
    }
    sendCameraAction(entry, { left: left, top: top, right: right, bottom: bottom });
  };
  clear.onclick = () => sendCameraAction(entry, null);
  const words = !entry.value ? 'not read'
    : !box.set ? 'none set'
      : box.enabled === true ? 'in use'
        : box.enabled === false ? 'set, not in use' : 'set; in use or not is not known';
  htmlEl('span', 'camera-evidence', words, row);
}

/** What each procedure last said, and each eye where it names them. */
function drawCameraResults(host, setup) {
  if (!setup || !(setup.results || []).length) return;
  const box = htmlEl('div', 'camera-results', null, host);
  setup.results.forEach((result) => {
    const row = htmlEl('div', 'camera-result', null, box);
    htmlEl('span', 'camera-result-label', result.label, row);
    htmlEl('span', 'camera-result-line', result.line + (result.stale ? ' — out of date: calibrate again' : ''), row);
    if (result.stale) row.classList.add('stale');
    (result.eyes || []).forEach((eye) => {
      htmlEl('div', 'camera-result-eye', eye.eye + ' (' + eye.role + '): ' + eye.line, box);
    });
  });
}

/** What the tracker answered to the last requests: confirmed, sent and not
 *  verified, not sent, or no reply. */
function drawCameraOutcomes(host, setup) {
  const outcomes = (setup && setup.outcomes) || [];
  if (!outcomes.length) return;
  const box = htmlEl('div', 'camera-outcomes', null, host);
  outcomes.slice(-3).forEach((outcome) => {
    const line = htmlEl('div', 'camera-outcome', outcome.line, box);
    line.dataset.status = outcome.status;
  });
}

/**
 * Ask for one named camera action. The request says which setup it was
 * clicked under (generation, phase, eye), so the session discards it if that
 * has changed by the time it arrives. Queued is not applied: the panel says
 * what the tracker answered when the session publishes it. Never resent.
 */
async function sendCameraAction(entry, value, geometry) {
  const setup = cameraSetup;
  if (!setup) return;
  const body = {
    action: entry.name, request_id: crypto.randomUUID(), value: value,
    generation: setup.generation, phase: setup.phase,
  };
  if (entry.eye) body.eye = entry.eye;
  if (geometry) body.geometry = geometry;
  try {
    const response = await api('/api/tracker', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Alhazen-Token': token },
      body: JSON.stringify(body),
    });
    if (setup.device === 'eyelink') {
      eyeStatusError = response.ok ? '' : entry.label + ': ' + await response.text();
      const status = document.querySelector('.el-error');
      if (status) status.textContent = eyeStatusError;
      if (!response.ok) { eyeOpenUntil = 0; queueCameraPaint(); }
      return;
    }
    byId('notice').textContent = response.ok
      ? entry.label + ': queued for the tracker…'
      : entry.label + ' not sent: ' + await response.text();
  } catch (error) {
    if (setup.device === 'eyelink') {
      eyeOpenUntil = 0;
      eyeStatusError = entry.label + ' not sent: ' + error;
      const status = document.querySelector('.el-error');
      if (status) status.textContent = eyeStatusError;
      queueCameraPaint();
    }
    console.error('camera action failed', error);
    byId('notice').textContent = entry.label + ' not sent: ' + error;
  }
}

/** Send one tracker setting. The session reads the device back and the
 *  notice and the panel then say what it holds; a refusal is said in the
 *  notice, never dropped. */
async function sendTrackerSetting(control, value) {
  if (!Number.isInteger(value) || value < control.min || value > control.max) {
    byId('notice').textContent = control.label + ' must be a whole number from ' +
      control.min + ' to ' + control.max + (control.unit ? ' ' + control.unit : '') + '.';
    return;
  }
  try {
    const response = await api('/api/tracker', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Alhazen-Token': token },
      body: JSON.stringify({ setting: control.setting, value: value, request_id: crypto.randomUUID() }),
    });
    const shown = value === 0 && control.zero_label ? control.zero_label : (value + ' ' + control.unit).trim();
    byId('notice').textContent = response.ok
      ? control.label + ': ' + shown + ' sent to the tracker…'
      : control.label + ' not changed: ' + await response.text();
  } catch (error) {
    console.error('tracker setting failed', error);
    byId('notice').textContent = control.label + ' not sent: ' + error;
  }
}

/** What the line under the image says: the frame rate over the last two
 *  seconds, or why there is no rate to give. */
function cameraRateText() {
  const now = performance.now();
  while (cameraArrivals.length && now - cameraArrivals[0] > 2000) cameraArrivals.shift();
  if (!streams.camera) return 'Eye camera is off.';
  if (cameraProblem) return cameraProblem;
  if (!cameraFrame) return 'Waiting for the camera…';
  if (!cameraArrivals.length) return cameraStaleText(true);
  return 'Live · ' + Math.round(cameraArrivals.length / 2) + ' frames/s';
}

/** Draw the newest frame into the streamed camera canvas, if one is on the page. */
function paintCamera() {
  cameraPaintQueued = false;
  const canvas = document.querySelector('canvas.camera[data-stream]');
  if (!canvas) return;
  /* The line is beside the picture's box, not in it (drawCameraStream). */
  const beside = canvas.dataset.setup ? canvas.parentElement.parentElement.parentElement
    : canvas.parentElement.parentElement;
  const line = beside.querySelector('.camera-live');
  if (line) line.textContent = cameraRateText() + (canvas.dataset.setup && cameraIsLive() ? cameraFrameAgeText() : '');
  if (cameraFrame) drawCameraFrame(canvas, cameraFrame);
  if (canvas.dataset.setup) {
    fitCameraBox(canvas, cameraFrame);
    canvas.dataset.live = cameraIsLive() ? '1' : '0';
    if (cameraSetup && cameraSetup.device === 'eyelink') eyeRefresh(canvas, line);
    else staleBadge(canvas.parentElement, cameraFrame && !cameraIsLive() ? cameraStaleText(false) : '');
    drawSearchBoxes(canvas);
    applyCameraView(canvas);
  }
  const levels = document.querySelector('.grey-levels[data-stream]');
  if (levels) levels.textContent = greyLevelsText(cameraFrame ? cameraFrame.grey : null);
}

/** Draw the image and the markers from the same frame in either camera view. */
function drawCameraFrame(canvas, { width, height, bytes, eyes, format }) {
  if (canvas.width === width && canvas.height === height && canvas._shownBytes === bytes && canvas._shownEyes === eyes) return;
  if (canvas.width !== width) canvas.width = width;
  if (canvas.height !== height) canvas.height = height;
  const context = canvas.getContext('2d');
  let image = canvas._cameraBuffer;
  if (!image || image.height !== height || image.width !== width) {
    image = canvas._cameraBuffer = context.createImageData(width, height);
  }
  const rgba = image.data;
  if (format === 'rgb8') {
    /* The tracker's own colours (an EyeLink's palette and overlay), three
     * bytes a pixel, kept as they came. */
    for (let i = 0, j = 0; i < bytes.length; i += 3, j += 4) {
      rgba[j] = bytes[i];
      rgba[j + 1] = bytes[i + 1];
      rgba[j + 2] = bytes[i + 2];
      rgba[j + 3] = 255;
    }
  } else {
    /* Grey in, RGBA out: the same byte on all three colour channels, opaque. */
    for (let i = 0, j = 0; i < bytes.length; i += 1, j += 4) {
      rgba[j] = bytes[i];
      rgba[j + 1] = bytes[i];
      rgba[j + 2] = bytes[i];
      rgba[j + 3] = 255;
    }
  }
  context.putImageData(image, 0, 0);
  canvas._shownBytes = bytes;
  canvas._shownEyes = eyes;
  /* The eyes found in this frame, which came with it: the circles are
   * redrawn with every picture, so they never sit on an older one. */
  drawCameraEyes(canvas, eyes);
}

/** At most one paint per display frame, however fast frames arrive. */
function queueCameraPaint() {
  if (cameraPaintQueued) return;
  cameraPaintQueued = true;
  requestAnimationFrame(paintCamera);
}

/**
 * Fetch camera frames for as long as the page is open, each request asking
 * for the frame after the last one received. The server holds a request open
 * until a newer frame exists or two seconds pass, so an idle camera costs a
 * request every two seconds and a live frame arrives as soon as it is read.
 * Only the canvas is redrawn: nothing here rebuilds the panels.
 */
async function cameraLoop(signal) {
  while (!signal.aborted) {
    let retryMs = 0;
    try {
      const response = await api('/api/camera?token=' + encodeURIComponent(token) +
        '&after=' + cameraSeq + '&wait_ms=2000&format=rgb', { signal: signal });
      if (response.status === 200) {
        const width = Number(response.headers.get('X-Frame-Width'));
        const height = Number(response.headers.get('X-Frame-Height'));
        const seq = Number(response.headers.get('X-Frame-Seq'));
        const bytes = new Uint8Array(await response.arrayBuffer());
        /* Colour only when the server says so; a server from before colour
         * names no format and sends grey. */
        const format = response.headers.get('X-Frame-Format') === 'rgb8' ? 'rgb8' : 'gray8';
        if (!(width > 0 && height > 0) || bytes.length !== width * height * (format === 'rgb8' ? 3 : 1)) {
          throw new Error('a frame of ' + bytes.length + ' bytes for ' +
            width + '×' + height + ' pixels');
        }
        /* Where the tracker found each eye in this frame, as JSON in a
         * header; absent when the tracker does not say. Markers that do not
         * parse fail the frame like a mis-sized one, and are said under the
         * image: a picture with silently missing circles reads as "no eye". */
        const eyesHeader = response.headers.get('X-Frame-Eyes');
        const eyes = eyesHeader ? JSON.parse(eyesHeader) : null;
        if (eyes !== null && !Array.isArray(eyes)) {
          throw new Error('eye markers that are not a list: ' + eyesHeader);
        }
        /* The frame's grey levels, carried the same way and on the same terms. */
        const greyHeader = response.headers.get('X-Frame-Grey');
        const grey = greyHeader ? JSON.parse(greyHeader) : null;
        if (grey !== null && (typeof grey !== 'object' || Array.isArray(grey))) {
          throw new Error('grey levels that are not an object: ' + greyHeader);
        }
        cameraSeq = seq;
        /* The session time the frame was read at; the Trial view says how
         * long before the running trial that was. */
        const t = Number(response.headers.get('X-Frame-Time'));
        cameraFrame = {
          width: width, height: height, bytes: bytes, eyes: eyes, grey: grey, t: t,
          format: format, seq: seq, at: performance.now(),
        };
        cameraArrivals.push(performance.now());
        cameraProblem = '';
      } else if (response.status !== 204) {
        throw new Error('the server answered ' + response.status + ': ' + await response.text());
      }
    } catch (error) {
      /* Switched off (applyStreams aborted the request): not a failure. */
      if (signal.aborted) break;
      /* Said under the image and in the console, never swallowed: a frozen
       * picture that looks live is the failure this panel must not have. */
      /* The workspace is taking this frame away: the request was cut by it. */
      if (pageLeaving) break;
      console.error('camera stream failed', error);
      cameraProblem = 'Camera stream failed: ' + error.message;
      retryMs = 1000;
    }
    queueCameraPaint();
    if (trialViewShown()) paintTrialCamera();
    if (retryMs) await new Promise((resolve) => setTimeout(resolve, retryMs));
  }
}

function drawEmpty(host, message, status) {
  const box = htmlEl('div', 'empty', message || 'No data yet', host);
  /* "critical" for a panel that could not be drawn: the same status the
   * stats strip and the verdict tiles use, so it reads red like them. */
  if (status) box.dataset.status = status;
}

/* ------------------------------------------------------------------ */
/* Table view — every plotted value, readable as text                  */
/* ------------------------------------------------------------------ */

function tableRows(data) {
  switch (data.form) {
    case 'juice': {
      const kinds = data.kinds || [];
      return { head: ['Trial'].concat(kinds.map((k) => k.name + ' (' + data.unit + ')'), ['Cumulative (' + data.unit + ')']),
        rows: (data.trials || []).map((t) => {
          const upTo = (data.cumulative || []).filter((p) => p[0] <= t.x).pop();
          return [String(t.x)].concat(kinds.map((k) => (t[k.key] ? fmt(t[k.key]) : '')), [upTo ? fmt(upTo[1]) : '']);
        }) };
    }
    case 'bars':
      return { head: ['Category', data.value_label || 'Count', 'Share'],
        rows: data.items.map((i) => [shown(i, 'label'), i.value.toLocaleString(), (i.share * 100).toFixed(1) + '%']) };
    case 'histogram':
      return { head: ['Bin', data.y_label || 'Count'],
        rows: data.bins.map((b) => [fmt(b.x0) + ' – ' + fmt(b.x1), String(b.count)]) };
    case 'line': {
      const series = data.series || [];
      const xs = [];
      series.forEach((s) => s.points.forEach((p) => { if (!xs.includes(p[0])) xs.push(p[0]); }));
      xs.sort((a, b) => a - b);
      return { head: [data.x_label || 'x'].concat(series.map((s) => shown(s, 'name'))),
        rows: xs.map((x) => [fmt(x)].concat(series.map((s) => {
          const hit = s.points.find((p) => p[0] === x);
          return hit ? fmt(hit[1]) : '';
        }))) };
    }
    case 'scatter': {
      const named = (data.series || []).some((s) => s.name);
      return { head: [...(named ? [shown(data, 'color_label') || 'Series'] : []), data.x_label || 'x', data.y_label || 'y'],
        rows: (data.series || []).flatMap((s) => s.points.map((p) => [
          ...(named ? [shown(s, 'name')] : []), fmt(p[0]), fmt(p[1]),
        ])) };
    }
    case 'vectors': {
      const named = (data.series || []).some((s) => s.name);
      return { head: [...(named ? [shown(data, 'color_label') || 'Series'] : []), 'Amplitude', 'Direction (°)'],
        rows: (data.series || []).flatMap((s) => s.points.map((p) => [
          ...(named ? [shown(s, 'name')] : []),
          fmt(Math.hypot(p[0], p[1])),
          fmt((Math.atan2(p[1], p[0]) * 180) / Math.PI),
        ])) };
    }
    case 'traces': {
      const levels = data.series || [];
      const named = levels.some((one) => one.name);
      const point = (p) => (p ? fmt(p[0]) + ', ' + fmt(p[1]) : '');
      return {
        head: ['Trial', ...(named ? [shown(data, 'color_label') || 'Series'] : []), 'Duration (ms)', 'Points', 'Start (°)', 'End (°)'],
        rows: (data.traces || []).map((t) => {
          const first = t.segments.length ? t.segments[0][0] : null;
          const tail = t.segments.length ? t.segments[t.segments.length - 1] : null;
          const level = levels[t.s];
          return [
            String(t.trial),
            ...(named ? [level ? shown(level, 'name') : ''] : []),
            fmt(t.duration_ms),
            String(t.segments.reduce((n, seg) => n + seg.length, 0)),
            point(first),
            point(tail ? tail[tail.length - 1] : null),
          ];
        }),
      };
    }
    case 'dots': {
      /* A series panel's groups are cells of two factors, so the table gets
       * a column for the second one; any other grouped panel's `series` is
       * the factor the mark belongs to, already told by the legend. */
      const bySeries = data.series_label !== undefined;
      return { head: [data.x_label || 'Group', ...(bySeries ? [shown(data, 'series_label')] : []),
          'Mean', data.error_label || 'Interval', 'n'],
        rows: (data.groups || []).map((g) => [
          shown(g, 'label'),
          ...(bySeries ? [shown(g, 'series')] : []),
          fmt(g.mean),
          g.low === undefined
            ? (g.sem === null ? '—' : '± ' + fmt(g.sem))
            : fmt(g.low) + ' – ' + fmt(g.high),
          String(g.n),
        ]) };
    }
    case 'stat':
      return { head: [data.label || 'Value', ''], rows: [[data.value + (data.unit ? ' ' + data.unit : ''), data.secondary || '']] };
    case 'image':
      /* A picture has no rows; its numbers travel in the stats strip. */
      return null;
    case 'heatmap': {
      /* One row per cell, top row first (the reading order of the drawn
       * map), a column per map — every plotted rate readable as text. The
       * cell positions come from the same axis mapping the drawing and the
       * hover use (heatAxis), so on a log axis the table gives the value a
       * reader of the ticks would read at the cell's middle. */
      const maps = data.maps || [];
      if (!maps.length) return null;
      const xAxis = heatAxis(data.x_edges || [], data.x_scale);
      const yAxis = heatAxis(data.y_edges || [], data.y_scale);
      const rows = [];
      for (let r = maps[0].matrix.length - 1; r >= 0; r -= 1) {
        for (let c = 0; c < maps[0].matrix[r].length; c += 1) {
          rows.push([
            fmt(xAxis.centre(c)),
            fmt(yAxis.centre(r)),
            data.flashes && data.flashes[r] ? String(data.flashes[r][c]) : '',
            ...maps.map((m) => (m.matrix[r][c] === null ? '' : fmt(m.matrix[r][c]))),
          ]);
        }
      }
      /* The heads name each axis's unit when the payload names its axes;
       * one that does not keeps its titles exactly as before. */
      const named = namesItsAxes(data);
      return {
        head: [
          headWithUnit(data.x_label || 'x', named ? data.x_unit : ''),
          headWithUnit(data.y_label || 'y', named ? data.y_unit : ''),
          'Flashes',
          ...maps.map((m) => shown(m, 'name')),
        ],
        rows: rows,
      };
    }
    default:
      return null;
  }
}

function drawTable(card, data, index, open) {
  let content = null;
  try {
    content = tableRows(data);
  } catch (error) {
    /* A payload the table view has not learned to read yet costs its own
     * table, never the whole page: this runs while the panels are being
     * built, so throwing here leaves the live monitor blank mid-session. */
    console.error('table view failed for a ' + data.form + ' panel', error);
    return;
  }
  if (!content || !content.rows.length) return;
  const details = htmlEl('details', 'table', null, card);
  details.open = open;
  details.dataset.panel = String(index);
  const count = ' (' + content.rows.length + ' rows)';
  const summary = htmlEl('summary', null, 'Table', details);
  summary.setAttribute('aria-label', 'Table' + count);
  htmlEl('span', 'table-count', count, summary);
  const scroll = htmlEl('div', 'table-scroll', null, details);
  const table = htmlEl('table', null, null, scroll);
  const head = htmlEl('tr', null, null, htmlEl('thead', null, null, table));
  content.head.forEach((cell) => htmlEl('th', null, cell, head));
  const body = htmlEl('tbody', null, null, table);
  content.rows.forEach((row) => {
    const tr = htmlEl('tr', null, null, body);
    row.forEach((cell) => htmlEl('td', null, cell, tr));
  });
}

/* ------------------------------------------------------------------ */
/* Panels and page                                                     */
/* ------------------------------------------------------------------ */

/* ------------------------------------------------------------------ */
/* Figure export: a panel as a journal-ready SVG or PNG                */
/* ------------------------------------------------------------------ */

/* Journal column widths. Nature's single column is 89 mm and its double
 * column 183 mm; most journals are within a millimetre or two of both. */
const FIGURE_WIDTH_MM = { single: 89, double: 183 };
/* The drawing scale for export, in CSS pixels per millimetre. 400 px across
 * 89 mm sets the 11 px tick labels at 7 pt and the 12 px axis titles at
 * 7.6 pt, inside the 5 to 7 pt most journals ask for, and prints a 1 px line
 * at 0.6 pt. A double-column figure is drawn wider at the same scale, so its
 * text is the same size in print. */
const EXPORT_PX_PER_MM = 400 / 89;
/* What journals ask of line art in a raster file. */
const EXPORT_DPI = 600;
/* A face every journal's typesetting has, whatever the reader's machine
 * rendered the page in. */
const EXPORT_FONT = 'Arial, Helvetica, "Liberation Sans", sans-serif';
/* The forms drawn as SVG. A stat is a number and a camera image is a
 * photograph; neither is a chart to export. */
const EXPORTABLE = new Set(['juice', 'line', 'bars', 'histogram', 'scatter', 'vectors', 'traces', 'dots', 'heatmap']);

/* Presentation properties copied from the page's computed style onto each
 * exported element, so the file carries its own look instead of pointing at
 * a stylesheet and theme variables it will not have. */
const SHAPE_STYLE = ['fill', 'fill-opacity', 'stroke', 'stroke-width', 'stroke-opacity',
  'stroke-linecap', 'stroke-linejoin', 'opacity', 'paint-order'];
const TEXT_STYLE = ['font-size', 'font-weight', 'font-style'];

/** A colour as a concrete value: the export resolves theme variables itself,
 *  because the file it writes has no stylesheet to resolve them against. */
function resolveColour(value) {
  const match = /^var\((--[\w-]+)\)$/.exec(String(value || '').trim());
  if (!match) return value;
  return getComputedStyle(document.documentElement).getPropertyValue(match[1]).trim() || '#000000';
}

/**
 * Whether an element exists only for the screen: the hover crosshair, and
 * the invisible hover targets ("hit") laid over a chart's marks.
 *
 * A heatmap's cell is both at once — the painted mark and its own hover
 * target — and carries its fill in its own style, where a plain hover target
 * has none. Such a cell is a mark and stays in a figure: up to 2.7 it was
 * dropped with the hover targets, and every exported heatmap was an empty
 * frame over its colourbar.
 */
function onlyForScreen(element) {
  if (!element.classList) return false;
  if (element.classList.contains('hairline')) return true;
  const paintsItself = /(^|;)\s*fill:/.test(element.getAttribute('style') || '');
  return element.classList.contains('hit') && !paintsItself;
}

/** Write each element's computed look onto its copy, and drop what exists
 *  only for the screen (onlyForScreen). */
function inlineStyles(original, copy) {
  const sources = [original, ...original.querySelectorAll('*')];
  const targets = [copy, ...copy.querySelectorAll('*')];
  sources.forEach((source, index) => {
    const target = targets[index];
    const screenOnly = onlyForScreen(source);
    const computed = getComputedStyle(source);
    SHAPE_STYLE.forEach((property) => {
      const value = computed.getPropertyValue(property);
      if (value && !(property === 'paint-order' && value === 'normal')) target.setAttribute(property, value);
    });
    if (source.tagName === 'text' || source.tagName === 'tspan') {
      TEXT_STYLE.forEach((property) => target.setAttribute(property, computed.getPropertyValue(property)));
      target.setAttribute('font-family', EXPORT_FONT);
    }
    target.removeAttribute('style');
    target.removeAttribute('class');
    if (screenOnly) target.setAttribute('data-screen-only', '1');
  });
  copy.querySelectorAll('[data-screen-only]').forEach((node) => node.remove());
}

/** Lay the legend out as rows of swatch-and-name inside the figure's width. */
function legendRows(legend, widthPx) {
  const empty = { height: 0, items: [], lineHeight: 16 };
  /* The page legend's rule: a lone series is named by the title, but a
   * definition or a warning is always drawn. */
  if (!legend || !legendDrawn(legend.entries)) return empty;
  const font = '11px ' + EXPORT_FONT;
  const items = [];
  if (legend.title) {
    items.push({ title: true, text: legend.title, width: textWidth(legend.title, '600 ' + font) + 12 });
  }
  legend.entries.forEach((entry) => {
    items.push({ entry: entry, text: entry.name, width: 18 + textWidth(entry.name, font) + 14 });
  });
  let x = 8;
  let row = 0;
  items.forEach((item) => {
    if (x > 8 && x + item.width > widthPx - 8) { row += 1; x = 8; }
    item.x = x;
    item.row = row;
    x += item.width;
  });
  return { height: (row + 1) * empty.lineHeight + 10, items: items, lineHeight: empty.lineHeight };
}

/** Draw the laid-out legend into an SVG group, colours already resolved. */
function drawLegendRows(group, layout) {
  const ink = resolveColour('var(--ink)');
  const ink2 = resolveColour('var(--ink-2)');
  layout.items.forEach((item) => {
    const baseline = 14 + item.row * layout.lineHeight;
    const text = (x, content, weight) => {
      const node = svgEl('text', {
        x: x, y: baseline, 'font-family': EXPORT_FONT, 'font-size': '11px',
        'font-weight': weight || 'normal', fill: weight ? ink : ink2,
      }, group);
      node.textContent = content;
    };
    if (item.title) { text(item.x, item.text, '600'); return; }
    const colour = resolveColour(item.entry.color);
    const cx = item.x + 6;
    const cy = baseline - 4;
    const shape = item.entry.shape || 'line';
    if (shape === 'dot') svgEl('circle', { cx: cx, cy: cy, r: 3.5, fill: colour }, group);
    else if (shape === 'ring') svgEl('circle', { cx: cx, cy: cy, r: 4, fill: 'none', stroke: colour, 'stroke-width': 1.2 }, group);
    else if (shape === 'box') svgEl('rect', { x: cx - 5, y: cy - 5, width: 10, height: 10, fill: colour, 'fill-opacity': 0.28 }, group);
    else if (shape === 'whisker') {
      svgEl('path', {
        d: 'M' + cx + ',' + (cy - 5.5) + 'V' + (cy + 5.5) +
           'M' + (cx - 4) + ',' + (cy - 5.5) + 'H' + (cx + 4) +
           'M' + (cx - 4) + ',' + (cy + 5.5) + 'H' + (cx + 4),
        fill: 'none', stroke: colour, 'stroke-width': 1.2,
      }, group);
    }
    else if (shape === 'outline') svgEl('rect', { x: cx - 5, y: cy - 5, width: 10, height: 10, fill: 'none', stroke: colour, 'stroke-width': 1.2 }, group);
    else if (shape === 'diamond') svgEl('path', { d: 'M' + cx + ',' + (cy - 4.5) + 'L' + (cx + 4.5) + ',' + cy + 'L' + cx + ',' + (cy + 4.5) + 'L' + (cx - 4.5) + ',' + cy + 'Z', fill: colour }, group);
    /* A heatmap colourbar's arrow-heads, pointing the way the cells went. */
    else if (shape === 'below') svgEl('path', { d: 'M' + (cx + 4.5) + ',' + (cy - 5) + 'L' + (cx - 4.5) + ',' + cy + 'L' + (cx + 4.5) + ',' + (cy + 5) + 'Z', fill: colour }, group);
    else if (shape === 'above') svgEl('path', { d: 'M' + (cx - 4.5) + ',' + (cy - 5) + 'L' + (cx + 4.5) + ',' + cy + 'L' + (cx - 4.5) + ',' + (cy + 5) + 'Z', fill: colour }, group);
    else svgEl('line', { x1: cx - 6, x2: cx + 6, y1: cy, y2: cy, stroke: colour, 'stroke-width': 2, 'stroke-linecap': 'round' }, group);
    text(item.x + 18, item.text);
  });
}

/** One panel as a standalone SVG document: white ground, the plot with its
 *  styles written on, and the legend beneath it. No panel letter: panels
 *  are not lettered, on screen or in a figure (the owner's request,
 *  2026-10-06); a plate's letters are the paper's to set. */
function figureMarkup(plot, legend, widthPx, widthMm) {
  const plotHeight = Number(plot.getAttribute('height')) || 0;
  const copy = plot.cloneNode(true);
  inlineStyles(plot, copy);
  const layout = legendRows(legend, widthPx);
  const top = 0;
  const height = top + plotHeight + layout.height;

  const figure = document.createElementNS(SVG, 'svg');
  figure.setAttribute('xmlns', SVG);
  figure.setAttribute('width', widthMm + 'mm');
  figure.setAttribute('height', (height / EXPORT_PX_PER_MM).toFixed(2) + 'mm');
  figure.setAttribute('viewBox', '0 0 ' + widthPx + ' ' + height);
  svgEl('rect', { x: 0, y: 0, width: widthPx, height: height, fill: '#ffffff' }, figure);
  const body = svgEl('g', { transform: 'translate(0,' + top + ')' }, figure);
  while (copy.firstChild) body.appendChild(copy.firstChild);
  const legendGroup = svgEl('g', { transform: 'translate(0,' + (top + plotHeight) + ')' }, figure);
  drawLegendRows(legendGroup, layout);
  return {
    text: '<?xml version="1.0" encoding="UTF-8"?>\n' + new XMLSerializer().serializeToString(figure),
    width: widthPx,
    height: height,
  };
}

/** The SVG drawn onto a canvas at the journal's raster resolution. */
function rasterize(markup, widthMm) {
  const pixelsWide = Math.round((widthMm / 25.4) * EXPORT_DPI);
  const scale = pixelsWide / markup.width;
  return new Promise((resolve, reject) => {
    /* A data: URL rather than a blob: URL. A saved live monitor opens from
     * file://, where a blob: image can count as another origin and taint the
     * canvas, and a tainted canvas refuses to hand its pixels back. */
    const url = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(markup.text);
    const image = new Image();
    image.onload = () => {
      const canvas = document.createElement('canvas');
      canvas.width = pixelsWide;
      canvas.height = Math.round(markup.height * scale);
      const context = canvas.getContext('2d');
      context.fillStyle = '#ffffff';
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(image, 0, 0, canvas.width, canvas.height);
      canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('the canvas produced no image'))), 'image/png');
    };
    image.onerror = () => reject(new Error('the browser could not draw the SVG'));
    image.src = url;
  });
}

/** Hand a file to the browser's download. */
function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = htmlEl('a', null, null, document.body);
  link.href = url;
  link.download = filename;
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

/** "saccade-landings-89mm": title and width, so a folder of exports says
 *  which panel each is and which column it fits. */
function figureFileName(entry, columns) {
  const slug = String(entry.title || 'panel').toLowerCase()
    .replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60) || 'panel';
  return slug + '-' + FIGURE_WIDTH_MM[columns] + 'mm';
}

/**
 * Save one panel as a figure. The panel is drawn again off-screen, in the
 * light theme and at the export scale, rather than copied from the screen: a
 * dark-theme copy, or one at whatever width the reader's window happened to
 * give it, is not a figure. Anything that goes wrong is said, in the page, not
 * only in the console.
 */
function exportFigure(entry, format, columns) {
  const data = entry.data;
  if (!EXPORTABLE.has(data.form)) return;
  const widthMm = FIGURE_WIDTH_MM[columns];
  const widthPx = Math.round(widthMm * EXPORT_PX_PER_MM);
  const rootNode = document.documentElement;
  const theme = rootNode.getAttribute('data-theme');
  rootNode.setAttribute('data-theme', 'light');
  const stage = htmlEl('div', 'export-stage', null, document.body);
  stage.style.width = widthPx + 'px';
  let markup;
  /* Figure proportions for the length of the draw: bar charts crop to their
   * rows instead of padding out to the live monitor's shared panel height. */
  exportMode = true;
  try {
    const host = htmlEl('div', 'plot', null, stage);
    const legendHost = htmlEl('div', 'legend-slot', null, stage);
    DRAW[data.form](legendHost, host, data);
    const plot = host.querySelector('svg');
    if (!plot) throw new Error('this panel drew no chart to export');
    markup = figureMarkup(plot, legendHost._legend, widthPx, widthMm);
  } catch (error) {
    console.error('figure export failed', error);
    alert('Figure export failed: ' + error.message);
    return;
  } finally {
    exportMode = false;
    stage.remove();
    if (theme === null) rootNode.removeAttribute('data-theme');
    else rootNode.setAttribute('data-theme', theme);
  }
  const name = figureFileName(entry, columns);
  if (format === 'svg') {
    saveBlob(new Blob([markup.text], { type: 'image/svg+xml' }), name + '.svg');
    return;
  }
  rasterize(markup, widthMm)
    .then((blob) => saveBlob(blob, name + '-' + EXPORT_DPI + 'dpi.png'))
    .catch((error) => {
      console.error('PNG export failed', error);
      alert('PNG export failed: ' + error.message);
    });
}

/** The export row under a chart panel. */
function addExportActions(entry) {
  if (!EXPORTABLE.has(entry.data.form)) return;
  const row = htmlEl('div', 'figure-export', null, entry.footer);
  row.setAttribute('role', 'group');
  row.setAttribute('aria-label', 'Export figure');
  [
    ['svg', 'single', 'SVG, 89 mm', 'SVG 89'],
    ['svg', 'double', 'SVG, 183 mm', 'SVG 183'],
    ['png', 'single', 'PNG, 600 dpi', 'PNG'],
  ].forEach(([format, columns, label, short]) => {
    const button = htmlEl('button', null, null, row);
    button.type = 'button';
    button.setAttribute('aria-label', label);
    button.title = label;
    htmlEl('span', 'export-full', label, button);
    htmlEl('span', 'export-short', short, button);
    button.onclick = () => exportFigure(entry, format, columns);
  });
}


/* What each trial paid and the juice so far (live_monitor/juice.py): stacked
 * bars per paid trial, one colour per reason it was paid (its outcome, a
 * trial a device cut short, a manual press, a mid-trial drop), and the
 * cumulative total as a step line on its own right-hand axis. The unit is
 * the payload's: µL when the rig's reward calibration covers every pulse
 * width delivered, pulses otherwise — both axis titles say which. */
const JUICE_COLORS = {
  outcome: 'var(--series-1)',
  fault: 'var(--series-2)',
  manual: 'var(--muted)',
  mid_trial: 'var(--series-3)',
  calibration: 'var(--accent)',
};

function drawJuice(legendHost, host, data) {
  const trials = data.trials || [];
  const cumulative = data.cumulative || [];
  if (!trials.length && !(data.failures || []).length) return drawEmpty(host, 'No juice delivered yet');
  const kinds = (data.kinds || []).map((k) => k.key);
  const width = host.clientWidth || 380;
  const height = chartHeight(width, host);
  const xs = cumulative.map((p) => p[0]).concat(trials.map((t) => t.x));
  const xLo = Math.min(...xs);
  const xHi = Math.max(...xs, xLo + 1);
  const perMax = Math.max(...trials.map((t) => kinds.reduce((sum, k) => sum + (t[k] || 0), 0)), 0);
  const yTicks = niceDomain(0, perMax || 1, 4, data.unit !== 'µL');
  const total = Math.max(data.total || 0, 0);
  const y2Ticks = niceDomain(0, total || 1, 4, data.unit !== 'µL');
  /* Room on the right for the cumulative axis's ticks and its title. */
  const right = Math.max(PAD.right, 14 + textWidth(tickText(y2Ticks.hi, y2Ticks.ticks)) + 30);
  const box = { x0: leftPad(yTicks.ticks), x1: width - right, y0: PAD.top, y1: height - PAD.bottom };
  /* A trial of room at each end, so no bar sits on an axis. */
  const xTicks = niceDomain(xLo - 1, xHi + 1, 6, true);
  const xScale = (x) => box.x0 + ((x - xTicks.lo) / (xTicks.hi - xTicks.lo || 1)) * (box.x1 - box.x0);
  const yScale = (y) => box.y1 - (y / (yTicks.hi || 1)) * (box.y1 - box.y0);
  const y2Scale = (y) => box.y1 - (y / (y2Ticks.hi || 1)) * (box.y1 - box.y0);
  const svg = svgEl('svg', { width: width, height: height }, host);
  drawFrame(svg, box, {
    yTicks: yTicks.ticks, yScale: yScale, xTicks: xTicks.ticks, xScale: xScale,
    xLabel: data.x_label, yLabel: data.y_label,
  });
  /* The right axis: the cumulative total, in the line's own colour. */
  svgEl('line', { x1: box.x1, x2: box.x1, y1: box.y0, y2: box.y1, class: 'spine' }, svg);
  y2Ticks.ticks.forEach((value) => {
    const y = y2Scale(value);
    svgEl('line', { x1: box.x1, x2: box.x1 + 5, y1: y, y2: y, class: 'tick-mark' }, svg);
    svgEl('text', { x: box.x1 + 9, y: y + 4, class: 'tick-text' }, svg).textContent =
      tickText(value, y2Ticks.ticks);
  });
  if (data.y2_label) {
    const y = (box.y0 + box.y1) / 2;
    const x = width - 10;
    const label = svgEl('text', {
      x: x, y: y, class: 'axis-text', 'text-anchor': 'middle',
      transform: 'rotate(90 ' + x + ' ' + y + ')',
    }, svg);
    fitAxisLabel(label, data.y2_label, box.y1 - box.y0 + PAD.top * 2 - 4);
  }
  /* Bars: one per paid trial, stacked by kind, square ends. */
  const span = Math.max(1, xTicks.hi - xTicks.lo);
  const barWidth = Math.max(1.5, Math.min(14, ((box.x1 - box.x0) / span) * 0.7));
  trials.forEach((trial) => {
    let base = 0;
    kinds.forEach((kind) => {
      const value = trial[kind] || 0;
      if (!value) return;
      const yTop = yScale(base + value);
      const attrs = {
        x: xScale(trial.x) - barWidth / 2, y: yTop, width: barWidth,
        height: Math.max(0.5, yScale(base) - yTop),
        style: kind === 'manual'
          ? 'fill:var(--surface);stroke:' + JUICE_COLORS[kind] + ';stroke-width:1.2'
          : 'fill:' + JUICE_COLORS[kind],
      };
      attrs['data-kind'] = kind;
      svgEl('rect', attrs, svg);
      base += value;
    });
    const hit = svgEl('rect', {
      x: xScale(trial.x) - Math.max(barWidth, 6) / 2, y: box.y0, width: Math.max(barWidth, 6),
      height: box.y1 - box.y0, class: 'hit',
    }, svg);
    hit.addEventListener('pointermove', (event) => {
      const rect = svg.getBoundingClientRect();
      const rows = kinds.filter((k) => trial[k]).map((k) => ({
        name: (data.kinds.find((x) => x.key === k) || {}).name || k,
        value: fmt(trial[k]) + ' ' + data.unit, color: JUICE_COLORS[k],
      }));
      const upTo = cumulative.filter((p) => p[0] <= trial.x).pop();
      if (upTo) rows.push({ name: 'so far', value: fmt(upTo[1]) + ' ' + data.unit });
      showTip(host, event.clientX - rect.left, event.clientY - rect.top, 'trial ' + trial.x, rows);
    });
    hit.addEventListener('pointerleave', () => hideTip(host));
  });
  /* The cumulative total: a step, because juice arrives at a delivery. */
  if (cumulative.length) {
    let path = '';
    cumulative.forEach((point, index) => {
      const x = xScale(point[0]);
      const y = y2Scale(point[1]);
      if (index === 0) path += 'M' + x + ',' + y;
      else path += 'H' + x + 'V' + y;
    });
    svgEl('path', { d: path, style: 'fill:none;stroke:var(--axis);stroke-width:1.6', class: 'juice-total' }, svg);
  }
  (data.failures || []).forEach((trial) => {
    const x = xScale(trial);
    svgEl('line', { x1: x, x2: x, y1: box.y0, y2: box.y1, style: 'stroke:var(--critical);stroke-dasharray:3 3' }, svg);
  });
  const present = kinds.filter((k) => trials.some((t) => t[k]));
  drawLegend(legendHost, present.map((k) => ({
    name: (data.kinds.find((x) => x.key === k) || {}).name || k,
    color: JUICE_COLORS[k], shape: k === 'manual' ? 'outline' : 'bar',
  })).concat([{ name: 'cumulative', color: 'var(--axis)', shape: 'line' }]), 'Paid for');
}

const DRAW = {
  juice: drawJuice,
  line: drawLineChart,
  bars: drawBars,
  histogram: drawHistogram,
  scatter: drawScatter,
  vectors: drawVectors,
  traces: drawTraces,
  dots: drawDots,
  stat: drawStat,
  heatmap: drawHeatmap,
  image: drawImage,
};

/**
 * Build one panel's frame — everything except the drawing.
 *
 * Building and drawing are two passes for a reason that is easy to miss and
 * impossible to un-see: an element that is not in the document has a
 * `clientWidth` of 0. Drawing while the card was still detached meant every
 * chart fell back to a hard-coded width — too small inside a wide card, and
 * spilling out of a narrow one.
 */
/** A calibration's eyes side by side: one column per calibrated eye, the
 *  eye the session reads and the one it does not, with the same rows, and
 *  under them the line that says the other eye fitted better, when it did. */
function drawEyeResults(card, data) {
  const eyes = data.eye_results;
  if (!eyes || !eyes.length) return;
  const table = htmlEl('table', 'eye-results', null, card);
  const head = htmlEl('tr', null, null, htmlEl('thead', null, null, table));
  htmlEl('th', null, '', head);
  eyes.forEach((eye) => {
    const cell = htmlEl('th', null, eye.eye, head);
    htmlEl('span', 'eye-role', eye.role, cell);
  });
  const body = htmlEl('tbody', null, null, table);
  [
    ['measured', 'Targets measured'],
    ['mean', 'Mean fitted error'],
    ['worst', 'Worst fitted error'],
    ['pupil', 'Eye looks with a pupil'],
    ['reflection', 'With a pupil and a reflection'],
  ].forEach(([key, label]) => {
    const row = htmlEl('tr', null, null, body);
    htmlEl('th', null, label, row);
    eyes.forEach((eye) => {
      const cell = htmlEl('td', null, eye[key], row);
      if (key === 'measured' && eye.status) cell.dataset.status = eye.status;
    });
  });
  if (data.eye_note) htmlEl('p', 'eye-note', data.eye_note, card);
}

const populatedPanels = new Map();

function panelWarning(data) {
  const stats = (data.stats || []).filter(stat => stat.status === 'critical');
  for (const {label, value} of stats) {
    if (label === 'dropped') return value.replace(/\s*\(.*/, '') + ' dropped frames';
    if (label === 'under ½ frame') return value + ' intervals under half a frame';
  }
  const timing = data.note.matchAll(/\b([\d,]+(?:\.\d+)?) (dropped frames?|frames? longer than 2\.5 periods|(?:frames?|intervals?) under half a (?:frame|period))\b/gi);
  for (const [text, count] of timing) {
    if (Number(count.replace(/,/g, '')) > 0) return text;
  }
  const vsync = data.note.match(/\b(?:the flip is )?not waiting for vsync\b/i);
  if (vsync) return vsync[0];
  if (stats.length) return stats[0].label + ': ' + stats[0].value;
  return '';
}

function buildPanel(panel, index, openTables, openNotes) {
  const card = htmlEl('section', 'panel');
  /* The title alone: panels are not lettered (a, b, c …), at the owner's
   * request (2026-10-06). */
  const heading = htmlEl('h2', null, null, card);
  htmlEl('span', null, sentenceStart(panel.title), heading);
  const data = panel.data || { form: 'empty', message: 'No data yet' };
  const empty = !data.setup && (data.form === 'empty' || data.form === 'error' ||
    !DRAW[data.form] || (data.form === 'image' && !data.stream && !data.pixels));
  const key = JSON.stringify([panel.section, panel.title]);
  if (STATIC_STATE === null && !empty && !populatedPanels.has(key)) {
    populatedPanels.set(key, populatedPanels.size);
  }
  const order = populatedPanels.get(key);
  const compact = empty && order === undefined;
  if ((data.form !== 'image' && !data.setup) || compact) card.classList.add('chart-card');
  if (compact) card.classList.add('compact');

  /* The camera setup's card keeps the strip's room before its first frame
   * says when it was read, so that frame moves nothing under it. */
  if ((data.stats && data.stats.length) || data.setup) {
    const strip = htmlEl('div', 'stats', null, card);
    (data.stats || []).forEach((stat) => {
      const cell = htmlEl('div', null, null, strip);
      /* The sample size is an italic n, as it is everywhere in print. */
      const label = htmlEl('span', 'stat-label', stat.label === 'n' ? null : stat.label, cell);
      if (stat.label === 'n') htmlEl('i', null, 'n', label);
      const value = htmlEl('span', 'stat-value', stat.value, cell);
      if (stat.status) value.dataset.status = stat.status;
    });
  }
  drawEyeResults(card, data);

  /* The legend gets its own slot between the plot and the note, so drawing
   * later cannot append it below the table view. */
  const host = htmlEl('div', 'plot', null, card);
  const legendHost = htmlEl('div', 'legend-slot', null, card);
  if (data.note) {
    const note = htmlEl('details', 'panel-note', null, card);
    note.dataset.panel = String(index);
    note.open = openNotes.has(index);
    const warning = panelWarning(data);
    if (warning) note.dataset.status = 'critical';
    htmlEl('summary', null, warning ? 'Warning: ' + warning : data.note, note);
    htmlEl('p', 'note-full', data.note, note);
  }
  const footer = htmlEl('footer', 'panel-footer', null, card);
  drawTable(footer, data, index, openTables.has(index));
  const entry = {
    card: card,
    footer: footer,
    host: host,
    legendHost: legendHost,
    compact: compact,
    order: order,
    data: data,
    section: panel.section || 'Other',
    title: panel.title || '',
  };
  addExportActions(entry);
  return entry;
}

/** Draw (or redraw) one built panel, now that it has a real width. */
function paintPanel(entry) {
  if (entry.card.hidden) return;
  entry.host.replaceChildren();
  entry.legendHost.replaceChildren();
  const data = entry.data;
  /* A panel the session could not send as drawn — a heatmap that failed its
   * check (live_monitor/heatmap.py) — arrives as an error card naming the
   * problem, which session.log records too. Loud, in place of the plot. */
  if (data.form === 'error') {
    drawEmpty(entry.host, data.message || 'This panel could not be drawn', 'critical');
    return;
  }
  if (data.form === 'empty' || !DRAW[data.form]) {
    drawEmpty(entry.host, data.message || 'Nothing to draw');
    /* A camera with no picture keeps its setup beside the reason. */
    if (data.setup) drawCameraSetupOnly(entry.host, data);
    return;
  }
  const height = entry.host.clientHeight;
  DRAW[data.form](entry.legendHost, entry.host, data);
  if (entry.card.classList.contains('chart-card') && height !== entry.host.clientHeight) {
    entry.host.replaceChildren();
    DRAW[data.form](htmlEl('div', null), entry.host, data);
  }
}

let state = null;
let painted = -1;
let panels = [];

/* Which group of panels is on screen. Panels are read in groups — how the
 * session is going, what the subject did, where it looked, how the conditions
 * compare — and a live monitor that shows all of them at once is a page to
 * scroll rather than a thing to watch. */
let framedSections = [];
let section = 'all';
try { section = localStorage.getItem('alhazen-section') || 'all'; } catch (e) { /* private mode */ }

function renderSections(entries) {
  const counts = new Map();
  entries.forEach((entry) => {
    const name = entry.section;
    counts.set(name, (counts.get(name) || 0) + 1);
  });
  /* A remembered group that this session has no panels for would leave the
   * grid empty with no way back except the sidebar the reader is looking at. */
  if (section !== 'all' && !counts.has(section) && !(section === 'trial' && STATIC_STATE === null)) {
    section = 'all';
  }

  const list = byId('sections');
  list.replaceChildren();
  const rows = [['all', 'All panels', entries.length], ...[...counts].map((c) => [c[0], c[0], c[1]])];
  /* The Trial view, on the live page: the running trial's screen and gaze. */
  if (STATIC_STATE === null) rows.splice(1, 0, ['trial', 'Trial', '']);
  framedSections = rows;
  rows.forEach(([key, label, count]) => {
    const item = htmlEl('li', null, null, list);
    const button = htmlEl('button', null, null, item);
    button.type = 'button';
    button.setAttribute('aria-current', String(key === section));
    htmlEl('span', null, label, button);
    htmlEl('span', 'count', count, button);
    button.onclick = () => {
      section = key;
      try { localStorage.setItem('alhazen-section', key); } catch (e) { /* private mode */ }
      render();
    };
  });
}

/** The training stage this session runs, for the header: which rung of the
 * ladder, and how often the stage's success outcome has come up among the
 * trials the subject finished. Null for a session that is not a stage. A
 * curriculum's stamp (stage name only) is shown by its name. */
function trainingLine(training) {
  if (!training || !training.stage) return null;
  const rung = training.stage_number && training.stage_count
    ? `stage ${training.stage_number}/${training.stage_count} ` : 'stage ';
  const label = 'training ' + rung + (training.stage_title || training.stage);
  if (!training.success) return label;
  const finished = Number(training.finished) || 0;
  if (!finished) return `${label} · pays ${training.success}`;
  const hits = Number(training.successes) || 0;
  return `${label} · ${training.success} ${hits}/${finished}`
    + ` (${Math.round((100 * hits) / finished)}%)`;
}

/* The session's devices (device_view.js). `lost`: the page no longer hears
 * the session, so what was live is the last report, not the present. */
function renderDevices(lost) {
  const host = byId('devices');
  if (!host || typeof DeviceView === 'undefined' || !state) return;
  DeviceView.render(host, state.devices, { compact: true, stale: !!lost || monitorGone });
  byId('devices-title').hidden = host.hidden;
}


let eyePress = false;
let eyeRepaint = false;
function render() {
  if (!state) return;
  if (eyePress) { eyeRepaint = true; return; }
  const identity = state.identity || {};
  byId('identity').textContent = [
    identity.task_name,
    identity.subject && 'sub-' + identity.subject,
    identity.session && 'ses-' + String(identity.session).padStart(3, '0'),
    identity.run && 'run-' + String(identity.run).padStart(2, '0'),
    trainingLine(state.training),
  ].filter(Boolean).join(' · ');

  const status = byId('status');
  status.textContent = state.status;
  status.dataset.state = state.status;
  byId('counts').textContent = (state.n_trials || 0).toLocaleString() + ' trials · ' +
    (state.n_events || 0).toLocaleString() + ' events';

  /* The session's line for what it is doing: the pause's notice. While an
   * eye-tracker procedure has the guide panel up (renderProcedure) the panel
   * says it, large, and the line under the buttons stays empty rather than
   * repeat it small. The buttons follow the session's own list of what it
   * accepts (renderControls, below). */
  const eyePanel = (state.panels || []).find(p => p.data && p.data.setup && p.data.setup.device === 'eyelink');
  const focusedEye = !!eyePanel && section === eyePanel.section;
  document.documentElement.dataset.eyeConsole = String(focusedEye);
  const cameraGuide = eyePanel && eyePanel.data.setup.phase === 'setup' && state.procedure &&
    state.procedure.kind === 'calibration' && !state.procedure.failure && !state.procedure.status_alert &&
    state.status === 'calibrating' && (state.procedure.outcome || 'running') === 'running';
  const guided = renderProcedure(cameraGuide ? { ...state.procedure, instruction: 'Check the eye. Resume starts the targets.', status_line: '' } : state.procedure);
  const routed = renderRoutine(state.calibration_routine, state.status);
  reserveGuideBand(guided, routed, state);
  byId('notice').textContent = guided ? '' : state.message || '';
  renderDevices();

  /* Which table views the reader had open, so a new trial does not close
   * one they were reading. */
  const openTables = new Set();
  document.querySelectorAll('details.table[open]').forEach((node) => {
    openTables.add(Number(node.dataset.panel));
  });
  const openNotes = new Set();
  document.querySelectorAll('details.panel-note[open]').forEach((node) => {
    openNotes.add(Number(node.dataset.panel));
  });
  /* Where the reader had scrolled to. Rebuilding the grid empties the
   * document for an instant, and a browser laying out an empty document
   * clamps the scroll position to zero — so without this the page jumps back
   * to the top on every completed trial, which at one trial every few seconds
   * makes a panel halfway down impossible to read. Captured here and restored
   * below, in the same synchronous block, so the intermediate state is never
   * painted. */
  const scroller = document.scrollingElement || document.documentElement;
  const scrollTop = scroller.scrollTop;
  /* A tracker setting being typed into, so the rebuild below does not take
   * the half-typed number away: the state is republished about once a second
   * while paused. */
  const active = document.activeElement;
  const noteFocus = active && active.closest && active.closest('details.panel-note');
  const editing = active && active.dataset && active.dataset.setting
    ? { setting: active.dataset.setting, value: active.value }
    : null;

  /* A target map's button that had the keyboard (target_map.js), given it
   * back below: the rebuild replaces the map with every state. */
  const mapFocus = typeof TargetMap !== 'undefined' ? TargetMap.focusKey() : '';

  /* Where each region that scrolls inside itself had been scrolled to (the
   * camera's controls, its record, the acknowledgements): the rebuild below
   * replaces them, and a list that sprang back to its top at every state
   * could not be read. */
  const keptScroll = new Map();
  document.querySelectorAll('[data-keep-scroll]').forEach((node) => {
    keptScroll.set(node.dataset.keepScroll, node.scrollTop || 0);
  });

  panels = (state.panels || []).map((panel, index) => buildPanel(panel, index, openTables, openNotes));
  renderSections(panels);
  const shown = panels.filter((entry) => section === 'all' || entry.section === section);
  if (STATIC_STATE === null) shown.sort((a, b) => (a.order ?? Infinity) - (b.order ?? Infinity));
  const eye = shown.find(p => p.data.setup && p.data.setup.device === 'eyelink');
  if (eye) {
    eye.card.classList.add('el-panel');
    if (section !== 'all') {
      shown.unshift(shown.splice(shown.indexOf(eye), 1)[0]);
      eyeResultButtons(eye, shown);
    }
  }
  const populated = shown.filter(entry => !entry.compact).map(entry => entry.card);
  const empty = shown.filter(entry => entry.compact).map(entry => entry.card);
  if (empty.length) {
    const group = htmlEl('div', 'empty-grid');
    group.append(...empty);
    populated.push(group);
  }
  byId('grid').replaceChildren(...populated);
  /* The Trial view is not rebuilt here; it is only shown or hidden, and only
   * on the live page (the saved copy has no trial running). */
  const wasHidden = byId('trial-view').hasAttribute('hidden');
  setShown(byId('trial-view'), trialViewShown());
  if (STATIC_STATE === null) {
    applyKeyboardSet();
    if (wasHidden && trialViewShown()) drawTrialStage();
    paintTrialBanner();
    paintTrialCamera();
    paintGaze();
  }
  /* Attached now, so every panel can be measured before it is drawn. Only the
   * shown ones: an element that is not in the document has no width, and a
   * chart drawn against that width would be drawn wrong. */
  panels = shown;
  panels.forEach(paintPanel);
  if (mapFocus) TargetMap.refocus(mapFocus);
  if (noteFocus) {
    const summary = document.querySelector('details.panel-note[data-panel="' + noteFocus.dataset.panel + '"] summary');
    if (summary) summary.focus({ preventScroll: true });
  }
  if (editing) {
    const input = document.querySelector('input[data-setting="' + editing.setting + '"]');
    if (input && !input.disabled) {
      input.value = editing.value;
      input.focus();
    }
  }

  /* The operator controls, after the panels: a host may live inside a panel
   * (the trial view's), and has to exist before it can be filled. */
  takeAcknowledgements(state.commands || []);
  renderControls();
  if (keptScroll.size) {
    document.querySelectorAll('[data-keep-scroll]').forEach((node) => {
      const top = keptScroll.get(node.dataset.keepScroll);
      if (top !== undefined && node.scrollTop !== top) node.scrollTop = top;
    });
  }

  /* After painting, not before: the panels have their real heights only once
   * they are drawn, and restoring against a half-laid-out document would
   * clamp to a maximum that is about to grow. */
  if (scroller.scrollTop !== scrollTop) scroller.scrollTop = scrollTop;
  if (FRAMED) tellFrame();
}

/* Charts are sized in pixels, so a resized window is a redraw — of the plots
 * only, which leaves the reader's open table views alone. One frame of
 * debounce keeps a drag from redrawing every panel per pointer event. */
let resizeHandle = 0;
let layoutWidth = 0;
new ResizeObserver(() => {
  const width = document.documentElement.clientWidth;
  if (width === layoutWidth) return;
  layoutWidth = width;
  cancelAnimationFrame(resizeHandle);
  resizeHandle = requestAnimationFrame(() => panels.forEach(paintPanel));
}).observe(document.body);

/* ------------------------------------------------------------------ */
/* Procedure guide                                                     */
/* ------------------------------------------------------------------ */

/* The eye-tracker procedure the operator is in, from the session's
 * state.procedure (session/procedure_guide.py): its heading, the one thing
 * to do now in large type, the tracker's eye line, which target of how many
 * is up, and, after a failure or a stop, what went wrong and what to check.
 * The session decides when it shows: from the procedure's start to its end,
 * and after a failure until the session resumes or the next procedure
 * starts. Nothing here reads the status line. */

/* Standalone, reserve the guide's room once the tracker advertises it.
 * A live frame keeps a compact idle line even before the tracker advertises
 * a procedure. When active the guide fits beside the Trial view only in a
 * wide frame; otherwise it takes its own space above the picture. */
let guideBandReserved = false;
function reserveGuideBand(guided, routed, current) {
  const band = byId('guide-band');
  if (!band) return;
  if (STATIC_STATE === null && (FRAMED || guided || routed || (current && current.calibration_routine))) {
    guideBandReserved = true;
  }
  band.dataset.reserved = String(guideBandReserved);
  band.dataset.idle = String(!guided);
  const idle = byId('guide-idle');
  if (idle) idle.textContent = guided ? 'Eye-tracker procedure in progress.'
    : (current && current.message) || 'No eye-tracker procedure is running.';
}

/** The rig keys an instruction names, drawn as keys. Whole words only, so a
 *  capitalised word that is not a key ("NO calibration") stays text. */
const PROCEDURE_KEYS = /\b(SPACE|ESC|ENTER|BACKSPACE|[CVDPRQSN])\b/;

/** `text` into `element`, each key it names as a <kbd> (keyLabel's case)
 *  and the words between as spans. */
function fillWithKeys(element, text) {
  element.replaceChildren();
  String(text || '').split(PROCEDURE_KEYS).forEach((part, index) => {
    if (part) htmlEl(index % 2 ? 'kbd' : 'span', null, index % 2 ? keyLabel(part) : part, element);
  });
}

/** The panel's heading: the procedure's own name, said to have failed or
 *  been stopped once it has. */
function procedureHeading(procedure) {
  const heading = procedure.heading || 'Eye tracker';
  if (procedure.outcome === 'failed') return heading + ' failed';
  if (procedure.outcome === 'aborted') return heading + ' stopped';
  return heading;
}

/** Draw state.procedure into the guide panel, or hide it. True when shown.
 *  The saved copy in figures/ never shows it: it has no procedure running. */
function renderProcedure(procedure) {
  const panel = byId('procedure');
  const shown = STATIC_STATE === null && !!procedure;
  setShown(panel, shown);
  if (!shown) return false;
  panel.dataset.outcome = procedure.outcome || 'running';
  panel.dataset.kind = procedure.kind || '';
  byId('procedure-heading').textContent = procedureHeading(procedure);
  const step = Number(procedure.step);
  const n = Number(procedure.n);
  const walking = Number.isInteger(step) && Number.isInteger(n) && n > 0 && step > 0;
  byId('procedure-step').textContent = walking ? 'Target ' + step + ' of ' + n : '';
  /* One mark per target: those already taken, the one up now, the rest.
   * Drawn only while a walk of targets runs, and only up to a size a row can
   * hold; once it has failed or stopped, the step says where. */
  const track = byId('procedure-track');
  track.replaceChildren();
  if (walking && n <= 40 && (procedure.outcome || 'running') === 'running') {
    for (let index = 1; index <= n; index += 1) {
      const mark = htmlEl('li', null, null, track);
      mark.dataset.state = index < step ? 'done' : index === step ? 'current' : 'todo';
    }
  }
  setShown(track, track.children.length > 0);
  const instruction = byId('procedure-instruction');
  fillWithKeys(instruction, procedure.instruction);
  setShown(instruction, !!procedure.instruction);
  const status = byId('procedure-status');
  status.textContent = procedure.status_line || '';
  status.dataset.alert = String(!!procedure.status_alert);
  setShown(status, !!procedure.status_line);
  const failure = byId('procedure-failure');
  setShown(failure, !!procedure.failure);
  byId('procedure-failure-text').textContent = procedure.failure || '';
  fillWithKeys(byId('procedure-check'), procedure.check);
  setShown(byId('procedure-check'), !!procedure.check);
  return true;
}

/* ------------------------------------------------------------------ */
/* end Procedure guide                                                 */
/* ------------------------------------------------------------------ */

/* ------------------------------------------------------------------ */
/* Calibration routine                                                 */
/* ------------------------------------------------------------------ */

/* Manual or automated, from the session's state.calibration_routine
 * (session/eyetracker.py). Offered while the session takes tracker settings
 * (paused, or in an eye-tracker procedure); a walk that is running follows
 * the choice at once. The automated routine's parameters come from the rig
 * config and are only shown here. */

/** What the automated routine does, in the rig config's numbers. */
function routineNote(routine) {
  if (routine.tracker_paced) return 'Automated: the tracker accepts each target itself.';
  const ms = (value) => Number(value).toLocaleString() + ' ms';
  return 'Automated: next target after ' + ms(routine.fixation_ms) + ' fixation' +
    (Number(routine.settle_ms) > 0 ? ', counted from ' + ms(routine.settle_ms) + ' after it appears' : '') +
    ' (set in the rig config).';
}

/** Draw the routine choice, or hide it. True when shown. */
function renderRoutine(routine, status) {
  const panel = byId('routine');
  const shown = STATIC_STATE === null && !!routine &&
    (status === 'paused' || status === 'calibrating');
  setShown(panel, shown);
  if (!shown) return false;
  ['manual', 'auto'].forEach((advance) => {
    const button = byId('routine-' + advance);
    button.setAttribute('aria-pressed', String(routine.advance === advance));
    button.onclick = () => {
      if (routine.advance !== advance) sendCalibrationRoutine(routine, advance);
    };
  });
  byId('routine-note').textContent = document.documentElement.dataset.eyeConsole === 'true' ? '' : routineNote(routine);
  return true;
}

/** Ask the session for the other routine; a refusal is said in the notice. */
async function sendCalibrationRoutine(routine, advance) {
  const label = advance === 'auto' ? 'automated' : 'manual';
  try {
    const response = await api('/api/tracker', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Alhazen-Token': token },
      body: JSON.stringify({
        setting: routine.setting, value: advance === 'auto' ? 1 : 0, request_id: crypto.randomUUID(),
      }),
    });
    byId('notice').textContent = response.ok
      ? 'Calibration routine: ' + label + ' sent…'
      : 'Calibration routine not changed: ' + await response.text();
  } catch (error) {
    console.error('calibration routine failed', error);
    byId('notice').textContent = 'Calibration routine not sent: ' + error;
  }
}

/* ------------------------------------------------------------------ */
/* end Calibration routine                                             */
/* ------------------------------------------------------------------ */

/* ------------------------------------------------------------------ */
/* Trial view                                                          */
/* ------------------------------------------------------------------ */

/* The running trial's screen, in degrees of visual angle, with the eye's
 * position over it. Two long polls feed it, each on its own channel, so a
 * trial publish never waits behind a state snapshot and the gaze never waits
 * behind either:
 *
 *   /api/trial ──▶ trialView.view  (once per trial: screen size, shapes)
 *   /api/gaze  ──▶ trialView.samples (batches of [trial, t, x, y], ~60 Hz)
 *
 * The picture is rebuilt only when a new trial arrives or the box resizes;
 * the gaze layer alone is redrawn, at most once per display frame. Nothing
 * here touches the panel grid, and render() never rebuilds this block. */

const trialView = {
  view: null,      /* the running trial's picture (task/schematic.py) */
  seq: 0,          /* its number on the server */
  gazeSeq: 0,      /* the newest gaze sample's number */
  gazeTrial: null, /* the trial the samples below belong to */
  samples: [],     /* [t, x, y] of that trial, x and y null for a gap */
  missed: 0,       /* samples the server had already dropped */
  problem: '',     /* why a stream is failing, said in the status line */
  fit: null,       /* the px mapping the picture was drawn with */
  paintQueued: false,
  live: null,      /* where the trial is now (/api/trial_state) */
  stateSeq: 0,     /* that message's number on the server */
};
/* The most samples kept for one trial: 2 minutes at 60 Hz. A trail is a few
 * seconds; "whole trial" of a very long trial keeps its most recent part. */
const TRIAL_SAMPLES_KEPT = 7200;
/* A gaze this old (by the page's clock) is no longer "now". */
const GAZE_STALE_MS = 500;
let trailSeconds = 1;
try {
  const saved = localStorage.getItem('alhazen-trail');
  if (saved !== null && Number.isFinite(Number(saved))) trailSeconds = Number(saved);
} catch (e) { /* private mode */ }
/* The page clock when the last gaze batch arrived. */
let gazeArrivedAt = 0;

/** Scale a screen of `widthDva` × `heightDva` into a box `boxWidth` px wide
 *  and at most `maxHeight` px high, keeping its aspect: px per degree, and
 *  the drawing's size. */
function trialFit(widthDva, heightDva, boxWidth, maxHeight) {
  const scale = Math.max(1e-6, Math.min(boxWidth / widthDva, maxHeight / heightDva));
  return { scale: scale, width: widthDva * scale, height: heightDva * scale,
    widthDva: widthDva, heightDva: heightDva };
}

/** A point in dva (centred, y up) to the drawing's px (top left, y down). */
function trialMap(fit, x, y) {
  return [(x + fit.widthDva / 2) * fit.scale, (fit.heightDva / 2 - y) * fit.scale];
}

/** The trail to draw: the samples within `seconds` of the newest one (all of
 *  them when `seconds` is 0), as runs of points broken at every gap, and the
 *  current point — null when the newest sample is a gap (a blink, a lost
 *  eye), because there is then no position to show. Each sample is
 *  [t, x, y] in dva; x and y are null for a gap. */
function trailSegments(samples, seconds) {
  if (!samples.length) return { segments: [], current: null };
  const newest = samples[samples.length - 1];
  const from = seconds > 0 ? newest[0] - seconds : -Infinity;
  const segments = [];
  let run = [];
  for (const [t, x, y] of samples) {
    if (t < from) continue;
    if (x === null || y === null) {
      if (run.length) segments.push(run);
      run = [];
    } else {
      run.push([x, y]);
    }
  }
  if (run.length) segments.push(run);
  const current = newest[1] === null || newest[2] === null ? null : [newest[1], newest[2]];
  return { segments: segments, current: current };
}

/** Take a batch from /api/gaze: start a new trail at a new trial, drop a
 *  sample from an older trial (a late batch), and keep the rest. */
function takeGaze(batch) {
  trialView.gazeSeq = batch.seq;
  trialView.missed += batch.missed || 0;
  for (const [trial, t, x, y] of batch.samples || []) {
    if (trialView.gazeTrial === null || trial > trialView.gazeTrial) {
      trialView.gazeTrial = trial;
      trialView.samples = [];
    } else if (trial < trialView.gazeTrial) {
      continue;
    }
    trialView.samples.push([t, x, y]);
  }
  if (trialView.samples.length > TRIAL_SAMPLES_KEPT) {
    trialView.samples.splice(0, trialView.samples.length - TRIAL_SAMPLES_KEPT);
  }
}

/** Show or hide an element through its `hidden` attribute. */
function setShown(element, shown) {
  if (!element) return;
  if (shown) element.removeAttribute('hidden');
  else element.setAttribute('hidden', '');
}

/** What the head says of a trial the session failed in: that it was not
 *  completed, how many were, and the reason when the session gave one. */
function failedTrialMeta(failed) {
  const n = failed.completed || 0;
  const parts = ['The session failed in this trial: it was not completed and has no row',
    n + (n === 1 ? ' trial' : ' trials') + ' completed'];
  if (failed.reason) parts.push(failed.reason);
  return parts.join(' · ');
}

/** The trial's title and its condition, in the head — or, while an
 *  eye-tracker procedure runs, which procedure and where it is. */
function drawTrialHead(view) {
  const procedure = view && view.procedure;
  const failed = view && !procedure && view.failed;
  byId('trial-title').textContent = procedure ? procedure.title
    : !view ? 'Trial'
    : 'Trial ' + view.trial_index + (failed ? ' failed' : '');
  byId('trial-title').dataset.failed = failed ? 'true' : 'false';
  if (!view) {
    byId('trial-meta').textContent = 'Waiting for the first trial…';
    return;
  }
  if (failed) {
    byId('trial-meta').textContent = failedTrialMeta(failed);
    return;
  }
  if (procedure) {
    byId('trial-meta').textContent = procedureMeta(procedure);
    return;
  }
  const parts = [];
  if (view.attempt > 1) parts.push('attempt ' + view.attempt);
  Object.entries(view.condition || {}).forEach(([key, value]) => {
    parts.push(key.replace(/_/g, ' ') + ' ' + fmtCondition(value));
  });
  byId('trial-meta').textContent = parts.join(' · ');
}

/** A condition's value as the head prints it: a whole number as one (a
 *  factor level such as hemifield −1 or 1, not 1.00), anything else as the
 *  panels print numbers. */
function fmtCondition(value) {
  if (typeof value === 'number') return minus(Number.isInteger(value) ? String(value) : fmt(value));
  return String(value);
}

/** Draw one schematic shape (task/schematic.py's payload) into `parent`. */
function drawTrialShape(parent, fit, shape) {
  const cls = 'trial-shape role-' + (shape.role || 'stimulus') + (shape.approximate ? ' approximate' : '');
  const s = fit.scale;
  let element = null;
  let label = null;
  if (shape.kind === 'circle') {
    const [cx, cy] = trialMap(fit, shape.center[0], shape.center[1]);
    element = svgEl('circle', { class: cls, cx: cx, cy: cy, r: Math.max(1, shape.radius * s) }, parent);
  } else if (shape.kind === 'rect') {
    const [w, h] = shape.size;
    const a = ((shape.angle_deg || 0) * Math.PI) / 180;
    const corners = [[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]].map(([dx, dy]) =>
      trialMap(fit, shape.center[0] + dx * Math.cos(a) - dy * Math.sin(a),
        shape.center[1] + dx * Math.sin(a) + dy * Math.cos(a)));
    element = svgEl('polygon', { class: cls, points: corners.map((p) => p.join(',')).join(' ') }, parent);
  } else if (shape.kind === 'polygon') {
    const points = shape.points.map(([x, y]) => trialMap(fit, x, y).join(','));
    element = svgEl('polygon', { class: cls, points: points.join(' ') }, parent);
  } else if (shape.kind === 'line') {
    const [x1, y1] = trialMap(fit, shape.start[0], shape.start[1]);
    const [x2, y2] = trialMap(fit, shape.end[0], shape.end[1]);
    element = svgEl('line', { class: cls, x1: x1, y1: y1, x2: x2, y2: y2 }, parent);
  } else if (shape.kind === 'dots') {
    element = svgEl('g', { class: cls }, parent);
    const r = Math.max(1, shape.radius * s);
    shape.points.forEach(([x, y]) => {
      const [cx, cy] = trialMap(fit, x, y);
      svgEl('circle', { cx: cx, cy: cy, r: r }, element);
    });
  } else if (shape.kind === 'text') {
    /* A stimulus made of words (schematic Text), at its true size: the
     * letters are height_dva tall on the subject's screen, so they are
     * height_dva × px-per-degree here, however small that comes out. */
    const [x, y] = trialMap(fit, shape.at[0], shape.at[1]);
    const px = Math.max(1, (Number(shape.height_dva) || 0) * s);
    element = svgEl('text', {
      class: cls + ' trial-text', x: x, y: y, 'text-anchor': 'middle', 'dominant-baseline': 'central',
      style: 'font-size: ' + px + 'px',
    }, parent);
    element.textContent = String(shape.text);
  } else if (shape.kind === 'label') {
    const [x, y] = trialMap(fit, shape.at[0], shape.at[1]);
    label = fitTrialLabel(shape.text, x, y, fit);
    element = svgEl('text', {
      class: cls, x: label.x, y: label.y, 'text-anchor': 'middle', 'dominant-baseline': 'middle',
      style: 'font-size: ' + label.fontSize + 'px',
    }, parent);
    if (label.lines.length === 1) {
      element.textContent = label.lines[0];
    } else {
      label.lines.forEach((line, i) => {
        svgEl('tspan', { x: label.x, y: label.y + i * label.lineHeight }, element).textContent = line;
      });
    }
  }
  /* The name on hover: a label on every shape would crowd the picture. The
   * name is as the task gave it (alhazen names its own windows "… window");
   * a label cut short to fit gives its whole text there. */
  let hover = shape.name ? shape.name + (shape.approximate ? ' (approximate)' : '') : '';
  if (label && label.shortened) hover = (shape.name ? shape.name + ': ' : '') + shape.text;
  if (element && hover) svgEl('title', {}, element).textContent = hover;
  if (!element) return element;
  /* The task's own colour, when it gave one (schematic `color`), over the
   * role's theme colour; and the frames the shape is on screen in. */
  const colour = trialColour(shape.color);
  if (colour) {
    const own = element.getAttribute('style');
    element.setAttribute('style', (own ? own + '; ' : '') + colourStyle(shape, colour));
    element.classList.add('coloured');
  }
  const phases = shapePhases(shape);
  if (phases) element.setAttribute('data-phase', phases.join('|'));
  return element;
}

/** A shape's colour if it is a plain '#rrggbb' (the schematic's form), else
 *  null: nothing else is written into a style attribute. */
function trialColour(value) {
  return typeof value === 'string' && /^#[0-9a-fA-F]{6}$/.test(value) ? value.toLowerCase() : null;
}

/** Where a shape's colour goes: the letters of words, the line of a line or
 *  an outline (a gaze window, an annotation, an approximate outline), the
 *  fill and edge of a drawn stimulus. */
function colourStyle(shape, colour) {
  if (shape.kind === 'text' || shape.kind === 'label') return 'fill: ' + colour;
  if (shape.kind === 'line' || shape.approximate || shape.role === 'region' || shape.role === 'annotation') {
    return 'stroke: ' + colour;
  }
  return 'fill: ' + colour + '; stroke: ' + colour;
}

/** The frames a shape is on screen in, as a list, or null for the whole
 *  trial (schematic `phase`: a name, a list of names, or none). */
function shapePhases(shape) {
  const phase = shape && shape.phase;
  if (phase === undefined || phase === null || phase === '') return null;
  const list = (Array.isArray(phase) ? phase : [phase]).map(String).filter(Boolean);
  return list.length ? list : null;
}

/** Is `shape` on screen in the frame called `name`? */
function shapeInFrame(shape, name) {
  const phases = shapePhases(shape);
  return phases === null || phases.includes(name);
}

/* Words on the trial picture (a schematic Label). Their size follows the
 * picture as it is shown: TRIAL_LABEL_PX.max on a picture at least
 * TRIAL_LABEL_FULL px wide (any desktop page), down to TRIAL_LABEL_PX.min on
 * a phone. What still does not fit is wrapped onto at most TRIAL_LABEL_LINES
 * lines, the last ending in an ellipsis if need be, and moved in from an
 * edge, so a label is never cut off by the picture's border. */
const TRIAL_LABEL_PX = { min: 10, max: 12 };
const TRIAL_LABEL_FULL = 480;
const TRIAL_LABEL_LINES = 2;
const TRIAL_LABEL_MARGIN = 6;

/** A label's text size in CSS px for a picture `shown` px wide on screen. */
function trialLabelSize(shown) {
  const { min, max } = TRIAL_LABEL_PX;
  const size = min + ((max - min) * (shown - 320)) / (TRIAL_LABEL_FULL - 320);
  return Math.round(Math.max(min, Math.min(max, size)) * 2) / 2;
}

/** The page's own typeface, for measuring words the way they are drawn. */
function trialLabelFamily() {
  const family = getComputedStyle(document.documentElement).getPropertyValue('--font');
  return (family && family.trim()) || SANS;
}

/** Lay out a label centred at (x, y) on the drawing `fit` (task/schematic.py's
 *  Label; x, y in drawing units). `fit.unit` is drawing units per CSS px (1
 *  when the picture is shown at the size it was drawn). Returns the lines,
 *  the centre of the first line, the line height and font size in drawing
 *  units, and whether any text was cut (an ellipsis). */
function fitTrialLabel(text, x, y, fit) {
  const unit = fit.unit || 1;
  const px = trialLabelSize(fit.width / unit);
  const font = px + 'px ' + trialLabelFamily();
  const room = Math.max(1, (fit.width - 2 * TRIAL_LABEL_MARGIN * unit) / unit);
  const width = (line) => textWidth(line, font);
  const words0 = String(text).trim().split(/\s+/);
  let lines = [];
  let shortened = false;
  let words = words0;
  /* Two lines that fit: split where the longer of the two is shortest, so
   * the label reads as one block rather than a long line and a stray word. */
  if (TRIAL_LABEL_LINES === 2 && width(words0.join(' ')) > room) {
    let best = null;
    for (let k = 1; k < words0.length; k += 1) {
      const pair = [words0.slice(0, k).join(' '), words0.slice(k).join(' ')];
      const widest = Math.max(width(pair[0]), width(pair[1]));
      if (widest <= room && (best === null || widest < best.widest)) best = { pair: pair, widest: widest };
    }
    if (best) {
      lines = best.pair;
      words = [];
    }
  }
  while (words.length) {
    if (lines.length === TRIAL_LABEL_LINES - 1) {
      const rest = words.join(' ');
      const cut = ellipsize(rest, room, font);
      if (cut !== rest) shortened = true;
      lines.push(cut);
      break;
    }
    let n = 1;
    while (n < words.length && width(words.slice(0, n + 1).join(' ')) <= room) n += 1;
    let line = words.slice(0, n).join(' ');
    if (width(line) > room) {
      line = ellipsize(line, room, font);
      shortened = true;
    }
    lines.push(line);
    words = words.slice(n);
  }
  const widest = Math.max(...lines.map(width)) * unit;
  const lineHeight = px * 1.25 * unit;
  const block = lines.length * lineHeight;
  const margin = TRIAL_LABEL_MARGIN * unit;
  const within = (value, lo, hi) => (lo > hi ? (lo + hi) / 2 : Math.max(lo, Math.min(hi, value)));
  const cx = within(x, margin + widest / 2, fit.width - margin - widest / 2);
  const cy = within(y, margin + block / 2, fit.height - margin - block / 2);
  return {
    lines: lines,
    x: cx,
    y: cy - ((lines.length - 1) * lineHeight) / 2,
    lineHeight: lineHeight,
    fontSize: px * unit,
    width: widest,
    shortened: shortened,
  };
}

/** The box a laid-out label covers, in drawing units: [x0, y0, x1, y1]. */
function trialLabelBox(label) {
  const top = label.y - label.lineHeight / 2;
  return [label.x - label.width / 2, top,
    label.x + label.width / 2, top + label.lines.length * label.lineHeight];
}

/** The box a drawn shape covers, in drawing units, or boxes for its parts
 *  (dots): only used to keep the scale bar off the picture's content. */
function trialShapeBoxes(fit, shape) {
  const s = fit.scale;
  const around = (points, pad) => {
    const xs = points.map((p) => p[0]);
    const ys = points.map((p) => p[1]);
    return [Math.min(...xs) - pad, Math.min(...ys) - pad, Math.max(...xs) + pad, Math.max(...ys) + pad];
  };
  if (shape.kind === 'circle') return [around([trialMap(fit, shape.center[0], shape.center[1])], shape.radius * s)];
  if (shape.kind === 'rect') {
    const r = Math.hypot(shape.size[0], shape.size[1]) / 2;
    return [around([trialMap(fit, shape.center[0], shape.center[1])], r * s)];
  }
  if (shape.kind === 'polygon') return [around(shape.points.map(([x, y]) => trialMap(fit, x, y)), 0)];
  if (shape.kind === 'line') return [around([trialMap(fit, ...shape.start), trialMap(fit, ...shape.end)], 0)];
  if (shape.kind === 'dots') return shape.points.map(([x, y]) => around([trialMap(fit, x, y)], shape.radius * s));
  if (shape.kind === 'text') {
    const h = (Number(shape.height_dva) || 0) * s;
    const [x, y] = trialMap(fit, shape.at[0], shape.at[1]);
    const w = String(shape.text).length * 0.6 * h;
    return [[x - w / 2, y - h / 2, x + w / 2, y + h / 2]];
  }
  return [];
}

/* The 5° scale bar sits in a corner of the picture, bottom left unless a
 * label is there: words a task placed on the picture are never drawn over
 * (labels keep the position the task gave them). Another corner is tried
 * next, one clear of the picture's content if there is one. */
const TRIAL_SCALE_STEP = 5;
const TRIAL_SCALE_INSET = 12;
const TRIAL_SCALE_TEXT = 11;

/** Where the scale bar goes: the bar's left end (x0, y0) and the corner's
 *  name, given the label boxes and shape boxes to keep clear of. */
function trialScalePlace(fit, labels, shapes) {
  const bar = TRIAL_SCALE_STEP * fit.scale;
  const text = textWidth(TRIAL_SCALE_STEP + '°', TRIAL_SCALE_TEXT + 'px ' + SANS);
  const wide = Math.max(bar, text);
  const inset = TRIAL_SCALE_INSET;
  const top = inset + 6 + TRIAL_SCALE_TEXT;
  const corners = [
    ['bottom-left', inset, fit.height - inset],
    ['bottom-right', fit.width - inset - wide, fit.height - inset],
    ['top-left', inset, top],
    ['top-right', fit.width - inset - wide, top],
  ];
  const gap = 4 * (fit.unit || 1);
  const boxOf = ([, x0, y0]) => [x0 - gap, y0 - 6 - TRIAL_SCALE_TEXT - gap, x0 + wide + gap, y0 + 2 + gap];
  const hits = (a, b) => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];
  const clearOf = (boxes) => (corner) => !boxes.some((box) => hits(boxOf(corner), box));
  const pick = (corner) => ({ corner: corner[0], x0: corner[1], y0: corner[2] });
  if (clearOf(labels)(corners[0])) return pick(corners[0]);
  const free = corners.slice(1).filter(clearOf(labels));
  if (!free.length) return pick(corners[0]);
  return pick(free.find(clearOf(shapes)) || free[0]);
}

/** A degree grid every 5°, the screen's centre lines and a scale bar: the
 *  measure the picture is read against. */
function drawTrialGrid(svg, fit, place) {
  const step = TRIAL_SCALE_STEP;
  const half = [fit.widthDva / 2, fit.heightDva / 2];
  for (let x = step; x < half[0]; x += step) {
    [x, -x].forEach((v) => {
      const [px] = trialMap(fit, v, 0);
      svgEl('line', { class: 'trial-grid', x1: px, y1: 0, x2: px, y2: fit.height }, svg);
    });
  }
  for (let y = step; y < half[1]; y += step) {
    [y, -y].forEach((v) => {
      const [, py] = trialMap(fit, 0, v);
      svgEl('line', { class: 'trial-grid', x1: 0, y1: py, x2: fit.width, y2: py }, svg);
    });
  }
  const [cx, cy] = trialMap(fit, 0, 0);
  svgEl('line', { class: 'trial-axis', x1: cx, y1: 0, x2: cx, y2: fit.height }, svg);
  svgEl('line', { class: 'trial-axis', x1: 0, y1: cy, x2: fit.width, y2: cy }, svg);
  const { x0, y0 } = place || { x0: TRIAL_SCALE_INSET, y0: fit.height - TRIAL_SCALE_INSET };
  svgEl('line', { class: 'trial-scale', x1: x0, y1: y0, x2: x0 + step * fit.scale, y2: y0 }, svg);
  const label = svgEl('text', { class: 'trial-scale-text', x: x0, y: y0 - 6 }, svg);
  label.textContent = step + '°';
}

/* The smallest the trial picture is drawn however little room is left. */
const TRIAL_MIN_HEIGHT = 160;

/** The tallest the trial picture may be drawn so that the whole Trial view,
 *  its buttons included, fits in the window without scrolling: the window's
 *  height less everything above the picture (the header, the procedure guide,
 *  the view's head) and everything below it (legend, caption and, when the
 *  camera sits under the screen, the camera; then the buttons). A page with
 *  no layout yet (a saved copy, the tests) keeps the old 62 % of the window. */
/** The panel group on screen (`section`, which the functions below shadow). */
function shownSection() { return section; }
function trialStageMaxHeight() {
  /* Framed, the window is as tall as the page, so the room is the workspace's
   * screen instead: the whole of it for the Trial view alone, and a share of
   * it beside the plots, which keeps the first row of plots on that screen. */
  if (FRAMED) {
    const room = framedViewport || 640;
    return Math.max(TRIAL_MIN_HEIGHT, Math.round(shownSection() === 'trial' ? room * 0.7 : room * 0.4));
  }
  /* The picture's box has a height of its own, set by the stylesheet from
   * the window's height alone (--stage-h): nothing above or below the
   * picture (the guide, a banner, the strips under it, the buttons, an
   * acknowledgement) is measured, so none of them can resize it. */
  const host = byId('trial-stage');
  const reserved = host && typeof host.clientHeight === 'number' ? host.clientHeight : 0;
  if (reserved > 0) return Math.max(TRIAL_MIN_HEIGHT, reserved);
  return Math.max(240, Math.round(window.innerHeight * 0.62) || 480);
}

/** Redraw the picture when the room for it has changed: the window resized,
 *  the procedure guide came or went, the buttons wrapped onto another row. */
function refitTrialStage() {
  if (!trialView.view) return;
  if (Math.abs(trialStageMaxHeight() - (trialView.maxHeight || 0)) > 4) drawTrialStage();
}

/** Build the picture for the current trial: the screen, its grid, the
 *  shapes, and an empty gaze layer that paintGaze fills. */
function drawTrialStage() {
  const host = byId('trial-stage');
  if (!host) return;
  host.replaceChildren();
  const maxHeight = trialStageMaxHeight();
  const section = byId('trial-view');
  /* Reserve the picture's room before the first trial drawing arrives. */
  if (FRAMED && section && section.style && section.style.setProperty) {
    section.style.setProperty('--stage-h', maxHeight + 'px');
  }
  const view = trialView.view;
  drawTrialHead(view);
  applyKeyboardSet();
  if (!view) {
    trialView.fit = null;
    htmlEl('div', 'empty', 'The picture of each trial appears here when it starts.', host);
    drawTrialLegend(null);
    drawTrialExtras();
    return;
  }
  const width = host.clientWidth || 640;
  const fit = trialFit(view.screen.width_dva, view.screen.height_dva, width, maxHeight);
  trialView.fit = fit;
  trialView.maxHeight = maxHeight;
  if (section && section.style && section.style.setProperty) {
    section.style.setProperty('--trial-fit-h', Math.round(fit.height) + 'px');
  }
  const svg = svgEl('svg', {
    viewBox: '0 0 ' + fit.width + ' ' + fit.height,
    width: fit.width,
    height: fit.height,
    role: 'img',
    'aria-label': 'Trial ' + view.trial_index + ': the screen in degrees' + (keyboardSet() ? '' : ', with the gaze'),
  }, host);
  /* The page may show the drawing smaller than drawn (a narrow page holds it
   * under half the window's height): words on it are sized for what is seen. */
  const shown = svg.getBoundingClientRect ? svg.getBoundingClientRect().width : 0;
  fit.unit = shown > 0 ? fit.width / shown : 1;
  const screen = svgEl('rect', { class: 'trial-screen', x: 0.5, y: 0.5, width: fit.width - 1, height: fit.height - 1 }, svg);
  const background = trialColour(view.screen.color);
  if (background) screen.setAttribute('style', 'fill: ' + background);
  const all = view.shapes || [];
  const labelBoxes = all.filter((shape) => shape.kind === 'label').map((shape) => {
    const [x, y] = trialMap(fit, shape.at[0], shape.at[1]);
    return trialLabelBox(fitTrialLabel(shape.text, x, y, fit));
  });
  const shapeBoxes = all.filter((shape) => shape.kind !== 'label').flatMap((shape) => trialShapeBoxes(fit, shape));
  fit.scaleBar = trialScalePlace(fit, labelBoxes, shapeBoxes);
  drawTrialGrid(svg, fit, fit.scaleBar);
  const shapes = svgEl('g', { class: 'trial-shapes' }, svg);
  /* Regions over stimuli, so a window is never hidden under a filled disc. */
  const order = { stimulus: 0, annotation: 1, region: 2 };
  /* A procedure whose targets the session sent with their states: the
   * operator's large round targets, where each is on the subject's screen
   * (target_map.js). Otherwise (an older session) the shapes as sent. */
  const walk = view.source === 'procedure' && view.procedure && typeof TargetMap !== 'undefined'
    ? TargetMap.progress(view.procedure.targets, (at) => trialMap(fit, at[0], at[1]), 30 * fit.unit) : '';
  if (walk) {
    shapes.setAttribute('class', 'trial-shapes tm-walk-layer');
    shapes.innerHTML = walk;
  } else {
    [...all]
      .sort((a, b) => (order[a.role] || 0) - (order[b.role] || 0))
      .forEach((shape) => drawTrialShape(shapes, fit, shape));
  }
  svgEl('g', { class: 'trial-gaze-layer' }, svg);
  drawTrialLegend(view);
  drawTrialExtras();
  paintGaze();
}

/** Where a procedure is, for the Trial view's head: the target on the
 *  subject's screen, or that it waits to start or has ended. */
function procedureMeta(procedure) {
  if (procedure.ended) return 'Ended · ' + (procedure.line || '');
  if (procedure.step && procedure.n) return 'Target ' + procedure.step + ' of ' + procedure.n;
  if (/guide/.test(procedure.line || '')) return 'Waiting to start: Resume starts the walk';
  return 'Starting';
}

/** The one sentence under the picture, or ''. A task that defines no picture
 *  of its stimuli is shown as its gaze windows alone (nothing is guessed from
 *  the stimuli), and that is said once, so an empty screen is never read as
 *  one with nothing on it. A window that could not be drawn is named. */
function trialNote(view) {
  if (!view) return '';
  const parts = [];
  if (view.source === 'procedure') {
    const p = view.procedure || {};
    if (p.targets_as_shown) {
      parts.push('The ' + String(p.title || 'calibration').toLowerCase() +
        '’s targets appear here as the tracker shows them' +
        (p.ended ? '.' : '; the filled one is on the subject’s screen.') + ' Markers are not to scale.');
    } else if (!p.targets_known) {
      parts.push('This tracker lays out its calibration targets itself; their positions are not known here.');
    } else {
      parts.push('The ' + String(p.title || 'procedure').toLowerCase() + '’s target positions' +
        (p.ended ? '.' : '; the filled one is on the subject’s screen.') + ' Markers are not to scale.');
    }
    if (!view.gaze) parts.push('No gaze is shown while the gaze model is being fitted.');
    if (!p.reads_page && !p.ended) parts.push('Its keys are at the rig: this tracker’s calibration does not read the live monitor.');
    return parts.join(' ');
  }
  if (view.source === 'regions') {
    const windows = (view.shapes || []).some((s) => s.role === 'region');
    parts.push(windows
      ? 'This task defines no picture of its stimuli, so only its gaze windows are shown.'
      : 'This task defines no picture of its stimuli, and this trial has no gaze windows to show.');
  }
  const undrawn = view.undrawn || [];
  if (undrawn.length) parts.push('Gaze window not drawn: ' + undrawn.join(', ') + '.');
  return parts.join(' ');
}

function drawTrialLegend(view) {
  const legend = byId('trial-legend');
  legend.replaceChildren();
  byId('trial-note').textContent = trialNote(view);
  if (!view) return;
  /* A label is words on the picture, not a mark: it needs no legend entry. */
  const marks = (view.shapes || []).filter((s) => s.kind !== 'label');
  const roles = new Set(marks.map((s) => (s.approximate ? 'approx' : s.role)));
  const items = [];
  if (view.gaze && !keyboardSet()) items.push(['gaze', 'Gaze'], ['trail', 'Trail']);
  const walked = view.source === 'procedure' && view.procedure && Array.isArray(view.procedure.targets)
    ? new Set(view.procedure.targets.map((t) => t && t.state)) : null;
  if (walked && walked.size && typeof TargetMap !== 'undefined') {
    [['active', 'On the subject’s screen'], ['collected', 'Collected'],
      ['shown', 'Shown; measured at the end'], ['pending', 'To come']]
      .forEach(([name, words]) => { if (walked.has(name)) items.push(['tm-' + name, words]); });
    roles.clear();
  } else if (view.source === 'procedure') {
    if (roles.has('stimulus')) items.push(['stimulus', 'Target on screen']);
    if (roles.has('annotation')) items.push(['annotation', 'Other targets']);
    roles.clear();
  }
  if (roles.has('stimulus')) items.push(['stimulus', 'Stimulus']);
  if (roles.has('annotation')) items.push(['annotation', 'Outline or path']);
  if (roles.has('region')) items.push(['window', 'Gaze window']);
  if (roles.has('approx')) items.push(['approx', 'Approximate outline']);
  items.forEach(([cls, text]) => {
    const item = htmlEl('span', null, null, legend);
    htmlEl('i', cls, null, item);
    htmlEl('span', null, text, item);
  });
}

/** Redraw the gaze layer and the status line from the samples. */
function paintGaze() {
  trialView.paintQueued = false;
  const view = trialView.view;
  const fit = trialView.fit;
  const stage = byId('trial-stage');
  const layer = stage ? stage.querySelector('g.trial-gaze-layer') : null;
  if (layer) layer.replaceChildren();
  const status = byId('trial-status');
  if (!view) {
    if (status) status.textContent = trialView.problem;
    return;
  }
  const own = trialView.gazeTrial === view.trial_index ? trialView.samples : [];
  const { segments, current } = trailSegments(own, trailSeconds);
  if (layer && fit) {
    segments.forEach((run) => {
      if (run.length < 2) return;
      svgEl('polyline', {
        class: 'trial-trail-line',
        points: run.map(([x, y]) => trialMap(fit, x, y).join(',')).join(' '),
      }, layer);
    });
    if (current) {
      const [cx, cy] = trialMap(fit, current[0], current[1]);
      svgEl('circle', { class: 'trial-gaze', cx: cx, cy: cy, r: 6 }, layer);
    }
  }
  if (status) {
    /* A keyboard set has no gaze to report: the line only says a failure. */
    if (keyboardSet()) {
      status.textContent = trialView.problem;
      setShown(status, Boolean(trialView.problem));
    } else {
      status.textContent = gazeStatus(view, own, current);
      setShown(status, true);
    }
  }
}

/** The status line under the picture: where the eye is, or why there is no
 *  position. Plain words, one line. */
function gazeStatus(view, own, current) {
  if (trialView.problem) return trialView.problem;
  const procedure = view.procedure;
  if (procedure && !view.gaze) {
    return procedure.kind === 'calibration'
      ? 'No gaze during a calibration: the gaze model is what it fits.' : 'No gaze channel.';
  }
  if (!view.gaze) return 'No gaze: this rig has no eye tracker.';
  if (!streams.gaze_traces) return 'Gaze traces are off.';
  const status = state ? state.status : 'running';
  if (procedure && status === 'calibrating' && !procedure.ended) {
    if (!own.length) return 'Waiting for gaze samples…';
    if (!current) return 'No gaze sample: a blink, or the eye is lost.';
    return 'Gaze ' + minus(current[0].toFixed(1)) + '°, ' + minus(current[1].toFixed(1)) + '°';
  }
  if (procedure && (status === 'paused' || status === 'calibrating')) {
    const whose = String(procedure.title || 'procedure').toLowerCase();
    return own.length ? 'Paused. The trail is the ' + whose + '’s.' : 'Paused.';
  }
  if (status === 'paused' || status === 'calibrating') {
    /* A pause keyed between trials takes effect on the next trial's first
     * frame, before anything is drawn: that trial's picture, and no trail. */
    return own.length ? 'Paused. The trail is this trial’s, up to the pause.' : 'Paused.';
  }
  if (procedure && status !== 'running') {
    /* Before the first trial (a startup validation): no trial drew it. */
    const whose = String(procedure.title || 'procedure').toLowerCase();
    return own.length ? 'The trail is the ' + whose + '’s.' : '';
  }
  if (status !== 'running') return own.length ? 'The trail is the last one this trial drew.' : '';
  if (!own.length) return 'Waiting for gaze samples…';
  if (performance.now() - gazeArrivedAt > GAZE_STALE_MS) {
    return 'Between trials. The trail is the last one this trial drew.';
  }
  if (!current) return 'No gaze sample: a blink, or the eye is lost.';
  const rate = gazeRate(own);
  return 'Gaze ' + minus(current[0].toFixed(1)) + '°, ' + minus(current[1].toFixed(1)) + '°' +
    (rate === null ? '' : ' · ' + rate + ' samples/s');
}

/** Samples a second over the last second of this trial, by the samples' own
 *  timestamps (gaps excluded), or null before there is a span to measure: a
 *  trial a tenth of a second old has not shown its rate yet. */
function gazeRate(samples) {
  const real = samples.filter((s) => s[1] !== null);
  if (real.length < 2) return null;
  const newest = real[real.length - 1][0];
  const window = real.filter((s) => s[0] >= newest - 1);
  const span = newest - window[0][0];
  if (window.length < 2 || span < 0.25) return null;
  return Math.round((window.length - 1) / span);
}

function queueGazePaint() {
  if (trialView.paintQueued) return;
  trialView.paintQueued = true;
  requestAnimationFrame(paintGaze);
}

/** The camera beside the picture. Never a live image during a trial — no
 *  supported tracker can give one (task/schematic.py, docs/live_monitor.md)
 *  — but the newest real frame from the last pause or calibration, with how
 *  long before this trial it was taken, or the tracker's reason there is
 *  none. While paused the camera streams, and this says so. */
function paintTrialCamera() {
  const host = byId('trial-camera');
  const note = byId('trial-camera-note');
  if (!host || !note) return;
  const view = trialView.view;
  const camera = (view && view.camera) || null;
  const paused = !!state && (state.status === 'paused' || state.status === 'calibrating');
  /* What the box holds, for its layout: 'none' (this tracker shows no camera
   * at all, so a narrow page gives it one line, not an empty picture),
   * 'waiting' (no frame yet) or 'frame'. */
  const figure = host.parentElement;
  const holds = (kind) => { if (figure) figure.dataset.camera = kind; };
  if (!camera) {
    holds('waiting');
    host.replaceChildren(htmlEl('div', 'trial-camera-empty', 'No camera information yet.'));
    note.textContent = '';
    return;
  }
  if (!streams.camera || camera.off) {
    holds('none');
    host.replaceChildren(htmlEl('div', 'trial-camera-empty', 'Eye camera is off.'));
    note.textContent = '';
    return;
  }
  if (!camera.has_frames || !cameraFrame) {
    holds(camera.has_frames ? 'waiting' : 'none');
    host.replaceChildren(htmlEl('div', 'trial-camera-empty',
      camera.has_frames ? 'No camera frame yet. Frames are read while paused or calibrating.'
        : 'No camera image.'));
    note.textContent = camera.reason;
    return;
  }
  holds('frame');
  const live = cameraArrivedLately();
  if (figure) figure.dataset.stale = live ? 'false' : 'true';
  let canvas = host.querySelector('canvas');
  if (!canvas) {
    host.replaceChildren();
    canvas = htmlEl('canvas', null, null, host);
    /* Match the canvas's object-fit: contain, including the letterboxing. */
    svgEl('svg', {
      class: 'camera-eyes', preserveAspectRatio: 'xMidYMid meet', 'aria-hidden': 'true',
    }, host);
  }
  drawCameraFrame(canvas, cameraFrame);
  note.textContent = cameraAgeText(camera, cameraFrame, view, paused);
  staleBadge(host, live ? '' : cameraStaleText(false));
}

/** A frame came within the last two seconds (the list pruned as it is read). */
function cameraArrivedLately() {
  const now = performance.now();
  while (cameraArrivals.length && now - cameraArrivals[0] > 2000) cameraArrivals.shift();
  return cameraArrivals.length > 0;
}

/** Seconds since the newest frame arrived on this page. */
function cameraFrameAge() {
  return cameraFrame ? (performance.now() - cameraFrame.at) / 1000 : null;
}

/** What a frame that is not live says: how old it is and, in the tracker's
 *  own words, when the image comes back (the EyeLink sends it only while its
 *  camera image is open in Camera setup, never while targets are up). */
function cameraStaleText(long) {
  const age = cameraFrameAge();
  const ago = age === null ? '' : (age < 90 ? Math.round(age) + ' s' : Math.round(age / 60) + ' min');
  const head = 'Not live: last frame ' + ago + ' ago.';
  if (!long) return head;
  const said = /^last frame; live again (.+)$/.exec(cameraNote || '');
  return head + (said ? ' The image comes back ' + said[1].replace(/\.$/, '') + '.' : '');
}

/** The badge over a camera picture that is not live, or none. */
function staleBadge(host, text) {
  if (!host) return;
  let badge = host.querySelector('.camera-stale-badge');
  if (!text) { if (badge) badge.hidden = true; return; }
  if (!badge) badge = htmlEl('div', 'camera-stale-badge', null, host);
  badge.hidden = false;
  badge.textContent = text;
}

/** What the camera box's frame is: live (paused), or how long before this
 *  trial it was taken — both times on the session clock. */
function cameraAgeText(camera, frame, view, paused) {
  const calibrating = !!state && state.status === 'calibrating';
  if ((paused || calibrating) && cameraArrivedLately()) {
    return state && state.status === 'calibrating' ? 'Live during the procedure.' : 'Live while paused.';
  }
  if (paused || calibrating) return cameraStaleText(true);
  if (!Number.isFinite(frame.t) || !Number.isFinite(view.t)) {
    return 'Last frame from a pause or calibration. ' + camera.reason;
  }
  const age = Math.max(0, view.t - frame.t);
  const ago = age < 90 ? Math.round(age) + ' s' : Math.round(age / 60) + ' min';
  return 'Last frame, taken ' + ago + ' before this trial (paused or calibrating). ' + camera.reason;
}

/** The trial channel: the picture of each trial as it starts. */
async function trialLoop() {
  for (;;) {
    let retryMs = 0;
    try {
      const response = await api('/api/trial?token=' + encodeURIComponent(token) +
        '&after=' + trialView.seq + '&wait_ms=2000');
      if (response.status === 200) {
        trialView.seq = Number(response.headers.get('X-Trial-Seq')) || trialView.seq + 1;
        if (trialView.problem.startsWith('Trial stream')) trialView.problem = '';
        takeTrialMessage(await response.json());
      } else if (response.status !== 204) {
        throw new Error('the server answered ' + response.status + ': ' + await response.text());
      }
    } catch (error) {
      /* The workspace is taking this frame away: the request was cut by it. */
      if (pageLeaving) return;
      console.error('trial stream failed', error);
      trialView.problem = 'Trial stream failed: ' + error.message;
      queueGazePaint();
      retryMs = 1000;
    }
    if (retryMs) await new Promise((resolve) => setTimeout(resolve, retryMs));
  }
}

/** The gaze channel: batches of samples while trials run. */
async function gazeLoop(signal) {
  while (!signal.aborted) {
    let retryMs = 0;
    try {
      const response = await api('/api/gaze?token=' + encodeURIComponent(token) +
        '&after=' + trialView.gazeSeq + '&wait_ms=2000', { signal: signal });
      if (response.status === 200) {
        takeGaze(await response.json());
        gazeArrivedAt = performance.now();
        if (trialView.problem.startsWith('Gaze stream')) trialView.problem = '';
      } else if (response.status !== 204) {
        throw new Error('the server answered ' + response.status + ': ' + await response.text());
      }
    } catch (error) {
      /* Switched off (applyStreams aborted the request): not a failure. */
      if (signal.aborted) break;
      /* The workspace is taking this frame away: the request was cut by it. */
      if (pageLeaving) break;
      console.error('gaze stream failed', error);
      trialView.problem = 'Gaze stream failed: ' + error.message;
      retryMs = 1000;
    }
    queueGazePaint();
    if (retryMs) await new Promise((resolve) => setTimeout(resolve, retryMs));
  }
}

/** A procedure's picture starts its own trail: its gaze is tagged with the
 *  trial it follows, whose trail must not run on into the procedure's. */
function takeProcedureView(previous, view) {
  const procedure = view && view.procedure;
  if (!procedure) return;
  const same = previous && previous.procedure && previous.procedure.id === procedure.id;
  if (same) return;
  trialView.gazeTrial = view.trial_index;
  trialView.samples = [];
}

/** The banner over the Trial view while the session is not running a
 *  trial: the pause menu up, a screen waiting before trial 1, a quit. Plain
 *  words, so the picture of the last trial is never taken for a live one. */
function trialBanner(current) {
  if (!current) return '';
  /* The pause's notice leads with "Paused —"; the banner already says it. */
  const rest = String(current.message || '').replace(/^Paused\s*[—-]\s*/, '');
  const message = rest ? ' ' + rest[0].toUpperCase() + rest.slice(1) : '';
  if (current.status === 'paused') return 'Paused: the pause menu is on the subject’s screen.' + message;
  if (current.status === 'waiting') return 'Waiting before the first trial.' + message;
  if (current.status === 'stopping') return 'Quitting.' + message;
  return '';
}

function paintTrialBanner() {
  const banner = byId('trial-banner');
  if (!banner) return;
  const text = trialBanner(state);
  banner.textContent = text;
  banner.dataset.status = (state && state.status) || '';
  setShown(banner, Boolean(text));
}

/** Is the Trial view part of what the sidebar's choice shows? */
function trialViewShown() {
  return STATIC_STATE === null && (section === 'all' || section === 'trial');
}


/* ------------------------------------------------------------------ */
/* Trial view: choices, result, frames, stream and readout              */
/* ------------------------------------------------------------------ */
/*
 * What the trial asks of the subject and what came of it, under the
 * picture. All of it comes with the picture (/api/trial: choices, frames,
 * stream, readout, and `result` once the trial's row is recorded) except
 * where the trial is now, which a third long poll brings a few times a
 * trial, never per frame:
 *
 *   /api/trial       ──▶ picture, then the same picture with `result`
 *                        (or a small {trial_index, attempt, result} message)
 *   /api/trial_state ──▶ {trial_index, attempt, phase, values, seq}
 *                        lights the frame on screen; moves the readout
 *
 * The response strip stays up through the inter-trial interval: it is
 * cleared only by the next trial's picture.
 */

/** The trial channel's message: a new picture, the same picture with its
 *  result added, or a result alone to merge into the picture shown. */
function takeTrialMessage(next) {
  if (!next || typeof next !== 'object') return;
  const previous = trialView.view;
  if (!next.screen && next.result) {
    const same = previous && !previous.procedure && previous.trial_index === next.trial_index &&
      (next.attempt === undefined || next.attempt === null || previous.attempt === next.attempt);
    if (!same) return;
    trialView.view = Object.assign({}, previous, { result: next.result });
    drawTrialResponse();
    drawTrialReadout();
    return;
  }
  trialView.view = next;
  if (sameTrialPicture(previous, next)) {
    drawTrialResponse();
    drawTrialReadout();
    return;
  }
  takeProcedureView(previous, next);
  drawTrialStage();
  paintTrialCamera();
  renderStreamSwitches();
}

/** The same trial's picture again, differing at most in its result. */
function sameTrialPicture(previous, next) {
  if (!previous || !next || previous.procedure || next.procedure) return false;
  if (previous.trial_index !== next.trial_index || previous.attempt !== next.attempt) return false;
  const bare = (view) => JSON.stringify(Object.assign({}, view, { result: undefined }));
  return bare(previous) === bare(next);
}

/* ---- keyboard sets ---- */

/** A session with no eye tracker (state.has_eye_tracker false; an older
 *  server that does not say is taken to have one). */
function keyboardSet() {
  return !!state && state.has_eye_tracker === false;
}

/** On a keyboard set nothing about gaze is shown: the gaze line, the Trail
 *  menu and the camera box go, and the head says why. */
function applyKeyboardSet() {
  const keyboard = keyboardSet();
  const section = byId('trial-view');
  if (section) {
    if (keyboard) section.dataset.keyboard = 'true';
    else delete section.dataset.keyboard;
  }
  setShown(byId('trial-trail-label'), !keyboard);
  setShown(byId('trial-camera-panel'), !keyboard);
  const set = byId('trial-set');
  if (set) {
    set.textContent = keyboard ? 'Keyboard set: no eye tracker' : '';
    setShown(set, keyboard);
  }
}

/* ---- where the trial is now ---- */

/** The newest trial state if it belongs to `view` (a state can arrive
 *  before its picture; it is kept until the picture comes). */
function liveFor(view) {
  const live = trialView.live;
  if (!live || !view || view.procedure) return null;
  if (live.trial_index !== view.trial_index) return null;
  if (live.attempt !== undefined && live.attempt !== null && view.attempt !== undefined &&
      view.attempt !== null && live.attempt !== view.attempt) return null;
  return live;
}

/** The frame on screen now, by name, if the trial has said and it is one of
 *  the trial's frames; null otherwise (the picture then shows every shape). */
function currentFrame(view) {
  const live = liveFor(view);
  const frames = (view && view.frames) || [];
  if (!live || !live.phase) return null;
  return frames.some((frame) => frame.name === live.phase) ? live.phase : null;
}

/** Show on the picture only what is on screen in the current frame (shapes
 *  with no frames named are on all trial), and light that frame. */
function applyTrialPhase() {
  const view = trialView.view;
  const frame = currentFrame(view);
  const stage = byId('trial-stage');
  const group = stage ? stage.querySelector('g.trial-shapes') : null;
  if (group) {
    Array.from(group.children).forEach((element) => {
      const phases = element.getAttribute('data-phase');
      const on = frame === null || phases === null || phases.split('|').includes(frame);
      element.classList.toggle('off-phase', !on);
    });
  }
  const strip = byId('trial-frames');
  if (strip) {
    strip.querySelectorAll('figure.trial-frame').forEach((item) => {
      const active = frame !== null && item.dataset.frame === frame;
      if (active) item.setAttribute('aria-current', 'step');
      else item.removeAttribute('aria-current');
    });
  }
}

/** A message from /api/trial_state. */
function takeTrialState(next) {
  if (!next || typeof next !== 'object') return;
  trialView.live = next;
  applyTrialPhase();
  drawTrialReadout();
}

/** The trial-state channel. An older server has none (404): the loop then
 *  ends quietly, and the picture shows every shape as it always did. */
async function trialStateLoop() {
  for (;;) {
    let retryMs = 0;
    try {
      const response = await api('/api/trial_state?token=' + encodeURIComponent(token) +
        '&after=' + trialView.stateSeq + '&wait_ms=2000');
      if (response.status === 200) {
        const next = await response.json();
        const seq = Number(next && next.seq) ||
          Number(response.headers && response.headers.get && response.headers.get('X-Trial-State-Seq'));
        trialView.stateSeq = seq || trialView.stateSeq + 1;
        takeTrialState(next);
      } else if (response.status === 404) {
        return;
      } else if (response.status !== 204) {
        throw new Error('the server answered ' + response.status + ': ' + await response.text());
      }
    } catch (error) {
      /* The workspace is taking this frame away: the request was cut by it. */
      if (pageLeaving) return;
      console.error('trial state stream failed', error);
      retryMs = 1000;
    }
    if (retryMs) await new Promise((resolve) => setTimeout(resolve, retryMs));
  }
}

/* ---- the strips under the picture ---- */

function drawTrialExtras() {
  drawTrialReadout();
  drawTrialFrames();
  drawTrialStream();
  drawTrialResponse();
  applyTrialPhase();
}

/* Frames are drawn as small pictures of the screen, this wide at most. */
const TRIAL_FRAME_PX = { width: 96, height: 72 };

/** The filmstrip: one small picture per frame of the trial with what is on
 *  screen in it (gaze windows and words for the operator left out), its
 *  name and how long it lasts. */
function drawTrialFrames() {
  const host = byId('trial-frames');
  if (!host) return;
  host.replaceChildren();
  const view = trialView.view;
  const frames = view && !view.procedure && Array.isArray(view.frames) ? view.frames : [];
  setShown(host, frames.length > 0);
  if (!frames.length) return;
  const fit = trialFit(view.screen.width_dva, view.screen.height_dva, TRIAL_FRAME_PX.width, TRIAL_FRAME_PX.height);
  const shapes = (view.shapes || []).filter((shape) => shape.role !== 'region' && shape.kind !== 'label');
  const order = { stimulus: 0, annotation: 1 };
  frames.forEach((frame, index) => {
    const item = htmlEl('figure', 'trial-frame', null, host);
    item.dataset.frame = String(frame.name);
    const svg = svgEl('svg', {
      viewBox: '0 0 ' + fit.width + ' ' + fit.height, width: fit.width, height: fit.height,
      role: 'img', 'aria-label': 'Frame ' + (index + 1) + ': ' + frame.name,
    }, item);
    const screen = svgEl('rect', { class: 'trial-screen', x: 0.5, y: 0.5, width: fit.width - 1, height: fit.height - 1 }, svg);
    const background = trialColour(view.screen.color);
    if (background) screen.setAttribute('style', 'fill: ' + background);
    const group = svgEl('g', { class: 'trial-shapes' }, svg);
    shapes.filter((shape) => shapeInFrame(shape, frame.name))
      .sort((a, b) => (order[a.role] || 0) - (order[b.role] || 0))
      .forEach((shape) => drawTrialShape(group, fit, shape));
    const caption = htmlEl('figcaption', null, null, item);
    htmlEl('span', 'trial-frame-name', String(frame.name), caption);
    if (frame.duration) htmlEl('span', 'trial-frame-duration', String(frame.duration), caption);
  });
}

/** A stream of items (an RSVP list, a memory set): one strip, the target
 *  and the probe marked. */
function drawTrialStream() {
  const host = byId('trial-stream');
  if (!host) return;
  host.replaceChildren();
  const view = trialView.view;
  const items = view && !view.procedure && Array.isArray(view.stream) ? view.stream : [];
  setShown(host, items.length > 0);
  if (!items.length) return;
  htmlEl('span', 'trial-stream-title', 'Stream', host);
  const list = htmlEl('ol', 'trial-stream-items', null, host);
  items.forEach((entry) => {
    const item = htmlEl('li', 'trial-stream-item', String(entry.text), list);
    if (entry.mark === 'target' || entry.mark === 'probe') {
      item.dataset.mark = entry.mark;
      item.title = entry.mark === 'target' ? 'Target' : 'Probe';
    }
  });
}

/** A key as the strip prints it: arrows as arrows, a gaze choice as a
 *  saccade, a typed report as typed, any other key as the controls print it. */
const CHOICE_KEY_TEXT = { left: '←', right: '→', up: '↑', down: '↓', saccade: 'Saccade', typed: 'Typed' };
function choiceKeyText(key) {
  const text = String(key === undefined || key === null ? '' : key);
  return CHOICE_KEY_TEXT[text.toLowerCase()] || keyLabel(text);
}

/** Which of `choices` the result names: by key (and by label when several
 *  share a key, as gaze choices do), or by label alone; -1 if none. */
function chosenChoice(choices, result) {
  if (!result) return -1;
  const has = (value) => value !== undefined && value !== null && value !== '';
  const key = has(result.chosen_key) ? String(result.chosen_key) : null;
  const label = has(result.chosen_label) ? String(result.chosen_label) : null;
  const byLabel = (indices) => (label === null ? -1 : indices.find((i) => String(choices[i].label) === label) ?? -1);
  const all = choices.map((c, i) => i);
  if (key === null) return byLabel(all);
  const byKey = all.filter((i) => String(choices[i].key) === key);
  /* A typed answer is its own text: it is one of the alternatives only when
   * it is that alternative's label. */
  if (key === 'typed') return byLabel(byKey);
  if (byKey.length === 1) return byKey[0];
  return byLabel(byKey);
}

/** Right, wrong or neither, for the chosen alternative: the session's own
 *  verdict when it gave one, the alternative's when it did not. */
function choiceVerdict(choice, result) {
  if (result && result.correct === true) return 'right';
  if (result && result.correct === false) return 'wrong';
  if (choice && choice.correct === true) return 'right';
  if (choice && choice.correct === false) return 'wrong';
  return 'neutral';
}

/** The result's line: the session's own, or one built from the choice, the
 *  verdict and the reaction time. */
function resultLine(result) {
  if (!result) return '';
  if (result.line) return String(result.line);
  const parts = [];
  const answer = result.chosen_label || (result.chosen_key ? choiceKeyText(result.chosen_key) : '');
  if (answer) parts.push(String(answer));
  if (result.correct === true) parts.push('correct');
  else if (result.correct === false) parts.push('wrong');
  if (Number.isFinite(Number(result.rt_ms)) && result.rt_ms !== null) {
    parts.push('RT ' + Math.round(Number(result.rt_ms)) + ' ms');
  }
  if (!answer && result.outcome) parts.push(String(result.outcome).replace(/_/g, ' ').toLowerCase());
  return sentenceStart(parts.join(' · '));
}

/** The response strip: the trial's alternatives as key caps with their
 *  labels, the correct one marked for the operator, then, once the trial is
 *  over, the chosen one filled (red when wrong) and the result's line. */
function drawTrialResponse() {
  const host = byId('trial-response');
  if (!host) return;
  host.replaceChildren();
  const view = trialView.view;
  const choices = view && !view.procedure && Array.isArray(view.choices) ? view.choices : [];
  const result = view && !view.procedure ? view.result || null : null;
  setShown(host, choices.length > 0 || !!result);
  if (!choices.length && !result) return;
  host.dataset.state = result ? 'answered' : 'waiting';
  const list = htmlEl('div', 'trial-choices', null, host);
  const chosen = chosenChoice(choices, result);
  const cap = (keyText, label, choice, isChosen) => {
    const item = htmlEl('span', 'trial-choice', null, list);
    if (choice && choice.correct === true) item.dataset.correct = 'true';
    if (isChosen) {
      item.dataset.chosen = 'true';
      item.dataset.verdict = choiceVerdict(choice, result);
    }
    htmlEl('kbd', null, keyText, item);
    if (label !== undefined && label !== null && label !== '') htmlEl('span', 'trial-choice-label', String(label), item);
    if (choice && choice.correct === true) {
      const mark = htmlEl('span', 'trial-choice-mark', '✓', item);
      mark.title = 'The correct answer';
    }
    const words = [keyText, label, choice && choice.correct === true ? 'correct answer' : '',
      isChosen ? 'chosen' : ''].filter(Boolean);
    item.setAttribute('aria-label', words.join(', '));
    return item;
  };
  choices.forEach((choice, index) => {
    cap(choiceKeyText(choice.key), choice.label, choice, index === chosen);
  });
  /* A choice the trial did not list (a typed answer, a key outside the
   * alternatives): shown as chosen all the same, never dropped. */
  if (result && chosen < 0 && (result.chosen_key || result.chosen_label)) {
    const typed = result.chosen_key === 'typed' || !result.chosen_key;
    cap(typed ? 'Typed' : choiceKeyText(result.chosen_key), result.chosen_label, null, true);
  }
  const line = htmlEl('p', 'trial-result-line', result ? resultLine(result) : 'Waiting for the response…', host);
  if (result && result.outcome) line.dataset.outcome = String(result.outcome);
}

/** The readout's value now: the trial's final value once its result is in
 *  (rows[record_key]), else the newest live one; null before either. */
function readoutValue(view) {
  const readout = view && view.readout;
  if (!readout) return null;
  const values = (view.result && view.result.values) || {};
  for (const key of [readout.name, readout.record_key]) {
    if (key && Number.isFinite(Number(values[key])) && values[key] !== null && values[key] !== '') {
      return { value: Number(values[key]), final: true };
    }
  }
  const live = liveFor(view);
  const value = live && live.values ? live.values[readout.name] : undefined;
  if (value !== undefined && value !== null && Number.isFinite(Number(value))) return { value: Number(value), final: false };
  return null;
}

/** A readout's number as the panels print numbers, with its unit. */
function readoutText(value, unit) {
  const text = Number.isInteger(value) ? minus(String(value)) : minus(fmt(value));
  return unit ? text + ' ' + unit : text;
}

/* The readout's scale, in px. */
const READOUT = { height: 46, inset: 14, line: 24 };

/** The readout: its value in the head (a counter needs nothing more) and,
 *  when it has a range, a scale with where it started, where it is, and the
 *  final values of earlier trials of the same group. */
function drawTrialReadout() {
  const host = byId('trial-readout');
  const counter = byId('trial-counter');
  const view = trialView.view;
  const readout = view && !view.procedure ? view.readout || null : null;
  const now = readoutValue(view);
  if (counter) {
    counter.textContent = readout && now ? (readout.label || readout.name) + ' ' + readoutText(now.value, readout.unit) : '';
    setShown(counter, Boolean(readout && now));
  }
  if (!host) return;
  host.replaceChildren();
  const lo = readout ? Number(readout.lo) : NaN;
  const hi = readout ? Number(readout.hi) : NaN;
  const log = !!(readout && readout.log);
  const ranged = readout && readout.lo !== null && readout.hi !== null && Number.isFinite(lo) &&
    Number.isFinite(hi) && hi > lo && (!log || lo > 0);
  setShown(host, Boolean(ranged));
  if (!ranged) return;
  const width = host.clientWidth || 420;
  const x0 = READOUT.inset;
  const x1 = Math.max(x0 + 40, width - READOUT.inset);
  const share = (v) => {
    const c = Math.min(hi, Math.max(lo, v));
    return log ? (Math.log10(c) - Math.log10(lo)) / (Math.log10(hi) - Math.log10(lo)) : (c - lo) / (hi - lo);
  };
  const at = (v) => x0 + share(v) * (x1 - x0);
  const y = READOUT.line;
  const svg = svgEl('svg', {
    width: width, height: READOUT.height, role: 'img',
    'aria-label': (readout.label || readout.name) + ' scale, ' + readoutText(lo, readout.unit) + ' to ' + readoutText(hi, readout.unit),
  }, host);
  svgEl('line', { class: 'spine', x1: x0, y1: y, x2: x1, y2: y }, svg);
  const ticks = log ? logTicks(lo, hi, 5) : niceTicks(lo, hi, 5);
  ticks.forEach((value) => {
    svgEl('line', { class: 'tick-mark', x1: at(value), y1: y, x2: at(value), y2: y + 4 }, svg);
    svgEl('text', { class: 'tick-text', x: at(value), y: y + 16, 'text-anchor': 'middle' }, svg).textContent =
      log ? heatTickText(value) : tickText(value, ticks);
  });
  const history = (Array.isArray(readout.history) ? readout.history : []).map(Number).filter(Number.isFinite);
  history.forEach((value) => {
    svgEl('line', { class: 'readout-history', x1: at(value), y1: y - 7, x2: at(value), y2: y + 1 }, svg);
  });
  const start = readout.start === null || readout.start === undefined ? NaN : Number(readout.start);
  if (Number.isFinite(start)) {
    const sx = at(start);
    svgEl('path', { class: 'readout-start', d: 'M' + sx + ',' + (y - 2) + 'l-4.5,-8h9z' }, svg);
  }
  if (now) {
    const nx = at(now.value);
    const mark = svgEl('circle', { class: 'readout-live', cx: nx, cy: y, r: 5 }, svg);
    if (now.final) mark.dataset.final = 'true';
    const anchor = nx < x0 + 30 ? 'start' : nx > x1 - 30 ? 'end' : 'middle';
    svgEl('text', { class: 'value-text readout-value', x: nx, y: y - 10, 'text-anchor': anchor }, svg).textContent =
      readoutText(now.value, readout.unit);
  }
  const keys = [];
  if (Number.isFinite(start)) keys.push(['start', 'Start']);
  if (now) keys.push(['live', now.final ? 'Final' : 'Now']);
  if (history.length) keys.push(['history', 'Earlier trials' + (readout.group ? ' (' + readout.group + ')' : '') + ', ' + history.length]);
  const legend = htmlEl('div', 'legend readout-legend', null, host);
  htmlEl('span', 'legend-title', readout.label || readout.name, legend);
  keys.forEach(([cls, text]) => {
    const item = htmlEl('span', null, null, legend);
    htmlEl('i', 'readout-' + cls, null, item);
    htmlEl('span', null, text, item);
  });
}

byId('trial-trail').value = String(trailSeconds);
byId('trial-trail').onchange = (event) => {
  trailSeconds = Number(event.target.value) || 0;
  try { localStorage.setItem('alhazen-trail', String(trailSeconds)); } catch (e) { /* private mode */ }
  paintGaze();
};
/* A redraw changes the size of what these observers watch. Done inside the
 * observer's own callback that leaves a notification undelivered in the same
 * frame, which WebKit reports as a page error ("ResizeObserver loop completed
 * with undelivered notifications"); so the redraw waits for the next frame. */
let stageResizeHandle = 0;
let stageResized = false;
function afterResize(stage) {
  stageResized = stageResized || stage;
  cancelAnimationFrame(stageResizeHandle);
  stageResizeHandle = requestAnimationFrame(() => {
    const redraw = stageResized;
    stageResized = false;
    if (redraw) { if (trialView.view) drawTrialStage(); } else refitTrialStage();
  });
}
new ResizeObserver(() => afterResize(true)).observe(byId('trial-stage'));
/* Only the box and the window: what stands above and below the picture has
 * room of its own and is not watched, so it cannot ask for a redraw. */
if (typeof window.addEventListener === 'function') window.addEventListener('resize', refitTrialStage);

/* ------------------------------------------------------------------ */
/* end Trial view                                                      */
/* ------------------------------------------------------------------ */

/* ------------------------------------------------------------------ */
/* Live streams                                                        */
/* ------------------------------------------------------------------ */
/*
 * Two of the page's streams cost the session work while they run: the
 * Trial view's gaze traces and the eye camera. On a slow machine the
 * operator switches either off here. The switch belongs to the session and
 * is held by the server (POST /api/stream), so every page showing it agrees:
 * off, the session stops producing the stream (runtime.py STREAMS), and this
 * page stops asking for it (its loop ends, an open request is aborted).
 * Nothing the subject sees and nothing recorded changes.
 *
 *   button ─POST /api/stream─▶ server ─▶ applyStreams ─▶ start/stop the loop
 *   each new state ─GET /api/streams─▶ applyStreams   (another page's switch)
 */
const STREAM_NAMES = ['gaze_traces', 'camera'];
const STREAM_LOOPS = { gaze_traces: (signal) => gazeLoop(signal), camera: (signal) => cameraLoop(signal) };
const STREAM_TITLES = { gaze_traces: 'Gaze traces', camera: 'Eye camera' };
const streams = { gaze_traces: true, camera: true };
/* The AbortController of each running loop; null while it is stopped. */
const streamLoops = { gaze_traces: null, camera: null };
let streamsSyncing = false;

function startStream(name) {
  if (streamLoops[name]) return;
  const controller = new AbortController();
  streamLoops[name] = controller;
  STREAM_LOOPS[name](controller.signal).finally(() => {
    if (streamLoops[name] === controller) streamLoops[name] = null;
  });
}

function stopStream(name) {
  const controller = streamLoops[name];
  streamLoops[name] = null;
  if (controller) controller.abort();
}

/** Take the server's switches: run exactly the loops that are on, drop what
 *  an off stream left on the page, and redraw what shows it. */
function applyStreams(next) {
  let changed = false;
  STREAM_NAMES.forEach((name) => {
    if (typeof next[name] !== 'boolean') return;
    changed = changed || streams[name] !== next[name];
    streams[name] = next[name];
    if (streams[name]) startStream(name);
    else stopStream(name);
  });
  if (!changed) return;
  if (!streams.camera) {
    cameraFrame = null;
    cameraArrivals.length = 0;
  }
  if (!streams.gaze_traces) trialView.samples = [];
  renderStreamSwitches();
  queueGazePaint();
  queueCameraPaint();
  paintTrialCamera();
}

/** Ask the server how the switches stand. Without an answer both loops run,
 *  as they did before there were switches: a stream is never lost to a
 *  failed question. */
async function syncStreams() {
  if (streamsSyncing) return;
  streamsSyncing = true;
  let answer = null;
  let problem = '';
  try {
    const response = await api('/api/streams?token=' + encodeURIComponent(token));
    if (response.ok) answer = await response.json();
    else problem = 'the server answered ' + response.status;
  } catch (error) {
    /* A network failure (the session ended, the server is gone): said in
     * the console and under the switches below. */
    if (pageLeaving) return;
    console.error('stream switches not read', error);
    problem = error.message;
  } finally {
    streamsSyncing = false;
  }
  const note = byId('streams-note');
  if (note) note.textContent = problem ? 'Live stream switches not read: ' + problem : '';
  if (answer) applyStreams(answer);
  else STREAM_NAMES.forEach((name) => { if (streams[name]) startStream(name); });
}

/** Whether this rig has the stream at all, as far as the running trial says;
 *  true until a trial has said. */
function streamAvailable(name) {
  const view = trialView.view;
  if (!view) return true;
  if (name === 'gaze_traces') return view.gaze !== false;
  const camera = view.camera;
  return !camera || !!camera.has_frames || !!camera.off;
}

function renderStreamSwitches() {
  const host = byId('streams');
  if (!host) return;
  const visible = STATIC_STATE === null && !keyboardSet();
  setShown(host, visible);
  const title = byId('streams-title');
  if (title) setShown(title, visible);
  STREAM_NAMES.forEach((name) => {
    const button = byId('stream-' + name);
    if (!button) return;
    const on = streams[name];
    const available = streamAvailable(name);
    button.setAttribute('aria-checked', on ? 'true' : 'false');
    button.disabled = !available;
    button.title = available ? '' : name === 'gaze_traces'
      ? 'This rig has no eye tracker.' : 'This eye tracker gives the session no camera image.';
  });
}

/** One switch, flipped by the operator. Pending until the server answers;
 *  a refusal is said under the switches, never dropped. */
async function sendStreamSwitch(name, button) {
  const note = byId('streams-note');
  button.dataset.pending = 'true';
  try {
    const response = await api('/api/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Alhazen-Token': token },
      body: JSON.stringify({ stream: name, on: !streams[name] }),
    });
    if (!response.ok) throw new Error(await response.text());
    if (note) note.textContent = '';
    applyStreams(await response.json());
  } catch (error) {
    console.error('stream switch failed', error);
    if (note) note.textContent = STREAM_TITLES[name] + ' not switched: ' + error.message;
  } finally {
    delete button.dataset.pending;
  }
}

STREAM_NAMES.forEach((name) => {
  const button = byId('stream-' + name);
  if (button) button.onclick = () => sendStreamSwitch(name, button);
});
renderStreamSwitches();

/* ------------------------------------------------------------------ */
/* end Live streams                                                    */
/* ------------------------------------------------------------------ */

/* ------------------------------------------------------------------ */
/* Theme                                                               */
/* ------------------------------------------------------------------ */

const THEMES = ['auto', 'light', 'dark'];
const THEME_LABELS = { auto: 'System', light: 'Light', dark: 'Dark' };
/* `keep` false: a theme handed over by the workspace (its frame, or the link
 * it opened this page with) is shown but not saved as this page's own choice. */
function applyTheme(name, keep) {
  if (name === 'auto') document.documentElement.removeAttribute('data-theme');
  else document.documentElement.setAttribute('data-theme', name);
  byId('theme').textContent = 'Theme: ' + THEME_LABELS[name];
  if (keep !== false) {
    try { localStorage.setItem('alhazen-theme', name); } catch (e) { /* private mode */ }
  }
  /* Most marks follow the theme through CSS variables and need nothing;
   * the heatmap interpolates its scale from resolved colours, so a theme
   * flip is a repaint. Empty before the first render, so this is safe at
   * startup. */
  panels.forEach(paintPanel);
}
/* Which theme: the one the workspace opened the page with (`?theme=`, which
 * crosses to the session server's own origin where storage does not), else
 * the one chosen on this page before, else the system's. */
function handedTheme(value) {
  if (value === 'system') return 'auto';
  return THEMES.includes(value) ? value : null;
}
let theme = 'auto';
try { theme = localStorage.getItem('alhazen-theme') || 'auto'; } catch (e) { /* private mode */ }
if (!THEMES.includes(theme)) theme = 'auto';
const openedTheme = (() => {
  try { return handedTheme(pageQuery().get('theme')); } catch (e) { return null; }
})();
if (openedTheme) theme = openedTheme;
applyTheme(theme, !openedTheme);
byId('theme').onclick = () => {
  theme = THEMES[(THEMES.indexOf(theme) + 1) % THEMES.length];
  applyTheme(theme);
  /* A choice made here outlives the theme the page was opened with. */
  try {
    const url = new URL(location.href);
    if (url.searchParams.has('theme')) {
      url.searchParams.delete('theme');
      history.replaceState(null, '', url);
    }
  } catch (e) { /* a saved file in some browsers */ }
};
/* In "auto" the OS can flip the scheme underneath the page; the heatmap's
 * interpolated colours need the same repaint the toggle gets. */
window.matchMedia('(prefers-color-scheme: dark)')
  .addEventListener('change', () => panels.forEach(paintPanel));

/* ------------------------------------------------------------------ */
/* Commands and polling                                                */
/* ------------------------------------------------------------------ */

/* The session token arrives in the URL the session opened (…/?token=…). It is
 * read once, kept in this variable for every API call, and saved in
 * sessionStorage so a reload of this tab still has it. Then it is taken out of
 * the address bar: a URL left there is seen by anyone looking at the screen,
 * lands in the browser's history and in any screenshot or copied link. The
 * saved copy in figures/ has no token in its URL, so it is never rewritten. */
const pageParams = pageQuery();
let token = pageParams.get('token') || sessionStorage.getItem('alhazen-token');
if (token) sessionStorage.setItem('alhazen-token', token);
if (HANDED_QUERY === null && pageParams.has('token')) {
  pageParams.delete('token');
  const rest = pageParams.toString();
  /* replaceState, not a navigation: the page is not reloaded and the Back
   * button does not return to the URL with the token. */
  history.replaceState(history.state, '', location.pathname + (rest ? '?' + rest : '') + location.hash);
}

/* ------------------------------------------------------------------ */
/* Operator controls [workstream B]                                    */
/* ------------------------------------------------------------------ */

/* One owner for every command button on the page: renderControls draws them
 * into each element marked [data-controls-host] — the sidebar's, and any a
 * view puts under itself — from the session's `controls` block (what it
 * shows, what it accepts now, the key each stands for at the rig, why each
 * other one is off). A click is sent once, with a request id; the button
 * then reads "sent" until the session acknowledges that id (state.commands,
 * or at once on /api/commands) as applied, refused, failed or discarded. */

/** Commands sent and not yet acknowledged: request id -> command name. */
const pendingCommands = new Map();
/** When each was sent (ms), to say how long one has gone unanswered. */
const pendingSince = new Map();
/** A command unanswered this long is said to be waiting on the session. */
const PENDING_SLOW_MS = 4000;

/** The line beside a command that is sent and not yet answered. Past
 *  PENDING_SLOW_MS it says so, and that the session will answer or discard
 *  it (not why: the page cannot tell): a click is never left looking as if nothing was sent. */
function pendingNote(requestId, now) {
  const waited = now - (pendingSince.get(requestId) || now);
  if (waited < PENDING_SLOW_MS) return 'sent, waiting for the task';
  return 'sent ' + Math.round(waited / 1000) + ' s ago, not answered yet. ' +
    'It will be answered or discarded, and is not sent again by clicking';
}
/** The session's newest acknowledgements, oldest first. */
let acknowledgements = [];
/** The last acknowledgement record number read from /api/commands. */
let acknowledgementSeq = 0;
let watchingAcknowledgements = false;
/** A line under the buttons for what the page itself refused or failed to
 *  send: a click on a button that is off, a 409 from the server. */
let controlFeedback = '';
/* The command whose repeat click was last turned down while it was pending. */
let ignoredRepeat = null;
/** Quit asks first, in the page: true while its confirmation is showing. */
let confirmingQuit = false;
/** How many acknowledgements each host lists, newest first. */
const ACKNOWLEDGEMENTS_SHOWN = 3;
/** How many the page remembers: the session's own record length. */
const ACKNOWLEDGEMENT_MEMORY = 20;
const TERMINAL_STATUSES = ['complete', 'stopped', 'failed', 'cancelled', 'stopping'];

/** A rig key as printed on the key: a letter or symbol as it is, a named key
 *  in sentence case ("Space", "Esc", "Ctrl-C"), not shouted in capitals. */
function keyLabel(key) {
  return String(key).split('-')
    .map((part) => (/^[A-Za-z]{2,}$/.test(part) ? part[0].toUpperCase() + part.slice(1).toLowerCase() : part))
    .join('-');
}

function commandLabel(name) {
  const labels = (state && state.controls && state.controls.labels) || {};
  return labels[name] || name.replace(/_/g, ' ');
}

/** "Pause: the session is already paused." — without naming the button
 *  twice when the reason already starts with its name. */
function explainControl(name, reason) {
  const label = commandLabel(name);
  const text = String(reason || 'not available now');
  const line = text.startsWith(label) ? text : label + ': ' + text;
  return line.endsWith('.') ? line : line + '.';
}

/** Take the session's acknowledgement record: each command this page sent
 *  and the session has now answered stops being pending. Merged, never
 *  replaced: the record arrives two ways (a state publish, the
 *  acknowledgement channel), and a state published a moment before an
 *  acknowledgement can be read after it — replacing would drop the newer one. */
function takeAcknowledgements(records) {
  if (!Array.isArray(records)) return;
  const merged = new Map(acknowledgements.map((record) => [record.request_id, record]));
  records.forEach((record) => {
    merged.set(record.request_id, record);
    pendingCommands.delete(record.request_id);
  });
  if (ignoredRepeat !== null && ![...pendingCommands.values()].includes(ignoredRepeat)) {
    ignoredRepeat = null;
    controlFeedback = '';
  }
  acknowledgements = [...merged.values()]
    .sort((a, b) => (Number(a.t) || 0) - (Number(b.t) || 0))
    .slice(-ACKNOWLEDGEMENT_MEMORY);
  /* A session that has ended will take nothing more: what is still waiting
   * was never taken, and says so rather than staying "sent" for ever. */
  if (state && TERMINAL_STATUSES.includes(state.status) && pendingCommands.size) {
    controlFeedback = 'The session ended before it took: ' +
      [...pendingCommands.values()].map(commandLabel).join(', ') + '.';
    pendingCommands.clear();
  }
}


function renderControls() {
  document.querySelectorAll('[data-controls-host]').forEach(fillControlsHost);
}

function fillControlsHost(host) {
  /* The buttons are drawn anew on every state; the one the operator had
   * focused (a key press, or a click on an off button to read why) keeps the
   * focus rather than dropping it to the page. */
  const focused = [...host.querySelectorAll('button.control')]
    .find((button) => button === document.activeElement);
  const focusName = focused ? focused.dataset.command : null;
  host.replaceChildren();
  const controls = state && state.controls;
  if (!controls) {
    /* A saved copy, or a session that has not said yet: no buttons. */
    if (STATIC_STATE !== null) htmlEl('p', 'control-empty', 'Controls work only during a session.', host);
    return;
  }
  const available = new Set(controls.available || []);
  const sending = new Set(pendingCommands.values());
  /* The camera has no buttons here: its image, thresholds and the rest are
   * the Camera panel's (renderCameraSetup), on every tracker. */
  const grid = htmlEl('div', 'control-grid', null, host);
  /* The buttons one screen alone offers (Back, Reuse calibration, Accept
   * calibration) have a row of their own, kept whether or not any is
   * offered: one that comes or goes moves none of the others. */
  const context = htmlEl('div', 'control-grid control-context', null, host);
  const shownNames = controls.shown || [];
  const places = {};
  CONTEXT_CONTROLS.forEach((name) => {
    places[name] = htmlEl('div', 'control-place', null, context);
    places[name].dataset.place = name;
  });
  shownNames.forEach((name) => {
    if (name === 'quit' && confirmingQuit) {
      /* Quit's cell stays; the confirmation is laid over the buttons. */
      const place = htmlEl('div', 'control-place', null, grid);
      place.dataset.place = 'quit';
      quitConfirmation(place);
      return;
    }
    const button = htmlEl('button', 'control' + (name === 'quit' ? ' danger' : ''), null, places[name] || grid);
    button.type = 'button';
    button.dataset.command = name;
    htmlEl('span', 'control-label', commandLabel(name), button);
    const key = (controls.keys || {})[name];
    if (key) htmlEl('kbd', null, keyLabel(key), button);
    const off = !available.has(name);
    button.setAttribute('aria-disabled', String(off || sending.has(name)));
    if (off) button.title = (controls.refused || {})[name] || '';
    if (sending.has(name)) button.dataset.pending = 'true';
    /* Resume while paused is the one thing to press: the orange key. */
    if (name === 'resume' && !off) button.dataset.primary = 'true';
    button.onclick = () => pressControl(name);
    if (name === focusName) button.focus({ preventScroll: true });
  });
  /* What was said about a press and what the session answered, in a room of
   * one height that scrolls inside: a long refusal or a new acknowledgement
   * moves nothing. */
  const record = htmlEl('div', 'control-record', null, host);
  record.dataset.keepScroll = 'control-record-' + (host.id || 'host');
  if (controlFeedback) htmlEl('p', 'control-feedback', controlFeedback, record);
  const log = htmlEl('ol', 'command-log', null, record);
  const now = Date.now();
  pendingCommands.forEach((name, requestId) => {
    const item = htmlEl('li', null, null, log);
    item.dataset.result = 'pending';
    htmlEl('span', 'command-name', commandLabel(name), item);
    htmlEl('span', 'command-note', pendingNote(requestId, now), item);
  });
  acknowledgements.slice(-ACKNOWLEDGEMENTS_SHOWN).reverse().forEach((record) => {
    const item = htmlEl('li', null, null, log);
    item.dataset.result = record.result;
    /* A key at the rig is listed too, so the page says what the key did or
     * why it did nothing, and so is a pause a fault opened
     * (session/operator_commands.py record_keyboard, record_fault). */
    const from = record.source === 'keyboard' ? ' (key at the rig)' : record.source === 'fault' ? ' (fault)' : '';
    htmlEl('span', 'command-name', commandLabel(record.name) + from, item);
    htmlEl('span', 'command-note', record.result + ' · ' + record.note, item);
  });
  if (!log.children.length) {
    log.remove();
    if (FRAMED && host.id === 'trial-controls' && !controlFeedback) {
      htmlEl('p', 'control-feedback', 'No commands yet.', record);
    }
  }
}

/* The commands that answer one screen only (live_monitor/controls.py
 * CONTEXT_COMMANDS), in the order their row keeps them. */
const CONTEXT_CONTROLS = ['back', 'reuse_calibration', 'accept_calibration'];

/** Quit's in-page confirmation, laid over the buttons so it moves none. */
function quitConfirmation(parent) {
  const box = htmlEl('div', 'quit-confirm', null, parent);
  box.setAttribute('role', 'group');
  htmlEl('p', null, 'End the session? The data so far is saved.', box);
  const row = htmlEl('div', 'quit-actions', null, box);
  const yes = htmlEl('button', 'control danger', 'End session', row);
  yes.type = 'button';
  yes.dataset.confirm = 'quit';
  yes.onclick = () => { confirmingQuit = false; sendCommand('quit'); };
  const no = htmlEl('button', 'control', 'Cancel', row);
  no.type = 'button';
  no.dataset.confirm = 'cancel';
  no.onclick = () => { confirmingQuit = false; renderControls(); };
}

function pressControl(name) {
  const controls = (state && state.controls) || {};
  if (![...(controls.available || [])].includes(name)) {
    controlFeedback = explainControl(name, (controls.refused || {})[name]);
    renderControls();
    return;
  }
  if ([...pendingCommands.values()].includes(name)) {
    /* A second click before the session answered the first is not sent:
     * say so, rather than leave the operator counting rewards that never
     * went out. The warning goes when the first is answered. */
    ignoredRepeat = name;
    controlFeedback = commandLabel(name) + ' was not sent again: the session has not answered ' +
      'the last one yet. Click again once it has.';
    renderControls();
    return;
  }
  if (name === 'quit') {
    confirmingQuit = true;
    controlFeedback = '';
    renderControls();
    return;
  }
  sendCommand(name);
}

async function sendCommand(name) {
  const requestId = crypto.randomUUID();
  pendingCommands.set(requestId, name);
  pendingSince.set(requestId, Date.now());
  ignoredRepeat = null;
  controlFeedback = '';
  renderControls();
  try {
    const response = await api('/api/command', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Alhazen-Token': token },
      body: JSON.stringify({ name: name, request_id: requestId }),
    });
    if (response.ok) {
      watchAcknowledgements();
    } else {
      pendingCommands.delete(requestId);
      controlFeedback = explainControl(name, await response.text());
    }
  } catch (error) {
    pendingCommands.delete(requestId);
    controlFeedback = commandLabel(name) + ' was not sent: ' + error.message;
  }
  renderControls();
}

/** Ask for acknowledgements while any command is waiting for one: a Reward
 *  clicked mid-trial is acknowledged long before the trial's state publish. */
async function watchAcknowledgements() {
  if (watchingAcknowledgements) return;
  watchingAcknowledgements = true;
  try {
    while (pendingCommands.size) {
      /* Each turn (at most the wait below apart) redraws the list, so a
       * command that goes unanswered says for how long. */
      renderControls();
      let retryMs = 0;
      try {
        const response = await api('/api/commands?token=' + encodeURIComponent(token) +
          '&after=' + acknowledgementSeq + '&wait_ms=2000');
        if (response.status === 200) {
          const record = await response.json();
          acknowledgementSeq = record.seq;
          takeAcknowledgements(record.commands);
          renderControls();
        } else if (response.status !== 204) {
          throw new Error('the server answered ' + response.status);
        }
      } catch (error) {
        if (pageLeaving) return;
        console.error('acknowledgements failed', error);
        retryMs = 1000;
      }
      if (retryMs) await new Promise((resolve) => setTimeout(resolve, retryMs));
    }
  } finally {
    watchingAcknowledgements = false;
  }
}

async function poll() {
  try {
    const response = await api('/api/state?token=' + encodeURIComponent(token) +
      '&revision=' + ((state && state.revision) || 0));
    if (response.ok) {
      const next = await response.json();
      /* The server long-polls and returns the same snapshot on timeout;
       * repainting an unchanged revision would only throw away the reader's
       * hover and scroll position. */
      if (next.revision !== painted) {
        state = next;
        painted = next.revision;
        render();
        /* Another page (the dashboard's frame, a second tab) may have
         * switched a stream: the server's answer is the one that counts. */
        syncStreams();
      }
    }
  } catch (error) {
    const status = byId('status');
    status.textContent = 'disconnected';
    status.dataset.state = 'disconnected';
    renderDevices(true);
  }
  if (monitorGone) return;
  setTimeout(poll, 50);
}

/* ------------------------------------------------------------------ */
/* Framed (the experiment workspace's Live session page)               */
/* ------------------------------------------------------------------ */

/* The workspace's screen height left for this page, as it last said. */
let framedViewport = 0;
let framedTold = '';
/* The Trial view the same way: its strips (response, frames, stream) come
 * and go with the trial's phase, and the plots under it must not move. */
let heldTrial = { width: 0, height: 0, section: '' };
function holdTrialHeight() {
  const view = byId('trial-view');
  if (!view || !view.style || view.hidden) return;
  const width = view.clientWidth || 0;
  if (Math.abs(width - heldTrial.width) > 1 || heldTrial.section !== section || heldTrial.room !== framedViewport) {
    heldTrial = { width: width, height: 0, section: section, room: framedViewport };
    view.style.minHeight = '';
  }
  const height = view.offsetHeight || 0;
  if (height > heldTrial.height) {
    heldTrial.height = height;
    view.style.minHeight = height + 'px';
  }
}
/* Tell the workspace the page's height and its panel groups. Nothing here is
 * private (a height, the groups' names), so any parent may read it. */
function tellFrame() {
  if (!FRAMED) return;
  holdTrialHeight();
  const shell = document.querySelector('.shell');
  const message = {
    type: 'alhazen-monitor',
    height: Math.ceil(shell ? shell.offsetHeight : document.body.offsetHeight),
    /* The session is ending and this page's server with it: the workspace
     * takes the frame away before the streams lose their answers. */
    ended: STATIC_STATE === null && (monitorGone || (!!state && TERMINAL_STATUSES.includes(state.status))),
    section: section,
    sections: framedSections.map((row) => ({ key: row[0], label: row[1], count: row[2] })),
  };
  const told = JSON.stringify(message);
  if (told === framedTold) return;
  framedTold = told;
  try { window.parent.postMessage(message, '*'); } catch (e) { /* no parent to tell */ }
}
if (FRAMED) {
  /* The workspace says which group to show (its bar took the place of the
   * Panels list) and how tall its screen is. Only a local page may: the same
   * rule as the frame-ancestors policy this page is served with. A page
   * handed its query was put in its frame by its parent, which has no origin
   * to check. */
  window.addEventListener('message', (event) => {
    if (event.source !== window.parent) return;
    if (HANDED_QUERY === null && !/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(event.origin || '')) return;
    const data = event.data || {};
    if (data.type !== 'alhazen-dashboard') return;
    if (data.leave) { pageLeaving = true; return; }
    const handed = handedTheme(data.theme);
    if (handed && handed !== theme) { theme = handed; applyTheme(theme, false); }
    if (typeof data.viewport === 'number' && data.viewport > 0 && data.viewport !== framedViewport) {
      framedViewport = data.viewport;
      drawTrialStage();
    }
    if (typeof data.section === 'string' && data.section !== section) {
      section = data.section;
      try { localStorage.setItem('alhazen-section', section); } catch (e) { /* private mode */ }
      render();
    }
    framedTold = '';
    tellFrame();
  });
  /* tellFrame holds the trial view's height, which resizes the shell this
   * observer watches: told in the observer's own callback, WebKit reports
   * "ResizeObserver loop completed with undelivered notifications". */
  let tellHandle = 0;
  new ResizeObserver(() => {
    cancelAnimationFrame(tellHandle);
    tellHandle = requestAnimationFrame(tellFrame);
  }).observe(document.querySelector('.shell'));
  tellFrame();
}

if (STATIC_STATE !== null) {
  /* The saved copy in figures/: one render, no server to poll. */
  state = STATIC_STATE;
  painted = state.revision;
  render();
} else {
  poll();
  trialLoop();
  trialStateLoop();
  /* The gaze and camera loops start once the server has said which of the
   * two streams are on (syncStreams); a page that cannot ask starts both. */
  syncStreams();
}
