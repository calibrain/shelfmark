import { describe, expect, it } from 'vitest';

import { SWIPE_SPRING_CONFIG, stepSpring, type SpringConfig } from '../utils/springMotion';

const STEP_MS = 1000 / 120;

function simulate(
  start: { position: number; velocity: number },
  target: number,
  config: SpringConfig,
  maxMs = 2000,
) {
  let state = start;
  let elapsed = 0;
  let peak = start.position;
  let done = false;
  let ninetyAt: number | null = null;
  while (elapsed < maxMs) {
    const step = stepSpring(state, target, STEP_MS / 1000, config);
    state = { position: step.position, velocity: step.velocity };
    elapsed += STEP_MS;
    peak = Math.max(peak, state.position);
    if (ninetyAt === null && Math.abs(state.position - target) <= Math.abs(start.position - target) * 0.1) {
      ninetyAt = elapsed;
    }
    if (step.done) {
      done = true;
      break;
    }
  }
  return { state, elapsed, done, peak, ninetyAt };
}

describe('stepSpring', () => {
  it('settles at the target with zero velocity', () => {
    const result = simulate({ position: 0, velocity: 0 }, 1, SWIPE_SPRING_CONFIG);
    expect(result.done).toBe(true);
    expect(result.state.position).toBeCloseTo(1, 2);
    expect(Math.abs(result.state.velocity)).toBeLessThan(0.05);
  });

  it('is velocity-aware and settles a flick faster than a slow release', () => {
    const flick = simulate({ position: 0.45, velocity: 4 }, 1, SWIPE_SPRING_CONFIG);
    const slow = simulate({ position: 0.45, velocity: 0 }, 1, SWIPE_SPRING_CONFIG);
    expect(flick.ninetyAt).not.toBeNull();
    expect(slow.ninetyAt).not.toBeNull();
    if (flick.ninetyAt === null || slow.ninetyAt === null) {
      return;
    }
    expect(flick.ninetyAt).toBeLessThan(slow.ninetyAt);
  });

  it('springs back toward zero from a drag offset', () => {
    const result = simulate({ position: 12, velocity: -120 }, 0, SWIPE_SPRING_CONFIG);
    expect(result.done).toBe(true);
    expect(result.state.position).toBeCloseTo(0, 1);
  });

  it('overshoots slightly underdamped and not at all when critically damped', () => {
    const springy = simulate({ position: 0, velocity: 0 }, 1, SWIPE_SPRING_CONFIG);
    const critical = simulate(
      { position: 0, velocity: 0 },
      1,
      { response: 0.36, dampingFraction: 1 },
    );
    expect(springy.peak).toBeGreaterThan(1);
    expect(springy.peak).toBeLessThan(1.05);
    expect(critical.peak).toBeLessThanOrEqual(1);
  });

  it('does not advance on a zero or negative time step', () => {
    const step = stepSpring(
      { position: 0.5, velocity: 2 },
      1,
      0,
      SWIPE_SPRING_CONFIG,
    );
    expect(step.position).toBe(0.5);
    expect(step.velocity).toBe(2);
    expect(step.done).toBe(false);
  });
});
