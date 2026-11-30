// File Config: measurement recipes (patient measurement profiles), stored on the device.
import { $, api, bmi, bus, confirmDialog, esc, fmtDateTime, fmtDuration, fmtNum, modal, toast } from "../core.js";
import { icon } from "../icons.js";

let root, app, recipes = [], query = "";

export function init(el, application) {
  root = el; app = application;
  root.innerHTML = `
  <div class="toolbar">
    <div class="search" style="width:min(360px,100%)">${icon("search")}<input class="input" id="cfg-search" placeholder="Search recipes or patients" autocomplete="off"></div>
    <span class="spacer"></span>
    <button class="btn btn-primary" id="cfg-new">${icon("plus")}New recipe</button>
  </div>
  <div id="cfg-list"></div>`;
  $("#cfg-new", root).onclick = () => edit(null);
  $("#cfg-search", root).addEventListener("input", e => { query = e.target.value.trim().toLowerCase(); render(); });
}

export function show() { load(); }

async function load() {
  try { recipes = await api("/api/recipes"); } catch (e) { return; }
  render();
}

function render() {
  const list = $("#cfg-list", root);
  const shown = recipes.filter(r => !query || `${r.name} ${r.patient_name} ${r.description}`.toLowerCase().includes(query));
  if (!recipes.length) {
    list.innerHTML = `<div class="card empty">${icon("config")}<b>No recipes yet</b><span>A recipe holds the patient details and how long to record.<br>Create one to start measuring from the Overview page.</span>
      <button class="btn btn-primary" data-new>${icon("plus")}Create the first recipe</button></div>`;
    list.querySelector("[data-new]").onclick = () => edit(null);
    return;
  }
  if (!shown.length) { list.innerHTML = `<div class="card empty">${icon("search")}<b>No matching recipes</b></div>`; return; }
  list.innerHTML = `<div class="recipes">${shown.map(r => {
    const b = bmi(r.weight_kg, r.height_cm);
    return `<article class="card recipe" data-id="${r.id}">
      <div class="recipe-top"><div style="min-width:0"><h3>${esc(r.name)}</h3>
        <div class="patient">${icon("user")}${r.patient_name ? esc(r.patient_name) : '<span class="faint">No patient name</span>'}</div></div>
        <span class="badge info">${fmtDuration(r.duration_s)}</span></div>
      <div class="recipe-stats">
        <div><small>Weight</small><b>${r.weight_kg ? fmtNum(r.weight_kg, 1) + " kg" : "–"}</b></div>
        <div><small>Height</small><b>${r.height_cm ? fmtNum(r.height_cm, 0) + " cm" : "–"}</b></div>
        <div><small>BMI</small><b>${b ? b.toFixed(1) : "–"}</b></div>
      </div>
      <p class="desc">${r.description ? esc(r.description) : '<span class="faint">No description</span>'}</p>
      <div class="recipe-meta">Updated ${esc(fmtDateTime(r.updated_at))}${r.updated_by ? " by " + esc(r.updated_by) : ""}</div>
      <div class="recipe-actions">
        <button class="btn btn-sm" data-a="edit">${icon("edit")}Edit</button>
        <button class="btn btn-sm" data-a="dup">${icon("copy")}Duplicate</button>
        <button class="btn btn-sm btn-danger" data-a="del" aria-label="Delete ${esc(r.name)}">${icon("trash")}</button>
      </div></article>`;
  }).join("")}</div>`;
  list.querySelectorAll(".recipe").forEach(card => {
    const r = recipes.find(x => x.id === +card.dataset.id);
    card.querySelector('[data-a="edit"]').onclick = () => edit(r);
    card.querySelector('[data-a="dup"]').onclick = () => duplicate(r);
    card.querySelector('[data-a="del"]').onclick = () => remove(r);
  });
}

function changed() { bus.emit("recipes:changed"); load(); }

async function duplicate(r) {
  try {
    const copy = await api(`/api/recipes/${r.id}/duplicate`, { method: "POST" });
    toast("ok", "Recipe duplicated", `Created “${copy.name}”.`);
    changed();
  } catch (e) { toast("bad", "Could not duplicate", e.message); }
}

