import test from 'node:test';
import assert from 'node:assert/strict';
import * as THREE from '../assets/watch_sim/vendor/three.module.js';
import { pickVisibleButton, releaseButton } from '../assets/watch_sim/picking.js';

function cameraAtFront() {
  const camera = new THREE.PerspectiveCamera(36, 1, 0.01, 1000);
  camera.position.set(0, 0, 5);
  camera.lookAt(0, 0, 0);
  camera.updateMatrixWorld(true);
  return camera;
}

function raycasterAt(x, y, camera, size = 400) {
  const raycaster = new THREE.Raycaster();
  raycaster.setFromCamera(new THREE.Vector2(x / size * 2 - 1, -(y / size) * 2 + 1), camera);
  return raycaster;
}

function addButton(model, x, size) {
  const button = new THREE.Group();
  button.position.x = x;
  const cap = new THREE.Mesh(
    new THREE.BoxGeometry(size, size, size),
    new THREE.MeshBasicMaterial(),
  );
  button.add(cap);
  model.add(button);
  return { button, cap };
}

function pickAt(x, y, model, buttons, camera, size = 400) {
  return pickVisibleButton(raycasterAt(x, y, camera, size), model, null, buttons, [], {
    camera,
    pointer: { x, y },
    viewport: { width: size, height: size },
  });
}

test('a padded key target cannot pierce a nearer visible surface', () => {
  const model = new THREE.Group();
  const button = new THREE.Group();
  const cap = new THREE.Mesh(new THREE.BoxGeometry(0.3, 0.3, 0.2), new THREE.MeshBasicMaterial());
  button.add(cap);
  model.add(button);
  const proxy = new THREE.Mesh(new THREE.BoxGeometry(0.8, 0.8, 2));
  proxy.userData.key = 2;
  proxy.updateMatrixWorld(true);
  const ray = new THREE.Raycaster(new THREE.Vector3(0, 0, 5), new THREE.Vector3(0, 0, -1));
  model.updateMatrixWorld(true);
  const buttons = [{ key: 2, node: button }];
  assert.equal(pickVisibleButton(ray, model, null, buttons, [proxy]), 2);

  // The blocker lies behind the proxy's front but in front of the actuator.
  const blocker = new THREE.Mesh(new THREE.BoxGeometry(0.4, 0.4, 0.1), new THREE.MeshBasicMaterial());
  blocker.position.z = 0.5;
  model.add(blocker);
  model.updateMatrixWorld(true);
  assert.equal(pickVisibleButton(ray, model, null, buttons, [proxy]), null);

  model.remove(blocker);
  ray.ray.origin.x = 0.3;
  // Broad phase intersects, but the actual physical key does not.
  assert.equal(pickVisibleButton(ray, model, null, buttons, [proxy]), null);
});

test('a near miss inside the minimum touch target picks the small key', () => {
  const camera = cameraAtFront();
  const model = new THREE.Group();
  const { button, cap } = addButton(model, 0, 0.1);
  model.updateMatrixWorld(true);
  const buttons = [{ key: 2, node: button, cap }];

  assert.equal(pickAt(220, 200, model, buttons, camera), 2);
  assert.equal(pickAt(230, 200, model, buttons, camera), null);
});

test('overlapping touch targets choose the nearest visible key deterministically', () => {
  const camera = cameraAtFront();
  const model = new THREE.Group();
  const left = addButton(model, -0.12, 0.08);
  const right = addButton(model, 0.12, 0.08);
  model.updateMatrixWorld(true);
  const buttons = [
    { key: 0, node: left.button, cap: left.cap },
    { key: 2, node: right.button, cap: right.cap },
  ];

  assert.equal(pickAt(205, 200, model, buttons, camera), 2);
  assert.equal(pickAt(200, 200, model, buttons, camera), 0);
});

test('a nearer visible surface blocks the expanded touch target', () => {
  const camera = cameraAtFront();
  const model = new THREE.Group();
  const { button, cap } = addButton(model, 0, 0.1);
  const blocker = new THREE.Mesh(
    new THREE.BoxGeometry(0.6, 0.6, 0.1),
    new THREE.MeshBasicMaterial(),
  );
  blocker.position.z = 0.5;
  model.add(blocker);
  model.updateMatrixWorld(true);
  const buttons = [{ key: 2, node: button, cap }];

  assert.equal(pickAt(200, 200, model, buttons, camera), null);
});

test('short press releases the normal value and cancel clears the press', () => {
  assert.deepEqual(releaseButton({ key: 2 }, false), { key: 2, value: 0 });
  assert.deepEqual(releaseButton({ key: 2 }, true), { key: 2, value: -1 });
  assert.equal(releaseButton(null, false), null);
});
