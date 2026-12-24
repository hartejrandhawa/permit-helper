"use strict";

// permit-helper page. Plain JavaScript, no framework.
// Every piece of text from the server (quotes, PDF text, file names) is inserted
// with textContent, never innerHTML, so none of it can turn into markup.

const state = {
  vocab: null,
  job: null, // {city, job_type, fields}: what the server knows so far
  intake: null, // what Claude understood from the description, if it was used
};

const VERDICTS = {
  permit_required: "Permit required",
  permit_not_required: "No permit required",
  unclear: "Unclear: confirm with the city",
  needs_more_info: "We need a few more details",
};
const RESULTS = {
  found: "Found",
  partly_found: "Partly found",
  not_found: "Not found",
  check_manually: "Check yourself",
};
const STATUSES = { required: "Required", may_be_required: "May be required" };

// ------------------------------------------------------------------ helpers

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === undefined || child === null || child === false) continue;
    node.append(child instanceof Node ? child : String(child));
  }
  return node;
}

// node.append() turns an array into the text "[object …]", so always flatten.
function add(node, ...children) {
  node.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
}

const $ = (id) => document.getElementById(id);

function show(node, visible) {
  node.hidden = !visible;
}

function setError(id, message) {
  const node = $(id);
  node.textContent = message || "";
  show(node, Boolean(message));
}

