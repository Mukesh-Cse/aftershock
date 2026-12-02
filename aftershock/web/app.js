"use strict";

const el = (id) => document.getElementById(id);
const make = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};
const scenarios = {
  counterfactual: { title: "Disputed evidence", intro: "Check which work can continue while two records disagree about the last award." },
  cascade: { title: "Score cascade", intro: "Trace a wrong score through four workers, then repair the affected application." },
  conflict: { title: "Conflicting correction", intro: "Change a reviewed field after rehearsal and verify the old approval cannot overwrite it." },
  denied: { title: "Unauthorized write", intro: "Ask a document worker to reserve funds and observe the gateway block the request." },
  shared: { title: "Shared funding pool", intro: "Trace how a wrong reservation consumes the last North units and repair the second applicant’s missed award." },
  gate: { title: "Dispatch verification", intro: "Hold a queued offer while source evidence is missing or ambiguous, then retry with verified evidence." },
  delivered: { title: "Delivered offer", intro: "Import a fictional past delivery, repair local records, and document the corrective notice." },
};
const tools = [
  { kind: "extract", name: "Document", field: "score" },
  { kind: "eligibility", name: "Eligibility", field: "eligible" },
  { kind: "allocate", name: "Scholarship", field: "reservation" },
  { kind: "message", name: "Messaging", field: "message" },
];
const labels = {
  session_started: "Sandbox seeded", extract: "Document extracted", eligibility: "Eligibility evaluated",
  allocate: "Reservation evaluated", message: "Outbox updated", mismatch_detected: "Source mismatch detected",
  contained: "Workflow contained", late_write_rejected: "Late write rejected", stale_write_rejected: "Stale write rejected",
  contact_saved: "Contact update saved", human_correction: "Verified correction recorded", write_denied: "Permission denied",
  rehearsed: "Plan rehearsed", stale_plan_rejected: "Stale plan rejected", repair_applied: "Repair committed", dispatch_reviewed: "Dispatch review recorded",
  dispatch_held: "Dispatch held for review", dispatch_delivered: "Simulated offer delivered", evidence_updated: "Source evidence updated",
  legacy_delivery: "Historical delivery imported", follow_up_resolved: "Corrective notice recorded",
  dispute_opened: "Conflicting evidence recorded", dispute_revision: "Evidence packet changed", dispute_source_selected: "Authoritative source verified",
  dispute_checked: "Independent check completed", dispute_stale: "Checked plan rejected as stale", dispute_prefix_applied: "Stable local action committed",
  dispute_repaired: "Definitive repair committed",
};
const fields = { score: "Recorded score", eligible: "Eligibility", reservation: "Reservation", message: "Offer outbox", available: "Available funds", dispatch_reviewed: "Dispatch reviewed" };
const success = {
  reset: "A fresh run is ready.", cascade: "Injected score recorded. Four worker actions committed.",
  contain: "A-104 paused. The in-flight write was rejected.", independent: "The independent applicant completed in the South pool.",
  contact: "The legitimate contact change was saved.", correction: "Verified human correction saved after rehearsal.",
  denied: "Tool permission denied. No business state changed.", preview: "Rehearsal passed. Live state is unchanged.",
  apply: "Repair committed. The audit receipt is ready.",
  shared_setup: "Shared North pool and separate South pool are ready.", candidate: "B-207 completed its worker workflow.",
  evidence: "Source evidence updated.", legacy_delivery: "Fictional past delivery imported.",
  contain_delivered: "The delivered-offer incident was contained.", resolve: "Corrective notice recorded and follow-up closed.",
  dispute_setup: "Disputed-evidence scenario ready.", dispute_begin: "The North pool is fenced pending review.",
};

let state;
let scenario = "cascade";
let selectedTool = "extract";
let busy = false;
let actionSequence = 0;

const seen = (kind) => state.events.some((event) => event.kind === kind);
const command = (text, name, done = false, args = {}) => ({ text, name, done, args });

function display(value, field) {
  if (value === null || value === undefined) return "Pending";
  if (field === "eligible") return value ? "Eligible" : "Ineligible";
  if (field === "reservation" || field === "available") return value.toLocaleString("en-US") + " units";
  if (field === "message") return { none: "No offer", queued: "Offer queued", cancelled: "Cancelled", delivered: "Delivered" }[value] || value;
  return String(value);
}

