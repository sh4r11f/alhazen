/* Alhazen experiment workspace — the Training panel (a training ladder's
 * stages on the Run page) and the History page's training summary.
 *
 * A ladder (alhazen.training.ladder) is the stages a monkey climbs toward an
 * experiment's final task. In Training mode the Run page shows it as a
 * ladder: the stages in order, each with what it pays, its criterion when it
 * declares one, and how the chosen subject has done there (sessions, finished
 * trials, success rate, from GET /api/training). The operator chooses the
 * stage; a criterion is only ever shown as a recommendation, never acted on.
 *
 *   TrainingLadder.historyPanel(answer, {node, panel}) -> element | null
 *
 * Everything shown is text: ladder files are written by people.
 */
'use strict';

const TrainingLadder = (() => {
  /* What a recommendation verdict looks like: the lamp's state and its word. */
  const VERDICTS = {
    advance: ['ok', 'Criterion met — consider the next stage'],
    'go back': ['bad', 'Criterion says go back a stage'],
    stay: ['run', 'Not met yet — stay'],
    'too few trials': ['none', 'Too few trials to judge'],
  };

  function percent(x) {
    return x === null || x === undefined ? '—' : `${Math.round(100 * x)}%`;
  }

  /* A delivery in words: "2 × 200 ms". */
  function pulses(p) {
    if (!p) return null;
    if (p.volume_ul) return `${p.volume_ul} µL in ${p.pulse_ms ?? 200} ms pulses`;
    const n = p.n_pulses ?? 2;
    if (n === 0) return 'nothing';
    return `${n} × ${p.pulse_ms ?? 200} ms`;
  }

  /* A criterion in words: "success ≥ 80% over the last 100 (from 50)". */
  function criterionText(c) {
    if (!c) return null;
    const names = {success_rate: 'success', completed_rate: 'completed', mean_rt_ms: 'mean RT'};
    const say = (entries, op) => Object.entries(entries || {}).map(([k, v]) => {
      const value = k.endsWith('_rate') ? `${Math.round(100 * v)}%` : `${v}`;
      return `${names[k] || k} ${op} ${value}`;
    });
    const parts = [...say(c.promote_when, '≥')];
    const back = say(c.demote_when, '≤');
    const over = `over the last ${c.window} trials (judged from ${c.min_trials})`;
    let text = parts.length ? `${parts.join(' and ')} ${over}` : `Judged ${over}`;
    if (back.length) text += `; back if ${back.join(' or ')}`;
    return text;
  }

  /* The History page's training summary: per ladder, per stage, the sessions
   * run at it with their success rates, and per subject the criterion's
   * recommendation. Null when the experiment has no ladder. */
  function historyPanel(answer, {node, panel}) {
    const ladders = answer?.ladders || [];
    if (!ladders.length) return null;
    const total = ladders.reduce((n, l) => n + (l.stages || [])
      .reduce((m, s) => m + (s.sessions?.length || 0), 0), 0);
    const box = panel('TRAINING LADDERS', 'Training', node('span', 'm-count', String(total)));
    if (answer.error) box.append(node('p', 'help launch-warning', answer.error));
    for (const ladder of ladders) {
      const section = node('section', 'tl-history');
      section.append(node('h4', 'tl-history-title', ladder.title || ladder.label));
      if (ladder.error) {
        section.append(node('p', 'help launch-warning', ladder.error));
        box.append(section);
        continue;
      }
      const list = node('ol', 'tl-history-stages');
      for (const stage of ladder.stages) {
        const item = node('li', 'tl-history-stage');
        const head = node('div', 'tl-history-head');
        head.append(node('span', 'tl-mark', String(stage.number)),
          node('span', 'tl-title', stage.title),
          node('span', 'tl-k', `pays ${stage.success}`),
          node('span', 'tl-counts', stage.training_sessions
            ? `${stage.training_sessions} session${stage.training_sessions === 1 ? '' : 's'} · `
              + `${stage.successes}/${stage.finished} · ${percent(stage.success_rate)}`
            : 'no training sessions'));
        if (stage.rehearsal_sessions) {
          head.append(node('span', 'tl-muted', `+ ${stage.rehearsal_sessions} rehearsal`));
        }
        item.append(head);
        for (const [code, mine] of Object.entries(stage.subjects || {})) {
          if (!mine.recommendation) continue;
          const [state, words] = VERDICTS[mine.recommendation.verdict] || ['none', mine.recommendation.verdict];
          const lamp = node('span', 'tl-verdict', `sub-${code}: ${words}`);
          lamp.dataset.state = state;
          item.append(lamp);
        }
        if (stage.sessions?.length) {
          const wrap = node('div', 'm-table-wrap');
          const table = node('table', 'm-table tl-sessions');
          const head2 = node('tr');
          for (const c of ['Date', 'Subject', 'Session', 'Kind', 'Finished', 'Success']) {
            head2.append(node('th', '', c));
          }
          table.append(head2);
          for (const s of [...stage.sessions].reverse()) {
            const row = node('tr');
            row.dataset.kind = s.kind;
            row.append(node('td', 'tl-mono', s.date || ''),
              node('td', '', `sub-${s.subject}`),
              node('td', 'tl-mono', `ses-${String(s.session).padStart(3, '0')} run-${String(s.run).padStart(2, '0')}`),
              node('td', '', s.kind === 'rehearsal' ? 'rehearsal' : 'training'),
              node('td', 'tl-mono', `${s.successes}/${s.finished}`));
            const cell = node('td', 'tl-success');
            const inner = node('span', 'tl-success-inner');
            const meter = node('span', 'tl-meter');
            const fill = node('span', 'tl-fill');
            fill.style.width = `${s.success_rate === null ? 0 : Math.round(100 * s.success_rate)}%`;
            meter.append(fill);
            inner.append(node('span', 'tl-rate', percent(s.success_rate)), meter);
            cell.append(inner);
            row.append(cell);
            table.append(row);
          }
          wrap.append(table);
          item.append(wrap);
        }
        list.append(item);
      }
      section.append(list);
      box.append(section);
    }
    return box;
  }

  return {historyPanel, criterionText, pulses};
})();

if (typeof window !== 'undefined') window.TrainingLadder = TrainingLadder;
