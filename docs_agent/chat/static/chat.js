import { renderMarkdown, typeMarkdown } from "./markdown.js";
import { prepareProof, takeProof } from "./proof.js";

const ANSWER_TIMEOUT = 90 * 1000;
const MAX_TURNS = 4;
const MAX_CHATS = 30;
const DAY = 24 * 60 * 60 * 1000;
const STORAGE_KEY = "docs-agent-chats";
const VISITOR_KEY = "docs-agent-visitor";

const $ = (id) => document.getElementById(id);
const settings = JSON.parse($("settings").textContent);
const query = new URLSearchParams(location.search);
const isFramed = window.parent !== window;
const isEmbedded = isFramed && query.has("widget");

const calm = matchMedia("(prefers-reduced-motion: reduce)");
const wide = matchMedia("(min-width: 760px)");
const touch = matchMedia("(pointer: coarse)");
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const root = document.documentElement;
const historyPanel = $("history");
const search = $("search");
const title = $("title");
const scroller = $("scroll");
const input = $("input");

let language = "";
let chats = loadChats();
let current = null;
let menuOpen = false;
let sidebarOpen = true;

const t = (key) => settings.texts[language][key];

function pickLanguage(wanted) {
  for (const code of wanted.filter(Boolean)) {
    const found = settings.languages.find((item) =>
      item.toLowerCase() === code.toLowerCase() || item === code.split("-")[0].toLowerCase());
    if (found) return found;
  }
  return settings.languages[0];
}

function translate(element) {
  for (const item of element.querySelectorAll("[data-text]")) item.textContent = t(item.dataset.text);
  for (const item of element.querySelectorAll("[data-placeholder]")) item.placeholder = t(item.dataset.placeholder);
  for (const item of element.querySelectorAll("[data-label]")) item.setAttribute("aria-label", t(item.dataset.label));
}

function apply({ lang, theme, large }) {
  language = pickLanguage([lang, ...navigator.languages]);
  root.lang = language;
  root.dataset.theme = theme || settings.theme;
  document.title = t("title");
  translate(document);
  $("size").setAttribute("aria-label", t(large ? "shrink" : "expand"));
  $("size").querySelector("use").setAttribute("href", `static/icons.svg#${large ? "minimize" : "maximize"}-2`);
  renderCards();
  if (current) render();
}

function renderCards() {
  $("cards").replaceChildren(...t("questions").map(({ label, question }) => {
    const item = $("card").content.firstElementChild.cloneNode(true);
    const card = item.firstElementChild;
    card.firstElementChild.textContent = label;
    card.lastElementChild.textContent = question;
    card.addEventListener("click", () => ask(question));
    return item;
  }));
}

function updateHistory() {
  const isShown = wide.matches ? sidebarOpen : menuOpen;
  if (isShown && historyPanel.hidden) {
    search.value = "";
    renderList();
  }
  historyPanel.hidden = !isShown;
  title.disabled = wide.matches;
  title.setAttribute("aria-expanded", String(menuOpen));
  $("side").setAttribute("aria-expanded", String(sidebarOpen));
}

function setMenu(isOpen) {
  menuOpen = isOpen;
  updateHistory();
}

function updateInput() {
  input.style.height = "auto";
  input.style.height = `${input.scrollHeight}px`;
  $("send").disabled = current.busy || !input.value.trim();
}

function createItem(chat) {
  const item = $("item").content.firstElementChild.cloneNode(true);
  const [open, remove] = item.children;
  translate(item);
  item.classList.toggle("is-current", chat === current);
  open.firstElementChild.textContent = nameOf(chat);
  open.lastElementChild.textContent = ageOf(chat);
  open.addEventListener("click", () => showChat(chat));
  remove.addEventListener("click", () => removeChat(chat));
  return item;
}

function renderList() {
  const words = search.value.trim().toLowerCase();
  const found = chats.filter((chat) =>
    chat.messages.some((message) => message.text.toLowerCase().includes(words)));
  const groups = Object.groupBy(found, groupOf);
  const parts = Object.entries(groups).flatMap(([group, members]) => {
    const heading = document.createElement("h2");
    heading.textContent = t(group);
    const items = document.createElement("ul");
    items.append(...members.map(createItem));
    return [heading, items];
  });
  if (!found.length) {
    const empty = document.createElement("p");
    empty.textContent = t(words ? "noMatch" : "none");
    parts.push(empty);
  }
  $("list").replaceChildren(...parts);
}

