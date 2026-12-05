const layerStyles = {
  water: {fill: "#69bce7", stroke: "#22536f"},
  blocking: {fill: "#b58acb", stroke: "#513365"},
  houses: {fill: "#fbad94", stroke: "#774e47"},
  roads: {fill: "#fff1c7", stroke: "#314854"},
};
const areaTools = {house: "houses", water: "water", blocking: "blocking"};

function turn([ax, ay], [bx, by], [cx, cy]) {
  return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
}

function between(point, a, b) {
  return point.every((value, axis) => value >= Math.min(a[axis], b[axis]) && value <= Math.max(a[axis], b[axis]));
}

function segmentsIntersect(a, b, c, d) {
  const cSide = Math.sign(turn(a, b, c));
  const dSide = Math.sign(turn(a, b, d));
  const aSide = Math.sign(turn(c, d, a));
  const bSide = Math.sign(turn(c, d, b));
  return (cSide * dSide < 0 && aSide * bSide < 0)
    || (cSide === 0 && between(c, a, b)) || (dSide === 0 && between(d, a, b))
    || (aSide === 0 && between(a, c, d)) || (bSide === 0 && between(b, c, d));
}

function simpleOutline(vertices) {
  const end = vertices.length - 1;
  for (let i = 0; i <= end; i++) {
    const a = vertices[i];
    const b = vertices[(i + 1) % vertices.length];
    const c = vertices[(i + 2) % vertices.length];
    // Adjacent edges may share a corner but cannot double back over one another.
    if (turn(a, b, c) === 0 && (between(a, b, c) || between(c, a, b))) return false;
    for (let j = i + 2; j <= end; j++) {
      if (i === 0 && j === end) continue;
      if (segmentsIntersect(a, b, vertices[j], vertices[(j + 1) % vertices.length])) return false;
    }
  }
  return true;
}

function coordinates(value, visit) {
  if (!Array.isArray(value) || !value.length) return;
  if (typeof value[0] === "number") visit(value);
  else for (const part of value) coordinates(part, visit);
}

export function layerBounds(document) {
  const bounds = [Infinity, Infinity, -Infinity, -Infinity];
  for (const feature of document?.features ?? []) {
    coordinates(feature.geometry?.coordinates, ([x, y]) => {
      bounds[0] = Math.min(bounds[0], x);
      bounds[1] = Math.min(bounds[1], y);
      bounds[2] = Math.max(bounds[2], x);
      bounds[3] = Math.max(bounds[3], y);
    });
  }
  return bounds.every(Number.isFinite) ? bounds : null;
}

export function centreOf([left, bottom, right, top]) {
  return [(left + right) / 2, (bottom + top) / 2];
}

export function placeLayer(document, crs, pivot, {scale, x, y}) {
  function project(value) {
    if (typeof value[0] === "number") {
      return [pivot[0] + (value[0] - pivot[0]) * scale + x, pivot[1] + (value[1] - pivot[1]) * scale + y];
    }
    return value.map(project);
  }
  return {
    type: "FeatureCollection", crs: {type: "name", properties: {name: crs}},
    features: document.features.map(feature => {
      const geometry = feature.geometry;
      const properties = {...feature.properties};
      if (Number.isFinite(properties.width)) properties.width *= scale;
      if (properties.centerline?.coordinates) {
        properties.centerline = {...properties.centerline, coordinates: project(properties.centerline.coordinates)};
      }
      return {...feature, properties, geometry: {...geometry, coordinates: project(geometry.coordinates)}};
    }),
  };
}

function pathLine(path, positions, close = false) {
  if (!positions.length) return;
  path.moveTo(...positions[0]);
  for (let i = 1; i < positions.length; i++) path.lineTo(...positions[i]);
  if (close) path.closePath();
}

function drawingPaths(document) {
  return (document?.features ?? []).map(feature => {
    const {type, coordinates} = feature.geometry;
    const path = new Path2D();
    switch (type) {
      case "LineString": pathLine(path, coordinates); break;
      case "MultiLineString": coordinates.forEach(line => pathLine(path, line)); break;
      case "Polygon": coordinates.forEach(ring => pathLine(path, ring, true)); break;
      case "MultiPolygon": coordinates.forEach(polygon => polygon.forEach(ring => pathLine(path, ring, true))); break;
    }
    return {path, line: type.endsWith("LineString"), width: Number(feature.properties?.width) || 7};
  });
}

