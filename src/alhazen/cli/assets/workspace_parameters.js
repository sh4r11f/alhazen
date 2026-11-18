/* Alhazen experiment workspace — schema helpers for the parameter editor.
 *
 * ParameterChoices answers one question for workspace.js: given the task's
 * JSON schema (from /api/schema), the dotted path of a parameter and its
 * current value, which finite set of strings may it take? A field with such
 * a set becomes a dropdown (a multi-select for a list of strings); anything
 * else keeps a free-text control, and the text editor remains the way to
 * type a string the schema does not list.
 *
 * ParameterSections answers a second one: under which heading of the editor
 * (Stimulus, Timing, Session, Other) does a parameter's row go? See below.
 *
 * Kept apart from workspace.js, with no DOM access, so the Node tests in
 * tests/js/workspace_parameters.test.mjs can load it on its own; the browser
 * loads it first and workspace.js reads the globals `ParameterChoices` and
 * `ParameterSections`.
 */
'use strict';

const ParameterChoices = (() => {
  /**
   * Follow a local `$ref` ("#/$defs/Name") to its target and lay the
   * referring object's own keys over it, so a `default` written beside the
   * $ref wins. Anything without a $ref is returned as is, and a missing
   * value becomes {} so callers can read `.properties` without guarding.
   */
  function resolve(value, root) {
    if (value?.$ref?.startsWith('#/')) {
      // The fragment is a JSON pointer: one step per '/', with the pointer's
      // escapes undone in each step ("~1" is "/", then "~0" is "~" — in that
      // order, or "~01" would decode to "/" instead of "~1").
      const steps = value.$ref.slice(2).split('/');
      const target = steps.reduce(
        (current, key) => current?.[key.replaceAll('~1', '/').replaceAll('~0', '~')],
        root,
      );
      return {...target, ...value, $ref: undefined};
    }
    return value || {};
  }

  /**
   * The sub-schema for a parameter at `path` (an array of keys). Pydantic
   * writes an optional nested model as anyOf [model, null]; when the current
   * level has no `properties` of its own, the first alternative that does is
   * followed, so fields inside optional groups still get their choices.
   */
  function field(root, path) {
    let current = root || {};
    for (const key of path) {
      current = resolve(current, root);
      if (!current.properties) {
        const alternatives = (current.anyOf || current.oneOf || []).map((v) => resolve(v, root));
        current = alternatives.find((v) => v.properties) || current;
      }
      current = current.properties?.[key] || {};
    }
    return resolve(current, root);
  }

  /**
   * Every literal a schema allows: an `enum`, a `const`, or the union of
   * its anyOf/oneOf alternatives (a Literal["a"] | Literal["b"] field
   * arrives as alternatives, each with a const).
   */
  function enumValues(schema, root) {
    schema = resolve(schema, root);
    if (schema.enum) return schema.enum;
    if (Object.hasOwn(schema, 'const')) return [schema.const];
    return (schema.anyOf || schema.oneOf || []).flatMap((v) => enumValues(v, root));
  }

  /**
   * The dropdown for a parameter, or null when it should keep a free-text
   * control. Returns {multiple, choices}: `multiple` for a list of strings,
   * `choices` the strings to offer, deduplicated, in this order: what the
   * schema declares, the model's default(s), then the current value(s).
   */
  function describe(root, path, value) {
    const schema = field(root, path);
    // Only strings and lists of strings are this helper's business; numbers,
    // booleans and mixed arrays keep the editors renderEditor gives them.
    const multiple = Array.isArray(value) && value.every((v) => typeof v === 'string');
    if (!multiple && typeof value !== 'string') return null;
    // What the schema allows — for a list, what its items allow.
    const declared = enumValues(multiple ? schema.items || {} : schema, root)
      .filter((v) => typeof v === 'string');
    // The model's default is always offered, so a reader can go back to it.
    let defaults;
    if (multiple) defaults = Array.isArray(schema.default) ? schema.default : [];
    else defaults = [schema.default];
    // Unconstrained strings have no finite valid set. Offer the model's default
    // and current value; YAML remains available for arbitrary custom strings.
    // Keyboard bindings additionally offer the common named keys and characters.
    const isKeyBinding = !multiple && path.at(-1).endsWith('_key') && !declared.length;
    const keys = isKeyBinding
      ? [
        'space', 'return', 'escape', 'left', 'right', 'up', 'down', 'tab', 'backspace',
        ...'abcdefghijklmnopqrstuvwxyz0123456789',
      ]
      : [];
    const current = multiple ? value : [value];
    // A non-string default (null for an optional field) is dropped by the
    // final filter rather than shown as a choice.
    const choices = [...new Set([...declared, ...defaults, ...keys, ...current])]
      .filter((v) => typeof v === 'string');
    return {multiple, choices};
  }

  /**
   * Whether a launch in `mode` takes task parameters at all. Measuring the
   * rig never does; a discovered script does only if it declared a
   * parameter-file flag; the built-in session and movie modes always do.
   */
  function usesParameters(mode, scripts) {
    // Measure rig takes none, and a Training stage names its own.
    if (mode === 'measure' || mode === 'training') return false;
    const script = scripts.find((s) => s.id === mode);
    return script ? !!script.params_flag : true;
  }

  return {field, describe, usesParameters, resolve, enumValues};
})();