function renderTrace(affectedCase) {
  const incident = state.incident;
  const affected = new Set(incident?.affected || []);
  const matches = tools.map((tool) => state.events.find((event) => event.scope === "A-104" && event.kind === tool.kind));
  el("trace").replaceChildren(...tools.map((tool, index) => {
    const event = matches[index];
    const next = matches[index + 1];
    const output = event?.changes.find((change) => change.scope === event.scope && change.field === tool.field);
    const linked = next && event && state.edges.some((edge) => edge.producer === event.id && edge.consumer === next.id);
    const flag = incident?.status === "open" && affected.has(event?.id);
    const suspicious = !incident && index === 0 && event && affectedCase.score !== affectedCase.verified;
    const selected = selectedTool === tool.kind;
    const node = make("button", ["node", linked && "linked", selected && "selected", (flag || suspicious) && "affected"].filter(Boolean).join(" "));
    node.type = "button";
    node.setAttribute("aria-pressed", String(selected));
    node.append(make("span", "eyebrow", tool.name), make("span", "node-value", output ? display(output.after, tool.field) : event ? "No change" : "Pending"),
      make("span", "node-state", suspicious ? "Injected value" : flag ? "In repair scope" : event ? `Event #${event.id}` : "Awaiting worker"));
    node.onclick = () => { selectedTool = tool.kind; renderTrace(affectedCase); el("trace").children[index].focus(); };
    return node;
  }));
  const index = tools.findIndex((tool) => tool.kind === selectedTool);
  const selected = matches[index];
  const reads = state.edges.filter((edge) => edge.consumer === selected?.id);
  const dependencyText = reads.map((edge) => `${fields[edge.field] || edge.field} v${edge.version} from #${edge.producer}`).join(" · ");
  const detail = el("trace-detail");
  detail.replaceChildren(make("strong", null, tools[index].name + " worker · "), document.createTextNode(
    selected ? dependencyText || "Source operation. No upstream committed worker read." : "No action committed for this case yet."
  ));
}

function renderJournal() {
  el("event-count").textContent = `${state.events.length} ${state.events.length === 1 ? "event" : "events"}`;
  el("events").replaceChildren(...state.events.slice().reverse().map((event) => {
    const row = make("li");
    const description = make("div");
    const title = make("div", "event-title");
    title.append(make("strong", null, labels[event.kind] || event.kind), make("small", null, `${event.scope} · ${event.actor}`));
    description.append(title, make("p", "event-detail", event.detail));
    row.append(make("span", "event-id", `#${event.id}`), description);
    return row;
  }));
}

