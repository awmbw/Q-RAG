"use strict";

const byId = (id) => document.getElementById(id);
const size = byId("pool-size");
const question = byId("toy-question");
const expand = byId("toy-expand");
const dataset = byId("dataset");
const methodNames = {
  hybrid50: "Hybrid · 50",
  hybrid25: "Hybrid · 25",
  cluster25: "Cluster · 25",
  cluster_graph25: "Cluster + graph · 25",
};
const names = { hotpotqa: "HotpotQA", musique: "MuSiQue" };

size.addEventListener("input", () => {
  const n = Number(size.value);
  const pairs = (n * (n - 1)) / 2;
  byId("pair-count").textContent =
    `${n} candidates allow up to ${pairs.toLocaleString()} pair variables and ${(3 * pairs).toLocaleString()} pair constraints.`;
});

function displayExample() {
  const text =
    question.value === "director"
      ? "The Film A passage identifies Maya Rao as the director."
      : expand.checked
        ? "Follow Maya Rao to her biography. It says she was born in India."
        : "The Film A passage names the director. The birthplace still needs a second source.";
  byId("toy-result").textContent =
    `Both questions route to the same Film A cluster. ${text}`;
}

question.addEventListener("change", displayExample);
expand.addEventListener("change", displayExample);
displayExample();

function makeTable(caption, headings, rows) {
  const table = document.createElement("table");
  table.createCaption().textContent = caption;
  const header = table.createTHead().insertRow();
  for (const text of headings) {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = text;
    header.append(cell);
  }
  const body = table.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    for (const value of values) row.insertCell().textContent = value;
  }
  return table;
}

function renderScaling(report) {
  const rows = Object.entries(report.datasets).flatMap(([name, data]) =>
    Object.entries(data.sizes).map(([n, result]) => [
      names[name],
      n,
      `${result.certified} / ${result.questions}`,
      `${result.median_selection_ms.toFixed(0)} ms`,
      `${(100 * result.median_reported_gap).toFixed(1)}%`,
    ]),
  );
  byId("scaling-results").replaceChildren(
    makeTable(
      "Full MILP · saved paired reanalysis",
      [
        "Dataset",
        "Candidates",
        "Certified",
        "Median selection",
        "Median reported gap",
      ],
      rows,
    ),
  );
}

function renderCluster(report) {
  const data = report.datasets[dataset.value];
  const rows = Object.entries(methodNames).map(([method, name]) => {
    const entry = data.methods[method];
    return [
      name,
      entry.answer_f1.toFixed(3),
      `${(100 * entry.candidate_support_recall).toFixed(1)}%`,
      `${entry.retrieval_median_ms.toFixed(1)} ms`,
      `${entry.retrieval_p95_ms.toFixed(1)} ms`,
      `${entry.before_generation_median_ms.toFixed(0)} ms`,
      `${entry.shortlist_routes} / ${entry.questions}`,
    ];
  });
  byId("cluster-results").replaceChildren(
    makeTable(
      `${names[dataset.value]} · paired held-out pilot`,
      [
        "Retrieval",
        "Answer F1",
        "Candidate support recall",
        "Median retrieval",
        "p95 retrieval",
        "Median before generation",
        "Shortlist routes",
      ],
      rows,
    ),
  );
  const interval = data.paired_f1_differences.cluster_graph25_vs_hybrid25;
  const graph = data.methods.cluster_graph25;
  byId("cluster-reading").textContent =
    `Cluster + graph minus Hybrid 25 F1: ${interval.mean_difference.toFixed(3)} (95% paired interval ${interval.ci95.map((x) => x.toFixed(3)).join(" to ")}). Graph neighbors reached the final candidate pool on ${graph.graph_questions_with_added_candidates} of ${graph.questions} questions.`;
}

fetch("/assets/cluster-extension-results.json")
  .then((response) => {
    if (!response.ok) throw new Error("Could not load experiment results");
    return response.json();
  })
  .then((report) => {
    renderScaling(report.scalability);
    renderCluster(report.retrieval);
    dataset.addEventListener("change", () => renderCluster(report.retrieval));
  })
  .catch(() => {
    for (const id of ["scaling-results", "cluster-results"]) {
      byId(id).textContent =
        "Recorded results could not load. Reload this page to try again.";
    }
  });
