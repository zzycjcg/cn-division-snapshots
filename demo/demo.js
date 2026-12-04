"use strict";

const levels = ["", "省级", "地级", "县级", "乡级"];
const fieldLabels = ["", "省级", "地级", "区县", "乡镇街道"];
const repositoryUrl = "https://github.com/zzycjcg/cn-division-snapshots";
const picker = document.querySelector(".picker");
const stepList = document.querySelector("#steps");
const exampleList = document.querySelector(".examples");
const exampleButtons = Array.from(exampleList.querySelectorAll("button"));
const loadPanel = document.querySelector("#data-status");
const loadStatus = document.querySelector("#load-status");
const retry = document.querySelector("#retry");
const reset = document.querySelector("#reset");
const pathList = document.querySelector("#path");
const selectionStatus = document.querySelector("#selection-state");
const activeCode = document.querySelector("#active-code");
const copyStatus = document.querySelector("#copy-status");
const copyButton = document.querySelector("#copy-code");

const byCode = new Map();
const children = new Map();
let selection = [];

const steps = levels.slice(1).map((_, index) => {
  const element = document.createElement("div");
  element.className = "step";
  element.hidden = true;
  const label = document.createElement("label");
  const control = document.createElement("div");
  control.className = "select-wrap";
  const select = document.createElement("select");
  select.id = "division-" + (index + 1);
  select.required = true;
  label.htmlFor = select.id;
  control.append(select);
  element.append(label, control);
  stepList.append(element);
  select.addEventListener("change", () => {
    selection = selection.slice(0, index);
    if (select.value) {
      selection.push(byCode.get(select.value));
    }
    render();
  });
  return { element, label, select };
});

function setExample(code) {
  selection = [];
  let node = byCode.get(code);
  while (node) {
    selection.unshift(node);
    node = byCode.get(node.parentCode);
  }
  render();
}

function renderSteps() {
  for (const [index, step] of steps.entries()) {
    const parent = selection[index - 1];
    const options = index > 0 && !parent ? [] : children.get(parent?.code ?? "") ?? [];
    step.element.hidden = options.length === 0;
    step.select.disabled = step.element.hidden;
    if (step.element.hidden) {
      step.select.replaceChildren();
      continue;
    }
    const groups = new Map();
    for (const node of options) {
      if (!groups.has(node.level)) {
        groups.set(node.level, document.createElement("optgroup"));
      }
      const group = groups.get(node.level);
      group.label = fieldLabels[node.level];
      group.append(new Option(node.name, node.code));
    }
    const groupNames = Array.from(groups.keys()).sort().map((level) => fieldLabels[level]);
    step.label.textContent = groupNames.join(" / ");
    const labels = "请选择" + groupNames.join("或") + "区划";
    const optionGroups = Array.from(groups.values()).sort((a, b) =>
      fieldLabels.indexOf(a.label) - fieldLabels.indexOf(b.label)
    );
    const choices = optionGroups.length === 1 ? Array.from(optionGroups[0].children) : optionGroups;
    step.select.replaceChildren(new Option(labels, ""), ...choices);
    step.select.value = selection[index]?.code ?? "";
  }
}

function render() {
  renderSteps();
  pathList.replaceChildren(...selection.map((node) => {
    const listItem = document.createElement("li");
    const title = document.createElement("div");
    title.className = "path-name";
    const name = document.createElement("strong");
    name.textContent = node.name;
    const level = document.createElement("small");
    level.textContent = levels[node.level];
    title.append(name, level);
    const code = document.createElement("code");
    code.className = "path-code";
    code.textContent = node.fullCode;
    listItem.append(title, code);
    return listItem;
  }));

  const last = selection.at(-1);
  reset.disabled = !last;
  copyButton.disabled = !last;
  activeCode.value = last?.fullCode ?? "";
  activeCode.hidden = true;
  copyStatus.textContent = "";
  selectionStatus.textContent = !last ? "请选择省级区划"
    : children.has(last.code) ? "已选择" + last.name + "，可继续选择下一级"
    : "已选择" + last.name + "，已到末级";
  for (const button of exampleButtons) {
    button.setAttribute("aria-pressed", String(button.dataset.example === last?.code));
  }
}

async function load() {
  picker.setAttribute("aria-busy", "true");
  loadStatus.textContent = "正在加载区划数据…";
  retry.hidden = true;
  try {
    const response = await fetch("./regions.json");
    if (!response.ok) {
      throw new Error("无法加载区划数据");
    }
    const snapshot = await response.json();
    if (!Array.isArray(snapshot.regions) || snapshot.regions.length !== snapshot.totalCount) {
      throw new Error("区划数据不完整");
    }
    byCode.clear();
    children.clear();
    for (const [code, name, parentCode, level, fullCode] of snapshot.regions) {
      const node = { code, name, parentCode, level, fullCode };
      byCode.set(code, node);
      if (!children.has(parentCode)) {
        children.set(parentCode, []);
      }
      children.get(parentCode).push(node);
    }
    const date = document.querySelector("#data-date");
    date.textContent = date.dateTime = snapshot.dataDate;
    document.querySelector("#node-count").textContent = snapshot.totalCount.toLocaleString("zh-CN");
    const version = document.querySelector("#version-link");
    version.textContent = "数据版本 " + snapshot.version;
    version.href = repositoryUrl + "/releases/tag/" + encodeURIComponent(snapshot.version);
    for (const button of exampleButtons) {
      button.hidden = !byCode.has(button.dataset.example);
    }
    const example = exampleButtons.find((button) => !button.hidden);
    exampleList.hidden = !example;
    setExample(example?.dataset.example);
    loadPanel.hidden = true;
  } catch {
    loadStatus.textContent = "区划数据未能加载，请重试。";
    retry.hidden = false;
  } finally {
    picker.setAttribute("aria-busy", "false");
  }
}

for (const button of exampleButtons) {
  button.addEventListener("click", () => setExample(button.dataset.example));
}
reset.addEventListener("click", () => {
  selection = [];
  render();
  steps[0].select.focus();
});
retry.addEventListener("click", load);
copyButton.addEventListener("click", async () => {
  const code = activeCode.value;
  try {
    await navigator.clipboard.writeText(code);
    if (activeCode.value === code) {
      copyStatus.textContent = "已复制 " + code;
    }
  } catch {
    if (activeCode.value === code) {
      activeCode.hidden = false;
      activeCode.focus();
      activeCode.select();
      copyStatus.textContent = "编码已选中，可手动复制。";
    }
  }
});

load();
