import * as T from 'three';

function roundList(vec, digits = 4) {
  return [Number(vec.x.toFixed(digits)), Number(vec.y.toFixed(digits)), Number(vec.z.toFixed(digits))];
}

function isObjectVisible(obj, stopAt) {
  let current = obj;
  while (current) {
    if (!current.visible) return false;
    if (current === stopAt) break;
    current = current.parent;
  }
  return true;
}

/**
 * 零 DOM 依赖的通用三维场景几何审计。
 * 检查 NaN/Infinity 顶点、负缩放网格（determinant < 0）、面数预算、安全边界与必需节点名。
 */
export function auditScene(
  root,
  {
    includeHidden = false,
    budget = null,
    safetyBounds = null,
    requiredNames = [],
    digits = 4,
  } = {},
) {
  root.updateWorldMatrix(true, true);

  let meshCount = 0;
  let totalTris = 0;
  let visibleTris = 0;
  let nanVertices = 0;
  const negativeScaleNames = [];
  const partTris = {};
  const bounds = new T.Box3();
  const localBox = new T.Box3();

  const countMesh = (obj, partKey) => {
    meshCount += 1;
    const geo = obj.geometry;
    const pos = geo?.getAttribute('position');
    if (pos) {
      for (let i = 0; i < pos.count; i++) {
        if (!Number.isFinite(pos.getX(i)) || !Number.isFinite(pos.getY(i)) || !Number.isFinite(pos.getZ(i))) {
          nanVertices += 1;
        }
      }
    }
    const baseTris = geo?.index ? geo.index.count / 3 : pos ? pos.count / 3 : 0;
    const tris = obj.isInstancedMesh ? baseTris * obj.count : baseTris;
    const visible = isObjectVisible(obj, root);

    totalTris += tris;
    if (visible) visibleTris += tris;
    if (partKey) partTris[partKey] = (partTris[partKey] || 0) + tris;

    if (obj.matrixWorld.determinant() < 0) {
      negativeScaleNames.push(obj.name || '(未命名网格)');
    }

    if (includeHidden || visible) {
      const source = obj.isInstancedMesh ? obj : geo;
      if (source && !source.boundingBox) source.computeBoundingBox();
      if (source?.boundingBox) {
        bounds.union(localBox.copy(source.boundingBox).applyMatrix4(obj.matrixWorld));
      }
    }
  };

  if (root.children.length) {
    for (const child of root.children) {
      const key = child.name || 'unnamed';
      child.traverse(obj => {
        if (obj.isMesh) countMesh(obj, key);
      });
      if (partTris[key] !== undefined) partTris[key] = Math.round(partTris[key]);
    }
  } else if (root.isMesh) {
    countMesh(root, root.name || 'root');
  }

  const missingNames = requiredNames.filter(name => !root.getObjectByName(name));
  const targetTris = Math.round(includeHidden ? totalTris : visibleTris);
  const trisInBudget = !budget || (targetTris >= budget[0] && targetTris <= budget[1]);

  let safetyPass = true;
  if (safetyBounds && !bounds.isEmpty()) {
    if (safetyBounds.minX !== undefined && bounds.min.x < safetyBounds.minX) safetyPass = false;
    if (safetyBounds.maxX !== undefined && bounds.max.x > safetyBounds.maxX) safetyPass = false;
    if (safetyBounds.minY !== undefined && bounds.min.y < safetyBounds.minY) safetyPass = false;
    if (safetyBounds.maxY !== undefined && bounds.max.y > safetyBounds.maxY) safetyPass = false;
    if (safetyBounds.minZ !== undefined && bounds.min.z < safetyBounds.minZ) safetyPass = false;
    if (safetyBounds.maxZ !== undefined && bounds.max.z > safetyBounds.maxZ) safetyPass = false;
  }

  const size = bounds.isEmpty() ? new T.Vector3() : bounds.getSize(new T.Vector3());

  return {
    meshCount,
    totalTris: Math.round(totalTris),
    visibleTris: Math.round(visibleTris),
    partTris,
    nanVertices,
    negativeScaleMeshes: negativeScaleNames.length,
    negativeScaleNames,
    missingNames,
    trisInBudget,
    safetyPass,
    bbox: bounds.isEmpty()
      ? null
      : {
          min: roundList(bounds.min, digits),
          max: roundList(bounds.max, digits),
          size: roundList(size, digits),
        },
    allPass:
      nanVertices === 0 &&
      negativeScaleNames.length === 0 &&
      missingNames.length === 0 &&
      trisInBudget &&
      safetyPass,
  };
}

