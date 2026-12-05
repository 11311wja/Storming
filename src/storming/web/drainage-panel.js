import {loadPlotly} from "./live-model.js";

const json = data => ({
  method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data),
});
const metres = new Intl.NumberFormat(undefined, {maximumFractionDigits: 1});
const elevationFormat = new Intl.NumberFormat(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
const dollars = new Intl.NumberFormat("en-CA", {
  style: "currency", currency: "CAD", maximumFractionDigits: 0,
});
const settings = [
  ["rainfall", "Rainfall intensity (mm/h)"], ["duration", "Storm duration (min)"],
  ["ground_coefficient", "Ground runoff coefficient"], ["road_coefficient", "Road runoff coefficient"],
  ["water_coefficient", "Water runoff coefficient"], ["max_road_flow", "Maximum road bypass (L/s)"],
  ["max_ponding", "Maximum ponding depth (m)"], ["intake", "Inlet capacity (L/s)"],
  ["diameters", "Pipe diameters (mm, comma separated)"], ["roughness", "Manning roughness"],
  ["min_grade", "Minimum pipe slope (%)", 100], ["max_grade", "Maximum pipe slope (%)", 100],
  ["cover", "Minimum crown cover (m)"], ["max_depth", "Maximum depth to invert (m)"],
  ["wall", "Pipe wall thickness (mm)", 1000], ["inlet_spacing", "Candidate inlet spacing (m)"],
  ["junction_spacing", "Candidate junction spacing (m)"], ["max_inlets", "Maximum candidate inlets"],
  ["solve_seconds", "Design time (seconds)"], ["inlet_cost", "Inlet (CAD each)"],
  ["manhole_cost", "Manhole (CAD each)"], ["outlet_cost", "Outlet tie-in (CAD each)"],
  ["pipe_cost", "300 mm pipe (CAD/m)"], ["excavation_cost", "Excavation (CAD/m³)"],
  ["backfill_cost", "Backfill (CAD/m³)"],
];
const routingSettings = [
  ["road_corridor_cost", "Along the road (CAD/m)"],
  ["offroad_cost", "Across open ground (CAD/m)"],
];

function drawPipeArrow(ctx, coordinates, scale) {
  let length = 0;
  let segment;
  for (let i = 1; i < coordinates.length; i++) {
    const [x, y] = coordinates[i - 1];
    const dx = coordinates[i][0] - x, dy = coordinates[i][1] - y;
    const span = Math.hypot(dx, dy);
    if (span <= length) continue;
    segment = [x + dx / 2, y + dy / 2, dx / span, dy / span];
    length = span;
  }
  if (length * scale < 18) return;
  const [x, y, u, v] = segment;
  const tip = 5 / scale, tail = 3.5 / scale;
  ctx.beginPath();
  ctx.moveTo(x + tip * u, y + tip * v);
  ctx.lineTo(x - tail * (u + v), y - tail * (v - u));
  ctx.lineTo(x - tail * (u - v), y - tail * (v + u));
  ctx.closePath();
  ctx.fillStyle = "#075c75";
  ctx.strokeStyle = "#fff";
  ctx.lineWidth = 1.4 / scale;
  ctx.stroke();
  ctx.fill();
}

export class ElevationContext {
  constructor(map, request) {
    this.map = map;
    this.request = request;
    this.status = document.querySelector("#elevation-context");
    this.version = 0;
  }

  reset(crs) {
    this.version += 1;
    this.crs = crs;
    this.status.hidden = !crs;
    this.status.textContent = "";
  }

  schedule() {
    clearTimeout(this.timer);
    if (this.crs) this.timer = setTimeout(() => this.load(), 160);
  }

  async load() {
    if (this.loading || !this.crs || !this.map.width || !this.map.height) return;
    const [left, bottom, right, top] = this.map.viewBounds();
    // Reuse an overscanned patch across small pans and fetch the next patch
    // near the edge. Snap requests so the server cache serves revisits.
    const covering = this.map.context.find(tile => tile.bounds &&
      tile.bounds[0] <= left && tile.bounds[1] <= bottom && tile.bounds[2] >= right && tile.bounds[3] >= top &&
      tile.bounds[2] - tile.bounds[0] <= (right - left) * 3);
    if (covering) {
      this.status.textContent = covering.coverage >= 0.995 ? "Ontario elevation" : "Partial Ontario elevation coverage";
      return;
    }
    const span = 150 * 2 ** Math.ceil(Math.log2(Math.max(right - left, top - bottom) * 1.32 / 150));
    const step = span / 8;
    const x = Math.round((left + right) / (2 * step)) * step;
    const y = Math.round((bottom + top) / (2 * step)) * step;
    const bounds = [x - span / 2, y - span / 2, x + span / 2, y + span / 2];
    const key = bounds.join(",");
    if (this.map.context.some(tile => tile.key === key)) return;
    const version = this.version;
    this.loading = true;
    this.status.textContent = "Loading surrounding elevation…";
    try {
      const {terrain, source} = await this.request("/api/terrain-context", json({crs: this.crs, bounds}));
      if (version !== this.version) return;
      this.map.setContext(key, terrain, source.coverage);
      this.status.textContent = source.coverage >= 0.995 ? "Ontario elevation" : "Partial Ontario elevation coverage";
    } catch (error) {
      if (version === this.version) this.status.textContent = error.message;
      return;
    } finally {
      this.loading = false;
      if (version !== this.version) this.schedule();
    }
    if (this.map.viewBounds().some((value, i) => Math.abs(value - [left, bottom, right, top][i]) > 1)) this.schedule();
  }
}

export class DrainagePanel {
  constructor(map, request, inputs, tool, scopeChanged) {
    this.map = map;
    this.request = request;
    this.inputs = inputs;
    this.tool = tool;
    this.scopeChanged = scopeChanged;
    this.panel = document.querySelector("#storm-drainage");
    this.run = document.querySelector("#design-drainage");
    this.clear = document.querySelector("#clear-drainage");
    this.clearArea = document.querySelector("#clear-drainage-area");
    this.result = document.querySelector("#drainage-results");
    this.status = document.querySelector("#drainage-status");
    this.instructions = document.querySelector("#drainage-instructions");
    this.pick = document.querySelector("[data-tool=destination]");
    this.pickArea = document.querySelector("[data-tool=region]");
    this.mapNote = document.querySelector("#drainage-map-note");
    this.mapMessage = document.querySelector("#drainage-map-message");
    this.mapKey = document.querySelector("#drainage-map-key");
    this.invert = document.querySelector("#destination-invert");
    this.capacity = document.querySelector("#destination-capacity");
    this.download = document.querySelector("#download-drainage");
    this.details = document.querySelector("#drainage-3d");
    this.figure = document.querySelector("#drainage-figure");
    this.layers = Object.fromEntries([...this.panel.querySelectorAll("[data-drain-layer]")]
      .map(field => [field.dataset.drainLayer, field]));
    this.fields = {};
    this.version = 0;
    this.run.addEventListener("click", () => this.solve());
    this.clear.addEventListener("click", () => {
      this.destination = null;
      this.invalidate(false);
      this.tool("pan");
    });
    this.clearArea.addEventListener("click", () => {
      this.region = null;
      this.destination = null;
      this.invalidate(false);
      this.tool("pan");
      this.scopeChanged();
    });
    this.details.addEventListener("toggle", () => this.plot());
    this.panel.addEventListener("change", event => {
      if (event.target.dataset.drainLayer) { this.update(); this.map.requestDraw(); this.plot(); }
    });
    this.panel.addEventListener("input", event => {
      if (event.target.closest("#drainage-settings, #drainage-cost-fields")) this.invalidate();
    });
    request("/api/defaults")
      .then(({drainage}) => {
        this.showSettings(drainage, routingSettings, "#drainage-cost-fields");
        this.showSettings(drainage, settings, "#drainage-fields");
      })
      .catch(() => {
        this.showSettings({road_corridor_cost: 0, offroad_cost: 50}, routingSettings, "#drainage-cost-fields");
      });
  }

  showSettings(defaults, group, selector) {
    const container = document.querySelector(selector);
    for (const [key, text, factor = 1] of group) {
      const field = document.createElement("input");
      const label = document.createElement("label");
      const value = defaults[key];
      if (typeof value === "boolean") {
        field.type = "checkbox";
        field.checked = value;
        label.append(field, " ", text);
      } else {
        field.type = key === "diameters" ? "text" : "number";
        if (group === routingSettings) field.min = "0";
        field.step = "any";
        field.value = key === "diameters" ? value.map(diameter => diameter * 1000).join(", ") : value * factor;
        label.append(text, field);
      }
      this.fields[key] = {field, factor, initial: field.type === "checkbox" ? field.checked : field.value};
      container.append(label);
    }
  }

  reset() {
    this.region = null;
    this.destination = null;
    this.invert.value = this.capacity.value = "";
    this.invalidate(false);
    this.update();
  }

  update() {
    const {tool, terrain} = this.map;
    if (tool !== this.lastTool) {
      this.lastTool = tool;
      this.pickError = "";
    }
    this.run.hidden = !this.region || !this.destination || Boolean(this.data?.report.design?.pipes.length);
    this.run.disabled = this.locked || this.working || !this.hasRoad;
    const ready = !this.locked && this.hasRoad && terrain;
    this.pick.disabled = !ready || !this.region;
    this.pick.classList.toggle("primary-button", Boolean(this.region));
    this.pick.classList.toggle("secondary-button", !this.region);
    this.pick.textContent = this.destination ? "Change receiving area" : "Draw receiving area";
    this.pick.title = this.region ? "" : "Select a drainage area first.";
    this.pickArea.disabled = !ready;
    this.pickArea.classList.toggle("primary-button", !this.region);
    this.pickArea.classList.toggle("secondary-button", Boolean(this.region));
    this.pickArea.textContent = this.region ? "Change drainage area" : "Select drainage area";
    this.pickArea.title = this.hasRoad ? "" : "Draw or import a road first.";
    this.clear.hidden = !this.destination;
    this.clearArea.hidden = !this.region;
    this.instructions.textContent = !this.hasRoad ? "Draw or import a road to get started." :
      this.region ? "The model places outlets inside the receiving area and looks for drains across the road network." :
        "Select a box around the road section and the area that will receive the water.";
    const report = this.data?.report;
    const guide = tool === "region" ? "Draw a box around the road section and receiving area." :
      tool === "destination" ? "Click the corners, then choose Finish receiving area." :
        this.region && !this.destination ? "Choose Draw receiving area to continue." : "";
    const mapText = this.pickError || (tool === "region" || tool === "destination" ? guide : this.message || guide);
    this.mapNote.hidden = !mapText;
    this.mapMessage.textContent = mapText ?? "";
    this.mapNote.dataset.state = this.pickError ? "error" : guide === mapText ? "" : this.status.dataset.state;
    this.mapKey.hidden = !this.region;
    document.querySelector("#destination-key").hidden = !this.destination;
    document.querySelector("#drain-key").hidden = !(report?.design?.pipes.length && this.layers.nodes.checked);
    document.querySelector("#pipe-key").hidden = !(report?.design?.pipes.length && this.layers.pipes.checked);
    const outletCount = report?.destination?.outlets?.length ?? 0;
    document.querySelector("#outlet-key").hidden = !(outletCount && this.layers.pipes.checked);
    document.querySelector("#outlet-label").textContent = outletCount === 1 ? "Pipe outlet" : "Pipe outlets";
    document.querySelector("#unserved-key").hidden = !(report?.road_coverage?.unserved.length && this.layers.unserved.checked);
  }

  invalidate(show = true) {
    this.version += 1;
    this.pending = false;
    const outdated = Boolean(this.data || this.working || this.message);
    this.data = null;
    this.images = {};
    this.result.hidden = this.download.hidden = true;
    this.details.open = false;
    if (window.Plotly && this.figure.data) window.Plotly.purge(this.figure);
    this.setStatus(show && this.destination && outdated ? "Inputs changed. Recalculate the route to update the map." : "");
    this.map.requestDraw();
  }

  setStatus(message, state = "", detail = message) {
    this.message = message;
    this.status.dataset.state = state;
    this.status.textContent = detail;
    this.update();
  }

  select(bounds) {
    const width = bounds[2] - bounds[0], height = bounds[3] - bounds[1];
    if (Math.min(width, height) < 4 || Math.max(width, height) > 4000) {
      this.pickError = "Draw a box with sides between 4 and 4,000 m.";
      this.update();
      return;
    }
    if (!this.map.online && (!this.map.contains(bounds.slice(0, 2)) || !this.map.contains(bounds.slice(2)) ||
        !this.map.contains([bounds[0], bounds[3]]) || !this.map.contains([bounds[2], bounds[1]]))) {
      this.pickError = "Keep the box on the elevation map.";
      this.update();
      return;
    }
    this.region = bounds;
    this.destination = null;
    this.invalidate(false);
    this.tool("destination");
    this.scopeChanged();
  }

  chooseDestination(ring) {
    if (!this.region) return false;
    const [left, bottom, right, top] = this.region;
    if (ring.some(([x, y]) => x < left || x > right || y < bottom || y > top)) {
      this.pickError = "Keep the receiving area inside the drainage box.";
      this.update();
      return false;
    }
    this.pickError = "";
    this.destination = ring;
    this.invalidate(false);
    this.tool("pan");
    this.solve();
    return true;
  }

  async solve() {
    if (!this.region || !this.destination || !this.hasRoad) return;
    if (this.working) {
      this.pending = true;
      this.setStatus("Waiting to route to the new receiving area…");
      return;
    }
    const version = ++this.version;
    try {
      if (this.map.draft.length) throw new Error("Finish or cancel the current drawing first.");
      if (this.invert.validity.badInput || this.capacity.validity.badInput ||
          (this.capacity.value !== "" && !(this.capacity.valueAsNumber > 0))) {
        throw new Error("Check the pipe-bottom elevation and discharge capacity in Advanced settings.");
      }
      const config = {};
      for (const [key, {field, factor, initial}] of Object.entries(this.fields)) {
        if (field.closest("#drainage-cost-fields") && !(field.valueAsNumber >= 0)) {
          throw new Error("Enter a routing cost of zero or more for each option.");
        }
        if ((field.type === "checkbox" ? field.checked : field.value) === initial) continue;
        config[key] = field.type === "checkbox" ? field.checked : key === "diameters"
          ? field.value.split(",").map(value => Number(value.trim()) / 1000) : field.valueAsNumber / factor;
      }
      const payload = {...this.inputs(), drainage: {
        destinationArea: {type: "Polygon", coordinates: [this.destination]}, region: this.region, config,
        destinationInvert: this.invert.valueAsNumber, destinationCapacity: this.capacity.valueAsNumber,
      }};
      this.working = true;
      this.setStatus("Finding road drains and comparing outlets in the receiving area…");
      const data = await this.request("/api/drainage", json(payload));
      if (version === this.version) this.showResult(data);
    } catch (error) {
      if (version === this.version) this.setStatus(error.message, "error");
    } finally {
      this.working = false;
      this.update();
      if (this.pending) {
        this.pending = false;
        this.solve();
      }
    }
  }

  showResult(data) {
    this.data = data;
    this.images = {};
    this.result.hidden = this.download.hidden = false;
    this.download.href = data.download;
    const {design, status, destination, road_coverage: roadCoverage, surface_limits_met: limitsMet, natural_road_peak: natural,
      remaining_road_peak: remaining, ponds, region_coverage: coverage} = data.report;
    this.details.hidden = !design?.pipes.length;
    if (design?.pipes.length) {
      const count = design.nodes.filter(node => node.kind === "inlet").length;
      const outlets = destination.outlets.length;
      const headline = `${count} road ${count === 1 ? "drain" : "drains"} · ${outlets} ${outlets === 1 ? "outlet" : "outlets"}`;
      const notes = [
        `${metres.format(design.length)} m of pipe.`,
        roadCoverage ? `${roadCoverage.served} of ${roadCoverage.total} road sections have connected drains.` : "",
        "All pipe segments fall toward an outlet. See Pipe elevations and slopes.",
        data.report.road_surface === "existing" ? "Runoff uses the existing elevation map because the road grades could not be fitted together." : "",
        data.report.skipped_import_features ? `${data.report.skipped_import_features} imported features without a usable road centreline were left out.` : "",
        destination.at_bank ? "The outlets are at the bank inside the receiving area." : "",
        destination.estimated ? "The route uses estimated discharge conditions." : "",
        !limitsMet ? "Some runoff or ponding remains above the limits in Advanced settings." : "",
      ].filter(Boolean).join(" ");
      this.setStatus(headline + (destination.estimated ? " · Preview" : ""), "", `${headline}. ${notes}`);
    } else if (data.report.routing_issue === "no_connection") {
      this.setStatus("No clear route reaches this area. Extend the receiving area toward the road and include ground with elevation data.", "error");
    } else if (status === "unresolved") {
      this.setStatus("The route search ran out of time. Try more design time in Advanced settings.", "error");
    } else {
      this.setStatus("No gravity route fits the current pipe limits. Try a wider receiving area or review the maximum pipe depth in Advanced settings.", "error");
    }
    document.querySelector("#drainage-flow-summary").textContent =
      `Peak road runoff ${metres.format(natural * 1000)} → ${metres.format(remaining * 1000)} L/s · ${ponds.length} depressions · ${Math.round(coverage * 100)}% elevation coverage`;
    this.costTable(data.report);
    this.gradeTable(design?.pipes ?? []);
    this.map.requestDraw();
  }

  gradeTable(pipes) {
    const section = document.querySelector("#drainage-elevations");
    const container = document.querySelector("#drainage-grade-table");
    section.hidden = pipes.length === 0;
    container.replaceChildren();
    if (!pipes.length) return;
    const table = document.createElement("table");
    const header = table.createTHead().insertRow();
    for (const label of ["Pipe", "Start (m)", "End (m)", "Fall (m)", "Grade (%)"]) {
      const cell = document.createElement("th");
      cell.textContent = label;
      header.append(cell);
    }
    const body = table.createTBody();
    pipes.forEach((pipe, i) => {
      const row = body.insertRow();
      row.insertCell().textContent = i + 1;
      const fall = pipe.start_invert - pipe.end_invert;
      for (const value of [pipe.start_invert, pipe.end_invert, fall, fall / pipe.length * 100]) {
        row.insertCell().textContent = elevationFormat.format(value);
      }
    });
    container.append(table);
  }

  costTable({design, baseline}) {
    const container = document.querySelector("#drainage-costs");
    container.replaceChildren();
    if (!design) return;
    const table = document.createElement("table");
    const header = table.createTHead().insertRow();
    for (const title of ["Quantity", "First feasible", "Lowest cost found"]) {
      const cell = document.createElement("th");
      cell.textContent = title;
      header.append(cell);
    }
    const body = table.createTBody();
    for (const [key, title, format, suffix] of [
      ["cost", "Estimated cost", dollars, ""], ["length", "Pipe length", metres, " m"],
      ["excavation", "Excavation", metres, " m³"], ["structure_count", "Structures", metres, ""],
    ]) {
      const row = body.insertRow();
      for (const value of [title, baseline ? format.format(baseline[key]) + suffix : "—", format.format(design[key]) + suffix]) {
        row.insertCell().textContent = value;
      }
    }
    const breakdown = document.createElement("p");
    breakdown.className = "site-note";
    const labels = {inlet: "Inlets", junction: "Manholes", outlet: "Outlets", pipe: "Pipe", excavation: "Excavation",
      backfill: "Backfill", road_corridor: "Along roads", offroad: "Across open ground"};
    breakdown.textContent = Object.entries(design.costs).filter(([key, cost]) => cost > 0 || key === "road_corridor" || key === "offroad")
      .map(([key, cost]) => `${labels[key]} ${dollars.format(cost)}`).join(" · ");
    container.append(table, breakdown);
  }

  raster(key) {
    if (this.images[key]) return this.images[key];
    const {terrain, [key]: values} = this.data.display;
    const raster = document.createElement("canvas");
    raster.width = terrain.cols;
    raster.height = terrain.rows;
    const context = raster.getContext("2d");
    const image = context.createImageData(raster.width, raster.height);
    const upper = Math.max(1, this.data.report.natural_road_peak * 1000);
    const colors = [[77, 125, 187], [205, 112, 52], [132, 91, 166], [66, 148, 133], [163, 142, 55]];
    values.forEach((value, index) => {
      if (key === "catchments" && value >= 0) {
        image.data.set([...colors[value % colors.length], 95], index * 4);
      } else if (key === "accumulation" && value > 0.02) {
        image.data.set([12, 89, 181, Math.min(230, 25 + 205 * Math.sqrt(value / upper))], index * 4);
      } else if (key === "ponding" && value > 0.005) {
        image.data.set([139, 70, 171, Math.min(220, 45 + value * 400)], index * 4);
      }
    });
    context.putImageData(image, 0, 0);
    this.images[key] = raster;
    return raster;
  }

  draw(ctx, scale) {
    if (!this.region && !this.destination) return;
    const trace = points => {
      ctx.beginPath();
      points.forEach(([x, y], i) => i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y));
    };
    const dot = ([x, y], color, radius) => {
      ctx.beginPath();
      ctx.arc(x, y, radius / scale, 0, 2 * Math.PI);
      ctx.fillStyle = color;
      ctx.fill();
      ctx.lineWidth = 1.3 / scale;
      ctx.strokeStyle = "#fff";
      ctx.stroke();
    };
    ctx.save();
    if (this.region) {
      const [left, bottom, right, top] = this.region;
      ctx.fillStyle = "#0a525018";
      ctx.fillRect(left, bottom, right - left, top - bottom);
      ctx.strokeStyle = "#074b54";
      ctx.lineWidth = 2 / scale;
      ctx.setLineDash([6 / scale, 3 / scale]);
      ctx.strokeRect(left, bottom, right - left, top - bottom);
      ctx.setLineDash([]);
    }
    if (this.destination) {
      trace(this.destination);
      ctx.fillStyle = "#f4984740";
      ctx.fill();
      ctx.strokeStyle = "#a34b14";
      ctx.lineWidth = 2.5 / scale;
      ctx.stroke();
    }
    if (this.data) {
      const [a, b, c, d, e, f] = this.data.display.terrain.transform;
      for (const key of ["catchments", "ponding", "accumulation"]) {
        if (!this.layers[key].checked) continue;
        ctx.save();
        ctx.transform(a, d, b, e, c, f);
        ctx.imageSmoothingEnabled = false;
        ctx.drawImage(this.raster(key), 0, 0);
        ctx.restore();
      }
      if (this.layers.arrows.checked) {
        ctx.strokeStyle = "#105690";
        ctx.lineWidth = 1.1 / scale;
        for (const [x, y, dx, dy] of this.data.display.arrows) {
          const length = Math.hypot(dx, dy);
          const vx = dx / length * 9 / scale, vy = dy / length * 9 / scale;
          trace([[x, y], [x + vx, y + vy], [x + 0.61 * vx - 0.3 * vy, y + 0.61 * vy + 0.3 * vx]]);
          ctx.stroke();
        }
      }
      const design = this.data.report.design;
      if (this.layers.unserved.checked) {
        for (const section of this.data.report.road_coverage?.unserved ?? []) {
          trace(section);
          ctx.strokeStyle = "#fff5e7";
          ctx.lineWidth = 5.5 / scale;
          ctx.stroke();
          ctx.strokeStyle = "#9a3b26";
          ctx.lineWidth = 3.25 / scale;
          ctx.setLineDash([6 / scale, 4 / scale]);
          ctx.stroke();
          ctx.setLineDash([]);
        }
      }
      if (this.layers.pipes.checked) for (const pipe of design?.pipes ?? []) {
        trace(pipe.coordinates);
        ctx.strokeStyle = "#fff";
        ctx.lineWidth = 6 / scale;
        ctx.stroke();
        ctx.strokeStyle = "#087a97";
        ctx.lineWidth = 3.5 / scale;
        ctx.stroke();
        drawPipeArrow(ctx, pipe.coordinates, scale);
      }
      if (this.layers.nodes.checked) for (const node of design?.nodes ?? []) {
        if (node.kind === "inlet") dot([node.x, node.y], "#143d64", 6);
        if (node.kind === "junction") dot([node.x, node.y], "#753e91", 3.5);
      }
    }
    if (this.layers.pipes.checked) {
      for (const outlet of this.data?.report.destination?.outlets ?? []) dot(outlet.point, "#ad4a11", 6.5);
    }
    ctx.restore();
  }

  async plot() {
    const data = this.data;
    if (!this.details.open || !data?.report.design?.pipes.length) return;
    try {
      const plotly = await loadPlotly();
      if (data !== this.data || !this.details.open) return;
      const {terrain} = data.display;
      const [a, b, c, d, e, f] = terrain.transform;
      const [ox, oy] = terrain.centre;
      const x = [], y = [], z = [];
      const step = Math.ceil(Math.max(terrain.rows, terrain.cols) / 105);
      for (let row = 0; row < terrain.rows; row += step) {
        const xr = [], yr = [], zr = [];
        for (let col = 0; col < terrain.cols; col += step) {
          xr.push(a * (col + 0.5) + b * (row + 0.5) + c - ox);
          yr.push(d * (col + 0.5) + e * (row + 0.5) + f - oy);
          zr.push(terrain.elevations[row * terrain.cols + col]);
        }
        x.push(xr);
        y.push(yr);
        z.push(zr);
      }
      const traces = [{
        type: "surface", name: "Graded terrain", x, y, z, opacity: 0.52, showscale: false,
        colorscale: [[0, "#77a7a0"], [1, "#dbe3b9"]], hoverinfo: "skip",
      }];
      if (this.layers.pipes.checked) {
        const line = {x: [], y: [], z: [], text: []};
        for (const pipe of data.report.design.pipes) {
          let distance = 0;
          pipe.coordinates.forEach(([x, y], index) => {
            if (index) {
              const [px, py] = pipe.coordinates[index - 1];
              distance += Math.hypot(x - px, y - py);
            }
            line.x.push(x - ox);
            line.y.push(y - oy);
            line.z.push(pipe.start_invert + distance / pipe.length * (pipe.end_invert - pipe.start_invert));
            line.text.push(`${Math.round(pipe.diameter * 1000)} mm pipe<br>${metres.format(pipe.flow * 1000)} L/s<br>${metres.format(pipe.min_cover)} m minimum cover`);
          });
          for (const key of Object.keys(line)) line[key].push(null);
        }
        traces.push({type: "scatter3d", mode: "lines", name: "Pipe invert", ...line,
          hoverinfo: "text", line: {color: "#094c91", width: 7}});
      }
      if (this.layers.nodes.checked) {
        for (const [kind, name, color] of [["inlet", "Inlets", "#194b6c"], ["junction", "Manholes", "#753e91"], ["outlet", "Outlets", "#ad4a11"]]) {
          const group = data.report.design.nodes.filter(node => node.kind === kind);
          traces.push({
            type: "scatter3d", mode: "markers", name, x: group.map(n => n.x - ox),
            y: group.map(n => n.y - oy), z: group.map(n => n.invert),
            text: group.map(n => `${metres.format(n.ground - n.invert)} m to invert`),
            hoverinfo: "text+name", marker: {color, size: 4},
          });
        }
      }
      plotly.react(this.figure, traces, {
        height: 465, margin: {l: 0, r: 0, b: 0, t: 10}, legend: {orientation: "h"},
        scene: {xaxis: {title: "Easting offset (m)"}, yaxis: {title: "Northing offset (m)"},
          zaxis: {title: "Elevation (m)"}, aspectmode: "auto"},
      }, {responsive: true, displaylogo: false});
    } catch (error) {
      if (data === this.data) this.figure.textContent = error.message;
    }
  }
}