function makeTerrainLayer(terrain) {
  const {cols, rows, elevations, elevationRange, transform} = terrain;
  const raster = document.createElement("canvas");
  raster.width = cols;
  raster.height = rows;
  const context = raster.getContext("2d");
  const image = context.createImageData(cols, rows);
  const [low, high] = elevationRange ?? [0, 0];
  const at = (col, row) => elevations[row * cols + col] ?? NaN;
  const palette = [[117, 173, 165], [176, 208, 184], [223, 234, 198]];
  for (let i = 0; i < cols * rows; i++) {
    const value = elevations[i];
    if (!Number.isFinite(value)) continue;
    const t = high === low ? 0.65 : Math.min(1, Math.max(0, (value - low) / (high - low)));
    const start = t < 0.5 ? palette[0] : palette[1];
    const end = t < 0.5 ? palette[1] : palette[2];
    const mix = t < 0.5 ? t * 2 : (t - 0.5) * 2;
    for (let channel = 0; channel < 3; channel++) {
      image.data[4 * i + channel] = start[channel] + (end[channel] - start[channel]) * mix;
    }
    image.data[4 * i + 3] = 255;
  }
  context.putImageData(image, 0, 0);

  const [a, b, c, d, e, f] = transform;
  const world = (col, row) => [a * col + b * row + c, d * col + e * row + f];
  const outline = new Path2D();
  pathLine(outline, [world(0, 0), world(cols, 0), world(cols, rows), world(0, rows)], true);

  const contours = new Path2D();
  const step = Math.max(1, Math.ceil(Math.max(cols, rows) / 380));
  const interval = Math.max(0.5, Math.ceil((high - low) / 24));
  if (high > low) {
    for (let row = 0; row + step < rows; row += step) {
      for (let col = 0; col + step < cols; col += step) {
        const points = [[col, row], [col + step, row], [col + step, row + step], [col, row + step]];
        const z = points.map(([x, y]) => at(x, y));
        if (!z.every(Number.isFinite)) continue;
        for (let level = Math.floor(Math.min(...z) / interval + 1) * interval; level <= Math.max(...z); level += interval) {
          const hits = [];
          for (let i = 0; i < 4; i++) {
            const j = (i + 1) % 4;
            if ((z[i] >= level) === (z[j] >= level)) continue;
            const ratio = (level - z[i]) / (z[j] - z[i]);
            const [x, y] = points[i];
            const [nextX, nextY] = points[j];
            hits.push(world(x + 0.5 + ratio * (nextX - x), y + 0.5 + ratio * (nextY - y)));
          }
          if (hits.length === 4 && ((z.reduce((sum, value) => sum + value, 0) / 4 >= level) !== (z[0] >= level))) {
            hits.push(hits.shift());
          }
          for (let i = 0; i + 1 < hits.length; i += 2) pathLine(contours, [hits[i], hits[i + 1]]);
        }
      }
    }
  }
  return {raster, outline, contours};
}

