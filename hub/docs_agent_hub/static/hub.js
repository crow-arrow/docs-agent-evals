const POLL_BUSY = 1500;
const POLL_IDLE = 30000;
const PACKAGE = "docs-agent-evals[chat] @ git+https://github.com/crow-arrow/docs-agent-evals";

const $ = (id) => document.getElementById(id);
const texts = await (await fetch("static/texts.json")).json();

let agents = [];
let agent = null;
let state = null;
let timer = 0;

function t(key, values = {}) {
  return texts[key].replace(/\{(\w+)\}/g, (_, name) => values[name]);
}

function translate(element) {
  for (const item of element.querySelectorAll("[data-text]")) item.textContent = t(item.dataset.text);
  for (const item of element.querySelectorAll("[data-placeholder]")) item.placeholder = t(item.dataset.placeholder);
  for (const item of element.querySelectorAll("[data-label]")) item.setAttribute("aria-label", t(item.dataset.label));
}

const problemText = (reason) => t(texts[`error_${reason}`] ? `error_${reason}` : "error_other", state?.limits);

async function call(method, path, body) {
  const isForm = body instanceof FormData;
  const response = await fetch(`api/${path}`, {
    method,
    headers: body && !isForm ? { "Content-Type": "application/json" } : {},
    body: isForm ? body : body && JSON.stringify(body),
  }).catch(() => null);
  const result = await response?.json().catch(() => null);
  if (response?.ok) return result;
  if (response?.status === 401) showLogin();
  throw new Error(result?.error || "other");
}

function showLogin() {
  clearTimeout(timer);
  [agents, agent, state] = [[], null, null];
  show("login");
  $("password").focus();
}

function show(id) {
  for (const name of ["login", "home", "agent"]) $(name).hidden = name !== id;
}

async function open() {
  clearTimeout(timer);
  try {
    ({ agents } = await call("GET", "agents"));
  } catch (error) {
    if (error.message !== "signed_out") $("home-problem").textContent = problemText(error.message);
    return;
  }
  state = null;
  agent = agents.find(({ id }) => id === location.hash.slice(1)) || null;
  if (!agent) return showHome();
  $("agent-name").textContent = agent.name;
  $("chat").href = agent.chat;
  $("script").textContent = `<script src="${agent.chat}/widget.js" async></script>`;
  $("usage").textContent = t("checking");
  $("problem").textContent = "";
  $("content").hidden = true;
  show("agent");
  await load();
}

function showHome() {
  $("home-problem").textContent = "";
  $("no-agents").hidden = agents.length > 0;
  $("agents").replaceChildren(...agents.map(createAgent));
  show("home");
}

function createAgent({ id, name, address }) {
  const item = document.createElement("li");
  const link = document.createElement("a");
  const [place, status] = [document.createElement("span"), document.createElement("span")];
  Object.assign(link, { href: `#${id}`, textContent: name });
  Object.assign(place, { className: "address", textContent: address });
  Object.assign(status, { className: "status", textContent: t("checking") });
  item.append(link, place, status);
  call("GET", `agents/${id}/state`).then(({ documents, usage }) => {
    status.textContent = t("status", { documents: documents.length, ...usage });
  }).catch((error) => {
    status.textContent = problemText(error.message);
    status.classList.add("problem");
  });
  return item;
}

function showToken({ name, token }) {
  $("created-text").textContent = t("created", { name });
  $("variable").textContent = `DOCS_AGENT_TOKEN=${token}`;
  $("command").textContent = `ANTHROPIC_API_KEY=... DOCS_AGENT_TOKEN=${token} uvx --from "${PACKAGE}" docs-agent serve --create`;
  $("created").hidden = false;
  $("created").scrollIntoView({ block: "nearest" });
}

const callAgent = (method, path, body) => call(method, `agents/${agent.id}/${path}`, body);

async function load() {
  clearTimeout(timer);
  if (!agent) return;
  const asked = agent;
  let isReading = false;
  try {
    const result = await callAgent("GET", "state");
    if (agent !== asked) return;
    const isFirst = !state;
    state = result;
    isReading = state.website.is_reading;
    if (isFirst) {
      $("address").value = state.website.address;
      $("formats").textContent = t("formats", state.limits);
      $("file").accept = state.formats.join(",");
      $("problem").textContent = "";
    }
    $("content").hidden = false;
    render();
  } catch (error) {
    if (agent !== asked) return;
    state = null;
    $("content").hidden = true;
    $("usage").textContent = "";
    $("problem").textContent = problemText(error.message);
  }
  timer = setTimeout(load, isReading ? POLL_BUSY : POLL_IDLE);
}

async function act(work) {
  $("problem").textContent = "";
  clearTimeout(timer);
  timer = setTimeout(load, POLL_BUSY);
  try {
    await work();
  } catch (error) {
    $("problem").textContent = problemText(error.message);
  }
  await load();
}