/** A typed value control shared by the Run page settings dialogs. */
const SettingsValue = (() => {
  const typeOf = (value) => value === null ? 'null' : Array.isArray(value) ? 'array' : typeof value;
  const defaults = {string: '', number: 0, integer: 0, boolean: false, array: [], object: {}};

  function initial(raw, root, fallback = '') {
    const schema = ParameterChoices.resolve(raw, root);
    const choice = ParameterChoices.enumValues(schema, root);
    const alternative = (schema.anyOf || schema.oneOf)?.[0];
    if (Object.hasOwn(schema, 'default')) return structuredClone(schema.default);
    if (choice.length) return choice[0];
    if (schema.properties) {
      return Object.fromEntries(Object.entries(schema.properties)
        .map(([key, child]) => [key, initial(child, root)]));
    }
    if (alternative) return initial(alternative, root, fallback);
    return structuredClone(defaults[schema.type] ?? (schema.type === 'null' ? null : fallback));
  }

  function render(value, raw, {node, root = {}, label, onInput, id, disabled = false, choices}) {
    const original = ParameterChoices.resolve(raw, root);
    const alternatives = (original.anyOf || original.oneOf || [])
      .map((entry) => ParameterChoices.resolve(entry, root));
    const type = typeOf(value);
    const schema = alternatives.find((entry) => entry.type === type
      || (type === 'number' && entry.type === 'integer')) || original;
    const childOptions = {node, root, disabled};
    const named = (control) => {
      if (id) control.id = id;
      control.setAttribute('aria-label', label);
      return control;
    };
    const button = (name, description, callback) => {
      const control = node('button', 'quiet', name);
      control.type = 'button';
      control.disabled = disabled;
      control.setAttribute('aria-label', description);
      control.addEventListener('click', callback);
      return control;
    };
    if (Array.isArray(value)) {
      const list = named(node('div', 'settings-list'));
      list.setAttribute('role', 'group');
      const items = [...value];
      const itemSchema = (i) => schema.prefixItems?.[i] ?? schema.items ?? {};
      function draw(focusIndex = null) {
        list.replaceChildren();
        items.forEach((item, index) => {
          const name = `${label} item ${index + 1}`;
          const row = node('div', 'settings-list-row');
          const control = render(item, itemSchema(index), {
            ...childOptions, label: name, onInput: (next) => {
              items[index] = next;
              onInput([...items]);
            },
          });
          row.append(control);
          if (items.length > (schema.minItems ?? 0)) {
            row.append(button('Remove', `Remove ${name}`, () => {
              items.splice(index, 1);
              onInput([...items]);
              draw(index);
            }));
          }
          list.append(row);
        });
        if (items.length < (schema.maxItems ?? Infinity)) {
          list.append(button('Add item', `Add item to ${label}`, () => {
            const index = items.length;
            const first = items[0];
            const fallback = items.length && first !== null ? defaults[typeOf(first)] : '';
            items.push(initial(itemSchema(index), root, fallback));
            onInput([...items]);
            draw(index);
          }));
        }
        if (focusIndex !== null) {
          const target = list.children[focusIndex] || list.lastElementChild;
          (target?.children[0] || target)?.focus();
        }
      }
      draw();
      return list;
    }
    if (type === 'object') {
      const group = named(node('div', 'settings-list'));
      group.setAttribute('role', 'group');
      const fields = {...value};
      for (const [key, val] of Object.entries(fields)) {
        const row = node('div', 'settings-object-row');
        const field = key.replaceAll('_', ' ');
        row.append(node('span', '', field), render(val, schema.properties?.[key], {
          ...childOptions, label: `${label} ${field}`, onInput: (next) => {
            fields[key] = next;
            onInput({...fields});
          },
        }));
        group.append(row);
      }
      if (!group.childElementCount) group.append(node('span', 'help', 'Empty mapping'));
      return group;
    }
    const allowed = (choices || ParameterChoices.enumValues(original, root))
      .filter((entry) => entry !== null && typeof entry !== 'object');
    if (allowed.length && value !== null) {
      const select = named(node('select'));
      const entries = [...new Set([...allowed, value])];
      const stringChoices = entries.every((entry) => typeof entry === 'string');
      entries.forEach((entry, index) => {
        const option = node('option', '', String(entry) || '(empty)');
        option.value = stringChoices ? entry : String(index);
        select.append(option);
      });
      select.value = stringChoices ? value : String(entries.indexOf(value));
      select.disabled = disabled;
      select.addEventListener('change', () => onInput(stringChoices ? select.value : entries[Number(select.value)]));
      return select;
    }
    if (alternatives.some((entry) => entry.type === 'null')) {
      const group = named(node('div', 'settings-list'));
      group.setAttribute('role', 'group');
      const concrete = alternatives.filter((entry) => entry.type !== 'null');
      const select = node('select');
      select.disabled = disabled;
      select.setAttribute('aria-label', `${label} value type`);
      ['Unset', ...concrete.map((entry) => entry.title || entry.type || 'Value')].forEach((name, index) => {
        const option = node('option', '', name);
        option.value = String(index);
        select.append(option);
      });
      select.value = String(value === null ? 0 : Math.max(0, concrete.indexOf(schema)) + 1);
      const host = node('div');
      const draw = (entry, next) => {
        host.replaceChildren();
        if (entry) host.append(render(next, entry, {...childOptions, label, onInput}));
      };
      select.addEventListener('change', () => {
        const entry = concrete[Number(select.value) - 1];
        const next = entry ? initial(entry, root) : null;
        onInput(next);
        draw(entry, next);
      });
      draw(value === null ? null : concrete[Number(select.value) - 1], value);
      group.append(select, host);
      return group;
    }
    const input = named(node(type === 'null' ? 'textarea' : 'input'));
    input.disabled = disabled;
    if (type === 'boolean') {
      input.type = 'checkbox';
      input.checked = value;
    } else {
      if (type === 'number') {
        input.type = 'number';
        input.step = schema.type === 'integer' ? '1' : 'any';
        input.required = true;
        if (schema.minimum !== undefined) input.min = String(schema.minimum);
        if (schema.maximum !== undefined) input.max = String(schema.maximum);
      }
      input.value = String(value);
    }
    input.addEventListener('input', () => {
      if (type === 'null') {
        try {
          onInput(JSON.parse(input.value));
          input.setCustomValidity('');
        } catch {
          input.setCustomValidity('Enter a valid JSON value.');
        }
      } else if (type === 'boolean') onInput(input.checked);
      else if (type !== 'number') onInput(input.value);
      else if (Number.isFinite(input.valueAsNumber)) onInput(input.valueAsNumber);
    });
    if (schema.pattern !== '^#[0-9a-fA-F]{6}$') return input;
    input.pattern = schema.pattern;
    input.required = true;
    input.placeholder = '#ffffff';
    input.title = 'Six-digit hex color, for example #ff8800';
    const group = node('div', 'settings-color');
    const swatch = node('span', 'settings-color-swatch');
    swatch.setAttribute('aria-hidden', 'true');
    const showColor = () => {
      swatch.style.backgroundColor = /^#[0-9a-fA-F]{6}$/.test(input.value) ? input.value : '';
    };
    input.addEventListener('input', showColor);
    showColor();
    group.append(input, swatch);
    return group;
  }

  return {render};
})();

