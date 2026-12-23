"use strict";

// A ideia só passa para o rascunho do projeto. Criar nunca envia uma mensagem.
function homeComposer() {
  const input = document.getElementById("np-intent");
  const box = document.createElement("section");
  box.className = "v2-composer";
  const label = document.createElement("label");
  label.htmlFor = input.id;
  label.append(LiaV2.icon("idea"), "Descreva sua ideia");
  const desktop = window.LiaConversation?.desktop;
  const suggestion = "Sugerir como começar";
  const title = desktop ? "Criar e conversar" : suggestion;
  const action = LiaV2.button(title, {primary: true, symbol: "next"});
  action.setAttribute("aria-haspopup", "dialog");
  action.setAttribute("aria-keyshortcuts", "Control+Enter Meta+Enter");
  action.title = title + " (Ctrl+Enter)";
  box.append(label, input, action);
  input.hidden = false;

  function suggest(opener) {
    showNewProject(null, opener, true);
    if (input.value.trim()) suggestStartRoute();
  }
  if (desktop) {
    const options = LiaV2.button(suggestion);
    options.setAttribute("aria-haspopup", "dialog");
    options.addEventListener("click", () => suggest(options));
    const heading = document.createElement("div");
    heading.className = "chat-actions idea-heading";
    heading.append(label, options);
    box.prepend(heading);
    input.placeholder = "Descreva sua ideia. Confira o nome e a pasta antes de criar.";
  }
  function start(opener) {
    if (!desktop) return suggest(opener);
    showNewProject("other", opener);
  }
  action.addEventListener("click", () => start(action));
  input.addEventListener("input", () => rememberHomeIdea(input.value));
  input.addEventListener("keydown", event => {
    if (box.hidden || event.key !== "Enter" || event.isComposing ||
        !(event.ctrlKey || event.metaKey) || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (!event.repeat) start(input);
  });

  function display(enabled) {
    box.hidden = !enabled;
  }
  return {box, display};
}