function flowSteps(a, b) {
  if (scenario === "counterfactual") {
    if (state.mode !== "counterfactual") return [command("Set up disputed evidence", "dispute_setup")];
    const evidence = state.dispute;
    const plan = evidence?.latest;
    const repaired = state.incident?.status === "resolved";
    const canUsePrefix = plan?.status === "ready" && plan?.envelope.kind === "prefix";
    const committed = a.score_range_validated !== null;
    const waiting = committed && !evidence?.selected;
    const review = plan?.status === "review" && !evidence?.coverage;
    const steps = [command("Reserve the last units for A-104", "cascade", a.step === 4),
      command("Run the second applicant", "candidate", b.step === 4),
      command("Open the evidence dispute", "dispute_begin", !!evidence),
      command("Complete independent C-318", "independent", state.cases["C-318"].step === 4)];
    if (review) steps.push(command("Restore evidence coverage", "dispute_evidence", false, {change: "complete"}));
    if (!canUsePrefix && !committed && !evidence?.selected && !review) steps.push(command("Analyze both possible scores", "dispute_analyze"));
    if (canUsePrefix && !evidence?.selected) steps.push(command("Approve checked local action", "dispute_approve"));
    if (waiting) steps.push(command("Choose a source above", null));
    if (evidence?.selected) {
      const ready = plan?.envelope.kind === "repair" && ["ready", "applied"].includes(plan.status);
      steps.push(command("Rehearse the definitive repair", "dispute_analyze", ready || repaired),
        command("Apply the definitive repair", "dispute_approve", repaired));
    }
    return steps;
  }
  if (scenario === "denied") return [command("Attempt unauthorized tool write", "denied", seen("write_denied"))];
  const applied = state.incident?.status === "resolved" || state.incident?.status === "follow_up";
  if (scenario === "shared") {
    if (state.mode !== "shared") return [command("Set up shared funding pool", "shared_setup")];
    return [command("Reserve the last units for A-104", "cascade", a.step === 4),
      command("Run the second applicant", "candidate", b.step === 4), command("Try dispatch and contain", "dispatch", !!state.incident),
      command("Complete independent C-318", "independent", state.cases["C-318"].step === 4),
      command("Rehearse the pool transfer", "preview", !!state.plan && state.plan.status !== "stale"),
      command("Apply verified repair", "apply", applied)];
  }
  if (scenario === "gate") {
    const caseId = "B-207";
    const changed = (value) => state.events.some((event) => event.scope === caseId && event.kind === "evidence_updated"
      && event.changes.some((change) => change.after === value));
    const held = (reason) => state.events.some((event) => event.scope === caseId && event.kind === "dispatch_held" && event.detail.includes(reason));
    return [command("Queue a verified offer", "candidate", b.step === 4),
      command("Simulate missing evidence", "evidence", changed(null), {case: caseId, evidence: "missing"}),
      command("Check dispatch with missing evidence", "dispatch", held("missing"), {case: caseId}),
      command("Simulate ambiguous evidence", "evidence", changed("ambiguous"), {case: caseId, evidence: "ambiguous"}),
      command("Check dispatch with ambiguous evidence", "dispatch", held("ambiguous"), {case: caseId}),
      command("Restore verified evidence", "evidence", changed(b.score), {case: caseId, evidence: "verified"}),
      command("Deliver the verified offer in the simulator", "dispatch", b.message === "delivered", {case: caseId})];
  }
  const start = [command("Run bad-score cascade", "cascade", a.step === 4), command("Contain affected case", "contain", !!state.incident)];
  if (scenario === "delivered") {
    return [start[0], command("Import a fictional past delivery", "legacy_delivery", seen("legacy_delivery")),
      command("Contain the delivered-offer incident", "contain_delivered", !!state.incident),
      command("Rehearse local repair", "preview", !!state.plan && state.plan.status !== "stale"), command("Apply verified repair", "apply", applied),
      command("Record corrective notice", "resolve", state.follow_ups.some((item) => item.status === "resolved"))];
  }
  if (scenario === "cascade") {
    start.push(command("Complete independent case", "independent", b.step === 4));
  }
  start.push(command("Rehearse the repair", "preview", !!state.plan));
  if (scenario === "cascade") start.push(command("Save contact update", "contact", seen("contact_saved")));
  if (scenario === "conflict") {
    start.push(command("Record newer correction", "correction", seen("human_correction")),
      command("Try the stale approval", "apply", seen("stale_plan_rejected")),
      command("Rehearse against current state", "preview", seen("stale_plan_rejected") && ["ready", "applied"].includes(state.plan?.status)));
  }
  if (scenario === "cascade" && state.plan?.status === "stale") {
    start.push(command("Refresh stale plan", "preview"));
  }
  start.push(command("Apply verified repair", "apply", applied));
  return start;
}