async function remove(r) {
  if (!await confirmDialog("Delete recipe?", `Delete <b>${esc(r.name)}</b>? Recordings already made with it are not affected.`, { confirm: "Delete", danger: true })) return;
  try {
    await api(`/api/recipes/${r.id}`, { method: "DELETE" });
    toast("ok", "Recipe deleted");
    changed();
  } catch (e) { toast("bad", "Could not delete", e.message); }
}

function edit(r) {
  const minS = app.info.min_duration_s, maxS = app.info.max_duration_s;
  const d = r ? r.duration_s : 300;
  modal({
    title: r ? "Edit recipe" : "New recipe",
    subtitle: "Patient details are stored with every recording made from this recipe.",
    body: `
      <label class="field"><span>Recipe name *</span><input name="name" maxlength="60" autocomplete="off" placeholder="e.g. Resting 5 min"></label>
      <label class="field"><span>Patient name / ID</span><input name="patient_name" maxlength="100" autocomplete="off"></label>
      <div class="row">
        <label class="field"><span>Weight (kg)</span><input name="weight_kg" type="number" inputmode="decimal" min="0.5" max="400" step="0.1"></label>
        <label class="field"><span>Height (cm)</span><input name="height_cm" type="number" inputmode="decimal" min="20" max="280" step="0.1"></label>
      </div>
      <div class="bmi" data-bmi></div>
      <div class="field"><span>Measurement duration *</span>
        <div class="duration-inputs">
          <label><input name="min" type="number" inputmode="numeric" min="0" max="${Math.floor(maxS / 60)}" step="1" aria-label="Minutes"><em>min</em></label>
          <label><input name="sec" type="number" inputmode="numeric" min="0" max="59" step="1" aria-label="Seconds"><em>sec</em></label>
        </div><small>Between ${fmtDuration(minS)} and ${fmtDuration(maxS)}.</small></div>
      <label class="field"><span>Description / notes</span><textarea name="description" maxlength="1000"></textarea></label>`,
    buttons: [{ label: "Cancel" }, { label: r ? "Save changes" : "Create recipe", kind: "btn-primary", submit: true }],
    onOpen: f => {
      f.name.value = r?.name || "";
      f.patient_name.value = r?.patient_name || "";
      f.weight_kg.value = r?.weight_kg ?? "";
      f.height_cm.value = r?.height_cm ?? "";
      f.min.value = Math.floor(d / 60);
      f.sec.value = d % 60;
      f.description.value = r?.description || "";
      const updateBmi = () => {
        const b = bmi(+f.weight_kg.value, +f.height_cm.value);
        f.querySelector("[data-bmi]").textContent = b ? `BMI ${b.toFixed(1)}` : "";
      };
      f.weight_kg.oninput = f.height_cm.oninput = updateBmi;
      updateBmi();
    },
    onSubmit: async f => {
      f.querySelectorAll("[aria-invalid]").forEach(i => i.removeAttribute("aria-invalid"));
      const bad = (input, message) => { input.setAttribute("aria-invalid", "true"); input.focus(); throw new Error(message); };
      if (!f.name.value.trim()) bad(f.name, "Enter a recipe name.");
      const num = input => input.value === "" ? null : Number(input.value);
      const weight = num(f.weight_kg), height = num(f.height_cm);
      if (weight != null && !(weight >= 0.5 && weight <= 400)) bad(f.weight_kg, "Weight must be between 0.5 and 400 kg.");
      if (height != null && !(height >= 20 && height <= 280)) bad(f.height_cm, "Height must be between 20 and 280 cm.");
      const duration = (Number(f.min.value) || 0) * 60 + (Number(f.sec.value) || 0);
      if (!Number.isInteger(duration) || duration < minS || duration > maxS) bad(f.min, `Duration must be between ${fmtDuration(minS)} and ${fmtDuration(maxS)}.`);
      const body = { name: f.name.value.trim(), patient_name: f.patient_name.value.trim(), weight_kg: weight, height_cm: height,
                     duration_s: duration, description: f.description.value.trim() };
      const saved = await api(r ? `/api/recipes/${r.id}` : "/api/recipes", { method: r ? "PUT" : "POST", body });
      toast("ok", r ? "Recipe saved" : "Recipe created", saved.name);
      changed();
    },
  });
}
