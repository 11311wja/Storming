"use strict";

const comparison = document.querySelector("#terrain-comparison");
const figure = window.stormingValidationData;

function showUnavailable() {
  comparison.textContent = "Could not open the 3D result. Keep the result files together and reopen the page.";
}

if (figure && window.Plotly) {
  Plotly.newPlot(comparison, figure.data, figure.layout, {responsive: true, displaylogo: false})
    .catch(showUnavailable);
} else {
  showUnavailable();
}