function websiteLines(website) {
  if (website.is_reading) return [t("reading", { pages: website.pages_read })];
  const lines = [];
  if (website.problem) lines.push(t("notRead", { reason: website.problem }));
  if (website.fetched_at) {
    const format = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short" });
    lines.push(t("fetched", { time: format.format(new Date(website.fetched_at)) }));
    if (website.refresh_hours) lines.push(t("daily", { hours: website.refresh_hours }));
  }
  if (website.is_cut_off) lines.push(t("cutOff"));
  return lines;
}

function render() {
  const { website, usage, documents } = state;
  $("usage").textContent = t("usage", usage);
  $("website-state").textContent = website.address ? websiteLines(website).join(" ") : "";
  $("website-state").classList.toggle("problem", Boolean(website.problem) && !website.is_reading);
  $("refresh").hidden = !website.address;
  $("refresh").disabled = website.is_reading;
  $("failed").hidden = !website.failed.length;
  $("failed").firstElementChild.textContent = t("failed", { count: website.failed.length });
  $("failed").lastElementChild.replaceChildren(...website.failed.map((line) => {
    const item = document.createElement("li");
    item.textContent = line;
    return item;
  }));
  $("count").textContent = documents.length;
  renderDocuments();
}

function renderDocuments() {
  const words = $("search").value.trim().toLowerCase();
  const found = state.documents.filter(({ name, title }) => `${name} ${title}`.toLowerCase().includes(words));
  $("documents").replaceChildren(...found.map(createDocument));
  $("empty").hidden = found.length > 0;
}

function createDocument({ name, title, url, words, source }) {
  const item = $("document").content.firstElementChild.cloneNode(true);
  const [label, from, count, remove] = item.children;
  translate(item);
  const isLink = /^https?:/.test(url);
  const text = document.createElement(isLink ? "a" : "span");
  text.textContent = title;
  text.title = url || name;
  if (isLink) Object.assign(text, { href: url, target: "_blank", rel: "noopener" });
  label.append(text);
  from.textContent = t(`from_${source}`);
  count.textContent = t("words", { count: words.toLocaleString("en") });
  if (source !== "uploads") remove.remove();
  remove.addEventListener("click", () => {
    if (!confirm(t("confirm", { name: title }))) return;
    act(() => callAgent("DELETE", `files?${new URLSearchParams({ name })}`));
  });
  return item;
}

function upload(files) {
  act(async () => {
    const problems = [];
    for (const file of files) {
      const body = new FormData();
      body.append("file", file);
      $("file-state").textContent = t("uploading", { name: file.name });
      try {
        if (file.size > state.limits.max_file_mb * 1e6) throw new Error("size");
        await callAgent("POST", "files", body);
      } catch (error) {
        problems.push(`${file.name}: ${problemText(error.message)}`);
      }
    }
    $("file-state").textContent = "";
    $("problem").textContent = problems.join("\n");
  });
}

translate(document);

$("login").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("login-problem").textContent = "";
  try {
    await call("POST", "login", { password: $("password").value });
    $("password").value = "";
    await open();
  } catch (error) {
    $("login-problem").textContent = problemText(error.message);
  }
});
for (const button of document.querySelectorAll(".logout")) {
  button.addEventListener("click", async () => {
    await call("POST", "logout").catch(() => {});
    $("created").hidden = true;
    showLogin();
  });
}
for (const button of document.querySelectorAll(".code button")) {
  button.addEventListener("click", async () => {
    await navigator.clipboard.writeText(button.previousElementSibling.textContent);
    button.textContent = t("copied");
    setTimeout(() => { button.textContent = t("copy"); }, 1500);
  });
}
$("add").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("home-problem").textContent = "";
  try {
    const added = await call("POST", "agents", Object.fromEntries(new FormData($("add"))));
    $("add").reset();
    await open();
    if (added.token) showToken(added);
  } catch (error) {
    $("home-problem").textContent = problemText(error.message);
    $("home-problem").scrollIntoView({ block: "nearest" });
  }
});
$("done").addEventListener("click", () => {
  $("created").hidden = true;
  $("variable").textContent = $("command").textContent = "";
  open();
});
$("remove-agent").addEventListener("click", async () => {
  if (!confirm(t("confirmAgent", { name: agent.name }))) return;
  try {
    await call("DELETE", `agents/${agent.id}`);
    location.hash = "";
  } catch (error) {
    $("problem").textContent = problemText(error.message);
  }
});
window.addEventListener("hashchange", open);
$("website").addEventListener("submit", (event) => {
  event.preventDefault();
  act(() => callAgent("PUT", "website", { address: $("address").value }));
});
$("refresh").addEventListener("click", () => act(() => callAgent("POST", "refresh")));
$("search").addEventListener("input", renderDocuments);
$("file").addEventListener("change", () => {
  upload([...$("file").files]);
  $("file").value = "";
});
for (const name of ["dragover", "dragleave", "drop"]) {
  $("drop").addEventListener(name, (event) => {
    event.preventDefault();
    $("drop").classList.toggle("is-over", name === "dragover");
    if (name === "drop") upload([...event.dataTransfer.files]);
  });
}
open();
