import * as THREE from './vendor/three.module.js';

const MIN_TOUCH_PX = 46;
const SCORE_EPSILON = 1e-6;
const probe = new THREE.Raycaster();
const ndc = new THREE.Vector2();
const projected = new THREE.Vector3();
const corner = new THREE.Vector3();
const worldNormal = new THREE.Vector3();

function buttonFromHit(hit, buttons, ray) {
  if (!hit) return null;
  let node = hit.object;
  let button = null;
  while (node && !button) {
    button = buttons.find(candidate => candidate.node === node) ?? null;
    node = node.parent;
  }
  if (!button) return null;
  if (hit.face) {
    worldNormal.copy(hit.face.normal).transformDirection(hit.object.matrixWorld);
    if (worldNormal.dot(ray.direction) >= 0) return null;
  }
  return button;
}

function firstButton(raycaster, model, screenPanel, buttons) {
  const surfaces = raycaster.intersectObjects([model, screenPanel].filter(Boolean), true);
  return buttonFromHit(surfaces[0], buttons, raycaster.ray);
}

function strictPick(raycaster, model, screenPanel, buttons, proxies) {
  const candidate = raycaster.intersectObjects(proxies, false)[0];
  if (!candidate) return null;
  const button = buttons.find(entry => entry.key === candidate.object.userData.key);
  if (!button) return null;
  return firstButton(raycaster, model, screenPanel, buttons) === button ? button.key : null;
}

function projectPoint(point, camera, viewport) {
  projected.copy(point).project(camera);
  return {
    x: (projected.x * 0.5 + 0.5) * viewport.width,
    y: (-projected.y * 0.5 + 0.5) * viewport.height,
  };
}

function screenBounds(object, camera, viewport) {
  const bounds = new THREE.Box3().setFromObject(object);
  if (bounds.isEmpty()) return null;
  const rect = { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity };
  for (let index = 0; index < 8; index++) {
    corner.set(
      index & 1 ? bounds.max.x : bounds.min.x,
      index & 2 ? bounds.max.y : bounds.min.y,
      index & 4 ? bounds.max.z : bounds.min.z,
    );
    const point = projectPoint(corner, camera, viewport);
    rect.left = Math.min(rect.left, point.x);
    rect.right = Math.max(rect.right, point.x);
    rect.top = Math.min(rect.top, point.y);
    rect.bottom = Math.max(rect.bottom, point.y);
  }
  return rect;
}

function touchRect(rect, minPx) {
  const centerX = (rect.left + rect.right) / 2;
  const centerY = (rect.top + rect.bottom) / 2;
  const halfWidth = Math.max((rect.right - rect.left) / 2, minPx / 2);
  const halfHeight = Math.max((rect.bottom - rect.top) / 2, minPx / 2);
  return {
    left: centerX - halfWidth,
    right: centerX + halfWidth,
    top: centerY - halfHeight,
    bottom: centerY + halfHeight,
  };
}

function rectDistanceSq(rect, x, y) {
  const dx = x < rect.left ? rect.left - x : x > rect.right ? x - rect.right : 0;
  const dy = y < rect.top ? rect.top - y : y > rect.bottom ? y - rect.bottom : 0;
  return dx * dx + dy * dy;
}

function clampToRect(rect, x, y) {
  return {
    x: Math.min(Math.max(x, rect.left), rect.right),
    y: Math.min(Math.max(y, rect.top), rect.bottom),
  };
}

function visibilitySamples(rect, pointer) {
  const nearest = clampToRect(rect, pointer.x, pointer.y);
  const centerX = (rect.left + rect.right) / 2;
  const centerY = (rect.top + rect.bottom) / 2;
  const samples = [nearest];
  for (const portion of [0.35, 0.7, 1]) {
    samples.push({
      x: nearest.x + (centerX - nearest.x) * portion,
      y: nearest.y + (centerY - nearest.y) * portion,
    });
  }
  return samples;
}

function visibleButtonAt(point, camera, viewport, model, screenPanel, buttons) {
  ndc.set(
    point.x / viewport.width * 2 - 1,
    -(point.y / viewport.height) * 2 + 1,
  );
  probe.setFromCamera(ndc, camera);
  return firstButton(probe, model, screenPanel, buttons);
}

function screenPick(raycaster, model, screenPanel, buttons, options) {
  const exact = firstButton(raycaster, model, screenPanel, buttons);
  if (exact) return exact.key;
  const { camera, pointer, viewport } = options;
  const minTargetPx = options.minTargetPx ?? MIN_TOUCH_PX;
  let best = null;
  for (const button of buttons) {
    const rect = screenBounds(button.cap ?? button.node, camera, viewport);
    if (!rect) continue;
    if (rectDistanceSq(touchRect(rect, minTargetPx), pointer.x, pointer.y) > 0) continue;
    const surface = rectDistanceSq(rect, pointer.x, pointer.y);
    const centerX = (rect.left + rect.right) / 2;
    const centerY = (rect.top + rect.bottom) / 2;
    const centerSq = (pointer.x - centerX) ** 2 + (pointer.y - centerY) ** 2;
    let visible = false;
    for (const sample of visibilitySamples(rect, pointer)) {
      if (visibleButtonAt(sample, camera, viewport, model, screenPanel, buttons) === button) {
        visible = true;
        break;
      }
    }
    if (!visible) continue;
    if (!best || surface < best.surface - SCORE_EPSILON ||
        (Math.abs(surface - best.surface) <= SCORE_EPSILON &&
         (centerSq < best.centerSq - SCORE_EPSILON ||
          (Math.abs(centerSq - best.centerSq) <= SCORE_EPSILON &&
           button.key < best.button.key)))) {
      best = { button, surface, centerSq };
    }
  }
  return best?.button.key ?? null;
}

export function pickVisibleButton(raycaster, model, screenPanel, buttons, proxies, options = null) {
  if (!options?.camera || !options?.pointer || !options?.viewport?.width || !options?.viewport?.height) {
    return strictPick(raycaster, model, screenPanel, buttons, proxies);
  }
  return screenPick(raycaster, model, screenPanel, buttons, options);
}

export function releaseButton(active, cancel) {
  if (!active) return null;
  return { key: active.key, value: cancel ? -1 : 0 };
}
