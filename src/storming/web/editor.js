import {WorkspaceMap, centreOf, layerBounds, placeLayer} from "./workspace-map.js";
import {connectLocationSearch} from "./location-panel.js";
import {LiveModel} from "./live-model.js";
import {DrainagePanel, ElevationContext} from "./drainage-panel.js";

(() => {
  const form = document.querySelector("#scenario");
  const terrain = document.querySelector("#terrain");
  const vectorCrs = document.querySelector("#vector-crs");
  const terrainInput = document.querySelector("#terrain-file");
  const terrainName = document.querySelector("#terrain-name");
  const terrainDimensions = document.querySelector("#terrain-dimensions");
  const terrainSource = document.querySelector("#terrain-source");
  const mapEmpty = document.querySelector("#map-empty");
  const recenter = document.querySelector("#load-map-centre");
  const terrainLimit = document.querySelector("#terrain-limit");
  const status = document.querySelector("#status");
  const resultPanel = document.querySelector("#result");
  const roadCoverageNote = document.querySelector("#road-coverage-note");
  const runButton = document.querySelector("#run");
  const exampleButton = document.querySelector("#example");
  const exampleChoice = document.querySelector("#example-choice");
  const removeExampleButton = document.querySelector("#remove-example-layers");
  const profiles = document.querySelector("#road-profiles");
  const configInputs = [...form.querySelectorAll("[data-config]")];
  const planTemplate = document.querySelector("#plan-template");
  const planPanels = {};
  const layerLabels = {roads: "Roads", houses: "Housing", water: "Water", blocking: "Blocking"};
  const layerNouns = {roads: "road", houses: "building", water: "water area", blocking: "blocking area"};
  const layerFields = Object.fromEntries(Object.keys(layerLabels).map(key => [key, document.getElementById(key)]));
  const planKeys = {roads: "roadPlan", houses: "housePlan", water: "waterPlan", blocking: "blockingPlan"};
  const roads = layerFields.roads;
  const placementLayer = document.querySelector("#placement-layer");
  const scaleRange = document.querySelector("#scale-range");
  const scalePercent = document.querySelector("#scale-percent");
  const siteType = document.querySelector("#site-type");
  const sizeFields = Object.fromEntries(["width", "height", "cell", "elevation"].map(
    key => [key, document.getElementById(`site-${key}`)]
  ));
  const widthInput = document.querySelector("#draw-width");
  const shapeInput = document.querySelector("#draw-shape");
  const finishShape = document.querySelector("#finish-shape");
  const undoButton = document.querySelector("#undo-map");
  const hint = document.querySelector("#map-hint");
  const undo = [];
  const layers = {};
  const exampleFeatures = {};
  let site = null;
  let busy = false;
  let stale = false;
  let adjustingSlider = false;
  let terrainFile = null;
  let terrainReplaced = false;
  const map = new WorkspaceMap(document.querySelector("#site-map"), document.querySelector("#site-scale"), {
    busy: () => busy,
    hint: text => { hint.textContent = text; },
    move: moveLayer,
    editRoad,
    draw: addFeature,
    draftChanged: updateUndoButton,
    viewport: () => elevation.schedule(),
    region: bounds => drainage.select(bounds),
    destination: ring => drainage.chooseDestination(ring),
    escape: () => setTool("pan"),
    drawDrainage: (ctx, scale) => drainage.draw(ctx, scale),
  });
  const elevation = new ElevationContext(map, request);
  const drainage = new DrainagePanel(map, request, scenarioPayload, setTool, scheduleRoadFit);
  const live = new LiveModel(map, request, scenarioPayload);
  connectLocationSearch(request, loadOntarioSite);

  for (const [layer, key] of Object.entries(planKeys)) {
    const panel = planTemplate.content.firstElementChild.cloneNode(true);
    panel.querySelector("legend").textContent = layerLabels[layer];
    if (layer !== "roads") panel.querySelector("[data-plan=widths_in_plan_units]").closest("label").remove();
    const mode = panel.querySelector("[data-mode]");
    mode.addEventListener("change", () => {
      panel.querySelector(".plan-fields").hidden = mode.value !== "local";
    });
    panel.addEventListener("change", () => { stale = true; });
    document.querySelector("#alignment-layers").append(panel);
    planPanels[key] = panel;
  }

  function setStatus(message = "", state = "") {
    status.hidden = !message;
    status.textContent = message;
    status.dataset.state = state;
  }

  function setBusy(value) {
    busy = value;
    for (const input of form.elements) input.disabled = value;
    if (!site) {
      for (const button of form.querySelectorAll("[data-tool]")) button.disabled = true;
    }
    updateUndoButton();
    updateSaveButton();
    drainage.locked = value;
    drainage.update();
    form.setAttribute("aria-busy", String(value));
  }

  function updateUndoButton() {
    const hasPoint = map.draft.length > 0;
    undoButton.disabled = busy || (!hasPoint && !undo.length);
    undoButton.textContent = hasPoint ? "Undo point" : "Undo";
  }

  function hasDesign() {
    return ["roads", "water", "blocking"].some(key => layers[key]?.bounds);
  }

  function updateSaveButton() {
    runButton.disabled = busy || !site || !hasDesign();
  }

  function scheduleFit() {
    updateSaveButton();
    drainage.hasRoad = Boolean(layers.roads?.bounds);
    drainage.invalidate();
    drainage.update();
    scheduleRoadFit();
  }

  function scheduleRoadFit() {
    live.schedule(Boolean(site), Boolean(site && hasDesign()));
  }

  async function request(url, options) {
    const response = await fetch(url, options);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "The local request failed.");
    return data;
  }

  function setTerrainFile(file) {
    terrainFile = file;
    terrainInput.value = "";
    terrainName.textContent = file?.name ?? "";
    terrainName.hidden = !file || file.name === "Example terrain";
    terrain.placeholder = file ? "Paste terrain JSON to replace the loaded map." : "";
    recenter.hidden = !file?.location;
    terrainSource.replaceChildren();
    terrainSource.hidden = !file?.location?.source;
    if (file?.location?.source) {
      const {name, url, coverage} = file.location.source;
      const attribution = document.createElement("a");
      attribution.textContent = name;
      if (typeof url === "string" && url.startsWith("https://data.ontario.ca/")) attribution.href = url;
      attribution.target = "_blank";
      attribution.rel = "noopener";
      terrainSource.append(attribution, ` · ${Math.round(coverage * 100)}% elevation coverage`);
    }
  }

  const featureId = (feature, index) => String(feature.id ?? feature.properties?.id ?? index + 1);

  function setExampleFeatures(key, ids = new Set()) {
    exampleFeatures[key] = ids;
    removeExampleButton.hidden = !Object.values(exampleFeatures).some(features => features.size);
  }

  function fillInputs(input, isExample = false) {
    const pasted = typeof input.terrain === "string";
    setTerrainFile(pasted ? null : input.terrain);
    terrain.value = pasted ? input.terrain : "";
    for (const [key, field] of Object.entries(layerFields)) {
      field.value = formatMap(input[key] ?? "");
      setExampleFeatures(key, isExample && field.value ? new Set(JSON.parse(field.value).features.map(featureId)) : undefined);
    }
    terrainReplaced = false;
    vectorCrs.value = input.vectorCrs ?? "";
    for (const field of configInputs) {
      field.value = input.config[field.dataset.config] * Number(field.dataset.factor || 1);
    }
    for (const [key, panel] of Object.entries(planPanels)) fillPlan(panel, input[key]);
    refreshProfiles(input.roadProfiles);
    undo.length = 0;
    setTool("pan");
  }

  function fillPlan(panel, saved) {
    panel.querySelector("[data-mode]").value = saved ? "local" : "georeferenced";
    panel.querySelector(".plan-fields").hidden = !saved;
    for (const field of panel.querySelectorAll("[data-plan]")) {
      const value = saved?.[field.dataset.plan];
      if (field.type === "checkbox") field.checked = value ?? field.defaultChecked;
      else field.value = value ?? field.defaultValue;
    }
  }

  function formatMap(text) {
    try {
      const document = JSON.parse(text);
      if (!Array.isArray(document.features)) return text;
      const {features, ...header} = document;
      const prefix = JSON.stringify(header, null, 2).slice(0, -2);
      return `${prefix},\n  "features": [\n    ${features.map(feature => JSON.stringify(feature)).join(",\n    ")}\n  ]\n}`;
    } catch {
      return text;
    }
  }

  function refreshProfiles(saved = null) {
    const previous = new Map(saved ? Object.entries(saved) : [...profiles.querySelectorAll("select")]
      .map(field => [field.dataset.road, field.value]));
    let entries;
    try {
      entries = JSON.parse(roads.value).features;
    } catch {
      entries = null;
    }
    profiles.replaceChildren();
    if (!Array.isArray(entries) || entries.length === 0) {
      profiles.textContent = "Load road GeoJSON to choose individual profiles.";
      return;
    }
    const ids = new Set();
    entries.forEach((feature, index) => {
      if (!feature || typeof feature !== "object") return;
      const id = featureId(feature, index);
      if (ids.has(id)) return;
      ids.add(id);
      const label = document.createElement("label");
      const name = document.createElement("span");
      const select = document.createElement("select");
      name.textContent = id;
      select.dataset.road = id;
      select.dataset.base = feature.properties?.profile || "default";
      for (const [value, text] of [
        ["default", "Use global settings"], ["smoother", "More smoothing"], ["straight", "Straight grade"],
      ]) {
        select.add(new Option(text, value));
      }
      select.value = previous.get(id) ?? select.dataset.base;
      label.append(name, select);
      profiles.append(label);
    });
  }

  function numeric(field) {
    if (!Number.isFinite(field.valueAsNumber)) {
      throw new Error(`Enter a number for ${field.closest("label").textContent.trim()}.`);
    }
    return field.valueAsNumber;
  }

  function readPlan(panel) {
    if (panel.querySelector("[data-mode]").value !== "local") return null;
    return Object.fromEntries([...panel.querySelectorAll("[data-plan]")].map(field => [
      field.dataset.plan, field.type === "checkbox" ? field.checked : numeric(field),
    ]));
  }

  const formatMetres = value => Number(value.toFixed(2)).toLocaleString();
  const boxSize = bounds => [bounds[2] - bounds[0], bounds[3] - bounds[1]];
  const blankPlacement = () => ({scale: 1, x: 0, y: 0});

  function outsideBounds(bounds, siteBounds) {
    return bounds && siteBounds && (
      bounds[2] < siteBounds[0] || bounds[0] > siteBounds[2] ||
      bounds[3] < siteBounds[1] || bounds[1] > siteBounds[3]
    );
  }

  function showSite(preview) {
    live.clear();
    site = preview;
    mapEmpty.hidden = true;
    terrainDimensions.hidden = false;
    const {gridCols: cols, gridRows: rows, cellSize, crs, maxModelCells} = preview;
    const width = cols * cellSize[0], height = rows * cellSize[1];
    const spacing = Math.abs(cellSize[0] - cellSize[1]) < 0.000001
      ? formatMetres(cellSize[0]) : cellSize.map(formatMetres).join(" × ");
    terrainDimensions.textContent =
      `${formatMetres(width)} × ${formatMetres(height)} m · ${spacing} m grid`;
    document.querySelector("#projection").textContent = crs;
    sizeFields.width.value = Number(width.toPrecision(10));
    sizeFields.height.value = Number(height.toPrecision(10));
    sizeFields.cell.value = Number(Math.max(...cellSize).toPrecision(10));
    terrainLimit.hidden = cols * rows <= maxModelCells;
    if (!terrainLimit.hidden) {
      siteType.value = "resize";
      const reduction = Math.sqrt(cols * rows / maxModelCells);
      const targetCols = Math.min(maxModelCells, Math.max(1, Math.floor(cols / reduction)));
      const targetRows = Math.floor(maxModelCells / targetCols);
      const cell = Math.max(width / targetCols, height / targetRows, ...cellSize);
      sizeFields.cell.value = Math.ceil(cell * 100.1) / 100;
      siteType.closest("details").open = true;
    }
    showSizePreview();
    const online = Boolean(terrainFile?.location?.source);
    elevation.reset(online ? crs : null);
    map.setTerrain(preview, online);
    drainage.reset();
  }

  function terrainInputValue() {
    return terrainFile || {json: terrain.value};
  }

  function changeLayer(key, document) {
    const bounds = layerBounds(document);
    layers[key] = {document, bounds, placement: blankPlacement()};
    renderLayer(key);
  }

  function renderLayer(key, keepTypedScale = false) {
    const layer = layers[key];
    const view = currentLayer(key);
    map.setLayer(key, view);
    const count = view?.features.length ?? 0;
    const noun = layerNouns[key];
    document.querySelector(`#${key}-count`).textContent = `${count} ${noun}${count === 1 ? "" : "s"}`;
    if (key === "roads") {
      const outside = map.online ? 0 :
        view?.features.filter(feature => outsideBounds(layerBounds({features: [feature]}), site?.bounds)).length ?? 0;
      roadCoverageNote.hidden = !outside;
      roadCoverageNote.textContent = outside === 1
        ? "One road is outside this terrain."
        : `${outside.toLocaleString()} roads are outside this terrain.`;
    }
    if (key !== placementLayer.value) return;
    const scale = layer?.placement.scale ?? 1;
    scaleRange.value = Math.log10(scale);
    if (!keepTypedScale) scalePercent.value = Number((scale * 100).toPrecision(5));
    const terrainBox = site?.bounds;
    const extent = layer?.bounds;
    let text = "Import or draw a layer to see its size.";
    if (extent) {
      const [width, height] = boxSize(extent).map(value => value * scale);
      text = key === "roads" && Math.min(width, height) < 0.01
        ? `${formatMetres(Math.max(width, height))} m centreline span`
        : `${formatMetres(width)} × ${formatMetres(height)} m across`;
      const [cx, cy] = centreOf(extent);
      const {x, y} = layer.placement;
      const placedBounds = [cx + x - width / 2, cy + y - height / 2, cx + x + width / 2, cy + y + height / 2];
      if (!map.online && outsideBounds(placedBounds, terrainBox)) text += " · Outside elevation coverage";
    }
    document.querySelector("#layer-size").textContent = text;
  }

  function currentLayer(key) {
    const layer = layers[key];
    if (!layer?.bounds) return layer?.document;
    return placeLayer(layer.document, site.crs, centreOf(layer.bounds), layer.placement);
  }

  function rememberLayer(...keys) {
    undo.push(keys.map(key => {
      let plan;
      try { plan = readPlan(planPanels[planKeys[key]]); } catch { plan = null; }
      const current = layers[key];
      return {
        key, plan, text: layerFields[key].value, example: exampleFeatures[key],
        layer: current ? {...current, placement: {...current.placement}} : undefined,
      };
    }));
    if (undo.length > 20) undo.shift();
    updateUndoButton();
  }

  function undoEdit() {
    if (map.undoPoint()) return;
    const edits = undo.pop();
    if (!edits) return;
    for (const {key, text, plan, layer, example} of edits) {
      layerFields[key].value = text;
      fillPlan(planPanels[planKeys[key]], plan);
      layers[key] = layer;
      setExampleFeatures(key, example);
      if (key === "roads") refreshProfiles();
      renderLayer(key);
    }
    updateUndoButton();
    scheduleFit();
  }

  function removeExampleLayers(remember = false) {
    const keys = Object.keys(layerFields).filter(key => exampleFeatures[key]?.size);
    if (!keys.length) return false;
    if (remember) rememberLayer(...keys);
    for (const key of keys) {
      const field = layerFields[key];
      const document = JSON.parse(field.value);
      document.features = document.features.filter((feature, index) => !exampleFeatures[key].has(featureId(feature, index)));
      field.value = formatMap(JSON.stringify(document));
      if (!document.features.length) fillPlan(planPanels[planKeys[key]], null);
      setExampleFeatures(key);
    }
    if (keys.includes("roads")) refreshProfiles();
    return true;
  }

  function blankLayer() {
    return {type: "FeatureCollection", crs: {type: "name", properties: {name: site.crs}}, features: []};
  }

  function commitLayer(key) {
    const document = currentLayer(key) ?? blankLayer();
    layerFields[key].value = formatMap(JSON.stringify(document));
    fillPlan(planPanels[planKeys[key]], null);
    if (key === "roads") refreshProfiles();
    scheduleFit();
  }

  function ensureVisible(key) {
    form.querySelector(`[data-layer-visible="${key}"]`).checked = true;
    map.setVisible(key, true);
  }

  function moveLayer(key, [x, y]) {
    if (!layers[key]?.bounds) {
      hint.textContent = "Import or draw this layer before moving it.";
      return;
    }
    rememberLayer(key);
    const placement = layers[key].placement;
    placement.x += x;
    placement.y += y;
    renderLayer(key);
    commitLayer(key);
  }

  function editRoad(id, vertex, point) {
    const document = currentLayer("roads");
    const features = document.features.map(feature => {
      if (feature.id !== id) return feature;
      const coordinates = feature.geometry.coordinates.slice();
      coordinates[vertex] = point;
      return {...feature, geometry: {...feature.geometry, coordinates}};
    });
    rememberLayer("roads");
    changeLayer("roads", {...document, features});
    commitLayer("roads");
    hint.textContent = "Road updated. Drag another corner or choose a different road.";
  }

  function addFeature(key, geometry) {
    const width = widthInput.valueAsNumber;
    if (key === "roads" && !(width > 0)) {
      hint.textContent = "Enter a road width greater than zero.";
      return false;
    }
    if (layerFields[key].value.trim() && !layers[key]?.document) {
      hint.textContent = "Fit or replace the imported layer before drawing on it.";
      return false;
    }
    rememberLayer(key);
    const source = currentLayer(key) ?? blankLayer();
    const document = {...source, features: [...source.features]};
    const prefix = `Drawn ${key === "houses" ? "house" : layerNouns[key]}`;
    const ids = new Set(document.features.map(feature => feature.id));
    let count = 1;
    while (ids.has(`${prefix} ${count}`)) count++;
    document.features.push({
      type: "Feature", id: `${prefix} ${count}`, properties: key === "roads" ? {width} : {}, geometry,
    });
    changeLayer(key, document);
    commitLayer(key);
    ensureVisible(key);
    hint.textContent = `${prefix} ${count} added.`;
    return true;
  }

  function setTool(tool) {
    map.setTool(tool);
    for (const button of form.querySelectorAll("[data-tool]")) {
      button.setAttribute("aria-pressed", String(button.dataset.tool === tool));
    }
    document.querySelector("#draw-controls").hidden = ["pan", "move", "edit-road", "region"].includes(tool);
    document.querySelector("#road-width-field").hidden = tool !== "road";
    document.querySelector("#finish-road").hidden = tool !== "road";
    document.querySelector("#draw-shape-field").hidden = !map.drawingArea;
    finishShape.hidden = !map.drawingPolygon;
    finishShape.textContent = tool === "destination" ? "Finish receiving area" : "Finish shape";
    if (tool === "move") {
      ensureVisible(placementLayer.value);
      hint.textContent = `Drag on the map to move ${layerLabels[placementLayer.value].toLowerCase()}.`;
    } else if (tool === "pan") {
      hint.textContent = "Drag to pan. Distances are shown in metres.";
    } else if (tool === "edit-road") {
      ensureVisible("roads");
      hint.textContent = "Click a road line, then drag one of its corners.";
    } else {
      map.showDrawingHint();
    }
    if (tool === "region" || tool === "destination") {
      map.canvas.scrollIntoView({block: "center"});
      map.canvas.focus({preventScroll: true});
    }
    drainage.update();
  }

  function showSizePreview() {
    const width = sizeFields.width.valueAsNumber, height = sizeFields.height.valueAsNumber;
    const cell = sizeFields.cell.valueAsNumber;
    const cols = Math.ceil(width / cell), rows = Math.ceil(height / cell);
    const flat = siteType.value === "flat";
    document.querySelector("#site-flat-field").hidden = !flat;
    document.querySelector("#site-clear-field").hidden = !flat;
    const limit = site?.maxModelCells;
    document.querySelector("#size-preview").textContent = Math.min(width, height, cell) > 0
      ? `${cols.toLocaleString()} × ${rows.toLocaleString()} cells. ${limit && cols * rows > limit
        ? `Use a larger cell size or a smaller site to stay within ${limit.toLocaleString()} cells.`
        : flat
        ? "Creates an even elevation."
        : terrainFile?.location
        ? "Loads fresh elevation around the current site centre."
        : "Keeps the same centre. Outside the source map, elevations stay empty."}`
      : "Enter a positive width, height, and cell size.";
  }

  async function loadLayer(key) {
    if (!layerFields[key].value.trim()) {
      changeLayer(key, blankLayer());
      return;
    }
    try {
      const document = await request("/api/preview-layer", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          layer: key, crs: site.crs, source: layerFields[key].value,
          vectorCrs: vectorCrs.value.trim(), plan: readPlan(planPanels[planKeys[key]]),
        }),
      });
      changeLayer(key, document);
    } catch (error) {
      changeLayer(key, null);
      throw new Error(`${layerLabels[key]}: ${error.message}`);
    }
  }

  async function loadLayers() {
    const results = await Promise.allSettled(Object.keys(layerFields).map(loadLayer));
    scheduleFit();
    return results.filter(result => result.status === "rejected").map(result => result.reason.message).join(" ");
  }

  async function refreshMap(preview = null, replaceTerrain = terrainReplaced) {
    showSite(preview ?? await request("/api/preview-terrain", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({terrain: terrainInputValue()}),
    }));
    const removed = replaceTerrain && removeExampleLayers();
    terrainReplaced = false;
    const problem = await loadLayers();
    stale = false;
    if (problem) setStatus(`${problem} Use Fit layer to site for a local drawing.`, "error");
    else setStatus(removed ? "Terrain loaded. Example layers removed. You can draw or import your own." : "");
    return problem;
  }

  async function loadOntarioSite(payload) {
    setBusy(true);
    try {
      const {file, preview, location} = await request("/api/location-terrain", {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
      });
      terrain.value = "";
      siteType.value = "resize";
      setTerrainFile({file, name: location.name, location});
      await refreshMap(preview, true);
      undo.length = 0;
      resultPanel.hidden = true;
      setTool("pan");
    } finally {
      setBusy(false);
    }
  }

  function loadAround(centre) {
    return loadOntarioSite({
      name: terrainFile.location.name, crs: site.crs, viewCentre: centre,
      width: numeric(sizeFields.width), height: numeric(sizeFields.height), cell: numeric(sizeFields.cell),
    });
  }

  function showResult(result) {
    const metric = (count, noun) => `${count.toLocaleString()} ${noun}${count === 1 ? "" : "s"}`;
    document.querySelector("#summary").textContent = [
      metric(result.roadCells, "road cell"),
      ...(result.waterCells ? [metric(result.waterCells, "water cell")] : []),
      ...(result.blockingCells ? [metric(result.blockingCells, "blocking cell")] : []),
      metric(result.junctions, "junction"),
      metric(result.houses, "house footprint"),
      metric(result.edgeJumps, "flagged edge sample"),
    ].join(" · ");
    const roadNote = document.querySelector("#result-road-note");
    const skippedRoads = result.skippedRoads ?? 0;
    const roadNotes = [
      result.fitScope ? `Run limited to the ${result.fitScope}.` : "",
      skippedRoads ? `${metric(skippedRoads, "road")} outside the terrain were left out.` : "",
      result.skippedImportFeatures ? `${metric(result.skippedImportFeatures, "imported feature")} without a usable road centreline were left out.` : "",
      result.roadFitProblem ? `This run uses existing elevations. ${result.roadFitProblem}` : "",
    ].filter(Boolean);
    roadNote.hidden = !roadNotes.length;
    roadNote.textContent = roadNotes.join(" ");
    const housingNote = document.querySelector("#result-housing-note");
    const skipped = result.skippedHouses ?? 0;
    housingNote.hidden = !skipped;
    housingNote.textContent = skipped === 1
      ? "One building had no terrain elevation under it and was left out of this run."
      : `${skipped.toLocaleString()} buildings had no terrain elevation under them and were left out of this run.`;
    const alignment = result.alignment;
    const spatialSummary = document.querySelector("#alignment-summary");
    spatialSummary.hidden = !alignment;
    if (alignment) {
      const cells = alignment.cell_size_m.map(value => value.toLocaleString(undefined, {maximumFractionDigits: 3}));
      const scales = [
        ["Roads", alignment.road_plan], ["Housing", alignment.house_plan],
        ["Water", alignment.water_plan], ["Blocking", alignment.blocking_plan],
      ]
        .filter(([, plan]) => plan).map(([layer, plan]) => `${layer} ${plan.metres_per_unit} m per drawing unit`);
      spatialSummary.textContent = [
        alignment.working_crs, `${cells.join(" × ")} m cells`,
        ...(alignment.terrain_resampled ? [`Reprojected from ${alignment.source_terrain_crs}`] : []), ...scales,
      ].join(" · ");
    }
    for (const link of resultPanel.querySelectorAll("[data-artifact]")) {
      link.href = `/runs/${result.id}/${link.dataset.artifact}`;
    }
    resultPanel.hidden = false;
  }

  async function loadInputs(runId = null, example = null) {
    setBusy(true);
    setStatus(runId ? "Loading the saved run…" : example ? "Loading the example…" : "");
    try {
      if (runId) {
        const saved = await request(`/api/runs/${encodeURIComponent(runId)}`);
        fillInputs(saved.inputs);
        showResult(saved.result);
      } else if (example) {
        fillInputs(await request(`/api/examples/${example}`), true);
        history.replaceState(null, "", `/?example=${example}`);
        resultPanel.hidden = true;
      } else {
        fillInputs(await request("/api/defaults"));
        siteType.value = "flat";
        showSizePreview();
        return;
      }
      await refreshMap();
    } catch (error) {
      setStatus(`Could not load the inputs. ${error.message}`, "error");
    } finally {
      setBusy(false);
    }
  }

  terrain.addEventListener("input", () => { setTerrainFile(null); terrainReplaced = stale = true; });
  for (const [key, field] of Object.entries(layerFields)) {
    field.addEventListener("input", () => {
      setExampleFeatures(key);
      if (key === "roads") refreshProfiles();
      stale = true;
    });
  }
  vectorCrs.addEventListener("input", () => { stale = true; });
  terrainInput.addEventListener("change", async () => {
    const file = terrainInput.files[0];
    if (!file) return;
    terrainInput.value = "";
    const pasted = /\.json$/i.test(file.name);
    if (file.size > (pasted ? 16 * 1024 ** 2 : 1024 ** 3)) {
      setStatus(pasted ? "Import a GeoTIFF for terrain files larger than 16 MiB." : "Choose a GeoTIFF up to 1 GiB.", "error");
      return;
    }
    const previousFile = terrainFile, previousText = terrain.value;
    setBusy(true);
    setStatus(`Reading ${file.name}…`);
    try {
      let preview = null;
      if (pasted) {
        terrain.value = await file.text();
        setTerrainFile(null);
      } else {
        const imported = await request("/api/terrain-upload", {
          method: "POST", headers: {"Content-Type": "image/tiff"}, body: file,
        });
        setTerrainFile({file: imported.file, name: file.name});
        terrain.value = "";
        preview = imported.preview;
      }
      siteType.value = "resize";
      await refreshMap(preview, true);
      undo.length = 0;
      setTool("pan");
      resultPanel.hidden = true;
    } catch (error) {
      setTerrainFile(previousFile);
      terrain.value = previousText;
      setStatus(error.message, "error");
    } finally {
      setBusy(false);
    }
  });

  for (const input of form.querySelectorAll("[data-vector]")) {
    input.addEventListener("change", async () => {
      const file = input.files[0];
      if (!file) return;
      setBusy(true);
      try {
        const key = input.dataset.vector;
        const document = JSON.parse(await file.text());
        if (document?.type !== "FeatureCollection" || !Array.isArray(document.features)) {
          throw new Error("Choose a GeoJSON FeatureCollection.");
        }
        if (!site) throw new Error("Load or create terrain before importing a layer.");
        rememberLayer(key);
        if (key === "roads") {
          for (const feature of document.features) {
            if (["LineString", "MultiLineString"].includes(feature?.geometry?.type) && feature.properties?.width == null) {
              feature.properties = {...feature.properties, width: widthInput.valueAsNumber || 7};
            }
          }
        }
        layerFields[key].value = formatMap(JSON.stringify(document));
        setExampleFeatures(key);
        fillPlan(planPanels[planKeys[key]], null);
        if (key === "roads") refreshProfiles({});
        placementLayer.value = key;
        map.selected = key;
        ensureVisible(key);
        await loadLayer(key);
        scheduleFit();
        setStatus(`Imported ${file.name}. If the layer is outside the site, choose Fit layer to site.`);
      } catch (error) {
        setStatus(`${error.message} Use Fit layer to site if the file uses local drawing coordinates.`, "error");
      } finally {
        input.value = "";
        setBusy(false);
      }
    });
  }

  for (const button of form.querySelectorAll("[data-tool]")) {
    button.addEventListener("click", () => setTool(button.dataset.tool));
  }
  for (const control of form.querySelectorAll("[data-layer-visible]")) {
    control.addEventListener("change", () => map.setVisible(control.dataset.layerVisible, control.checked));
  }
  document.querySelector("#site-zoom-in").addEventListener("click", () => map.zoom(1.25));
  document.querySelector("#site-zoom-out").addEventListener("click", () => map.zoom(0.8));
  document.querySelector("#site-fit").addEventListener("click", () => map.fit());
  document.querySelector("#finish-road").addEventListener("click", () => map.finishRoad());
  finishShape.addEventListener("click", () => map.finishShape());
  shapeInput.addEventListener("change", () => {
    map.setAreaShape(shapeInput.value);
    finishShape.hidden = !map.drawingPolygon;
  });
  document.querySelector("#cancel-drawing").addEventListener("click", () => setTool("pan"));
  undoButton.addEventListener("click", undoEdit);
  placementLayer.addEventListener("change", () => {
    map.selected = placementLayer.value;
    renderLayer(map.selected);
    if (map.tool === "move") setTool("move");
  });

  function scaleLayer(value, final, keepTypedScale = false) {
    const key = placementLayer.value;
    const layer = layers[key];
    if (!layer?.bounds) return;
    if (!adjustingSlider) rememberLayer(key);
    layer.placement.scale = Math.max(0.01, Math.min(100, value));
    ensureVisible(key);
    renderLayer(key, keepTypedScale);
    adjustingSlider = !final;
    if (final || keepTypedScale) commitLayer(key);
  }

  scaleRange.addEventListener("input", () => scaleLayer(10 ** scaleRange.valueAsNumber, false));
  scaleRange.addEventListener("change", () => scaleLayer(10 ** scaleRange.valueAsNumber, true));
  scalePercent.addEventListener("input", () => {
    const value = scalePercent.valueAsNumber;
    if (Number.isFinite(value) && value >= 1 && value <= 10000) scaleLayer(value / 100, false, true);
  });
  scalePercent.addEventListener("change", () => {
    const value = scalePercent.valueAsNumber;
    if (Number.isFinite(value) && value > 0) scaleLayer(value / 100, true);
    else renderLayer(placementLayer.value);
  });
  scalePercent.addEventListener("blur", () => {
    adjustingSlider = false;
    renderLayer(placementLayer.value);
  });
  document.querySelector("#reset-layer").addEventListener("click", () => {
    const key = placementLayer.value;
    if (!layers[key]?.bounds) return;
    rememberLayer(key);
    layers[key].placement = blankPlacement();
    renderLayer(key);
    commitLayer(key);
    setStatus("Layer placement reset. Use Undo to restore the previous placement.");
  });
  document.querySelector("#clear-layer").addEventListener("click", () => {
    if (!site) return;
    const key = placementLayer.value;
    rememberLayer(key);
    setExampleFeatures(key);
    changeLayer(key, blankLayer());
    commitLayer(key);
    setStatus("Layer cleared. Use Undo to restore it.");
  });
  removeExampleButton.addEventListener("click", async () => {
    if (!site) return;
    setBusy(true);
    try {
      if (!removeExampleLayers(true)) return;
      const problem = await loadLayers();
      resultPanel.hidden = true;
      setStatus(problem || "Example layers removed. Use Undo to restore them.", problem ? "error" : "");
    } finally {
      setBusy(false);
    }
  });
  document.querySelector("#fit-layer").addEventListener("click", async () => {
    if (!site) return;
    const key = placementLayer.value;
    const original = layers[key]?.document;
    setBusy(true);
    try {
      const source = original ?? JSON.parse(layerFields[key].value);
      const bounds = layerBounds(source);
      if (!bounds) throw new Error("Import or draw a layer before fitting it.");
      const [siteWidth, siteHeight] = boxSize(site.bounds);
      const [layerWidth, layerHeight] = boxSize(bounds);
      const scale = 0.82 * Math.min(siteWidth / layerWidth, siteHeight / layerHeight);
      if (!Number.isFinite(scale) || scale <= 0) throw new Error("The layer has no usable size.");
      const anchor = centreOf(bounds), centre = centreOf(site.bounds);
      const placement = {scale, x: centre[0] - anchor[0], y: centre[1] - anchor[1]};
      let aligned = null;
      if (!original) {
        // A raw, unreferenced drawing gets a new metric placement when the user explicitly fits it.
        const translated = placeLayer(source, site.crs, anchor, placement);
        aligned = await request("/api/preview-layer", {
          method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({layer: key, crs: site.crs, source: JSON.stringify(translated)}),
        });
      }
      rememberLayer(key);
      if (aligned) changeLayer(key, aligned);
      else layers[key].placement = placement;
      ensureVisible(key);
      renderLayer(key);
      commitLayer(key);
      map.fit();
      setTool("move");
      setStatus("Layer fitted to the site. Drag it or adjust the scale to refine its placement.");
    } catch (error) {
      setStatus(error.message, "error");
    } finally {
      setBusy(false);
    }
  });

  for (const field of Object.values(sizeFields)) field.addEventListener("input", showSizePreview);
  siteType.addEventListener("change", showSizePreview);
  showSizePreview();
  document.querySelector("#apply-size").addEventListener("click", async () => {
    setBusy(true);
    try {
      const mode = siteType.value;
      if (mode === "resize" && terrainFile?.location) {
        await loadAround(site.centre);
        return;
      }
      const dimensions = {mode, width: numeric(sizeFields.width), height: numeric(sizeFields.height), cell: numeric(sizeFields.cell)};
      if (mode === "flat") {
        dimensions.elevation = numeric(sizeFields.elevation);
        if (site) Object.assign(dimensions, {crs: site.crs, centre: site.centre});
      }
      const {file, preview} = await request("/api/preview-terrain", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({dimensions, terrain: mode === "resize" ? terrainInputValue() : null}),
      });
      terrain.value = "";
      setTerrainFile({file, name: mode === "flat" ? "Flat terrain" : "Resized terrain"});
      showSite(preview);
      if (mode === "flat" || terrainReplaced) removeExampleLayers();
      terrainReplaced = false;
      if (mode === "flat" && document.querySelector("#site-clear").checked) {
        for (const key of Object.keys(layerFields)) {
          setExampleFeatures(key);
          changeLayer(key, blankLayer());
          commitLayer(key);
        }
      }
      const problem = await loadLayers();
      undo.length = 0;
      stale = false;
      resultPanel.hidden = true;
      setTool("pan");
      setStatus(problem || "Terrain dimensions applied.", problem ? "error" : "");
    } catch (error) {
      setStatus(error.message, "error");
    } finally {
      setBusy(false);
    }
  });
  document.querySelector("#update-map").addEventListener("click", async () => {
    setBusy(true);
    try { await refreshMap(); } catch (error) { setStatus(error.message, "error"); }
    finally { setBusy(false); }
  });

  recenter.addEventListener("click", async () => {
    try { await loadAround([map.camera.x, map.camera.y]); }
    catch (error) { setStatus(error.message, "error"); }
  });
  exampleButton.addEventListener("click", () => loadInputs(null, exampleChoice.value));
  document.querySelector("#sample-terrain").addEventListener("click", () => {
    exampleChoice.value = "oakville-terrain";
    loadInputs(null, "oakville-terrain");
  });
  for (const field of configInputs) field.addEventListener("input", scheduleFit);
  profiles.addEventListener("change", scheduleFit);

  function scenarioPayload() {
    if (!site) throw new Error("Load an elevation map first.");
    if (stale) throw new Error("Choose Update map to apply the pasted data or alignment settings.");
    if (site.gridCols * site.gridRows > site.maxModelCells) {
      throw new Error("Apply the suggested cell size in Site dimensions before fitting roads.");
    }
    const config = Object.fromEntries(configInputs.map(field => [
      field.dataset.config, numeric(field) / Number(field.dataset.factor || 1),
    ]));
    const roadProfiles = Object.fromEntries([...profiles.querySelectorAll("select")]
      .filter(field => field.value && field.value !== field.dataset.base)
      .map(field => [field.dataset.road, field.value]));
    const vectors = Object.fromEntries(Object.entries(layerFields).map(([key, field]) => [key, field.value]));
    const plans = Object.fromEntries(Object.entries(planPanels).map(([key, panel]) => [key, readPlan(panel)]));
    return {terrain: terrainInputValue(), ...vectors, ...plans, vectorCrs: vectorCrs.value.trim(), config, roadProfiles,
      fitRegion: drainage.region ?? null};
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (map.draft.length) {
      setStatus("Finish or cancel your drawing before running the model.", "error");
      return;
    }
    setBusy(true);
    runButton.textContent = "Saving…";
    setStatus("Saving the model and maps…");
    try {
      if (stale) {
        const error = await refreshMap();
        if (error) throw new Error(error);
      }
      if (!hasDesign()) {
        throw new Error("Draw or import a road, water area, or blocking area to run the model.");
      }
      const result = await request("/api/run", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(scenarioPayload()),
      });
      history.replaceState(null, "", `/?run=${result.id}`);
      showResult(result);
      setStatus(result.fitScope ? `Saved the ${result.fitScope}. All imported roads are still on the map.` : "Run complete. Your inputs are still in the editor.");
    } catch (error) {
      setStatus(error.message, "error");
    } finally {
      runButton.textContent = "Save run";
      setBusy(false);
    }
  });

  const parameters = new URLSearchParams(location.search);
  const example = [...exampleChoice.options].find(option => option.value === parameters.get("example"))?.value;
  if (example) exampleChoice.value = example;
  loadInputs(parameters.get("run"), example);
})();