function render() {
  title.firstElementChild.textContent = nameOf(current) || t("title");
  root.classList.toggle("has-messages", current.messages.length > 0);
  const asked = current.messages.map((message) => message.text);
  t("questions").forEach(({ question }, index) => {
    const item = $("cards").children[index];
    item.hidden = asked.includes(question);
    item.firstElementChild.disabled = current.busy;
  });
  $("start").hidden = Boolean(current.busy);
  updateInput();
  renderList();
}

function scrollDown(chat) {
  if (chat === current) scroller.scrollTop = scroller.scrollHeight;
}

function addMessage(chat, kind) {
  const message = document.createElement("div");
  message.className = `message ${kind}`;
  chat.log.append(message);
  return message;
}

function createLog(chat) {
  chat.log = document.createElement("div");
  chat.log.className = "log";
  chat.log.setAttribute("role", "log");
  for (const { kind, text, sources } of chat.messages) {
    const message = addMessage(chat, kind);
    if (kind === "user") message.textContent = text;
    else {
      renderMarkdown(message, text);
      addSources(message, sources);
    }
  }
}

function addSources(message, sources) {
  if (!sources?.length) return;
  const list = document.createElement("ul");
  list.className = "sources";
  list.setAttribute("aria-label", t("sources"));
  for (const { url, title } of sources) {
    const link = document.createElement("a");
    Object.assign(link, { href: url, target: "_blank", rel: "noopener", textContent: title });
    const item = document.createElement("li");
    item.append(link);
    list.append(item);
  }
  message.append(list);
}

function showChat(chat) {
  if (current) {
    current.draft = input.value;
    current.log.remove();
  }
  current = chat;
  if (!chat.log) createLog(chat);
  $("start").before(chat.log);
  input.value = chat.draft || "";
  setMenu(false);
  render();
  scrollDown(chat);
  focusInput();
}

function focusInput() {
  if (!touch.matches && (!isFramed || document.hasFocus())) input.focus();
}

function startChat() {
  if (current && !current.messages.length) {
    setMenu(false);
    focusInput();
    return;
  }
  showChat({ time: 0, messages: [] });
}

function removeChat(chat) {
  chats = chats.filter((item) => item !== chat);
  saveChats();
  if (chat !== current) {
    renderList();
    return;
  }
  const wasMenuOpen = menuOpen;
  startChat();
  setMenu(wasMenuOpen);
}

async function ask(question) {
  const chat = current;
  const isAlive = () => chats.includes(chat);
  const turns = turnsOf(chat);
  chat.busy = true;
  chat.time = Date.now();
  chat.messages.push({ kind: "user", text: question });
  chats = [chat, ...chats.filter((item) => item !== chat)].slice(0, MAX_CHATS);
  saveChats();
  addMessage(chat, "user").textContent = question;

  const reply = addMessage(chat, "agent");
  const thinking = $("thinking").content.firstElementChild.cloneNode(true);
  thinking.lastElementChild.textContent = t("thinking");
  reply.append(thinking);
  render();
  scrollDown(chat);

  const { answer, sources, error } = await fetchAnswer(question, turns);
  if (!isAlive()) return;
  const text = answer || t(error);
  chat.messages.push({ kind: "agent", text, sources, failed: Boolean(error) });
  saveChats();
  if (calm.matches || document.hidden) renderMarkdown(reply, text);
  else {
    await typeMarkdown(reply, text, () => {
      scrollDown(chat);
      return wait(18);
    }, isAlive);
  }
  if (!isAlive()) return;
  addSources(reply, sources);
  chat.busy = false;
  if (chat === current) render();
  scrollDown(chat);
}

function turnsOf(chat) {
  return chat.messages
    .flatMap(({ kind, text }, index) => {
      const reply = chat.messages[index + 1];
      if (kind !== "user" || reply?.kind !== "agent" || reply.failed) return [];
      return [{ question: text, answer: reply.text }];
    })
    .slice(-MAX_TURNS);
}

async function fetchAnswer(question, turns) {
  try {
    const signal = AbortSignal.timeout(ANSWER_TIMEOUT);
    let response = await sendQuestion(question, turns, signal);
    if (response.status === 403) response = await sendQuestion(question, turns, signal);
    if (response.status === 429) return { error: "limit" };
    const { answer, sources } = await response.json();
    return answer ? { answer, sources } : { error: "failed" };
  } catch {
    return { error: "failed" };
  }
}

async function sendQuestion(question, turns, signal) {
  const altcha = await takeProof();
  return fetch("ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, history: turns, visitor: visitorOfToday(), altcha }),
    signal,
  });
}

