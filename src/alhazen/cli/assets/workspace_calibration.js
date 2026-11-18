/* Geometry and pulse timing for the Workspace's calibration preset preview. */
'use strict';

const CalibrationChoice = (() => {
  /* The trackers that draw a calibration target (models.py
   * TARGET_DRAWING_BACKENDS): the two real ones and the mouse stand-in. */
  const DRAWING_BACKENDS = ['eyelink', 'viewpixx', 'mouse_sim'];
  /* The modes that calibrate the rig's own tracker (modes.flag_refusal). */
  const CALIBRATING_MODES = ['run', 'test', 'training'];
  const TAN_ONE_DEG = Math.tan(Math.PI / 180);

  /** Whether `rig` (its merged settings, /api/rig) has a tracker that draws
   *  a calibration target. */
  function drawsTarget(rig) {
    return DRAWING_BACKENDS.includes(rig?.devices?.eyetracker?.backend);
  }

  /** The rig's target with the defaults reported by the project's Alhazen. */
  function fromRig(rig, defaults) {
    const own = rig?.devices?.eyetracker?.calibration_target || {};
    return {
      appearance: own.appearance ?? defaults.appearance,
      dot_size_px: own.dot_size_px ?? defaults.dot_size_px ?? 24,
      dot_color: own.dot_color ?? defaults.dot_color ?? '#000000',
      images: [...(own.images ?? defaults.images ?? [])],
      image_size_dva: own.image_size_dva ?? defaults.image_size_dva,
      motion: own.motion ?? defaults.motion,
      pulse: {...defaults.pulse, ...(own.pulse || {})},
    };
  }

  /** The pulse's size multiple at `elapsedS` after onset: the raised cosine
   *  alhazen draws on the rig (calibration_targets.pulse_scale). */
  function pulseScale(elapsedS, pulse) {
    const t = Math.max(elapsedS, 0);
    const swing = (1 - Math.cos(2 * Math.PI * pulse.rate_hz * t)) / 2;
    return pulse.min_scale + (pulse.max_scale - pulse.min_scale) * swing;
  }

  /** Screen px per degree on this monitor: the linear model alhazen's
   *  Screen uses (display/screen.py), or null when the rig does not say. */
  function pxPerDeg(monitor) {
    const {width_px: w, width_cm: cm, distance_cm: d} = monitor || {};
    if (!(w > 0 && cm > 0 && d > 0)) return null;
    return (w / cm) * d * TAN_ONE_DEG;
  }

  /** The target's still diameter in rig px, or null without monitor geometry. */
  function stillPx(current, monitor) {
    if (current.appearance === 'standard') return current.dot_size_px;
    const scale = pxPerDeg(monitor);
    return scale === null ? null : current.image_size_dva * scale;
  }

  return {
    CALIBRATING_MODES,
    drawsTarget,
    fromRig,
    pulseScale,
    pxPerDeg,
    stillPx,
  };
})();