function renderControls(a, b) {
  const steps = flowSteps(a, b);
  const next = steps.findIndex((step) => !step.done);
  el("steps").replaceChildren(...steps.map((step, index) => {
    const li = make("li", step.done ? "done" : index === next ? "current" : "");
    if (index === next) li.setAttribute("aria-current", "step");
    li.append(make("span", "step-icon", step.done ? "✓" : String(index + 1)), make("span", null, step.text));
    return li;
  }));
  const primary = el("primary");
  const completed = next < 0;
  const primaryAction = completed ? null : steps[next];
  const incidentClosed = !!state.incident && state.incident.status !== "open";
  const requestedMode = getMode();
  const wrongMode = state.mode !== requestedMode && (requestedMode === "standard" || state.events.length > 1);
  const resetRequired = wrongMode || (scenario !== "denied" && scenario !== "gate" && incidentClosed && !completed && !(scenario === "delivered" && seen("legacy_delivery")));
  const download = completed && scenario !== "denied" && scenario !== "gate" && incidentClosed;
  primary.textContent = resetRequired ? "Reset for this scenario" : primaryAction?.text || (download ? "Download incident receipt" : "Scenario complete");
  primary.disabled = busy || (completed && !download && !resetRequired) || (primaryAction?.name === null && !resetRequired);
  primary.onclick = () => {
    if (resetRequired) return act("reset");
    if (primaryAction) return act(primaryAction.name, primaryAction.args);
    if (download) location.assign(scenario === "counterfactual" ? `./api/plans/${state.dispute.latest.id}/receipt` : "./api/receipt");
  };
  const auxiliary = el("auxiliary");
  auxiliary.replaceChildren();
  if (state.incident && !download) {
    const link = make("a", null, "Export incident receipt");
    link.href = "./api/receipt";
    auxiliary.append(link);
  }
  el("reset").disabled = busy;
}

function getMode() {
  return ["shared", "counterfactual"].includes(scenario) ? scenario : "standard";
}

function addDisputeCard(parent, title, detail) {
  const card = make("div", "dispute-card");
  card.append(make("strong", null, title), make("p", "muted", detail));
  parent.append(card);
}

function renderDispute(a) {
  const panel = el("dispute-panel");
  panel.hidden = scenario !== "counterfactual";
  if (panel.hidden) return;
  const evidence = state.dispute;
  const plan = evidence?.latest;
  const packet = plan?.envelope;
  const worlds = el("dispute-worlds");
  const effects = el("dispute-effects");
  const controls = el("dispute-actions");
  for (const target of [worlds, effects, controls]) target.replaceChildren();
  el("dispute-version").textContent = evidence ? `Evidence revision ${evidence.revision}` : "Awaiting dispute";
  if (!evidence) return;
  for (const world of packet?.worlds || []) {
    addDisputeCard(worlds, `If the score is ${world.score}`, `${world.recipient || "No applicant"} receives the award. Score range ${world.range_valid ? "passes" : "fails"}.`);
  }
  if (!packet?.worlds.length) {
    for (const item of evidence.assertions) addDisputeCard(worlds, sourceName(item.id), `Proposed score ${item.value}`);
  }
  const fenced = state.incident?.status === "open";
  const localAction = a.score_range_validated !== null ? `Committed · Score-range check ${a.score_range_validated ? "passed" : "failed"}.` :
    packet?.operations.some((op) => op.key === "A-104.score_range_validated") && plan.status === "ready" ? "Score-range check agrees across branches and is ready for approval." : "Awaiting a checked local action.";
  addDisputeCard(effects, "Can proceed", localAction);
  addDisputeCard(effects, "Held effects", fenced ? "Eligibility, award transfer, and dispatch remain fenced pending definitive approval." : "Definitive repair applied. The North pool is open.");
  addDisputeCard(effects, "Evidence needed", evidence.selected ? `Authoritative source: ${sourceName(evidence.selected)}.` : !evidence.coverage ? "Evidence coverage is unknown. Restore it before making a decision." : "Verify which office supplies the authoritative score.");
  const button = (label, name, args) => {
    const node = make("button", "subtle", label);
    node.type = "button";
    node.disabled = busy;
    node.onclick = () => act(name, args);
    controls.append(node);
  };
  if (fenced && !evidence.selected && evidence.coverage && (packet?.worlds.length || a.score_range_validated !== null)) {
    for (const item of evidence.assertions) button(`Verify ${sourceName(item.id)} · ${item.value}`, "dispute_source", {source: item.id});
  }
  if (fenced && !evidence.selected && plan?.status === "ready") {
    button("Revise evidence before approval", "dispute_evidence", {change: "recheck"});
    if (evidence.coverage) button("Mark coverage unknown", "dispute_evidence", {change: "unavailable"});
  }
  if (plan) {
    const link = make("a", null, "Download checked receipt");
    link.href = `./api/plans/${plan.id}/receipt`;
    controls.append(link);
    {
      const prior = evidence.plans.find((item) => item.id !== plan.id && item.status === "applied");
      if (prior) {
        const priorLink = make("a", null, "Download earlier checked receipt");
        priorLink.href = `./api/plans/${prior.id}/receipt`;
        controls.append(priorLink);
      }
    }
    effects.append(make("p", "muted dispute-digest", `Checked plan digest ${plan.digest}`));
  }
}

