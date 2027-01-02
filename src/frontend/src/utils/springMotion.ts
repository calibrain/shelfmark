export interface SpringConfig {
  response: number;
  dampingFraction: number;
  restDelta?: number;
  restSpeed?: number;
}

export interface SpringState {
  position: number;
  velocity: number;
}

export interface SpringStep extends SpringState {
  done: boolean;
}

const DEFAULT_REST_DELTA = 0.001;
const DEFAULT_REST_SPEED = 0.01;
const MAX_DT_SECONDS = 0.064;
const SUBSTEP_SECONDS = 1 / 240;

/**
 * Advance one damped spring step using the same response/dampingFraction
 * semantics as SwiftUI springs (response = natural period, damping fraction
 * 1 = critically damped, < 1 = slight overshoot).
 */
export function stepSpring(
  state: SpringState,
  target: number,
  dtSeconds: number,
  config: SpringConfig,
): SpringStep {
  const restDelta = config.restDelta ?? DEFAULT_REST_DELTA;
  const restSpeed = config.restSpeed ?? DEFAULT_REST_SPEED;
  const atRest = (position: number, velocity: number) =>
    Math.abs(position - target) <= restDelta && Math.abs(velocity) <= restSpeed;

  if (!(dtSeconds > 0)) {
    return { ...state, done: atRest(state.position, state.velocity) };
  }

  const dt = Math.min(dtSeconds, MAX_DT_SECONDS);
  const omega = (2 * Math.PI) / Math.max(config.response, 0.001);
  const stiffness = omega * omega;
  const damping = 2 * config.dampingFraction * omega;
  const steps = Math.max(1, Math.ceil(dt / SUBSTEP_SECONDS));
  const h = dt / steps;

  let position = state.position;
  let velocity = state.velocity;
  for (let step = 0; step < steps; step += 1) {
    const acceleration = stiffness * (target - position) - damping * velocity;
    velocity += acceleration * h;
    position += velocity * h;
  }

  return { position, velocity, done: atRest(position, velocity) };
}

/** A snappy response/damping pair for swipe settles: ~130ms to 90%, ~2.4% overshoot. */
export const SWIPE_SPRING_CONFIG: SpringConfig = {
  response: 0.3,
  dampingFraction: 0.74,
};
