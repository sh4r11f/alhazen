/* The approved page (idea 1b): Session setup with the Run output below the
 * form, and Live session as the Run output on its own page. */
(function () {
  'use strict';
  const S4 = window.S4;
  const K = window.K;
  /* Idea 1 with the round 2 Signal menu: Session setup is idea 1's Run page
   * (while a run is active or over the form folds to one line; settings=1
   * unfolds it); Live session is the same Run output without the form. */
  S4.mount({n: '1b', name: 'Run output below, Session menu', startSub: '', menu: true, ui: window.U5, live(ctx) {
    const none = ctx.state === 'ready' ? `<p class="norun"><b>No session running.</b><span class="muted">Below is the last session that recorded trials.</span><a class="key" href="#/setup">Go to Session setup</a></p>` : '';
    return `<section class="panel out" aria-label="Live session">${none}${S4.output({lead: ctx.state === 'ready' ? '' : S4.launch('head'), first: 'live', last: K.sessions.find((s) => s.hasData)})}${S4.recent()}</section>`;
  }, run(ctx) {
    const st = ctx.state, busy = ['running', 'done', 'stopped'].includes(st), open = !busy || ctx.q.get('settings') === '1';
    const form = open
      ? S4.form({cols: 2, head: busy ? `<a class="key" href="${S4.runHref({settings: null})}">Hide settings</a>` : ''})
      : `<section class="panel cfg-fold" aria-labelledby="cfg-title"><h2 id="cfg-title">Configure a run</h2><p class="sum">${st === 'running' ? 'Running' : 'Last started'}: ${window.K.esc(S4.ranSummary())}</p><a class="key" href="${S4.runHref({settings: 1})}">${st === 'running' ? 'Show settings' : 'Change settings'}</a></section>`;
    const body = st === 'ready'
      ? `<div class="out-head"><h2>Run output</h2><span class="runline">The run opens here when you press Start run.</span></div>`
      : S4.output({chip: false});
    return `${form}<section class="panel out" aria-label="Run output">${S4.launch('row')}${body}${S4.recent()}</section>`;
  }});
})();