function sourceName(source) {
  return { registrar: "Registrar", exam_office: "Exam office" }[source] || source;
}

function renderPlan() {
  const checked = scenario === "counterfactual" ? state.dispute?.latest : null;
  const plan = checked ? {status: checked.status, operations: checked.envelope.operations.map((op) => {
    const [scope, field] = op.key.split(".");
    return {...op, scope, field};
  }), checks: {}, follow_up: []} : state.plan;
  el("plan-state").className = plan?.status === "stale" ? "chip warning" : "chip";
  el("plan-state").textContent = { ready: "Ready", stale: "Stale", applied: "Applied", review: "Held" }[plan?.status] || "No plan";
  const target = el("plan");
  target.replaceChildren();
  if (!plan) {
    target.append(make("p", "muted", "Contain the incident to preview exact changes."));
    return;
  }
  const operations = make("ul", "operations");
  for (const operation of plan.operations) {
    const item = make("li");
    const label = fields[operation.field] || (operation.field === "score_range_validated" ? "Score-range validation" : operation.field);
    const fieldLabel = getMode() !== "standard" ? `${operation.scope} · ${label}` : label;
    item.append(make("span", null, fieldLabel), make("span", null,
      `${display(operation.before, operation.field)} → ${display(operation.after, operation.field)}`));
    operations.append(item);
  }
  if (!plan.operations.length) target.append(make("p", "muted", "There are no approved changes in this plan."));
  const checks = make("ul", "checks");
  for (const [label, status] of Object.entries(plan.checks)) {
    if (status) checks.append(make("li", null, label));
  }
  target.append(operations, checks);
  for (const item of plan.follow_up) {
    const status = state.follow_ups.find((entry) => entry.incident_id === plan.incident_id && entry.case_id === item.case_id)?.status;
    target.append(make("p", "muted", typeof item === "string" ? item : `${item.case_id} · ${status === "resolved" ? "Corrective notice recorded" : item.action}`));
  }
}

function renderRelated() {
  const list = el("related-cases");
  list.replaceChildren();
  el("related").hidden = !["shared", "gate", "counterfactual"].includes(scenario);
  for (const [caseId, data] of Object.entries(state.cases)) {
    if (caseId === "A-104") continue;
    const row = make("div", "related-case");
    row.append(make("strong", null, `${caseId} · ${data.pool} pool${data.paused ? " · Paused" : ""}`),
      make("span", null, `${display(data.eligible, "eligible")} · ${display(data.reservation, "reservation")} reserved · ${display(data.message, "message")}`));
    if (scenario === "gate") row.append(make("span", null, `Source evidence · ${state.evidence[caseId]}`));
    list.append(row);
  }
  const events = new Map(state.events.map((event) => [event.id, event]));
  for (const edge of state.edges) {
    const producer = events.get(edge.producer);
    const consumer = events.get(edge.consumer);
    if (edge.field === "available" && producer?.kind === "allocate" && consumer?.kind === "allocate" && producer.scope !== consumer.scope) {
      list.append(make("p", "muted", `${consumer.scope} read ${edge.scope} balance v${edge.version} from ${producer.scope} event #${producer.id}.`));
    }
  }
}

