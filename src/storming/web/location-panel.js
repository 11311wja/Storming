export function connectLocationSearch(request, loadSite) {
  const input = document.querySelector("#location-query");
  const search = document.querySelector("#location-search");
  const matches = document.querySelector("#location-matches");
  const status = document.querySelector("#location-status");
  let revision = 0;

  function message(text, error = false) {
    status.textContent = text;
    status.hidden = !text;
    status.dataset.state = error ? "error" : "";
  }

  function clearMatches() {
    matches.replaceChildren();
    matches.hidden = true;
  }

  async function pick(place) {
    message("Loading elevation…");
    clearMatches();
    try {
      await loadSite(place);
      message("");
    } catch (error) {
      message(error.message, true);
    }
  }

  async function lookup() {
    const query = input.value.trim();
    const current = ++revision;
    clearMatches();
    if (query.length < 2) {
      message("Enter an Ontario address or place.", true);
      input.focus();
      return;
    }
    message("Finding locations…");
    try {
      const {places} = await request("/api/places", {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({query}),
      });
      if (current !== revision) return;
      if (!places.length) {
        message("No Ontario matches. Add a town or try latitude, longitude.", true);
      } else if (places.length === 1) {
        await pick(places[0]);
      } else {
        for (const place of places) {
          const item = document.createElement("li");
          const button = document.createElement("button");
          const label = document.createElement("span");
          const category = document.createElement("small");
          button.type = "button";
          label.textContent = place.name;
          category.textContent = place.category;
          button.append(label, category);
          button.addEventListener("click", () => pick(place));
          item.append(button);
          matches.append(item);
        }
        matches.hidden = false;
        message("Choose a match to load its elevation.");
      }
    } catch (error) {
      if (current === revision) message(error.message, true);
    }
  }

  search.addEventListener("click", lookup);
  input.addEventListener("keydown", event => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    lookup();
  });
  input.addEventListener("input", () => {
    revision += 1;
    clearMatches();
    message("");
  });
}
