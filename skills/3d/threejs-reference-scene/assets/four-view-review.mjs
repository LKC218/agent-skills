import * as THREE from 'three';

// 四个画布使用同一台正交相机和渲染器。对象由项目提供，采用建模时的标准朝向。
const views = [
  ['front', '正面', [0, 0, 1]],
  ['side', '侧面', [1, 0, 0]],
  ['back', '背面', [0, 0, -1]],
  ['top', '俯视', [0, 1, 0]],
];

function numbers(value, count) {
  return Array.isArray(value) && value.length === count && value.every(Number.isFinite);
}

function measure(part) {
  const bounds = new THREE.Box3().setFromObject(part.object, true);
  const center = part.center ? new THREE.Vector3(...part.center) : bounds.getCenter(new THREE.Vector3());
  const extent = bounds.max.clone().sub(center).max(center.clone().sub(bounds.min));
  const radius = extent.length();
  if (!(radius > 0 && Number.isFinite(radius)) || bounds.isEmpty()) {
    throw new Error('请提供具有有效尺寸的单体模型');
  }
  return { center, distance: radius * 2.2, span: part.span ?? 2.3 * Math.max(extent.x, extent.y, extent.z) };
}

function makeSelect(label, choices) {
  const select = document.createElement('select');
  select.setAttribute('aria-label', label);
  for (const [id, name] of choices) select.add(new Option(name, id));
  return select;
}

