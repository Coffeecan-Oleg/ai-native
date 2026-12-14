// No page scraping, transcript storage or remote SDK. Only an explicit submit contacts Gateway.
(() => {
  "use strict";
  const box = document.getElementById("ak-help");
  if (!box) return;
  const find = (selector) => box.querySelector(selector);
  const input = find("textarea");
  const button = find("[data-ask]");
  const status = find("[role=status]");
  const tips = Array.from(box.querySelectorAll("[data-tip]"));
  let pending = null;

  function reset() {
    if (pending) pending.abort();
    pending = null;
    button.disabled = false;
    status.textContent = "";
    tips.forEach((tip) => { tip.hidden = true; });
  }

  function show(key) {
    // Match a predefined topic, never interpolate model output in HTML, selectors or URLs.
    const tip = tips.find((node) => node.dataset.tip === key);
    if (!tip) {
      status.textContent = "Выберите один из готовых вопросов выше.";
      return;
    }
    tip.hidden = false;
    tip.scrollIntoView({ block: "nearest" });
  }

  box.querySelectorAll("[data-choice]").forEach((choice) => {
    choice.addEventListener("click", () => {
      reset();
      show(choice.dataset.choice);
    });
  });
  box.addEventListener("toggle", () => {
    if (!box.open) {
      reset();
      input.value = "";
    }
  });
  function close() {
    box.open = false;
    find("summary").focus();
  }
  find("[data-close]").addEventListener("click", close);
  box.addEventListener("keydown", (event) => {
    if (event.key === "Escape") close();
  });
  button.addEventListener("click", async () => {
    if (pending) return;
    reset();
    const question = input.value.trim().replace(/\s+/g, " ");
    if (question.length < 2 || question.length > 300) {
      status.textContent = "Задайте короткий вопрос о работе Платформы.";
      input.focus();
      return;
    }
    const controller = new AbortController();
    pending = controller;
    button.disabled = true;
    const timeout = setTimeout(() => controller.abort(), 15000);
    status.textContent = "Подбираю подсказку…";
    try {
      const result = await fetch("/platforma/help/ask", {
        method: "POST", mode: "same-origin", credentials: "same-origin",
        redirect: "error", cache: "no-store", referrerPolicy: "strict-origin",
        headers: { "Content-Type": "application/json", "X-Platforma-Help": "1" },
        signal: controller.signal,
        body: JSON.stringify({ page: box.dataset.area, question })
      });
      if (pending !== controller) return;
      if (result.status === 400 || result.status === 413) {
        status.textContent = "Сформулируйте вопрос короче, без ссылок, длинных номеров и секретов.";
        return;
      }
      if (result.status === 401 || result.status === 403) {
        status.textContent = "Проверьте доступ и откройте Платформу заново.";
        return;
      }
      if (!result.ok) throw new Error("unavailable");
      const data = await result.json();
      if (pending !== controller) return;
      status.textContent = "Подсказка из справки Платформы";
      show(data.topic);
    } catch {
      if (pending === controller) {
        status.textContent = "Подбор сейчас недоступен. Выберите готовый вопрос выше.";
      }
    } finally {
      clearTimeout(timeout);
      if (pending === controller) {
        pending = null;
        button.disabled = false;
      }
    }
  });
})();