function visitorOfToday() {
  try {
    const day = new Date().toISOString().slice(0, 10);
    const saved = localStorage.getItem(VISITOR_KEY);
    if (saved?.startsWith(day)) return saved;
    const visitor = `${day} ${crypto.randomUUID()}`;
    localStorage.setItem(VISITOR_KEY, visitor);
    return visitor;
  } catch {
    return undefined;
  }
}

function nameOf(chat) {
  return chat.messages[0]?.text || "";
}

function groupOf(chat) {
  if (new Date(chat.time).toDateString() === new Date().toDateString()) return "today";
  return Date.now() - chat.time < 7 * DAY ? "week" : "older";
}

function ageOf(chat) {
  const minutes = Math.floor((Date.now() - chat.time) / 60000);
  if (minutes < 1) return t("now");
  const [value, unit] =
    minutes < 60 ? [minutes, "minute"]
    : minutes < 1440 ? [Math.floor(minutes / 60), "hour"]
    : [Math.floor(minutes / 1440), "day"];
  return new Intl.NumberFormat(language, { style: "unit", unit, unitDisplay: "narrow" }).format(value);
}

function loadChats() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY)) || [];
    return saved.filter((chat) => chat.time && chat.messages?.length);
  } catch {
    return [];
  }
}

function saveChats() {
  try {
    const data = chats.map(({ time, messages }) => ({ time, messages }));
    localStorage.setItem(STORAGE_KEY, JSON.stringify(data));
  } catch {}
}

function tellWebsite(action) {
  window.parent.postMessage({ docsAgent: action }, "*");
}

function followPointer() {
  const canvas = $("canvas");
  const orb = $("orb");
  const limit = (value) => Math.max(-1, Math.min(1, value));
  const leanOrb = (x, y) => {
    orb.style.setProperty("--dx", x.toFixed(3));
    orb.style.setProperty("--dy", y.toFixed(3));
  };
  canvas.addEventListener("pointermove", (event) => {
    if (event.pointerType === "touch") return;
    for (const lit of [canvas, event.target.closest(".card")]) {
      if (!lit) continue;
      const box = lit.getBoundingClientRect();
      lit.style.setProperty("--x", `${event.clientX - box.left}px`);
      lit.style.setProperty("--y", `${event.clientY - box.top}px`);
    }
    canvas.classList.add("is-lit");
    if (calm.matches || !orb.offsetParent) return;
    const box = orb.getBoundingClientRect();
    leanOrb(
      limit((event.clientX - box.left - box.width / 2) / 180),
      limit((event.clientY - box.top - box.height / 2) / 180),
    );
  });
  canvas.addEventListener("pointerleave", () => {
    canvas.classList.remove("is-lit");
    leanOrb(0, 0);
  });
}

root.style.setProperty("--accent", settings.accent);
root.style.setProperty("--on-accent", settings.on_accent);
if (settings.privacy_url) {
  $("privacy").href = settings.privacy_url;
  $("privacy").hidden = false;
}
$("size").hidden = $("close").hidden = !isEmbedded;
root.classList.toggle("is-embedded", isEmbedded);

apply({ lang: query.get("lang"), theme: query.get("theme") });
showChat({ time: 0, messages: [] });
followPointer();
if (!isEmbedded) prepareProof();

window.addEventListener("message", (event) => {
  if (!isEmbedded || event.source !== window.parent || !event.data?.docsAgentView) return;
  const view = event.data.docsAgentView;
  apply(view);
  $("size").hidden = view.phone;
  if (!view.open) return;
  prepareProof();
  if (!touch.matches) input.focus();
});

$("close").addEventListener("click", () => tellWebsite("close"));
$("size").addEventListener("click", () => tellWebsite("resize"));
document.querySelectorAll("[data-new]").forEach((button) => button.addEventListener("click", startChat));
title.addEventListener("click", () => {
  setMenu(!menuOpen);
  if (menuOpen && !touch.matches) search.focus();
});
$("side").addEventListener("click", () => {
  sidebarOpen = !sidebarOpen;
  updateHistory();
});
search.addEventListener("input", renderList);
wide.addEventListener("change", () => setMenu(false));
window.addEventListener("resize", updateInput);
document.addEventListener("pointerdown", (event) => {
  if (menuOpen && !historyPanel.contains(event.target) && !title.contains(event.target)) setMenu(false);
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (menuOpen) {
    setMenu(false);
    title.focus();
  } else if (isEmbedded) {
    tellWebsite("close");
  }
});

$("form").addEventListener("submit", (event) => {
  event.preventDefault();
  const question = input.value.trim();
  if (current.busy || !question) return;
  input.value = "";
  ask(question);
});
input.addEventListener("input", () => {
  updateInput();
  prepareProof();
});
input.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  $("form").requestSubmit();
});