function render() {
  const a = state.cases["A-104"];
  const b = state.cases["B-207"];
  const incident = state.incident;
  const mismatch = a.score !== null && a.verified !== null && a.score !== a.verified;
  const independent = state.cases["C-318"] || b;
  const independentId = state.cases["C-318"] ? "C-318" : "B-207";
  const status = incident?.status === "open" ? "Contained" : incident?.status === "resolved" ? "Repaired" :
    incident?.status === "follow_up" ? "Follow-up" : mismatch ? "Cascade active" : "Ready";
  el("heading").textContent = scenarios[scenario].title;
  el("intro").textContent = scenarios[scenario].intro;
  el("metric-score").textContent = a.score ?? "—";
  el("metric-score").className = mismatch ? "warning" : "";
  el("metric-score-note").textContent = a.verified === null ? `Source evidence · ${state.evidence["A-104"]}` : `Verified source · ${a.verified}`;
  el("metric-impact").textContent = incident?.affected.length || "0";
  el("metric-funds").textContent = a.reservation.toLocaleString("en-US");
  el("metric-work").textContent = independent.step === 4 ? "Complete" : "Ready";
  el("metric-work-note").textContent = independent.step === 4 ? `${independentId} · ${independent.reservation.toLocaleString("en-US")} units reserved` : `${independentId} · South pool`;
  el("contact-state").textContent = a.contact === "Updated contact" ? "Contact · Updated" : "Contact · Original";
  el("incident-state").className = "pill" + (mismatch || a.paused ? " warning" : "");
  el("incident-state").replaceChildren(make("i", "dot"), document.createTextNode(status));
  el("trace-state").textContent = a.paused ? "Paused" : a.step === 4 ? `Current outbox · ${display(a.message, "message")}` : "Awaiting input";
  el("trace-state").className = "chip" + (a.paused ? " warning" : "");
  renderTrace(a);
  renderJournal();
  renderControls(a, b);
  renderPlan();
  renderRelated();
  renderDispute(a);
}

function notice(text, error = false) {
  el("notice").textContent = text;
  el("notice").className = error ? "notice error" : "notice";
}

