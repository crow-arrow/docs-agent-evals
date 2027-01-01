const INLINE = /`([^`]+)`|\*\*([^*]+)\*\*|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g;
const FENCE = /^\s*```/;
const ITEM = /^\s*(?:[-*•]|(\d+)[.)])\s+(.*)/;

function add(parent, name, text = "") {
  const element = document.createElement(name);
  element.textContent = text;
  parent.append(element);
  return element;
}

function addInline(parent, text) {
  let end = 0;
  for (const match of text.matchAll(INLINE)) {
    parent.append(text.slice(end, match.index));
    const [all, code, bold, label, address] = match;
    if (code) add(parent, "code", code);
    else if (bold) add(parent, "strong", bold);
    else Object.assign(add(parent, "a", label), { href: address, target: "_blank", rel: "noopener" });
    end = match.index + all.length;
  }
  parent.append(text.slice(end));
}

export function renderMarkdown(target, text) {
  target.replaceChildren();
  let list = null;
  let code = null;
  for (const line of text.split("\n")) {
    if (FENCE.test(line)) {
      code = code ? null : add(add(target, "pre"), "code");
      list = null;
    } else if (code) {
      code.textContent += code.textContent ? `\n${line}` : line;
    } else if (ITEM.test(line)) {
      const [, number, content] = line.match(ITEM);
      const kind = number ? "ol" : "ul";
      if (list?.localName !== kind) {
        list = add(target, kind);
        if (number) list.start = Number(number);
      }
      addInline(add(list, "li"), content);
    } else if (line.trim()) {
      list = null;
      const heading = line.match(/^#{1,6}\s+(.*)/);
      addInline(add(target, "p"), heading ? `**${heading[1]}**` : line);
    }
  }
}

export async function typeMarkdown(target, text, pause, isAlive) {
  renderMarkdown(target, text);
  const walker = document.createTreeWalker(target, NodeFilter.SHOW_TEXT);
  const parts = [];
  while (walker.nextNode()) parts.push([walker.currentNode, walker.currentNode.data]);
  const blocks = [...target.querySelectorAll("p, pre, ul, ol, li")];
  blocks.forEach((block) => (block.hidden = true));
  parts.forEach(([node]) => (node.data = ""));
  for (const [node, content] of parts) {
    blocks.forEach((block) => block.contains(node) && (block.hidden = false));
    for (const word of content.split(/(?<=\s)/)) {
      if (!isAlive()) return;
      node.data += word;
      await pause();
    }
  }
}