export function mountFourViewReview(
  host,
  { parts, background = 0xf3f0eb, initialPart, unit = 'm', exposure = 1.05 } = {},
) {
  if (!parts?.length) throw new Error('请提供至少一个单体');
  const byId = new Map();
  const frames = new Map();
  for (const part of parts) {
    if (
      !part.id ||
      typeof part.id !== 'string' ||
      !part.label ||
      byId.has(part.id) ||
      !part.object?.isObject3D ||
      part.object.parent ||
      (part.center !== undefined && !numbers(part.center, 3)) ||
      (part.span !== undefined && !(Number.isFinite(part.span) && part.span > 0)) ||
      (part.side !== undefined && !['left', 'right'].includes(part.side))
    ) {
      throw new Error('请检查部件标识、独立预览实例、中心、画幅和侧视方向');
    }
    for (const [key, ref] of Object.entries(part.references ?? {})) {
      if (
        !views.some(view => view[0] === key) ||
        !ref?.src ||
        !numbers(ref.origin, 2) ||
        !(Number.isFinite(ref.unitsPerPixel) && ref.unitsPerPixel > 0) ||
        (ref.crop !== undefined &&
          (!numbers(ref.crop, 4) || ref.crop[0] < 0 || ref.crop[1] < 0 || ref.crop[2] <= 0 || ref.crop[3] <= 0))
      ) {
        throw new Error('请检查参考图的方向、裁框、对齐点与像素尺度');
      }
    }
    byId.set(part.id, part);
    frames.set(part.id, measure(part));
  }

  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = exposure;

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(background);
  scene.add(new THREE.HemisphereLight(0xffffff, 0xb8ada3, 1.8));
  const keyLight = new THREE.DirectionalLight(0xffffff, 1.9);
  keyLight.position.set(3, 5, 4);
  scene.add(keyLight);
  const fillLight = new THREE.DirectionalLight(0xedf2f7, 0.9);
  fillLight.position.set(-3, 2.5, -3.5);
  scene.add(fillLight);

  const camera = new THREE.OrthographicCamera();
  const panel = document.createElement('section');
  panel.className = 'four-view-panel';

  const toolbar = document.createElement('div');
  toolbar.className = 'four-view-bar';
  toolbar.style.cssText = 'display:flex;align-items:center;gap:.75em;flex-wrap:wrap';
  const partSelect = makeSelect('预览部件', parts.map(item => [item.id, item.label]));
  if (initialPart && byId.has(initialPart)) partSelect.value = initialPart;
  const viewSelect = makeSelect('查看方向', [['all', '四视图'], ...views.map(([key, label]) => [key, label])]);

  const slider = document.createElement('input');
  slider.type = 'range';
  slider.min = '0';
  slider.max = '100';
  slider.value = '40';
  slider.setAttribute('aria-label', '参考图透明度');
  const caption = document.createElement('label');
  const readout = document.createElement('output');
  caption.append('参考图透明度 ', slider, ' ', readout);

  const scaleInfo = document.createElement('span');
  scaleInfo.className = 'four-view-scale';
  toolbar.append(partSelect, viewSelect, caption, scaleInfo);

  const grid = document.createElement('div');
  grid.className = 'four-view-grid';
  grid.style.cssText = 'display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px';
  panel.append(toolbar, grid);

  const tiles = views.map(([key, label, direction]) => {
    const tile = document.createElement('figure');
    tile.style.margin = '0';
    const title = document.createElement('figcaption');
    const square = document.createElement('div');
    square.className = 'four-view-square';
    square.style.cssText = 'position:relative;width:100%;aspect-ratio:1';
    const model = document.createElement('canvas');
    const overlay = document.createElement('canvas');
    for (const canvas of [model, overlay]) {
      canvas.style.cssText = 'position:absolute;inset:0;width:100%;height:100%';
      square.append(canvas);
    }
    overlay.style.pointerEvents = 'none';
    tile.append(title, square);
    grid.append(tile);
    return { key, label, dir: new THREE.Vector3(...direction), tile, square, title, model, overlay };
  });

  const images = new Map();
  let part = byId.get(partSelect.value) || parts[0];
  let pending = 0;
  let disposed = false;
  scene.add(part.object);

  function schedule() {
    if (!disposed && !pending) pending = requestAnimationFrame(draw);
  }

  function hasAnyReference(target) {
    return Object.keys(target.references ?? {}).length > 0;
  }

  function drawReference(tile, pixels, span) {
    const canvas = tile.overlay;
    canvas.width = canvas.height = pixels;
    const ref = part.references?.[tile.key];
    const title = tile.key === 'side' ? (part.side === 'left' ? '左视' : '右视') : tile.label;
    if (!ref) {
      tile.title.textContent = hasAnyReference(part) ? title + ' · 无参考图' : title;
      return;
    }
    if (!images.has(ref.src)) {
      const img = new Image();
      img.onload = img.onerror = schedule;
      images.set(ref.src, img);
      img.src = ref.src;
    }
    const image = images.get(ref.src);
    if (!image.complete || !image.naturalWidth) {
      tile.title.textContent = title + (image.complete ? ' · 参考图读取失败' : ' · 参考图加载中');
      return;
    }
    const [x, y, w, h] = ref.crop ?? [0, 0, image.naturalWidth, image.naturalHeight];
    if (x + w > image.naturalWidth || y + h > image.naturalHeight) {
      tile.title.textContent = title + ' · 参考图裁框越界';
      return;
    }
    const scale = (pixels * ref.unitsPerPixel) / span;
    canvas
      .getContext('2d')
      .drawImage(image, x, y, w, h, pixels / 2 - ref.origin[0] * scale, pixels / 2 - ref.origin[1] * scale, w * scale, h * scale);
    tile.title.textContent = title;
  }

  function draw() {
    pending = 0;
    const { center, span, distance } = frames.get(part.id);
    scaleInfo.textContent = `统一正交画幅 ${span.toFixed(2)} ${unit}`;
    camera.left = camera.bottom = -span / 2;
    camera.right = camera.top = span / 2;
    camera.near = distance * 0.05;
    camera.far = distance * 3;
    camera.updateProjectionMatrix();
    for (const tile of tiles) {
      if (tile.tile.hidden) continue;
      const width = tile.square.getBoundingClientRect().width;
      if (!width) continue;
      const pixels = Math.max(1, Math.round(width * Math.min(window.devicePixelRatio || 1, 2)));
      if (renderer.domElement.width !== pixels || renderer.domElement.height !== pixels) {
        renderer.setSize(pixels, pixels, false);
      }
      const sign = tile.key === 'side' && part.side === 'left' ? -1 : 1;
      camera.position.copy(center).addScaledVector(tile.dir, distance * sign);
      camera.up.set(0, tile.key === 'top' ? 0 : 1, tile.key === 'top' ? -1 : 0);
      camera.lookAt(center);
      renderer.render(scene, camera);
      tile.model.width = tile.model.height = pixels;
      tile.model.getContext('2d').drawImage(renderer.domElement, 0, 0);
      drawReference(tile, pixels, span);
    }
  }

  function showViews() {
    const key = viewSelect.value;
    grid.style.gridTemplateColumns = key === 'all' ? 'repeat(2,minmax(0,1fr))' : 'minmax(0,1fr)';
    for (const tile of tiles) tile.tile.hidden = key !== 'all' && key !== tile.key;
    const activeHasRef = tiles.some(tile => !tile.tile.hidden && part.references?.[tile.key]);
    caption.hidden = !hasAnyReference(part);
    slider.disabled = !activeHasRef;
    schedule();
  }

  function opacity() {
    for (const tile of tiles) tile.overlay.style.opacity = Number(slider.value) / 100;
    readout.value = slider.value + '%';
  }

  function switchPart(id) {
    if (!byId.has(id) || part.id === id) return;
    partSelect.value = id;
    scene.remove(part.object);
    part = byId.get(id);
    scene.add(part.object);
    showViews();
  }

  const events = new AbortController();
  partSelect.addEventListener('change', () => switchPart(partSelect.value), { signal: events.signal });
  viewSelect.addEventListener('change', showViews, { signal: events.signal });
  slider.addEventListener('input', opacity, { signal: events.signal });

  host.append(panel);
  const resize = new ResizeObserver(schedule);
  resize.observe(grid);
  opacity();
  showViews();

  return {
    selectPart: switchPart,
    redraw: schedule,
    dispose() {
      if (disposed) return;
      disposed = true;
      events.abort();
      resize.disconnect();
      cancelAnimationFrame(pending);
      for (const image of images.values()) image.onload = image.onerror = null;
      scene.remove(part.object);
      panel.remove();
      renderer.dispose();
      renderer.forceContextLoss();
    },
  };
}
