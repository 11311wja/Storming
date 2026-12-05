let plotlyReady;

export function loadPlotly() {
  if (!plotlyReady) {
    plotlyReady = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "/assets/plotly.js";
      script.onload = () => resolve(window.Plotly);
      script.onerror = () => {
        plotlyReady = null;
        script.remove();
        reject(new Error("Could not load the 3D comparison."));
      };
      document.head.append(script);
    });
  }
  return plotlyReady;
}

export class LiveModel {
  constructor(map, request, inputs) {
    this.map = map;
    this.request = request;
    this.inputs = inputs;
    this.panel = document.querySelector("#live-model");
    this.status = document.querySelector("#live-status");
    this.metrics = document.querySelector("#live-metrics");
    this.legend = document.querySelector("#live-legend");
    this.comparison = document.querySelector("#live-comparison");
    this.figure = document.querySelector("#live-figure");
    this.compareButton = document.querySelector("#show-fit");
    this.changes = document.querySelector("#show-road-changes");
    this.version = 0;
    this.comparison.addEventListener("toggle", () => this.renderPlot());
    this.compareButton.addEventListener("click", () => {
      this.comparison.open = true;
      this.panel.scrollIntoView({block: "start"});
    });
    this.changes.addEventListener("change", () => this.renderOverlay());
  }

  update(message, state = "") {
    this.status.textContent = message;
    this.status.dataset.state = state;
  }

  clear() {
    clearTimeout(this.timer);
    this.version += 1;
    this.pending = null;
    this.result = null;
    this.metrics.hidden = this.legend.hidden = this.comparison.hidden = true;
    this.compareButton.hidden = true;
    this.comparison.open = false;
    this.map.setChanges(null);
    if (window.Plotly) window.Plotly.purge(this.figure);
  }

  schedule(hasTerrain, hasDesign) {
    this.panel.hidden = !hasTerrain;
    if (!hasDesign) {
      this.clear();
      this.update("Finish drawing a road to see its fitted elevation.");
      return;
    }
    clearTimeout(this.timer);
    const version = ++this.version;
    this.pending = null;
    this.map.setChanges(null);
    this.update("Updating the road fit…");
    this.timer = setTimeout(() => {
      this.pending = version;
      this.fit();
    }, 400);
  }

  async fit() {
    if (this.pending !== this.version || this.running) return;
    const version = this.pending;
    this.pending = null;
    this.running = true;
    try {
      const payload = this.inputs();
      if (!payload) return;
      const result = await this.request("/api/preview-model", {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
      });
      if (version !== this.version) return;
      this.result = result;
      this.resultVersion = version;
      this.showResult();
    } catch (error) {
      if (version === this.version) {
        this.update(this.result ? `${error.message} The comparison shows the previous fit.` : error.message, "error");
      }
    } finally {
      this.running = false;
      if (this.pending === this.version) this.fit();
    }
  }

  showResult() {
    const {metrics, summary} = this.result;
    const format = value => value.toLocaleString(undefined, {maximumFractionDigits: 2});
    document.querySelector("#live-grade").textContent = metrics.maxGrade === null ? "—" : `${format(metrics.maxGrade * 100)}%`;
    document.querySelector("#live-cut").textContent = `${format(metrics.maxCut)} m`;
    document.querySelector("#live-fill").textContent = `${format(metrics.maxFill)} m`;
    document.querySelector("#live-edges").textContent = summary.edgeJumps.toLocaleString();
    const skipped = summary.skippedRoads
      ? ` ${summary.skippedRoads} ${summary.skippedRoads === 1 ? "road was" : "roads were"} outside this terrain.` : "";
    const scope = summary.fitScope ? ` Run limited to the ${summary.fitScope}.` : "";
    const omitted = summary.skippedImportFeatures
      ? ` ${summary.skippedImportFeatures} imported features without a usable road centreline were left out.` : "";
    const fit = summary.roadFitProblem ? `Using existing elevations. ${summary.roadFitProblem}` :
      `${summary.roadCells.toLocaleString()} road cells fitted.`;
    this.update(`${fit}${scope}${skipped}${omitted}`);
    this.metrics.hidden = this.comparison.hidden = this.compareButton.hidden = Boolean(summary.roadFitProblem);
    this.legend.hidden = !summary.roadCells || Boolean(summary.roadFitProblem);
    this.renderOverlay();
    this.renderPlot();
  }

  renderOverlay() {
    this.map.setChanges(this.changes.checked && this.resultVersion === this.version ? this.result?.overlay : null);
  }

  async renderPlot() {
    const result = this.result;
    if (!result || !this.comparison.open) return;
    try {
      const plotly = await loadPlotly();
      if (result !== this.result || !this.comparison.open) return;
      const {data, layout} = result.figure;
      const camera = {eye: {x: 1.85, y: 1.85, z: 1.3}};
      await plotly.react(this.figure, data, {
        ...layout,
        scene: {...layout.scene, camera},
        scene2: {...layout.scene2, camera},
        legend: {...layout.legend, orientation: "h", x: 0, y: -0.16},
        margin: {...layout.margin, b: 74},
      }, {responsive: true, displaylogo: false});
    } catch {
      if (result === this.result) this.figure.textContent = "Could not display the 3D comparison.";
    }
  }
}