export class WorkspaceMap {
  constructor(canvas, scaleBar, events) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.scaleBar = scaleBar;
    this.events = events;
    this.camera = {x: 0, y: 0, scale: 1};
    this.layers = Object.fromEntries(Object.keys(layerStyles).map(key => [key, {paths: [], segments: [], visible: true}]));
    this.tool = "pan";
    this.areaShape = "polygon";
    this.selected = "roads";
    this.draft = [];
    this.queued = false;
    new ResizeObserver(() => this.resize()).observe(canvas);
    canvas.addEventListener("pointerdown", event => this.pointerDown(event));
    canvas.addEventListener("pointermove", event => this.pointerMove(event));
    canvas.addEventListener("pointerup", event => this.pointerUp(event));
    canvas.addEventListener("pointercancel", () => { this.gesture = null; this.requestDraw(); });
    canvas.addEventListener("pointerleave", () => { this.cursor = null; this.requestDraw(); });
    canvas.addEventListener("wheel", event => {
      if (!this.terrain) return;
      event.preventDefault();
      this.zoom(event.deltaY < 0 ? 1.15 : 1 / 1.15, this.eventPoint(event));
    }, {passive: false});
    canvas.addEventListener("keydown", event => this.keyDown(event));
  }

  resize() {
    this.width = this.canvas.clientWidth;
    this.height = this.canvas.clientHeight;
    this.pixelRatio = Math.min(2, window.devicePixelRatio || 1);
    this.canvas.width = Math.round(this.width * this.pixelRatio);
    this.canvas.height = Math.round(this.height * this.pixelRatio);
    this.fit();
  }

  setTerrain(terrain) {
    this.terrain = terrain;
    this.background = makeTerrainLayer(terrain);
    this.fit();
  }

  setLayer(key, document) {
    const layer = this.layers[key];
    layer.paths = drawingPaths(document);
    if (key === "roads") {
      layer.segments = [];
      for (const feature of document?.features ?? []) {
        const {type, coordinates} = feature.geometry;
        const lines = type === "LineString" ? [coordinates] : type === "MultiLineString" ? coordinates : [];
        for (const line of lines) {
          for (let i = 1; i < line.length; i++) layer.segments.push([line[i - 1], line[i]]);
        }
      }
    }
    this.requestDraw();
  }

  setVisible(key, visible) {
    this.layers[key].visible = visible;
    this.requestDraw();
  }

  setTool(tool) {
    if (this.tool !== tool) this.cancelDrawing();
    this.tool = tool;
    this.canvas.dataset.cursor = tool === "pan" ? "grab" : tool === "move" ? "move" : "crosshair";
    this.requestDraw();
  }

  get drawingArea() {
    return Object.hasOwn(areaTools, this.tool);
  }

  setAreaShape(shape) {
    this.areaShape = shape;
    this.cancelDrawing();
    this.showDrawingHint();
  }

  showDrawingHint() {
    const count = this.draft.length;
    if (this.tool === "road") {
      this.events.hint(count >= 2 ? "Add another point or choose Finish road." : "Click along the road to add points.");
    } else if (this.drawingArea && this.areaShape === "rectangle") {
      this.events.hint(count ? "Click the opposite corner." : "Click two opposite corners of the rectangle.");
    } else if (this.drawingArea) {
      this.events.hint(count >= 3
        ? "Add another corner or choose Finish shape."
        : "Click each corner of the shape. Use at least three corners.");
    }
  }

  fit() {
    if (!this.terrain || !this.width || !this.height) return;
    const [left, bottom, right, top] = this.terrain.bounds;
    const [x, y] = centreOf(this.terrain.bounds);
    this.fitScale = Math.min((this.width - 28) / (right - left), (this.height - 28) / (top - bottom));
    this.camera = {x, y, scale: this.fitScale};
    this.requestDraw();
  }

  eventPoint(event) {
    const rect = this.canvas.getBoundingClientRect();
    return [event.clientX - rect.left, event.clientY - rect.top];
  }

  world([x, y]) {
    return [this.camera.x + (x - this.width / 2) / this.camera.scale, this.camera.y - (y - this.height / 2) / this.camera.scale];
  }

  zoom(factor, anchor = [this.width / 2, this.height / 2]) {
    if (!this.terrain) return;
    const [x, y] = this.world(anchor);
    const scale = Math.max(this.fitScale / 4, Math.min(this.fitScale * 25, this.camera.scale * factor));
    this.camera = {
      x: x - (anchor[0] - this.width / 2) / scale,
      y: y + (anchor[1] - this.height / 2) / scale,
      scale,
    };
    this.requestDraw();
  }

  contains([x, y]) {
    const [a, b, c, d, e, f] = this.terrain.transform;
    const det = a * e - b * d;
    const col = (e * (x - c) - b * (y - f)) / det;
    const row = (a * (y - f) - d * (x - c)) / det;
    return col >= 0 && row >= 0 && col <= this.terrain.cols && row <= this.terrain.rows;
  }

  snap(point) {
    const threshold = 7 / this.camera.scale;
    let closest = point;
    let distance = threshold;
    for (const [start, end] of this.layers.roads.segments) {
      const dx = end[0] - start[0], dy = end[1] - start[1];
      const length = dx ** 2 + dy ** 2;
      if (length === 0) continue;
      const t = Math.max(0, Math.min(1, ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length));
      const hit = [start[0] + t * dx, start[1] + t * dy];
      const offset = Math.hypot(point[0] - hit[0], point[1] - hit[1]);
      if (offset < distance) {
        closest = hit;
        distance = offset;
      }
    }
    return closest;
  }

  pointerDown(event) {
    if (!this.terrain || !event.isPrimary || event.button !== 0 || this.events.busy()) return;
    this.gesture = {start: this.eventPoint(event), camera: {...this.camera}, delta: [0, 0]};
    this.canvas.setPointerCapture(event.pointerId);
    if (this.tool === "pan" || this.tool === "move") this.canvas.dataset.cursor = "grabbing";
  }

  pointerMove(event) {
    if (!this.terrain || !event.isPrimary) return;
    const point = this.eventPoint(event);
    if (this.gesture) {
      const delta = [
        (point[0] - this.gesture.start[0]) / this.camera.scale,
        (this.gesture.start[1] - point[1]) / this.camera.scale,
      ];
      this.gesture.delta = delta;
      if (this.tool === "pan") {
        this.camera.x = this.gesture.camera.x - delta[0];
        this.camera.y = this.gesture.camera.y - delta[1];
      }
    }
    this.cursor = this.world(point);
    if (this.tool === "road") this.cursor = this.snap(this.cursor);
    this.requestDraw();
  }

  pointerUp(event) {
    if (!this.gesture || !event.isPrimary) return;
    const gesture = this.gesture;
    this.gesture = null;
    this.canvas.dataset.cursor = this.tool === "pan" ? "grab" : this.tool === "move" ? "move" : "crosshair";
    const point = this.world(this.eventPoint(event));
    if (this.tool === "move" && gesture.delta.some(value => value !== 0)) {
      this.events.move(this.selected, gesture.delta);
    }
    if (this.tool === "road" || this.drawingArea) this.addPoint(point);
    this.requestDraw();
  }

  addPoint(point) {
    if (this.tool === "road") point = this.snap(point);
    if (!this.contains(point)) {
      this.events.hint("Choose a point inside the terrain boundary.");
      return;
    }
    if (this.tool === "road" || this.areaShape === "polygon") {
      const last = this.draft.at(-1);
      if (!last || Math.hypot(point[0] - last[0], point[1] - last[1]) >= 0.1) this.draft.push(point);
      this.events.draftChanged();
      this.showDrawingHint();
    } else if (!this.draft.length) {
      this.draft.push(point);
      this.events.draftChanged();
      this.showDrawingHint();
    } else {
      const ring = this.rectangle(this.draft[0], point);
      if (!ring.every(corner => this.contains(corner))) {
        this.events.hint("Keep the entire area inside the terrain.");
        return;
      }
      if (Math.abs(ring[0][0] - ring[2][0]) < 0.2 || Math.abs(ring[0][1] - ring[2][1]) < 0.2) {
        this.events.hint("Choose a larger area.");
        return;
      }
      this.saveArea(ring);
    }
  }

  rectangle([x1, y1], [x2, y2]) {
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2], [x1, y1]];
  }

  finishRoad() {
    if (this.tool !== "road") return false;
    if (this.draft.length < 2) {
      this.events.hint("A road needs at least two points.");
      return false;
    }
    if (!this.events.draw("roads", {type: "LineString", coordinates: this.draft})) return false;
    this.cancelDrawing();
    return true;
  }

  finishShape() {
    if (!this.drawingArea || this.areaShape !== "polygon") return false;
    if (this.draft.length < 3) {
      this.events.hint("A shape needs at least three corners.");
      return false;
    }
    if (!simpleOutline(this.draft)) {
      this.events.hint("The outline crosses or doubles back on itself. Use Undo point to adjust the corners.");
      return false;
    }
    let doubleArea = 0;
    for (let i = 1; i < this.draft.length - 1; i++) {
      doubleArea += turn(this.draft[0], this.draft[i], this.draft[i + 1]);
    }
    if (doubleArea === 0) {
      this.events.hint("The corners must enclose an area. Use Undo point and choose a different corner.");
      return false;
    }
    return this.saveArea([...this.draft, this.draft[0]]);
  }

  saveArea(ring) {
    if (!this.events.draw(areaTools[this.tool], {type: "Polygon", coordinates: [ring]})) return false;
    this.cancelDrawing();
    return true;
  }

  undoPoint() {
    if (!this.draft.length) return false;
    this.draft.pop();
    this.cursor = null;
    this.events.draftChanged();
    this.showDrawingHint();
    this.requestDraw();
    return true;
  }

  cancelDrawing() {
    this.draft = [];
    this.cursor = null;
    this.events.draftChanged();
    this.requestDraw();
  }

  keyDown(event) {
    const {key} = event;
    if (!this.terrain || this.events.busy()) return;
    if (key === "+" || key === "=") this.zoom(1.25);
    else if (key === "-") this.zoom(0.8);
    else if (key === "Enter" && this.tool === "road") this.finishRoad();
    else if (key === "Enter" && this.drawingArea && this.areaShape === "polygon") this.finishShape();
    else if (key === "Backspace" && this.draft.length) this.undoPoint();
    else if (key === "Escape") {
      this.cancelDrawing();
      this.showDrawingHint();
    }
    else if (key.startsWith("Arrow")) {
      const amount = 35 / this.camera.scale;
      if (key === "ArrowLeft") this.camera.x -= amount;
      if (key === "ArrowRight") this.camera.x += amount;
      if (key === "ArrowUp") this.camera.y += amount;
      if (key === "ArrowDown") this.camera.y -= amount;
      this.requestDraw();
    } else return;
    event.preventDefault();
  }

  requestDraw() {
    if (this.queued) return;
    this.queued = true;
    requestAnimationFrame(() => this.draw());
  }

  draw() {
    this.queued = false;
    const ctx = this.ctx;
    ctx.setTransform(this.pixelRatio || 1, 0, 0, this.pixelRatio || 1, 0, 0);
    ctx.clearRect(0, 0, this.width, this.height);
    if (!this.terrain) return;

    const {x, y, scale} = this.camera;
    ctx.save();
    ctx.translate(this.width / 2, this.height / 2);
    ctx.scale(scale, -scale);
    ctx.translate(-x, -y);
    const [a, b, c, d, e, f] = this.terrain.transform;
    ctx.save();
    ctx.transform(a, d, b, e, c, f);
    ctx.drawImage(this.background.raster, 0, 0);
    ctx.restore();
    ctx.strokeStyle = "#527c7770";
    ctx.lineWidth = 0.75 / scale;
    ctx.stroke(this.background.contours);
    ctx.strokeStyle = "#426572";
    ctx.lineWidth = 1.3 / scale;
    ctx.stroke(this.background.outline);

    ctx.lineJoin = "round";
    for (const [key, style] of Object.entries(layerStyles)) {
      const layer = this.layers[key];
      if (!layer.visible) continue;
      ctx.save();
      if (this.tool === "move" && this.gesture && key === this.selected) ctx.translate(...this.gesture.delta);
      ctx.strokeStyle = style.stroke;
      ctx.fillStyle = style.fill;
      for (const item of layer.paths) {
        ctx.lineWidth = item.line ? item.width + 1.7 / scale : 0.9 / scale;
        if (!item.line) ctx.fill(item.path, "evenodd");
        ctx.stroke(item.path);
      }
      if (key === "roads") {
        ctx.strokeStyle = style.fill;
        for (const item of layer.paths) {
          if (!item.line) continue;
          ctx.lineWidth = item.width;
          ctx.stroke(item.path);
        }
      }
      ctx.restore();
    }
    this.drawDraft(ctx, scale);
    ctx.restore();
    this.drawScale(scale);
  }

  drawDraft(ctx, scale) {
    const areaLayer = areaTools[this.tool];
    if (!this.draft.length && (!this.cursor || (this.tool !== "road" && !areaLayer))) return;
    const color = layerStyles[areaLayer]?.stroke ?? "#144f89";
    ctx.strokeStyle = color;
    ctx.fillStyle = `${color}40`;
    ctx.lineWidth = 2 / scale;
    const points = this.cursor ? [...this.draft, this.cursor] : this.draft;
    const rectangle = areaLayer && this.areaShape === "rectangle" && points.length === 2;
    const outline = rectangle ? this.rectangle(...points) : points;
    const edge = new Path2D();
    pathLine(edge, outline);
    if (areaLayer && outline.length >= 3) {
      ctx.fill(edge, "evenodd");
      if (!rectangle) {
        const closure = new Path2D();
        pathLine(closure, [outline.at(-1), outline[0]]);
        ctx.setLineDash([5 / scale, 4 / scale]);
        ctx.stroke(closure);
        ctx.setLineDash([]);
      }
    }
    ctx.stroke(edge);
    for (const point of points) {
      ctx.beginPath();
      ctx.arc(point[0], point[1], 3 / scale, 0, 2 * Math.PI);
      ctx.fillStyle = color;
      ctx.fill();
    }
  }

  drawScale(scale) {
    const maxMetres = 110 / scale;
    const magnitude = 10 ** Math.floor(Math.log10(maxMetres));
    const distance = [5, 2, 1].find(value => value * magnitude <= maxMetres) * magnitude;
    this.scaleBar.hidden = false;
    this.scaleBar.style.width = `${Math.round(scale * distance)}px`;
    this.scaleBar.textContent = `${Number(distance.toPrecision(2))} m`;
  }
}