/**
 * 按真实世界顶点（兼容 InstancedMesh）测量物体最低点与目标地面的偏差。
 */
export function measureGroundOffset(object, groundY = 0) {
  object.updateWorldMatrix(true, true);
  let minY = Infinity;
  const v = new T.Vector3();
  const instanceMat = new T.Matrix4();
  const worldMat = new T.Matrix4();

  object.traverseVisible(obj => {
    if (!obj.isMesh) return;
    const pos = obj.geometry?.getAttribute('position');
    if (!pos) return;
    if (obj.isInstancedMesh) {
      for (let i = 0; i < obj.count; i++) {
        obj.getMatrixAt(i, instanceMat);
        worldMat.multiplyMatrices(obj.matrixWorld, instanceMat);
        for (let k = 0; k < pos.count; k++) {
          v.fromBufferAttribute(pos, k).applyMatrix4(worldMat);
          if (v.y < minY) minY = v.y;
        }
      }
    } else {
      for (let k = 0; k < pos.count; k++) {
        v.fromBufferAttribute(pos, k).applyMatrix4(obj.matrixWorld);
        if (v.y < minY) minY = v.y;
      }
    }
  });

  if (!Number.isFinite(minY)) throw new Error('未能从可见网格中读取有效顶点');
  return { minY, offset: minY - groundY };
}

/**
 * 核对左右/前后对称部件关于指定坐标轴平面的包围盒镜像精度。
 */
export function checkMirrorSymmetry(leftObject, rightObject, { axis = 'x', tolerance = 0.003 } = {}) {
  leftObject.updateWorldMatrix(true, true);
  rightObject.updateWorldMatrix(true, true);
  const lb = new T.Box3().setFromObject(leftObject, true);
  const rb = new T.Box3().setFromObject(rightObject, true);
  const axes = ['x', 'y', 'z'];
  if (!axes.includes(axis)) throw new Error(`不支持的对称轴: ${axis}`);

  const details = {};
  let maxError = 0;
  for (const a of axes) {
    const errMin = a === axis ? Math.abs(lb.min[a] + rb.max[a]) : Math.abs(lb.min[a] - rb.min[a]);
    const errMax = a === axis ? Math.abs(lb.max[a] + rb.min[a]) : Math.abs(lb.max[a] - rb.max[a]);
    details[a] = { errMin, errMax };
    maxError = Math.max(maxError, errMin, errMax);
  }
  return { pass: maxError <= tolerance, maxError, details };
}

/**
 * 校验 GLB v2 二进制头并提取节点、材质、网格与贴图摘要（兼容 Node Buffer 与浏览器 ArrayBuffer）。
 */
export function verifyGlbHeader(input) {
  const bytes =
    input instanceof Uint8Array
      ? input
      : input instanceof ArrayBuffer
        ? new Uint8Array(input)
        : ArrayBuffer.isView(input)
          ? new Uint8Array(input.buffer, input.byteOffset, input.byteLength)
          : null;
  if (!bytes || bytes.byteLength < 20) {
    throw new Error('GLB 数据长度不足');
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const magic = view.getUint32(0, true);
  const version = view.getUint32(4, true);
  const length = view.getUint32(8, true);
  const jsonLen = view.getUint32(12, true);
  const jsonType = view.getUint32(16, true);
  if (magic !== 0x46546c67 || version !== 2 || jsonType !== 0x4e4f534a) {
    throw new Error('GLB 二进制头或 JSON 块标识无效');
  }
  if (20 + jsonLen > bytes.byteLength) {
    throw new Error('GLB JSON 块长度越界');
  }
  const jsonText = new TextDecoder('utf-8').decode(bytes.subarray(20, 20 + jsonLen));
  const gltf = JSON.parse(jsonText);
  return {
    byteLength: length,
    nodes: (gltf.nodes || []).map(n => n.name).filter(Boolean),
    materials: (gltf.materials || []).map(m => m.name).filter(Boolean),
    meshes: (gltf.meshes || []).length,
    images: (gltf.images || []).length,
  };
}
