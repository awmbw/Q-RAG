/* Verify the separate page against the committed evaluation receipts. */
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const root = path.resolve(__dirname, "..");
const loadTool = require("node:module").createRequire(
  path.join(root, "tools/journey/package.json"),
);
const { JSDOM } = loadTool("jsdom");
const read = (file) => fs.readFileSync(path.join(root, file), "utf8");
const assets = "src/qrag_service/static/";
const evidence = "docs/research_report/evidence/";
const report = JSON.parse(read(assets + "cluster-extension-results.json"));
const pilot = JSON.parse(read(evidence + "cluster_retrieval_20261128.json"));
const scaling = JSON.parse(
  read(evidence + "milp_paired_scalability_20261128.json"),
);

async function check() {
  assert.deepEqual(report.retrieval, pilot.summary);
  for (const dataset of Object.keys(scaling.datasets)) {
    assert.deepEqual(
      report.scalability.datasets[dataset].sizes,
      scaling.datasets[dataset].sizes,
    );
  }
  const dom = new JSDOM(read(assets + "cluster-extension.html"), {
    url: "http://localhost/journey/extension",
    runScripts: "outside-only",
  });
  const win = dom.window;
  const doc = win.document;
  const requests = [];
  win.fetch = async (url) => {
    requests.push(url);
    return { ok: true, json: async () => report };
  };
  win.eval(read(assets + "cluster-extension.js"));
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(requests, ["/assets/cluster-extension-results.json"]);
  assert.equal(doc.querySelectorAll("#scaling-results tbody tr").length, 6);
  assert.equal(doc.querySelectorAll("#cluster-results tbody tr").length, 4);
  assert.match(
    doc.querySelector("#cluster-reading").textContent,
    /−?0\.061|-0\.061/,
  );
  const change = (node, event) => node.dispatchEvent(new win.Event(event));
  const dataset = doc.getElementById("dataset");
  dataset.value = "musique";
  change(dataset, "change");
  assert.match(
    doc.querySelector("#cluster-results caption").textContent,
    /MuSiQue/,
  );
  assert.match(
    doc.querySelector("#cluster-results tbody").textContent,
    /39\.5%/,
  );
  const slider = doc.getElementById("pool-size");
  slider.value = 100;
  change(slider, "input");
  assert.match(doc.getElementById("pair-count").textContent, /4.950\D/);
  const expand = doc.getElementById("toy-expand");
  expand.checked = true;
  change(expand, "change");
  assert.match(doc.getElementById("toy-result").textContent, /India/);
  const question = doc.getElementById("toy-question");
  question.value = "director";
  change(question, "change");
  assert.match(doc.getElementById("toy-result").textContent, /director/);
  assert(doc.querySelector('a[href="/journey#chapter=foundations"]'));
  dom.window.close();
  console.log(
    "Extension receipts, both dataset tables, MILP slider, graph example and Chapter 4 return passed.",
  );
}

check().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