function humanize(value) {
  const text = String(value)
    .replace(/_m2$/, " (m²)")
    .replace(/_m$/, " (m)")
    .replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function displayValue(value) {
  if (Array.isArray(value)) return value.map(humanize).join(", ");
  if (value === true) return "yes";
  if (value === false) return "no";
  if (typeof value === "string") return humanize(value);
  return String(value);
}

function optionLabel(options, value) {
  const match = options.find((option) => option.value === value);
  return match ? match.label : humanize(value);
}

async function api(path, options) {
  const response = await fetch(path, options);
  let data = null;
  try {
    data = await response.json();
  } catch {
    // not JSON: fall through to the generic message
  }
  if (!response.ok) {
    const detail = data && data.detail;
    if (typeof detail === "string") throw new Error(detail);
    if (Array.isArray(detail))
      throw new Error(detail.map((d) => d.msg).join("; "));
    throw new Error(`Request failed (${response.status})`);
  }
  return data;
}

function postJSON(path, body) {
  return api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

async function busy(button, text, work) {
  const original = button.textContent;
  button.disabled = true;
  button.textContent = text;
  try {
    await work();
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

function jobState(job) {
  const fields = {};
  for (const [name, value] of Object.entries(job.fields || {})) {
    if (value !== null && value !== undefined) fields[name] = value;
  }
  return { city: job.city, job_type: job.job_type, fields };
}

// ------------------------------------------------------------------ result

function renderVerdict(decision, intake) {
  const box = $("verdict");
  box.replaceChildren();
  if (!decision) {
    box.className = "verdict cannot_assess";
    add(box,
      el("p", { class: "title" }, "Can't assess this job"),
      el("p", {}, intake.cannot_assess),
    );
    return;
  }
  box.className = `verdict ${decision.verdict}`;
  add(box, el("p", { class: "title" }, VERDICTS[decision.verdict]));

  const where = [];
  if (decision.city) where.push(optionLabel(state.vocab.cities, decision.city));
  if (decision.job_type)
    where.push(optionLabel(state.vocab.job_types, decision.job_type));
  if (decision.rule_id) {
    const verb =
      decision.verdict === "needs_more_info" ? "Waiting on" : "Decided by";
    where.push(
      `${verb} rule ${decision.rule_id} (${decision.rule_level} rule)`,
    );
  }
  if (where.length) add(box, el("p", { class: "meta" }, where.join(" · ")));

  if (decision.unclear_reason) add(box, el("p", {}, decision.unclear_reason));
  if (decision.conflict_note)
    add(box,
      el("p", {}, `Stricter reading applied: ${decision.conflict_note}`),
    );
  if (decision.note) add(box, el("p", {}, decision.note));
}

function renderUnderstood(intake) {
  const box = $("understood");
  box.replaceChildren();
  if (!intake) return;
  if (intake.facts.length) {
    add(box,
      el("h3", {}, "What we understood from your description"),
      el(
        "ul",
        { class: "plain" },
        intake.facts.map((fact) =>
          el(
            "li",
            {},
            el("strong", {}, humanize(fact.field)),
            `: ${displayValue(fact.value)}`,
            fact.stated_as ? ` (you said ${fact.stated_as})` : "",
            el(
              "div",
              { class: "small" },
              "Your words: ",
              el("q", {}, fact.evidence),
            ),
          ),
        ),
      ),
    );
  }
  if (intake.rejected.length) {
    add(box,
      el("h3", {}, "Not used (we'll ask if it matters)"),
      el(
        "ul",
        { class: "plain" },
        intake.rejected.map((r) =>
          el(
            "li",
            {},
            el("strong", {}, humanize(r.field)),
            `: ${r.reason}`,
            r.evidence
              ? el("div", { class: "small" }, el("q", {}, r.evidence))
              : null,
          ),
        ),
      ),
    );
  }
  for (const other of intake.other_jobs) {
    add(box,
      el(
        "p",
        { class: "small" },
        `Also mentioned, check it separately: ${other}`,
      ),
    );
  }
}

function questionControl(question) {
  const name = question.field;
  const wrap = el("div", { class: "question", "data-field": name });
  const id = `q-${name}`;
  add(wrap, el("label", { for: id }, question.question));
  const controls = el("div", { class: "controls" });
  add(wrap, controls);

  if (name === "city" || name === "job_type") {
    const options =
      name === "city" ? state.vocab.cities : state.vocab.job_types;
    wrap.dataset.kind = "choice";
    add(controls,
      el(
        "select",
        { id, name },
        el("option", { value: "" }, "Choose…"),
        options.map((o) => el("option", { value: o.value }, o.label)),
      ),
    );
    return wrap;
  }

  const info = state.vocab.fields[name];
  wrap.dataset.kind = info.kind;
  if (info.kind === "yes_no") {
    add(controls,
      el(
        "label",
        {},
        el("input", { type: "radio", name, value: "true", id }),
        "Yes",
      ),
      el(
        "label",
        {},
        el("input", { type: "radio", name, value: "false" }),
        "No",
      ),
    );
  } else if (info.kind === "length" || info.kind === "area") {
    add(controls,
      el("input", {
        type: "number",
        id,
        name,
        min: "0",
        step: "any",
        inputmode: "decimal",
      }),
      el(
        "select",
        { name: `${name}-unit`, "aria-label": "unit" },
        info.units.map((unit) =>
          el("option", { value: unit }, unit.replace("2", "²")),
        ),
      ),
    );
  } else if (info.kind === "count") {
    add(controls,
      el("input", { type: "number", id, name, min: "1", step: "1" }),
    );
  } else if (info.kind === "choice") {
    add(controls,
      el(
        "select",
        { id, name },
        el("option", { value: "" }, "Choose…"),
        info.options.map((o) => el("option", { value: o.value }, o.label)),
      ),
    );
  } else if (info.kind === "multi") {
    add(controls,
      info.options.map((o) =>
        el(
          "label",
          {},
          el("input", { type: "checkbox", name, value: o.value }),
          o.label,
        ),
      ),
    );
  }
  return wrap;
}

function readAnswer(wrap) {
  const field = wrap.dataset.field;
  const kind = wrap.dataset.kind;
  if (kind === "yes_no") {
    const checked = wrap.querySelector("input:checked");
    return checked ? { field, value: checked.value === "true" } : null;
  }
  if (kind === "length" || kind === "area") {
    const raw = wrap.querySelector('input[type="number"]').value;
    if (raw === "") return null;
    return {
      field,
      value: Number(raw),
      unit: wrap.querySelector("select").value,
    };
  }
  if (kind === "count") {
    const raw = wrap.querySelector("input").value;
    return raw === "" ? null : { field, value: Number(raw) };
  }
  if (kind === "choice") {
    const value = wrap.querySelector("select").value;
    return value ? { field, value } : null;
  }
  if (kind === "multi") {
    const values = [...wrap.querySelectorAll("input:checked")].map(
      (input) => input.value,
    );
    return values.length ? { field, value: values } : null;
  }
  return null;
}

function renderQuestions(decision) {
  const form = $("questions");
  const list = $("question-list");
  list.replaceChildren();
  setError("questions-error", "");
  const questions = decision ? decision.questions : [];
  add(list, questions.map(questionControl));
  show(form, questions.length > 0);
}

function renderChecklist(decision) {
  const box = $("checklist");
  box.replaceChildren();
  if (!decision || !decision.checklist.length) return;
  add(box,
    el("h3", {}, "Application checklist"),
    el(
      "ul",
      { class: "plain" },
      decision.checklist.map((entry) =>
        el(
          "li",
          {},
          el("span", { class: `chip ${entry.status}` }, STATUSES[entry.status]),
          entry.item,
          entry.note ? el("div", { class: "small" }, entry.note) : null,
          entry.depends_on.length
            ? el(
                "div",
                { class: "small" },
                `Depends on: ${entry.depends_on.map(humanize).join(", ")}`,
              )
            : null,
          sourceNote(entry.citations),
        ),
      ),
    ),
  );
}

function sourceLink(citation) {
  const text = `${citation.publisher}: ${citation.title}`;
  // Only official https links are ever stored (the rules loader enforces it).
  if (!/^https:\/\//.test(citation.url)) return text;
  return el(
    "a",
    { href: citation.url, target: "_blank", rel: "noopener noreferrer" },
    text,
  );
}

// "Source: <page> · checked <date>", naming each page once.
function sourceNote(citations) {
  const pages = [...new Map(citations.map((c) => [c.url, c])).values()];
  return el(
    "div",
    { class: "small" },
    pages.length > 1 ? "Sources: " : "Source: ",
    pages.flatMap((c, i) => [
      i ? "; " : null,
      sourceLink(c),
      ` · checked ${c.last_checked}`,
    ]),
  );
}

function renderSources(decision) {
  const box = $("sources");
  box.replaceChildren();
  if (!decision || !decision.citations.length) return;
  add(box,
    el("h3", {}, "Sources for this answer"),
    el(
      "ul",
      { class: "plain" },
      decision.citations.map((c) =>
        el(
          "li",
          {},
          el("q", {}, c.quote),
          el(
            "div",
            { class: "small" },
            sourceLink(c),
            ` · checked ${c.last_checked}`,
          ),
        ),
      ),
    ),
  );
}

function renderNotes(decision) {
  const box = $("notes");
  box.replaceChildren();
  if (!decision) return;
  if (decision.city_notes.length) {
    add(box,
      el("h3", {}, "Good to know"),
      el(
        "ul",
        { class: "plain" },
        decision.city_notes.map((n) =>
          el("li", {}, n.text, sourceNote(n.citations)),
        ),
      ),
    );
  }
  add(box, el("p", { class: "small" }, decision.disclaimer));
}

function render(decision) {
  renderVerdict(decision, state.intake);
  renderUnderstood(state.intake);
  renderQuestions(decision);
  renderChecklist(decision);
  renderSources(decision);
  renderNotes(decision);
  show($("result"), true);
  const hasChecklist = Boolean(decision && decision.checklist.length);
  show($("package"), hasChecklist);
  $("package-result").replaceChildren();
  setError("package-error", "");
}

// ------------------------------------------------------------------ package

function renderPackage(data) {
  const box = $("package-result");
  box.replaceChildren();
  const report = data.report;
  add(box,
    el("h3", {}, "Files"),
    el(
      "ul",
      { class: "plain" },
      report.files.map((f) =>
        el(
          "li",
          {},
          el("strong", {}, f.name),
          f.problem ? ` — not checked: ${f.problem}` : ` — ${f.pages} page(s)`,
          f.warnings.map((w) => el("div", { class: "small" }, `Warning: ${w}`)),
        ),
      ),
    ),
  );
  if (report.message) {
    add(box, el("p", {}, report.message));
    return;
  }
  add(box,
    el("h3", {}, "Checklist items"),
    el(
      "ul",
      { class: "plain" },
      report.items.map((item) =>
        el(
          "li",
          {},
          el("span", { class: `chip ${item.result}` }, RESULTS[item.result]),
          item.item,
          el(
            "span",
            { class: "small" },
            ` (${STATUSES[item.status].toLowerCase()})`,
          ),
          item.found.flatMap((kind) =>
            kind.evidence.map((ev) =>
              el(
                "div",
                { class: "small" },
                `${kind.label}: ${ev.file}, ${ev.page === null ? "file name" : `page ${ev.page}`}: `,
                el("q", {}, ev.text),
              ),
            ),
          ),
          item.missing.length && item.found.length
            ? el(
                "div",
                { class: "small" },
                `Not found: ${item.missing.join(", ")}`,
              )
            : null,
        ),
      ),
    ),
  );
  const missing = data.missing_required.length;
  add(box,
    el(
      "p",
      {},
      el(
        "strong",
        {},
        missing
          ? `${missing} required item(s) not found.`
          : "Every required item that can be checked from the PDFs was found.",
      ),
    ),
    el(
      "p",
      { class: "small" },
      "This checks that documents appear to be present, not that they are complete or correct. Confirm with the city before submitting.",
    ),
  );
}

// ------------------------------------------------------------------ events

async function onDescribe(event) {
  event.preventDefault();
  setError("describe-error", "");
  const button = event.submitter || event.target.querySelector("button");
  await busy(button, "Checking…", async () => {
    try {
      const data = await postJSON("/api/assess", {
        description: $("description").value,
      });
      state.intake = data.intake;
      state.job = jobState(data.intake.job);
      render(data.decision);
    } catch (error) {
      setError("describe-error", error.message);
    }
  });
}

async function onManual(event) {
  event.preventDefault();
  setError("describe-error", "");
  try {
    const data = await postJSON("/api/decide", {
      city: $("manual-city").value,
      job_type: $("manual-job").value,
    });
    state.intake = null;
    state.job = jobState(data.job);
    render(data.decision);
  } catch (error) {
    setError("describe-error", error.message);
  }
}

async function onAnswers(event) {
  event.preventDefault();
  setError("questions-error", "");
  const answers = [...$("question-list").children]
    .map(readAnswer)
    .filter(Boolean);
  if (!answers.length) {
    setError("questions-error", "Answer at least one question.");
    return;
  }
  const button = event.submitter || event.target.querySelector("button");
  await busy(button, "Updating…", async () => {
    try {
      const data = await postJSON("/api/decide", { ...state.job, answers });
      state.job = jobState(data.job);
      render(data.decision);
    } catch (error) {
      setError("questions-error", error.message);
    }
  });
}

async function onPackage(event) {
  event.preventDefault();
  setError("package-error", "");
  const files = $("files").files;
  if (!files.length) {
    setError("package-error", "Choose at least one PDF.");
    return;
  }
  const form = new FormData();
  form.append("job", JSON.stringify(state.job));
  for (const file of files) form.append("files", file);
  const button = event.submitter || event.target.querySelector("button");
  await busy(button, "Checking…", async () => {
    try {
      renderPackage(await api("/api/package", { method: "POST", body: form }));
    } catch (error) {
      setError("package-error", error.message);
    }
  });
}

async function init() {
  try {
    state.vocab = await api("/api/vocabulary");
  } catch (error) {
    setError("describe-error", `Couldn't load the app: ${error.message}`);
    return;
  }
  add($("manual-city"),
    state.vocab.cities.map((c) => el("option", { value: c.value }, c.label)),
  );
  add($("manual-job"),
    state.vocab.job_types.map((j) => el("option", { value: j.value }, j.label)),
  );
  $("describe-form").addEventListener("submit", onDescribe);
  $("manual-form").addEventListener("submit", onManual);
  $("questions").addEventListener("submit", onAnswers);
  $("package-form").addEventListener("submit", onPackage);
}

init();
