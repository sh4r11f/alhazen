/* workspace_gate.js: whether the launch row may start, said before the click.
 *
 * The backend refuses a launch whose rig config does not load (Workspace._command validates
 * it for every mode that uses a rig, Simulate included) and one its flags rule out
 * (POST /api/estimate answers status "refused"). The row must agree: the key is disabled,
 * the reason is beside it, and the chip does not read Ready. */
const Gate = (() => {
  /* What the backend would refuse this launch for: {reason, fix}, or null. `fix` names
   * the pop-out that lists what to change. `estimate` is the answer for this very launch. */
  function refusal({usesRig, rigLine, estimate} = {}) {
    if (usesRig && rigLine) return {reason: `${String(rigLine).replace(/\.$/, '')}.`, fix: 'r4-env'};
    if (estimate && estimate.status === 'refused' && estimate.reason) return {reason: String(estimate.reason), fix: ''};
    return null;
  }
  /* The chip of a row with no run in it: Ready only when Start run would start. */
  function chip(blocked) { return blocked ? ['bad', 'Cannot start'] : ['off', 'Ready']; }
  /* How the summary of the choices begins: it promises a start only when Start run would start. */
  function word(active, blocked) { return active ? 'Running' : blocked ? 'Selected' : 'Will start'; }
  /* The session number the form holds once a run has ended: the one after it, when the form still holds the run's own. */
  function nextSession(held, ran) { const n = Number(ran); return Number.isInteger(n) && n >= 1 && Number(held) === n ? String(n + 1) : String(held); }
  return {refusal, chip, word, nextSession};
})();

if (typeof window !== 'undefined') window.Gate = Gate;