/* ------------------------------------------------------------------ */

const ParameterSections = (() => {
  /* The sections, in the order the editor shows them; Other, last, is also
   * where a row goes that nothing declares and no rule below places.
   * alhazen.config.sections.SECTIONS holds the same list
   * (tests/unit/test_param_sections.py checks). */
  const SECTIONS = ['stimulus', 'timing', 'session', 'other'];
  const KEY = 'x-alhazen-section';
  const ORDER = SECTIONS;
  const LABELS = {stimulus: 'Stimulus', timing: 'Timing', session: 'Session', other: 'Other'};
  const {resolve} = ParameterChoices;

  /*
   * Inference, for a field nothing declares (an experiment on an alhazen
   * older than sections, or a field its author left undeclared). Drawn from
   * the four experiments' real params models (2026-10-14). A row is judged
   * by its top-level field name — so a group (paradigm, reward, block,
   * simulation, ...) stays together under one heading — split into words at
   * the underscores. The first rule that matches wins:
   *
   *   1. a Duration ({ms} or {frames}), or a name ending in _ms, _frames, or
   *      _s that is not a rate (_dva_s, _rev_s, _deg_s ...)      -> timing
   *   2. a session word (paradigm, block, trials, repeats, order, reward,
   *      subject, ...) or n_per_...                               -> session
   *   3. a response criterion (window, tolerance, threshold, clearance, key,
   *      error, settle): spatial or not, it is not the stimulus    -> other
   *   4. a timing word (timeout, duration, jitter, iti, hold, delay, ...)
   *                                                               -> timing
   *   5. a spatial unit last (_dva, _deg, _cpd, _px, _cm), a rate (_dva_s,
   *      _rev_s, _deg_s) or a stimulus word (color, contrast, size, speed,
   *      coherence, dots, stimuli, gabor, ...)                    -> stimulus
   *   6. anything else                                            -> other
   */
  const RATE_UNITS = new Set(['dva', 'deg', 'rev', 'px', 'cm', 'cyc', 'cycles']);
  const SPATIAL_UNITS = new Set(['dva', 'deg', 'cpd', 'px', 'cm']);
  const SESSION_WORDS = new Set([
    'paradigm', 'block', 'blocks', 'trial', 'trials', 'repeat', 'repeats', 'break', 'breaks',
    'session', 'failures', 'order', 'shuffle', 'seed', 'reward', 'subject', 'stages',
  ]);
  const RESPONSE_WORDS = new Set([
    'window', 'tolerance', 'threshold', 'clearance', 'key', 'keys', 'error', 'settle',
  ]);
  const TIMING_WORDS = new Set([
    'timeout', 'duration', 'jitter', 'iti', 'hold', 'dwell', 'delay', 'interval', 'soa',
    'latency', 'lifetime', 'period', 'gap',
  ]);
  const STIMULUS_WORDS = new Set([
    'color', 'colour', 'colors', 'colours', 'contrast', 'contrasts', 'luminance', 'palette',
    'palettes', 'background', 'ink', 'size', 'radius', 'diam', 'diameter', 'eccentricity', 'ecc',
    'speed', 'speeds', 'coherence', 'coherences', 'dot', 'dots', 'stimulus', 'stimuli', 'gabor',
    'orientation', 'pedestal', 'aperture', 'opacity',
  ]);
  const DURATION_KEYS = new Set(['ms', 'frames']);

  /** The section a field infers to, and the rule that said so. */
  function infer(path) {
    const name = String(path[0] ?? '');
    const words = name.toLowerCase().split('_').filter(Boolean);
    const last = words.at(-1);
    const beforeLast = words.at(-2);
    const rate = last === 's' && RATE_UNITS.has(beforeLast);
    const has = (set) => words.some((w) => set.has(w));
    if (path.length === 2 && DURATION_KEYS.has(path[1])) return {section: 'timing', rule: 'duration'};
    if (last === 'ms' || last === 'frames' || (last === 's' && words.length > 1 && !rate)) {
      return {section: 'timing', rule: 'time unit'};
    }
    if (has(SESSION_WORDS) || name.startsWith('n_per_')) return {section: 'session', rule: 'session word'};
    if (has(RESPONSE_WORDS)) return {section: 'other', rule: 'response criterion'};
    if (has(TIMING_WORDS)) return {section: 'timing', rule: 'timing word'};
    if (rate || SPATIAL_UNITS.has(last)) return {section: 'stimulus', rule: 'spatial unit'};
    if (has(STIMULUS_WORDS)) return {section: 'stimulus', rule: 'stimulus word'};
    return {section: 'other', rule: 'no rule'};
  }

  /* A schema node's own declaration: its KEY, or one of its alternatives'
   * (an optional field is anyOf [model, null], and the model's own config
   * sits on the model). Only a known name counts: anything else is read as
   * no declaration, so a newer alhazen's section never breaks this page. */
  function declared(node, root, seen = new Set()) {
    // A recursive model refers back to itself through its alternatives;
    // each $ref is followed once.
    if (node?.$ref) {
      if (seen.has(node.$ref)) return null;
      seen.add(node.$ref);
    }
    const own = resolve(node, root);
    if (SECTIONS.includes(own[KEY])) return own[KEY];
    for (const alt of [...(own.anyOf || []), ...(own.oneOf || []), ...(own.allOf || [])]) {
      const found = declared(alt, root, seen);
      if (found) return found;
    }
    return null;
  }

  /* The schema node of each step of `path`, outermost first. A key the
   * object does not name falls to its additionalProperties (a dict of
   * models: palettes.arcs is a PaletteParams). */
  function steps(root, path) {
    const nodes = [];
    let current = root || {};
    for (const key of path) {
      current = resolve(current, root);
      if (!current.properties && !current.additionalProperties) {
        const alts = (current.anyOf || current.oneOf || []).map((v) => resolve(v, root));
        current = alts.find((v) => v.properties || v.additionalProperties) || current;
      }
      const props = current.properties || {};
      if (Object.hasOwn(props, key)) current = props[key];
      else if (current.additionalProperties && typeof current.additionalProperties === 'object') {
        current = current.additionalProperties;
      } else current = {};
      nodes.push(current);
    }
    return nodes;
  }

  /**
   * Where the row for `path` goes: {section, how, rule?}. `how` is
   * 'declared' (the field says), 'inherited' (an enclosing field or model
   * says), or 'inferred' (infer() above; Other when no rule matches).
   */
  function of(root, path) {
    const nodes = steps(root, path);
    for (let i = nodes.length - 1; i >= 0; i -= 1) {
      const found = declared(nodes[i], root);
      if (found) return {section: found, how: i === nodes.length - 1 ? 'declared' : 'inherited'};
    }
    return {...infer(path), how: 'inferred'};
  }

  return {SECTIONS, ORDER, LABELS, KEY, of, infer};
})();
