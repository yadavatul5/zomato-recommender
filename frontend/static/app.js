// Vanilla JS front end. All dynamic text is set via textContent, so untrusted strings are never parsed as markup.
(function () {
  "use strict";

  const DEFAULT_MIN_RATING = "4.0";
  const DEFAULT_MAX_COST = "2000";
  const BUDGET_MIN = 1000;
  const BUDGET_MAX = 5000;
  const NOTES_LIMIT = 500;
  const SUGGESTED_CUISINES = ["North Indian", "Chinese", "Italian", "Cafe", "Andhra"];
  const RELAXATION_NOTES = {
    budget_adjacent:
      "Showing a slightly higher budget because the selected amount had fewer than 5 matches.",
    cuisine_substring:
      "Showing partial cuisine matches because exact cuisine matches were fewer than 5.",
  };

  const $ = (id) => document.getElementById(id);
  const form = $("pref-form");
  const submitBtn = $("submit");
  const submitLabel = $("submit-label");
  const submitDots = $("submit-dots");
  const notes = $("additional_preferences");
  const notesCounter = $("notes-counter");

  let cuisineOptions = [];
  let cuisineActiveIndex = -1;
  let locationOptions = [];
  let locationActiveIndex = -1;
  let inFlight = false;
  let requestId = 0;
  let metaReady = false;

  function apiUrl(path) {
    const base = String(window.AURELIA_API_BASE || "").replace(/\/$/, "");
    return base + path;
  }

  function icon(name, sizeClass) {
    const source = document.querySelector('[data-icon="' + name + '"]');
    if (!source) return null;
    const node = source.cloneNode(true);
    node.removeAttribute("data-icon");
    node.classList.remove("ic-20");
    node.classList.add(sizeClass || "ic-16");
    return node;
  }

  function el(tag, opts, children) {
    const node = document.createElement(tag);
    if (opts) {
      if (opts.className) node.className = opts.className;
      if (opts.text !== undefined) node.textContent = opts.text;
      if (opts.attrs) {
        Object.keys(opts.attrs).forEach((key) => node.setAttribute(key, opts.attrs[key]));
      }
    }
    (children || []).forEach((child) => child && node.appendChild(child));
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function hide(id) {
    $(id).hidden = true;
  }

  function show(id) {
    $(id).hidden = false;
  }

  function voteLabel(votes) {
    const n = Number(votes) || 0;
    return n.toLocaleString() + (n === 1 ? " vote" : " votes");
  }

  function syncCuisineChips() {
    const value = $("cuisine").value.trim().toLowerCase();
    $("cuisine-chips").querySelectorAll(".chip").forEach((chip) => {
      chip.classList.toggle("is-selected", chip.textContent.toLowerCase() === value);
    });
  }

  function cuisineMenuOpen() {
    return !$("cuisine-menu").hidden;
  }

  function locationMenuOpen() {
    return !$("location-menu").hidden;
  }

  function setLocationExpanded(open) {
    $("location-trigger").setAttribute("aria-expanded", String(open));
  }

  function closeLocationMenu() {
    $("location-menu").hidden = true;
    $("location-search").value = "";
    locationActiveIndex = -1;
    setLocationExpanded(false);
  }

  function visibleLocationButtons() {
    return Array.from($("location-list").querySelectorAll(".location-option"));
  }

  function highlightLocation(index) {
    const buttons = visibleLocationButtons();
    buttons.forEach((btn, i) => btn.classList.toggle("is-active", i === index));
    locationActiveIndex = index;
    if (buttons[index]) buttons[index].scrollIntoView({ block: "nearest" });
  }

  function syncLocationLabel() {
    const value = $("location").value;
    $("location-value").textContent = value || "Any locality";
  }

  function chooseLocation(name) {
    $("location").value = name;
    syncLocationLabel();
    $("location").dispatchEvent(new Event("change", { bubbles: true }));
    clearFormError();
    closeLocationMenu();
    $("location-trigger").focus();
  }

  function renderLocationMenu(filterText) {
    const list = $("location-list");
    clear(list);
    const query = (filterText || "").trim().toLowerCase();
    const selectedValue = $("location").value;
    const choices = [{ value: "", label: "Any locality" }].concat(
      locationOptions.map((name) => ({ value: name, label: name }))
    );
    const matches = choices.filter((item) => {
      if (!query) return true;
      return item.label.toLowerCase().indexOf(query) !== -1;
    });
    if (!matches.length) {
      list.appendChild(el("li", { className: "location-empty", text: "No matching localities" }));
    } else {
      matches.forEach((item) => {
        const option = el("button", {
          className: "location-option",
          text: item.label,
          attrs: {
            type: "button",
            role: "option",
            "aria-selected": String(item.value === selectedValue),
          },
        });
        option.dataset.value = item.value;
        option.addEventListener("mousedown", (event) => {
          event.preventDefault();
          chooseLocation(item.value);
        });
        list.appendChild(el("li", null, [option]));
      });
    }
    $("location-menu").hidden = false;
    setLocationExpanded(true);
    const selected = matches.findIndex((item) => item.value === selectedValue);
    highlightLocation(selected);
  }

  function openLocationMenu() {
    closeCuisineMenu();
    renderLocationMenu("");
  }

  function setCuisineExpanded(open) {
    $("cuisine").setAttribute("aria-expanded", String(open));
    $("cuisine-toggle").setAttribute("aria-expanded", String(open));
  }

  function closeCuisineMenu() {
    $("cuisine-menu").hidden = true;
    cuisineActiveIndex = -1;
    setCuisineExpanded(false);
  }

  function visibleCuisineButtons() {
    return Array.from($("cuisine-menu").querySelectorAll(".cuisine-option"));
  }

  function highlightCuisine(index) {
    const buttons = visibleCuisineButtons();
    buttons.forEach((btn, i) => btn.classList.toggle("is-active", i === index));
    cuisineActiveIndex = index;
    if (buttons[index]) buttons[index].scrollIntoView({ block: "nearest" });
  }

  function chooseCuisine(name) {
    $("cuisine").value = name;
    syncCuisineChips();
    clearFormError();
    closeCuisineMenu();
  }

  function renderCuisineMenu(filterText, showAll) {
    const menu = $("cuisine-menu");
    clear(menu);
    const query = (filterText || "").trim().toLowerCase();
    const matches = cuisineOptions.filter((name) => {
      if (showAll || !query) return true;
      return name.toLowerCase().indexOf(query) !== -1;
    });
    if (!matches.length) {
      menu.appendChild(el("li", { className: "cuisine-empty", text: "No matching cuisines" }));
    } else {
      matches.forEach((name) => {
        const option = el("button", {
          className: "cuisine-option",
          text: name,
          attrs: { type: "button", role: "option" },
        });
        option.addEventListener("mousedown", (event) => {
          event.preventDefault();
          chooseCuisine(name);
        });
        menu.appendChild(el("li", null, [option]));
      });
    }
    menu.hidden = false;
    setCuisineExpanded(true);
    const selected = matches.findIndex(
      (name) => name.toLowerCase() === $("cuisine").value.trim().toLowerCase()
    );
    highlightCuisine(selected);
  }

  function openCuisineMenu(showAll) {
    closeLocationMenu();
    renderCuisineMenu($("cuisine").value, showAll);
  }

  function formatRupees(amount) {
    return "₹" + Number(amount).toLocaleString("en-IN");
  }

  function budgetLabel(value) {
    return "Up to " + formatRupees(value);
  }

  function ratingLabel(value) {
    const n = Number(value) || 0;
    return n > 0 ? n.toFixed(1) + " and above" : "Any rating";
  }

  function updateSliderFill(slider) {
    const min = Number(slider.min) || 0;
    const max = Number(slider.max) || 1;
    const value = Number(slider.value) || 0;
    const pct = max === min ? 0 : ((value - min) / (max - min)) * 100;
    slider.style.setProperty("--slider-fill", pct + "%");
  }

  function syncBudgetLabel() {
    const budget = $("max_cost");
    const label = budgetLabel(budget.value);
    $("max_cost_value").textContent = label;
    budget.setAttribute("aria-valuetext", label + " for two");
    updateSliderFill(budget);
  }

  function syncRatingLabel() {
    const rating = $("min_rating");
    const label = ratingLabel(rating.value);
    $("min_rating_value").textContent = label;
    rating.setAttribute("aria-valuetext", label);
    updateSliderFill(rating);
  }

  function updateCounter() {
    notesCounter.textContent = notes.value.length + " / " + NOTES_LIMIT;
  }

  function setInvalid(invalid) {
    $("location-trigger").classList.toggle("is-invalid", invalid);
    $("cuisine").classList.toggle("is-invalid", invalid);
    if (invalid) {
      $("location-trigger").setAttribute("aria-invalid", "true");
      $("cuisine").setAttribute("aria-invalid", "true");
      $("location-trigger").setAttribute("aria-describedby", "form-error");
      $("cuisine").setAttribute("aria-describedby", "form-error");
    } else {
      $("location-trigger").removeAttribute("aria-invalid");
      $("cuisine").removeAttribute("aria-invalid");
      $("location-trigger").removeAttribute("aria-describedby");
      $("cuisine").removeAttribute("aria-describedby");
    }
  }

  function clearFormError() {
    $("form-error").hidden = true;
    setInvalid(false);
  }

  // ---------------------------------------------------------------- meta

  async function loadMeta() {
    submitBtn.disabled = true;
    try {
      const res = await fetch(apiUrl("/api/meta"));
      if (!res.ok) throw new Error("meta " + res.status);
      const meta = await res.json();
      populateForm(meta);
      if (!meta.locations || meta.locations.length === 0) {
        showFormError("The catalog is empty. Recommendations cannot run right now.");
        return;
      }
      metaReady = true;
      submitBtn.disabled = false;
    } catch (err) {
      showError("Could not load the form options. Please refresh the page.");
      showFormError("Could not load the form options. Please refresh the page.");
    }
  }

  function fillCatalogFacts(meta) {
    const places = $("fact-places");
    const localities = $("fact-localities");
    const cuisines = $("fact-cuisines");
    if (places && meta.catalog_rows != null) {
      places.textContent = Number(meta.catalog_rows).toLocaleString("en-IN");
    }
    if (localities && meta.locations) localities.textContent = String(meta.locations.length);
    if (cuisines && meta.cuisines) cuisines.textContent = String(meta.cuisines.length);
  }

  function coverTone(seed) {
    const hues = [8, 18, 28, 36, 348, 12];
    let hash = 0;
    const text = String(seed || "Aurelia");
    for (let i = 0; i < text.length; i += 1) {
      hash = (hash * 31 + text.charCodeAt(i)) >>> 0;
    }
    return hues[hash % hues.length];
  }

  function populateForm(meta) {
    fillCatalogFacts(meta);
    locationOptions = meta.locations.slice();

    const datalist = $("cuisine-options");
    cuisineOptions = meta.cuisines.slice();
    meta.cuisines.forEach((name) => {
      const opt = document.createElement("option");
      opt.value = name;
      datalist.appendChild(opt);
    });
    // Native datalist menus filter to the current value, so a selected cuisine
    // would only show itself. The custom listbox always offers the full catalog.
    $("cuisine").removeAttribute("list");

    const chips = $("cuisine-chips");
    const available = new Set(meta.cuisines.map((name) => name.toLowerCase()));
    SUGGESTED_CUISINES.forEach((name) => {
      if (!available.has(name.toLowerCase())) return;
      const chip = el("button", {
        className: "chip",
        text: name,
        attrs: { type: "button" },
      });
      chip.addEventListener("click", () => {
        chooseCuisine(name);
      });
      chips.appendChild(chip);
    });

    const budget = $("max_cost");
    budget.min = String(BUDGET_MIN);
    budget.max = String(BUDGET_MAX);
    budget.step = "500";
    budget.value = DEFAULT_MAX_COST;
    syncBudgetLabel();

    const rating = $("min_rating");
    rating.min = String(meta.rating_min);
    rating.max = String(meta.rating_max);
    rating.step = "0.5";
    rating.value = DEFAULT_MIN_RATING;
    syncRatingLabel();
  }

  // ------------------------------------------------------------- results

  function showError(message) {
    resetCanvas();
    $("error-text").textContent = message;
    show("error-banner");
  }

  function showFormError(message) {
    $("form-error").textContent = message;
    $("form-error").hidden = false;
  }

  function resetCanvas() {
    hide("idle-state");
    hide("loading-state");
    hide("error-banner");
    hide("success-state");
    hide("empty-state");
    hide("relaxation-banner");
    hide("summary");
    clear($("cards"));
    clear($("skeletons"));
    clear($("relaxation-copy"));
  }

  function showIdle() {
    resetCanvas();
    show("idle-state");
  }

  function setLoading(loading) {
    inFlight = loading;
    submitBtn.disabled = loading || !metaReady;
    submitDots.hidden = !loading;
    submitLabel.textContent = loading ? "Finding places…" : "Recommend places";
    submitBtn.setAttribute("aria-busy", String(loading));
    $("results").setAttribute("aria-busy", String(loading));
  }

  function readForm() {
    return {
      location: $("location").value.trim(),
      max_cost: parseInt($("max_cost").value, 10) || Number(DEFAULT_MAX_COST),
      cuisine: $("cuisine").value.trim(),
      min_rating: parseFloat($("min_rating").value) || 0,
      additional_preferences: notes.value.trim(),
    };
  }

  function buildPayload(values) {
    const payload = { min_rating: values.min_rating, max_cost: values.max_cost };
    if (values.location) payload.location = values.location;
    if (values.cuisine) payload.cuisine = values.cuisine;
    if (values.additional_preferences) {
      payload.additional_preferences = values.additional_preferences;
    }
    return payload;
  }

  function filterParts(values, relaxations) {
    const parts = [];
    if (values.location) parts.push(values.location);
    if (values.cuisine) parts.push(values.cuisine);
    if (values.max_cost) {
      let budget = budgetLabel(values.max_cost);
      if ((relaxations || []).indexOf("budget_adjacent") !== -1) budget += " (relaxed)";
      parts.push(budget);
    }
    parts.push(values.min_rating > 0 ? values.min_rating.toFixed(1) + "+" : "Any rating");
    return parts;
  }

  function resultsMeta(count, values, relaxations) {
    return (
      count.toLocaleString() +
      " candidates · filters: " +
      filterParts(values, relaxations).join(" · ")
    );
  }

  function loadingMeta(values) {
    return "Filtering " + filterParts(values).join(" · ");
  }

  function errorMessage(status, body) {
    if (status === 422) return "Please check your preferences and try again.";
    if (status === 502 || status === 503) {
      if (body && typeof body.detail === "string") return body.detail;
      return "Recommendations are temporarily unavailable. Try again in a moment.";
    }
    return "Something went wrong. Please try again.";
  }

  function showLoading(values) {
    resetCanvas();
    $("loading-filters").textContent = loadingMeta(values);
    const skeletons = $("skeletons");
    for (let i = 0; i < 3; i += 1) skeletons.appendChild(renderSkeleton());
    show("loading-state");
  }

  function renderSkeleton() {
    return el("div", { className: "skeleton" }, [
      el("div", { className: "sk-row" }, [
        el("div", { className: "sk-left" }, [
          el("div", { className: "sk", attrs: { style: "width:64px;height:64px;border-radius:16px" } }),
          el("div", { className: "sk-col" }, [
            el("div", { className: "sk", attrs: { style: "width:176px;height:20px" } }),
            el("div", { className: "sk", attrs: { style: "width:112px;height:14px" } }),
          ]),
        ]),
        el("div", { className: "sk", attrs: { style: "width:128px;height:24px;border-radius:999px" } }),
      ]),
      el("div", { className: "sk-pills" }, [
        el("div", { className: "sk", attrs: { style: "width:96px;height:24px;border-radius:999px" } }),
        el("div", { className: "sk", attrs: { style: "width:80px;height:24px;border-radius:999px" } }),
        el("div", { className: "sk", attrs: { style: "width:80px;height:24px;border-radius:999px" } }),
      ]),
      el("div", { className: "sk-lines" }, [
        el("div", { className: "sk", attrs: { style: "width:100%;height:16px" } }),
        el("div", { className: "sk", attrs: { style: "width:83%;height:16px" } }),
      ]),
    ]);
  }

  async function onSubmit(event) {
    event.preventDefault();
    if (inFlight || !metaReady) return;

    const values = readForm();
    if (!values.location && !values.cuisine) {
      showFormError("Choose a locality or a cuisine to continue.");
      setInvalid(true);
      showIdle();
      return;
    }
    clearFormError();

    const current = ++requestId;
    showLoading(values);
    setLoading(true);
    $("results").scrollIntoView({ block: "start" });
    try {
      const res = await fetch(apiUrl("/api/recommendations"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(buildPayload(values)),
      });
      let body = null;
      try {
        body = await res.json();
      } catch (e) {
        body = null;
      }
      if (current !== requestId) return;
      if (!res.ok) {
        showError(errorMessage(res.status, body));
        return;
      }
      renderResults(body, values);
    } catch (err) {
      if (current !== requestId) return;
      showError("Could not reach the server. Check your connection and try again.");
    } finally {
      if (current === requestId) setLoading(false);
    }
  }

  function renderResults(data, values) {
    const meta = data.meta || {};
    const count = meta.candidate_count != null ? meta.candidate_count : (data.recommendations || []).length;
    const relaxations = meta.relaxations || [];

    if (!data.recommendations || data.recommendations.length === 0) {
      renderEmpty(data, values, count, relaxations);
      return;
    }

    resetCanvas();
    $("results-meta").textContent = resultsMeta(count, values, relaxations);

    const notesForBanner = relaxations.map((code) => RELAXATION_NOTES[code]).filter(Boolean);
    if (notesForBanner.length) {
      const copy = $("relaxation-copy");
      notesForBanner.forEach((note) => copy.appendChild(el("p", { text: note })));
      show("relaxation-banner");
    }

    if (data.summary) {
      const summary = $("summary");
      summary.querySelector("p").textContent = data.summary;
      summary.hidden = false;
    }

    const cards = $("cards");
    data.recommendations.forEach((item) => cards.appendChild(renderCard(item)));
    show("success-state");
  }

  function renderEmpty(data, values, count, relaxations) {
    resetCanvas();
    $("empty-meta").textContent = resultsMeta(count || 0, values, relaxations);

    const bits = [];
    if (values.location) bits.push(values.location);
    if (values.cuisine) bits.push(values.cuisine);
    if (values.max_cost) bits.push(budgetLabel(values.max_cost) + " for two");
    if (values.min_rating > 0) bits.push(values.min_rating.toFixed(1) + "+ rating");

    let copy = data.summary || "";
    if (!copy) {
      copy = bits.length
        ? "No spots in the catalog matched " + bits.join(", ") + "."
        : "No spots in the catalog matched these filters.";
      const tips = [];
      if (values.min_rating > 0) tips.push("lowering the minimum rating");
      if (values.max_cost && values.max_cost < BUDGET_MAX) tips.push("raising your budget");
      if (values.cuisine) tips.push("searching another cuisine");
      if (!tips.length) tips.push("trying a different locality");
      copy += " Try " + tips.join(", ") + ".";
    }

    $("empty-copy").textContent = copy;
    show("empty-state");
  }

  function ratingChip(item) {
    const unrated = item.rating === null || item.rating === undefined;
    const chip = el("span", {
      className: unrated ? "chip-rating is-unrated" : "chip-rating",
    });
    if (!unrated) {
      const star = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      star.setAttribute("viewBox", "0 0 24 24");
      star.setAttribute("width", "14");
      star.setAttribute("height", "14");
      star.setAttribute("aria-hidden", "true");
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("fill", "currentColor");
      path.setAttribute(
        "d",
        "M12 17.27L18.18 21l-1.64-7.03L22 9.24l-7.19-.61L12 2 9.19 8.63 2 9.24l5.46 4.73L5.82 21z"
      );
      star.appendChild(path);
      chip.appendChild(star);
    }
    const text = unrated
      ? "No rating"
      : item.rating + " / 5 · " + voteLabel(item.votes);
    chip.appendChild(el("span", { text: text }));
    return chip;
  }

  function renderCard(item) {
    const nameRow = el("div", { className: "card-name-row" }, [
      el("h3", { text: item.name }),
    ]);
    if (item.explanation_source === "fallback") {
      nameRow.appendChild(el("span", { className: "chip-fallback", text: "Quick summary" }));
    }

    const cover = el("div", { className: "card-cover", attrs: { "aria-hidden": "true" } }, [
      icon("utensils", "ic-24"),
    ]);
    cover.style.setProperty(
      "--cover-h",
      String(coverTone((item.cuisines && item.cuisines[0]) || item.name))
    );

    const title = el("div", { className: "card-title" }, [
      cover,
      el("div", null, [
        nameRow,
        item.location
          ? el("p", { className: "card-locality" }, [icon("map-pin", "ic-16"), el("span", { text: item.location })])
          : null,
      ]),
    ]);

    const head = el("div", { className: "card-head" }, [title, ratingChip(item)]);
    const children = [head];

    const cuisines = item.cuisines || [];
    if (cuisines.length) {
      children.push(
        el(
          "div",
          { className: "cuisine-row" },
          cuisines.map((name) => el("span", { className: "chip-cuisine", text: name }))
        )
      );
    }

    const costRow = el("div", { className: "cost-row" });
    costRow.appendChild(
      el("span", { className: "cost-text" }, [
        icon("indian-rupee", "ic-16"),
        el("span", {
          text:
            item.cost_for_two !== null && item.cost_for_two !== undefined
              ? "₹" + item.cost_for_two.toLocaleString() + " for two"
              : "Cost not listed",
        }),
      ])
    );
    if (item.budget_band) {
      costRow.appendChild(
        el("span", {
          className: "chip-budget chip-budget-" + item.budget_band,
          text: item.budget_band,
        })
      );
    }
    children.push(costRow);
    children.push(el("p", { className: "explanation", text: item.explanation }));

    if (item.address) {
      const body = el("p", { className: "address-body", text: item.address });
      body.hidden = true;
      const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      icon.setAttribute("viewBox", "0 0 24 24");
      icon.setAttribute("width", "18");
      icon.setAttribute("height", "18");
      icon.setAttribute("aria-hidden", "true");
      const chevron = document.createElementNS("http://www.w3.org/2000/svg", "path");
      chevron.setAttribute("fill", "currentColor");
      chevron.setAttribute("d", "M7.41 8.59L12 13.17l4.59-4.58L18 10l-6 6-6-6z");
      icon.appendChild(chevron);
      const toggle = el(
        "button",
        {
          className: "address-toggle",
          attrs: { type: "button", "aria-expanded": "false" },
        },
        [el("span", { text: "Address" }), icon]
      );
      toggle.addEventListener("click", () => {
        const expanded = toggle.getAttribute("aria-expanded") === "true";
        toggle.setAttribute("aria-expanded", String(!expanded));
        body.hidden = expanded;
      });
      children.push(el("div", { className: "address" }, [toggle, body]));
    }

    return el("li", { className: "card" }, children);
  }

  function clearExtraFilters() {
    $("max_cost").value = String(BUDGET_MAX);
    syncBudgetLabel();
    $("min_rating").value = "0";
    syncRatingLabel();
    form.requestSubmit();
  }

  notes.addEventListener("input", () => {
    updateCounter();
    clearFormError();
  });
  $("cuisine").addEventListener("input", () => {
    syncCuisineChips();
    clearFormError();
    openCuisineMenu(false);
  });
  $("cuisine").addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (!cuisineMenuOpen()) openCuisineMenu(true);
      else highlightCuisine(Math.min(cuisineActiveIndex + 1, visibleCuisineButtons().length - 1));
    } else if (event.key === "ArrowUp" && cuisineMenuOpen()) {
      event.preventDefault();
      highlightCuisine(Math.max(cuisineActiveIndex - 1, 0));
    } else if (event.key === "Enter" && cuisineMenuOpen() && cuisineActiveIndex >= 0) {
      const active = visibleCuisineButtons()[cuisineActiveIndex];
      if (active) {
        event.preventDefault();
        chooseCuisine(active.textContent);
      }
    } else if (event.key === "Escape" && cuisineMenuOpen()) {
      event.preventDefault();
      closeCuisineMenu();
    }
  });
  $("cuisine-toggle").addEventListener("click", () => {
    if (cuisineMenuOpen()) closeCuisineMenu();
    else {
      closeLocationMenu();
      $("cuisine").focus();
      openCuisineMenu(true);
    }
  });
  $("location-trigger").addEventListener("click", () => {
    if (locationMenuOpen()) closeLocationMenu();
    else openLocationMenu();
  });
  $("location-trigger").addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      if (!locationMenuOpen()) openLocationMenu();
      $("location-search").focus();
    } else if (event.key === "Escape" && locationMenuOpen()) {
      event.preventDefault();
      closeLocationMenu();
    }
  });
  $("location-search").addEventListener("input", () => {
    renderLocationMenu($("location-search").value);
  });
  $("location-search").addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      highlightLocation(Math.min(locationActiveIndex + 1, visibleLocationButtons().length - 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      highlightLocation(Math.max(locationActiveIndex - 1, 0));
    } else if (event.key === "Enter" && locationActiveIndex >= 0) {
      const active = visibleLocationButtons()[locationActiveIndex];
      if (active) {
        event.preventDefault();
        chooseLocation(active.dataset.value || "");
      }
    } else if (event.key === "Escape") {
      event.preventDefault();
      closeLocationMenu();
      $("location-trigger").focus();
    }
  });
  document.addEventListener("click", (event) => {
    if (!event.target.closest(".cuisine-combo")) closeCuisineMenu();
    if (!event.target.closest(".location-combo")) closeLocationMenu();
  });
  $("max_cost").addEventListener("input", () => {
    syncBudgetLabel();
    clearFormError();
  });
  $("min_rating").addEventListener("input", () => {
    syncRatingLabel();
    clearFormError();
  });
  form.addEventListener("change", clearFormError);
  form.addEventListener("submit", onSubmit);
  $("clear-filters").addEventListener("click", clearExtraFilters);

  updateCounter();
  syncBudgetLabel();
  syncRatingLabel();
  loadMeta();
})();
