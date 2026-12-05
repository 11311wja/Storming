"use strict";

(() => {
const data = window.stormingExplorerData;
if (!data) {
  document.querySelector("#readout").textContent = "Could not open the map. Keep the result files together and reopen the page.";
  return;
}
const map = document.querySelector("#map");
const ctx = map.getContext("2d");
const scaleBar = document.querySelector("#scale");
const readout = document.querySelector("#readout");
const [left, bottom, right, top] = data.bounds;
const [a, b, c, d, e, f] = data.transform;
const mapWidth = right - left;
const mapHeight = top - bottom;
const [minimum, maximum] = data.elevationRange ?? [0, 0];
const elevationAt = index => data.elevations[index] ?? NaN;
const reduced = data.rows !== data.gridRows || data.cols !== data.gridCols;
const idleHint = readout.textContent;
const formatter = new Intl.NumberFormat("en-US", {maximumFractionDigits: 1});
const number = value => formatter.format(value);
const layers = Object.fromEntries([...document.querySelectorAll("[data-layer]")].map(input => [input.dataset.layer, input]));
const modes = [...document.querySelectorAll("[data-mode]")];
const size = {width: 0, height: 0, ratio: 1};
const camera = {zoom: 1, x: 0, y: 0, fit: 1};
let drag = null;
let cursor = null;
let drawQueued = false;

document.querySelector("#extent").textContent = `${number(mapWidth)} × ${number(mapHeight)} m`;
document.querySelector("#projection").textContent = data.crs;
document.querySelector("#min-elevation").textContent = data.elevationRange ? number(minimum) : "—";
document.querySelector("#max-elevation").textContent = data.elevationRange ? number(maximum) : "—";

function pixelsToMap(col, row) {
  return [a * col + b * row + c - left, top - (d * col + e * row + f)];
}

function addLine(path, positions, project, close = false) {
  path.moveTo(...project(...positions[0]));
  for (const point of positions.slice(1)) path.lineTo(...project(...point));
  if (close) path.closePath();
}

function polygonPath(geometry) {
  const path = new Path2D();
  const polygons = geometry.type === "Polygon" ? [geometry.coordinates] : (geometry.coordinates ?? []);
  for (const polygon of polygons) {
    for (const ring of polygon) addLine(path, ring, (x, y) => [x - left, top - y], true);
  }
  return path;
}

const boundary = new Path2D();
addLine(boundary, [[0, 0], [data.cols, 0], [data.cols, data.rows], [0, data.rows]], pixelsToMap, true);
const corridor = polygonPath(data.corridor);
const roadPaths = data.roads.map(road => {
  const line = new Path2D();
  addLine(line, road.line.coordinates, (x, y) => [x - left, top - y]);
  return {...road, line, footprint: polygonPath(road.footprint)};
});
const housePaths = data.houses.map(house => ({...house, footprint: polygonPath(house.footprint)}));
const areaStyles = {water: ["#69bce7", "#22536f"], blocking: ["#b58acb", "#513365"]};
const areaPaths = Object.fromEntries(Object.entries(data.areas ?? {}).map(([key, areas]) => [
  key, areas.map(area => ({...area, footprint: polygonPath(area.footprint)})),
]));

function makeRaster() {
  const raster = document.createElement("canvas");
  raster.width = data.cols;
  raster.height = data.rows;
  const rasterCtx = raster.getContext("2d");
  const image = rasterCtx.createImageData(data.cols, data.rows);
  const palette = [[20, 92, 113], [109, 169, 155], [197, 222, 178]];
  for (let index = 0; index < data.rows * data.cols; index++) {
    const elevation = elevationAt(index);
    if (Number.isNaN(elevation)) continue;
    const t = (elevation - minimum) / (maximum - minimum || 1);
    const start = t < 0.5 ? palette[0] : palette[1];
    const end = t < 0.5 ? palette[1] : palette[2];
    const mix = t < 0.5 ? t * 2 : (t - 0.5) * 2;
    for (let channel = 0; channel < 3; channel++) {
      image.data[4 * index + channel] = start[channel] + mix * (end[channel] - start[channel]);
    }
    image.data[4 * index + 3] = 255;
  }
  rasterCtx.putImageData(image, 0, 0);
  return raster;
}

function makeContours() {
  const path = new Path2D();
  const offsets = [[0, 0], [1, 0], [1, 1], [0, 1]];
  const interval = Math.max(0.5, Math.ceil((maximum - minimum) / 26));
  const at = (row, col) => elevationAt(row * data.cols + col);
  for (let row = 0; row < data.rows - 1; row++) {
    for (let col = 0; col < data.cols - 1; col++) {
      const corners = offsets.map(([x, y]) => at(row + y, col + x));
      if (corners.some(Number.isNaN)) continue;
      const low = Math.min(...corners), high = Math.max(...corners);
      for (let level = Math.floor(low / interval + 1) * interval; level <= high; level += interval) {
        const hits = [];
        for (let i = 0; i < 4; i++) {
          const j = (i + 1) % 4;
          if ((corners[i] >= level) === (corners[j] >= level)) continue;
          const t = (level - corners[i]) / (corners[j] - corners[i]);
          const x = col + 0.5 + offsets[i][0] + t * (offsets[j][0] - offsets[i][0]);
          const y = row + 0.5 + offsets[i][1] + t * (offsets[j][1] - offsets[i][1]);
          hits.push(pixelsToMap(x, y));
        }
        if (hits.length === 4) {
          const centre = corners.reduce((sum, z) => sum + z, 0) / 4;
          if ((centre >= level) !== (corners[0] >= level)) hits.push(hits.shift());
        }
        for (let i = 0; i + 1 < hits.length; i += 2) {
          path.moveTo(...hits[i]);
          path.lineTo(...hits[i + 1]);
        }
      }
    }
  }
  return path;
}

const raster = makeRaster();
const contours = makeContours();

function draw() {
  drawQueued = false;
  const scale = camera.fit * camera.zoom;
  ctx.setTransform(size.ratio, 0, 0, size.ratio, 0, 0);
  ctx.clearRect(0, 0, size.width, size.height);
  ctx.save();
  ctx.translate(camera.x, camera.y);
  ctx.scale(scale, scale);
  ctx.fillStyle = "#f7f9fa";
  ctx.fill(boundary);
  ctx.save();
  ctx.clip(boundary);

  if (layers.terrain.checked) {
    ctx.save();
    ctx.transform(a, -d, b, -e, c - left, top - f);
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(raster, 0, 0);
    ctx.restore();
  }
  if (layers.contours.checked) {
    ctx.lineWidth = 0.8 / scale;
    ctx.strokeStyle = layers.terrain.checked ? "#15374675" : "#99a9b5";
    ctx.stroke(contours);
  }
  for (const [key, paths] of Object.entries(areaPaths)) {
    if (!layers[key]?.checked) continue;
    [ctx.fillStyle, ctx.strokeStyle] = areaStyles[key];
    ctx.lineWidth = 1.4 / scale;
    for (const {footprint} of paths) {
      ctx.fill(footprint, "evenodd");
      ctx.stroke(footprint);
    }
  }
  if (layers.roads.checked) {
    ctx.fillStyle = "#fff4b6";
    ctx.strokeStyle = "#18364b";
    ctx.lineWidth = 1.65 / scale;
    ctx.fill(corridor, "evenodd");
    ctx.stroke(corridor);
    ctx.lineWidth = 1.1 / scale;
    ctx.setLineDash([8 / scale, 6 / scale]);
    for (const road of roadPaths) ctx.stroke(road.line);
    ctx.setLineDash([]);
  }
  if (layers.houses.checked) {
    ctx.fillStyle = "#ff947a";
    ctx.strokeStyle = "#1c3041";
    ctx.lineWidth = 1.75 / scale;
    for (const house of housePaths) {
      ctx.fill(house.footprint, "evenodd");
      ctx.stroke(house.footprint);
    }
  }
  ctx.restore();
  ctx.strokeStyle = "#263e54";
  ctx.lineWidth = 1.35 / scale;
  ctx.stroke(boundary);
  ctx.restore();
  const maxMetres = 100 / scale;
  const magnitude = 10 ** Math.floor(Math.log10(maxMetres));
  const distance = [5, 2, 1].find(multiplier => multiplier * magnitude <= maxMetres) * magnitude;
  scaleBar.style.width = `${Math.round(scale * distance)}px`;
  scaleBar.textContent = `${number(distance)} m`;
}

function refresh() {
  if (!drawQueued) {
    drawQueued = true;
    window.requestAnimationFrame(draw);
  }
  inspect(cursor);
}

function resetCamera() {
  camera.zoom = 1;
  camera.x = (size.width - mapWidth * camera.fit) / 2;
  camera.y = (size.height - mapHeight * camera.fit) / 2;
  refresh();
}

function measure() {
  const savedScale = camera.fit * camera.zoom;
  const savedCentre = [(size.width / 2 - camera.x) / savedScale, (size.height / 2 - camera.y) / savedScale];
  const initial = size.width === 0;
  size.width = map.clientWidth;
  size.height = map.clientHeight;
  if (!size.width || !size.height) return;
  size.ratio = Math.min(window.devicePixelRatio || 1, 3);
  map.width = Math.round(size.width * size.ratio);
  map.height = Math.round(size.height * size.ratio);
  const margin = size.width < 520 ? 64 : 83;
  camera.fit = Math.min((size.width - margin) / mapWidth, (size.height - margin) / mapHeight);
  if (initial || camera.zoom === 1) {
    resetCamera();
  } else {
    camera.x = size.width / 2 - savedCentre[0] * camera.fit * camera.zoom;
    camera.y = size.height / 2 - savedCentre[1] * camera.fit * camera.zoom;
    refresh();
  }
}

function zoomBy(factor, x = size.width / 2, y = size.height / 2) {
  const zoom = Math.max(0.5, Math.min(10, camera.zoom * factor));
  const ratio = zoom / camera.zoom;
  camera.x = x - (x - camera.x) * ratio;
  camera.y = y - (y - camera.y) * ratio;
  camera.zoom = zoom;
  refresh();
}

function eventPoint(event) {
  const rect = map.getBoundingClientRect();
  return [event.clientX - rect.left, event.clientY - rect.top];
}

function featureAt(paths, x, y) {
  return paths.find(feature => ctx.isPointInPath(feature.footprint, x, y, "evenodd"));
}

function inspect(point) {
  if (!point) {
    readout.textContent = idleHint;
    return;
  }
  const scale = camera.zoom * camera.fit;
  const x = (point[0] - camera.x) / scale;
  const y = (point[1] - camera.y) / scale;
  const east = x + left;
  const north = top - y;
  const determinant = a * e - b * d;
  const col = Math.floor((e * (east - c) - b * (north - f)) / determinant);
  const row = Math.floor((a * (north - f) - d * (east - c)) / determinant);
  if (col < 0 || col >= data.cols || row < 0 || row >= data.rows) {
    readout.textContent = idleHint;
    return;
  }
  ctx.save();
  ctx.resetTransform();
  const feature = (layers.houses.checked && featureAt(housePaths, x, y))
    || (layers.roads.checked && featureAt(roadPaths, x, y))
    || (layers.blocking?.checked && featureAt(areaPaths.blocking, x, y))
    || (layers.water?.checked && featureAt(areaPaths.water, x, y));
  ctx.restore();
  const elevation = elevationAt(row * data.cols + col);
  const sample = Number.isNaN(elevation) ? "No elevation data" : `${reduced ? "≈ " : ""}${number(elevation)} m elevation`;
  readout.textContent = [feature?.id, sample, `${number(east)} E · ${number(north)} N`].filter(Boolean).join("  |  ");
}

function updateMode() {
  const showRelief = layers.terrain.checked || layers.contours.checked;
  for (const button of modes) {
    button.setAttribute("aria-pressed", (button.dataset.mode === "elevation") === showRelief);
  }
  refresh();
}

for (const button of modes) {
  button.addEventListener("click", () => {
    const elevation = button.dataset.mode === "elevation";
    layers.terrain.checked = elevation;
    layers.contours.checked = elevation;
    updateMode();
  });
}
for (const input of Object.values(layers)) input.addEventListener("change", updateMode);
document.querySelector("#zoom-in").addEventListener("click", () => zoomBy(1.25));
document.querySelector("#zoom-out").addEventListener("click", () => zoomBy(0.8));
document.querySelector("#reset").addEventListener("click", resetCamera);

map.addEventListener("pointerdown", event => {
  if (!event.isPrimary || event.button !== 0) return;
  cursor = eventPoint(event);
  drag = {pointer: event.pointerId, x: cursor[0] - camera.x, y: cursor[1] - camera.y};
  map.setPointerCapture(event.pointerId);
  inspect(cursor);
});
map.addEventListener("pointermove", event => {
  if (!event.isPrimary) return;
  cursor = eventPoint(event);
  if (drag?.pointer === event.pointerId) {
    camera.x = cursor[0] - drag.x;
    camera.y = cursor[1] - drag.y;
    refresh();
  } else {
    inspect(cursor);
  }
});
map.addEventListener("lostpointercapture", () => { drag = null; });
map.addEventListener("pointerleave", () => {
  cursor = null;
  inspect(cursor);
});
map.addEventListener("wheel", event => {
  event.preventDefault();
  cursor = eventPoint(event);
  zoomBy(event.deltaY < 0 ? 1.14 : 1 / 1.14, ...cursor);
}, {passive: false});
map.addEventListener("keydown", event => {
  const moves = {ArrowLeft: [35, 0], ArrowRight: [-35, 0], ArrowUp: [0, 35], ArrowDown: [0, -35]};
  if (event.key === "+" || event.key === "=") zoomBy(1.25);
  else if (event.key === "-") zoomBy(0.8);
  else if (event.key === "0") resetCamera();
  else if (Object.hasOwn(moves, event.key)) {
    camera.x += moves[event.key][0];
    camera.y += moves[event.key][1];
    refresh();
  } else return;
  event.preventDefault();
});
new ResizeObserver(measure).observe(map);
measure();
})();