async function act(name, args = {}) {
  if (busy) return;
  busy = true;
  actionSequence++;
  renderControls(state.cases["A-104"], state.cases["B-207"]);
  renderDispute(state.cases["A-104"]);
  notice("Working…");
  try {
    const disputeUrl = `./api/incidents/${state.dispute?.incident_id}`;
    const plan = state.dispute?.latest;
    const routes = {dispute_analyze: `${disputeUrl}/analyze`, dispute_source: `${disputeUrl}/source`, dispute_evidence: `${disputeUrl}/evidence`,
      dispute_approve: `./api/plans/${plan?.id}/approve`};
    const body = routes[name] ? (name === "dispute_approve" ? {digest: plan.digest} : args) :
      {command: name, incident_id: state.incident?.id, plan_id: state.plan?.id, mode: getMode(), ...args};
    const response = await fetch(routes[name] || "./api/action", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
    const payload = await response.json();
    if (!response.ok) throw new Error(typeof payload.detail === "string" ? payload.detail : `Action failed (${response.status}).`);
    state = payload.state;
    if (payload.result?.status === "stale" && name !== "dispute_approve") {
      notice(`Apply rejected. Changed since rehearsal: ${payload.result.changed.join(", ")}. No repair writes committed.`, true);
    } else if (name === "dispute_approve") {
      if (payload.result.status === "stale") notice("Approval rejected. Evidence or state changed after verification.", true);
      else notice(payload.result.envelope.kind === "prefix" ? "Checked local action committed. Awards remain held." : "Definitive repair committed.");
    } else if (name === "dispute_analyze") {
      notice(payload.result.status === "review" ? "Held for review. Inspect the evidence packet." : "The independent checker verified this sequence.");
    } else if (name === "dispute_source" || name === "dispute_evidence") {
      notice(name === "dispute_source" ? "Source verified. Rehearse a fresh repair." : "Evidence revised. Earlier approvals must be rechecked.");
    } else if (name === "dispatch") {
      const result = payload.result;
      if (result.status === "held") notice(`Offer held. Source evidence is ${result.reason}.`, true);
      else if (result.status === "contained") notice("Delivery blocked. The affected funding pool is paused.", true);
      else notice("Offer delivered in the simulator.");
    } else {
      notice(success[name]);
    }
  } catch (error) {
    notice(error.message, true);
  } finally {
    busy = false;
    render();
  }
}

async function loadBenchmark() {
  try {
    const response = await fetch("./assets/benchmark-summary.json");
    if (!response.ok) return;
    const summary = await response.json();
    const wrap = make("div", "benchmark-scroll");
    const table = make("table");
    const head = table.createTHead().insertRow();
    for (const label of ["Approach", "Correct repairs", "Valid work preserved", "Median containment"]) head.append(make("th", null, label));
    const body = table.createTBody();
    for (const group of summary.groups) {
      const row = body.insertRow();
      for (const value of [group.label, `${group.correct}/${group.runs}`, `${group.retained}/${group.possible}`,
        group.median_contain_ms === null ? "Uncontained" : `${group.median_contain_ms.toFixed(2)} ms`]) row.insertCell().textContent = value;
    }
    const replay = summary.groups[0];
    const quality = replay.missed_affected_actions === undefined ? "" :
      `${replay.missed_affected_actions} affected actions missed · ${replay.independent_pauses} independent pauses · ${replay.unchanged_outcomes} unchanged outcomes · `;
    const meta = make("p", "muted benchmark-meta", `${summary.clean_alerts}/${summary.clean_runs} clean runs alerted · ${quality}`);
    const csv = make("a", null, "Download raw CSV");
    csv.href = "./assets/benchmark-runs.csv";
    csv.download = "aftershock-benchmark-runs.csv";
    meta.append(csv);
    wrap.append(table);
    el("benchmark").replaceChildren(wrap, meta);
  } catch {
    // The replay artifact is optional when running a fresh development checkout.
  }
}

document.querySelectorAll(".scenario").forEach((button) => {
  button.onclick = () => {
    if (busy || !state) return;
    scenario = button.dataset.scenario;
    document.querySelectorAll(".scenario").forEach((item) => {
      const selected = item === button;
      item.classList.toggle("selected", selected);
      item.setAttribute("aria-pressed", String(selected));
    });
    notice(state.incident?.status === "resolved" && scenario !== "denied" ? "Reset the demo to run this scenario from the start." : "");
    render();
  };
});
document.querySelectorAll(".nav a").forEach((link) => {
  link.onclick = () => document.querySelectorAll(".nav a").forEach((item) => item.classList.toggle("active", item === link));
});
el("reset").onclick = () => { if (state) act("reset"); };

async function load() {
  try {
    const response = await fetch("./api/state");
    if (!response.ok) throw new Error(`Console unavailable (${response.status}).`);
    state = await response.json();
    if (state.mode === "counterfactual") {
      scenario = "counterfactual";
      document.querySelectorAll(".scenario").forEach((item) => {
        const selected = item.dataset.scenario === scenario;
        item.classList.toggle("selected", selected);
        item.setAttribute("aria-pressed", String(selected));
      });
    }
    render();
  } catch (error) {
    notice(error.message, true);
    el("primary").textContent = "Disconnected";
    el("reset").disabled = true;
  }
}
async function refresh() {
  if (!state || busy || document.hidden) return;
  const sequence = actionSequence;
  try {
    const response = await fetch("./api/state", { cache: "no-store" });
    if (!response.ok) return;
    const incoming = await response.json();
    const latest = incoming.events.at(-1);
    const shown = state.events.at(-1);
    if (busy || sequence !== actionSequence || latest?.time_ns === shown?.time_ns) return;
    state = incoming;
    render();
  } catch {
    // The next refresh retries after a transient local-server interruption.
  }
}
load();
loadBenchmark();
fetch("./assets/dispute-benchmark-summary.json").then((response) => response.ok ? response.json() : null).then((data) => {
  if (!data) return;
  const checked = data.strategies.counterfactual;
  const baseline = data.strategies.pool_hold;
  const greedy = data.strategies.single_branch;
  const text = `Synthetic replay · ${data.cases} runs · Safe actions released ${checked.safe_progress}/${data.safe_opportunities} versus ${baseline.safe_progress}/${data.safe_opportunities} for a pool hold · Unsafe releases ${checked.unsafe}/${data.cases} versus ${greedy.unsafe}/${data.cases} for single-branch release. `;
  const link = make("a", null, "Download raw replay results");
  link.href = "./assets/dispute-benchmark-runs.csv";
  el("dispute-benchmark").replaceChildren(document.createTextNode(text), link);
}).catch(() => {});
setInterval(refresh, 2000);
