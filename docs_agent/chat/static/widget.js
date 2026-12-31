(() => {
  const settings = {settings};
  const script = document.currentScript;
  const service = new URL(".", script.src);
  const phone = matchMedia("(max-width: 640px)");
  const root = document.documentElement;

  const STYLES = `
    :host {
      all: initial !important;
      position: fixed !important;
      inset: auto !important;
      z-index: 2147483000 !important;
      color-scheme: light dark !important;
    }
    :host([data-theme="light"]) { color-scheme: light !important; }
    :host([data-theme="dark"]) { color-scheme: dark !important; }
    [hidden] { display: none !important; }
    button {
      position: fixed;
      bottom: max(20px, env(safe-area-inset-bottom));
      display: flex;
      align-items: center;
      gap: 10px;
      height: 52px;
      padding: 0 20px 0 12px;
      border: 0;
      border-radius: 26px;
      background: light-dark(#ffffff, #1d2126);
      color: light-dark(#15181c, #eceff2);
      box-shadow: 0 0 0 1px light-dark(#dfe3e8, #353b43), 0 10px 28px rgba(0, 0, 0, 0.18);
      font: 500 15px/1 system-ui, sans-serif;
      cursor: pointer;
      transition: transform 0.2s cubic-bezier(0.2, 0, 0, 1);
    }
    button:hover { transform: translateY(-2px); }
    button:focus-visible { outline: 3px solid ${settings.accent}; outline-offset: 3px; }
    button span {
      width: 28px;
      height: 28px;
      border-radius: 50%;
      background: radial-gradient(circle at 34% 28%,
        color-mix(in srgb, ${settings.accent} 15%, #fff) 0,
        color-mix(in srgb, ${settings.accent} 55%, #fff) 28%,
        ${settings.accent} 66%,
        color-mix(in srgb, ${settings.accent} 72%, #000) 100%);
    }
    .right { right: 20px; }
    .left { left: 20px; }
    iframe {
      position: fixed;
      bottom: 16px;
      box-sizing: border-box;
      width: min(430px, calc(100vw - 32px));
      height: min(760px, calc(100dvh - 32px));
      border: 1px solid light-dark(#dfe3e8, #353b43);
      border-radius: 20px;
      background: light-dark(#ffffff, #16191d);
      color-scheme: inherit;
      box-shadow: 0 16px 48px rgba(0, 0, 0, 0.22);
      transition: width 0.3s cubic-bezier(0.2, 0, 0, 1), height 0.3s cubic-bezier(0.2, 0, 0, 1);
      animation: appear 0.2s cubic-bezier(0.2, 0, 0, 1);
    }
    iframe.right { right: 16px; }
    iframe.left { left: 16px; }
    iframe.large { width: calc(100vw - 32px); height: calc(100dvh - 32px); }
    @keyframes appear { from { opacity: 0; transform: translateY(12px); } }
    @media (max-width: 640px) {
      iframe, iframe.large {
        inset: var(--top, 0) 0 auto;
        width: 100%;
        height: var(--height, 100dvh);
        border: 0;
        border-radius: 0;
        transition: none;
      }
    }
    @media (prefers-reduced-motion: reduce) {
      button, iframe { transition: none; animation: none; }
    }
  `;

  const host = document.createElement("docs-agent-chat");
  const shadow = host.attachShadow({ mode: "open" });
  const styles = new CSSStyleSheet();
  styles.replaceSync(STYLES);
  shadow.adoptedStyleSheets = [styles];

  const button = document.createElement("button");
  const label = document.createTextNode("");
  button.type = "button";
  button.className = settings.position;
  button.setAttribute("aria-expanded", "false");
  button.append(document.createElement("span"), label);
  shadow.append(button);

  let frame = null;
  let isOpen = false;
  let isLarge = false;
  let scrolling = "";

  const wantedLanguage = () => script.dataset.lang || root.lang;
  const wantedTheme = () => script.dataset.theme || settings.theme;

  const language = () => {
    for (const code of [wantedLanguage(), ...navigator.languages].filter(Boolean)) {
      const short = code.toLowerCase().split("-")[0];
      const found = settings.languages.find((item) => item.toLowerCase() === code.toLowerCase() || item === short);
      if (found) return found;
    }
    return settings.languages[0];
  };

  const update = () => {
    const texts = settings.texts[language()];
    host.dataset.theme = wantedTheme();
    label.data = texts.open;
    if (!frame) return;
    frame.title = texts.title;
    frame.classList.toggle("large", isLarge);
    frame.contentWindow?.postMessage({
      docsAgentView: {
        open: isOpen,
        large: isLarge,
        phone: phone.matches,
        lang: language(),
        theme: wantedTheme(),
      },
    }, service.origin);
  };

  const createFrame = () => {
    const address = new URL(service);
    address.search = new URLSearchParams({ widget: "", lang: language(), theme: wantedTheme() });
    frame = document.createElement("iframe");
    frame.className = settings.position;
    frame.src = address;
    frame.addEventListener("load", update);
    shadow.append(frame);
  };

  const lockPage = () => {
    const isLocked = isOpen && phone.matches;
    if (isLocked && root.style.overflow !== "hidden") {
      scrolling = root.style.overflow;
      root.style.overflow = "hidden";
    } else if (!isLocked && root.style.overflow === "hidden") {
      root.style.overflow = scrolling;
    }
  };

  const setOpen = (value) => {
    isOpen = value;
    if (!frame) createFrame();
    frame.hidden = !isOpen;
    button.hidden = isOpen;
    button.setAttribute("aria-expanded", String(isOpen));
    lockPage();
    fitToScreen();
    update();
    if (isOpen) frame.focus();
    else button.focus();
  };

  const fitToScreen = () => {
    const view = window.visualViewport;
    if (!view || !isOpen) return;
    frame.style.setProperty("--height", `${view.height}px`);
    frame.style.setProperty("--top", `${view.offsetTop}px`);
  };

  button.addEventListener("click", () => setOpen(true));
  window.addEventListener("message", (event) => {
    if (!frame || event.source !== frame.contentWindow || event.origin !== service.origin) return;
    if (event.data?.docsAgent === "close") setOpen(false);
    if (event.data?.docsAgent === "resize") {
      isLarge = !isLarge;
      update();
    }
  });
  phone.addEventListener("change", () => {
    lockPage();
    update();
  });
  window.visualViewport?.addEventListener("resize", fitToScreen);
  window.visualViewport?.addEventListener("scroll", fitToScreen);
  const watcher = new MutationObserver(update);
  watcher.observe(root, { attributeFilter: ["lang"] });
  watcher.observe(script, { attributeFilter: ["data-lang", "data-theme"] });

  const show = () => {
    document.body.append(host);
    update();
  };
  if (document.body) show();
  else document.addEventListener("DOMContentLoaded", show);
})();
