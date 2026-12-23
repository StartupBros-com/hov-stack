export const meta = { name: "fixture-review", description: "collect, two lenses, a judge" };
phase("Collect");
const found = await agent("collect " + args.target, {
  label: "Collect",
  schema: { type: "object", properties: { files: { type: "array", items: { type: "string" } } }, required: ["files"] },
});
phase("Lenses");
const lens = { type: "object", properties: { findings: { type: "array" } }, required: ["findings"] };
const reports = await parallel(["correctness", "regression"].map((label) => () =>
  agent("review " + found.files.join(" "), { label, agentType: "lean-reader", schema: lens })));
phase("Judge");
return { verdict: reports.every((r) => r && r.findings.length === 0) ? "CLEAN" : "DIRTY" };
